"""Logique du planning : statistiques, publication, clôture, rappels."""
from __future__ import annotations

from datetime import time
from typing import Any

from django.db import transaction
from django.utils import timezone

from audit import services as audit
from notifications import services as notifications


def may_answer(member, slot) -> bool:
    """Seuls les internes ont accès à la plage du soir."""
    return bool(member.is_boarder) or not slot.reserved_for_boarders


def generate_slots(campaign, *, weekdays, start, end, pas, capacity, label, pause=None, soir=None,
                   mode="completer", dry_run=False, confirm_loss=False) -> dict:
    """Génère des créneaux par pas fixes, sans doublons ni dépassement de plage."""
    from plannings.models import Availability, Slot

    if mode not in ("completer", "remplacer"):
        raise ValueError("Mode de génération inconnu.")
    if pas <= 0 or not 1 <= capacity <= 6:
        raise ValueError("La durée et la capacité du créneau sont invalides.")

    selected_days = sorted({int(day) for day in weekdays}, key=lambda day: (day - 1) % 7)
    ranges = [(start, end, label, False)]
    if soir:
        # La plage du soir est toujours réservée aux internes.
        ranges.append((soir[0], soir[1], "Ouverture du foyer", True))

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


def pending_members(campaign) -> list:
    """Membres actifs qui n'ont pas encore répondu à la campagne (les noms, pas un compte)."""
    from accounts.models import User
    from plannings.models import Availability

    answered = Availability.objects.filter(campaign=campaign).values_list("member_id", flat=True)
    return list(User.objects.filter(status="active").exclude(pk__in=answered)
                .order_by("last_name", "first_name"))


def campaign_stats(campaign) -> dict[str, Any]:
    """Taux de réponse (membres ayant répondu), créneaux découverts, répartition par créneau."""
    from accounts.models import User
    from plannings.models import Availability, Slot

    slots = list(Slot.objects.filter(campaign=campaign))
    members = User.objects.filter(status="active")
    member_count = members.count()
    boarder_count = members.filter(is_boarder=True).count()
    answers = list(Availability.objects.filter(campaign=campaign).select_related("member"))
    answered_members = {item.member_id for item in answers if item.member.status == "active"}
    pending = pending_members(campaign)
    per_slot: dict[int, list] = {}
    for item in answers:
        per_slot.setdefault(item.slot_id, []).append(item)
    expected = answered = available = 0
    coverage = {}
    gaps = 0
    for slot in slots:
        rows = per_slot.get(slot.pk, [])
        restricted = slot.reserved_for_boarders
        if restricted:
            # Une réponse ne compte que si le membre a toujours accès au créneau (plage du soir).
            rows = [item for item in rows if item.member.is_boarder]
        expected += boarder_count if restricted else member_count
        answered += len(rows)
        managers = sum(1 for item in rows if item.available)
        available += managers
        coverage[slot.pk] = {"slot": slot, "managers": managers, "capacity": slot.capacity,
                             "covered": managers >= slot.capacity, "candidates": len(rows)}
        if managers < slot.capacity:
            gaps += 1
    return {
        "slots": len(slots), "members": member_count, "boarders": boarder_count,
        "expected": expected, "answered": answered, "available": available,
        "missing": max(expected - answered, 0),
        "answered_members": len(answered_members),
        "pending_members": len(pending),
        "pending": pending,
        "reponse_pct": min(100, int(round(len(answered_members) * 100 / member_count))) if member_count else 0,
        "gaps": gaps, "coverage": coverage,
    }


def by_day(campaign) -> list[dict[str, Any]]:
    """Grille lisible : un bloc par créneau, du lundi au dimanche, avec les membres disponibles."""
    from plannings.models import DAYS, Availability, Slot

    stats = campaign_stats(campaign)
    answers: dict[int, list] = {}
    for item in Availability.objects.filter(campaign=campaign).select_related("member"):
        answers.setdefault(item.slot_id, []).append(item)
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    slots = sorted(Slot.objects.filter(campaign=campaign),
                   key=lambda slot: (day_order.get(slot.weekday, 7), slot.start_time))
    days = []
    for slot in slots:
        rows = answers.get(slot.pk, [])
        if slot.reserved_for_boarders:
            rows = [item for item in rows if item.member.is_boarder]
        days.append({"slot": slot, "weekday": slot.weekday, "label": slot.get_weekday_display(),
                     "available": [item for item in rows if item.available],
                     "unavailable": [item for item in rows if not item.available],
                     "restricted": slot.reserved_for_boarders,
                     "covered": stats["coverage"].get(slot.pk, {}).get("covered", False)})
    return days


def answer_grid(campaign, member) -> dict[str, Any]:
    """Tableau jour × heure des réponses d'un membre : tout est décoché par défaut.

    Une case cochée = disponible, une case décochée = indisponible. Les créneaux
    de la plage du soir sont verrouillés pour les membres qui ne sont pas internes.
    """
    from plannings.models import DAYS, Availability, Slot

    slots = list(Slot.objects.filter(campaign=campaign))
    answers = {item.slot_id: item for item in Availability.objects.filter(campaign=campaign, member=member)}
    labels = dict(DAYS)
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    days = sorted({slot.weekday for slot in slots}, key=lambda day: day_order.get(day, 7))
    rows: dict[tuple, dict] = {}
    has_locked = False
    for slot in sorted(slots, key=lambda slot: (slot.start_time, slot.end_time)):
        row = rows.setdefault((slot.start_time, slot.end_time),
                              {"start": slot.start_time, "end": slot.end_time,
                               "evening": slot.is_evening, "cells": {}})
        restricted = slot.reserved_for_boarders
        locked = restricted and not member.is_boarder
        has_locked = has_locked or locked
        answer = answers.get(slot.pk)
        row["cells"][slot.weekday] = {
            "slot": slot, "day": labels.get(slot.weekday, ""), "restricted": restricted, "locked": locked,
            "checked": bool(answer and answer.available and not locked),
        }
    grid_rows = []
    for key in sorted(rows):
        row = rows[key]
        grid_rows.append({
            "start": row["start"], "end": row["end"], "evening": row["evening"],
            "cells": [row["cells"].get(day) or {"slot": None, "day": labels.get(day, ""),
                                                "restricted": False, "locked": False, "checked": False}
                      for day in days],
        })
    answerable = [slot for slot in slots if may_answer(member, slot)]
    available = sum(1 for slot in answerable if answers.get(slot.pk) and answers[slot.pk].available)
    return {
        "days": [{"weekday": day, "label": labels.get(day, "")} for day in days],
        "rows": grid_rows,
        "note": next((item.note for item in answers.values() if item.note), ""),
        "answered": bool(answers),
        "available": available,
        "answerable": len(answerable),
        "has_evening": any(slot.reserved_for_boarders for slot in slots),
        "has_locked": has_locked,
    }


def publish(campaign, actor) -> None:
    """Publie la campagne et notifie les membres (canaux selon la matrice : e-mail par défaut)."""
    from accounts.models import User

    if campaign.published:
        return
    campaign.published = True
    campaign.save(update_fields=["published"])
    members = list(User.objects.filter(status="active").exclude(pk=getattr(actor, "pk", None)))
    notifications.notify_many(members, "planning_published", "Planning de la salle",
                              "Indiquez vos disponibilités pour %s avant le %s." % (
                                  campaign.label, campaign.end_date.strftime("%d/%m/%Y")),
                              url="/planning/%d/" % campaign.pk)
    audit.log(actor, "planning.published", "planning_salle", campaign, "Campagne publiée : %s" % campaign)


def close_campaign(campaign, actor) -> None:
    campaign.closed = True
    campaign.save(update_fields=["closed"])
    audit.log(actor, "planning.campaign_closed", "planning_salle", campaign, "Campagne clôturée : %s" % campaign)


def send_reminder(campaign, actor=None) -> dict[str, int]:
    """Relance les membres qui n'ont pas répondu : notification, e-mail et push selon la matrice.

    Renvoie ce qui est réellement parti (voir ``notifications.notify_report``) : l'écran
    de l'administrateur peut ainsi signaler une relance qui n'a envoyé aucun e-mail.
    """
    pending = pending_members(campaign)
    if not pending:
        return notifications.empty_report()
    report = notifications.notify_report(
        pending, "planning_reminder", "Planning « %s » : il manque votre réponse" % notifications.short_label(
            campaign.label),
        "Merci d'indiquer vos disponibilités pour %s avant le %s." % (
            campaign.label, campaign.end_date.strftime("%d/%m/%Y")),
        url="/planning/%d/" % campaign.pk)
    campaign.reminder_sent_at = timezone.now()
    campaign.save(update_fields=["reminder_sent_at"])
    audit.log(actor, "planning.reminder_sent", "planning_salle", campaign,
              "Relance envoyée à %s membre(s) (%s e-mail(s))" % (report["membres"], report["email"]))
    return report


def postpone_deadline(campaign, new_date, actor=None, notify_pending: bool = True,
                      reopen: bool = False) -> dict[str, Any]:
    """Décale la date butoir (clôture des réponses) d'une campagne de planning.

    Une campagne clôturée n'est rouverte que si l'administration le demande
    explicitement : sinon les membres ne pourraient pas profiter du délai.
    """
    today = timezone.localdate()
    if new_date < campaign.start_date:
        raise ValueError("La date butoir ne peut pas précéder l'ouverture des réponses.")
    if new_date < today:
        raise ValueError("La nouvelle date butoir ne peut pas être dans le passé.")
    previous = campaign.end_date
    if new_date == previous and not campaign.closed:
        raise ValueError("La date butoir est déjà au %s." % previous.strftime("%d/%m/%Y"))
    campaign.end_date = new_date
    fields = ["end_date"]
    reopened = False
    if campaign.closed and reopen:
        campaign.closed = False
        fields.append("closed")
        reopened = True
    campaign.save(update_fields=fields)
    pending = pending_members(campaign) if (notify_pending and campaign.published) else []
    if pending:
        notifications.notify_many(pending, "campaign_deadline", "Planning : date butoir décalée",
                                   "Vous avez jusqu'au %s pour indiquer vos disponibilités pour %s." % (
                                       new_date.strftime("%d/%m/%Y"), campaign.label),
                                   url="/planning/%d/" % campaign.pk)
    audit.log(actor, "planning.deadline_postponed", "planning_salle", campaign,
              "Date butoir : %s → %s%s" % (previous.strftime("%d/%m/%Y"), new_date.strftime("%d/%m/%Y"),
                                           " (campagne rouverte)" if reopened else ""),
              previous={"date_butoir": previous.isoformat()}, current={"date_butoir": new_date.isoformat()})
    return {"previous": previous, "date": new_date, "reopened": reopened, "notified": len(pending)}


def close_expired_campaigns(today=None) -> int:
    """Le cron clôture les campagnes dont la date de réponse est passée."""
    from plannings.models import Campaign

    today = today or timezone.localdate()
    expired = Campaign.objects.filter(published=True, closed=False, end_date__lt=today)
    count = expired.count()
    with transaction.atomic():
        expired.update(closed=True)
    return count


def save_availability(member, campaign, slot, available: bool, note: str = ""):
    """Enregistre (ou met à jour) la réponse d'un membre sur un créneau."""
    from plannings.models import Availability

    if not campaign.is_open:
        raise ValueError("La campagne n'accepte plus de réponse.")
    if not may_answer(member, slot):
        raise ValueError("Ce créneau est réservé aux internes.")
    item, created = Availability.objects.update_or_create(
        campaign=campaign, member=member, slot=slot,
        defaults={"available": bool(available), "note": note[:240]})
    audit.log(member, "planning.availability_saved", "planning_salle", item,
              "Disponibilité %s sur %s" % ("disponible" if item.available else "indisponible", slot))
    return item


def save_grid(member, campaign, checked_ids, note: str = "") -> dict[str, int]:
    """Enregistre toute la grille d'un membre : coché = disponible, décoché = indisponible.

    Une ligne est écrite pour chaque créneau auquel le membre a accès : une case
    décochée est donc une vraie réponse « indisponible », pas une absence de réponse.
    """
    from plannings.models import Availability, Slot

    if not campaign.is_open:
        raise ValueError("La campagne n'accepte plus de réponse.")
    slots = list(Slot.objects.filter(campaign=campaign))
    allowed = [slot for slot in slots if may_answer(member, slot)]
    if any(slot.pk in checked_ids for slot in slots if not may_answer(member, slot)):
        raise ValueError("Ce créneau est réservé aux internes : votre réponse n'a pas été enregistrée.")
    note = (note or "")[:240]
    with transaction.atomic():
        # Retire les réponses devenues inaccessibles (plage du soir, membre devenu externe).
        Availability.objects.filter(campaign=campaign, member=member).exclude(
            slot_id__in=[slot.pk for slot in allowed]).delete()
        for slot in allowed:
            Availability.objects.update_or_create(
                campaign=campaign, member=member, slot=slot,
                defaults={"available": slot.pk in checked_ids, "note": note})
    available = sum(1 for slot in allowed if slot.pk in checked_ids)
    audit.log(member, "planning.availability_saved", "planning_salle", campaign,
              "Grille enregistrée : %d disponible(s) sur %d créneau(x)" % (available, len(allowed)))
    return {"available": available, "total": len(allowed)}
