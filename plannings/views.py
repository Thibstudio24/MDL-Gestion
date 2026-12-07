"""Vues du planning de la salle."""
from __future__ import annotations

import csv
from datetime import time

from django import forms
from django.contrib import messages
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.db.models import Max
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from audit import services as audit
from core import permissions
from core import services as noyau
from core.decorators import module_required
from core.models import SchoolYear, Setting
from notifications import services as notifications
from plannings import services
from plannings.forms import SlotForm, SlotGeneratorForm
from plannings.models import DAYS, Availability, Campaign, Slot, evening_start

MODULE = "planning_salle"


def _preview_by_day(result: dict) -> list[dict]:
    grouped = {}
    for slot in result["crees"]:
        grouped.setdefault(slot.weekday, []).append(slot)
    labels = dict(DAYS)
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    return [{"weekday": day, "label": labels.get(day, ""), "slots": slots}
            for day, slots in sorted(grouped.items(), key=lambda item: day_order.get(item[0], 7))]


def _loss_confirmation_text(count: int) -> str:
    if count == 1:
        return "1 réponse sera perdue"
    return "%d réponses seront perdues" % count


def _detail_context(request, campaign, **extra) -> dict:
    """Contexte commun de la fiche de campagne (grille de réponses, couverture, outils)."""
    can_edit = permissions.can_edit(request.user, MODULE)
    today = timezone.localdate()
    context = {
        "page_title": campaign.label, "campaign": campaign,
        "slots": list(Slot.objects.filter(campaign=campaign)),
        "stats": services.campaign_stats(campaign), "days": services.by_day(campaign),
        "grid": services.answer_grid(campaign, request.user),
        "evening_start": evening_start(),
        "can_edit": can_edit,
        "date_butoir": campaign.end_date,
        "date_butoir_valeur": max(campaign.end_date, today),
        "date_butoir_min": today,
        # « Consulter » suffit pour répondre : la grille est le seul écrit ouvert à ce niveau.
        "can_answer": campaign.is_open and permissions.can_view(request.user, MODULE),
        "generator_form": SlotGeneratorForm(campaign=campaign),
        "editable_slots": can_edit and not campaign.published and not campaign.closed,
        "can_empty_slots": (
            can_edit and not campaign.published and
            not campaign.closed and not Availability.objects.filter(campaign=campaign).exists()
        ),
    }
    context.update(extra)
    return context


@module_required(MODULE)
def planning_list(request):
    """Campagnes en cours et passées."""
    year = SchoolYear.current()
    if year is None:
        return noyau.aucune_annee(request)
    campaigns = Campaign.objects.filter(year=year).select_related("year")
    rows = [{"campaign": item, "stats": services.campaign_stats(item)} for item in campaigns]
    return render(request, "plannings/list.html", {
        "page_title": _("Planning de la salle"), "year": year, "rows": rows,
        "can_edit": permissions.can_edit(request.user, MODULE),
    })


@module_required(MODULE)
def campaign_detail(request, pk):
    """Grille des créneaux et réponses."""
    campaign = get_object_or_404(Campaign.objects.select_related("year"), pk=pk)
    return render(request, "plannings/detail.html", _detail_context(request, campaign))


@module_required(MODULE)
def coverage(request, pk):
    """Couverture : créneaux sans gérant en évidence."""
    campaign = get_object_or_404(Campaign, pk=pk)
    stats = services.campaign_stats(campaign)
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    rows = sorted(stats["coverage"].values(),
                  key=lambda row: (row["covered"], day_order.get(row["slot"].weekday, 7), row["slot"].start_time))
    return render(request, "plannings/coverage.html", {
        "page_title": _("Couverture"), "campaign": campaign, "stats": stats, "rows": rows,
        "can_edit": permissions.can_edit(request.user, MODULE),
    })


@module_required(MODULE)
def my_availabilities(request):
    """Mes disponibilités, toutes campagnes confondues : les créneaux que j'ai cochés."""
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    answers = (Availability.objects.filter(member=request.user, available=True)
               .select_related("campaign", "slot"))
    items = sorted((item for item in answers if services.may_answer(request.user, item.slot)),
                   key=lambda item: (-item.campaign.start_date.toordinal(),
                                     day_order.get(item.slot.weekday, 7), item.slot.start_time))
    return render(request, "plannings/mine.html", {"page_title": _("Mes disponibilités"), "items": items})


@module_required(MODULE)  # « Consulter » suffit pour répondre ; créer, publier, exporter restent à « Modifier ».
@require_POST
def save_grid(request, pk):
    """Enregistre la grille de réponses : case cochée = disponible, décochée = indisponible."""
    campaign = get_object_or_404(Campaign, pk=pk)
    checked = set()
    for raw in request.POST.getlist("creneaux"):
        try:
            checked.add(int(raw))
        except (TypeError, ValueError):
            continue
    try:
        result = services.save_grid(request.user, campaign, checked, request.POST.get("note", ""))
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, _("Disponibilités enregistrées : %(n)d créneau(x) disponible(s) sur %(total)d.") % {
            "n": result["available"], "total": result["total"]})
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
def campaign_create(request):
    """Création d'une campagne et de ses créneaux types."""
    year = SchoolYear.current()
    if year is None:
        return noyau.aucune_annee(request)
    form = CampaignForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        campaign = form.save(commit=False)
        campaign.year = year
        campaign.created_by = request.user
        campaign.save()
        if form.cleaned_data["create_slots"]:
            _default_slots(campaign)
        audit.log(request.user, "planning.campaign_created", MODULE, campaign, "Campagne créée : %s" % campaign)
        message = (_("Campagne créée avec ses créneaux types. Publiez-la pour ouvrir les réponses.")
                   if form.cleaned_data["create_slots"] else
                   _("Campagne créée sans créneaux. Vous pourrez les générer ensuite."))
        messages.success(request, message)
        return redirect("plannings:campaign_detail", pk=campaign.pk)
    return render(request, "plannings/campaign_form.html", {"page_title": _("Nouvelle campagne"), "form": form})


@module_required(MODULE, edit=True)
@require_POST
def publish(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    services.publish(campaign, request.user)
    messages.success(request, _("Campagne publiée : les membres ont été notifiés."))
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def close(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    services.close_campaign(campaign, request.user)
    messages.success(request, _("Campagne clôturée."))
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def postpone(request, pk):
    """Décale la date butoir (clôture des réponses) de la campagne."""
    from datetime import date

    campaign = get_object_or_404(Campaign, pk=pk)
    try:
        new_date = date.fromisoformat((request.POST.get("date_butoir") or "").strip())
    except ValueError:
        messages.error(request, _("Date invalide : choisissez une date dans le champ."))
        return redirect("plannings:campaign_detail", pk=pk)
    try:
        result = services.postpone_deadline(
            campaign, new_date, request.user,
            notify_pending=request.POST.get("prevenir") == "on",
            reopen=request.POST.get("rouvrir") == "on")
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        message = _("Date butoir fixée au %(date)s.") % {"date": result["date"].strftime("%d/%m/%Y")}
        if result["reopened"]:
            message += " " + _("La campagne a été rouverte.")
        if result["notified"]:
            message += " " + _("%(nombre)s membre(s) sans réponse prévenu(s).") % {"nombre": result["notified"]}
        messages.success(request, message)
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def delete(request, pk):
    """Supprime une campagne de planning de salle et ses créneaux."""
    campaign = get_object_or_404(Campaign, pk=pk)
    label = str(campaign)
    campaign.delete()
    audit.log(request.user, "planning.campaign_deleted", MODULE, None,
              "Campagne de planning supprimée : %s" % label, level="warn", request=request)
    messages.success(request, _("Campagne « %(label)s » supprimée.") % {"label": label})
    return redirect("plannings:planning_list")


@module_required(MODULE, edit=True)
@require_POST
def remind(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    report = services.send_reminder(campaign, request.user)
    notifications.feedback(
        request, report,
        succes=_("Rappel envoyé à %(nombre)s membre(s)"),
        vide=_("Tous les membres actifs ont déjà répondu : aucun rappel envoyé."))
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def slot_add(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.closed:
        messages.error(request, _("Cette campagne est clôturée : impossible d'ajouter un créneau."))
        return redirect("plannings:campaign_detail", pk=pk)
    if campaign.published:
        messages.error(request, _("Cette campagne est publiée : ses créneaux ne peuvent plus être modifiés."))
        return redirect("plannings:campaign_detail", pk=pk)

    form = SlotForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Créneau non ajouté : %(errors)s") % {"errors": form.errors.as_text()})
        return redirect("plannings:campaign_detail", pk=pk)

    slot = form.save(commit=False)
    slot.campaign = campaign
    slot.order = (campaign.slots.aggregate(max_order=Max("order"))["max_order"] or 0) + 10
    slot.save()
    audit.log(request.user, "planning.slot_added", MODULE, slot, "Créneau ajouté : %s" % slot,
              request=request)
    messages.success(request, _("Créneau ajouté."))
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def slot_delete(request, pk):
    slot = get_object_or_404(Slot, pk=pk)
    campaign_id = slot.campaign_id
    if slot.campaign.published or slot.campaign.closed:
        messages.error(request, _("Les créneaux d'une campagne publiée ou clôturée sont en lecture seule."))
        return redirect("plannings:campaign_detail", pk=campaign_id)
    slot.delete()
    messages.success(request, _("Créneau supprimé."))
    return redirect("plannings:campaign_detail", pk=campaign_id)


@module_required(MODULE, edit=True)
@require_POST
def slot_generate(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.published or campaign.closed:
        messages.error(request, _("Cette campagne est en lecture seule : les créneaux ne peuvent pas être générés."))
        return redirect("plannings:campaign_detail", pk=pk)
    if request.POST.get("action") == "cancel":
        return redirect("plannings:campaign_detail", pk=pk)

    def show_preview(form, payload=None, result=None, token=None, lost=0, confirm_text=""):
        return render(request, "plannings/detail.html", _detail_context(
            request, campaign, generator_form=form, editable_slots=True,
            generation_preview=result, generation_token=token, generation_payload=payload,
            lost_answers=lost, confirmation_text=confirm_text,
        ))

    if request.POST.get("signed_payload"):
        token = request.POST["signed_payload"]
        try:
            data = signing.loads(token, salt="plannings.slot_generation", max_age=900)
        except (BadSignature, SignatureExpired):
            messages.error(request, _("L'aperçu a expiré ou n'est plus valide. Recommencez la génération."))
            return redirect("plannings:campaign_detail", pk=pk)
        data.pop("boarders_only", None)  # ancien jeton : la plage du soir est toujours réservée aux internes
        data["weekdays"] = [int(value) for value in data["weekdays"]]
        data["start"] = time.fromisoformat(data["start"])
        data["end"] = time.fromisoformat(data["end"])
        data["pause"] = tuple(time.fromisoformat(value) for value in data["pause"]) if data["pause"] else None
        data["soir"] = tuple(time.fromisoformat(value) for value in data["soir"]) if data["soir"] else None
        lost = Availability.objects.filter(campaign=campaign).count() if data["mode"] == "remplacer" else 0
        confirm_text = _loss_confirmation_text(lost) if lost else ""
        if request.POST.get("confirm") == "1":
            if confirm_text and request.POST.get("confirmation", "").strip() != confirm_text:
                messages.error(request, _("Confirmation incorrecte. Retapez exactement « %(texte)s ».") %
                               {"texte": confirm_text})
                result = services.generate_slots(campaign, **data, dry_run=True)
                result["by_day"] = _preview_by_day(result)
                return show_preview(SlotGeneratorForm(campaign=campaign), result=result, token=token,
                                    lost=lost, confirm_text=confirm_text)
            try:
                result = services.generate_slots(campaign, **data, confirm_loss=bool(confirm_text))
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("plannings:campaign_detail", pk=pk)
            campaign.slot_duration = data["pas"]
            campaign.save(update_fields=["slot_duration"])
            if campaign.published:
                from accounts.models import User
                from notifications.services import notify_many

                notify_many(User.objects.filter(status="active"), "planning_published",
                            "Créneaux du planning mis à jour", "De nouveaux créneaux sont disponibles pour %s." %
                            campaign.label, url="/planning/%d/" % campaign.pk, channels={"inapp", "push"})
            audit.log(request.user, "planning.slots_generated", MODULE, campaign,
                      "%d créneaux générés" % result["total"], request=request)
            jours = len({slot.weekday for slot in result["crees"]})
            pauses = sum(1 for item in result["ignores"] if item["reason"] == "pause")
            en_place = sum(1 for item in result["ignores"] if item["reason"] == "déjà en place")
            if not result["total"] and en_place:
                message = _("0 nouveau créneau, %(n)d déjà en place") % {"n": en_place}
            else:
                if result["total"] == 1:
                    message = _("1 créneau créé sur %(jours)d jour(s)") % {"jours": jours}
                else:
                    message = _("%(n)d créneaux créés sur %(jours)d jours") % {
                        "n": result["total"], "jours": jours}
            if pauses:
                message += _(" · %(n)d ignoré(s) (pause)") % {"n": pauses}
            elif en_place and result["total"]:
                message += _(" · %(n)d déjà en place") % {"n": en_place}
            for trou in result["trous"]:
                message += _(" · le dernier créneau de %(minutes)d min a été ignoré") % {
                    "minutes": trou["minutes"]}
            messages.success(request, message)
            return redirect("plannings:campaign_detail", pk=pk)

        result = services.generate_slots(campaign, **data, dry_run=True)
        result["by_day"] = _preview_by_day(result)
        return show_preview(SlotGeneratorForm(campaign=campaign), result=result, token=token,
                            lost=lost, confirm_text=confirm_text)

    form = SlotGeneratorForm(request.POST, campaign=campaign)
    if not form.is_valid():
        return show_preview(form)
    cleaned = form.cleaned_data
    data = {
        "weekdays": cleaned["weekdays"],
        "start": cleaned["start"].isoformat(), "end": cleaned["end"].isoformat(),
        "pas": cleaned["pas"], "capacity": cleaned["capacity"], "label": cleaned["label"],
        "pause": ([cleaned["pause_start"].isoformat(), cleaned["pause_end"].isoformat()]
                  if cleaned["pause_start"] else None),
        "soir": ([cleaned["soir_start"].isoformat(), cleaned["soir_end"].isoformat()]
                 if cleaned["include_evening"] else None),
        "mode": cleaned["mode"],
    }
    token = signing.dumps(data, salt="plannings.slot_generation")
    result = services.generate_slots(
        campaign, weekdays=data["weekdays"], start=cleaned["start"], end=cleaned["end"],
        pas=data["pas"], capacity=data["capacity"], label=data["label"],
        pause=(cleaned["pause_start"], cleaned["pause_end"]) if cleaned["pause_start"] else None,
        soir=(cleaned["soir_start"], cleaned["soir_end"]) if cleaned["include_evening"] else None,
        mode=data["mode"], dry_run=True,
    )
    result["by_day"] = _preview_by_day(result)
    lost = Availability.objects.filter(campaign=campaign).count() if data["mode"] == "remplacer" else 0
    confirm_text = _loss_confirmation_text(lost) if lost else ""
    return show_preview(form, result=result, token=token, lost=lost, confirm_text=confirm_text)


@module_required(MODULE, edit=True)
@require_POST
def slots_clear(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.published or campaign.closed or Availability.objects.filter(campaign=campaign).exists():
        messages.error(request, _("Impossible de vider les créneaux : campagne publiée/clôturée ou réponses existantes."))
    else:
        count = campaign.slots.all().delete()[0]
        messages.success(request, _("%(n)d créneau(x) supprimé(s).") % {"n": count})
    return redirect("plannings:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
def export(request, pk):
    """Export de la grille : CSV pour tableur, PDF A4 paysage pour affichage papier.

    Réservé au niveau « Modifier » : un profil « Consulter » répond mais n'exporte pas.
    """
    campaign = get_object_or_404(Campaign, pk=pk)
    if request.GET.get("format") == "pdf":
        from plannings import pdf

        audit.log(request.user, "planning.campaign_updated", MODULE, campaign, "Export du planning (PDF)")
        return pdf.campaign_pdf(campaign)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="planning-%s.csv"' % campaign.pk
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(["Jour", "Créneau", "Intitulé", "Disponibles", "Indisponibles"])
    for row in services.by_day(campaign):
        writer.writerow([row["label"], "%s–%s" % (row["slot"].start_time.strftime("%H:%M"),
                                                  row["slot"].end_time.strftime("%H:%M")),
                         row["slot"].label,
                         ", ".join(str(item.member) for item in row["available"]),
                         ", ".join(str(item.member) for item in row["unavailable"])])
    audit.log(request.user, "planning.campaign_updated", MODULE, campaign, "Export du planning")
    return response


def _default_slots(campaign) -> None:
    """Cinq créneaux types du midi, générés par le même service que l'outil."""
    services.generate_slots(
        campaign, weekdays=range(1, 6), start=time(12), end=time(13),
        pas=60, capacity=2, label="Permanence", mode="completer",
    )


class CampaignForm(forms.ModelForm):
    create_slots = forms.BooleanField(
        label=_("Créer les créneaux types du midi tout de suite"),
        required=False, initial=True,
    )

    class Meta:
        model = Campaign
        fields = ["label", "description", "week", "start_date", "end_date", "slot_duration"]
        widgets = {"start_date": forms.DateInput(attrs={"type": "date"}),
                   "end_date": forms.DateInput(attrs={"type": "date"}),
                   "description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["start_date"].initial = today
        self.fields["end_date"].initial = today.replace(day=min(28, today.day + 14))
        self.fields["slot_duration"].initial = Setting.data().get("salle", {}).get("pas_minutes", 60)
        if self.initial.get("create_slots") is None:
            self.fields["create_slots"].initial = True
