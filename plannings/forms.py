"""Formulaires de création et de génération des créneaux."""
from __future__ import annotations

from django import forms
from django.utils.translation import gettext_lazy as _

from core.models import Setting
from plannings.models import DAYS, Campaign, Slot

PAS_CHOICES = [(n, _("%(n)s minutes") % {"n": n}) for n in (5, 10, 15, 20, 30, 45, 60, 75, 90, 120)]
TIME_WIDGET = forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300})


class SlotForm(forms.ModelForm):
    start_time = forms.TimeField(label=_("début"), input_formats=["%H:%M"],
                                 widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300}))
    end_time = forms.TimeField(label=_("fin"), input_formats=["%H:%M"],
                               widget=forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 300}))
    capacity = forms.IntegerField(min_value=1, max_value=6, label=_("nombre de gérants"))

    class Meta:
        model = Slot
        fields = ["weekday", "start_time", "end_time", "capacity", "label"]

    def clean(self):
        data = super().clean()
        start_time = data.get("start_time")
        end_time = data.get("end_time")
        if start_time and end_time and end_time <= start_time:
            self.add_error("end_time", _("L'heure de fin doit être postérieure à l'heure de début."))
        return data


class SlotGeneratorForm(forms.Form):
    weekdays = forms.MultipleChoiceField(
        label=_("Jours de la semaine"),
        choices=[(str(value), label.capitalize()) for value, label in DAYS],
        widget=forms.CheckboxSelectMultiple,
    )
    start = forms.TimeField(label=_("Début de la plage"), input_formats=["%H:%M"], widget=TIME_WIDGET)
    end = forms.TimeField(label=_("Fin de la plage"), input_formats=["%H:%M"], widget=TIME_WIDGET)
    pas = forms.TypedChoiceField(label=_("Durée d'un créneau"), choices=PAS_CHOICES, coerce=int)
    capacity = forms.IntegerField(label=_("Nombre de gérants"), min_value=1, max_value=6, initial=2)
    label = forms.CharField(label=_("Intitulé de base"), max_length=140, initial="Permanence")
    include_evening = forms.BooleanField(label=_("Ajouter une plage du soir"), required=False)
    soir_start = forms.TimeField(label=_("Début du soir"), required=False, input_formats=["%H:%M"],
                                 widget=TIME_WIDGET)
    soir_end = forms.TimeField(label=_("Fin du soir"), required=False, input_formats=["%H:%M"],
                               widget=TIME_WIDGET)
    boarders_only = forms.BooleanField(label=_("Plage du soir réservée aux internes"), required=False)
    pause_start = forms.TimeField(label=_("Pas de créneau entre"), required=False, input_formats=["%H:%M"],
                                  widget=TIME_WIDGET)
    pause_end = forms.TimeField(label=_("et"), required=False, input_formats=["%H:%M"], widget=TIME_WIDGET)
    mode = forms.ChoiceField(label=_("Mode"), choices=[
        ("completer", _("Compléter sans écraser")), ("remplacer", _("Remplacer les créneaux")),
    ])

    def __init__(self, *args, campaign: Campaign | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        salle = Setting.data().get("salle", {})
        self.fields["weekdays"].initial = [str(n) for n in range(
            int(salle.get("jour_debut", 1)), int(salle.get("jour_fin", 5)) + 1)]
        self.fields["start"].initial = salle.get("day_start", "08:00")
        self.fields["end"].initial = salle.get("day_end", "18:00")
        self.fields["pas"].initial = campaign.slot_duration if campaign else salle.get("pas_minutes", 60)
        self.fields["include_evening"].initial = bool(salle.get("soir_active", False))
        self.fields["soir_start"].initial = salle.get("soir_debut", "18:00")
        self.fields["soir_end"].initial = salle.get("soir_fin", "21:00")
        self.fields["mode"].initial = "completer"

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end and end <= start:
            self.add_error("end", _("L'heure de fin doit être postérieure à l'heure de début."))
        pause_start, pause_end = data.get("pause_start"), data.get("pause_end")
        if bool(pause_start) != bool(pause_end):
            raise forms.ValidationError(_("Indiquez les deux heures de la pause."))
        if pause_start and pause_end and pause_end <= pause_start:
            self.add_error("pause_end", _("La fin de la pause doit suivre son début."))
        if data.get("include_evening"):
            soir_start, soir_end = data.get("soir_start"), data.get("soir_end")
            if not soir_start or not soir_end:
                raise forms.ValidationError(_("Indiquez les heures de la plage du soir."))
            if soir_end <= soir_start:
                self.add_error("soir_end", _("La fin du soir doit suivre son début."))
            if end and soir_start < end:
                self.add_error("soir_start", _("La plage du soir doit commencer après la plage principale."))
        return data
