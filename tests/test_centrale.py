"""Liaison avec la centrale (côté instance) : enrôlement automatique, commandes, contact automatique."""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone


class FauxResponse:
    content = b"{}"
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return {}


class TestEnrolementAutomatique:
    def test_premier_ping_s_enrole_puis_plus(self, db, settings, monkeypatch):
        from core import services
        from core.models import Setting

        settings.HUB_URL = "https://centrale.test"
        appels = []

        def faux_hub(endpoint, payload, timeout=15):
            appels.append(endpoint)
            if endpoint == "enregistrement/":
                assert payload["install_id"] and payload["secret"]
            return {"latest_version": "1.0.0", "pending_actions": []}

        monkeypatch.setattr("core.services.hub_request", faux_hub)
        assert services.hub_ping()["ok"] is True
        assert appels == ["enregistrement/", "heartbeat/"]
        assert Setting.value("hub", "enrole") is True
        services.hub_ping()
        assert appels.count("enregistrement/") == 1  # une seule fois

    def test_echec_reseau_nebloque_pas_et_reessaiera(self, db, settings, monkeypatch):
        from core import services
        from core.models import Setting

        settings.HUB_URL = "https://centrale.test"

        def panne(endpoint, payload, timeout=15):
            raise OSError("réseau coupé")

        monkeypatch.setattr("core.services.hub_request", panne)
        assert services.hub_ping()["ok"] is False
        assert not Setting.value("hub", "enrole", False)

    def test_url_centrale_integree_par_defaut(self, db):
        from config import settings as module

        assert "mdl-centrale" in module.HUB_URL


class TestContact:
    def test_enrolement_refuse_ne_bloque_pas_le_heartbeat(self, db, settings, monkeypatch):
        """Une centrale plus ancienne n'a pas d'enrôlement automatique : le heartbeat doit quand même partir."""
        from core import services
        from core.models import Setting

        settings.HUB_URL = "https://centrale.test"
        appels = []

        def faux_hub(endpoint, payload, timeout=15):
            appels.append(endpoint)
            if endpoint == "enregistrement/":
                raise RuntimeError("404 Client Error: Not Found for url: https://centrale.test/api/enregistrement/")
            return {"latest_version": "1.0.0", "pending_actions": []}

        monkeypatch.setattr("core.services.hub_request", faux_hub)
        result = services.hub_ping()

        assert result["ok"] is True and "contact établi" in result["message"]
        assert appels == ["enregistrement/", "heartbeat/"]
        assert Setting.value("hub", "enrole") is True  # le heartbeat est passé : la centrale connaît l'instance
        services.hub_ping()
        assert appels.count("enregistrement/") == 1

    def test_message_clair_quand_la_centrale_ne_connait_pas_l_instance(self, db, settings, monkeypatch):
        import requests

        from core import services
        from core.models import Installation

        settings.HUB_URL = "https://centrale.test"
        reponse = requests.Response()
        reponse.status_code = 404

        def faux_hub(endpoint, payload, timeout=15):
            raise requests.HTTPError("404 Client Error: Not Found", response=reponse)

        monkeypatch.setattr("core.services.hub_request", faux_hub)
        result = services.hub_ping()

        assert result["ok"] is False
        assert "ne connaît pas cette instance" in result["message"] and "mdl_hub_infos" in result["message"]
        assert "404" in Installation.get().last_error  # le détail technique reste dans la base

    def test_message_clair_quand_la_centrale_est_injoignable(self, db, settings, monkeypatch):
        import requests

        from core import services

        settings.HUB_URL = "https://centrale.test"

        def faux_hub(endpoint, payload, timeout=15):
            raise requests.ConnectionError("connexion refusée")

        monkeypatch.setattr("core.services.hub_request", faux_hub)
        result = services.hub_ping()

        assert result["ok"] is False and "injoignable" in result["message"]

    def test_sans_adresse_le_contact_est_desactive(self, db, settings, monkeypatch):
        from core import services
        from core.models import Installation

        settings.HUB_URL = ""

        def interdit(endpoint, payload, timeout=15):
            raise AssertionError("aucun appel ne doit partir")

        monkeypatch.setattr("core.services.hub_request", interdit)
        result = services.hub_ping()

        assert result["ok"] is False and "aucune adresse" in result["message"]
        assert Installation.get().last_ping_at is None

    def test_adresse_du_reglage_utilisee(self, db, settings, monkeypatch):
        """L'adresse saisie dans Réglages → Journal & télémétrie est celle qui est contactée."""
        import requests

        from core import services
        from core.models import Setting

        settings.HUB_URL = "https://ancienne.test"
        Setting.set("hub", "hub_url", "https://centrale.test/")
        urls = []

        def faux_post(url, **kwargs):
            urls.append(url)
            return FauxResponse()

        monkeypatch.setattr(requests, "post", faux_post)
        assert services.hub_url_effectif() == "https://centrale.test"
        assert services.hub_ping()["ok"] is True
        assert urls == ["https://centrale.test/api/enregistrement/", "https://centrale.test/api/heartbeat/"]

        Setting.set("hub", "hub_url", "")  # réglage effacé : retour à la configuration
        assert services.hub_url_effectif() == "https://ancienne.test"

    def test_ecran_telemetrie_affiche_et_enregistre_l_adresse(self, admin_client, db, settings, monkeypatch):
        import requests

        from core import services

        settings.HUB_URL = "https://mdl-centrale.alwaysdata.net"
        monkeypatch.setattr(requests, "post", lambda url, **kwargs: FauxResponse())

        page = admin_client.get(reverse("settings:settings_telemetry")).content.decode()
        assert "https://mdl-centrale.alwaysdata.net" in page

        admin_client.post(reverse("settings:settings_telemetry"),
                          {"hub_url": "https://autre-centrale.test", "telemetry": ""})
        assert services.hub_url_effectif() == "https://autre-centrale.test"

    def test_bouton_tester_le_contact_annonce_l_echec(self, admin_client, db, settings, monkeypatch):
        import requests

        settings.HUB_URL = "https://centrale.test"
        reponse = requests.Response()
        reponse.status_code = 404

        def faux_hub(endpoint, payload, timeout=15):
            raise requests.HTTPError("404 Client Error", response=reponse)

        monkeypatch.setattr("core.services.hub_request", faux_hub)
        response = admin_client.post(reverse("settings:settings_telemetry"), {"ping": "1"}, follow=True)

        messages = [str(message) for message in response.context["messages"]]
        assert any("Contact impossible" in texte and "ne connaît pas cette instance" in texte for texte in messages)


class TestContactAutomatique:
    def test_un_seul_ping_par_heure(self, db, settings, monkeypatch):
        from core import services
        from core.models import Installation

        settings.HUB_URL = "https://centrale.test"
        Installation.get()
        pings = []

        def faux_ping():
            pings.append(1)
            return {"ok": True, "message": "contact établi"}

        monkeypatch.setattr("core.services.hub_ping", faux_ping)
        assert services.hub_ping_si_echu()["ok"] is True
        assert services.hub_ping_si_echu() is None  # déjà fait il y a moins d'une heure
        assert len(pings) == 1

        Installation.objects.update(last_attempt_at=timezone.now() - timedelta(hours=1, minutes=1))
        assert services.hub_ping_si_echu() is not None
        assert len(pings) == 2

    def test_sans_centrale_aucun_ping(self, db, settings, monkeypatch):
        from core import services
        from core.models import Installation

        settings.HUB_URL = ""
        Installation.get()
        monkeypatch.setattr("core.services.hub_ping",
                            lambda: pytest.fail("aucun ping ne doit partir sans centrale"))
        assert services.hub_ping_si_echu() is None

    def test_pas_encore_installee(self, db, settings, monkeypatch):
        from core import services
        from core.models import Installation

        settings.HUB_URL = "https://centrale.test"
        monkeypatch.setattr("core.services.hub_ping",
                            lambda: pytest.fail("aucun ping avant l'installation"))
        assert Installation.objects.count() == 0
        assert services.hub_ping_si_echu() is None

    def test_le_cron_contacte_la_centrale(self, db, settings, monkeypatch):
        from core import services

        settings.HUB_URL = "https://centrale.test"
        pings = []
        monkeypatch.setattr("core.services.hub_ping", lambda: pings.append(1) or {"ok": True})
        monkeypatch.setattr("core.services.check_update", lambda: {"ok": True})

        rapport = services.cron_run()

        assert pings == [1] and rapport["etapes"]["hub"] == {"ok": True}


class TestCommandesDeploiement:
    def test_mdl_admin_cree_le_super_admin(self, db):
        from accounts.models import User

        call_command("mdl_admin", "--email", "admin@asso.fr")
        user = User.objects.get(email="admin@asso.fr")
        assert user.role.is_administrator is True

    def test_mdl_hub_infos_affiche_le_couple(self, db):
        import io

        sortie = io.StringIO()
        call_command("mdl_hub_infos", stdout=sortie)
        texte = sortie.getvalue()
        assert "INSTALL_ID=" in texte and "SECRET=" in texte
