"""Ménage : réservations individuelles, nombre de personnes, grand ménage, refus, équité."""
from __future__ import annotations

import io
from datetime import date, time

import pytest
from django.urls import reverse
from django.utils import timezone

from chores import modele, services
from chores.models import Assignment, ChorePreference, Response, Task, cle_tache
from tests.factories import make_campaign, make_chore_campaign, make_role, make_user

SAMEDI = date(2026, 12, 12)  # un samedi
LUNDI, MARDI, MERCREDI, JEUDI, VENDREDI, SAMEDI_CODE, DIMANCHE = 1, 2, 3, 4, 5, 6, 0


@pytest.fixture
def role(db):
    return make_role("Équipe ménage", levels={"dashboard": 1, "planning_menage": 1})


@pytest.fixture
def equipe(role):
    return [make_user("m%s@example.test" % i, role=role, first_name="Membre%s" % i, last_name="Test")
            for i in range(1, 5)]


@pytest.fixture
def planning(year):
    """Planning de la salle publié : les membres y cochent leurs créneaux disponibles."""
    return make_campaign(year, label="Planning de la salle", published=True)


@pytest.fixture
def campagne(year, role):
    """Campagne de ménage publiée, limitée à l'équipe, sans tâche."""
    campaign = make_chore_campaign(year, label="Ménage de décembre")
    campaign.roles.add(role)
    campaign.published = True
    campaign.save(update_fields=["published"])
    return campaign


def tache(campaign, label, weekday=LUNDI, zone="Local MDL", **kwargs):
    return Task.objects.create(campaign=campaign, label=label, weekday=weekday, zone=zone, **kwargs)


def creneau(planning, weekday, debut, fin):
    from plannings.models import Slot

    slot, _created = Slot.objects.get_or_create(campaign=planning, weekday=weekday, start_time=time(debut),
                                                defaults={"end_time": time(fin)})
    return slot


def disponible(member, slot, available=True):
    from plannings.models import Availability

    return Availability.objects.create(campaign=slot.campaign, member=member, slot=slot, available=available)


def present_tous_les_jours(planning, members):
    """Un créneau de 12 h à 13 h disponible chaque jour pour chaque membre."""
    for weekday in range(7):
        slot = creneau(planning, weekday, 12, 13)
        for member in members:
            disponible(member, slot)


def grand_menage(campaign, jour=SAMEDI, debut=time(14), fin=time(17)):
    campaign.grand_menage_date, campaign.grand_menage_debut, campaign.grand_menage_fin = jour, debut, fin
    campaign.save(update_fields=["grand_menage_date", "grand_menage_debut", "grand_menage_fin"])


def motif(rapport, tache_cible):
    return next(row["raison"] for row in rapport["non_attribuees"] if row["tache"].pk == tache_cible.pk)


class TestReservationIndividuelle:
    def test_tache_reservee_a_une_personne(self, campagne, equipe, planning):
        cible = tache(campagne, "Sortir les poubelles")
        cible.reserved_for.add(equipe[0])
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert list(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True)) == [equipe[0].pk]

    def test_tache_reservee_a_plusieurs_personnes(self, campagne, equipe, planning):
        cible = tache(campagne, "Décaper le foyer", max_members=2)
        cible.reserved_for.add(equipe[0], equipe[1])
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert set(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True)) == {
            equipe[0].pk, equipe[1].pk}

    def test_reservee_a_un_membre_qui_a_decline(self, campagne, equipe, planning):
        cible = tache(campagne, "Réservée")
        cible.reserved_for.add(equipe[0])
        Response.objects.create(campaign=campagne, member=equipe[0], choice="decline")
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        # la tâche ne reste pas vide pour autant : elle va à un autre membre disponible
        assert Assignment.objects.get(task_def=cible).member != equipe[0]
        row = next(row for row in services.reservations_non_honorees(campagne) if row["tache"].pk == cible.pk)
        assert row["membre"] == equipe[0] and "ne fait pas partie de la campagne" in row["raison"]

    def test_reservee_a_un_membre_hors_role(self, campagne, equipe, planning, admin):
        cible = tache(campagne, "Réservée")
        cible.reserved_for.add(admin)  # l'administrateur n'a pas le rôle coché
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != admin
        row = next(row for row in services.reservations_non_honorees(campagne) if row["tache"].pk == cible.pk)
        assert row["membre"] == admin and "ne fait pas partie de la campagne" in row["raison"]

    def test_tache_reservee_completee_par_un_tiers(self, campagne, equipe, planning):
        """Trois places, deux membres réservés : un troisième membre complète la tâche."""
        cible = tache(campagne, "Décaper le foyer", max_members=3)
        cible.reserved_for.add(equipe[0], equipe[1])
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        membres = set(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True))
        assert len(membres) == 3
        assert {equipe[0].pk, equipe[1].pk} <= membres  # les deux réservés
        assert membres - {equipe[0].pk, equipe[1].pk} <= {equipe[2].pk, equipe[3].pk}  # un tiers
        assert services.reservations_non_honorees(campagne) == []

    def test_tiers_comble_un_reserve_indisponible(self, campagne, equipe, planning):
        cible = tache(campagne, "Décaper", weekday=LUNDI, max_members=3)
        cible.reserved_for.add(equipe[0], equipe[1])
        for membre in (equipe[0], equipe[2], equipe[3]):  # equipe[1] n'est pas disponible le lundi
            disponible(membre, creneau(planning, LUNDI, 12, 13))

        services.attribuer(campagne, None)

        assert set(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True)) == {
            equipe[0].pk, equipe[2].pk, equipe[3].pk}
        row = next(row for row in services.reservations_non_honorees(campagne) if row["membre"] == equipe[1])
        assert "n'est pas disponible le lundi" in row["raison"]

    def test_reserve_qui_a_refuse_la_tache(self, campagne, equipe, planning):
        cible = tache(campagne, "Décaper", weekday=LUNDI)
        cible.reserved_for.add(equipe[0])
        present_tous_les_jours(planning, equipe)
        services.repondre(equipe[0], campagne, "accept", refused=[cible.label])

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]
        row = next(row for row in services.reservations_non_honorees(campagne) if row["membre"] == equipe[0])
        assert "a refusé cette tâche" in row["raison"]

    def test_plus_de_reserves_que_de_places(self, campagne, equipe, planning):
        cible = tache(campagne, "Décaper", weekday=LUNDI)
        cible.reserved_for.add(equipe[0], equipe[1])
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert Assignment.objects.filter(task_def=cible).count() == 1
        rows = services.reservations_non_honorees(campagne)
        assert len(rows) == 1 and "pas de place" in rows[0]["raison"]

    def test_les_reserves_sont_servis_avant_le_reste(self, campagne, equipe, planning):
        """La charge des réservations compte avant de répartir les tâches ouvertes."""
        reservee = tache(campagne, "Réservée", weekday=LUNDI)
        reservee.reserved_for.add(equipe[0])
        tache(campagne, "Ouverte A", weekday=MARDI)
        tache(campagne, "Ouverte B", weekday=JEUDI)
        present_tous_les_jours(planning, equipe)

        rapport = services.attribuer(campagne, None, seed=1)

        assert rapport["repartition"][equipe[0].pk] == 1  # jamais deux tâches
        assert sorted(rapport["repartition"].values()) == [0, 1, 1, 1]

    def test_fiche_de_campagne_signale_les_reservations_non_honorees(self, admin_client, campagne, equipe,
                                                                    planning):
        cible = tache(campagne, "Décaper", weekday=LUNDI)
        cible.reserved_for.add(equipe[0])
        for membre in equipe[1:]:  # equipe[0] n'est pas disponible le lundi
            disponible(membre, creneau(planning, LUNDI, 12, 13))
        services.attribuer(campagne, None)

        page = admin_client.get(reverse("chores:campaign_detail", args=[campagne.pk])).content.decode()

        assert "Réservations non honorées" in page
        assert "est pas disponible le lundi" in page  # le texte est échappé en HTML

    def test_reservation_par_le_formulaire(self, admin_client, campagne, equipe):
        admin_client.post(reverse("chores:task_add", args=[campagne.pk]), {
            "label": "Décaper", "weekday": "3", "zone": "Foyer", "max_members": "2", "grand_menage": "on",
            "reserved_for": [str(equipe[0].pk)]})

        cible = Task.objects.get(campaign=campagne, label="Décaper")
        assert cible.max_members == 2 and cible.grand_menage is True
        assert list(cible.reserved_for.all()) == [equipe[0]]

    def test_modification_de_tache(self, admin_client, campagne, equipe):
        cible = tache(campagne, "A")

        admin_client.post(reverse("chores:task_edit", args=[campagne.pk, cible.pk]), {
            "label": "A modifié", "weekday": "4", "zone": "Hall", "max_members": "3",
            "reserved_for": [str(equipe[1].pk)]})

        cible.refresh_from_db()
        assert (cible.label, cible.weekday, cible.zone, cible.max_members, cible.grand_menage) == (
            "A modifié", 4, "Hall", 3, False)
        assert list(cible.reserved_for.all()) == [equipe[1]]


class TestNombreDePersonnes:
    def test_plusieurs_personnes_par_tache(self, campagne, equipe, planning):
        cible = tache(campagne, "Balayer", max_members=3)
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        membres = list(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True))
        assert len(membres) == 3 and len(set(membres)) == 3

    def test_pas_plus_que_de_membres_eligibles(self, campagne, equipe, planning):
        cible = tache(campagne, "Balayer", max_members=3)
        present_tous_les_jours(planning, equipe[:2])

        rapport = services.attribuer(campagne, None)

        assert Assignment.objects.filter(task_def=cible).count() == 2
        row = next(row for row in rapport["non_attribuees"] if row["tache"].pk == cible.pk)
        assert row["manque"] == 1 and "l'ont déjà" in row["raison"]

    def test_les_attributions_existantes_comptent(self, campagne, equipe, planning):
        cible = tache(campagne, "Balayer", max_members=2)
        Assignment.objects.create(campaign=campagne, member=equipe[0], task=cible.label, task_def=cible,
                                  weekday=cible.weekday, week=campagne.week)
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert Assignment.objects.filter(task_def=cible).count() == 2

    def test_une_tache_n_est_jamais_donnee_deux_fois_a_la_meme_personne(self, campagne, equipe, planning):
        cible = tache(campagne, "Balayer", max_members=4)
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None)

        assert Assignment.objects.filter(task_def=cible).count() == 4


class TestGrandMenage:
    def test_seuls_les_disponibles_sur_la_plage(self, campagne, equipe, planning):
        grand_menage(campagne)
        cible = tache(campagne, "Décaper le foyer", weekday=MERCREDI, grand_menage=True, max_members=2)
        present_tous_les_jours(planning, equipe)  # samedi 12 h–13 h : hors de la plage
        disponible(equipe[0], creneau(planning, SAMEDI_CODE, 14, 15))  # chevauche
        disponible(equipe[1], creneau(planning, SAMEDI_CODE, 16, 18))  # chevauche
        disponible(equipe[2], creneau(planning, SAMEDI_CODE, 17, 18))  # commence à la fin : non
        disponible(equipe[3], creneau(planning, VENDREDI, 14, 17))  # pas le bon jour

        services.attribuer(campagne, None)

        assert set(Assignment.objects.filter(task_def=cible).values_list("member_id", flat=True)) == {
            equipe[0].pk, equipe[1].pk}

    def test_jour_et_heures_de_l_attribution(self, campagne, equipe, planning):
        grand_menage(campagne)
        cible = tache(campagne, "Décaper", weekday=MERCREDI, grand_menage=True)
        disponible(equipe[0], creneau(planning, SAMEDI_CODE, 14, 15))

        services.attribuer(campagne, None)

        attribution = Assignment.objects.get(task_def=cible)
        assert attribution.weekday == SAMEDI_CODE and attribution.grand_menage is True
        assert "grand ménage" in attribution.periode_label and "14:00" in attribution.periode_label

    def test_tache_de_tous_les_jours_sur_les_jours_disponibles(self, campagne, equipe, planning):
        cible = tache(campagne, "Vider les poubelles", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))
        disponible(equipe[1], creneau(planning, MARDI, 12, 13))  # pas le lundi

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member == equipe[0]

    def test_un_creneau_decoche_ne_compte_pas(self, campagne, equipe, planning):
        cible = tache(campagne, "Vider les poubelles", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13), available=False)

        rapport = services.attribuer(campagne, None)

        assert not Assignment.objects.filter(task_def=cible).exists()
        assert "aucun membre disponible le lundi" in motif(rapport, cible)

    def test_personne_sans_reponse_au_planning(self, campagne, equipe, planning):
        cible = tache(campagne, "Vider les poubelles", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))

        rapport = services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member == equipe[0]
        assert rapport["source"] == "planning"

    def test_grand_menage_non_defini_bloque(self, campagne, equipe, planning):
        tache(campagne, "Décaper", grand_menage=True)

        with pytest.raises(ValueError, match="grand ménage"):
            services.attribuer(campagne, None)

        assert Assignment.objects.count() == 0

    def test_sans_planning_la_disponibilite_n_est_pas_verifiee(self, campagne, equipe):
        grand_menage(campagne)
        cible = tache(campagne, "Décaper", weekday=MERCREDI, grand_menage=True, max_members=len(equipe))

        rapport = services.attribuer(campagne, None)

        assert rapport["source"] == "declare"
        assert Assignment.objects.filter(task_def=cible).count() == len(equipe)

    def test_grand_menage_change_recale_les_attributions(self, campagne, equipe, planning):
        grand_menage(campagne)
        cible = tache(campagne, "Décaper", weekday=MERCREDI, grand_menage=True)
        disponible(equipe[0], creneau(planning, SAMEDI_CODE, 14, 15))
        services.attribuer(campagne, None)

        services.definir_grand_menage(campagne, date(2026, 12, 13), time(9), time(12), None, None)

        assert Assignment.objects.get(task_def=cible).weekday == DIMANCHE
        assert "dimanche 13/12/2026" in campagne.grand_menage_label

    def test_retard_au_jour_du_grand_menage(self, campagne, equipe):
        grand_menage(campagne)
        attribution = Assignment.objects.create(campaign=campagne, member=equipe[0], task="Décaper",
                                                weekday=SAMEDI_CODE, week=campagne.week, grand_menage=True)
        assert attribution.is_late is (timezone.localdate() > SAMEDI)


class TestRefus:
    def test_trois_refus_au_plus(self, campagne, equipe):
        tasks = [tache(campagne, "T%s" % i, weekday=i + 1) for i in range(4)]

        with pytest.raises(ValueError, match="au plus 3"):
            services.repondre(equipe[0], campagne, "accept", refused=[t.label for t in tasks])

        assert Response.objects.count() == 0 and ChorePreference.objects.count() == 0

    def test_tache_refusee_jamais_attribuee(self, campagne, equipe, planning):
        cible = tache(campagne, "Nettoyer les toilettes", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))
        services.repondre(equipe[0], campagne, "accept", refused=[cible.label])

        rapport = services.attribuer(campagne, None)

        assert not Assignment.objects.filter(task_def=cible).exists()
        assert "refusé" in motif(rapport, cible)

    def test_tache_refusee_va_a_un_autre(self, campagne, equipe, planning):
        cible = tache(campagne, "Nettoyer les toilettes", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)
        services.repondre(equipe[0], campagne, "accept", refused=[cible.label])

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_refus_vaut_pour_tous_les_jours(self, campagne, equipe, planning):
        """« Passer le balai » refusé le lundi ne doit pas être attribué le jeudi non plus."""
        lundi = tache(campagne, "Passer le balai", weekday=LUNDI)
        jeudi = tache(campagne, "Passer le balai", weekday=JEUDI)
        present_tous_les_jours(planning, equipe)
        services.repondre(equipe[0], campagne, "accept", refused=[lundi.label])

        services.attribuer(campagne, None)

        assert not Assignment.objects.filter(task_def__in=[lundi, jeudi], member=equipe[0]).exists()
        assert Assignment.objects.filter(task_def=lundi).count() == 1
        assert Assignment.objects.filter(task_def=jeudi).count() == 1

    def test_refus_vaut_aussi_pour_le_grand_menage(self, campagne, equipe, planning):
        grand_menage(campagne)
        cible = tache(campagne, "Vider les poubelles", weekday=MERCREDI, grand_menage=True)
        for membre in equipe:
            disponible(membre, creneau(planning, SAMEDI_CODE, 14, 15))
        services.repondre(equipe[0], campagne, "accept", refused=[cible.label])

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_meme_tache_deux_jours_ne_compte_qu_un_refus(self, campagne, equipe):
        tache(campagne, "Passer le balai", weekday=LUNDI)
        tache(campagne, "Passer le balai", weekday=JEUDI)
        tache(campagne, "Vider les poubelles", weekday=LUNDI)
        tache(campagne, "Laver les vitres", weekday=LUNDI)

        services.repondre(equipe[0], campagne, "accept",
                          refused=["Passer le balai", "Passer le balai", "Vider les poubelles",
                                   "Laver les vitres"])

        assert ChorePreference.objects.get(member=equipe[0]).refused_keys == [
            "passerlebalai", "viderlespoubelles", "laverlesvitres"]

    def test_casse_et_accents_sans_importance(self, campagne, equipe, planning):
        cible = tache(campagne, "Passer le balai", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)
        services.repondre(equipe[0], campagne, "accept", refused=["passer  le BALAI"])

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_ancien_identifiant_encore_accepte(self, campagne, equipe, planning):
        """Une réponse enregistrée avec l'identifiant d'une tâche reste comprise."""
        cible = tache(campagne, "Passer le balai", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)
        services.repondre(equipe[0], campagne, "accept", refused=[cible.pk])

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_migration_convertit_les_identifiants(self, campagne, equipe):
        import importlib

        from django.apps import apps as registre

        migration = importlib.import_module("chores.migrations.0005_refus_par_libelle")
        cible = tache(campagne, "Passer le balai", weekday=LUNDI)
        pref = ChorePreference.objects.create(campaign=campagne, member=equipe[0], refused=str(cible.pk))

        migration.identifiants_vers_cles(registre, None)

        pref.refresh_from_db()
        assert pref.refused_keys == ["passerlebalai"]

    def test_refus_par_la_page(self, client, campagne, equipe):
        tasks = [tache(campagne, "T%s" % i, weekday=i + 1) for i in range(4)]
        client.force_login(equipe[0])
        donnees = {"campaign": campagne.pk, "choice": "accept", "avec_refus": "1"}

        trop = client.post(reverse("chores:respond"),
                           {**donnees, "refused": [cle_tache(t.label) for t in tasks]}, follow=True)
        assert any("au plus 3" in str(message) for message in trop.context["messages"])
        assert ChorePreference.objects.count() == 0

        client.post(reverse("chores:respond"), {**donnees, "refused": [cle_tache(t.label) for t in tasks[:3]]})
        assert ChorePreference.objects.get(member=equipe[0]).refused_keys == [cle_tache(t.label) for t in tasks[:3]]

    def test_les_refus_d_une_autre_campagne_sont_ignores(self, campagne, equipe):
        tasks = [tache(campagne, "T%s" % i, weekday=i + 1) for i in range(3)]

        services.repondre(equipe[0], campagne, "accept", refused=[t.label for t in tasks] + ["9999"])

        assert ChorePreference.objects.get(member=equipe[0]).refused_keys == [cle_tache(t.label) for t in tasks]

    def test_page_membre_une_case_par_tache(self, client, campagne, equipe):
        tache(campagne, "Passer le balai", weekday=LUNDI)
        tache(campagne, "Passer le balai", weekday=JEUDI)
        tache(campagne, "Vider les poubelles", weekday=LUNDI)
        client.force_login(equipe[0])

        page = client.get(reverse("chores:chores_list")).content.decode()

        assert page.count('name="refused"') == 2  # une case par tâche, pas par jour
        assert "lundi, jeudi" in page and "toute la semaine" in page


class TestEquite:
    def test_repartition_equilibree(self, campagne, equipe, planning):
        for index in range(8):
            tache(campagne, "T%s" % index, weekday=(index % 5) + 1)
        present_tous_les_jours(planning, equipe)

        rapport = services.attribuer(campagne, None, seed=1)

        assert sorted(rapport["repartition"].values()) == [2, 2, 2, 2]

    def test_le_moins_charge_d_abord(self, campagne, equipe, planning):
        cible = tache(campagne, "A", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)
        Assignment.objects.create(campaign=campagne, member=equipe[0], task="Avant", weekday=LUNDI,
                                  week=campagne.week)

        services.attribuer(campagne, None, seed=1)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_puis_le_moins_charge_ce_jour_la(self, campagne, equipe, planning):
        for index in range(4):
            tache(campagne, "Lundi %s" % index, weekday=LUNDI)
        for index in range(2):
            tache(campagne, "Mardi %s" % index, weekday=MARDI)
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None, seed=1)

        par_membre: dict = {}
        for attribution in Assignment.objects.all():
            par_membre.setdefault(attribution.member_id, []).append(attribution.weekday)
        assert len(par_membre) == 4  # tout le monde est servi
        assert all(len(jours) == len(set(jours)) for jours in par_membre.values())  # jamais deux tâches le même jour

    def test_annee_scolaire_comme_arbitre(self, year, role, equipe, planning, campagne):
        precedente = make_chore_campaign(year, label="Ménage précédent")
        precedente.roles.add(role)
        for _ in range(2):
            Assignment.objects.create(campaign=precedente, member=equipe[0], task="Avant", weekday=LUNDI,
                                      week=precedente.week)
        cible = tache(campagne, "A", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)

        services.attribuer(campagne, None, seed=1)

        assert Assignment.objects.get(task_def=cible).member != equipe[0]

    def test_les_taches_contraintes_sont_servies_en_premier(self, campagne, equipe, planning):
        """Le lundi, un seul membre est disponible : il doit garder sa place pour la tâche du lundi."""
        lundi = tache(campagne, "Lundi", weekday=LUNDI)
        autres = [tache(campagne, "Jour %s" % jour, weekday=jour) for jour in (MARDI, MERCREDI, JEUDI, VENDREDI)]
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))
        present_tous_les_jours(planning, equipe[1:])

        services.attribuer(campagne, None, seed=1)

        assert Assignment.objects.get(task_def=lundi).member == equipe[0]
        assert Assignment.objects.filter(task_def__in=autres).count() == 4


class TestPlanningDeReference:
    def test_le_plus_recent_publie_de_l_annee(self, year, campagne, equipe, planning):
        ancien = make_campaign(year, label="Ancien planning", published=True,
                               start_date=date(2026, 9, 1), end_date=date(2026, 9, 15))
        cible = tache(campagne, "A", weekday=LUNDI)
        disponible(equipe[0], creneau(ancien, LUNDI, 12, 13))  # l'ancien planning ne compte pas

        services.attribuer(campagne, None)

        assert not Assignment.objects.filter(task_def=cible).exists()

    def test_planning_choisi_sur_la_campagne(self, year, campagne, equipe, planning):
        ancien = make_campaign(year, label="Ancien planning", published=True,
                               start_date=date(2026, 9, 1), end_date=date(2026, 9, 15))
        campagne.planning = ancien
        campagne.save(update_fields=["planning"])
        cible = tache(campagne, "A", weekday=LUNDI)
        disponible(equipe[0], creneau(ancien, LUNDI, 12, 13))

        services.attribuer(campagne, None)

        assert Assignment.objects.get(task_def=cible).member == equipe[0]

    def test_planning_non_publie_ignore(self, year, campagne, equipe):
        brouillon = make_campaign(year, label="Brouillon")
        campagne.planning = brouillon
        campagne.save(update_fields=["planning"])
        cible = tache(campagne, "A", weekday=LUNDI)
        disponible(equipe[0], creneau(brouillon, LUNDI, 12, 13))

        rapport = services.attribuer(campagne, None)

        assert rapport["source"] == "declare" and rapport["planning"] is None
        assert Assignment.objects.filter(task_def=cible).count() == 1  # sans planning : pas de filtre


class TestFluxPublicationAttribution:
    def test_publier_puis_attribuer(self, admin_client, year, role, equipe, planning):
        campaign = make_chore_campaign(year, label="Ménage")
        campaign.roles.add(role)
        tache(campaign, "A", weekday=LUNDI)
        present_tous_les_jours(planning, equipe)

        admin_client.post(reverse("chores:publish", args=[campaign.pk]))
        assert Assignment.objects.count() == 0

        admin_client.post(reverse("chores:assign", args=[campaign.pk]))
        assert Assignment.objects.count() == 1

    def test_message_pour_les_taches_sans_volontaire(self, admin_client, campagne, equipe, planning):
        tache(campagne, "A", weekday=LUNDI)
        creneau(planning, LUNDI, 12, 13)  # personne n'est disponible

        response = admin_client.post(reverse("chores:assign", args=[campagne.pk]), follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("n'a pas pu être attribuée" in texte and "aucun membre disponible le lundi" in texte
                   for texte in textes)

    def test_attribution_bloquee_par_un_grand_menage_non_defini(self, admin_client, campagne, equipe):
        tache(campagne, "Décaper", grand_menage=True)

        response = admin_client.post(reverse("chores:assign", args=[campagne.pk]), follow=True)

        assert any("grand ménage" in str(message) for message in response.context["messages"])
        assert Assignment.objects.count() == 0

    def test_reattribuer_garde_les_taches_faites(self, campagne, equipe, planning):
        premiere, seconde = tache(campagne, "A", weekday=LUNDI), tache(campagne, "B", weekday=MARDI)
        present_tous_les_jours(planning, equipe)
        services.attribuer(campagne, None, seed=1)
        faite = Assignment.objects.get(task_def=premiere)
        faite.status = "done"
        faite.save(update_fields=["status"])

        services.reattribuer(campagne, None, seed=2)

        assert Assignment.objects.filter(pk=faite.pk).exists()
        assert Assignment.objects.filter(task_def=seconde).count() == 1
        assert Assignment.objects.count() == 2

    def test_reattribuer_par_la_page(self, admin_client, campagne, equipe, planning):
        tache(campagne, "A", weekday=LUNDI)
        tache(campagne, "B", weekday=MARDI)
        present_tous_les_jours(planning, equipe)
        services.attribuer(campagne, None, seed=1)
        Assignment.objects.filter(task="A").update(status="done")

        admin_client.post(reverse("chores:reattribute", args=[campagne.pk]))

        assert Assignment.objects.filter(task="A", status="done").count() == 1  # la tâche faite reste
        assert Assignment.objects.filter(task="B", status="todo").count() == 1  # l'autre est recalculée

    def test_attribution_notifie_avec_le_detail(self, campagne, equipe, planning):
        from notifications.models import Notification

        grand_menage(campagne)
        tache(campagne, "Décaper", weekday=MERCREDI, grand_menage=True)
        disponible(equipe[0], creneau(planning, SAMEDI_CODE, 14, 15))

        rapport = services.attribuer(campagne, None)
        services.notifier_attribution(campagne, rapport)

        notification = Notification.objects.get(user=equipe[0], kind="menage_assigned")
        assert "Décaper" in notification.body and "grand ménage" in notification.body


class TestPages:
    def test_fiche_de_campagne(self, admin_client, campagne, equipe, planning):
        grand_menage(campagne)
        cible = tache(campagne, "Décaper", weekday=MERCREDI, grand_menage=True, max_members=2)
        cible.reserved_for.add(equipe[0])
        present_tous_les_jours(planning, equipe)  # personne n'est disponible sur la plage du grand ménage

        page = admin_client.get(reverse("chores:campaign_detail", args=[campagne.pk])).content.decode()

        assert "Grand ménage et disponibilités" in page
        assert planning.label in page
        assert "Attribuer les tâches" in page
        assert "Tâches non attribuées" in page
        assert "aucun membre disponible pendant le grand ménage" in page
        assert equipe[0].get_full_name() in page

    def test_formulaire_du_grand_menage(self, admin_client, campagne):
        admin_client.post(reverse("chores:campaign_grand_menage", args=[campagne.pk]), {
            "grand_menage_date": "2026-12-12", "grand_menage_debut": "14:00", "grand_menage_fin": "17:00"})

        campagne.refresh_from_db()
        assert campagne.grand_menage_defini and campagne.grand_menage_date == SAMEDI
        assert "samedi 12/12/2026, 14:00–17:00" == campagne.grand_menage_label

    def test_grand_menage_incomplet_refuse(self, admin_client, campagne):
        response = admin_client.post(reverse("chores:campaign_grand_menage", args=[campagne.pk]), {
            "grand_menage_date": "2026-12-12", "grand_menage_debut": "14:00", "grand_menage_fin": ""}, follow=True)

        campagne.refresh_from_db()
        assert not campagne.grand_menage_defini
        assert any("heure de fin" in str(message) for message in response.context["messages"])

    def test_heure_de_fin_avant_le_debut(self, admin_client, campagne):
        response = admin_client.post(reverse("chores:campaign_grand_menage", args=[campagne.pk]), {
            "grand_menage_date": "2026-12-12", "grand_menage_debut": "17:00", "grand_menage_fin": "14:00"}, follow=True)

        campagne.refresh_from_db()
        assert not campagne.grand_menage_defini
        assert any("suivre" in str(message) for message in response.context["messages"])

    def test_page_membre_annonce_les_disponibilites(self, client, campagne, equipe, planning):
        grand_menage(campagne)
        tache(campagne, "A", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))
        client.force_login(equipe[0])

        page = client.get(reverse("chores:chores_list")).content.decode()

        assert planning.label in page and "vous êtes disponible lundi" in page
        assert "vous n'êtes pas disponible" in page  # grand ménage
        assert 'name="refused"' in page and "trois tâches" in page
        assert "js/menage.js" in page

    def test_page_membre_sans_reponse_au_planning(self, client, campagne, equipe, planning):
        tache(campagne, "A", weekday=LUNDI)
        client.force_login(equipe[0])

        page = client.get(reverse("chores:chores_list")).content.decode()

        assert "vous n'avez coché aucun créneau" in page

    def test_page_membre_sans_planning(self, client, campagne, equipe):
        tache(campagne, "A", weekday=LUNDI)
        client.force_login(equipe[0])

        page = client.get(reverse("chores:chores_list")).content.decode()

        assert 'name="days"' in page and "Aucun planning de la salle" in page

    def test_rearrangement_signale_un_membre_indisponible(self, admin_client, campagne, equipe, planning):
        cible = tache(campagne, "A", weekday=LUNDI)
        disponible(equipe[0], creneau(planning, LUNDI, 12, 13))
        services.attribuer(campagne, None)
        attribution = Assignment.objects.get(task_def=cible)

        response = admin_client.post(reverse("chores:reassign", args=[attribution.pk]),
                                     {"member": equipe[1].pk, "weekday": str(LUNDI)}, follow=True)

        assert any("n'est pas disponible le lundi" in str(message) for message in response.context["messages"])

    def test_rearrangement_refuse_un_doublon(self, admin_client, campagne, equipe, planning):
        cible = tache(campagne, "A", weekday=LUNDI, max_members=2)
        present_tous_les_jours(planning, equipe)
        services.attribuer(campagne, None)
        premiere, seconde = Assignment.objects.filter(task_def=cible)[:2]

        response = admin_client.post(reverse("chores:reassign", args=[premiere.pk]),
                                     {"member": seconde.member_id, "weekday": str(LUNDI)}, follow=True)

        assert any("a déjà cette tâche" in str(message) for message in response.context["messages"])


class TestImportCSV:
    def test_import_preserve_reservations_et_grand_menage(self, campagne, equipe, admin):
        cible = tache(campagne, "Cuisine", weekday=LUNDI, zone="Cuisine", max_members=3, grand_menage=True)
        cible.reserved_for.add(equipe[0])

        modele.import_planning(campagne, modele.read_rows(io.StringIO(
            "Tâche;Jour;Lieu\nCuisine;mardi;Cuisine\nNeuve;jeudi;Hall\n")), admin)

        cible.refresh_from_db()
        assert (cible.weekday, cible.max_members, cible.grand_menage) == (MARDI, 3, True)
        assert list(cible.reserved_for.all()) == [equipe[0]]
        neuve = Task.objects.get(campaign=campagne, label="Neuve")
        assert neuve.max_members == 1 and neuve.grand_menage is False and not neuve.reserved_for.exists()
