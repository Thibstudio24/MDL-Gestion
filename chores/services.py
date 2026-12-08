"""Logique du ménage : attribution, suivi, preuves, rappels, purges."""
from __future__ import annotations

import random
from collections import Counter
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from audit import services as audit
from chores.disponibilites import disponibilites
from chores.models import DAYS, cle_tache
from notifications import services as notifications

#: Intervalle minimal entre deux rappels automatiques d'une même campagne (le cron passe toutes les heures).
REMINDER_GAP = timedelta(hours=20)


def concerned_members(campaign):
    """Membres actifs concernés par la campagne : ceux dont le rôle est coché, sinon tous."""
    from accounts.models import User

    queryset = User.objects.filter(status="active")
    role_ids = list(campaign.roles.values_list("pk", flat=True))
    if role_ids:
        queryset = queryset.filter(role_id__in=role_ids)
    return queryset.order_by("last_name", "first_name")


def missing_members(campaign) -> list:
    """Membres actifs concernés qui n'ont pas encore répondu à la campagne (les noms, pas un compte)."""
    from chores.models import Response

    responded = Response.objects.filter(campaign=campaign).values_list("member_id", flat=True)
    return list(concerned_members(campaign).exclude(pk__in=responded))


def campaign_progress(campaign) -> dict[str, Any]:
    """Avancement d'une campagne : faites, à valider, en retard, membres sans réponse."""
    from chores.models import Assignment, Response

    assignments = Assignment.objects.filter(campaign=campaign).select_related("campaign")
    responded = set(Response.objects.filter(campaign=campaign).values_list("member_id", flat=True))
    assigned = set(assignments.values_list("member_id", flat=True))
    missing = missing_members(campaign)
    late = sum(1 for item in assignments if item.is_late)
    return {
        "total": assignments.count(),
        "done": assignments.filter(status="validated").count(),
        "proof_pending": assignments.filter(status="done").count(),
        "todo": assignments.filter(status="todo").count(),
        "redo": assignments.filter(status="redo").count(),
        "late": late,
        "missing": len(missing),
        "missing_members": missing,
        "assigned": len(assigned),
        "responded": len(responded),
        "pct": int(round(assignments.filter(status="validated").count() * 100 / assignments.count()))
        if assignments.count() else 0,
    }


def ensure_tasks(campaign) -> list:
    """Les tâches de la campagne : celles choisies par l'admin, sinon les 5 types.

    Créées dès la création de la campagne pour que l'administration puisse les
    modifier avant publication.
    """
    from chores.models import DEFAULT_TASKS, Task

    tasks = list(campaign.tasks.prefetch_related("reserved_for"))
    if not tasks:
        tasks = [Task.objects.create(campaign=campaign, label=nom, weekday=(index % 5) + 1)
                 for index, nom in enumerate(DEFAULT_TASKS)]
    return tasks


def _participants(campaign) -> list:
    """Membres concernés par la campagne qui n'ont pas décliné.

    Répondre « J'accepte » confirme la participation ; ne pas répondre n'exclut pas :
    l'attribution se fait une fois les réponses closes, sur la base des disponibilités.
    """
    from chores.models import Response

    declines = set(Response.objects.filter(campaign=campaign, choice="decline")
                   .values_list("member_id", flat=True))
    return [membre for membre in concerned_members(campaign) if membre.pk not in declines]


def _disponible(dispos: dict, membre_id: int, tache) -> bool:
    """Le membre peut-il faire cette tâche : plage du grand ménage, ou jour de la tâche ?"""
    if tache.grand_menage:
        grand_menage = dispos["grand_menage"]
        return True if grand_menage is None else bool(grand_menage.get(membre_id))
    return tache.weekday in dispos["jours"].get(membre_id, ())


def _candidats(tache, participants: list, dispos: dict, prefs: dict, campaign) -> tuple[list, str | None]:
    """Les membres qui peuvent recevoir cette tâche, et le motif quand il n'y en a aucun.

    Critères, dans l'ordre : disponibilité (plage du grand ménage ou jour de la tâche), puis
    tâches refusées — le refus porte sur le libellé, donc sur tous les jours de la semaine.
    La réservation n'exclut personne : elle donne la priorité (voir ``attribuer``).
    """
    if not participants:
        return [], "aucun participant : tous les membres concernés ont décliné la campagne"
    if tache.grand_menage:
        motif = ("grand ménage non défini : indiquez son jour et ses heures sur la campagne"
                 if not campaign.grand_menage_defini
                 else "aucun membre disponible pendant le grand ménage (%s)" % campaign.grand_menage_label)
    else:
        motif = "aucun membre disponible le %s" % tache.get_weekday_display()
    disponibles = [membre for membre in participants if _disponible(dispos, membre.pk, tache)]
    if not disponibles:
        return [], motif
    eligibles = [membre for membre in disponibles if cle_tache(tache.label) not in prefs.get(membre.pk, ())]
    if not eligibles:
        return [], "tous les membres disponibles ont refusé cette tâche"
    return eligibles, None


def _prefs_refus(campaign) -> dict[int, set[str]]:
    """Par membre, les clés des tâches qu'il refuse (valables tous les jours)."""
    from chores.models import ChorePreference

    return {pref.member_id: set(pref.refused_keys)
            for pref in ChorePreference.objects.filter(campaign=campaign)}


def taches_non_attribuees(campaign) -> list[dict]:
    """Tâches qui n'ont pas toutes leurs places, avec le motif.

    Sert au retour de l'attribution comme à la fiche de campagne : une tâche dont personne
    ne peut s'occuper n'est jamais attribuée au hasard.
    """
    from chores.models import Assignment

    participants = _participants(campaign)
    dispos = disponibilites(campaign, participants)
    prefs = _prefs_refus(campaign)
    attribues: dict[int, set[int]] = {}
    for tache_id, membre_id in (Assignment.objects.filter(campaign=campaign, task_def__isnull=False)
                                .values_list("task_def_id", "member_id")):
        attribues.setdefault(tache_id, set()).add(membre_id)
    rows = []
    for tache in campaign.tasks.prefetch_related("reserved_for"):
        deja = attribues.get(tache.pk, set())
        manque = tache.max_members - len(deja)
        if manque <= 0:
            continue
        candidats, motif = _candidats(tache, participants, dispos, prefs, campaign)
        if motif is None and not [membre for membre in candidats if membre.pk not in deja]:
            motif = ("le seul membre qui peut la faire l'a déjà" if len(candidats) == 1
                     else "les %s membres qui peuvent la faire l'ont déjà" % len(candidats))
        rows.append({"tache": tache, "manque": manque, "raison": motif or ""})
    return rows


def reservations_non_honorees(campaign) -> list[dict]:
    """Membres réservés sur une tâche mais qui ne l'ont pas reçue, avec le motif."""
    from chores.models import Assignment

    participants = {membre.pk: membre for membre in _participants(campaign)}
    dispos = disponibilites(campaign, list(participants.values()))
    prefs = _prefs_refus(campaign)
    attribues: dict[int, set[int]] = {}
    for tache_id, membre_id in (Assignment.objects.filter(campaign=campaign, task_def__isnull=False)
                                .values_list("task_def_id", "member_id")):
        attribues.setdefault(tache_id, set()).add(membre_id)
    rows = []
    for tache in campaign.tasks.prefetch_related("reserved_for"):
        deja = attribues.get(tache.pk, set())
        for membre in tache.reserved_for.all():
            if membre.pk in deja:
                continue
            if membre.pk not in participants:
                motif = "ne fait pas partie de la campagne (rôle non coché ou campagne déclinée)"
            elif not _disponible(dispos, membre.pk, tache):
                motif = ("n'est pas disponible pendant le grand ménage" if tache.grand_menage
                         else "n'est pas disponible le %s" % tache.get_weekday_display())
            elif cle_tache(tache.label) in prefs.get(membre.pk, ()):
                motif = "a refusé cette tâche"
            else:
                motif = "pas de place : la tâche est limitée à %s personne(s)" % tache.max_members
            rows.append({"tache": tache, "membre": membre, "raison": motif})
    return rows


def attribuer(campaign, actor, seed: int | None = None) -> dict[str, Any]:
    """Répartit les tâches encore libres entre les membres qui peuvent les faire.

    Contraintes : disponibilité (plage du grand ménage ou jour de la tâche) et tâches
    refusées. Une tâche dont personne ne peut s'occuper reste non attribuée et est signalée
    avec son motif.

    Réservation : les membres réservés sont attribués d'office, en premier ; s'il reste des
    places, elles sont ouvertes aux autres membres qui peuvent faire la tâche. Les tâches
    réservées sont servies avant les autres, pour que leur charge soit connue avant la
    répartition.

    Équité : chaque place va au membre le moins chargé de la campagne, puis à celui qui a le
    moins de tâches ce jour-là, puis au moins chargé sur l'année scolaire ; les égalités sont
    tranchées au hasard. Les tâches les plus contraintes (peu de candidats par place) sont
    servies en premier. Les attributions déjà faites ne sont jamais modifiées.
    """
    from chores.models import Assignment, code_jour

    tasks = ensure_tasks(campaign)
    if any(tache.grand_menage for tache in tasks) and not campaign.grand_menage_defini:
        raise ValueError("Une tâche est marquée « grand ménage » : indiquez d'abord le jour et les heures "
                         "du grand ménage sur la campagne.")
    participants = _participants(campaign)
    dispos = disponibilites(campaign, participants)
    prefs = _prefs_refus(campaign)
    picker = random.Random(seed)
    tiebreak = {membre.pk: picker.random() for membre in participants}
    charge = {membre.pk: 0 for membre in participants}
    par_jour: dict[int, Counter] = {membre.pk: Counter() for membre in participants}
    par_tache: dict[int, set[int]] = {}
    for membre_id, jour, tache_id in (Assignment.objects.filter(campaign=campaign)
                                      .values_list("member_id", "weekday", "task_def_id")):
        charge[membre_id] = charge.get(membre_id, 0) + 1
        par_jour.setdefault(membre_id, Counter())[jour] += 1
        if tache_id is not None:
            par_tache.setdefault(tache_id, set()).add(membre_id)
    annee = {membre.pk: 0 for membre in participants}
    for membre_id, total in (Assignment.objects.filter(campaign__year_id=campaign.year_id)
                             .values("member_id").annotate(total=Count("pk"))
                             .values_list("member_id", "total")):
        if membre_id in annee:
            annee[membre_id] = total

    def cle(membre, jour: int) -> tuple:
        return (charge[membre.pk], par_jour[membre.pk][jour], annee[membre.pk], tiebreak[membre.pk])

    a_servir = []
    for tache in tasks:
        places = tache.max_members - len(par_tache.get(tache.pk, ()))
        if places <= 0:
            continue
        candidats, _motif = _candidats(tache, participants, dispos, prefs, campaign)
        reserves = {membre.pk for membre in tache.reserved_for.all()}
        servis = reserves & {membre.pk for membre in candidats}
        a_servir.append((0 if servis else 1, len(candidats) / places, picker.random(),
                         tache, candidats, reserves, places))
    a_servir.sort(key=lambda item: item[:3])

    crees = []
    with transaction.atomic():
        for _reservee, _ratio, _hasard, tache, candidats, reserves, places in a_servir:
            jour = code_jour(campaign.grand_menage_date) if tache.grand_menage else tache.weekday
            deja = par_tache.setdefault(tache.pk, set())
            for _place in range(places):
                libres = [membre for membre in candidats if membre.pk not in deja]
                if not libres:
                    break
                # Les membres réservés d'abord ; les places restantes sont ouvertes à tous.
                libres = [membre for membre in libres if membre.pk in reserves] or libres
                choix = min(libres, key=lambda membre: cle(membre, jour))
                crees.append(Assignment.objects.create(
                    campaign=campaign, member=choix, task=tache.label, task_def=tache,
                    weekday=jour, zone=tache.zone, week=campaign.week, status="todo",
                    grand_menage=tache.grand_menage))
                deja.add(choix.pk)
                charge[choix.pk] += 1
                par_jour[choix.pk][jour] += 1
                annee[choix.pk] += 1
    rapport = {
        "creees": len(crees),
        "assignments": crees,
        "non_attribuees": taches_non_attribuees(campaign),
        "source": dispos["source"],
        "planning": dispos["planning"],
        "repartition": {membre.pk: charge[membre.pk] for membre in participants},
    }
    audit.log(actor, "chores.generated", "planning_menage", campaign,
              "%s tâche(s) attribuée(s) pour %s, %s tâche(s) sans volontaire" % (
                  len(crees), campaign, len(rapport["non_attribuees"])))
    return rapport


def generate_assignments(campaign, actor, seed: int | None = None) -> int:
    """Nombre de tâches attribuées (les tâches déjà attribuées ne sont pas touchées)."""
    return attribuer(campaign, actor, seed)["creees"]


def reattribuer(campaign, actor, seed: int | None = None) -> dict[str, Any]:
    """Recalcule toute l'attribution : les tâches ni déclarées faites ni validées sont retirées.

    Les tâches déclarées faites ou validées restent en place et comptent dans la répartition.
    """
    from chores.models import Assignment

    Assignment.objects.filter(campaign=campaign, status__in=("todo", "redo")).delete()
    return attribuer(campaign, actor, seed)


def notifier_attribution(campaign, rapport: dict) -> dict[str, int]:
    """Prévient chaque membre qui vient de recevoir une tâche (une notification par membre)."""
    par_membre: dict = {}
    for assignment in rapport["assignments"]:
        par_membre.setdefault(assignment.member, []).append(assignment)
    report = notifications.empty_report()
    for membre, taches in par_membre.items():
        details = ", ".join("« %s » (%s)" % (item.task, item.periode_label) for item in taches)
        result = notifications.notify(
            membre, "menage_assigned",
            "Ménage « %s » : %s" % (notifications.short_label(campaign.label),
                                    "votre tâche" if len(taches) == 1 else "vos %d tâches" % len(taches)),
            "%s. Déposez une photo une fois la tâche faite." % details, url="/menage/")
        notifications.add_to_report(report, result)
    return report


def publish(campaign, actor) -> int:
    """Publie la campagne : elle s'ouvre aux réponses et les membres concernés sont invités à répondre.

    L'attribution (``attribuer``) vient ensuite, une fois les réponses connues. Renvoie le
    nombre de membres invités à répondre.
    """
    from chores.models import Response

    campaign.published = True
    campaign.save(update_fields=["published"])
    deja = set(Response.objects.filter(campaign=campaign).values_list("member_id", flat=True))
    members = [membre for membre in concerned_members(campaign) if membre.pk not in deja]
    notifications.notify_many(
        members, "campaign_open", "Ménage « %s » : répondez" % notifications.short_label(campaign.label),
        "Indiquez les trois tâches que vous ne voulez pas faire avant le %s."
        % campaign.response_deadline.strftime("%d/%m/%Y"), url="/menage/")
    audit.log(actor, "chores.campaign_published", "planning_menage", campaign,
              "Campagne publiée : %s membre(s) invité(s) à répondre" % len(members))
    return len(members)


def definir_grand_menage(campaign, jour, debut, fin, planning=None, actor=None) -> None:
    """Fixe (ou efface) le grand ménage et recale le jour des tâches qui lui sont déjà attribuées."""
    from chores.models import Assignment, code_jour

    if jour and debut and fin:
        if fin <= debut:
            raise ValueError("L'heure de fin du grand ménage doit suivre l'heure de début.")
    elif jour or debut or fin:
        raise ValueError("Indiquez le jour, l'heure de début et l'heure de fin du grand ménage, "
                         "ou laissez les trois vides.")
    campaign.grand_menage_date, campaign.grand_menage_debut, campaign.grand_menage_fin = jour, debut, fin
    campaign.planning = planning
    campaign.save(update_fields=["grand_menage_date", "grand_menage_debut", "grand_menage_fin", "planning"])
    if jour:
        Assignment.objects.filter(campaign=campaign, grand_menage=True).update(weekday=code_jour(jour))
    audit.log(actor, "chores.grand_menage_set", "planning_menage", campaign,
              "Grand ménage : %s" % (campaign.grand_menage_label or "aucun"))


def verifier_attribution(campaign, tache, member, weekday: int | None = None) -> list[str]:
    """Avertissements si ce membre ne devrait pas recevoir cette tâche (réarrangement manuel)."""
    from chores.models import ChorePreference

    if tache is None:
        return []
    avertissements = []
    pref = ChorePreference.objects.filter(campaign=campaign, member=member).first()
    if pref and cle_tache(tache.label) in pref.refused_keys:
        avertissements.append("ce membre a refusé cette tâche")
    dispos = disponibilites(campaign, [member])
    jour = tache.weekday if weekday is None else weekday
    if tache.grand_menage:
        grand_menage = dispos["grand_menage"]
        if grand_menage is not None and not grand_menage.get(member.pk):
            avertissements.append("ce membre n'est pas disponible pendant le grand ménage")
    elif jour not in dispos["jours"].get(member.pk, ()):
        avertissements.append("ce membre n'est pas disponible le %s" % dict(DAYS).get(jour, ""))
    return avertissements


def mark_done(member, assignment, proof=None, note: str = ""):
    """Le membre déclare sa tâche faite, photo à l'appui."""

    if assignment.member_id != member.pk:
        raise ValueError("Cette tâche ne vous est pas attribuée.")
    assignment.status = "done"
    assignment.done_at = timezone.now()
    assignment.note = note[:240]
    if proof:
        assignment.proof = proof
    assignment.save()
    audit.log(member, "chores.response_saved", "planning_menage", assignment,
              "Tâche déclarée faite : %s" % assignment)
    return assignment


def validate(assignment, actor) -> None:
    assignment.status = "validated"
    assignment.validated_by = actor
    assignment.validated_at = timezone.now()
    assignment.save(update_fields=["status", "validated_by", "validated_at"])
    notifications.notify(assignment.member, "menage_assigned", "Ménage validé",
                         "Votre tâche « %s » a été validée." % assignment.task, url="/menage/")
    audit.log(actor, "chores.assignment_validated", "planning_menage", assignment,
              "Tâche validée : %s" % assignment)


def request_redo(assignment, actor, reason: str) -> None:
    """Refus motivé : la tâche repasse à faire, avec photo exigée."""
    if not reason.strip():
        raise ValueError("Un motif est obligatoire pour demander à refaire la tâche.")
    assignment.status = "redo"
    assignment.note = ("%s %s" % (assignment.note, reason)).strip()[:240]
    assignment.done_at = None
    assignment.save(update_fields=["status", "note", "done_at"])
    notifications.notify(assignment.member, "menage_redo", "Ménage : à refaire",
                         "Votre tâche « %s » doit être refaite : %s" % (assignment.task, reason),
                         url="/menage/")
    audit.log(actor, "chores.assignment_redo", "planning_menage", assignment,
              "Tâche à refaire : %s — %s" % (assignment, reason), level="warn")


def save_response(member, campaign, choice: str, note: str = ""):
    from chores.models import Response

    if not campaign.is_open:
        raise ValueError("La campagne n'accepte plus de réponse.")
    if not campaign.concerns(member):
        raise ValueError("Cette campagne ne concerne pas votre rôle.")
    item, _created = Response.objects.update_or_create(campaign=campaign, member=member,
                                                       defaults={"choice": choice, "note": note[:240]})
    audit.log(member, "chores.response_saved", "planning_menage", item, "Réponse ménage : %s" % item)
    return item


def _valider_refus(campaign, refused) -> list[str]:
    """Clés des tâches de la campagne que le membre refuse (au plus trois, sans doublon).

    Accepte un libellé, une clé ou — pour les appels de l'ancienne version — l'identifiant
    d'une tâche de la campagne. Une tâche retirée entre-temps (clé inconnue) ne compte pas
    dans la limite ; un même libellé présent plusieurs jours ne compte qu'une fois.
    """
    from chores.models import MAX_REFUSALS, Task

    par_cle, par_id = {}, {}
    for pk, label in Task.objects.filter(campaign=campaign).values_list("pk", "label"):
        par_cle.setdefault(cle_tache(label), label)
        par_id[pk] = cle_tache(label)
    cles = []
    for raw in refused or []:
        texte = str(raw).strip()
        cle = cle_tache(texte)
        if cle not in par_cle and texte.isdigit():
            cle = par_id.get(int(texte), "")  # ancien format : identifiant d'une tâche
        if cle and cle not in cles:
            cles.append(cle)
    if len(cles) > MAX_REFUSALS:
        raise ValueError("Vous pouvez refuser au plus %d tâches : décochez-en %d."
                         % (MAX_REFUSALS, len(cles) - MAX_REFUSALS))
    return cles


def repondre(member, campaign, choice: str, note: str = "", refused=None, days=None):
    """Réponse d'un membre : participation, note, trois tâches refusées au plus, jours (secours).

    ``refused`` : tâches refusées (libellés ou clés), ``None`` = inchangé ; le refus vaut
    pour toute la semaine. ``days`` : jours disponibles déclarés, ``None`` = inchangé (utile
    quand aucun planning de la salle n'est publié). Rien n'est enregistré si un refus est
    invalide.
    """
    from chores.models import CHOICES, ChorePreference

    if not campaign.is_open:
        raise ValueError("La campagne n'accepte plus de réponse.")
    if not campaign.concerns(member):
        raise ValueError("Cette campagne ne concerne pas votre rôle.")
    if choice not in dict(CHOICES):
        raise ValueError("Réponse invalide : choisissez « J'accepte » ou « Je ne peux pas ».")
    cles = None if refused is None else _valider_refus(campaign, refused)
    item = save_response(member, campaign, choice, note)
    if cles is None and days is None:
        return item
    pref, _created = ChorePreference.objects.get_or_create(campaign=campaign, member=member)
    champs = []
    if cles is not None:
        pref.refused = ",".join(cles)
        champs.append("refused")
    if days is not None:
        pref.days = ",".join(str(int(jour)) for jour in days if str(jour).isdigit() and int(jour) in dict(DAYS))
        champs.append("days")
    pref.save(update_fields=champs)
    return item


def _remind_pending(campaign, kind: str, title: str) -> dict[str, int]:
    """Notifie chaque membre dont une tâche n'est pas faite, en citant ses tâches en attente."""
    from chores.models import Assignment

    pending = Assignment.objects.filter(campaign=campaign, status__in=("todo", "redo")).select_related("member")
    par_membre: dict = {}
    for assignment in pending:
        par_membre.setdefault(assignment.member, []).append(assignment.task)
    report = notifications.empty_report()
    for member, taches in par_membre.items():
        result = notifications.notify(
            member, kind, title,
            "Il reste %s à faire pour %s." % (", ".join("« %s »" % tache for tache in taches), campaign.label),
            url="/menage/")
        notifications.add_to_report(report, result)
    if report["membres"]:
        campaign.reminder_sent_at = timezone.now()
        campaign.save(update_fields=["reminder_sent_at"])
    return report


def send_reminders(campaign=None) -> int:
    """Rappel automatique (cron) aux membres dont la tâche n'est pas faite.

    Une campagne n'est relancée qu'une fois par jour : le cron passe toutes les heures et
    ``reminder_sent_at`` évite d'empiler un rappel par heure — et, si l'administrateur active
    l'e-mail sur cet événement, d'envoyer un courriel par heure.
    """
    from chores.models import Campaign

    campaigns = [campaign] if campaign else list(Campaign.objects.filter(published=True, closed=False))
    limite = timezone.now() - REMINDER_GAP
    total = 0
    for item in campaigns:
        if item.reminder_sent_at and item.reminder_sent_at > limite:
            continue
        total += _remind_pending(item, "menage_reminder", "Ménage : tâche en attente")["membres"]
    return total


def relance(campaign, actor=None) -> dict[str, int]:
    """Relance manuelle de l'administration : notification, e-mail et push aux membres en attente."""
    report = _remind_pending(campaign, "menage_relance",
                             "Ménage « %s » : tâche en attente" % notifications.short_label(campaign.label))
    audit.log(actor, "chores.reminder_sent", "planning_menage", campaign,
              "Relance envoyée à %s membre(s) (%s e-mail(s))" % (report["membres"], report["email"]))
    return report


def postpone_deadline(campaign, new_date, actor=None, notify_pending: bool = True,
                      reopen: bool = False) -> dict[str, Any]:
    """Décale la date butoir des réponses d'une campagne de ménage.

    La date limite est enregistrée sur la campagne (elle valait la fin de semaine
    tant qu'elle n'était pas posée). Une campagne clôturée n'est rouverte que si
    l'administration le demande explicitement.
    """
    today = timezone.localdate()
    if new_date < today:
        raise ValueError("La nouvelle date butoir ne peut pas être dans le passé.")
    previous = campaign.response_deadline
    if new_date == previous and not campaign.closed:
        raise ValueError("La date butoir est déjà au %s." % previous.strftime("%d/%m/%Y"))
    campaign.deadline = new_date
    fields = ["deadline"]
    reopened = False
    if campaign.closed and reopen:
        campaign.closed = False
        fields.append("closed")
        reopened = True
    campaign.save(update_fields=fields)
    pending = missing_members(campaign) if (notify_pending and campaign.published) else []
    if pending:
        notifications.notify_many(pending, "campaign_deadline", "Ménage : date butoir décalée",
                                  "Vous avez jusqu'au %s pour répondre au ménage %s." % (
                                      new_date.strftime("%d/%m/%Y"), campaign.label),
                                  url="/menage/")
    audit.log(actor, "chores.deadline_postponed", "planning_menage", campaign,
              "Date butoir : %s → %s%s" % (previous.strftime("%d/%m/%Y"), new_date.strftime("%d/%m/%Y"),
                                           " (campagne rouverte)" if reopened else ""),
              previous={"date_butoir": previous.isoformat()}, current={"date_butoir": new_date.isoformat()})
    return {"previous": previous, "date": new_date, "reopened": reopened, "notified": len(pending)}


def close_expired_campaigns(today=None) -> int:
    """Le cron clôture les campagnes de ménage dont la semaine est passée.

    Une date butoir décalée au-delà de la semaine les laisse ouvertes jusqu'à elle.
    """
    from django.db.models.functions import Coalesce

    from chores.models import Campaign

    today = today or timezone.localdate()
    expired = (Campaign.objects.filter(published=True, closed=False, end_date__lt=today)
               .annotate(limite=Coalesce("deadline", "end_date")).filter(limite__lt=today))
    count = expired.count()
    expired.update(closed=True)
    return count


def purge_photos(days: int = 180, dry_run: bool = False) -> int:
    """Les photos de preuve ne sont pas conservées indéfiniment (quota disque)."""
    from chores.models import Assignment

    limit = timezone.now() - timezone.timedelta(days=days)
    items = Assignment.objects.exclude(proof="").filter(validated_at__lt=limit)
    count = items.count()
    if dry_run:
        return count
    for item in items:
        if item.proof:
            item.proof.delete(save=False)
        item.proof = ""
        item.save(update_fields=["proof"])
    audit.log(None, "chores.proof_deleted", "planning_menage", None,
              "%s photo(s) de preuve purgée(s)" % count)
    return count
