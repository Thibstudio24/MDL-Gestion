"""Membres : invitations, changement de rôle, protection du dernier administrateur."""
from __future__ import annotations

import pytest
from django.utils import timezone

from accounts import services


class TestInvitations:
    def test_un_code_sans_caracteres_ambigus(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        _user, invitation = services.create_member(email="nouveau@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        assert len(invitation.code) == 6
        assert not set(invitation.code) & set("O0I1")

    def test_le_compte_cree_est_en_attente(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        user, _invitation = services.create_member(email="attente@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        assert user.status == "pending"

    def test_acceptation_valide_le_compte(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        _user, invitation = services.create_member(email="accepte@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        ok, message = services.accept_invitation(invitation, "MotDePasse-Solide-2026")
        assert ok is True, message
        invitation.user.refresh_from_db()
        assert invitation.user.status == "active"

    def test_une_invitation_expiree_est_refusee(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        _user, invitation = services.create_member(email="expire@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        invitation.expires_at = timezone.now() - timezone.timedelta(days=1)
        invitation.save(update_fields=["expires_at"])
        ok, _message = services.accept_invitation(invitation, "MotDePasse-Solide-2026")
        assert ok is False

    def test_renouvellement_prolonge_la_validite(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        _user, invitation = services.create_member(email="renouveler@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        before = invitation.expires_at
        invitation.renew(30)
        assert invitation.expires_at > before

    def test_revocation_en_expirant_linvitation(self, db):
        from tests.factories import make_role

        role = make_role("Invité")
        _user, invitation = services.create_member(email="revoque@example.test", first_name="Léa",
                                                   last_name="Martin", role=role)
        assert invitation.is_valid is True
        invitation.expires_at = timezone.now()
        invitation.save(update_fields=["expires_at"])
        assert invitation.is_valid is False


class TestRoles:
    def test_changement_de_role_trace(self, member, admin):
        from tests.factories import make_role

        new_role = make_role("Trésorier de test")
        services.change_role(member, new_role, admin)
        member.refresh_from_db()
        assert member.role_id == new_role.pk

    def test_le_dernier_administrateur_ne_peut_pas_etre_retire(self, admin):
        assert services.last_administrator(admin) is True

    def test_un_second_administrateur_peut_etre_retire(self, db):
        from tests.factories import make_admin

        first = make_admin("premier@example.test")
        second = make_admin("second@example.test")
        assert services.last_administrator(second) is False
        assert services.active_administrators() >= 2
        assert first.pk != second.pk


class TestAnonymisation:
    def test_anonymiser_pseudonymise_sans_supprimer_le_compte(self, member):
        identifier = member.pk
        member.anonymize()
        member.refresh_from_db()
        assert member.pk == identifier
        assert member.status == "anonymized"
        assert member.first_name == "Membre" and member.last_name == "supprimé"
        assert member.email.startswith("anonyme-") and member.email.endswith("@supprime.invalid")
        assert member.totp_enabled is False

    def test_le_compte_anonymise_ne_peut_plus_se_connecter(self, client, member):
        member.anonymize()
        response = client.post("/connexion/", {"email": "membre-test@example.test",
                                               "password": "MotDePasse-Solide-2026"})
        assert not response.wsgi_request.user.is_authenticated


class TestPagesMembres:
    def test_liste_des_membres(self, admin_client):
        assert admin_client.get("/membres/").status_code == 200

    def test_fiche_membre(self, admin_client, member):
        assert admin_client.get("/membres/%d/" % member.pk).status_code == 200

    def test_export_des_membres(self, admin_client):
        response = admin_client.get("/membres/export/")
        assert response.status_code == 200

    def test_un_lecteur_ne_peut_pas_inviter(self, db, client):
        from tests.factories import make_role, make_user

        role = make_role("Lecteur membres", levels={"dashboard": 1, "members": 1})
        user = make_user("lecteur-membres@example.test", role=role)
        client.force_login(user)
        assert client.get("/membres/inviter/").status_code == 403


class TestPhotoMembre:
    """Photo de profil : miniature à côté du nom dans la liste, photo entière sur la fiche."""

    @pytest.fixture
    def photo(self, tmp_path, settings):
        """Une photo 600 × 400 et un dossier de médias jetable."""
        from PIL import Image

        settings.MEDIA_ROOT = tmp_path / "media"
        chemin = tmp_path / "portrait.png"
        Image.new("RGB", (600, 400), "navy").save(chemin)
        return chemin

    def _envoyer(self, member, photo, nom="portrait.png"):
        from django.core.files import File

        with photo.open("rb") as source:
            member.photo.save(nom, File(source), save=True)
        return member.photo.name

    def _miniature(self, nom):
        """Chemin attendu de la miniature : le même dossier, un sous-dossier « miniatures »."""
        dossier, _, fichier = nom.rpartition("/")
        return "%s/miniatures/%s" % (dossier, fichier)

    def test_la_miniature_est_creee_a_la_volee(self, member, photo):
        from django.core.files.storage import default_storage
        from PIL import Image

        nom = self._envoyer(member, photo)

        assert member.photo_miniature == self._miniature(nom)
        assert member.photo_miniature.startswith("avatars/")
        with default_storage.open(member.photo_miniature) as miniature:
            image = Image.open(miniature)
            assert max(image.size) == services.MINIATURE_TAILLE
            assert image.format == "PNG"

    def test_la_miniature_n_est_pas_recréée(self, member, photo):
        from django.core.files.storage import default_storage

        self._envoyer(member, photo)
        cible = member.photo_miniature
        with default_storage.open(cible) as miniature:
            avant = miniature.read()

        assert member.photo_miniature == cible
        with default_storage.open(cible) as miniature:
            assert miniature.read() == avant

    def test_sans_photo_il_n_y_a_pas_de_miniature(self, member):
        assert member.photo_miniature == ""

    def test_un_fichier_illisible_retombe_sur_la_photo(self, member, tmp_path, settings):
        from django.core.files.base import ContentFile

        settings.MEDIA_ROOT = tmp_path / "media"
        member.photo.save("faux.png", ContentFile(b"pas une image"), save=True)

        assert member.photo_miniature == member.photo.name

    def test_la_liste_affiche_la_miniature(self, admin_client, member, photo):
        nom = self._envoyer(member, photo)

        page = admin_client.get("/membres/").content.decode()

        assert "/fichiers/" + self._miniature(nom) in page
        assert 'class="avatar avatar-md"' in page
        assert "Photo de Camille Test" in page

    def test_la_liste_affiche_les_initiales_sans_photo(self, admin_client, member):
        page = admin_client.get("/membres/").content.decode()

        assert '<span class="avatar avatar-md">CT</span>' in page

    def test_la_fiche_affiche_la_photo_en_grand(self, admin_client, member, photo):
        nom = self._envoyer(member, photo)

        page = admin_client.get("/membres/%d/" % member.pk).content.decode()

        assert "/fichiers/" + nom in page          # la photo entière, pas la miniature
        assert "miniatures" not in page
        assert 'class="avatar avatar-lg"' in page

    def test_la_miniature_est_servie_comme_image(self, admin_client, member, photo):
        nom = self._envoyer(member, photo)
        cible = self._miniature(nom)
        assert admin_client.get("/membres/").status_code == 200   # la liste crée la miniature

        response = admin_client.get("/fichiers/" + cible)

        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_anonymiser_efface_la_photo_et_sa_miniature(self, member, photo):
        from django.core.files.storage import default_storage

        nom = self._envoyer(member, photo)
        miniature = member.photo_miniature

        member.anonymize()

        assert not default_storage.exists(nom)
        assert not default_storage.exists(miniature)

    def test_supprimer_definitivement_efface_la_photo_et_sa_miniature(self, admin_client, member, photo):
        from django.core.files.storage import default_storage

        nom = self._envoyer(member, photo)
        miniature = member.photo_miniature

        response = admin_client.post("/membres/%d/supprimer/" % member.pk, {"confirmation": "SUPPRIMER"})

        assert response.status_code == 302
        assert not default_storage.exists(nom)
        assert not default_storage.exists(miniature)

    def test_remplacer_la_photo_efface_l_ancienne_miniature(self, admin_client, member, photo, tmp_path):
        from django.core.files.storage import default_storage
        from PIL import Image

        ancienne = self._envoyer(member, photo)
        ancienne_miniature = member.photo_miniature
        autre = tmp_path / "nouveau.png"
        Image.new("RGB", (300, 300), "darkred").save(autre)

        with autre.open("rb") as source:
            response = admin_client.post("/membres/%d/modifier/" % member.pk, {
                "first_name": member.first_name, "last_name": member.last_name, "email": member.email,
                "display_function": "", "phone": "", "gender": "", "role": member.role_id,
                "status": member.status, "photo": source})

        assert response.status_code == 302, response.content[:300]
        member.refresh_from_db()
        assert member.photo.name != ancienne
        assert not default_storage.exists(ancienne_miniature)
        assert default_storage.exists(member.photo_miniature)
