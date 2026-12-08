"""Vues du planning de ménage."""
from __future__ import annotations

from collections import Counter

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from audit import services as audit
from chores import disponibilites as dispo
from chores import modele, services
from chores.models import DAYS, MAX_REFUSALS, Assignment, Campaign, ChorePreference, Response, Task, cle_tache
from core import permissions
from core import services as noyau
from core.decorators import module_required
from core.models import SchoolYear
from notifications import services as notifications

MODULE = "planning_menage"


class CampaignForm(forms.ModelForm):
    class Meta:
        model = Campaign
        fields = ["label", "description", "week", "start_date", "end_date", "deadline", "roles"]
        widgets = {"start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                   "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                   "deadline": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                   "description": forms.Textarea(attrs={"rows": 3}),
                   "roles": forms.CheckboxSelectMultiple(attrs={"class": "check-grid"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["start_date"].initial = today
        self.fields["end_date"].initial = today
        self.fields["deadline"].initial = today
        _prepare_roles_field(self.fields["roles"])


class CampaignRolesForm(forms.ModelForm):
    """Rôles concernés par une campagne existante."""

    class Meta:
        model = Campaign
        fields = ["roles"]
        widgets = {"roles": forms.CheckboxSelectMultiple(attrs={"class": "check-grid"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _prepare_roles_field(self.fields["roles"])


class TaskForm(forms.ModelForm):
    """Une tâche de la campagne : jour, lieu, nombre de personnes, grand ménage, réservation."""

    class Meta:
        model = Task
        fields = ["label", "weekday", "zone", "max_members", "grand_menage", "reserved_for"]
        widgets = {"reserved_for": forms.CheckboxSelectMultiple(attrs={"class": "check-grid"})}

    def __init__(self, *args, campaign, **kwargs):
        super().__init__(*args, **kwargs)
        from accounts.models import User

        self.campaign = campaign
        concerned_ids = services.concerned_members(campaign).values_list("pk", flat=True)
        reserved = self.instance.reserved_for.values_list("pk", flat=True) if self.instance.pk else []
        self.fields["reserved_for"].queryset = (
            User.objects.filter(status="active")
            .filter(Q(pk__in=concerned_ids) | Q(pk__in=reserved))
            .order_by("last_name", "first_name"))
        self.fields["reserved_for"].required = False
        self.fields["reserved_for"].label = _("Réserver à ces personnes")
        self.fields["reserved_for"].help_text = _(
            "Les personnes cochées sont attribuées d'office ; s'il reste des places, elles sont "
            "ouvertes aux autres membres disponibles. Ne cochez personne pour laisser la tâche "
            "ouverte à tous les membres concernés.")
        self.fields["max_members"].required = False
        self.fields["max_members"].min_value = 1
        self.fields["max_members"].max_value = 20
        self.fields["max_members"].help_text = _(
            "Nombre de personnes qui peuvent recevoir cette tâche (1 = une seule).")
        self.fields["grand_menage"].help_text = _(
            "À cocher si la tâche se fait pendant le grand ménage : seuls les membres disponibles "
            "sur sa plage pourront la recevoir.")

    def clean_max_members(self):
        return self.cleaned_data.get("max_members") or 1


class GrandMenageForm(forms.ModelForm):
    """Jour, heures et planning de la salle de référence du grand ménage."""

    class Meta:
        model = Campaign
        fields = ["planning", "grand_menage_date", "grand_menage_debut", "grand_menage_fin"]
        # ``format`` : un champ ``type="date"`` n'accepte que « AAAA-MM-JJ », pas le format français.
        widgets = {"grand_menage_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                   "grand_menage_debut": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
                   "grand_menage_fin": forms.TimeInput(format="%H:%M", attrs={"type": "time"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from plannings.models import Campaign as PlanningCampaign

        self.fields["planning"].queryset = (
            PlanningCampaign.objects.filter(year_id=self.instance.year_id, published=True)
            .order_by("-start_date"))
        self.fields["planning"].required = False
        self.fields["planning"].empty_label = _("Automatique : le plus récent publié de l'année")
        self.fields["planning"].help_text = _(
            "Les disponibilités des membres sont lues dans ce planning de la salle.")
        for name in ("grand_menage_date", "grand_menage_debut", "grand_menage_fin"):
            self.fields[name].required = False

    def clean(self):
        data = super().clean()
        jour, debut, fin = (data.get("grand_menage_date"), data.get("grand_menage_debut"),
                            data.get("grand_menage_fin"))
        if bool(jour) != bool(debut) or bool(jour) != bool(fin):
            raise forms.ValidationError(_(
                "Indiquez le jour, l'heure de début et l'heure de fin du grand ménage, ou laissez les trois vides."))
        if jour and debut and fin and fin <= debut:
            self.add_error("grand_menage_fin", _("L'heure de fin doit suivre l'heure de début."))
        return data


def _form_errors(form) -> list[str]:
    """Messages d'erreur d'un formulaire, prêts pour ``messages.error``."""
    return ["%s %s" % (form.fields[name].label if name in form.fields else "", erreur)
            for name, erreurs in form.errors.items() for erreur in erreurs]


def _prepare_roles_field(field) -> None:
    from accounts.models import Role

    field.queryset = Role.objects.order_by("order", "name")
    field.label = _("Rôles concernés")
    field.help_text = _("Ne cochez aucun rôle pour concerner tous les membres actifs.")
    field.required = False


def _campaign_for(user, today):
    """Campagne à montrer au membre : d'abord une campagne ouverte qui le concerne."""
    base = Campaign.objects.prefetch_related("roles")
    ouvertes = list(base.filter(published=True, closed=False, start_date__lte=today)
                    .order_by("-start_date")[:12])
    for campaign in ouvertes:
        if campaign.concerns(user):
            return campaign
    for campaign in list(base.order_by("-start_date")[:12]):
        if campaign.concerns(user):
            return campaign
    return ouvertes[0] if ouvertes else base.order_by("-start_date").first()


def _taches_refusables(campaign) -> list[dict]:
    """Une entrée par tâche (libellé) avec ses jours : un refus vaut pour toute la semaine."""
    par_cle: dict[str, dict] = {}
    for tache in campaign.tasks.all():
        cle = cle_tache(tache.label)
        if not cle:
            continue
        entree = par_cle.setdefault(cle, {"cle": cle, "label": tache.label, "jours": []})
        jour = "grand ménage" if tache.grand_menage else tache.get_weekday_display()
        if jour not in entree["jours"]:
            entree["jours"].append(jour)
    return sorted(par_cle.values(), key=lambda entree: entree["label"].lower())


@module_required(MODULE)
def chores_list(request):
    """Mes tâches de la semaine et ma réponse à la campagne en cours."""
    today = timezone.localdate()
    campaign = _campaign_for(request.user, today)
    mine = (Assignment.objects.filter(member=request.user).select_related("campaign")
            .order_by("-campaign__start_date", "weekday"))[:20]
    response = Response.objects.filter(campaign=campaign, member=request.user).first() if campaign else None
    pref = ChorePreference.objects.filter(campaign=campaign, member=request.user).first() if campaign else None
    refusables = _taches_refusables(campaign) if campaign else []
    cles_refusees = pref.refused_keys if pref else []
    return render(request, "chores/list.html", {
        "page_title": _("Planning de ménage"), "campaign": campaign, "mine": mine, "response": response,
        "progress": services.campaign_progress(campaign) if campaign else None,
        "can_edit": permissions.can_edit(request.user, MODULE),
        "days": DAYS, "refusables": refusables,
        "pref": pref,
        "pref_days": pref.days_list if pref else [],
        "pref_refused": cles_refusees,
        "pref_refused_labels": [entree["label"] for entree in refusables if entree["cle"] in cles_refusees],
        "concerne": campaign.concerns(request.user) if campaign else False,
        "dispo": dispo.resume_membre(campaign, request.user) if campaign else None,
        "max_refusals": MAX_REFUSALS,
    })


@module_required(MODULE)
@require_POST
def respond(request):
    """Réponse du membre : participation, note, trois tâches refusées au plus (et jours, en secours)."""
    campaign = get_object_or_404(Campaign, pk=request.POST.get("campaign"))
    try:
        services.repondre(
            request.user, campaign, request.POST.get("choice", "accept"), request.POST.get("note", ""),
            refused=request.POST.getlist("refused") if request.POST.get("avec_refus") else None,
            days=request.POST.getlist("days") if request.POST.get("avec_jours") else None)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("chores:chores_list")
    messages.success(request, _("Réponse enregistrée. Merci !"))
    return redirect("chores:chores_list")


@module_required(MODULE)
@require_POST
def mark_done(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    try:
        services.mark_done(request.user, assignment, request.FILES.get("proof"), request.POST.get("note", ""))
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("chores:chores_list")
    messages.success(request, _("Tâche déclarée faite : elle attend la validation."))
    return redirect("chores:chores_list")


@module_required(MODULE)
def admin_tracking(request):
    """Suivi administrateur : toutes les tâches, preuves, retards."""
    year = SchoolYear.current()
    if year is None:
        return noyau.aucune_annee(request)
    campaigns = Campaign.objects.filter(year=year)
    campaign_id = request.GET.get("campagne")
    campaign = campaigns.filter(pk=campaign_id).first() if campaign_id else campaigns.first()
    assignments = (Assignment.objects.filter(campaign=campaign).select_related("member", "campaign")
                   if campaign else Assignment.objects.none())
    return render(request, "chores/admin.html", {
        "page_title": _("Suivi du ménage"), "year": year, "campaigns": campaigns, "campaign": campaign,
        "assignments": assignments,
        "progress": services.campaign_progress(campaign) if campaign else None,
    })


@module_required(MODULE, edit=True)
def campaigns(request):
    year = SchoolYear.current()
    if year is None:
        return noyau.aucune_annee(request)
    rows = [{"campaign": item, "progress": services.campaign_progress(item)}
            for item in Campaign.objects.filter(year=year).prefetch_related("roles")]
    return render(request, "chores/campaigns.html", {
        "page_title": _("Campagnes de ménage"), "year": year, "rows": rows,
    })


@module_required(MODULE, edit=True)
def campaign_create(request):
    form = CampaignForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        campaign = form.save(commit=False)
        annee = SchoolYear.current()
        if annee is None:
            return noyau.aucune_annee(request)
        campaign.year = annee
        campaign.created_by = request.user
        campaign.save()
        form.save_m2m()
        services.ensure_tasks(campaign)
        audit.log(request.user, "chores.campaign_created", MODULE, campaign,
                  "Campagne créée : %s (rôles : %s)" % (campaign, campaign.roles_label))
        messages.success(request, _("Campagne créée. Publiez-la pour attribuer les tâches."))
        return redirect("chores:campaign_detail", pk=campaign.pk)
    return render(request, "chores/campaign_form.html", {"page_title": _("Nouvelle campagne"), "form": form})


@module_required(MODULE, edit=True)
def campaign_detail(request, pk):
    from accounts.models import User

    campaign = get_object_or_404(Campaign.objects.select_related("year", "planning").prefetch_related("roles"), pk=pk)
    tasks = list(campaign.tasks.all().prefetch_related("reserved_for"))
    assignments = Assignment.objects.filter(campaign=campaign).select_related("member")
    # Réarrangement : les membres concernés par la campagne, plus ceux déjà attributaires.
    concerned = list(services.concerned_members(campaign))
    concerned_ids = {membre.pk for membre in concerned}
    assigned_ids = set(assignments.values_list("member_id", flat=True))
    members = list(User.objects.filter(status="active")
                   .filter(Q(pk__in=concerned_ids) | Q(pk__in=assigned_ids))
                   .order_by("last_name", "first_name"))
    responses = {item.member_id: item for item in Response.objects.filter(campaign=campaign)}
    prefs = {pref.member_id: pref for pref in ChorePreference.objects.filter(campaign=campaign)}
    libelles = {}
    for tache in tasks:
        libelles.setdefault(cle_tache(tache.label), tache.label)
    counts = Counter(assignments.values_list("member_id", flat=True))
    par_tache = Counter(assignments.values_list("task_def_id", flat=True))
    for tache in tasks:
        tache.nb_attribues = par_tache.get(tache.pk, 0)
        tache.reserved_names = [membre.get_full_name() or membre.email for membre in tache.reserved_for.all()]
    dispos = dispo.disponibilites(campaign, members)
    grand_menage = dispos["grand_menage"]
    lignes = [{
        "membre": membre,
        "reponse": responses.get(membre.pk),
        "jours_labels": [str(nom) for code, nom in DAYS if code in dispos["jours"].get(membre.pk, ())],
        "grand_menage": None if grand_menage is None else bool(grand_menage.get(membre.pk, False)),
        "refus": [libelles[cle] for cle in (prefs[membre.pk].refused_keys if membre.pk in prefs else [])
                  if cle in libelles],
        "taches": counts.get(membre.pk, 0),
    } for membre in members]
    return render(request, "chores/campaign_detail.html", {
        "page_title": campaign.label, "campaign": campaign,
        "progress": services.campaign_progress(campaign),
        "assignments": assignments,
        "tasks": tasks, "days": DAYS, "lignes": lignes,
        "members": members,
        "roles_form": CampaignRolesForm(instance=campaign),
        "grand_menage_form": GrandMenageForm(instance=campaign),
        "planning_reference": dispos["planning"],
        "source_dispo": dispos["source"],
        "non_attribuees": services.taches_non_attribuees(campaign) if campaign.published else [],
        "reservations_non_honorees": (services.reservations_non_honorees(campaign)
                                      if campaign.published and assignments.exists() else []),
        "concerned_count": len(concerned),
        "date_butoir": campaign.response_deadline,
        "date_butoir_valeur": max(campaign.response_deadline, timezone.localdate()),
        "date_butoir_min": timezone.localdate(),
    })


@module_required(MODULE, edit=True)
@require_POST
def campaign_roles(request, pk):
    """Change les rôles concernés par une campagne (les attributions déjà faites ne bougent pas)."""
    campaign = get_object_or_404(Campaign, pk=pk)
    form = CampaignRolesForm(request.POST, instance=campaign)
    if form.is_valid():
        form.save()
        audit.log(request.user, "chores.roles_updated", MODULE, campaign,
                  "Rôles concernés : %s" % campaign.roles_label)
        messages.success(request, _("Rôles enregistrés : %(nombre)s membre(s) actif(s) concerné(s). "
                                    "Les tâches déjà attribuées ne changent pas.")
                         % {"nombre": services.concerned_members(campaign).count()})
    else:
        messages.error(request, _("Rôles non enregistrés : %(errors)s") % {"errors": form.errors.as_text()})
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def postpone(request, pk):
    """Décale la date butoir des réponses de la campagne."""
    from datetime import date

    campaign = get_object_or_404(Campaign, pk=pk)
    try:
        new_date = date.fromisoformat((request.POST.get("date_butoir") or "").strip())
    except ValueError:
        messages.error(request, _("Date invalide : choisissez une date dans le champ."))
        return redirect("chores:campaign_detail", pk=pk)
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
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
def modele_export(request, pk):
    """Exporte la liste des tâches de la campagne (CSV : Tâche ; Jour ; Lieu)."""
    campaign = get_object_or_404(Campaign, pk=pk)
    contenu = modele.export_csv(campaign)
    audit.log(request.user, "chores.planning_exported", MODULE, campaign,
              "Export CSV de la liste des tâches (%s tâche(s))" % campaign.tasks.count(), request=request)
    response = HttpResponse(contenu, content_type="text/csv; charset=utf-8")
    nom = slugify(campaign.label)[:40] or str(campaign.pk)
    response["Content-Disposition"] = 'attachment; filename="taches-menage-%s.csv"' % nom
    return response


@module_required(MODULE, edit=True)
@require_POST
def modele_import(request, pk):
    """Importe une liste de tâches modifiée : le fichier devient la liste des tâches de la campagne."""
    campaign = get_object_or_404(Campaign, pk=pk)
    fichier = request.FILES.get("fichier")
    if fichier is None:
        messages.error(request, _("Choisissez un fichier CSV à importer."))
        return redirect("chores:campaign_detail", pk=pk)
    try:
        rapport = modele.import_planning(campaign, modele.read_rows(fichier), request.user)
    except ValueError as exc:
        problemes = exc.args[0] if exc.args and isinstance(exc.args[0], list) else [str(exc)]
        for probleme in problemes[:8]:
            messages.error(request, probleme)
        if len(problemes) > 8:
            messages.error(request, _("… et %(nombre)s autre(s) erreur(s).") % {"nombre": len(problemes) - 8})
        return redirect("chores:campaign_detail", pk=pk)
    messages.success(request, _(
        "Liste des tâches importée : %(creees)s tâche(s) créée(s), %(modifiees)s modifiée(s), "
        "%(conservees)s inchangée(s), %(supprimees)s retirée(s).") % {
            "creees": rapport["taches_creees"], "modifiees": rapport["taches_modifiees"],
            "conservees": rapport["taches_conservees"], "supprimees": rapport["taches_supprimees"]})
    if rapport["taches_attribuees_conservees"]:
        messages.info(request, _("%(nombre)s tâche(s) déjà attribuée(s) n'ont pas pu être retirées : "
                                 "l'import ne modifie pas les attributions.") % {
            "nombre": rapport["taches_attribuees_conservees"]})
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def delete(request, pk):
    """Supprime une campagne de ménage et les tâches qui en découlent."""
    campaign = get_object_or_404(Campaign, pk=pk)
    label = str(campaign)
    campaign.delete()
    audit.log(request.user, "chores.campaign_deleted", MODULE, None,
              "Campagne de ménage supprimée : %s" % label, level="warn", request=request)
    messages.success(request, _("Campagne « %(label)s » supprimée.") % {"label": label})
    return redirect("chores:campaigns")


@module_required(MODULE, edit=True)
@require_POST
def publish(request, pk):
    """Publie la campagne : les membres concernés sont invités à répondre."""
    campaign = get_object_or_404(Campaign, pk=pk)
    count = services.publish(campaign, request.user)
    messages.success(request, _("Campagne publiée : %(nombre)s membre(s) invité(s) à répondre. "
                                "Attribuez les tâches une fois les réponses closes.") % {"nombre": count})
    return redirect("chores:campaign_detail", pk=pk)


def _retour_attribution(request, campaign, rapport: dict, verbe: str) -> None:
    """Messages de retour après une attribution : ce qui a été distribué, ce qui n'a pas pu l'être."""
    if rapport["source"] == "declare":
        messages.warning(request, _("Aucun planning de la salle publié pour cette année : les disponibilités "
                                    "n'ont pas pu être vérifiées (ni les jours, ni le grand ménage)."))
    if rapport["creees"]:
        messages.success(request, _("%(nombre)s tâche(s) %(verbe)s(s) à %(membres)s membre(s).") % {
            "nombre": rapport["creees"], "verbe": verbe,
            "membres": len({item.member_id for item in rapport["assignments"]})})
    else:
        messages.info(request, _("Aucune tâche à attribuer : tout est déjà distribué, ou personne ne peut les faire."))
    for row in rapport["non_attribuees"]:
        messages.warning(request, _("« %(tache)s » n'a pas pu être attribuée : %(raison)s.") % {
            "tache": row["tache"].label, "raison": row["raison"]})
    for row in services.reservations_non_honorees(campaign):
        messages.warning(request, _("« %(tache)s » : %(membre)s était réservé(e) mais ne l'a pas reçue "
                                    "(%(raison)s).") % {"tache": row["tache"].label,
                                                        "membre": row["membre"].get_full_name() or row["membre"].email,
                                                        "raison": row["raison"]})


@module_required(MODULE, edit=True)
@require_POST
def assign(request, pk):
    """Attribue les tâches encore libres et prévient les membres qui en reçoivent."""
    campaign = get_object_or_404(Campaign, pk=pk)
    try:
        rapport = services.attribuer(campaign, request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("chores:campaign_detail", pk=pk)
    services.notifier_attribution(campaign, rapport)
    _retour_attribution(request, campaign, rapport, _("attribuée"))
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def reattribute(request, pk):
    """Recalcule toute l'attribution : les tâches ni faites ni validées sont réattribuées."""
    campaign = get_object_or_404(Campaign, pk=pk)
    try:
        rapport = services.reattribuer(campaign, request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("chores:campaign_detail", pk=pk)
    services.notifier_attribution(campaign, rapport)
    _retour_attribution(request, campaign, rapport, _("réattribuée"))
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def campaign_grand_menage(request, pk):
    """Fixe le jour, les heures et le planning de la salle de référence du grand ménage."""
    campaign = get_object_or_404(Campaign, pk=pk)
    form = GrandMenageForm(request.POST, instance=campaign)
    if form.is_valid():
        services.definir_grand_menage(
            campaign, form.cleaned_data["grand_menage_date"], form.cleaned_data["grand_menage_debut"],
            form.cleaned_data["grand_menage_fin"], form.cleaned_data.get("planning"), request.user)
        messages.success(request, _("Grand ménage enregistré : %(label)s.") % {
            "label": campaign.grand_menage_label or _("aucun")})
    else:
        for erreur in _form_errors(form):
            messages.error(request, erreur)
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def close(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    campaign.closed = True
    campaign.save(update_fields=["closed"])
    audit.log(request.user, "chores.campaign_published", MODULE, campaign, "Campagne clôturée : %s" % campaign)
    messages.success(request, _("Campagne clôturée."))
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def remind(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    report = services.relance(campaign, request.user)
    notifications.feedback(
        request, report,
        succes=_("Relance envoyée à %(nombre)s membre(s)"),
        vide=_("Aucune tâche en attente : aucun rappel envoyé."))
    return redirect("chores:campaign_detail", pk=pk)


@module_required(MODULE, edit=True)
@require_POST
def validate(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    services.validate(assignment, request.user)
    messages.success(request, _("Tâche validée."))
    return redirect("chores:admin_tracking")


@module_required(MODULE, edit=True)
@require_POST
def request_redo(request, pk):
    assignment = get_object_or_404(Assignment, pk=pk)
    try:
        services.request_redo(assignment, request.user, request.POST.get("reason", ""))
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("chores:admin_tracking")
    messages.warning(request, _("Tâche renvoyée au membre avec le motif."))
    return redirect("chores:admin_tracking")

@module_required(MODULE, edit=True)
def task_add(request, pk):
    """L'administration ajoute une tâche à la campagne (jour, lieu, personnes, grand ménage, réservation)."""
    campaign = get_object_or_404(Campaign, pk=pk)
    form = TaskForm(request.POST or None, campaign=campaign)
    if request.method == "POST" and form.is_valid():
        tache = form.save(commit=False)
        tache.campaign = campaign
        tache.save()
        form.save_m2m()
        audit.log(request.user, "chores.task_added", MODULE, campaign, "Tâche ajoutée : %s" % tache.label)
        messages.success(request, _("Tâche ajoutée à la campagne."))
        return redirect("chores:campaign_detail", pk=pk)
    return render(request, "chores/task_form.html", {
        "page_title": _("Nouvelle tâche"), "campaign": campaign, "form": form, "tache": None})


@module_required(MODULE, edit=True)
def task_edit(request, pk, task_pk):
    """Modifie une tâche : libellé, jour, lieu, nombre de personnes, grand ménage, réservation."""
    campaign = get_object_or_404(Campaign, pk=pk)
    tache = get_object_or_404(Task, pk=task_pk, campaign=campaign)
    form = TaskForm(request.POST or None, instance=tache, campaign=campaign)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log(request.user, "chores.task_updated", MODULE, campaign, "Tâche modifiée : %s" % tache.label)
        messages.success(request, _("Tâche « %(tache)s » enregistrée.") % {"tache": tache.label})
        return redirect("chores:campaign_detail", pk=pk)
    return render(request, "chores/task_form.html", {
        "page_title": _("Modifier la tâche"), "campaign": campaign, "form": form, "tache": tache})


@module_required(MODULE, edit=True)
@require_POST
def task_delete(request, pk):
    campaign_task = get_object_or_404(Task, pk=pk)
    campaign = campaign_task.campaign
    if campaign_task.assignments.exists():
        messages.error(request, _("Cette tâche est déjà attribuée : réarrangez ou supprimez "
                                  "d'abord l'attribution."))
    else:
        label = campaign_task.label
        campaign_task.delete()
        audit.log(request.user, "chores.task_deleted", MODULE, campaign, "Tâche retirée : %s" % label)
        messages.success(request, _("Tâche retirée de la campagne."))
    return redirect("chores:campaign_detail", pk=campaign.pk)


@module_required(MODULE, edit=True)
@require_POST
def reassign(request, pk):
    """Réarrange une attribution : autre membre et/ou autre jour."""
    from accounts.models import User

    assignment = get_object_or_404(Assignment, pk=pk)
    member = get_object_or_404(User, pk=request.POST.get("member"))
    campaign = assignment.campaign
    deja_attribue = Assignment.objects.filter(campaign=campaign, member=member).exists()
    if not deja_attribue and not services.concerned_members(campaign).filter(pk=member.pk).exists():
        messages.error(request, _("Ce membre n'est pas concerné par cette campagne."))
        return redirect("chores:campaign_detail", pk=campaign.pk)
    if (Assignment.objects.filter(campaign=campaign, task_def_id=assignment.task_def_id, member=member)
            .exclude(pk=assignment.pk).exists()):
        messages.error(request, _("Ce membre a déjà cette tâche."))
        return redirect("chores:campaign_detail", pk=campaign.pk)
    try:
        weekday = int(request.POST.get("weekday") or assignment.weekday)
    except ValueError:
        weekday = assignment.weekday
    if weekday not in dict(DAYS):
        weekday = assignment.weekday
    avant = "%s / %s" % (assignment.member, assignment.get_weekday_display())
    assignment.member = member
    assignment.weekday = weekday
    assignment.save(update_fields=["member", "weekday"])
    audit.log(request.user, "chores.assignment_updated", MODULE, assignment,
              "Tâche réarrangée (%s → %s / %s)" % (avant, member, assignment.get_weekday_display()))
    messages.success(request, _("Tâche réattribuée à %(membre)s (%(jour)s).")
                     % {"membre": member.get_full_name() or member.email,
                        "jour": assignment.periode_label})
    for avertissement in services.verifier_attribution(campaign, assignment.task_def, member, weekday):
        messages.warning(request, _("Attention : %(avertissement)s.") % {"avertissement": avertissement})
    return redirect("chores:campaign_detail", pk=assignment.campaign_id)
