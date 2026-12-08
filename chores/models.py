"""Planning de ménage : campagnes, tâches attribuées, preuves photographiques."""
from __future__ import annotations

import unicodedata

from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

STATUSES = [("todo", _("à faire")), ("done", _("fait, à valider")), ("validated", _("validé")),
            ("redo", _("à refaire"))]
CHOICES = [("accept", _("J'accepte")), ("decline", _("Je ne peux pas"))]
DAYS = [(1, _("lundi")), (2, _("mardi")), (3, _("mercredi")), (4, _("jeudi")), (5, _("vendredi")),
        (6, _("samedi")), (0, _("dimanche"))]
WEEKS = [("Q1", _("Premier trimestre")), ("Q2", _("Deuxième trimestre")), ("Q3", _("Troisième trimestre")),
         ("AN", _("Année entière"))]
DEFAULT_TASKS = ["Vider les poubelles", "Passer le balai", "Nettoyer les tables", "Ranger le matériel",
                 "Vérifier les fenêtres fermées"]
#: Nombre maximum de tâches qu'un membre peut refuser dans une campagne.
MAX_REFUSALS = 3


def code_jour(jour) -> int:
    """Code de jour de ``DAYS`` (1 = lundi … 6 = samedi, 0 = dimanche) pour une date."""
    return (jour.weekday() + 1) % 7


def cle_tache(label: str) -> str:
    """Clé d'une tâche pour les refus : libellé sans accents, casse ni ponctuation.

    « Passer le balai » et « passer  le BALAI » donnent la même clé : un refus porte sur la
    tâche, pas sur un jour, un lieu ni une orthographe exacte.
    """
    value = unicodedata.normalize("NFD", (label or "").strip().lower())
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return "".join(char for char in value if char.isalnum())


class Campaign(models.Model):
    label = models.CharField(_("libellé"), max_length=140)
    description = models.TextField(_("description"), blank=True)
    year = models.ForeignKey("core.SchoolYear", on_delete=models.CASCADE, related_name="chore_campaigns")
    week = models.CharField(_("période"), max_length=2, choices=WEEKS, default="Q1")
    start_date = models.DateField(_("début de la semaine"))
    end_date = models.DateField(_("fin de la semaine"))
    deadline = models.DateField(_("date limite de réponse"), null=True, blank=True)
    roles = models.ManyToManyField("accounts.Role", blank=True, related_name="chore_campaigns",
                                   verbose_name=_("rôles concernés"))
    published = models.BooleanField(_("publiée"), default=False)
    closed = models.BooleanField(_("clôturée"), default=False)
    reminder_sent_at = models.DateTimeField(_("rappel envoyé le"), null=True, blank=True)
    planning = models.ForeignKey("plannings.Campaign", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="chore_campaigns",
                                 verbose_name=_("planning de la salle de référence"))
    grand_menage_date = models.DateField(_("jour du grand ménage"), null=True, blank=True)
    grand_menage_debut = models.TimeField(_("début du grand ménage"), null=True, blank=True)
    grand_menage_fin = models.TimeField(_("fin du grand ménage"), null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Campagne de ménage")
        verbose_name_plural = _("Campagnes de ménage")
        ordering = ["-start_date"]

    def __str__(self) -> str:
        return self.label

    @property
    def response_deadline(self):
        """Date butoir des réponses : la date limite si elle est posée, sinon la fin de semaine."""
        return self.deadline or self.end_date

    @property
    def is_open(self) -> bool:
        today = timezone.localdate()
        return self.published and not self.closed and today <= self.response_deadline

    def concerns(self, user) -> bool:
        """La campagne concerne-t-elle ce membre ? Aucun rôle coché = tous les membres."""
        role_ids = {role.pk for role in self.roles.all()}
        if not role_ids:
            return True
        return getattr(user, "role_id", None) in role_ids

    @property
    def roles_label(self) -> str:
        names = [role.name for role in self.roles.all()]
        return ", ".join(names) if names else str(_("tous les rôles"))

    @property
    def grand_menage_defini(self) -> bool:
        """Le jour et la plage horaire du grand ménage sont-ils renseignés ?"""
        return bool(self.grand_menage_date and self.grand_menage_debut and self.grand_menage_fin)

    @property
    def grand_menage_label(self) -> str:
        """« samedi 14/12/2026, 14:00–17:00 », vide quand le grand ménage n'est pas défini."""
        if not self.grand_menage_defini:
            return ""
        jour = dict(DAYS).get(code_jour(self.grand_menage_date), "")
        return "%s %s, %s–%s" % (jour, self.grand_menage_date.strftime("%d/%m/%Y"),
                                 self.grand_menage_debut.strftime("%H:%M"),
                                 self.grand_menage_fin.strftime("%H:%M"))


class Task(models.Model):
    """Une tâche choisie par l'administration pour une campagne (jour + lieu)."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="tasks")
    label = models.CharField(_("tâche"), max_length=160)
    weekday = models.PositiveSmallIntegerField(_("jour"), choices=DAYS, default=1)
    zone = models.CharField(_("lieu"), max_length=120, default="Local MDL")
    max_members = models.PositiveSmallIntegerField(_("personnes au maximum"), default=1)
    grand_menage = models.BooleanField(_("grand ménage"), default=False)
    reserved_for = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True,
                                          related_name="reserved_chore_tasks",
                                          verbose_name=_("réservée à"))

    class Meta:
        verbose_name = _("Tâche de campagne")
        verbose_name_plural = _("Tâches de campagne")
        ordering = ["weekday", "label"]

    def __str__(self) -> str:
        return self.label


class ChorePreference(models.Model):
    """Par membre et par campagne : jours de présence et tâches refusées.

    ``days`` : jours disponibles séparés par des virgules (« 1,4,5 »), vide = tous.
    ``refused`` : clés des tâches refusées (``cle_tache`` du libellé), séparées par des
    virgules. Le refus vaut pour toute la semaine : « Passer le balai » est refusé le lundi
    comme le jeudi, et pendant le grand ménage. L'attribution ne passe jamais une tâche
    refusée à celui qui la refuse.
    """

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="preferences")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                               related_name="chore_preferences")
    days = models.CharField(_("jours disponibles"), max_length=20, blank=True)
    refused = models.TextField(_("tâches refusées"), blank=True)

    class Meta:
        verbose_name = _("Préférence de ménage")
        verbose_name_plural = _("Préférences de ménage")
        unique_together = [("campaign", "member")]

    def __str__(self) -> str:
        return "%s — %s" % (self.member, self.campaign)

    @property
    def days_list(self) -> list[int]:
        return [int(x) for x in self.days.split(",") if x.strip().isdigit()]

    @property
    def refused_keys(self) -> list[str]:
        return [x for x in self.refused.split(",") if x]


class Assignment(models.Model):
    """Une tâche attribuée à un membre pour une semaine donnée."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="assignments")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chore_assignments")
    week = models.CharField(_("semaine"), max_length=2, choices=WEEKS, default="Q1")
    weekday = models.PositiveSmallIntegerField(_("jour"), choices=DAYS, default=1)
    zone = models.CharField(_("lieu"), max_length=120, default="Local MDL")
    task = models.CharField(_("tâche"), max_length=160)
    task_def = models.ForeignKey(Task, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="assignments", verbose_name=_("tâche de campagne"))
    status = models.CharField(_("état"), max_length=10, choices=STATUSES, default="todo", db_index=True)
    grand_menage = models.BooleanField(_("grand ménage"), default=False)
    done_at = models.DateTimeField(_("fait le"), null=True, blank=True)
    proof = models.FileField(_("photo de preuve"), upload_to="menage/%Y/%m/", blank=True,
                             validators=[FileExtensionValidator(["jpg", "jpeg", "png", "webp", "gif"])])
    note = models.CharField(_("note"), max_length=240, blank=True)
    validated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    validated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Tâche de ménage")
        verbose_name_plural = _("Tâches de ménage")
        ordering = ["weekday", "member__last_name"]

    def __str__(self) -> str:
        return "%s — %s (%s)" % (self.member, self.task, self.get_status_display())

    @property
    def periode_label(self) -> str:
        """« lundi » ou « grand ménage — samedi 14/12/2026, 14:00–17:00 »."""
        if self.grand_menage and self.campaign.grand_menage_label:
            return "grand ménage — %s" % self.campaign.grand_menage_label
        return str(self.get_weekday_display())

    @property
    def is_late(self) -> bool:
        """En retard quand le jour du grand ménage (ou la fin de la semaine) est passé."""
        limite = self.campaign.end_date
        if self.grand_menage and self.campaign.grand_menage_date:
            limite = self.campaign.grand_menage_date
        return self.status in ("todo", "redo") and timezone.localdate() > limite


class Response(models.Model):
    """Réponse d'un membre à une campagne (accepte ou décline)."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="responses")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chore_responses")
    choice = models.CharField(_("réponse"), max_length=8, choices=CHOICES, default="accept")
    note = models.CharField(_("note"), max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Réponse de ménage")
        verbose_name_plural = _("Réponses de ménage")
        unique_together = [("campaign", "member")]

    def __str__(self) -> str:
        return "%s — %s" % (self.member, self.get_choice_display())
