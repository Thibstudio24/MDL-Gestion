"""Modèle CSV du planning de ménage : export du gabarit, import après modification."""
from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from chores import modele, services
from chores.models import Assignment, Task
from tests.factories import make_role, make_user


def fichier(contenu: str, nom: str = "planning.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(nom, contenu.encode("utf-8"), content_type="text/csv")


def lignes(*rows: str) -> str:
    return "\r\n".join(("Tâche;Jour;Lieu;Membre;E-mail", *rows)) + "\r\n"


def ligne_de(export: str, label: str) -> str:
    return next(ligne for ligne in export.splitlines() if ligne.startswith(label + ";"))


@pytest.fixture
def viewer_client(client, db):
    """Rôle « consultation seule » du module ménage : il ne doit ni exporter ni importer."""
    role = make_role("Consultation ménage", levels={"dashboard": 1, "planning_menage": 1})
    client.force_login(make_user("consultation@example.test", role=role))
    return client


class TestExport:
    def test_le_modele_contient_les_taches_et_leur_attribution(self, chore_campaign, member, admin):
        services.generate_assignments(chore_campaign, admin)
        tache = Task.objects.filter(campaign=chore_campaign).first()
        titulaire = Assignment.objects.get(task_def=tache).member
        tache.label, tache.zone = "Nettoyer le hall", "Hall"
        tache.save()

        contenu = modele.export_csv(chore_campaign)

        assert contenu.startswith("\ufeffTâche;Jour;Lieu;Membre;E-mail\r\n")
        assert "Nettoyer le hall;%s;Hall;%s;%s" % (
            tache.get_weekday_display(), titulaire.get_full_name(), titulaire.email) in contenu
        assert len(contenu.splitlines()) == Task.objects.filter(campaign=chore_campaign).count() + 1

    def test_une_tache_sans_membre_a_deux_cases_vides(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)

        contenu = modele.export_csv(chore_campaign)

        assert contenu.count(";;") == Task.objects.filter(campaign=chore_campaign).count()

    def test_le_jour_exporte_est_celui_du_planning(self, chore_campaign, member, admin):
        """Une attribution réarrangée peut avoir changé de jour : c'est ce jour qui sert de modèle."""
        services.generate_assignments(chore_campaign, admin)
        attribution = Assignment.objects.filter(campaign=chore_campaign).first()
        tache = attribution.task_def
        attribution.weekday = (tache.weekday + 1) % 7
        attribution.save(update_fields=["weekday"])

        contenu = modele.export_csv(chore_campaign)

        assert ligne_de(contenu, tache.label).split(";")[1] == attribution.get_weekday_display()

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
        assert "modele-menage-" in response["Content-Disposition"] and ".csv" in response["Content-Disposition"]
        assert response.content.decode("utf-8").startswith("\ufeffTâche;")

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
        assert len(modele.read_rows(io.StringIO("Tâche;Jour\nCuisine;lundi\n\n;;;\n"))) == 1

    def test_les_colonnes_sont_reconnues_sans_accents(self):
        rows = modele.read_rows(io.StringIO("Libellé;Day;Zone;Nom;Courriel\nCuisine;1;Hall;Léa Martin;lea@x.test\n"))

        assert rows[0] == {"tache": "Cuisine", "jour": "1", "lieu": "Hall",
                          "membre": "Léa Martin", "email": "lea@x.test"}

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
    def test_le_fichier_devient_le_planning(self, chore_campaign, member, admin):
        services.ensure_tasks(chore_campaign)

        rapport = modele.import_planning(
            chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL;%s;%s" % (member.get_full_name(), member.email),
                "Hall;mardi;Hall;;;",
                "Toilettes;mercredi;Toilettes;;;",
                "Bureau;jeudi;Bureau;;;",
                "Cour;vendredi;Cour;;;",
                "Réserve;samedi;Réserve;;;",
            ))), admin, notifier=False)

        assert rapport["taches_creees"] == 6 and rapport["taches_supprimees"] == 5
        assert set(Task.objects.filter(campaign=chore_campaign).values_list("label", flat=True)) == {
            "Cuisine", "Hall", "Toilettes", "Bureau", "Cour", "Réserve"}
        assert Assignment.objects.get(campaign=chore_campaign).member == member

    def test_aller_retour_sans_changement_ne_touche_rien(self, chore_campaign, member, admin):
        services.generate_assignments(chore_campaign, admin)
        avant = set(Assignment.objects.values_list("pk", "member_id", "weekday", "zone", "task"))

        rapport = modele.import_planning(
            chore_campaign, modele.read_rows(io.StringIO(modele.export_csv(chore_campaign))), admin, notifier=False)

        assert rapport["taches_creees"] == 0 and rapport["taches_supprimees"] == 0
        assert rapport["attributions_creees"] == 0 and rapport["attributions_modifiees"] == 0
        assert set(Assignment.objects.values_list("pk", "member_id", "weekday", "zone", "task")) == avant

    def test_changer_un_membre_et_un_jour(self, chore_campaign, member, admin):
        from notifications.models import Notification

        services.publish(chore_campaign, admin)
        autre = make_user("autre@example.test", role=member.role)
        tache = Task.objects.filter(campaign=chore_campaign).first()
        export = modele.export_csv(chore_campaign).replace(
            ligne_de(modele.export_csv(chore_campaign), tache.label),
            "%s;jeudi;Local MDL;%s;%s" % (tache.label, autre.get_full_name(), autre.email))
        Notification.objects.all().delete()

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(export)), admin, notifier=True)

        assert rapport["taches_conservees"] == 5 and rapport["taches_creees"] == 0
        assert rapport["taches_supprimees"] == 0 and rapport["attributions_retirees"] == 0
        assert rapport["attributions_modifiees"] == 1 and rapport["membres_prevenus"] == 1
        attribution = Assignment.objects.get(task_def=tache)
        assert (attribution.member, attribution.weekday, attribution.status) == (autre, 4, "todo")  # jeudi
        assert Task.objects.get(pk=tache.pk).weekday == 4
        assert Notification.objects.filter(user=autre, kind="menage_assigned").exists()

    def test_une_ligne_invalide_ne_modifie_rien(self, chore_campaign, member, admin):
        services.generate_assignments(chore_campaign, admin)
        avant = list(Task.objects.values_list("pk", "label", "weekday", "zone"))

        with pytest.raises(ValueError, match="jour « lundi matin » inconnu"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL;;;", "Hall;lundi matin;Hall;;;"))), admin)

        assert list(Task.objects.values_list("pk", "label", "weekday", "zone")) == avant
        assert Assignment.objects.filter(campaign=chore_campaign).count() == 5

    def test_membre_inconnu_ou_ambigu(self, chore_campaign, member, admin):
        services.ensure_tasks(chore_campaign)
        homonyme = make_user("homonyme@example.test", role=member.role)
        homonyme.first_name, homonyme.last_name = member.first_name, member.last_name
        homonyme.save()
        with pytest.raises(ValueError, match="plusieurs membres"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL;%s;" % member.get_full_name()))), admin)
        # Avec l'e-mail, plus d'ambiguïté : c'est le bon membre.
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL;%s;%s" % (member.get_full_name(), member.email)))), admin, notifier=False)
        assert Assignment.objects.get(campaign=chore_campaign).member == member
        with pytest.raises(ValueError, match="aucun membre concerné"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL;Inconnu;"))), admin)
        with pytest.raises(ValueError, match="aucun membre concerné"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                "Cuisine;lundi;Local MDL;;inconnu@example.test"))), admin)

    def test_plusieurs_erreurs_sont_toutes_signalees(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        with pytest.raises(ValueError) as exc:
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
                ";lundi;Hall;;;", "Cuisine;jamais;Hall;;;", "x" * 161 + ";lundi;Hall;;;",
                "Cuisine;lundi;Hall;;;"))), admin)
        assert len(exc.value.args[0]) == 3

    def test_une_tache_deja_faite_n_est_jamais_touchee(self, chore_campaign, member, admin):
        services.generate_assignments(chore_campaign, admin)
        attribution = Assignment.objects.filter(campaign=chore_campaign, member=member).first()
        services.mark_done(member, attribution, note="fait")
        tache = attribution.task_def

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Autre chose;lundi;Hall;%s;%s" % (member.get_full_name(), member.email)))), admin, notifier=False)

        attribution.refresh_from_db()
        assert Task.objects.filter(pk=tache.pk).exists()
        assert attribution.status == "done" and attribution.task == tache.label
        assert rapport["taches_supprimees"] == 4 and rapport["attributions_conservees"] == 1
        assert Assignment.objects.filter(campaign=chore_campaign).count() == 2

    def test_tache_sans_membre_sur_campagne_publiee(self, chore_campaign, member, admin):
        """Campagne publiée : une tâche laissée sans membre est attribuée comme à la publication."""
        services.publish(chore_campaign, admin)
        rows = []
        for index, tache in enumerate(Task.objects.filter(campaign=chore_campaign)):
            titulaire = Assignment.objects.get(task_def=tache).member
            rows.append("%s;%s;%s;%s" % (tache.label, tache.get_weekday_display(), tache.zone,
                                         "" if index < 2 else "%s;%s" % (titulaire.get_full_name(), titulaire.email)))

        rapport = modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(*rows))),
                                         admin, notifier=False)

        assert rapport["attributions_retirees"] == 2 and rapport["auto_attribuees"] == 2
        assert Assignment.objects.filter(campaign=chore_campaign).count() == 5

    def test_campagne_cloturee_refusee(self, chore_campaign, admin):
        chore_campaign.closed = True
        chore_campaign.save(update_fields=["closed"])
        with pytest.raises(ValueError, match="clôturée"):
            modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes("Cuisine;lundi;;;;"))), admin)

    def test_deux_lignes_identiques_creent_deux_taches(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes(
            "Cuisine;lundi;Local MDL;;;", "Cuisine;lundi;Local MDL;;;"))), admin, notifier=False)
        assert Task.objects.filter(campaign=chore_campaign, label="Cuisine").count() == 2

    def test_les_formules_ne_sont_pas_importees(self, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        modele.import_planning(chore_campaign, modele.read_rows(io.StringIO(lignes("'=SUM(A1);lundi;;;;"))), admin,
                               notifier=False)
        assert Task.objects.filter(campaign=chore_campaign, label="=SUM(A1)").exists()


class TestVueImport:
    def test_import_par_le_formulaire(self, admin_client, chore_campaign, member, admin):
        from mail.models import Outbox

        services.publish(chore_campaign, admin)
        Outbox.objects.all().delete()
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {
            "fichier": fichier(lignes("Nettoyer le hall;lundi;Hall;%s;%s" % (member.get_full_name(), member.email))),
            "prevenir": "on"}, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("Planning importé" in texte and "1 tâche(s) créée(s)" in texte for texte in textes)
        assert Task.objects.filter(campaign=chore_campaign).count() == 1
        assert Outbox.objects.filter(to_email=member.email, kind="menage_assigned").exists()

    def test_les_erreurs_sont_affichees_et_rien_n_est_importe(self, admin_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {
            "fichier": fichier(lignes("Cuisine;lundi;;;", "Hall;jamais;;;")), "prevenir": "on"}, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("jour « jamais » inconnu" in texte for texte in textes)
        assert Task.objects.filter(campaign=chore_campaign).count() == 5

    def test_sans_fichier(self, admin_client, chore_campaign):
        response = admin_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]), {}, follow=True)
        assert any("Choisissez un fichier" in str(message) for message in response.context["messages"])

    def test_import_refuse_en_consultation_seule(self, viewer_client, chore_campaign, admin):
        services.ensure_tasks(chore_campaign)
        response = viewer_client.post(reverse("chores:modele_import", args=[chore_campaign.pk]),
                                      {"fichier": fichier(lignes("Cuisine;lundi;;;;"))})
        assert response.status_code == 403
        assert Task.objects.filter(campaign=chore_campaign).count() == 5

    def test_le_formulaire_est_sur_la_page_de_la_campagne(self, admin_client, chore_campaign):
        page = admin_client.get(reverse("chores:campaign_detail", args=[chore_campaign.pk])).content.decode()
        assert reverse("chores:modele_export", args=[chore_campaign.pk]) in page
        assert 'name="fichier"' in page and 'name="prevenir"' in page
