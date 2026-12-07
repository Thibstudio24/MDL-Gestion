"""Liste des tâches du planning de ménage : export CSV, import après modification.

Le fichier décrit la liste des choses à faire de la campagne, une ligne par tâche :
``Tâche ; Jour ; Lieu``. Exporté puis modifié dans un tableur, il est réimporté pour
devenir la liste des tâches de la campagne.

Règles de l'import :

* le fichier fait foi : une ligne ajoutée crée une tâche, une ligne retirée la supprime,
  un jour ou un lieu modifié met la tâche à jour ;
* rien n'est écrit si une ligne est invalide : la liste des erreurs est renvoyée ;
* les attributions (qui fait quoi, quel jour) ne sont jamais touchées : elles se gèrent
  avec « Attribuer les tâches » et « Réarranger ». Une tâche déjà attribuée n'est donc
  pas retirée, elle est conservée et signalée ; les réservations, le nombre de personnes
  et le grand ménage d'une tâche existante sont conservés.
"""
from __future__ import annotations

import csv
import io
import unicodedata
from typing import Any

from django.db import transaction

from audit import services as audit

COLONNES = ["Tâche", "Jour", "Lieu"]
MAX_LIGNES = 500
MAX_OCTETS = 1024 * 1024
ZONE_PAR_DEFAUT = "Local MDL"
#: Débuts de cellule qu'un tableur prend pour une formule.
FORMULES = ("=", "+", "-", "@")

ALIAS = {
    "tache": {"tache", "libelle", "intitule"},
    "jour": {"jour", "day"},
    "lieu": {"lieu", "zone", "place", "endroit"},
}


def _normalise(value: str) -> str:
    """« Tâche » → « tache » : comparable sans accents ni ponctuation."""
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
# Export
# --------------------------------------------------------------------------- #
def export_csv(campaign) -> str:
    """Contenu CSV de la liste des tâches : UTF-8 avec BOM et séparateur « ; » (lisible par Excel)."""
    from chores.models import Task

    tampon = io.StringIO()
    tampon.write("\ufeff")
    writer = csv.writer(tampon, delimiter=";", lineterminator="\r\n")
    writer.writerow(COLONNES)
    libelles = dict(_jours())
    for tache in Task.objects.filter(campaign=campaign):
        writer.writerow([_securise(tache.label), _securise(libelles.get(tache.weekday, "")), _securise(tache.zone)])
    return tampon.getvalue()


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
    """Lit le fichier et renvoie ses lignes non vides, normalisées (clés : tache, jour, lieu).

    Lève ``ValueError`` avec la liste des problèmes de structure (colonnes, taille, lignes).
    """
    raw = file_obj.read(MAX_OCTETS + 1)
    if len(raw) > MAX_OCTETS:
        raise ValueError(["Le fichier dépasse 1 Mo : allégez-le ou découpez la liste."])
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
                          "« Tâche » et « Jour » (et, si besoin, « Lieu »)." % ", ".join(manquantes)])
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
def _validate(rows: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Vérifie chaque ligne : libellé, jour connu, lieu."""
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
        lignes.append({"label": label, "weekday": weekday, "zone": zone})
    return lignes, erreurs


def _trouver_tache(disponibles: list, ligne: dict[str, Any]):
    """Tâche existante que décrit la ligne : même libellé, même jour et même lieu ; à défaut,
    même libellé (le jour ou le lieu a changé dans le fichier : c'est une modification)."""
    cible = _cle(ligne["label"], ligne["weekday"], ligne["zone"])
    for tache in disponibles:
        if _cle(tache.label, tache.weekday, tache.zone) == cible:
            return tache
    approchants = [tache for tache in disponibles if _nom(tache.label) == _nom(ligne["label"])]
    if not approchants:
        return None
    return min(approchants, key=lambda tache: (tache.weekday != ligne["weekday"],
                                               _nom(tache.zone) != _nom(ligne["zone"])))


def import_planning(campaign, rows: list[dict[str, str]], actor=None) -> dict[str, int]:
    """Remplace la liste des tâches de la campagne par celle du fichier.

    Lève ``ValueError`` (liste de messages) si une ligne est invalide : rien n'est alors écrit.
    Les attributions ne sont pas modifiées ; une tâche déjà attribuée n'est jamais retirée.
    """
    from chores.models import Task

    if campaign.closed:
        raise ValueError(["Cette campagne est clôturée : rouvrez-la avant d'importer une liste de tâches."])
    lignes, erreurs = _validate(rows)
    if erreurs:
        raise ValueError(erreurs)

    rapport = {"taches_creees": 0, "taches_conservees": 0, "taches_modifiees": 0,
               "taches_supprimees": 0, "taches_attribuees_conservees": 0}
    with transaction.atomic():
        disponibles = list(Task.objects.filter(campaign=campaign).prefetch_related("assignments"))
        for ligne in lignes:
            tache = _trouver_tache(disponibles, ligne)
            if tache is None:
                Task.objects.create(campaign=campaign, label=ligne["label"],
                                    weekday=ligne["weekday"], zone=ligne["zone"])
                rapport["taches_creees"] += 1
                continue
            disponibles.remove(tache)
            apres = (ligne["label"], ligne["weekday"], ligne["zone"])
            if (tache.label, tache.weekday, tache.zone) == apres:
                rapport["taches_conservees"] += 1
                continue
            tache.label, tache.weekday, tache.zone = apres
            tache.save(update_fields=["label", "weekday", "zone"])
            rapport["taches_modifiees"] += 1
        for tache in disponibles:  # tâches absentes du fichier
            if tache.assignments.exists():
                rapport["taches_attribuees_conservees"] += 1
                continue
            tache.delete()
            rapport["taches_supprimees"] += 1
        audit.log(actor, "chores.planning_imported", "planning_menage", campaign,
                  "Liste des tâches importée : %(creees)s créée(s), %(modifiees)s modifiée(s), "
                  "%(supprimees)s retirée(s)" % {
                      "creees": rapport["taches_creees"], "modifiees": rapport["taches_modifiees"],
                      "supprimees": rapport["taches_supprimees"]})
    return rapport
