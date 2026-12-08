"""Disponibilités des membres pour le ménage, d'après le planning de la salle.

Une tâche de tous les jours va à un membre disponible ce jour-là ; une tâche du grand
ménage à un membre disponible pendant la plage du grand ménage. « Disponible » veut dire
ici : avoir coché au moins un créneau dans le planning de la salle de référence.

Sans planning de la salle publié pour l'année, on retombe sur les jours déclarés dans la
campagne (ancien fonctionnement : vide = tous les jours) et le grand ménage n'est pas filtré.
"""
from __future__ import annotations

from typing import Any

#: Ordre d'affichage des jours (lundi → dimanche), comme ``chores.models.DAYS``.
JOURS = (1, 2, 3, 4, 5, 6, 0)


def planning_reference(campaign):
    """Campagne du planning de la salle qui fait foi pour les disponibilités.

    Celle choisie sur la campagne si elle est encore publiée ; sinon la plus récente publiée
    de la même année scolaire. ``None`` : aucun planning de la salle exploitable.
    """
    from plannings.models import Campaign as PlanningCampaign

    if campaign.planning_id and campaign.planning.published:
        return campaign.planning
    return (PlanningCampaign.objects.filter(year_id=campaign.year_id, published=True)
            .order_by("-start_date", "-pk").first())


def _creneaux_disponibles(planning) -> dict[int, dict[int, list[tuple]]]:
    """Créneaux cochés comme disponibles : {membre: {jour: [(début, fin), …]}}."""
    from plannings.models import Availability

    reponses: dict[int, dict[int, list[tuple]]] = {}
    lignes = Availability.objects.filter(campaign=planning, available=True).values_list(
        "member_id", "slot__weekday", "slot__start_time", "slot__end_time")
    for membre_id, jour, debut, fin in lignes:
        reponses.setdefault(membre_id, {}).setdefault(jour, []).append((debut, fin))
    return reponses


def disponibilites(campaign, members) -> dict[str, Any]:
    """Disponibilités retenues pour l'attribution, pour les membres donnés.

    ``source`` :
      * « planning » : jours et grand ménage lus dans le planning de la salle ;
      * « declare » : pas de planning de la salle publié, les jours déclarés dans la campagne
        font foi (vide = tous les jours) et le grand ménage n'est pas filtré.

    ``jours`` : {membre: ensemble des jours disponibles} ; ``grand_menage`` : {membre: bool}
    quand la plage du grand ménage est définie et le planning connu, sinon ``None``.
    """
    from chores.models import ChorePreference, code_jour

    planning = planning_reference(campaign)
    if planning is not None:
        creneaux = _creneaux_disponibles(planning)
        jours = {membre.pk: set(creneaux.get(membre.pk, {})) for membre in members}
        grand_menage = None
        if campaign.grand_menage_defini:
            jour = code_jour(campaign.grand_menage_date)
            debut, fin = campaign.grand_menage_debut, campaign.grand_menage_fin
            grand_menage = {
                membre.pk: any(start < fin and end > debut
                               for start, end in creneaux.get(membre.pk, {}).get(jour, ()))
                for membre in members
            }
        return {"source": "planning", "planning": planning, "jours": jours, "grand_menage": grand_menage}
    declares = {pref.member_id: pref.days_list
                for pref in ChorePreference.objects.filter(campaign=campaign, member__in=members)}
    jours = {membre.pk: set(declares[membre.pk]) if declares.get(membre.pk) else set(JOURS)
             for membre in members}
    return {"source": "declare", "planning": None, "jours": jours, "grand_menage": None}


def resume_membre(campaign, member) -> dict[str, Any]:
    """Ce que l'attribution retient pour ce membre, pour l'afficher sur sa page."""
    dispos = disponibilites(campaign, [member])
    planning = dispos["planning"]
    a_repondu = False
    if planning is not None:
        from plannings.models import Availability

        a_repondu = Availability.objects.filter(campaign=planning, member=member).exists()
    grand_menage = dispos["grand_menage"]
    from chores.models import DAYS

    labels = dict(DAYS)
    jours = [jour for jour in JOURS if jour in dispos["jours"].get(member.pk, ())]
    return {
        "source": dispos["source"],
        "planning": planning,
        "jours": jours,
        "jours_labels": [str(labels[jour]) for jour in jours],
        "grand_menage": None if grand_menage is None else bool(grand_menage.get(member.pk, False)),
        "a_repondu": a_repondu,
    }
