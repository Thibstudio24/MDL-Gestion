"""Textes légaux par défaut : RGPD, charte, mentions, règlement."""
from __future__ import annotations

from django.urls import reverse

from core.models import LegalDocument


class TestGeneration:
    def test_quatre_textes_personnalises(self, db):
        from core.legal_texts import ensure_legal_texts

        assert ensure_legal_texts() == 4
        assert LegalDocument.objects.count() == 4
        rgpd = LegalDocument.objects.get(kind="rgpd")
        assert "CNIL" in rgpd.body and "10 ans" in rgpd.body and "portabilité" in rgpd.body
        charte = LegalDocument.objects.get(kind="charte")
        assert charte.requires_acceptance is True and charte.published is True
        mentions = LegalDocument.objects.get(kind="mentions")
        assert "alwaysdata" in mentions.body

    def test_jamais_de_doublon_ni_ecrasement(self, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        rgpd = LegalDocument.objects.get(kind="rgpd")
        rgpd.body = "Texte réécrit par l'association."
        rgpd.save()
        assert ensure_legal_texts() == 0
        assert LegalDocument.objects.get(kind="rgpd").body == "Texte réécrit par l'association."

    def test_bouton_des_reglages(self, admin_client):
        reponse = admin_client.post(reverse("settings:settings_texts_generate"))
        assert reponse.status_code == 302
        assert LegalDocument.objects.count() == 4

    def test_bouton_reserve_aux_administrateurs(self, member_client):
        reponse = member_client.post(reverse("settings:settings_texts_generate"))
        assert reponse.status_code in (302, 403)
        assert LegalDocument.objects.count() == 0


class TestCharteObligatoire:
    """Tant que la version courante n'est pas acceptée : fenêtre centrale bloquante, rien d'autre."""

    def test_fenetre_bloquante_sur_toutes_les_pages(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        for url in ("/", "/planning/", "/menage/", "/parametres/", "/membres/"):
            page = member_client.get(url)
            contenu = page.content.decode()

            assert page.status_code == 403, url
            assert "Vous devez accepter la charte pour continuer" in contenu
            assert "J'accepte la charte" in contenu and 'name="accept"' in contenu
            # Aucune navigation du site derrière la fenêtre : le membre ne peut rien faire.
            assert 'class="sidebar' not in contenu and "/deconnexion/" in contenu

    def test_les_requetes_de_donnees_sont_refusees(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        reponse = member_client.post("/parametres/prefs/", data="{}", content_type="application/json",
                                     headers={"x-requested-with": "fetch"})

        assert reponse.status_code == 403
        assert reponse.json()["error"] == "charte_requise"

    def test_acceptation_horodatee(self, member_client, member, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        charte = LegalDocument.objects.get(kind="charte")
        reponse = member_client.post(reverse("auth:charte_accept"), {"accept": "on", "next": "/planning/"})

        assert reponse.status_code == 302 and reponse["Location"] == "/planning/"
        acceptation = member.legal_acceptances.get(document=charte)
        assert acceptation.version == charte.version
        assert acceptation.accepted_at is not None and acceptation.ip == "127.0.0.1"
        assert member_client.get("/").status_code == 200
        # Une deuxième validation ne crée pas de doublon.
        member_client.post(reverse("auth:charte_accept"), {"accept": "on"})
        assert member.legal_acceptances.filter(document=charte).count() == 1

    def test_sans_case_cochee_rien_nest_enregistre(self, member_client, member, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        reponse = member_client.post(reverse("auth:charte_accept"), {})

        assert reponse.status_code == 403
        assert "Cochez la case" in reponse.content.decode()
        assert member.legal_acceptances.count() == 0
        assert member_client.get("/").status_code == 403

    def test_nouvelle_version_a_reaccepter(self, member_client, member, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        member_client.post(reverse("auth:charte_accept"), {"accept": "on"})
        assert member_client.get("/").status_code == 200

        charte = LegalDocument.objects.get(kind="charte")
        charte.body += "\n\nArticle ajouté."
        charte.save()
        assert LegalDocument.objects.get(pk=charte.pk).version == 2
        assert member_client.get("/").status_code == 403

        member_client.post(reverse("auth:charte_accept"), {"accept": "on"})
        assert member.legal_acceptances.filter(document=charte, version=2).exists()
        assert member_client.get("/").status_code == 200

    def test_la_deconnexion_reste_possible(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        reponse = member_client.post("/deconnexion/")

        assert reponse.status_code == 302 and reponse["Location"] == "/connexion/"
        assert member_client.get("/").status_code == 302

    def test_sans_charte_obligatoire_le_site_reste_ouvert(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        LegalDocument.objects.filter(kind="charte").update(requires_acceptance=False)

        assert member_client.get("/").status_code == 200

    def test_retour_securise_apres_acceptation(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        reponse = member_client.post(reverse("auth:charte_accept"),
                                     {"accept": "on", "next": "https://evil.example/"})

        assert reponse["Location"] == "/"

    def test_la_page_bienvenue_ne_demande_plus_la_charte(self, member_client, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        member_client.post(reverse("auth:charte_accept"), {"accept": "on"})
        page = member_client.get(reverse("auth:welcome"))

        assert page.status_code == 200
        assert 'name="accept_charte"' not in page.content.decode()


class TestQuiNAcceptePas:
    """Voir précisément quels membres n'ont pas accepté la version courante."""

    @staticmethod
    def _accepte(client, user):
        client.force_login(user)
        return client.post(reverse("auth:charte_accept"), {"accept": "on"})

    def test_les_textes_legaux_nomment_les_membres_sans_acceptation(self, client, member, admin, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        self._accepte(client, admin)

        page = client.get(reverse("settings:settings_texts"))
        contenu = page.content.decode()
        suivi = page.context["suivi"][0]

        assert suivi["membres"] == 2 and suivi["acceptes"] == 1
        assert [ligne["membre"].pk for ligne in suivi["manquants"]] == [member.pk]
        assert suivi["manquants"][0]["derniere"] is None
        assert "Qui n'a pas encore accepté" in contenu
        assert member.email in contenu and "1 sur 2 membre(s) actif(s)" in contenu

    def test_les_textes_legaux_montrent_la_derniere_acceptation(self, client, member, admin, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        self._accepte(client, member)
        self._accepte(client, admin)
        charte = LegalDocument.objects.get(kind="charte")
        charte.body += "\n\nArticle ajouté."
        charte.save()
        self._accepte(client, admin)

        suivi = client.get(reverse("settings:settings_texts")).context["suivi"][0]

        assert suivi["document"].version == 2
        assert [ligne["membre"].pk for ligne in suivi["manquants"]] == [member.pk]
        assert suivi["manquants"][0]["derniere"].version == 1

    def test_filtre_des_membres_sans_charte(self, client, member, admin, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        self._accepte(client, admin)

        page = client.get("/membres/?charte=non")
        contenu = page.content.decode()

        assert [m.pk for m in page.context["page_obj"]] == [member.pk]
        assert "Charte non acceptée" in contenu and "à accepter" in contenu

    def test_colonne_charte_et_export_csv(self, client, member, admin, db):
        from core.legal_texts import ensure_legal_texts

        ensure_legal_texts()
        self._accepte(client, admin)

        page = client.get("/membres/").content.decode()
        export = client.get("/membres/export/?charte=non")

        assert page.count("à jour") == 1 and page.count("à accepter") == 1
        assert b"Charte" in export.content and "à accepter".encode() in export.content
        assert member.email.encode() in export.content and admin.email.encode() not in export.content

    def test_alerte_du_tableau_de_bord(self, client, member, admin, db):
        from core.legal_texts import ensure_legal_texts
        from core.services import health_alerts

        ensure_legal_texts()
        self._accepte(client, admin)

        assert any(a["kind"] == "charte" and a["url"] == "/membres/?charte=non" and "1 membres" in a["message"]
                   for a in health_alerts(admin))
        assert any(a["kind"] == "charte" and "Vous n'avez pas" in a["message"] for a in health_alerts(member))

    def test_pas_de_charte_obligatoire_pas_de_colonne(self, admin_client, db):
        page = admin_client.get("/membres/")

        assert page.context["charte_active"] is False
        assert "Charte non acceptée" not in page.content.decode()
