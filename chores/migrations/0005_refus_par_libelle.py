"""Refus par tâche : les identifiants enregistrés deviennent des clés de libellé.

Avant cette version, ``ChorePreference.refused`` contenait des identifiants de tâches, donc
un refus ne valait que pour une tâche d'un jour donné. Le refus porte désormais sur la tâche
(son libellé) et vaut pour tous les jours de la semaine, grand ménage compris.
"""
import unicodedata

from django.db import migrations


def _cle(label: str) -> str:
    """Même normalisation que ``chores.models.cle_tache`` (dupliquée : migration autonome)."""
    value = unicodedata.normalize("NFD", (label or "").strip().lower())
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return "".join(char for char in value if char.isalnum())


def identifiants_vers_cles(apps, schema_editor):
    ChorePreference = apps.get_model("chores", "ChorePreference")
    Task = apps.get_model("chores", "Task")
    for pref in ChorePreference.objects.exclude(refused="").iterator():
        cles = []
        for valeur in pref.refused.split(","):
            valeur = valeur.strip()
            if valeur.isdigit():
                tache = Task.objects.filter(campaign_id=pref.campaign_id, pk=int(valeur)).first()
                valeur = _cle(tache.label) if tache else ""
            if valeur and valeur not in cles:
                cles.append(valeur)
        pref.refused = ",".join(cles)
        pref.save(update_fields=["refused"])


class Migration(migrations.Migration):

    dependencies = [("chores", "0004_grand_menage_et_reservations")]

    operations = [migrations.RunPython(identifiants_vers_cles, migrations.RunPython.noop)]
