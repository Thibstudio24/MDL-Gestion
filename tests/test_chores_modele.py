"""Liste des tâches du planning de ménage : export CSV, import après modification."""
from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from chores import modele, services
from chores.models import Assignment, Task
from tests.factories import make_role, make_user


def fichier(contenu: str, nom: str = "taches.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(nom, contenu.encode("utf-8"), content_type="text/csv")


def lignes(*rows: str) -> str:
    return "\r\n".join(("Tâche;Jour;Lieu", *rows)) + "\r\n"


def ligne_de(export: str, label: str) -> str:
    return next(ligne for ligne in export.splitlines() if ligne.startswith(label + ";"))


def tache(campaign, label: str, weekday: int = 1, zone: str = "Local MDL") -> Task:
    return Task.objects.create(campaign=campaign, label=label, weekday=weekday, zone=zone)


@pytest.fixture
def viewer_client(client, db):
    """Rôle « consultation seule » du module ménage : il ne doit ni exporter ni importer."""
    role = make_role("Consultation ménage", levels={"dashboard": 1, "planning_menage": 1})
    client.force_login(make_user("consultation@example.test", role=role))
    return client


class TestExport:
    def test_la_liste_contient_les_taches(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        tache = Task.objects.filter(campaign=chore_campaign).first()

        contenu = modele.export_csv(chore_campaign)

        assert contenu.startswith("\ufeffTâche;Jour;Lieu\r\n")
        assert ligne_de(contenu, tache.label) == "%s;%s;%s" % (
            tache.label, tache.get_weekday_display(), tache.zone)
        assert len(contenu.splitlines()) == Task.objects.filter(campaign=chore_campaign).count() + 1

    def test_aucune_colonne_de_membre(self, chore_campaign, member, admin):
        """Le modèle ne contient que la liste des tâches : pas de membre, pas d'attribution."""
        services.attribuer(chore_campaign, admin)

        contenu = modele.export_csv(chore_campaign)

        assert "Membre" not in contenu and "E-mail" not in contenu
        assert member.email not in contenu and member.get_full_name() not in contenu
        assert ";;" not in contenu  # trois colonnes pleines sur chaque ligne

    def test_une_formule_de_tableur_est_neutralisee(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        Task.objects.filter(campaign=chore_campaign).update(label="=HYPERLINK(\"http://x\")")

        contenu = modele.export_csv(chore_campaign)

        assert "'=HYPERLINK" in contenu and ";=HYPERLINK" not in contenu

    def test_export_par_la_page(self, admin_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)

        response = admin_client.get(reverse("chores:modele_export", args=[chore_campaign.pk]))

        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv; charset=utf-8"
        assert "taches-menage-" in response["Content-Disposition"] and ".csv" in response["Content-Disposition"]
        assert response.content.decode("utf-8").startswith("\ufeffTâche;Jour;Lieu")

    def test_export_refuse_en_consultation_seule(self, viewer_client, chore_campaign):
        assert viewer_client.get(reverse("chores:modele_export", args=[chore_campaign.pk])).status_code == 403


class TestLecture:
    def test_virgule_et_tabulation_sont_acceptees(self):
        assert len(modele.read_rows(io.StringIO("Tâche,Jour\nCuisine,lundi\n"))) == 1
        assert len(modele.read_rows(io.StringIO("Tâche\tJour\nCuisine\tlundi\n"))) == 1

    def test_bom_et_latin1_sont_lus(self):
        assert modele.read_rows(io.BytesIO("Tâche;Jour\nCuisine;lundi\n".encode("utf-8-sig")))[0]["tache"] == "Cuisine"
        assert modele.read_rows(io.BytesIO("Tâche;Jour\nCuisine;lundi\n".encode("latin-1")))[0]["jour"] == "lundi"

    def test_les_lignes_vides_sont_ignorees(self):
        assert len(modele.read_rows(io.StringIO("Tâche;Jour\nCuisine;lundi\n\n;;\n"))) == 1

    def test_les_colonnes_sont_reconnues_sans_accents(self):
        rows = modele.read_rows(io.StringIO("Libellé;Day;Zone\nCuisine;1;Hall\n"))

        assert rows[0] == {"tache": "Cuisine", "jour": "1", "lieu": "Hall"}

    def test_les_colonnes_de_membre_sont_ignorees(self):
        """Un ancien fichier « Tâche ; Jour ; Lieu ; Membre ; E-mail » reste lisible."""
        rows = modele.read_rows(io.StringIO("Tâche;Jour;Lieu;Membre;E-mail\nCuisine;lundi;Hall;Léa;lea@x.test\n"))

        assert rows[0] == {"tache": "Cuisine", "jour": "lundi", "lieu": "Hall"}

    def test_colonnes_manquantes(self):
        with pytest.raises(ValueError, match="Colonnes introuvables"):
            modele.read_rows(io.StringIO("Nom;Adresse\nLéa;lea@x.test\n"))

    def test_fichier_vide(self):
        with pytest.raises(ValueError, match="vide"):
            modele.read_rows(io.StringIO("   \n"))

    def test_fichier_trop_gros(self):
        with pytest.raises(ValueError, match="1 Mo"):
            modele.read_rows(io.BytesIO(b"x" * (modele.MAX_OCTETS + 1)))

    def test_trop_de_lignes(self):
        with pytest.raises(ValueError, match="lignes"):
            modele.read_rows(io.StringIO("Tâche;Jour\n" + "Cuisine;lundi\n" * (modele.MAX_LIGNES + 1)))


class TestImport:
    def test_le_fichier_devient_la_liste_des_taches(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL",
            "Hall;mardi;Hall",
            "Toilettes;mercredi;Toilettes",
            "Bureau;jeudi;Bureau",
            "Cour;vendredi;Cour",
            "Réserve;samedi;Réserve"))), admin)

        assert rapport == {"taches_creees": 6, "taches_conservees": 0, "taches_modifiees": 0,
                           "taches_supprimees": 5, "taches_attribuees_conservees": 0}
        assert set(Task.objects.filter(campaign=chore_campaign).values_list("label", "weekday", "zone")) == {
            ("Cuisine", 1, "Local MDL"), ("Hall", 2, "Hall"), ("Toilettes", 3, "Toilettes"),
            ("Bureau", 4, "Bureau"), ("Cour", 5, "Cour"), ("Réserve", 6, "Réserve")}

    def test_aller_retour_sans_changement_ne_touche_rien(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        avant = set(Task.objects.values_list("pk", "label", "weekday", "zone"))

        rapport = modele.import_planning(
            chore_campaign, modele.read_rows(io.StringIO(modele.export_csv(chore_campaign))), admin)

        assert rapport["taches_conservees"] == 5 and rapport["taches_creees"] == 0
        assert rapport["taches_modifiees"] == 0 and rapport["taches_supprimees"] == 0
        assert set(Task.objects.values_list("pk", "label", "weekday", "zone")) == avant

    def test_changer_un_jour_et_un_lieu(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        tache = Task.objects.filter(campaign=chore_campaign).first()
        export = modele.export_csv(chore_campaign).replace(
            ligne_de(modele.export_csv(chore_campaign), tache.label), "%s;jeudi;Hall" % tache.label)

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(export)), admin)

        assert rapport["taches_modifiees"] == 1 and rapport["taches_conservees"] == 4
        tache.refresh_from_db()
        assert (tache.weekday, tache.zone) == (4, "Hall")  # jeudi

    def test_le_lieu_vide_reprend_la_valeur_par_defaut(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes("Cuisine;lundi;"))), admin)
        assert Task.objects.get(campaign=chore_campaign).zone == "Local MDL"

    def test_une_ligne_invalide_ne_modifie_rien(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        avant = list(Task.objects.values_list("pk", "label", "weekday", "zone"))

        with pytest.raises(ValueError, match="jour « lundi matin » inconnu"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL", "Hall;lundi matin;Hall"))), admin)

        assert list(Task.objects.values_list("pk", "label", "weekday", "zone")) == avant

    def test_plusieurs_erreurs_sont_toutes_signalees(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        with pytest.raises(ValueError) as exc:
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                ";lundi;Hall", "Cuisine;jamais;Hall", "x" * 161 + ";lundi;Hall", "Cuisine;lundi;Hall"))), admin)
        assert len(exc.value.args[0]) == 3

    def test_les_attributions_ne_sont_jamais_touchees(self, chore_campaign, member, admin):
        """Le fichier ne gère que la liste : qui fait quoi, quel jour, ne change pas."""
        services.attribuer(chore_campaign, admin)
        avant = set(Assignment.objects.values_list("pk", "member_id", "weekday", "zone", "task", "status"))
        tache = Task.objects.filter(campaign=chore_campaign).first()
        export = modele.export_csv(chore_campaign).replace(
            ligne_de(modele.export_csv(chore_campaign), tache.label), "%s;dimanche;Hall" % tache.label)

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(export)), admin)

        assert rapport["taches_modifiees"] == 1
        assert set(Assignment.objects.values_list("pk", "member_id", "weekday", "zone", "task", "status")) == avant
        assert Assignment.objects.get(task_def=tache).weekday != 0  # l'attribution garde son jour

    def test_une_tache_attribuee_n_est_pas_retiree(self, chore_campaign, member, admin):
        services.attribuer(chore_campaign, admin)
        attribuee = Task.objects.filter(campaign=chore_campaign, assignments__isnull=False).first()
        assignment = Assignment.objects.get(task_def=attribuee)

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL"))), admin)

        assert rapport["taches_attribuees_conservees"] == 5
        assert rapport["taches_creees"] == 1 and rapport["taches_supprimees"] == 0
        assert Task.objects.filter(pk=attribuee.pk).exists()
        assert Assignment.objects.get(pk=assignment.pk).task_def_id == attribuee.pk

    def test_une_tache_sans_attribution_est_retiree(self, chore_campaign, member, admin):
        services.attribuer(chore_campaign, admin)
        libre = tache(chore_campaign, "Réserve", 6, "Réserve")

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL"))), admin)

        assert rapport["taches_supprimees"] == 1 and rapport["taches_attribuees_conservees"] == 5
        assert not Task.objects.filter(pk=libre.pk).exists()

    def test_campagne_cloturee_refusee(self, chore_campaign, admin):
        chore_campaign.closed = True
        chore_campaign.save(update_fields=["closed"])
        with pytest.raises(ValueError, match="clôturée"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes("Cuisine;lundi"))), admin)

    def test_deux_lignes_identiques_creent_deux_taches(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL", "Cuisine;lundi;Local MDL"))), admin)
        assert Task.objects.filter(campaign=chore_campaign, label="Cuisine").count() == 2

    def test_les_formules_ne_sont_pas_importees(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes("'=SUM(A1);lundi"))), admin)
        assert Task.objects.filter(campaign=chore_campaign, label="=SUM(A1)").exists()


class TestVueImport:
    def test_import_par_le_formulaire(self, admin_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {
            "fichier": fichier(lignes("Nettoyer le hall;lundi;Hall", "Balayer;mardi;Cour"))}, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("Liste des tâches importée" in texte and "2 tâche(s) créée(s)" in texte for texte in textes)
        assert set(Task.objects.filter(campaign=chore_campaign).values_list("label", flat=True)) == {
            "Nettoyer le hall", "Balayer"}

    def test_les_erreurs_sont_affichees_et_rien_n_est_importe(self, admin_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {
            "fichier": fichier(lignes("Cuisine;lundi", "Hall;jamais"))}, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("jour « jamais » inconnu" in texte for texte in textes)
        assert Task.objects.filter(campaign=chore_campaign).count() == 5

    def test_tache_attribuee_signalee(self, admin_client, chore_campaign, member, admin):
        services.attribuer(chore_campaign, admin)
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {
            "fichier": fichier(lignes("Cuisine;lundi"))}, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("déjà attribuée(s)" in texte for texte in textes)

    def test_sans_fichier(self, admin_client, chore_campaign):
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {}, follow=True)
        assert any("Choisissez un fichier" in str(message) for message in response.context["messages"])

    def test_import_refuse_en_consultation_seule(self, viewer_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        response = viewer_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]),
                                      {"fichier": fichier(lignes("Cuisine;lundi"))})
        assert response.status_code == 403
        assert Task.objects.filter(campaign=chore_campaign).count() == 5

    def test_les_boutons_sont_dans_la_carte_des_taches(self, admin_client, chore_campaign):
        page = admin_client.get(reverse("chores:campaign_detail", args=[chore_campaign.pk])).content.decode()
        carte = page[page.index("Tâches de la campagne"):page.index("Tâches attribuées")]
        assert reverse("chores:modele_export", args=[chore_campaign.pk]) in carte
        assert 'name="fichier"' in carte and "Importer la liste" in carte
        assert "Membre ; E-mail" not in carte
