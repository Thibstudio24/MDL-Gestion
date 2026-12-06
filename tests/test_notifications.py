"""Notifications push : abonnement des appareils, envoi, fenêtre d'activation à l'ouverture."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from notifications import push
from notifications.models import PushDevice

ABONNEMENT = {"endpoint": "https://push.example.test/abc", "keys": {"p256dh": "cle", "auth": "secret"}}


def _post_json(client, url, payload):
    return client.post(url, data=json.dumps(payload), content_type="application/json",
                       headers={"x-requested-with": "fetch"})


class TestEnvoiPush:
    @pytest.fixture(autouse=True)
    def _cles(self, settings):
        settings.VAPID_PUBLIC_KEY = "cle-publique"
        settings.VAPID_PRIVATE_KEY = "cle-privee"
        settings.VAPID_CLAIMS_EMAIL = "contact@mdl.test"

    def _device(self, member, endpoint=ABONNEMENT["endpoint"]):
        return PushDevice.objects.create(user=member, endpoint=endpoint, keys=dict(ABONNEMENT["keys"]))

    def _echec(self, status):
        import pywebpush

        return pywebpush.WebPushException("envoi refusé", response=SimpleNamespace(status_code=status))

    def test_envoi_reussi_remet_les_compteurs_a_zero(self, member, monkeypatch):
        import pywebpush

        appels = []
        monkeypatch.setattr(pywebpush, "webpush", lambda **kwargs: appels.append(kwargs))
        device = self._device(member)
        device.failures = 3
        device.last_error = "HTTP 503"
        device.save()

        assert push.send_push(member, "Titre", "Corps", "/menage/") is True

        device.refresh_from_db()
        assert device.failures == 0 and device.last_error == "" and device.last_success is not None
        assert appels[0]["timeout"] == push.PUSH_TIMEOUT
        assert json.loads(appels[0]["data"])["url"] == "/menage/"

    def test_abonnement_revoque_desactive_l_appareil(self, member, monkeypatch):
        import pywebpush

        def refuse(**kwargs):
            raise self._echec(410)

        monkeypatch.setattr(pywebpush, "webpush", refuse)
        device = self._device(member)

        assert push.send_push(member, "Titre") is False

        device.refresh_from_db()
        assert device.disabled is True
        assert "410" in device.last_error

    def test_cle_vapid_refusee_desactive_l_appareil(self, member, monkeypatch):
        import pywebpush

        def refuse(**kwargs):
            raise self._echec(403)

        monkeypatch.setattr(pywebpush, "webpush", refuse)
        device = self._device(member)

        push.send_push(member, "Titre")

        device.refresh_from_db()
        assert device.disabled is True and "403" in device.last_error

    def test_panne_temporaire_ne_desactive_pas_tout_de_suite(self, member, monkeypatch):
        import pywebpush

        def panne(**kwargs):
            raise self._echec(503)

        monkeypatch.setattr(pywebpush, "webpush", panne)
        device = self._device(member)

        push.send_push(member, "Titre")
        device.refresh_from_db()
        assert device.disabled is False and device.failures == 1

        for _ in range(push.MAX_FAILURES):
            push.send_push(member, "Titre")
        device.refresh_from_db()
        assert device.disabled is True and device.failures == push.MAX_FAILURES

    def test_coupure_reseau_comptee_comme_panne_temporaire(self, member, monkeypatch):
        import pywebpush

        def coupe(**kwargs):
            raise OSError("connexion refusée")

        monkeypatch.setattr(pywebpush, "webpush", coupe)
        device = self._device(member)

        push.send_push(member, "Titre")

        device.refresh_from_db()
        assert device.disabled is False and device.failures == 1
        assert "connexion refusée" in device.last_error

    def test_appareil_desactive_ne_recoit_rien(self, member, monkeypatch):
        import pywebpush

        appels = []
        monkeypatch.setattr(pywebpush, "webpush", lambda **kwargs: appels.append(kwargs))
        device = self._device(member)
        device.disabled = True
        device.save()

        assert push.send_push(member, "Titre") is False
        assert appels == []

    def test_sans_cles_vapid_aucun_envoi(self, member, settings, monkeypatch):
        import pywebpush

        settings.VAPID_PRIVATE_KEY = ""
        appels = []
        monkeypatch.setattr(pywebpush, "webpush", lambda **kwargs: appels.append(kwargs))
        self._device(member)

        assert push.send_push(member, "Titre") is False
        assert appels == []

    def test_nouvel_abonnement_reactive_l_appareil(self, member):
        device = self._device(member)
        device.disabled = True
        device.failures = 7
        device.last_error = "HTTP 410"
        device.save()

        push.subscribe(member, ABONNEMENT, user_agent="Navigateur")

        device.refresh_from_db()
        assert device.disabled is False and device.failures == 0 and device.last_error == ""


class TestAbonnement:
    def test_cle_publique_exposee(self, member_client, settings):
        settings.VAPID_PUBLIC_KEY = "cle-publique"

        data = member_client.get("/notifications/vapid/").json()

        assert data == {"key": "cle-publique", "enabled": True}

    def test_abonner_enregistre_l_appareil(self, member_client, member):
        response = _post_json(member_client, "/notifications/push/abonner/", ABONNEMENT)

        assert response.json()["ok"] is True
        device = PushDevice.objects.get(endpoint=ABONNEMENT["endpoint"])
        assert device.user_id == member.pk and device.disabled is False
        member.refresh_from_db()
        assert member.push_enabled is True

    def test_abonner_sans_endpoint_refuse(self, member_client):
        response = _post_json(member_client, "/notifications/push/abonner/", {"keys": {}})

        assert response.status_code == 400
        assert PushDevice.objects.count() == 0

    def test_etat_d_un_abonnement_inconnu(self, member_client):
        data = member_client.get("/notifications/push/etat/", {"endpoint": ABONNEMENT["endpoint"]}).json()

        assert data == {"known": False, "disabled": False}

    def test_etat_d_un_appareil_desactive(self, member_client, member):
        PushDevice.objects.create(user=member, endpoint=ABONNEMENT["endpoint"], disabled=True)

        data = member_client.get("/notifications/push/etat/", {"endpoint": ABONNEMENT["endpoint"]}).json()

        assert data == {"known": True, "disabled": True}

    def test_etat_ne_divulgue_pas_les_autres_comptes(self, member_client, admin):
        PushDevice.objects.create(user=admin, endpoint=ABONNEMENT["endpoint"])

        data = member_client.get("/notifications/push/etat/", {"endpoint": ABONNEMENT["endpoint"]}).json()

        assert data == {"known": False, "disabled": False}

    def test_desabonner(self, member_client, member):
        PushDevice.objects.create(user=member, endpoint=ABONNEMENT["endpoint"])

        member_client.post("/notifications/desabonner/", {"endpoint": ABONNEMENT["endpoint"]})

        assert PushDevice.objects.count() == 0

    def test_abonnement_exige_une_session(self, client, db):
        response = _post_json(client, "/notifications/push/abonner/", ABONNEMENT)

        assert response.status_code == 401
        assert PushDevice.objects.count() == 0


class TestFenetreActivation:
    """Pop-up d'activation à l'ouverture, ignorable avec « ne plus me le rappeler »."""

    @pytest.fixture(autouse=True)
    def _cles(self, settings):
        settings.VAPID_PUBLIC_KEY = "cle-publique"
        settings.VAPID_PRIVATE_KEY = "cle-privee"

    def _page(self, client):
        return client.get("/parametres/notifications/").content.decode()

    def test_fenetre_proposee_a_l_ouverture(self, member_client):
        page = self._page(member_client)

        assert 'data-push-prompt' in page
        assert "Ne plus me le rappeler" in page
        assert "Activer les notifications" in page

    def test_fenetre_absente_sans_cles_vapid(self, member_client, settings):
        settings.VAPID_PUBLIC_KEY = ""

        assert "data-push-prompt" not in self._page(member_client)

    def test_ne_plus_me_le_rappeler_masque_la_fenetre(self, member_client, member):
        response = _post_json(member_client, "/notifications/push/rappel/", {"ne_plus_rappeler": True})

        assert response.json() == {"ok": True, "ne_plus_rappeler": True}
        member.refresh_from_db()
        assert member.push_prompt_dismissed is True
        assert "data-push-prompt" not in self._page(member_client)

    def test_ne_plus_me_le_rappeler_se_reactive(self, member_client, member):
        _post_json(member_client, "/notifications/push/rappel/", {"ne_plus_rappeler": True})

        member_client.post("/notifications/push/rappel/", {"ne_plus_rappeler": "0"})

        member.refresh_from_db()
        assert member.push_prompt_dismissed is False
        assert "data-push-prompt" in self._page(member_client)

    def test_parametre_manquant_refuse(self, member_client):
        response = _post_json(member_client, "/notifications/push/rappel/", {})

        assert response.status_code == 400

    def test_fenetre_pour_un_seul_compte(self, member_client, admin):
        from django.test import Client

        autre = Client()
        autre.force_login(admin)
        _post_json(member_client, "/notifications/push/rappel/", {"ne_plus_rappeler": True})

        assert "data-push-prompt" not in self._page(member_client)
        assert "data-push-prompt" in self._page(autre)


class TestServiceWorkerEtReglages:
    def test_service_worker_gere_le_renouvellement_d_abonnement(self, client):
        worker = client.get("/service-worker.js").content.decode()

        assert "pushsubscriptionchange" in worker
        assert "mdl-csrf" in worker
        assert "showNotification" in worker

    def test_page_reglages_affiche_etat_et_derniere_erreur(self, member_client, member):
        PushDevice.objects.create(user=member, endpoint=ABONNEMENT["endpoint"], ua="Navigateur",
                                  failures=2, last_error="HTTP 410 — gone", disabled=True)

        page = member_client.get("/parametres/notifications/").content.decode()

        assert "HTTP 410 — gone" in page
        assert "désactivé" in page

    def test_test_push_signale_l_absence_d_appareil(self, member_client, settings):
        settings.VAPID_PUBLIC_KEY = "cle-publique"
        settings.VAPID_PRIVATE_KEY = "cle-privee"

        response = member_client.post("/notifications/test/", follow=True)

        assert any("Aucun appareil" in str(message) for message in response.context["messages"])
