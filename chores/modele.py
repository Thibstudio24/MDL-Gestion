"""Modèle CSV du planning de ménage : export d'un gabarit, import après modification.

Le fichier décrit le planning de la campagne : une ligne par tâche, avec son jour, son
lieu et — si elle est attribuée — le membre qui la fait. Exporté puis modifié dans un
tableur, il est réimporté pour devenir le planning de la campagne.

Règles de l'import :

* le fichier fait foi : les tâches absentes sont retirées, celles présentes sont créées
  ou mises à jour, et chaque ligne porte l'attribution de sa tâche ;
* rien n'est écrit si une ligne est invalide (membre inconnu, jour inconnu…) : la liste
  des erreurs est renvoyée ;
* une tâche déjà déclarée faite ou validée (avec sa photo de preuve) n'est jamais touchée ;
* sur une campagne publiée, les tâches laissées sans membre sont attribuées comme à la
  publication, et les membres dont la tâche change peuvent être prévenus.
"""
from __future__ import annotations

import csv
import io
import unicodedata
from typing import Any

from django.db import transaction

from audit import services as audit
from chores.services import concerned_members
from notifications import services as notifications

COLONNES = ["Tâche", "Jour", "Lieu", "Membre", "E-mail"]
MAX_LIGNES = 500
MAX_OCTETS = 1024 * 1024
ZONE_PAR_DEFAUT = "Local MDL"
#: États d'une attribution qui ne doit pas être réécrite par un import (preuve déjà déposée).
STATUTS_VERROUILLES = ("done", "validated")
#: Débuts de cellule qu'un tableur prend pour une formule.
FORMULES = ("=", "+", "-", "@")

ALIAS = {
    "tache": {"tache", "libelle", "intitule"},
    "jour": {"jour", "day"},
    "lieu": {"lieu", "zone", "place", "endroit"},
    "membre": {"membre", "nom", "prenomnom", "nomprenom", "responsable", "attribue", "attribuee"},
    "email": {"email", "mail", "courriel", "adresse", "adresseemail"},
}


def _normalise(value: str) -> str:
    """« E-mail » → « email », « Tâche » → « tache » : comparable sans accents ni ponctuation."""
    value = unicodedata.normalize("NFD", (value or "").strip().lower())
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return "".join(char for char in value if char.isalnum())


def _nom(value: str) -> str:
    """Nom comparable : minuscules, espaces réduits."""
    return " ".join((value or "").strip().lower().split())


def _securise(value: str) -> str:
    """Neutralise une cellule qui commencerait par une formule de tableur."""
    return "'" + value if value[:1] in FORMULES else value


def _desecurise(value: str) -> str:
    """Retire l'apostrophe ajoutée à l'export devant une formule."""
    return value[1:] if len(value) > 1 and value[0] == "'" and value[1] in FORMULES else value


def _cle(label: str, weekday: int, zone: str) -> tuple:
    return (_nom(label), weekday, _nom(zone))


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
def export_csv(campaign) -> str:
    """Contenu CSV du planning : UTF-8 avec BOM et séparateur « ; » (lisible par Excel)."""
    from chores.models import Task

    tampon = io.StringIO()
    tampon.write("\ufeff")
    writer = csv.writer(tampon, delimiter=";", lineterminator="\r\n")
    writer.writerow(COLONNES)
    libelles = dict(_jours())
    taches = Task.objects.filter(campaign=campaign).prefetch_related("assignments__member")
    for tache in taches:
        attribution = next(iter(tache.assignments.all()), None)
        # Le jour montré est celui du planning (l'attribution peut avoir été réarrangée).
        jour = attribution.weekday if attribution else tache.weekday
        writer.writerow([
            _securise(tache.label),
            _securise(libelles.get(jour, "")),
            _securise(tache.zone),
            _securise(attribution.member.get_full_name()) if attribution else "",
            _securise(attribution.member.email) if attribution else "",
        ])
    return tampon.getvalue()


def _jours() -> list[tuple[int, str]]:
    from chores.models import DAYS

    return [(code, str(label)) for code, label in DAYS]


def _weekday(value: str) -> int | None:
    """« lundi », « Mardi » ou « 1 » (1 = lundi … 6 = samedi, 0 = dimanche) → code du jour."""
    value = (value or "").strip().lower()
    if value.isdigit():
        code = int(value)
        return code if code in dict(_jours()) else None
    return {label.lower(): code for code, label in _jours()}.get(value)


# --------------------------------------------------------------------------- #
# Lecture
# --------------------------------------------------------------------------- #
def _delimiter(text: str) -> str:
    """Séparateur du fichier : celui qui donne un en-tête « Tâche » + « Jour »."""
    premiere = next((ligne for ligne in text.splitlines() if ligne.strip()), "")
    for candidate in (";", ",", "\t"):
        cells = next(csv.reader([premiere], delimiter=candidate), [])
        if {"tache", "jour"} <= {_normalise(cell) for cell in cells}:
            return candidate
    return ";"


def read_rows(file_obj) -> list[dict[str, str]]:
    """Lit le fichier et renvoie ses lignes non vides, normalisées (clés : tache, jour, lieu…).

    Lève ``ValueError`` avec la liste des problèmes de structure (colonnes, taille, lignes).
    """
    raw = file_obj.read(MAX_OCTETS + 1)
    if len(raw) > MAX_OCTETS:
        raise ValueError(["Le fichier dépasse 1 Mo : allégez-le ou découpez le planning."])
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")
    else:
        text = raw
    if not text.strip():
        raise ValueError(["Le fichier est vide."])

    reader = csv.DictReader(io.StringIO(text), delimiter=_delimiter(text))
    champs = {_normalise(name): name for name in (reader.fieldnames or []) if name}
    colonnes = {}
    for champ, alias in ALIAS.items():
        for key, original in champs.items():
            if key in alias:
                colonnes[champ] = original
                break
    manquantes = [nom for nom in ("tache", "jour") if nom not in colonnes]
    if manquantes:
        raise ValueError(["Colonnes introuvables dans l'en-tête : %s. Le modèle doit contenir "
                          "« Tâche » et « Jour » (et, si besoin, « Lieu », « Membre », « E-mail »)."
                          % ", ".join(manquantes)])
    rows = []
    for raw_row in reader:
        row = {champ: _desecurise((raw_row.get(original) or "").strip())
               for champ, original in colonnes.items()}
        if not any(row.values()):
            continue
        rows.append(row)
        if len(rows) > MAX_LIGNES:
            raise ValueError(["Le fichier dépasse %s lignes : une ligne par tâche suffit." % MAX_LIGNES])
    if not rows:
        raise ValueError(["Le fichier ne contient aucune tâche."])
    return rows


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #
def _validate(campaign, rows: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Vérifie chaque ligne et résout le membre (par e-mail, sinon par nom)."""
    concernes = list(concerned_members(campaign))
    par_email = {membre.email.lower(): membre for membre in concernes}
    par_nom: dict[str, list] = {}
    for membre in concernes:
        prenom, nom = (membre.first_name or "").strip(), (membre.last_name or "").strip()
        for ordre in ("%s %s" % (prenom, nom), "%s %s" % (nom, prenom)):
            if _nom(ordre):
                par_nom.setdefault(_nom(ordre), []).append(membre)

    lignes, erreurs = [], []
    for numero, row in enumerate(rows, start=2):  # la ligne 1 est l'en-tête
        label = row.get("tache", "")
        if not label:
            erreurs.append("Ligne %d : tâche manquante." % numero)
            continue
        if len(label) > 160:
            erreurs.append("Ligne %d : tâche trop longue (160 caractères maximum)." % numero)
            continue
        weekday = _weekday(row.get("jour", ""))
        if weekday is None:
            erreurs.append("Ligne %d : jour « %s » inconnu (attendu : lundi à dimanche)."
                           % (numero, row.get("jour", "")))
            continue
        zone = row.get("lieu", "") or ZONE_PAR_DEFAUT
        if len(zone) > 120:
            erreurs.append("Ligne %d : lieu trop long (120 caractères maximum)." % numero)
            continue
        membre = None
        email = row.get("email", "").lower()
        nom = row.get("membre", "")
        if email:
            membre = par_email.get(email)
            if membre is None:
                erreurs.append("Ligne %d : aucun membre concerné par la campagne n'a l'adresse « %s »."
                               % (numero, email))
                continue
        elif nom:
            candidats = par_nom.get(_nom(nom), [])
            if not candidats:
                erreurs.append("Ligne %d : aucun membre concerné ne s'appelle « %s » : indiquez son e-mail."
                               % (numero, nom))
                continue
            if len(candidats) > 1:
                erreurs.append("Ligne %d : plusieurs membres s'appellent « %s » : indiquez l'e-mail."
                               % (numero, nom))
                continue
            membre = candidats[0]
        lignes.append({"label": label, "weekday": weekday, "zone": zone, "member": membre})
    return lignes, erreurs


def _attribution(tache):
    return next(iter(tache.assignments.all()), None)


def _jour_de(tache) -> int:
    """Jour à retenir pour la tâche : celui de son attribution (réarrangée) ou, sinon, le sien."""
    attribution = _attribution(tache)
    return attribution.weekday if attribution else tache.weekday


def _verrouillee(tache) -> bool:
    attribution = _attribution(tache)
    return attribution is not None and attribution.status in STATUTS_VERROUILLES


def _trouver_tache(disponibles: list, ligne: dict[str, Any]):
    """Tâche existante que décrit la ligne du fichier.

    D'abord le même libellé, le même jour et le même lieu. À défaut, une tâche encore modifiable
    portant le même libellé : le jour ou le lieu a changé dans le fichier, c'est une modification
    et non une suppression. Une tâche déjà faite ou validée n'est jamais rapprochée d'une ligne
    qui la déplacerait.
    """
    cible = _cle(ligne["label"], ligne["weekday"], ligne["zone"])
    for tache in disponibles:
        if _cle(tache.label, _jour_de(tache), tache.zone) == cible:
            return tache
    approchants = [tache for tache in disponibles
                   if _nom(tache.label) == _nom(ligne["label"]) and not _verrouillee(tache)]
    if not approchants:
        return None
    return min(approchants, key=lambda tache: (_jour_de(tache) != ligne["weekday"],
                                               _nom(tache.zone) != _nom(ligne["zone"])))


def import_planning(campaign, rows: list[dict[str, str]], actor=None, notifier: bool = True) -> dict[str, int]:
    """Applique le fichier au planning de la campagne et renvoie le détail de ce qui a changé.

    Lève ``ValueError`` (liste de messages) si une ligne est invalide : rien n'est alors écrit.
    """
    from chores import services
    from chores.models import Assignment, Task

    if campaign.closed:
        raise ValueError(["Cette campagne est clôturée : rouvrez-la avant d'importer un planning."])
    lignes, erreurs = _validate(campaign, rows)
    if erreurs:
        raise ValueError(erreurs)

    rapport = {"taches_creees": 0, "taches_conservees": 0, "taches_supprimees": 0,
               "attributions_creees": 0, "attributions_modifiees": 0, "attributions_conservees": 0,
               "attributions_retirees": 0, "auto_attribuees": 0, "membres_prevenus": 0, "emails": 0}
    a_notifier: dict[int, Any] = {}
    with transaction.atomic():
        taches = list(Task.objects.filter(campaign=campaign).prefetch_related("assignments"))
        disponibles = list(taches)
        reprises: set[int] = set()
        for ligne in lignes:
            tache = _trouver_tache(disponibles, ligne)
            if tache is None:
                tache = Task.objects.create(campaign=campaign, label=ligne["label"],
                                            weekday=ligne["weekday"], zone=ligne["zone"])
                rapport["taches_creees"] += 1
            else:
                disponibles.remove(tache)
                reprises.add(tache.pk)
                rapport["taches_conservees"] += 1
            attributions = list(tache.assignments.all())
            actuelle = attributions[0] if attributions else None
            if actuelle and actuelle.status in STATUTS_VERROUILLES:
                rapport["attributions_conservees"] += 1
                continue
            if tache.pk in reprises and tache.weekday != ligne["weekday"]:
                tache.weekday = ligne["weekday"]
                tache.save(update_fields=["weekday"])
            for en_trop in attributions[1:]:
                en_trop.delete()
                rapport["attributions_retirees"] += 1
            membre = ligne["member"]
            if membre is None:
                if actuelle:
                    actuelle.delete()
                    rapport["attributions_retirees"] += 1
                continue
            if actuelle is None:
                Assignment.objects.create(campaign=campaign, member=membre, week=campaign.week,
                                          weekday=ligne["weekday"], zone=ligne["zone"], task=ligne["label"],
                                          task_def=tache, status="todo")
                rapport["attributions_creees"] += 1
                a_notifier[membre.pk] = membre
                continue
            avant = (actuelle.member_id, actuelle.weekday, actuelle.zone, actuelle.task)
            apres = (membre.pk, ligne["weekday"], ligne["zone"], ligne["label"])
            if avant == apres:
                continue
            actuelle.member, actuelle.weekday = membre, ligne["weekday"]
            actuelle.zone, actuelle.task = ligne["zone"], ligne["label"]
            actuelle.save(update_fields=["member", "weekday", "zone", "task"])
            rapport["attributions_modifiees"] += 1
            a_notifier[membre.pk] = membre
        for tache in taches:
            if tache.pk in reprises:
                continue
            attributions = list(tache.assignments.all())
            if any(item.status in STATUTS_VERROUILLES for item in attributions):
                rapport["taches_conservees"] += 1
                rapport["attributions_conservees"] += 1
                continue
            # ``task_def`` passe à NULL sans supprimer l'attribution : on la retire d'abord.
            for attribution in attributions:
                attribution.delete()
            tache.delete()
            rapport["taches_supprimees"] += 1
            rapport["attributions_retirees"] += len(attributions)
        if campaign.published:
            # Comme à la publication : une tâche publiée est toujours attribuée.
            avant = set(Assignment.objects.filter(campaign=campaign).values_list("pk", flat=True))
            rapport["auto_attribuees"] = services.generate_assignments(campaign, actor)
            for attribution in (Assignment.objects.filter(campaign=campaign).exclude(pk__in=avant)
                                .select_related("member")):
                a_notifier[attribution.member_id] = attribution.member
        audit.log(actor, "chores.planning_imported", "planning_menage", campaign,
                  "Planning importé : %(creees)s tâche(s) créée(s), %(supprimees)s retirée(s), "
                  "%(modifiees)s attribution(s) modifiée(s)" % {
                      "creees": rapport["taches_creees"], "supprimees": rapport["taches_supprimees"],
                      "modifiees": rapport["attributions_modifiees"]})

    if campaign.published and notifier and a_notifier:
        result = notifications.notify_report(
            list(a_notifier.values()), "menage_assigned",
            "Ménage « %s » : votre tâche de la semaine" % notifications.short_label(campaign.label),
            "Consultez votre tâche pour %s et déposez une photo une fois faite." % campaign.label,
            url="/menage/")
        rapport["membres_prevenus"] = result["membres"]
        rapport["emails"] = result["email"]
    return rapport
