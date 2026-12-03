"""Réponses du planning en cases à cocher : coché = disponible, décoché = indisponible.

L'ancienne réponse « si besoin » n'existe plus : elle devient « indisponible »
(une case décochée), sans jamais inventer une disponibilité.
"""

from django.db import migrations, models


def choices_to_flags(apps, schema_editor):
    Availability = apps.get_model("plannings", "Availability")
    Availability.objects.filter(choice="yes").update(available=True)


class Migration(migrations.Migration):

    dependencies = [
        ("plannings", "0002_slot_boarders_only_alter_slot_unique_together"),
    ]

    operations = [
        migrations.AddField(
            model_name="availability",
            name="available",
            field=models.BooleanField(default=False, verbose_name="disponible"),
        ),
        migrations.RunPython(choices_to_flags, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="availability",
            name="choice",
        ),
    ]
