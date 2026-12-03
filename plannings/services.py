"""Logique du planning : statistiques, publication, clôture, rappels."""
from __future__ import annotations

from datetime import time
from typing import Any

from django.db import transaction
from django.utils import timezone

from audit import services as audit
from notifications import services as notifications


def generate_slots(campaign, *, weekdays, start, end, pas, capacity, label, pause=None, soir=None,
                   boarders_only=False, mode="completer", dry_run=False, confirm_loss=False) -> dict:
    """Génère des créneaux par pas fixes, sans doublons ni dépassement de plage."""
    from plannings.models import Availability, Slot

    if mode not in ("completer", "remplacer"):
        raise ValueError("Mode de génération inconnu.")
    if pas <= 0 or not 1 <= capacity <= 6:
        raise ValueError("La durée et la capacité du créneau sont invalides.")

    selected_days = sorted({int(day) for day in weekdays}, key=lambda day: (day - 1) % 7)
    ranges = [(start, end, label, False)]
    if soir:
        ranges.append((soir[0], soir[1], "Ouverture du foyer", bool(boarders_only)))

    if mode == "remplacer":
        answer_count = Availability.objects.filter(campaign=campaign).count()
        if answer_count and not confirm_loss and not dry_run:
            raise ValueError("%s réponse(s) seront perdues : confirmation explicite requise." % answer_count)
    existing = {
        (slot.weekday, slot.start_time)
        for slot in Slot.objects.filter(campaign=campaign)
    } if mode == "completer" else set()
    next_order = (Slot.objects.filter(campaign=campaign).order_by("-order")
                  .values_list("order", flat=True).first() or 0) if mode == "completer" else 0
    creates, ignores, holes = [], [], []

    def minutes(value):
        return value.hour * 60 + value.minute

    def as_time(value):
        return time(value // 60, value % 60)

    pause_start, pause_end = (pause or (None, None))
    for weekday in selected_days:
        for range_start, range_end, range_label, evening_boarders in ranges:
            cursor, finish = minutes(range_start), minutes(range_end)
            if finish <= cursor:
                raise ValueError("La fin de la plage doit suivre son début.")
            while cursor + pas <= finish:
                slot_start, slot_end = as_time(cursor), as_time(cursor + pas)
                if pause_start and pause_end and cursor < minutes(pause_end) and cursor + pas > minutes(pause_start):
                    ignores.append({"weekday": weekday, "start": slot_start, "end": slot_end,
                                    "reason": "pause"})
                elif mode == "completer" and (weekday, slot_start) in existing:
                    ignores.append({"weekday": weekday, "start": slot_start, "end": slot_end,
                                    "reason": "déjà en place"})
                else:
                    slot = Slot(campaign=campaign, weekday=weekday, start_time=slot_start,
                                end_time=slot_end, capacity=capacity, label=range_label,
                                boarders_only=evening_boarders, order=next_order + 10 * (len(creates) + 1))
                    creates.append(slot)
                cursor += pas
            residual = finish - cursor
            if residual:
                holes.append({"weekday": weekday, "minutes": residual, "label": range_label})

    if not dry_run:
        with transaction.atomic():
            if mode == "remplacer":
                Slot.objects.filter(campaign=campaign).delete()
            saved = []
            for slot in creates:
                slot.save()
                saved.append(slot)
            creates = saved
    return {"crees": creates, "ignores": ignores, "trous": holes, "total": len(creates)}


def campaign_stats(campaign) -> dict[str, Any]:
    """Taux de réponse, créneaux découverts, répartition par jour."""
    from accounts.models import User
    from plannings.models import Availability, Slot

    slots = list(Slot.objects.filter(campaign=campaign))
    members = User.objects.filter(status="active")
    expected = len(slots) * members.count()
    answers = Availability.objects.filter(campaign=campaign).select_related("slot")
    answered_members = {item.member_id for item in answers}
    answered = answers.filter(choice__in=("yes", "maybe")).count()
    missing = max(expected - answered, 0)
    coverage = {}
    gaps = 0
    for slot in slots:
        managers = len([item for item in answers if item.slot_id == slot.pk and item.choice == "yes"])
        coverage[slot.pk] = {"slot": slot, "managers": managers, "capacity": slot.capacity,
                             "covered": managers >= slot.capacity,
                             "candidates": len([item for item in answers if item.slot_id == slot.pk])}
        if managers < slot.capacity:
            gaps += 1
    return {
        "slots": len(slots), "members": members.count(), "expected": expected, "answered": answered,
        "missing": missing, "answered_members": len(answered_members),
        "reponse_pct": int(round(answered * 100 / expected)) if expected else 0,
        "gaps": gaps, "coverage": coverage,
    }


def by_day(campaign) -> list[dict[str, Any]]:
    """Grille lisible : un bloc par jour de la semaine avec les créneaux et les gérants."""
    from plannings.models import Availability, Slot

    stats = campaign_stats(campaign)
    answers = {item.pk: [] for item in Slot.objects.filter(campaign=campaign)}
    for item in Availability.objects.filter(campaign=campaign).select_related("member", "slot"):
        answers.setdefault(item.slot_id, []).append(item)
    days = []
    for slot in Slot.objects.filter(campaign=campaign).order_by("weekday", "start_time"):
        rows = answers.get(slot.pk, [])
        days.append({"slot": slot, "weekday": slot.weekday, "label": slot.get_weekday_display(),
                     "yes": [item for item in rows if item.choice == "yes"],
                     "maybe": [item for item in rows if item.choice == "maybe"],
                     "no": [item for item in rows if item.choice == "no"],
                     "covered": stats["coverage"].get(slot.pk, {}).get("covered", False)})
    return days


def publish(campaign, actor) -> None:
    """Publie la campagne et notifie les membres."""
    from accounts.models import User

    if campaign.published:
        return
    campaign.published = True
    campaign.save(update_fields=["published"])
    members = list(User.objects.filter(status="active").exclude(pk=getattr(actor, "pk", None)))
    notifications.notify_many(members, "planning_published", "Planning de la salle",
                              "Indiquez vos disponibilités pour %s avant le %s." % (
                                  campaign.label, campaign.end_date.strftime("%d/%m/%Y")),
                              url="/planning/%d/" % campaign.pk, channels={"inapp", "push"})
    audit.log(actor, "planning.published", "planning_salle", campaign, "Campagne publiée : %s" % campaign)


def close_campaign(campaign, actor) -> None:
    campaign.closed = True
    campaign.save(update_fields=["closed"])
    audit.log(actor, "planning.campaign_closed", "planning_salle", campaign, "Campagne clôturée : %s" % campaign)


def send_reminder(campaign, actor=None) -> int:
    """Rappel unique aux membres qui n'ont pas répondu."""
    from accounts.models import User
    from plannings.models import Availability

    answered = set(Availability.objects.filter(campaign=campaign).values_list("member_id", flat=True))
    pending = list(User.objects.filter(status="active").exclude(pk__in=answered))
    if not pending:
        return 0
    notifications.notify_many(pending, "campaign_deadline", "Planning : il manque votre réponse",
                              "Merci d'indiquer vos disponibilités pour %s avant le %s." % (
                                  campaign.label, campaign.end_date.strftime("%d/%m/%Y")),
                              url="/planning/%d/" % campaign.pk)
    campaign.reminder_sent_at = timezone.now()
    campaign.save(update_fields=["reminder_sent_at"])
    audit.log(actor, "planning.reminder_sent", "planning_salle", campaign,
              "Rappel envoyé à %s membre(s)" % len(pending))
    return len(pending)


def close_expired_campaigns(today=None) -> int:
    """Le cron clôture les campagnes dont la date de réponse est passée."""
    from plannings.models import Campaign

    today = today or timezone.localdate()
    expired = Campaign.objects.filter(published=True, closed=False, end_date__lt=today)
    count = expired.count()
    with transaction.atomic():
        expired.update(closed=True)
    return count


def save_availability(member, campaign, slot, choice: str, note: str = ""):
    """Enregistre (ou met à jour) la réponse d'un membre."""
    from plannings.models import Availability

    if not campaign.is_open:
        raise ValueError("La campagne n'accepte plus de réponse.")
    if slot.boarders_only and not member.is_boarder:
        raise ValueError("Ce créneau est réservé aux internes.")
    item, created = Availability.objects.update_or_create(
        campaign=campaign, member=member, slot=slot, defaults={"choice": choice, "note": note[:240]})
    audit.log(member, "planning.availability_saved", "planning_salle", item,
              "Disponibilité %s sur %s" % (item.get_choice_display(), slot))
    return item
