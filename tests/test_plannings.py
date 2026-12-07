"""Planning de la salle : campagnes, créneaux, grille de réponses, couverture, clôture."""
from __future__ import annotations

import re
from datetime import time

import pytest
from django.utils import timezone

from plannings import services
from plannings.models import Availability, Slot


def pdf_pages(body: bytes) -> int:
    """Nombre de pages d'un PDF ReportLab (le nœud /Pages de l'arbre ne compte pas)."""
    return len(re.findall(rb"/Type /Page(?![s])", body))


def pdf_text(body: bytes) -> str:
    """Texte écrit dans un PDF ReportLab (flux ASCII85 puis zlib), pour vérifier ce qui est imprimé."""
    import base64
    import zlib

    morceaux = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", body, re.S):
        brut = match.group(1).strip()
        if brut.endswith(b"~>"):
            brut = brut[:-2]
        try:
            flux = zlib.decompress(base64.a85decode(brut))
        except Exception:
            continue
        # Les caractères accentués sont écrits en octal (\351 = é) : on les relit en Windows-1252.
        flux = re.sub(rb"\\([0-7]{3})", lambda octal: bytes([int(octal.group(1), 8)]), flux)
        flux = flux.replace(rb"\(", b"(").replace(rb"\)", b")")
        morceaux.append(flux.decode("cp1252", "replace"))
    return "\n".join(morceaux)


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
                                                                             end_time="13:00"), True)

    def test_statistiques_sans_reponse(self, campaign, slots):
        stats = services.campaign_stats(campaign)
        assert stats["answered"] == 0
        assert stats["reponse_pct"] == 0
        assert stats["gaps"] == len(slots)

    def test_reponse_fait_monter_le_taux(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], True)
        stats = services.campaign_stats(campaign)
        assert stats["answered"] == 1
        assert stats["reponse_pct"] > 0

    def test_un_creneau_couvert_nest_plus_en_manque(self, campaign, slots, member):
        slot = slots[0]
        slot.capacity = 1
        slot.save(update_fields=["capacity"])
        services.save_availability(member, campaign, slot, True)
        stats = services.campaign_stats(campaign)
        assert stats["coverage"][slot.pk]["covered"] is True

    def test_case_decochee_ne_compte_pas_comme_gerant(self, campaign, slots, member):
        slot = slots[0]
        services.save_availability(member, campaign, slot, False)
        stats = services.campaign_stats(campaign)
        assert stats["coverage"][slot.pk]["managers"] == 0
        assert stats["coverage"][slot.pk]["candidates"] == 1

    def test_grille_par_jour(self, campaign, slots):
        days = services.by_day(campaign)
        assert len(days) == len(slots)
        assert {row["label"] for row in days}


class TestReponses:
    def test_une_seule_reponse_par_membre_et_creneau(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], True)
        services.save_availability(member, campaign, slots[0], False)
        assert Availability.objects.filter(campaign=campaign, member=member, slot=slots[0]).count() == 1
        assert Availability.objects.get(slot=slots[0], member=member).available is False

    def test_note_conservee(self, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], True, "jusqu'à 12 h 30")
        assert Availability.objects.get(slot=slots[0]).note == "jusqu'à 12 h 30"


@pytest.fixture
def evening_slots(campaign):
    """Deux créneaux du soir (18 h – 19 h), lundi et mardi, sans drapeau particulier."""
    return [Slot.objects.create(campaign=campaign, weekday=day, start_time=time(18), end_time=time(19),
                                capacity=1, label="Ouverture du foyer") for day in (1, 2)]


@pytest.fixture
def boarder(db, member_role):
    from tests.factories import make_user

    return make_user("interne-test@example.test", role=member_role, is_boarder=True)


class TestGrille:
    """Réponses par cases à cocher : coché = disponible, décoché = indisponible."""

    def _post(self, client, campaign, checked=(), note=""):
        from django.urls import reverse

        return client.post(reverse("plannings:save_grid", args=[campaign.pk]),
                           {"creneaux": [str(pk) for pk in checked], "note": note}, follow=True)

    def test_tout_est_decoche_par_defaut(self, member_client, campaign, slots):
        response = member_client.get("/planning/%d/" % campaign.pk)

        grid = response.context["grid"]
        assert grid["answered"] is False
        assert grid["available"] == 0
        assert [day["label"] for day in grid["days"]] == ["lundi", "mardi", "mercredi", "jeudi", "vendredi"]
        assert all(not cell["checked"] for row in grid["rows"] for cell in row["cells"])
        assert response.content.count(b'name="creneaux"') == len(slots)
        # Seule la grille est concernée : le formulaire « date butoir » a ses propres cases à cocher.
        grille = response.content.split(b'<table class="data avail-grid">')[1].split(b"</table>")[0]
        assert b"checked" not in grille

    def test_case_cochee_egale_disponible_et_decochee_indisponible(self, member_client, campaign, slots, member):
        response = self._post(member_client, campaign, checked=[slots[0].pk])

        assert response.status_code == 200
        rows = Availability.objects.filter(campaign=campaign, member=member)
        assert rows.count() == len(slots)
        assert rows.get(slot=slots[0]).available is True
        assert rows.filter(available=True).count() == 1
        assert all(row.available is False for row in rows.exclude(slot=slots[0]))
        assert any("1 créneau(x) disponible(s) sur 5" in str(message) for message in response.context["messages"])

    def test_decocher_tout_enregistre_indisponible(self, member_client, campaign, slots, member):
        self._post(member_client, campaign, checked=[slots[0].pk, slots[1].pk])
        self._post(member_client, campaign)

        rows = Availability.objects.filter(campaign=campaign, member=member)
        assert rows.count() == len(slots)
        assert rows.filter(available=True).count() == 0

    def test_la_grille_restaure_les_cases_cochees(self, member_client, campaign, slots):
        self._post(member_client, campaign, checked=[slots[2].pk])
        response = member_client.get("/planning/%d/" % campaign.pk)

        grid = response.context["grid"]
        checked = [cell["slot"].pk for row in grid["rows"] for cell in row["cells"] if cell["checked"]]
        assert checked == [slots[2].pk]
        assert grid["answered"] is True and grid["available"] == 1
        assert re.search(rb'value="%d"[^>]*checked' % slots[2].pk, response.content)
        assert not re.search(rb'value="%d"[^>]*checked' % slots[0].pk, response.content)

    def test_externe_ne_peut_pas_cocher_la_plage_du_soir(self, member_client, campaign, slots, evening_slots,
                                                         member):
        response = self._post(member_client, campaign, checked=[evening_slots[0].pk])

        assert Availability.objects.filter(campaign=campaign, member=member).count() == 0
        assert any("réservé aux internes" in str(message) for message in response.context["messages"])

    def test_externe_voit_la_plage_du_soir_grisee(self, member_client, campaign, slots, evening_slots):
        response = member_client.get("/planning/%d/" % campaign.pk)

        grid = response.context["grid"]
        assert grid["has_locked"] is True
        locked = sorted(cell["slot"].pk for row in grid["rows"] for cell in row["cells"] if cell["locked"])
        assert locked == sorted(slot.pk for slot in evening_slots)
        assert re.search(rb'value="%d"[^>]*disabled' % evening_slots[0].pk, response.content)
        assert b"R\xc3\xa9serv\xc3\xa9 aux internes" in response.content

    def test_interne_peut_cocher_la_plage_du_soir(self, client, boarder, campaign, slots, evening_slots):
        client.force_login(boarder)
        response = self._post(client, campaign, checked=[evening_slots[0].pk, slots[0].pk])

        assert Availability.objects.get(member=boarder, slot=evening_slots[0]).available is True
        assert Availability.objects.get(member=boarder, slot=slots[0]).available is True
        assert Availability.objects.get(member=boarder, slot=evening_slots[1]).available is False
        assert response.context["grid"]["has_locked"] is False

    def test_le_soir_est_reserve_meme_sans_drapeau(self, campaign, evening_slots, member):
        assert all(not slot.boarders_only for slot in evening_slots)
        assert all(slot.is_evening and slot.reserved_for_boarders for slot in evening_slots)
        with pytest.raises(ValueError, match="internes"):
            services.save_availability(member, campaign, evening_slots[0], True)

    def test_heure_du_soir_issue_des_reglages(self, campaign):
        from core.models import Setting

        slot = Slot.objects.create(campaign=campaign, weekday=1, start_time=time(17, 30), end_time=time(18))
        assert slot.reserved_for_boarders is False

        Setting.update_section("salle", {"soir_debut": "17:00"})
        slot.refresh_from_db()
        assert slot.reserved_for_boarders is True

        Setting.update_section("salle", {"soir_debut": "18:00"})
        slot.refresh_from_db()
        assert slot.reserved_for_boarders is False

    def test_reponse_perimee_d_un_externe_au_soir_ne_compte_pas(self, campaign, slots, evening_slots, member):
        """Une réponse enregistrée avant la règle (ou avant un changement de statut) ne compte plus."""
        Availability.objects.create(campaign=campaign, member=member, slot=evening_slots[0], available=True)

        stats = services.campaign_stats(campaign)
        assert stats["coverage"][evening_slots[0].pk]["managers"] == 0
        row = next(item for item in services.by_day(campaign) if item["slot"].pk == evening_slots[0].pk)
        assert row["available"] == []

    def test_membre_devenu_externe_ne_garde_pas_ses_reponses_du_soir(self, client, boarder, campaign, slots,
                                                                     evening_slots):
        client.force_login(boarder)
        self._post(client, campaign, checked=[evening_slots[0].pk])
        boarder.is_boarder = False
        boarder.save(update_fields=["is_boarder"])

        self._post(client, campaign, checked=[slots[0].pk])

        assert not Availability.objects.filter(member=boarder, slot__start_time__gte=time(18)).exists()
        assert Availability.objects.get(member=boarder, slot=slots[0]).available is True

    def test_campagne_cloturee_refuse_la_grille(self, member_client, campaign, slots, member):
        campaign.closed = True
        campaign.save(update_fields=["closed"])
        response = self._post(member_client, campaign, checked=[slots[0].pk])

        assert Availability.objects.filter(campaign=campaign, member=member).count() == 0
        assert any("n'accepte plus de réponse" in str(message) for message in response.context["messages"])

    def test_taux_de_reponse_compte_les_membres(self, campaign, slots, member, boarder):
        services.save_grid(member, campaign, {slots[0].pk})

        stats = services.campaign_stats(campaign)
        assert stats["members"] == 2
        assert stats["answered_members"] == 1 and stats["pending_members"] == 1
        assert stats["reponse_pct"] == 50
        assert stats["expected"] == len(slots) * 2

    def test_mes_disponibilites_ne_liste_que_les_creneaux_coches(self, member_client, campaign, slots, member):
        self._post(member_client, campaign, checked=[slots[0].pk, slots[3].pk], note="je finis à 12 h 30")
        response = member_client.get("/planning/mes-disponibilites/")

        items = list(response.context["items"])
        assert [item.slot_id for item in items] == [slots[0].pk, slots[3].pk]
        assert all(item.note == "je finis à 12 h 30" for item in items)

    def test_note_enregistree_et_modifiable(self, member_client, campaign, slots, member):
        self._post(member_client, campaign, checked=[slots[0].pk], note="seulement le lundi")
        assert Availability.objects.filter(campaign=campaign, member=member, note="seulement le lundi").count() == len(slots)

        self._post(member_client, campaign, note="")
        assert Availability.objects.filter(campaign=campaign, member=member).exclude(note="").count() == 0

    def test_heures_et_exports_apres_la_grille(self, admin_client, campaign, slots, member):
        services.save_grid(member, campaign, {slots[0].pk})

        slot = Slot.objects.get(pk=slots[0].pk)
        assert isinstance(slot.start_time, time)
        assert str(slot) == "Lundi 12:00–13:00"

        pdf = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")

        csv = admin_client.get("/planning/%d/export/" % campaign.pk)
        assert "text/csv" in csv["Content-Type"]
        assert "Camille Test" in csv.content.decode("utf-8-sig")

    def test_jours_ordonnes_du_lundi_au_dimanche(self, campaign):
        for day in (0, 1, 6):
            Slot.objects.create(campaign=campaign, weekday=day, start_time=time(12), end_time=time(13))
        assert [row["weekday"] for row in services.by_day(campaign)] == [1, 6, 0]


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
        services.save_availability(member, campaign, slots[0], True)
        from mail.models import Outbox
        from notifications.models import Notification

        Notification.objects.all().delete()
        Outbox.objects.all().delete()
        report = services.send_reminder(campaign, admin)
        assert report["membres"] >= 1 and report["email"] == report["membres"]
        assert not Notification.objects.filter(user=member, kind="planning_reminder").exists()
        # La relance passe par son propre événement : un e-mail part par membre sans réponse.
        assert Outbox.objects.filter(kind="planning_reminder").count() == report["membres"]

    def test_publication_envoie_un_e_mail_aux_membres(self, year, admin, member):
        from mail.models import Outbox
        from tests.factories import make_campaign

        brouillon = make_campaign(year, label="Brouillon")
        services.publish(brouillon, admin)

        # La matrice décide des canaux : « Planning publié » a l'e-mail activé par défaut.
        assert Outbox.objects.filter(kind="planning_published", to_email=member.email).exists()
        assert not Outbox.objects.filter(kind="planning_published", to_email=admin.email).exists()

    def test_relance_sans_repondant_n_envoie_rien(self, campaign, slots, admin, member):
        from mail.models import Outbox
        from notifications.models import Notification

        services.publish(campaign, admin)
        services.save_availability(member, campaign, slots[0], True)
        services.save_availability(admin, campaign, slots[0], True)
        Notification.objects.all().delete()
        Outbox.objects.all().delete()

        assert services.send_reminder(campaign, admin) == {"membres": 0, "inapp": 0, "email": 0, "push": 0}
        assert Notification.objects.count() == 0 and Outbox.objects.count() == 0

    def test_vue_relance_signale_l_absence_d_e_mail(self, admin_client, campaign, slots, admin, member):
        """Si la matrice coupe l'e-mail, l'écran le dit au lieu d'annoncer un rappel parti."""
        from core.models import Setting

        Setting.set("notifications", "matrice", {"planning_reminder": {"inapp": True, "email": False, "push": False}})
        response = admin_client.post("/planning/%d/rappel/" % campaign.pk, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("Rappel envoyé" in texte for texte in textes)
        assert any("Aucun e-mail" in texte for texte in textes)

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

    def test_plage_du_soir_toujours_reservee_aux_internes(self, campaign):
        result = services.generate_slots(
            campaign, weekdays=[1], start=time(12), end=time(13), pas=60, capacity=1,
            label="Permanence", soir=(time(18), time(20)),
        )
        assert result["total"] == 3
        assert [slot.reserved_for_boarders for slot in result["crees"]] == [False, True, True]

    def test_double_generation_ne_cree_pas_de_doublons(self, campaign):
        kwargs = dict(weekdays=[1, 3], start=time(12), end=time(14), pas=30,
                      capacity=2, label="Permanence")
        assert services.generate_slots(campaign, **kwargs)["total"] == 8
        second = services.generate_slots(campaign, **kwargs)
        assert second["total"] == 0
        assert len(second["ignores"]) == 8

    def test_remplacement_exige_confirmation_si_des_reponses_seront_perdues(self, campaign, member):
        slot = Slot.objects.create(campaign=campaign, weekday=1, start_time=time(12), end_time=time(13))
        services.save_availability(member, campaign, slot, True)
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
        Availability.objects.create(campaign=campaign, member=member, slot=old, available=True)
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
        """Le PDF A4 paysage porte le tableau jours × créneaux, sur une seule page."""
        services.save_availability(member, campaign, slots[0], True, note="")
        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert 'filename="planning-%d.pdf"' % campaign.pk in response["Content-Disposition"]
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")
        assert pdf_pages(body) == 1

    def test_export_pdf_sans_reponse_ne_plante_pas(self, admin_client, campaign, slots):
        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)
        assert response.status_code == 200
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")

    def test_le_csv_reste_le_format_par_defaut(self, admin_client, campaign, slots):
        response = admin_client.get("/planning/%d/export/" % campaign.pk)
        assert "text/csv" in response["Content-Type"]


@pytest.fixture
def viewer(db):
    """Profil « Consulter » sur les deux plannings : il répond, il ne crée pas, il n'exporte pas."""
    from tests.factories import make_role, make_user

    role = make_role("Consultation plannings",
                     levels={"dashboard": 1, "planning_salle": 1, "planning_menage": 1})
    return make_user("consultation-test@example.test", role=role)


@pytest.fixture
def viewer_client(client, viewer):
    client.force_login(viewer)
    return client


class TestDroitsConsulter:
    """Niveau « Consulter » : répondre oui, créer une campagne ou exporter non."""

    def test_consulter_peut_enregistrer_sa_grille(self, viewer_client, viewer, campaign, slots):
        from django.urls import reverse

        response = viewer_client.post(reverse("plannings:save_grid", args=[campaign.pk]),
                                      {"creneaux": [str(slots[0].pk)], "note": "lundi midi"})

        assert response.status_code == 302
        answers = Availability.objects.filter(campaign=campaign, member=viewer)
        assert answers.count() == len(slots)
        assert answers.get(slot=slots[0]).available is True
        assert answers.get(slot=slots[0]).note == "lundi midi"
        assert answers.get(slot=slots[1]).available is False

    def test_consulter_voit_la_grille_active(self, viewer_client, campaign, slots):
        response = viewer_client.get("/planning/%d/" % campaign.pk)
        page = response.content.decode()

        assert response.status_code == 200
        assert response.context["can_answer"] is True
        assert "Enregistrer mes disponibilités" in page
        case = re.search(r'id="creneau-%d"[^>]*>' % slots[0].pk, page)
        assert case is not None and "disabled" not in case.group(0)

    def test_consulter_ne_voit_ni_export_ni_creation(self, viewer_client, campaign, slots):
        detail = viewer_client.get("/planning/%d/" % campaign.pk).content.decode()
        liste = viewer_client.get("/planning/").content.decode()
        couverture = viewer_client.get("/planning/%d/couverture/" % campaign.pk).content.decode()

        assert "/planning/%d/export/" % campaign.pk not in detail
        assert "/planning/creer/" not in liste
        assert "/planning/%d/export/" % campaign.pk not in couverture

    def test_consulter_ne_peut_pas_exporter(self, viewer_client, campaign, slots):
        assert viewer_client.get("/planning/%d/export/" % campaign.pk).status_code == 403
        assert viewer_client.get("/planning/%d/export/?format=pdf" % campaign.pk).status_code == 403

    def test_consulter_ne_peut_pas_creer_de_campagne(self, viewer_client, year):
        from plannings.models import Campaign

        assert viewer_client.get("/planning/creer/").status_code == 403
        reponse = viewer_client.post("/planning/creer/", {
            "label": "Campagne pirate", "week": "1", "start_date": "2026-09-01",
            "end_date": "2026-09-15", "slot_duration": "60"})
        assert reponse.status_code == 403
        assert Campaign.objects.count() == 0

    def test_consulter_ne_peut_pas_modifier_la_campagne(self, viewer_client, campaign, slots):
        assert viewer_client.post("/planning/%d/publier/" % campaign.pk).status_code == 403
        assert viewer_client.post("/planning/%d/rappel/" % campaign.pk).status_code == 403
        assert viewer_client.post("/planning/%d/supprimer/" % campaign.pk).status_code == 403
        ajout = viewer_client.post("/planning/%d/creneaux/ajouter/" % campaign.pk, {
            "weekday": "1", "start_time": "14:00", "end_time": "15:00", "capacity": "2"})
        assert ajout.status_code == 403
        assert Slot.objects.filter(campaign=campaign).count() == len(slots)

    def test_modifier_peut_toujours_exporter(self, member_client, campaign, slots):
        assert member_client.get("/planning/%d/export/" % campaign.pk).status_code == 200
        assert member_client.get("/planning/%d/export/?format=pdf" % campaign.pk).status_code == 200


class TestPdfTableau:
    """PDF : jours en colonnes, créneaux en lignes, couleur de case selon la couverture."""

    def test_couleur_de_la_case(self):
        from plannings import pdf

        assert pdf.cell_state(0, 2) == "rouge"    # personne
        assert pdf.cell_state(0, 1) == "rouge"
        assert pdf.cell_state(1, 2) == "jaune"    # au moins un gérant, deux requis, pas tous
        assert pdf.cell_state(2, 3) == "jaune"
        assert pdf.cell_state(5, 6) == "jaune"
        assert pdf.cell_state(1, 1) == "vert"     # un seul gérant requis : vert dès qu'il y a quelqu'un
        assert pdf.cell_state(2, 2) == "vert"     # tous les gérants requis sont là
        assert pdf.cell_state(3, 2) == "vert"

    def test_jours_en_colonnes_et_creneaux_en_lignes(self, campaign, slots, member):
        from plannings import pdf
        from tests.factories import make_user

        table = pdf.planning_table(campaign)
        assert [day["label"] for day in table["days"]] == ["lundi", "mardi", "mercredi", "jeudi", "vendredi"]
        assert [(row["start"], row["end"]) for row in table["rows"]] == [(time(12), time(13))]
        assert [cell["state"] for cell in table["rows"][0]["cells"]] == ["rouge"] * 5

        services.save_availability(member, campaign, slots[0], True)
        table = pdf.planning_table(campaign)
        assert [cell["state"] for cell in table["rows"][0]["cells"]] == ["jaune", "rouge", "rouge", "rouge", "rouge"]
        assert [item.pk for item in table["rows"][0]["cells"][0]["members"]] == [member.pk]
        assert table["rows"][0]["cells"][0]["capacity"] == 2

        autre = make_user("autre-pdf@example.test", role=member.role)
        services.save_availability(autre, campaign, slots[0], True)
        table = pdf.planning_table(campaign)
        assert table["rows"][0]["cells"][0]["state"] == "vert"
        assert len(table["rows"][0]["cells"][0]["members"]) == 2

    def test_dimanche_en_derniere_colonne_et_lignes_triees_par_heure(self, campaign):
        from plannings import pdf

        Slot.objects.create(campaign=campaign, weekday=0, start_time=time(18), end_time=time(19), capacity=1)
        Slot.objects.create(campaign=campaign, weekday=1, start_time=time(12), end_time=time(13), capacity=1)

        table = pdf.planning_table(campaign)

        assert [day["weekday"] for day in table["days"]] == [1, 0]
        assert [(row["start"], row["end"]) for row in table["rows"]] == [(time(12), time(13)), (time(18), time(19))]
        assert table["rows"][0]["cells"][1] is None      # pas de créneau le dimanche à midi
        assert table["rows"][1]["cells"][0] is None      # pas de créneau le lundi soir
        assert table["rows"][1]["evening"] is True

    def test_le_soir_ne_compte_que_les_internes(self, campaign, evening_slots, member):
        from plannings import pdf

        # Réponse périmée d'un externe sur un créneau du soir : elle ne doit pas compter.
        Availability.objects.create(campaign=campaign, member=member, slot=evening_slots[0], available=True)

        table = pdf.planning_table(campaign)
        cells = [cell for row in table["rows"] for cell in row["cells"] if cell]

        assert len(cells) == 2
        assert cells[0]["members"] == [] and cells[0]["state"] == "rouge"
        assert table["rows"][0]["evening"] is True

    def test_fond_de_chaque_case(self, campaign, slots, member):
        from plannings import pdf

        services.save_availability(member, campaign, slots[0], True)

        style = pdf._planning_style(pdf.planning_table(campaign))

        assert ("BACKGROUND", (1, 1), (1, 1), pdf.STATE_BG["jaune"]) in style
        assert ("BACKGROUND", (2, 1), (2, 1), pdf.STATE_BG["rouge"]) in style

    def test_case_sans_creneau_reste_neutre(self, campaign):
        from plannings import pdf

        Slot.objects.create(campaign=campaign, weekday=1, start_time=time(12), end_time=time(13), capacity=1)
        Slot.objects.create(campaign=campaign, weekday=2, start_time=time(18), end_time=time(19), capacity=1)

        style = pdf._planning_style(pdf.planning_table(campaign))

        assert ("BACKGROUND", (1, 1), (1, 1), pdf.STATE_BG["rouge"]) in style
        assert ("BACKGROUND", (2, 1), (2, 1), pdf.EMPTY_BG) in style
        assert ("BACKGROUND", (1, 2), (1, 2), pdf.EMPTY_BG) in style

    def test_case_avec_beaucoup_de_membres(self, campaign, slots, member_role):
        from plannings import pdf
        from tests.factories import make_user

        for index in range(20):
            services.save_availability(make_user("membre%d-pdf@example.test" % index, role=member_role),
                                       campaign, slots[0], True)

        table = pdf.planning_table(campaign)
        cell = table["rows"][0]["cells"][0]
        flow = pdf._cell_flow(cell, pdf._styles())

        assert len(cell["members"]) == 20 and cell["state"] == "vert"
        assert "20/2" in flow[0].text
        assert "+ 8 autre(s)" in flow[1].text

    def test_export_pdf_du_tableau(self, admin_client, campaign, slots, member):
        from tests.factories import make_user

        services.save_availability(member, campaign, slots[0], True)
        services.save_availability(make_user("autre-pdf2@example.test", role=member.role),
                                   campaign, slots[1], True)

        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)

        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")
        assert pdf_pages(body) == 1

    def test_export_pdf_sans_creneau(self, admin_client, campaign):
        response = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk)

        assert response.status_code == 200
        body = b"".join(response.streaming_content) if response.streaming else response.content
        assert body.startswith(b"%PDF-")


class TestPdfUnePage:
    """Le PDF tient sur une seule page, sans en-tête ni pied de page, avec des marges fines."""

    def test_marges_fines(self):
        from reportlab.lib.units import mm

        from plannings import pdf

        assert pdf.MARGIN == 8 * mm
        assert pdf.CONTENT_WIDTH == pytest.approx(841.89 - 16 * mm, abs=0.01)

    def test_pas_d_en_tete_ni_de_pied_de_page(self, admin_client, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], True)

        body = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk).content
        texte = pdf_text(body)

        assert "Planning de la salle" in texte          # le titre du tableau reste
        assert "généré le" not in texte                 # ni la date de génération…
        assert "Lycée" not in texte                     # …ni la ligne « MDL — Lycée … »
        assert "Page 1" not in texte                    # ni la pagination
        assert "Synthèse" not in texte                  # ni la deuxième page
        assert "Membre" not in texte                    # ni l'en-tête de la synthèse

    def test_une_campagne_dense_reste_sur_une_page(self, admin_client, year, member_role):
        """Cinq jours, six heures, vingt membres disponibles partout : le tableau est resserré."""
        from tests.factories import make_campaign, make_user

        campaign = make_campaign(year, label="Dense", published=True)
        slots = [Slot.objects.create(campaign=campaign, weekday=day, start_time=time(hour),
                                     end_time=time(hour + 1), capacity=2, label="Permanence")
                 for day in range(5) for hour in (8, 10, 12, 14, 15, 16)]
        membres = [make_user("dense-%d@example.test" % index, role=member_role) for index in range(20)]
        Availability.objects.bulk_create([
            Availability(campaign=campaign, member=membre, slot=slot, available=True)
            for slot in slots for membre in membres])

        body = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk).content

        assert pdf_pages(body) == 1
        # La case ne liste plus tous les noms : « + N autre(s) » prend le relais.
        assert re.search(r"\+ \d+ autre\(s\)", pdf_text(body))

    def test_les_noms_restent_lisibles_quand_la_campagne_est_raisonnable(self, admin_client, campaign, slots, member):
        services.save_availability(member, campaign, slots[0], True)

        body = admin_client.get("/planning/%d/export/?format=pdf" % campaign.pk).content

        assert pdf_pages(body) == 1
        assert "Camille Test" in pdf_text(body)
        assert "autre(s)" not in pdf_text(body)


class TestMembresSansReponse:
    """Voir qui n'a pas rempli la campagne, et pas seulement combien."""

    @pytest.fixture
    def deux_membres(self, member, admin, member_role):
        from tests.factories import make_user

        absent = make_user("sans-reponse@example.test", role=member_role, first_name="Lou", last_name="Martin")
        return [member, admin], absent

    def test_le_service_donne_les_noms(self, campaign, slots, deux_membres):
        repondants, absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)

        stats = services.campaign_stats(campaign)

        assert stats["pending_members"] == 1
        assert [m.pk for m in stats["pending"]] == [absent.pk]
        assert services.pending_members(campaign) == [absent]

    def test_un_membre_inactif_nest_pas_compte(self, campaign, slots, deux_membres):
        from tests.factories import make_user

        repondants, _absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)
        inactif = make_user("inactif@example.test", role=repondants[0].role, status="inactive")

        assert inactif.pk not in [m.pk for m in services.pending_members(campaign)]

    def test_la_liste_des_campagnes_nomme_les_absents(self, admin_client, campaign, slots, deux_membres):
        repondants, absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)

        page = admin_client.get("/planning/").content.decode()

        assert "1 sans réponse" in page
        assert "Martin" in page.split("1 sans réponse")[1].split("</details>")[0]

    def test_la_fiche_de_campagne_nomme_les_absents(self, admin_client, campaign, slots, deux_membres):
        repondants, absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)

        page = admin_client.get("/planning/%d/" % campaign.pk).content.decode()

        bloc = page.split("Qui n'a pas répondu ?")[1].split("</div></div>")[0]
        assert "1 membre(s) sur 3" in bloc
        assert "Martin" in bloc and "Camille Test" not in bloc

    def test_la_couverture_nomme_les_absents(self, admin_client, campaign, slots, deux_membres):
        repondants, absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)

        page = admin_client.get("/planning/%d/couverture/" % campaign.pk).content.decode()

        bloc = page.split("Qui n'a pas répondu ?")[1].split("</div></div>")[0]
        assert "Martin" in bloc and "Camille Test" not in bloc

    def test_le_rappel_vise_les_memes_membres(self, campaign, slots, deux_membres, admin):
        from notifications.models import Notification

        repondants, absent = deux_membres
        for repondant in repondants:
            services.save_availability(repondant, campaign, slots[0], True)

        assert services.send_reminder(campaign, admin)["membres"] == 1
        assert list(Notification.objects.values_list("user_id", flat=True)) == [absent.pk]

    def test_une_campagne_brouillon_nannonce_pas_de_sans_reponse(self, admin_client, campaign, slots, member):
        campaign.published = False
        campaign.save(update_fields=["published"])

        page = admin_client.get("/planning/").content.decode()

        assert "sans réponse" not in page


class TestDateButoir:
    """Décaler la date butoir (clôture des réponses) d'une campagne de planning."""

    def test_decaler_la_date_butoir(self, campaign, member, admin):
        from datetime import timedelta

        from django.utils import timezone

        from notifications.models import Notification

        nouvelle = timezone.localdate() + timedelta(days=20)
        result = services.postpone_deadline(campaign, nouvelle, admin)

        campaign.refresh_from_db()
        assert campaign.end_date == nouvelle
        assert campaign.is_open is True
        assert result["notified"] == services.pending_members(campaign).__len__()
        notification = Notification.objects.get(kind="campaign_deadline", user=member)
        assert nouvelle.strftime("%d/%m/%Y") in notification.body

    def test_sans_prevenir_personne_nest_notifie(self, campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        from notifications.models import Notification

        services.postpone_deadline(campaign, timezone.localdate() + timedelta(days=15), admin,
                                   notify_pending=False)
        assert Notification.objects.filter(kind="campaign_deadline").count() == 0

    def test_date_avant_l_ouverture_refusee(self, campaign, admin):
        from datetime import timedelta

        avant = campaign.end_date
        with pytest.raises(ValueError):
            services.postpone_deadline(campaign, campaign.start_date - timedelta(days=1), admin)
        campaign.refresh_from_db()
        assert campaign.end_date == avant

    def test_date_dans_le_passe_refusee(self, campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        with pytest.raises(ValueError):
            services.postpone_deadline(campaign, timezone.localdate() - timedelta(days=1), admin)

    def test_campagne_cloturee_rouverte_seulement_si_demande(self, campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        nouvelle = timezone.localdate() + timedelta(days=9)
        campaign.end_date = timezone.localdate() - timedelta(days=1)
        campaign.closed = True
        campaign.save()

        services.postpone_deadline(campaign, nouvelle, admin, reopen=False)
        campaign.refresh_from_db()
        assert campaign.closed is True

        result = services.postpone_deadline(campaign, nouvelle + timedelta(days=1), admin, reopen=True)
        campaign.refresh_from_db()
        assert campaign.closed is False and result["reopened"] is True
        assert campaign.is_open is True

    def test_vue_date_butoir(self, admin_client, campaign):
        from datetime import timedelta

        from django.utils import timezone

        nouvelle = timezone.localdate() + timedelta(days=18)
        response = admin_client.post("/planning/%d/date-butoir/" % campaign.pk,
                                     {"date_butoir": nouvelle.isoformat(), "prevenir": "on"}, follow=True)

        assert response.status_code == 200
        campaign.refresh_from_db()
        assert campaign.end_date == nouvelle
        assert any("Date butoir fixée" in str(message) for message in response.context["messages"])

    def test_vue_date_butoir_refusee_sans_droit_modifier(self, viewer_client, campaign):
        from datetime import timedelta

        from django.utils import timezone

        avant = campaign.end_date
        response = viewer_client.post("/planning/%d/date-butoir/" % campaign.pk,
                                      {"date_butoir": (timezone.localdate() + timedelta(days=18)).isoformat()})

        assert response.status_code == 403
        campaign.refresh_from_db()
        assert campaign.end_date == avant

    def test_fiche_affiche_le_formulaire(self, admin_client, campaign):
        page = admin_client.get("/planning/%d/" % campaign.pk).content.decode()

        assert 'name="date_butoir"' in page
        assert "Nouvelle date butoir" in page

    def test_date_invalide_refusee_avec_message(self, admin_client, campaign):
        avant = campaign.end_date
        response = admin_client.post("/planning/%d/date-butoir/" % campaign.pk,
                                     {"date_butoir": ""}, follow=True)

        assert any("Date invalide" in str(message) for message in response.context["messages"])
        campaign.refresh_from_db()
        assert campaign.end_date == avant
