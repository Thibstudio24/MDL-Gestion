"""Planning de ménage : attribution, preuves, validation, renvoi motivé, rappels."""
from __future__ import annotations

import pytest

from chores import services
from chores.models import Assignment, Response, cle_tache


class TestAttribution:
    def test_cinq_taches_types_attribuees(self, chore_campaign, member, admin):
        assert services.generate_assignments(chore_campaign, admin) == 5
        assert Assignment.objects.filter(campaign=chore_campaign).count() == 5

    def test_les_membres_qui_n_ont_pas_decline_participent(self, chore_campaign, member, admin):
        """Répondre « J'accepte » ne réserve pas les tâches : ceux qui n'ont pas décliné participate."""
        Response.objects.create(campaign=chore_campaign, member=member, choice="accept")
        services.generate_assignments(chore_campaign, admin)
        assert 0 < Assignment.objects.filter(campaign=chore_campaign, member=member).count() < 5
        assert Assignment.objects.filter(campaign=chore_campaign, member=admin).exists()

    def test_un_membre_qui_decline_nest_pas_attribue(self, chore_campaign, member, admin):
        from tests.factories import make_user

        role = member.role
        autre = make_user("autre@example.test", role=role)
        Response.objects.create(campaign=chore_campaign, member=autre, choice="decline")
        Response.objects.create(campaign=chore_campaign, member=member, choice="accept")
        services.generate_assignments(chore_campaign, admin)
        assert Assignment.objects.filter(campaign=chore_campaign, member=autre).count() == 0

    def test_publication_ouvre_les_reponses(self, chore_campaign, member, admin):
        from notifications.models import Notification

        assert services.publish(chore_campaign, admin) == 2  # les deux membres concernés
        assert chore_campaign.published is True
        assert Assignment.objects.count() == 0  # l'attribution vient après les réponses
        invitation = Notification.objects.get(user=member, kind="campaign_open")
        assert "répondez" in invitation.title.lower()

    def test_attribution_notifie_les_membres(self, chore_campaign, member, admin):
        from notifications.models import Notification

        services.publish(chore_campaign, admin)
        rapport = services.attribuer(chore_campaign, admin)
        services.notifier_attribution(chore_campaign, rapport)
        assert rapport["creees"] == 5
        notification = Notification.objects.get(user=member, kind="menage_assigned")
        assert "Ménage" in notification.title and "photo" in notification.body


class TestSuivi:
    @pytest.fixture
    def task(self, chore_campaign, member, admin):
        from chores.models import Response

        Response.objects.create(campaign=chore_campaign, member=member, choice="accept")
        services.generate_assignments(chore_campaign, admin)
        return Assignment.objects.filter(campaign=chore_campaign, member=member).first()

    def test_declarer_fait(self, task, member):
        services.mark_done(member, task, note="fait ce matin")
        task.refresh_from_db()
        assert task.status == "done"
        assert task.done_at is not None

    def test_un_autre_membre_ne_peut_pas_valider_sa_tache(self, task, db):
        from tests.factories import make_user

        autre = make_user("intrus@example.test", role=task.member.role)
        with pytest.raises(ValueError):
            services.mark_done(autre, task)

    def test_validation(self, task, member, admin):
        services.mark_done(member, task)
        services.validate(task, admin)
        task.refresh_from_db()
        assert task.status == "validated"
        assert task.validated_by_id == admin.pk

    def test_renvoi_sans_motif_refuse(self, task, member, admin):
        services.mark_done(member, task)
        with pytest.raises(ValueError):
            services.request_redo(task, admin, "")

    def test_renvoi_motive_remet_a_faire(self, task, member, admin):
        from notifications.models import Notification

        services.mark_done(member, task)
        services.request_redo(task, admin, "photo floue")
        task.refresh_from_db()
        assert task.status == "redo"
        assert "photo floue" in task.note
        assert Notification.objects.filter(user=member, kind="menage_redo").exists()

    def test_progression(self, chore_campaign, member, admin, task):
        services.mark_done(member, task)
        services.validate(task, admin)
        progress = services.campaign_progress(chore_campaign)
        assert progress["total"] == 5
        assert progress["done"] == 1
        assert progress["pct"] == 20


class TestRappelsEtPurges:
    def test_rappel_aux_taches_en_attente(self, chore_campaign, member, admin):
        from notifications.models import Notification

        services.generate_assignments(chore_campaign, admin)
        Notification.objects.all().delete()
        attendus = (Assignment.objects.filter(campaign=chore_campaign, status="todo")
                    .values("member_id").distinct().count())
        assert services.send_reminders(chore_campaign) == attendus
        assert Notification.objects.filter(kind="menage_reminder").count() == attendus

    def test_le_rappel_automatique_ne_part_qu_une_fois_par_jour(self, chore_campaign, member, admin):
        """Le cron passe toutes les heures : ``reminder_sent_at`` empêche d'empiler les rappels."""
        from django.utils import timezone

        services.generate_assignments(chore_campaign, admin)
        assert services.send_reminders(chore_campaign) >= 1
        chore_campaign.refresh_from_db()
        assert chore_campaign.reminder_sent_at is not None
        assert services.send_reminders(chore_campaign) == 0
        # Une fois le délai écoulé, le rappel repart.
        chore_campaign.reminder_sent_at = timezone.now() - timezone.timedelta(hours=21)
        chore_campaign.save(update_fields=["reminder_sent_at"])
        assert services.send_reminders(chore_campaign) >= 1

    def test_relance_manuelle_envoie_un_e_mail(self, chore_campaign, member, admin):
        from mail.models import Outbox
        from notifications.models import Notification

        services.generate_assignments(chore_campaign, admin)
        Notification.objects.all().delete()
        Outbox.objects.all().delete()

        report = services.relance(chore_campaign, admin)

        assert report["membres"] >= 1 and report["email"] == report["membres"]
        assert Notification.objects.filter(kind="menage_relance").count() == report["membres"]
        assert Outbox.objects.filter(kind="menage_relance").count() == report["membres"]
        chore_campaign.refresh_from_db()
        assert chore_campaign.reminder_sent_at is not None

    def test_relance_manuelle_sans_tache_en_attente(self, chore_campaign, admin):
        assert services.relance(chore_campaign, admin) == {"membres": 0, "inapp": 0, "email": 0, "push": 0}

    def test_vue_relance_annonce_les_e_mails(self, admin_client, chore_campaign, member, admin):
        from mail.models import Outbox

        services.generate_assignments(chore_campaign, admin)
        Outbox.objects.all().delete()
        response = admin_client.post("/menage/campagnes/%d/rappel/" % chore_campaign.pk, follow=True)

        textes = [str(message) for message in response.context["messages"]]
        assert any("Relance envoyée" in texte and "e-mail(s)" in texte for texte in textes)
        assert Outbox.objects.filter(kind="menage_relance").exists()

    def test_cloture_des_semaines_passees(self, chore_campaign):
        from django.utils import timezone

        chore_campaign.published = True
        chore_campaign.end_date = timezone.localdate() - timezone.timedelta(days=1)
        chore_campaign.deadline = chore_campaign.end_date
        chore_campaign.save()
        assert services.close_expired_campaigns() == 1

    def test_une_date_butoir_decalee_au_dela_de_la_semaine_laisse_ouvert(self, chore_campaign):
        from django.utils import timezone

        today = timezone.localdate()
        chore_campaign.published = True
        chore_campaign.end_date = today - timezone.timedelta(days=1)
        chore_campaign.deadline = today + timezone.timedelta(days=4)
        chore_campaign.save()
        assert services.close_expired_campaigns() == 0
        assert chore_campaign.is_open is True

    def test_purge_des_photos_a_sec(self, db):
        assert services.purge_photos(180, dry_run=True) == 0


class TestPages:
    def test_page_membre(self, member_client):
        assert member_client.get("/menage/").status_code == 200

    def test_suivi_administrateur(self, admin_client):
        assert admin_client.get("/menage/admin/suivi/").status_code == 200

    def test_campagnes(self, admin_client):
        assert admin_client.get("/menage/campagnes/").status_code == 200


class TestPreferencesEtChoixDesTaches:
    """L'admin choisit les tâches ; les membres déclarent refus et jours de présence."""

    def test_taches_types_creees_des_la_creation(self, chore_campaign):
        from chores.models import DEFAULT_TASKS

        assert [t.label for t in services.ensure_tasks(chore_campaign)] == DEFAULT_TASKS

    def test_admin_ajoute_et_retire_des_taches(self, admin_client, chore_campaign):
        from chores.models import Task
        from tests.factories import make_user

        admin_client.post("/menage/campagnes/%s/tache/" % chore_campaign.pk,
                          {"label": "Vider la poubelle du foyer", "weekday": "4", "zone": "Foyer"})
        tache = Task.objects.get(campaign=chore_campaign, label="Vider la poubelle du foyer")
        assert tache.weekday == 4 and tache.zone == "Foyer"
        # retrait refusé si déjà attribuée
        Assignment.objects.create(campaign=chore_campaign, member=make_user("x@mdl.test", "X"),
                                  task=tache.label, task_def=tache, weekday=4)
        admin_client.post("/menage/tache/%s/retirer/" % tache.pk)
        assert Task.objects.filter(pk=tache.pk).exists() is True
        # retrait accepté sinon
        autre = Task.objects.create(campaign=chore_campaign, label="Ponctuelle", weekday=2)
        admin_client.post("/menage/tache/%s/retirer/" % autre.pk)
        assert Task.objects.filter(pk=autre.pk).exists() is False

    def test_tache_refusee_nest_pas_attribuee(self, chore_campaign, member, admin):
        from chores.models import ChorePreference
        from tests.factories import make_user

        tasks = services.ensure_tasks(chore_campaign)
        make_user("autre@mdl.test", "Autre")
        ChorePreference.objects.create(campaign=chore_campaign, member=member,
                                       refused=cle_tache(tasks[0].label))
        services.generate_assignments(chore_campaign, admin)
        affectee = Assignment.objects.get(campaign=chore_campaign, task_def=tasks[0])
        assert affectee.member != member

    def test_jours_de_presence_respectes(self, chore_campaign, member, admin):
        from chores.models import ChorePreference
        from tests.factories import make_user

        tasks = services.ensure_tasks(chore_campaign)
        cible = next(t for t in tasks if t.weekday == 3)
        make_user("autre2@mdl.test", "Autre2")
        ChorePreference.objects.create(campaign=chore_campaign, member=member, days="1")
        services.generate_assignments(chore_campaign, admin)
        assert Assignment.objects.get(campaign=chore_campaign, task_def=cible).member != member

    def test_rearrangement_par_admin(self, admin_client, chore_campaign, admin):
        from tests.factories import make_user

        autre = make_user("autre3@mdl.test", "Autre3")
        services.generate_assignments(chore_campaign, admin)
        tache = Assignment.objects.filter(campaign=chore_campaign).first()
        reponse = admin_client.post("/menage/taches/%s/rearranger/" % tache.pk,
                                    {"member": autre.pk, "weekday": "6"})
        tache.refresh_from_db()
        assert reponse.status_code == 302 and tache.member == autre and tache.weekday == 6

    def test_reponse_et_preferences_enregistrees_par_le_membre(self, member_client, member, chore_campaign):
        from chores.models import ChorePreference

        tasks = services.ensure_tasks(chore_campaign)
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        page = member_client.get("/menage/").content.decode()  # carte « ma réponse »
        assert 'name="refused"' in page and "trois tâches" in page
        reponse = member_client.post("/menage/repondre/",
                                     {"campaign": chore_campaign.pk, "choice": "accept", "avec_refus": "1",
                                      "avec_jours": "1", "days": ["1", "3"],
                                      "refused": [str(tasks[0].pk)]})
        pref = ChorePreference.objects.get(campaign=chore_campaign, member=member)
        assert (reponse.status_code == 302 and pref.days_list == [1, 3]
                and pref.refused_keys == [cle_tache(tasks[0].label)])
        assert Response.objects.get(campaign=chore_campaign, member=member).choice == "accept"


class TestDroitsConsulter:
    """Niveau « Consulter » : répondre oui, créer une campagne non."""

    @pytest.fixture
    def viewer_client(self, client, db):
        from tests.factories import make_role, make_user

        role = make_role("Consultation ménage", levels={"dashboard": 1, "planning_menage": 1})
        client.force_login(make_user("consultation-menage@example.test", role=role))
        return client

    def test_consulter_peut_repondre(self, viewer_client, chore_campaign):
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])

        reponse = viewer_client.post("/menage/repondre/", {"campaign": chore_campaign.pk,
                                                           "choice": "accept", "note": "présent"})

        assert reponse.status_code == 302
        assert Response.objects.filter(campaign=chore_campaign, choice="accept", note="présent").count() == 1

    def test_consulter_peut_declarer_ses_preferences(self, viewer_client, chore_campaign):
        from chores.models import ChorePreference

        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        reponse = viewer_client.post("/menage/repondre/", {"campaign": chore_campaign.pk, "choice": "accept",
                                                           "avec_jours": "1", "days": ["1"]})

        assert reponse.status_code == 302
        assert ChorePreference.objects.get(campaign=chore_campaign).days_list == [1]

    def test_consulter_ne_peut_pas_creer_de_campagne(self, viewer_client, year):
        from chores.models import Campaign

        assert viewer_client.get("/menage/campagnes/").status_code == 403
        assert viewer_client.get("/menage/campagnes/creer/").status_code == 403
        reponse = viewer_client.post("/menage/campagnes/creer/", {
            "label": "Campagne pirate", "week": "1", "start_date": "2026-09-01",
            "end_date": "2026-09-07", "deadline": "2026-09-05"})
        assert reponse.status_code == 403
        assert Campaign.objects.count() == 0

    def test_consulter_ne_voit_pas_les_boutons_de_gestion(self, viewer_client, chore_campaign):
        page = viewer_client.get("/menage/").content.decode()

        assert "/menage/campagnes/" not in page
        assert "/menage/admin/suivi/" not in page

    def test_consulter_ne_peut_pas_publier_ni_supprimer(self, viewer_client, chore_campaign):
        from chores.models import Campaign

        assert viewer_client.post("/menage/campagnes/%d/publier/" % chore_campaign.pk).status_code == 403
        assert viewer_client.post("/menage/campagnes/%d/supprimer/" % chore_campaign.pk).status_code == 403
        assert Campaign.objects.filter(pk=chore_campaign.pk).exists()


class TestMembresSansReponse:
    """Voir qui n'a pas rempli la campagne de ménage, et pas seulement combien."""

    @pytest.fixture
    def deux_membres(self, member, admin, member_role):
        from tests.factories import make_user

        absent = make_user("sans-menage@example.test", role=member_role, first_name="Lou", last_name="Martin")
        return [member, admin], absent

    @staticmethod
    def _repond(campaign, repondants):
        for repondant in repondants:
            Response.objects.create(campaign=campaign, member=repondant, choice="accept")

    def test_le_service_donne_les_noms(self, chore_campaign, deux_membres):
        repondants, absent = deux_membres
        self._repond(chore_campaign, repondants)

        progress = services.campaign_progress(chore_campaign)

        assert progress["missing"] == 1
        assert [m.pk for m in progress["missing_members"]] == [absent.pk]
        assert services.missing_members(chore_campaign) == [absent]

    def test_un_membre_inactif_nest_pas_compte(self, chore_campaign, deux_membres):
        from tests.factories import make_user

        repondants, _absent = deux_membres
        self._repond(chore_campaign, repondants)
        inactif = make_user("inactif-menage@example.test", role=repondants[0].role, status="inactive")

        assert inactif.pk not in [m.pk for m in services.missing_members(chore_campaign)]

    def test_les_campagnes_nomment_les_absents(self, admin_client, chore_campaign, deux_membres):
        repondants, absent = deux_membres
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        self._repond(chore_campaign, repondants)

        page = admin_client.get("/menage/campagnes/").content.decode()

        assert "Voir qui" in page
        assert "Martin" in page.split("Voir qui")[1].split("</details>")[0]

    def test_la_fiche_de_campagne_nomme_les_absents(self, admin_client, chore_campaign, deux_membres):
        repondants, absent = deux_membres
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        self._repond(chore_campaign, repondants)

        page = admin_client.get("/menage/campagnes/%d/" % chore_campaign.pk).content.decode()

        bloc = page.split("Qui n'a pas répondu ?")[1].split("</div></div>")[0]
        assert "Martin" in bloc and "Camille Test" not in bloc

    def test_le_suivi_nomme_les_absents(self, admin_client, chore_campaign, deux_membres):
        repondants, absent = deux_membres
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        self._repond(chore_campaign, repondants)

        page = admin_client.get("/menage/admin/suivi/").content.decode()

        bloc = page.split("Qui n'a pas répondu ?")[1].split("</div></div>")[0]
        assert "Martin" in bloc and "Camille Test" not in bloc

    def test_une_campagne_brouillon_nannonce_pas_de_sans_reponse(self, admin_client, chore_campaign, member):
        page = admin_client.get("/menage/campagnes/%d/" % chore_campaign.pk).content.decode()

        assert "Qui n'a pas répondu ?" not in page


class TestRolesConcernes:
    """Une campagne de ménage peut être limitée à certains rôles."""

    @pytest.fixture
    def deux_roles(self, db):
        from tests.factories import make_role, make_user

        internes = make_role("Internes")
        externes = make_role("Externes")
        return (internes, make_user("interne@mdl.test", role=internes),
                externes, make_user("externe@mdl.test", role=externes))

    def test_sans_role_coche_tout_le_monde_est_concerne(self, chore_campaign, member):
        assert chore_campaign.concerns(member) is True
        assert member in services.missing_members(chore_campaign)

    def test_seuls_les_membres_du_role_coche_sont_concernes(self, chore_campaign, deux_roles):
        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)

        assert chore_campaign.concerns(interne) is True
        assert chore_campaign.concerns(externe) is False
        assert services.missing_members(chore_campaign) == [interne]
        assert chore_campaign.roles_label == "Internes"

    def test_attribution_sans_reponse_va_aux_membres_concernes(self, chore_campaign, admin, deux_roles):
        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)

        assert services.generate_assignments(chore_campaign, admin) == 5
        assert set(Assignment.objects.values_list("member_id", flat=True)) == {interne.pk}

    def test_un_volontaire_devenu_hors_role_nest_plus_attribue(self, chore_campaign, admin, deux_roles):
        internes, interne, externes, externe = deux_roles
        Response.objects.create(campaign=chore_campaign, member=externe, choice="accept")
        chore_campaign.roles.add(internes)

        services.generate_assignments(chore_campaign, admin)

        assert set(Assignment.objects.values_list("member_id", flat=True)) == {interne.pk}

    def test_reponse_refusee_a_un_membre_hors_role(self, chore_campaign, member, deux_roles):
        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)

        with pytest.raises(ValueError):
            services.save_response(externe, chore_campaign, "accept")
        assert Response.objects.count() == 0

    def test_page_membre_hors_role_sans_formulaire(self, client, chore_campaign, deux_roles):
        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        client.force_login(externe)

        page = client.get("/menage/").content.decode()

        assert "Cette campagne ne concerne pas votre rôle" in page
        assert 'name="choice"' not in page
        assert 'name="refused"' not in page

    def test_preferences_refusees_a_un_membre_hors_role(self, client, chore_campaign, deux_roles):
        from chores.models import ChorePreference

        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])
        client.force_login(externe)

        response = client.post("/menage/repondre/", {"campaign": chore_campaign.pk, "choice": "accept",
                                                     "avec_refus": "1", "refused": ["1"]})

        assert response.status_code == 302
        assert ChorePreference.objects.count() == 0

    def test_admin_change_les_roles_depuis_la_fiche(self, admin_client, chore_campaign, deux_roles):
        from audit.models import AuditEntry

        internes, interne, externes, externe = deux_roles
        response = admin_client.post("/menage/campagnes/%d/roles/" % chore_campaign.pk,
                                     {"roles": [str(internes.pk)]}, follow=True)

        assert response.status_code == 200
        assert list(chore_campaign.roles.values_list("pk", flat=True)) == [internes.pk]
        assert AuditEntry.objects.filter(action="chores.roles_updated").exists()
        page = admin_client.get("/menage/campagnes/%d/" % chore_campaign.pk).content.decode()
        assert "Internes" in page and "1 membre(s) actif(s)" in page

    def test_creation_avec_roles(self, admin_client, year, deux_roles):
        from chores.models import Campaign

        internes, interne, externes, externe = deux_roles
        response = admin_client.post("/menage/campagnes/creer/", {
            "label": "Ménage des internes", "week": "Q1", "start_date": "2026-09-07",
            "end_date": "2026-09-11", "deadline": "2026-09-06", "roles": [str(internes.pk)],
        })

        assert response.status_code == 302
        campaign = Campaign.objects.get(label="Ménage des internes")
        assert list(campaign.roles.values_list("pk", flat=True)) == [internes.pk]

    def test_rearrangement_refuse_hors_role(self, admin_client, chore_campaign, admin, deux_roles):
        internes, interne, externes, externe = deux_roles
        chore_campaign.roles.add(internes)
        services.generate_assignments(chore_campaign, admin)
        tache = Assignment.objects.first()

        admin_client.post("/menage/taches/%d/rearranger/" % tache.pk,
                          {"member": externe.pk, "weekday": tache.weekday})

        tache.refresh_from_db()
        assert tache.member_id == interne.pk


class TestDateButoir:
    """Décaler la date butoir des réponses d'une campagne de ménage."""

    def test_decaler_la_date_butoir(self, chore_campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        from notifications.models import Notification

        today = timezone.localdate()
        nouvelle = today + timedelta(days=10)
        chore_campaign.published = True
        chore_campaign.save(update_fields=["published"])

        result = services.postpone_deadline(chore_campaign, nouvelle, admin)

        chore_campaign.refresh_from_db()
        assert chore_campaign.deadline == nouvelle
        attendus = services.concerned_members(chore_campaign).count()
        assert result["notified"] == attendus and result["reopened"] is False
        assert Notification.objects.filter(kind="campaign_deadline").count() == attendus

    def test_date_dans_le_passe_refusee(self, chore_campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        avant = chore_campaign.deadline
        with pytest.raises(ValueError):
            services.postpone_deadline(chore_campaign, timezone.localdate() - timedelta(days=1), admin)
        chore_campaign.refresh_from_db()
        assert chore_campaign.deadline == avant

    def test_date_inchangee_refusee(self, chore_campaign, admin):
        with pytest.raises(ValueError):
            services.postpone_deadline(chore_campaign, chore_campaign.response_deadline, admin)

    def test_campagne_cloturee_rouverte_seulement_si_demande(self, chore_campaign, admin):
        from datetime import timedelta

        from django.utils import timezone

        nouvelle = timezone.localdate() + timedelta(days=8)
        chore_campaign.published = True
        chore_campaign.closed = True
        chore_campaign.save()

        services.postpone_deadline(chore_campaign, nouvelle, admin, reopen=False)
        chore_campaign.refresh_from_db()
        assert chore_campaign.closed is True

        result = services.postpone_deadline(chore_campaign, nouvelle + timedelta(days=1), admin, reopen=True)
        chore_campaign.refresh_from_db()
        assert chore_campaign.closed is False and result["reopened"] is True
        assert chore_campaign.is_open is True

    def test_vue_date_butoir(self, admin_client, chore_campaign):
        from datetime import timedelta

        from django.utils import timezone

        nouvelle = timezone.localdate() + timedelta(days=12)
        response = admin_client.post("/menage/campagnes/%d/date-butoir/" % chore_campaign.pk,
                                     {"date_butoir": nouvelle.isoformat(), "prevenir": "on"}, follow=True)

        assert response.status_code == 200
        chore_campaign.refresh_from_db()
        assert chore_campaign.deadline == nouvelle
        assert any("Date butoir fixée" in str(message) for message in response.context["messages"])

    def test_vue_date_butoir_refusee_sans_droit_modifier(self, client, chore_campaign, db):
        from datetime import timedelta

        from django.utils import timezone

        from tests.factories import make_role, make_user

        lecteur = make_user("lecteur@mdl.test", role=make_role("Consultation ménage",
                                                               levels={"planning_menage": 1}))
        client.force_login(lecteur)
        avant = chore_campaign.deadline
        response = client.post("/menage/campagnes/%d/date-butoir/" % chore_campaign.pk,
                               {"date_butoir": (timezone.localdate() + timedelta(days=12)).isoformat()})

        assert response.status_code == 403
        chore_campaign.refresh_from_db()
        assert chore_campaign.deadline == avant

    def test_fiche_affiche_le_formulaire(self, admin_client, chore_campaign):
        page = admin_client.get("/menage/campagnes/%d/" % chore_campaign.pk).content.decode()

        assert 'name="date_butoir"' in page
        assert "Nouvelle date butoir" in page

    def test_date_invalide_refusee_avec_message(self, admin_client, chore_campaign):
        avant = chore_campaign.deadline
        response = admin_client.post("/menage/campagnes/%d/date-butoir/" % chore_campaign.pk,
                                     {"date_butoir": "pas-une-date"}, follow=True)

        assert any("Date invalide" in str(message) for message in response.context["messages"])
        chore_campaign.refresh_from_db()
        assert chore_campaign.deadline == avant
