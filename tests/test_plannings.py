"""Planning de la salle : campagnes, créneaux, réponses, couverture, clôture."""
from __future__ import annotations

from datetime import time

import pytest
from django.utils import timezone

from plannings import services
from plannings.models import Availability, Slot


class TestAjoutCreneau:
    def test_creation_accepte_une_heure_et_str_fonctionne(self, admin_client, campaign):
        campaign.published = False
        campaign.save(update_fields=["published"])
        response = admin_client.post("/planning/%d/creneaux/ajouter/" % campaign.pk, {
            "weekday": "1", "start_time": "12:00", "end_time": "13:00",
            "capacity": "2", "label": "Permanence",
        })

        assert response.status_code == 302
        slot = Slot.objects.get(campaign=campaign)
        assert str(slot) == "Lundi 12:00–13:00"

    def test_fin_inferieure_ou_egale_au_debut_est_refusee_avec_message(self, admin_client, campaign):
        campaign.published = False
        campaign.save(update_fields=["published"])
        response = admin_client.post("/planning/%d/creneaux/ajouter/" % campaign.pk, {
            "weekday": "1", "start_time": "12:00", "end_time": "12:00",
            "capacity": "2", "label": "Permanence",
        }, follow=True)

        assert response.status_code == 200
        assert Slot.objects.filter(campaign=campaign).count() == 0
        assert any("postérieure" in str(message) for message in response.context["messages"])

    def test_campagne_cloturee_refuse_l_ajout(self, admin_client, campaign):
        campaign.closed = True
        campaign.save(update_fields=["closed"])

        response = admin_client.post("/planning/%d/creneaux/ajouter/" % campaign.pk, {
            "weekday": "1", "start_time": "12:00", "end_time": "13:00",
            "capacity": "2", "label": "Permanence",
        }, follow=True)

        assert response.status_code == 200
        assert Slot.objects.filter(campaign=campaign).count() == 0
        assert any("clôturée" in str(message) for message in response.context["messages"])

    def test_capacite_zero_est_refusee_sans_500(self, admin_client, campaign):
        campaign.published = False
        campaign.save(update_fields=["published"])
        response = admin_client.post("/planning/%d/creneaux/ajouter/" % campaign.pk, {
            "weekday": "1", "start_time": "12:00", "end_time": "13:00",
            "capacity": "0", "label": "Permanence",
        }, follow=True)
        assert response.status_code == 200
        assert Slot.objects.filter(campaign=campaign).count() == 0


@pytest.fixture
def slots(campaign):
    from plannings.views import _default_slots

    _default_slots(campaign)
    return list(Slot.objects.filter(campaign=campaign))


class TestCampagne:
    def test_campagne_ouverte_aux_dates_prevues(self, campaign):
        assert campaign.is_open is True

    def test_campagne_non_publiee_nest_pas_ouverte(self, campaign):
        campaign.published = False
        campaign.save(update_fields=["published"])
        assert campaign.is_open is False

    def test_campagne_cloturee_refuse_les_reponses(self, campaign, member):
        campaign.published = True
        campaign.closed = True
        campaign.save()
        with pytest.raises(ValueError):
            services.save_availability(member, campaign, Slot.objects.create(campaign=campaign, weekday=1,
                                                                             start_time="12:00",
                                                                             end_time="13:00"), "yes")

    def test_statistiques_sans_reponse(self, campaign, slots):
        stats = services.campaign_stats(campaign)
        assert stats["answered"] == 0
        assert stats["reponse_pct"] == 0
        assert stats["gaps"] == len(slots)

    def test_reponse_fait_monter_le_taux(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], "yes")
        stats = services.campaign_stats(campaign)
        assert stats["answered"] == 1
        assert stats["reponse_pct"] > 0

    def test_un_creneau_couvert_nest_plus_en_manque(self, campaign, slots, member):
        slot = slots[0]
        slot.capacity = 1
        slot.save(update_fields=["capacity"])
        services.save_availability(member, campaign, slot, "yes")
        stats = services.campaign_stats(campaign)
        assert stats["coverage"][slot.pk]["covered"] is True

    def test_si_besoin_ne_compte_pas_comme_gerant(self, campaign, slots, member):
        slot = slots[0]
        services.save_availability(member, campaign, slot, "maybe")
        stats = services.campaign_stats(campaign)
        assert stats["coverage"][slot.pk]["managers"] == 0

    def test_grille_par_jour(self, campaign, slots):
        days = services.by_day(campaign)
        assert len(days) == len(slots)
        assert {row["label"] for row in days}


class TestReponses:
    def test_une_seule_reponse_par_membre_et_creneau(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], "yes")
        services.save_availability(member, campaign, slots[0], "no")
        assert Availability.objects.filter(campaign=campaign, member=member, slot=slots[0]).count() == 1
        assert Availability.objects.get(slot=slots[0], member=member).choice == "no"

    def test_note_conservee(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], "yes", "jusqu'à 12 h 30")
        assert Availability.objects.get(slot=slots[0]).note == "jusqu'à 12 h 30"


class TestPublication:
    def test_publication_notifie_les_membres(self, year, admin, member):
        from notifications.models import Notification
        from tests.factories import make_campaign

        draft = make_campaign(year, label="Brouillon")
        services.publish(draft, admin)
        draft.refresh_from_db()
        assert draft.published is True
        assert Notification.objects.filter(user=member, kind="planning_published").exists()

    def test_publication_deja_faite_ne_renotifie_pas(self, campaign, admin, member):
        from notifications.models import Notification

        services.publish(campaign, admin)
        assert not Notification.objects.filter(user=member, kind="planning_published").exists()

    def test_rappel_aux_seuls_non_repondants(self, campaign, slots, admin, member):
        services.publish(campaign, admin)
        services.save_availability(member, campaign, slots[0], "yes")
        from notifications.models import Notification

        Notification.objects.all().delete()
        assert services.send_reminder(campaign, admin) >= 1
        assert not Notification.objects.filter(user=member, kind="campaign_deadline").exists()

    def test_cloture_automatique_des_campagnes_expirees(self, campaign, slots):
        campaign.published = True
        campaign.end_date = timezone.localdate() - timezone.timedelta(days=1)
        campaign.save()
        assert services.close_expired_campaigns() == 1
        campaign.refresh_from_db()
        assert campaign.closed is True


class TestGeneration:
    def test_formulaire_reprend_reglages_salle_et_duree_campagne(self, campaign):
        from core.models import Setting
        from plannings.forms import SlotGeneratorForm

        Setting.update_section("salle", {
            "jour_debut": 2, "jour_fin": 4, "day_start": "09:00", "day_end": "17:00",
            "pas_minutes": 45, "soir_debut": "18:30", "soir_fin": "20:30",
        })
        campaign.slot_duration = 30
        form = SlotGeneratorForm(campaign=campaign)
        assert form["weekdays"].value() == ["2", "3", "4"]
        assert form["start"].value() == "09:00"
        assert form["end"].value() == "17:00"
        assert form["pas"].value() == 30
        assert form["soir_start"].value() == "18:30"
        assert form["soir_end"].value() == "20:30"

    def test_plage_sur_deux_jours_cree_huit_creneaux_avec_bornes_exactes(self, campaign):
        result = services.generate_slots(
            campaign, weekdays=[1, 3], start=time(12), end=time(14), pas=30,
            capacity=2, label="Permanence",
        )
        assert result["total"] == 8
        assert {slot.weekday for slot in result["crees"]} == {1, 3}
        assert all(
            (slot.end_time.hour * 60 + slot.end_time.minute) -
            (slot.start_time.hour * 60 + slot.start_time.minute) == 30
            for slot in result["crees"]
        )
        assert min(slot.start_time for slot in result["crees"]) == time(12)
        assert max(slot.end_time for slot in result["crees"]) == time(14)

    def test_residu_incomplet_est_ignore_et_signale(self, campaign):
        result = services.generate_slots(
            campaign, weekdays=[1], start=time(12), end=time(13, 25), pas=30,
            capacity=1, label="Permanence",
        )
        assert result["total"] == 2
        assert result["trous"] == [{"weekday": 1, "minutes": 25, "label": "Permanence"}]
        assert max(slot.end_time for slot in result["crees"]) == time(13)

    def test_pause_saute_tout_creneau_qui_la_chevauche(self, campaign):
        result = services.generate_slots(
            campaign, weekdays=[1], start=time(12), end=time(14), pas=30,
            capacity=1, label="Permanence", pause=(time(12, 30), time(13, 30)),
        )
        assert time(12, 30) not in {slot.start_time for slot in result["crees"]}
        assert sum(item["reason"] == "pause" for item in result["ignores"]) == 2

    def test_double_generation_ne_cree_pas_de_doublons(self, campaign):
        kwargs = dict(weekdays=[1, 3], start=time(12), end=time(14), pas=30,
                      capacity=2, label="Permanence")
        assert services.generate_slots(campaign, **kwargs)["total"] == 8
        second = services.generate_slots(campaign, **kwargs)
        assert second["total"] == 0
        assert len(second["ignores"]) == 8

    def test_remplacement_exige_confirmation_si_des_reponses_seront_perdues(self, campaign, member):
        slot = Slot.objects.create(campaign=campaign, weekday=1, start_time=time(12), end_time=time(13))
        services.save_availability(member, campaign, slot, "yes")
        kwargs = dict(weekdays=[1], start=time(13), end=time(14), pas=30,
                      capacity=1, label="Permanence", mode="remplacer")
        with pytest.raises(ValueError, match="réponse"):
            services.generate_slots(campaign, **kwargs)
        result = services.generate_slots(campaign, **kwargs, confirm_loss=True)
        assert result["total"] == 2
        assert Availability.objects.filter(campaign=campaign).count() == 0
        assert Slot.objects.filter(campaign=campaign).count() == 2

    def test_formulaire_refuse_fin_avant_debut_et_capacite_invalide(self):
        from plannings.forms import SlotForm

        form = SlotForm(data={"weekday": "1", "start_time": "13:00", "end_time": "12:00",
                              "capacity": "0", "label": "Permanence"})
        assert not form.is_valid()
        assert "end_time" in form.errors
        assert "capacity" in form.errors

    def test_aperçu_signé_puis_confirmation_applique_la_génération(self, admin_client, campaign):
        from django.urls import reverse

        campaign.published = False
        campaign.save(update_fields=["published"])
        url = reverse("plannings:slot_generate", args=[campaign.pk])
        preview = admin_client.post(url, {
            "weekdays": ["1", "3"], "start": "12:00", "end": "14:00",
            "pas": "30", "capacity": "2", "label": "Permanence",
            "mode": "completer",
        })

        assert preview.status_code == 200
        assert preview.context["generation_preview"]["total"] == 8
        token = preview.context["generation_token"]
        assert token and b'name="weekdays"' not in preview.content
        response = admin_client.post(url, {"signed_payload": token, "confirm": "1"})

        assert response.status_code == 302
        assert Slot.objects.filter(campaign=campaign).count() == 8
        campaign.refresh_from_db()
        assert campaign.slot_duration == 30

    def test_remplacement_demande_confirmation_tapee(self, admin_client, campaign, member):
        from django.urls import reverse

        campaign.published = False
        campaign.save(update_fields=["published"])
        old = Slot.objects.create(campaign=campaign, weekday=1, start_time=time(10), end_time=time(11))
        Availability.objects.create(campaign=campaign, member=member, slot=old, choice="yes")
        url = reverse("plannings:slot_generate", args=[campaign.pk])
        preview = admin_client.post(url, {
            "weekdays": ["1"], "start": "12:00", "end": "13:00",
            "pas": "30", "capacity": "2", "label": "Permanence",
            "mode": "remplacer",
        })
        assert preview.status_code == 200
        assert preview.context["lost_answers"] == 1
        token = preview.context["generation_token"]

        denied = admin_client.post(url, {
            "signed_payload": token, "confirm": "1", "confirmation": "incorrect",
        })
        assert denied.status_code == 200
        assert Slot.objects.filter(pk=old.pk).exists()

        confirmed = admin_client.post(url, {
            "signed_payload": token, "confirm": "1", "confirmation": "1 réponse sera perdue",
        })
        assert confirmed.status_code == 302
        assert not Availability.objects.filter(campaign=campaign).exists()
        assert Slot.objects.filter(campaign=campaign).count() == 2


class TestPages:
    def test_liste_des_campagnes(self, admin_client):
        assert admin_client.get("/planning/").status_code == 200

    def test_grille_dune_campagne(self, admin_client, campaign, slots):
        assert admin_client.get("/planning/%d/" % campaign.pk).status_code == 200

    def test_couverture(self, admin_client, campaign, slots):
        assert admin_client.get("/planning/%d/couverture/" % campaign.pk).status_code == 200

    def test_mes_disponibilites(self, member_client):
        assert member_client.get("/planning/mes-disponibilites/").status_code == 200

    def test_export_csv(self, admin_client, campaign, slots):
        response = admin_client.get("/planning/%d/export/" % campaign.pk)
        assert response.status_code == 200
        assert "text/csv" in response["Content-Type"]

    def test_export_pdf_de_la_grille(self, admin_client, campaign, slots, member):
        """Le PDF A4 paysage porte la grille puis la synthèse par membre."""
        services.save_availability(member, campaign, slots[0], "yes", note="")
        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert 'filename="planning-%d.pdf"' % campaign.pk in response["Content-Disposition"]
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")
        # Deux pages : grille + synthèse par membre
        assert body.count(b"/Type /Page") >= 2

    def test_export_pdf_sans_reponse_ne_plante_pas(self, admin_client, campaign, slots):
        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)
        assert response.status_code == 200
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")

    def test_le_csv_reste_le_format_par_defaut(self, admin_client, campaign, slots):
        response = admin_client.get("/planning/%d/export/" % campaign.pk)
        assert "text/csv" in response["Content-Type"]
