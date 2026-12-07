"""Logique du ménage : attribution, suivi, preuves, rappels, purges."""
from __future__ import annotations

import random
from datetime import timedelta
from typing import Any

from django.utils import timezone

from audit import services as audit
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

    assignments = Assignment.objects.filter(campaign=campaign)
    responded = set(Response.objects.filter(campaign=campaign).values_list("member_id", flat=True))
    assigned = set(assignments.values_list("member_id", flat=True))
    missing = missing_members(campaign)
    late = 0
    today = timezone.localdate()
    for item in assignments:
        if item.status in ("todo", "redo") and today > campaign.end_date:
            late += 1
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

    tasks = list(campaign.tasks.all())
    if not tasks:
        tasks = [Task.objects.create(campaign=campaign, label=nom, weekday=(index % 5) + 1)
                 for index, nom in enumerate(DEFAULT_TASKS)]
    return tasks


def generate_assignments(campaign, actor, seed: int | None = None) -> int:
    """Attribue chaque tâche au membre le moins chargé, en respectant les préférences.

    Sont exclus d'une tâche : le membre qui l'a refusée, puis (s'il reste du
    monde) ceux dont les jours disponibles ne comprennent pas le jour de la
    tâche. Les tâches déjà attribuées (éventuellement réarrangées à la main)
    ne sont pas touchées.
    """
    from chores.models import Assignment, ChorePreference, Response

    tasks = ensure_tasks(campaign)
    concerned = concerned_members(campaign)
    concerned_ids = set(concerned.values_list("pk", flat=True))
    # Un membre dont le rôle a été retiré de la campagne après sa réponse n'est plus volontaire.
    volunteers = [item.member for item in Response.objects.filter(campaign=campaign, choice="accept")
                  .select_related("member") if item.member_id in concerned_ids]
    if not volunteers:
        volunteers = list(concerned)
    if not volunteers:
        return 0
    prefs = {pref.member_id: pref for pref in ChorePreference.objects.filter(campaign=campaign)}
    charge = {membre.pk: Assignment.objects.filter(campaign=campaign, member=membre).count()
              for membre in volunteers}
    picker = random.Random(seed)
    tiebreak = {membre.pk: picker.random() for membre in volunteers}
    created = 0
    for tache in tasks:
        if Assignment.objects.filter(campaign=campaign, task_def=tache).exists():
            continue
        sans_refus = [m for m in volunteers
                      if tache.pk not in (prefs[m.pk].refused_ids if m.pk in prefs else [])]
        pool = sans_refus or volunteers
        dispo = [m for m in pool
                 if not (m.pk in prefs and prefs[m.pk].days) or tache.weekday in prefs[m.pk].days_list]
        choix = min(dispo or pool, key=lambda m: (charge[m.pk], tiebreak[m.pk]))
        Assignment.objects.create(campaign=campaign, member=choix, task=tache.label,
                                  task_def=tache, weekday=tache.weekday, zone=tache.zone,
                                  week=campaign.week, status="todo")
        charge[choix.pk] += 1
        created += 1
    audit.log(actor, "chores.generated", "planning_menage", campaign,
              "%s tâche(s) attribuée(s) pour %s" % (created, campaign))
    return created


def publish(campaign, actor) -> int:
    """Publie la campagne, attribue les tâches et notifie les membres concernés."""
    from chores.models import Assignment

    campaign.published = True
    campaign.save(update_fields=["published"])
    count = generate_assignments(campaign, actor)
    members = list({item.member for item in Assignment.objects.filter(campaign=campaign)
                    .select_related("member")})
    notifications.notify_many(members, "menage_assigned",
                              "Ménage « %s » : votre tâche de la semaine" % notifications.short_label(campaign.label),
                              "Consultez votre tâche pour %s et déposez une photo une fois faite." % campaign.label,
                              url="/menage/")
    audit.log(actor, "chores.campaign_published", "planning_menage", campaign,
              "Campagne publiée : %s tâche(s)" % count)
    return count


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
