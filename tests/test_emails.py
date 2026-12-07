"""Audit des outils qui envoient des e-mails : chacun doit mettre son courriel en file.

Les envois SMTP réels sont couverts par ``test_smtp_settings.py`` ; ici on vérifie que
chaque écran ou service qui *annonce* un e-mail en met bien un en file d'attente, et que
les réglages (matrice, case « doublé par courriel ») sont respectés.
"""
from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from mail import services
from mail.models import Broadcast, Outbox, Recipient
from notifications import services as notifications

MOT_DE_PASSE = "MotDePasse-Solide-2026"


@pytest.fixture
def broadcast(db, admin):
    return Broadcast.objects.create(subject="Rentrée", body="**Bonjour** à tous", kind="info",
                                    audience="all", created_by=admin)


class TestComptes:
    def test_invitation_par_l_ecran_membres(self, admin_client, member_role):
        admin_client.post(reverse("members:members_invite"), {
            "first_name": "Léa", "last_name": "Martin", "email": "lea@example.test",
            "role": member_role.pk, "days": "7"})

        item = Outbox.objects.get(to_email="lea@example.test")
        assert item.kind == "invitation" and item.html_body and item.urgent is False

    def test_mot_de_passe_oublie(self, client, member):
        client.post(reverse("password_reset"), {"email": member.email})

        item = Outbox.objects.get(to_email=member.email)
        assert item.kind == "password_reset" and item.urgent is True
        assert "/reinitialiser/" in item.text_body

    def test_mot_de_passe_provisoire_par_admin(self, admin_client, member):
        admin_client.post(reverse("members:members_reset_password", args=[member.pk]))

        item = Outbox.objects.get(to_email=member.email)
        assert item.kind == "security" and item.urgent is True
        assert "provisoire" in item.text_body

    def test_changement_d_adresse_previent_les_deux_boites(self, member_client, member):
        member_client.post(reverse("settings_me:settings_profile"),
                           {"email": "nouvelle@example.test", "password": MOT_DE_PASSE})

        assert set(Outbox.objects.values_list("to_email", flat=True)) == {
            member.email, "nouvelle@example.test"}

    def test_changement_de_mot_de_passe_alerte(self, member_client, member):
        member_client.post(reverse("settings_me:settings_security"), {
            "old_password": MOT_DE_PASSE, "new_password1": "Autre-MotDePasse-2026",
            "new_password2": "Autre-MotDePasse-2026"})

        assert Outbox.objects.filter(to_email=member.email, subject="Un mot de passe a été changé").exists()

    def test_alerte_de_securite_en_e_mail_par_defaut(self, member):
        result = notifications.notify(member, "security", "Votre A2F a été désactivée",
                                      "L'authentification à deux facteurs a été coupée.")

        assert result["email"] is True
        assert Outbox.objects.filter(to_email=member.email, kind="security").exists()

    def test_un_membre_qui_refuse_les_e_mails_n_en_recoit_pas(self, member):
        member.set_pref("receive_personal_email", False)

        result = notifications.notify(member, "security", "Alerte", "Corps")

        assert result["email"] is False and result["inapp"] is True
        assert Outbox.objects.count() == 0

    def test_une_panne_de_file_est_journalisee_sans_casser_l_action(self, member, monkeypatch):
        from unittest.mock import Mock

        import mail.services as ms

        def casse(*args, **kwargs):
            raise RuntimeError("base verrouillée")

        monkeypatch.setattr(ms, "queue_email", casse)
        journal = Mock()
        monkeypatch.setattr(notifications, "logger", journal)

        result = notifications.notify(member, "security", "Alerte", "Corps")

        assert result == {"inapp": True, "email": False, "push": False}
        assert journal.exception.called


class TestDiffusions:
    def test_diffusion_doublee_par_courriel(self, broadcast, admin, member):
        services.send_broadcast(broadcast, admin)

        assert Outbox.objects.filter(to_email=member.email, kind="mail").exists()

    def test_diffusion_sans_courriel(self, broadcast, admin, member):
        from notifications.models import Notification

        broadcast.notify_email = False
        broadcast.save(update_fields=["notify_email"])
        services.send_broadcast(broadcast, admin)

        assert Outbox.objects.count() == 0
        assert Notification.objects.filter(user=member, kind="mail").exists()

    def test_message_important_force_l_e_mail_malgre_la_matrice(self, broadcast, admin, member):
        from core.models import Setting

        Setting.set("notifications", "matrice", {"mail": {"inapp": True, "email": False, "push": False}})
        broadcast.kind = "important"
        broadcast.save(update_fields=["kind"])

        services.send_broadcast(broadcast, admin)

        assert Outbox.objects.filter(to_email=member.email, kind="mail").exists()

    def test_message_important_sans_courriel_ne_force_rien(self, broadcast, admin, member):
        broadcast.kind = "alert"
        broadcast.notify_email = False
        broadcast.save(update_fields=["kind", "notify_email"])

        services.send_broadcast(broadcast, admin)

        assert Outbox.objects.count() == 0

    def test_relance_des_non_lecteurs(self, broadcast, admin, member):
        from notifications.models import Notification

        services.send_broadcast(broadcast, admin)
        Outbox.objects.all().delete()
        Notification.objects.all().delete()
        attendus = Recipient.objects.filter(broadcast=broadcast, read_at__isnull=True).count()

        report = services.remind_unread(broadcast, admin)

        assert attendus == 2 and report["membres"] == attendus and report["email"] == attendus
        item = Outbox.objects.get(to_email=member.email)
        assert item.kind == "mail_reminder" and item.subject.startswith("Rappel : ")
        assert Notification.objects.filter(user=member, kind="mail_reminder").exists()

    def test_relance_ignore_ceux_qui_ont_lu(self, broadcast, admin, member):
        services.send_broadcast(broadcast, admin)
        for recipient in Recipient.objects.filter(broadcast=broadcast):
            services.mark_read(recipient)
        Outbox.objects.all().delete()

        assert services.remind_unread(broadcast, admin) == {"membres": 0, "inapp": 0, "email": 0, "push": 0}
        assert Outbox.objects.count() == 0

    def test_bouton_relancer_les_non_lecteurs(self, admin_client, broadcast, admin, member):
        from audit.models import AuditEntry

        services.send_broadcast(broadcast, admin)
        Outbox.objects.all().delete()

        response = admin_client.post(reverse("mail:remind_unread", args=[broadcast.pk]), follow=True)

        assert response.status_code == 200
        assert Outbox.objects.filter(kind="mail_reminder", to_email=member.email).exists()
        assert AuditEntry.objects.filter(action="mail.reminder_sent").exists()
        assert any("Relance envoyée" in str(message) for message in response.context["messages"])
        assert "Relancer les non-lecteurs" in response.content.decode()

    def test_relance_refusee_avant_envoi(self, admin_client, broadcast, member):
        response = admin_client.post(reverse("mail:remind_unread", args=[broadcast.pk]), follow=True)

        assert Outbox.objects.count() == 0
        assert any("pas encore été envoyé" in str(message) for message in response.context["messages"])


class TestFileSmtp:
    def test_un_courriel_ignore_ne_bloque_pas_une_nouvelle_tentative(self, db):
        """SMTP coupé puis réactivé : le même message doit pouvoir repartir."""
        premier = services.queue_email(to_email="a@example.test", subject="S", text_body="B", kind="info")
        Outbox.objects.filter(pk=premier.pk).update(status="skipped", error="SMTP désactivé")

        second = services.queue_email(to_email="a@example.test", subject="S", text_body="B", kind="info")

        assert second.pk != premier.pk and second.status == "queued"
        assert Outbox.objects.count() == 2

    def test_un_courriel_envoye_n_est_pas_duplique(self, db):
        premier = services.queue_email(to_email="a@example.test", subject="S", text_body="B", kind="info")
        Outbox.objects.filter(pk=premier.pk).update(status="sent", sent_at=timezone.now())

        second = services.queue_email(to_email="a@example.test", subject="S", text_body="B", kind="info")

        assert second.pk == premier.pk and Outbox.objects.count() == 1

    def test_la_page_smtp_montre_la_file(self, admin_client, db):
        """L'aperçu « File d'attente » de Réglages → Envois doit lister les courriels."""
        Outbox.objects.create(to_email="a@example.test", subject="Sujet visible", text_body="B")

        page = admin_client.get(reverse("settings:settings_smtp")).content.decode()

        assert "Sujet visible" in page and "a@example.test" in page

    def test_deux_campagnes_relancees_ne_se_confondent_pas(self, year, admin, member):
        """Le sujet porte le nom de la campagne : la déduplication de 10 min ne fusionne pas deux relances."""
        from plannings import services as plannings_services
        from tests.factories import make_campaign

        premiere = make_campaign(year, label="Semaine 1", published=True)
        seconde = make_campaign(year, label="Semaine 2", published=True)
        plannings_services.send_reminder(premiere, admin)
        plannings_services.send_reminder(seconde, admin)

        sujets = set(Outbox.objects.filter(to_email=member.email).values_list("subject", flat=True))
        assert sujets == {"Planning « Semaine 1 » : il manque votre réponse",
                          "Planning « Semaine 2 » : il manque votre réponse"}


class TestJournal:
    """Chaque outil qui envoie un e-mail doit laisser une trace dans le journal d'audit."""

    def test_relance_du_menage_journalisee(self, chore_campaign, admin, member):
        from audit.models import AuditEntry
        from chores import services as chores_services

        chores_services.generate_assignments(chore_campaign, admin)
        Outbox.objects.all().delete()

        report = chores_services.relance(chore_campaign, admin)

        assert report["membres"] >= 1 and report["email"] == report["membres"]
        assert AuditEntry.objects.filter(action="chores.reminder_sent").exists()
        assert Outbox.objects.filter(to_email=member.email, kind="menage_relance").exists()

    def test_relance_du_planning_journalisee(self, year, admin, member):
        from audit.models import AuditEntry
        from plannings import services as plannings_services
        from tests.factories import make_campaign

        plannings_services.send_reminder(make_campaign(year, label="Semaine 3", published=True), admin)

        assert AuditEntry.objects.filter(action="planning.reminder_sent").exists()

    def test_invitation_envoyee_journalisee(self, admin_client, member_role):
        from audit.models import AuditEntry

        admin_client.post(reverse("members:members_invite"), {
            "first_name": "Zoé", "last_name": "Durand", "email": "zoe@example.test",
            "role": member_role.pk, "days": "7"})

        assert AuditEntry.objects.filter(action="member.invited").exists()


class TestMatrice:
    def test_les_relances_ont_l_e_mail_par_defaut(self):
        matrix = notifications.admin_matrix()

        for key in ("planning_reminder", "menage_relance", "mail_reminder", "campaign_deadline",
                    "planning_published", "menage_assigned", "bilan_generated", "security", "invitation"):
            assert matrix[key]["email"] is True, key
        # Le rappel automatique du cron reste dans l'application : pas un e-mail par jour.
        assert matrix["menage_reminder"]["email"] is False

    def test_les_relances_ne_sont_pas_obligatoires(self):
        assert not {"planning_reminder", "menage_relance", "mail_reminder"} & notifications.MANDATORY

    def test_la_matrice_enregistree_ne_casse_pas_les_nouveaux_evenements(self, admin_client):
        """Un administrateur qui a déjà enregistré sa matrice garde ses choix, sauf pour les événements ajoutés depuis."""
        from core.models import Setting

        Setting.set("notifications", "matrice", {"campaign_deadline": {"inapp": True, "email": False, "push": False}})

        matrix = notifications.admin_matrix()

        assert matrix["campaign_deadline"]["email"] is False
        assert matrix["planning_reminder"]["email"] is True


class TestCron:
    def test_relance_des_invitations_qui_expirent(self, db, member_role):
        from datetime import timedelta

        from accounts import services as comptes

        _user, invitation = comptes.create_member(email="expire@example.test", first_name="Léa",
                                                  last_name="Martin", role=member_role)
        invitation.expires_at = timezone.now() + timedelta(days=1)
        invitation.save(update_fields=["expires_at"])

        assert comptes.remind_invitations() == 1
        item = Outbox.objects.get(to_email="expire@example.test")
        assert "expire demain" in item.subject
        invitation.refresh_from_db()
        assert invitation.reminder_count == 1
        # Le garde-fou de 12 heures empêche une relance à chaque passage du cron.
        assert comptes.remind_invitations() == 0
