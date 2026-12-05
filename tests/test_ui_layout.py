

def test_boutons_de_suppression_partout(admin_client, campaign, chore_campaign, tmp_path, settings):
    """Ce qui peut être créé peut être supprimé : sauvegarde, campagne de
    planning, campagne de ménage. Les rôles et les membres avaient déjà leurs
    actions (« Supprimer », « Désactiver », « Anonymiser »)."""
    from django.urls import reverse

    from chores.models import Campaign as ChoreCampaign
    from plannings.models import Campaign as PlanCampaign

    # Campagne de planning de salle
    page = admin_client.get(reverse("plannings:campaign_detail", args=[campaign.pk]))
    assert "Supprimer" in page.content.decode()
    response = admin_client.post(reverse("plannings:campaign_delete", args=[campaign.pk]), follow=True)
    assert response.status_code == 200
    assert PlanCampaign.objects.count() == 0

    # Campagne de ménage
    page = admin_client.get(reverse("chores:campaign_detail", args=[chore_campaign.pk]))
    assert "Supprimer" in page.content.decode()
    response = admin_client.post(reverse("chores:campaign_delete", args=[chore_campaign.pk]), follow=True)
    assert response.status_code == 200
    assert ChoreCampaign.objects.count() == 0

    # Sauvegarde
    dossier = tmp_path / "backups"
    dossier.mkdir()
    (dossier / "mdl-2026.zip").write_bytes(b"PK" + b"0" * 50)
    settings.BASE_DIR = tmp_path
    page = admin_client.get(reverse("settings:settings_backup"))
    assert "Supprimer" in page.content.decode()
    response = admin_client.post(
        reverse("settings:settings_backup_delete"), {"archive": "mdl-2026.zip"}, follow=True)
    assert response.status_code == 200
    assert not (dossier / "mdl-2026.zip").exists()


def test_suppression_de_sauvegarde_refuse_la_traversee(admin_client, tmp_path, settings):
    """Le nom vient du formulaire : il ne doit pas permettre de sortir du dossier."""
    from django.urls import reverse

    dossier = tmp_path / "backups"
    dossier.mkdir()
    hors_cible = tmp_path / "secret.zip"
    hors_cible.write_bytes(b"PK")
    settings.BASE_DIR = tmp_path

    admin_client.post(reverse("settings:settings_backup_delete"),
                      {"archive": "../secret.zip"}, follow=True)
    assert hors_cible.exists(), "un fichier hors du dossier de sauvegardes a été supprimé"


def test_tiroir_mobile_accessible(admin_client):
    """Sous 900 px la sidebar devient un tiroir : il doit être annoncé (aria-expanded,
    aria-controls) et refermable (bouton de fermeture, voile cliquable)."""
    from django.urls import reverse

    page = admin_client.get(reverse("dashboard")).content.decode()
    assert 'data-sidebar-open aria-controls="sidebar" aria-expanded="false"' in page
    assert 'class="icon-btn only-mobile" data-sidebar-close' in page
    assert 'class="sidebar-backdrop" data-sidebar-close' in page


def test_recherche_repliable_sur_telephone(admin_client):
    """Sur téléphone la recherche de la barre du haut est repliée derrière une loupe."""
    from django.urls import reverse

    page = admin_client.get(reverse("dashboard")).content.decode()
    assert 'class="search" id="global-search"' in page
    assert 'data-search-toggle aria-controls="global-search" aria-expanded="false"' in page


def test_sommaire_aide_repliable(admin_client):
    """Le sommaire du mode d'emploi est un accordéon replié sur téléphone, ouvert sur
    ordinateur ; les liens portent déjà leur numéro (pas de double numérotation)."""
    from django.urls import reverse

    page = admin_client.get(reverse("help:help_index")).content.decode()
    assert '<details class="help-nav no-print" open>' in page
    assert "<summary>Sommaire du mode d'emploi</summary>" in page
    assert '<ol class="help-toc">' in page


def test_grille_disponibilites_versions_courtes(admin_client, campaign):
    """La grille fournit les libellés courts que le CSS affiche sur téléphone à la place
    des libellés complets : jour sur trois lettres, horaire sur deux lignes."""
    from datetime import time

    from django.urls import reverse

    from plannings.models import Slot

    Slot.objects.create(campaign=campaign, weekday=1, start_time=time(12), end_time=time(13))
    page = admin_client.get(reverse("plannings:campaign_detail", args=[campaign.pk])).content.decode()
    assert '<span class="day-long">Lundi</span><span class="day-short">Lun</span>' in page
    assert ('<span class="slot-time">12:00</span><span class="slot-sep"> – </span>'
            '<span class="slot-time">13:00</span>') in page


def test_regles_et_script_mobiles_presents():
    """Garde-fou : les règles CSS et le comportement JS du mode mobile ne doivent pas
    disparaître silencieusement."""
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px), (pointer: coarse)" in css
    assert "@media (max-width: 640px)" in css
    assert ".sidebar-backdrop" in css
    assert "position: sticky; left: 0" in css
    assert "font-size: 16px; min-height: 42px" in css
    js = (Path(settings.BASE_DIR) / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "data-sidebar-close" in js
    assert "has-overflow" in js
