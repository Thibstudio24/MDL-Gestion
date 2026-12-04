"""Export PDF du planning de la salle (reportlab, aucune dépendance système).

Deux pages A4 paysage :

1. **Tableau du planning** — ce qu'on imprime et qu'on affiche sur la porte du
   foyer : les jours en colonnes, les créneaux en lignes, et dans chaque case les
   membres disponibles. La couleur de la case donne l'état du créneau : vert quand
   tous les gérants requis sont là, jaune quand il y a au moins un gérant mais pas
   tous (créneau qui en demande au moins deux), rouge quand il n'y a personne.
2. **Synthèse par membre** — qui a répondu quoi, pour préparer les relances.

Mêmes couleurs et mêmes marges que les autres exports PDF de l'application ;
dates en ``d/m/Y`` et heures en ``H:M``, comme partout ailleurs.
"""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.export import brand_lines
from plannings import services

HEADER_BG = colors.HexColor("#33556E")
ZEBRA = colors.HexColor("#F4F6F8")
GRID = colors.HexColor("#D3DBE3")
MUTED = colors.HexColor("#5A6570")
INK = colors.HexColor("#1D2732")
EMPTY_BG = colors.HexColor("#F4F6F8")

#: Fond et encre d'une case selon son état : complet, incomplet, personne.
STATE_BG = {
    "vert": colors.HexColor("#DCEFE4"),
    "jaune": colors.HexColor("#FFF1C2"),
    "rouge": colors.HexColor("#F9DAD7"),
}
STATE_INK = {
    "vert": colors.HexColor("#1E4D38"),
    "jaune": colors.HexColor("#6B4E00"),
    "rouge": colors.HexColor("#7D2626"),
}
STATE_LABELS = {"vert": "Complet", "jaune": "Incomplet", "rouge": "Personne"}
STATE_HELP = {
    "vert": "tous les gérants requis sont là",
    "jaune": "au moins un gérant, mais pas tous",
    "rouge": "personne n'est disponible",
}

#: Largeurs en points ; A4 paysage (841,89 pt) moins 30 mm de marges ≈ 757 pt.
CONTENT_WIDTH = landscape(A4)[0] - 30 * mm
HOUR_WIDTH = 78
DAY_WIDTH_MAX = 200
MEMBER_WIDTHS = [230, 90, 90, 297]

MEMBER_HEADERS = ["Membre", "Disponibles", "Indisponibles", "Créneaux concernés"]

#: Au-delà, la case ne liste plus les noms un par un : la ligne ne tiendrait plus sur la page.
MAX_NAMES = 12


def cell_state(managers: int, capacity: int) -> str:
    """État d'une case : ``rouge`` si personne, ``vert`` si le créneau est complet, ``jaune`` sinon.

    Le jaune ne concerne donc que les créneaux qui demandent au moins deux gérants
    et qui n'en ont qu'une partie : un créneau à un seul gérant est vert dès qu'il y
    a quelqu'un.
    """
    if managers <= 0:
        return "rouge"
    if managers >= capacity:
        return "vert"
    return "jaune"


def planning_table(campaign) -> dict:
    """Données du tableau : jours en colonnes (lundi → dimanche), créneaux en lignes (heure).

    Une case (``None`` quand il n'y a pas de créneau ce jour-là) porte les membres
    disponibles, le nombre de gérants requis et son état (``cell_state``).
    """
    from plannings.models import DAYS, Availability, Slot

    labels = dict(DAYS)
    day_order = {day: index for index, (day, _label) in enumerate(DAYS)}
    answers: dict[int, list] = {}
    for item in Availability.objects.filter(campaign=campaign).select_related("member"):
        answers.setdefault(item.slot_id, []).append(item)

    slots = list(Slot.objects.filter(campaign=campaign))
    days = sorted({slot.weekday for slot in slots}, key=lambda day: day_order.get(day, 7))
    rows: dict[tuple, dict] = {}
    for slot in slots:
        row = rows.setdefault((slot.start_time, slot.end_time),
                              {"start": slot.start_time, "end": slot.end_time, "evening": False, "cells": {}})
        candidates = answers.get(slot.pk, [])
        if slot.reserved_for_boarders:
            # Une réponse ne compte que si le membre a toujours accès au créneau (plage du soir).
            candidates = [item for item in candidates if item.member.is_boarder]
        members = sorted((item.member for item in candidates if item.available),
                         key=lambda member: ((member.last_name or "").lower(), (member.first_name or "").lower()))
        row["evening"] = row["evening"] or slot.reserved_for_boarders
        row["cells"][slot.weekday] = {"slot": slot, "members": members, "capacity": slot.capacity,
                                      "state": cell_state(len(members), slot.capacity)}
    return {
        "days": [{"weekday": day, "label": labels.get(day, "")} for day in days],
        "rows": [{"start": row["start"], "end": row["end"], "evening": row["evening"],
                  "cells": [row["cells"].get(day) for day in days]}
                 for _key, row in sorted(rows.items())],
    }


def _styles() -> dict:
    base = getSampleStyleSheet()["Normal"]
    return {
        "hour": ParagraphStyle("hour", parent=base, fontName="Helvetica-Bold", fontSize=8.5, leading=10,
                               textColor=INK),
        "count": {state: ParagraphStyle("count-" + state, parent=base, fontSize=7, leading=8.5,
                                        textColor=STATE_INK[state]) for state in STATE_BG},
        "names": ParagraphStyle("names", parent=base, fontSize=7.5, leading=9, textColor=INK),
        "legend": ParagraphStyle("legend", parent=base, fontSize=7.5, leading=9, textColor=INK),
    }


def _hour_flow(row: dict, styles: dict) -> Paragraph:
    """Première colonne : l'horaire, avec la mention « soir · internes » si le créneau est réservé."""
    text = "%s – %s" % (row["start"].strftime("%H:%M"), row["end"].strftime("%H:%M"))
    if row["evening"]:
        text += "<br/><font size='6.5' color='#5A6570'>soir · internes</font>"
    return Paragraph(text, styles["hour"])


def _cell_flow(cell: dict | None, styles: dict) -> list | str:
    """Une case : « disponibles/requis » (avec l'intitulé), puis les noms des membres."""
    if cell is None:
        return ""  # pas de créneau ce jour-là : case neutre, sans texte
    head = "<b>%d/%d</b>" % (len(cell["members"]), cell["capacity"])
    if cell["slot"].label:
        head += " · <i>%s</i>" % escape(cell["slot"].label)
    names = [escape(member.get_full_name() or member.email) for member in cell["members"]]
    if len(names) > MAX_NAMES:
        names = names[:MAX_NAMES] + ["+ %d autre(s)" % (len(names) - MAX_NAMES)]
    body = "<br/>".join(names) if names else "—"
    return [Paragraph(head, styles["count"][cell["state"]]), Paragraph(body, styles["names"])]


def _planning_style(data: dict) -> list:
    """Commandes de style du tableau : en-tête, quadrillage et couleur de fond de chaque case."""
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8.5),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, GRID),
        ("BOX", (0, 0), (-1, -1), 0.6, GRID),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("BACKGROUND", (0, 1), (0, -1), colors.white),
    ]
    for row_index, row in enumerate(data["rows"], start=1):
        for col_index, cell in enumerate(row["cells"], start=1):
            style.append(("BACKGROUND", (col_index, row_index), (col_index, row_index),
                          STATE_BG[cell["state"]] if cell else EMPTY_BG))
    return style


def _planning_section(campaign) -> Table:
    """Page 1 : le tableau jours × créneaux, chaque case colorée selon sa couverture."""
    data = planning_table(campaign)
    styles = _styles()
    if not data["rows"]:
        vide = Table([[Paragraph("Aucun créneau dans cette campagne", styles["names"])]],
                     colWidths=[HOUR_WIDTH * 3], hAlign="CENTER")
        vide.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, GRID),
                                  ("TOPPADDING", (0, 0), (-1, -1), 8),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
        return vide
    rows = [["Horaire"] + [day["label"].capitalize() for day in data["days"]]]
    for row in data["rows"]:
        rows.append([_hour_flow(row, styles)] + [_cell_flow(cell, styles) for cell in row["cells"]])
    day_width = min(DAY_WIDTH_MAX, (CONTENT_WIDTH - HOUR_WIDTH) / max(len(data["days"]), 1))
    table = Table(rows, colWidths=[HOUR_WIDTH] + [day_width] * len(data["days"]), repeatRows=1, hAlign="CENTER")
    table.setStyle(TableStyle(_planning_style(data)))
    return table


def _legend() -> Table:
    """Légende : un carré de la couleur de chaque état, avec son explication."""
    styles = _styles()
    cells, widths, style = [], [], [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    for index, state in enumerate(("vert", "jaune", "rouge")):
        swatch = 2 * index
        cells += ["", Paragraph("<b>%s</b> — %s" % (STATE_LABELS[state], STATE_HELP[state]), styles["legend"])]
        widths += [9, 205]
        style += [("BACKGROUND", (swatch, 0), (swatch, 0), STATE_BG[state]),
                  ("BOX", (swatch, 0), (swatch, 0), 0.5, GRID)]
    table = Table([cells], colWidths=widths, hAlign="LEFT")
    table.setStyle(TableStyle(style))
    return table


def _table_style() -> list:
    return [
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ZEBRA]),
        ("GRID", (0, 0), (-1, -1), 0.25, GRID),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]


def _member_section(campaign) -> list:
    """Page 2 : qui a répondu quoi, et sur quels créneaux."""
    from plannings.models import Availability, Slot

    restricted = {slot.pk for slot in Slot.objects.filter(campaign=campaign) if slot.reserved_for_boarders}
    answers = (Availability.objects.filter(campaign=campaign)
               .select_related("member", "slot").order_by("member__last_name", "member__first_name"))
    per_member: dict[int, dict] = {}
    for item in answers:
        if item.slot_id in restricted and not item.member.is_boarder:
            continue
        bucket = per_member.setdefault(item.member_id, {
            "member": item.member, "available": 0, "unavailable": 0, "slots": []})
        bucket["available" if item.available else "unavailable"] += 1
        if item.available:
            bucket["slots"].append(str(item.slot))
    rows = [MEMBER_HEADERS]
    for bucket in per_member.values():
        rows.append([
            bucket["member"].get_full_name() or bucket["member"].email,
            str(bucket["available"]),
            str(bucket["unavailable"]),
            "; ".join(bucket["slots"]) or "—",
        ])
    if len(rows) == 1:
        rows.append(["Aucune réponse enregistrée", "—", "—", "—"])
    return rows


def campaign_pdf(campaign) -> HttpResponse:
    """Le PDF complet d'une campagne : tableau à afficher puis synthèse par membre."""
    buffer = io.BytesIO()
    nom, full = brand_lines()
    stats = services.campaign_stats(campaign)
    generated = timezone.localtime().strftime("%d/%m/%Y %H:%M")
    page_width, page_height = landscape(A4)

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        # En paysage, la hauteur de page est A4[0] : avec A4[1] l'en-tête tombait hors de la page.
        canvas.drawString(15 * mm, page_height - 10 * mm, full)
        canvas.drawRightString(page_width - 15 * mm, page_height - 10 * mm,
                               "Planning « %s » — généré le %s" % (campaign.label, generated))
        canvas.drawString(15 * mm, 10 * mm, nom)
        canvas.drawRightString(page_width - 15 * mm, 10 * mm, "Page %d" % doc.page)
        canvas.setStrokeColor(GRID)
        canvas.line(15 * mm, 13 * mm, page_width - 15 * mm, 13 * mm)
        canvas.restoreState()

    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=18 * mm, bottomMargin=16 * mm,
                            title="Planning %s" % campaign.label, author=nom)
    styles = getSampleStyleSheet()
    heading = ParagraphStyle("h", parent=styles["Title"], fontSize=15, spaceAfter=4)
    sub = ParagraphStyle("s", parent=styles["Normal"], fontSize=9, textColor=MUTED)

    story = [
        Paragraph("Planning de la salle — %s" % campaign.label, heading),
        Paragraph(
            "%s · réponses du %s au %s · %d %% de réponses · %d créneau(x) sans gérant"
            % (campaign.get_week_display(), campaign.start_date.strftime("%d/%m/%Y"),
               campaign.end_date.strftime("%d/%m/%Y"), stats["reponse_pct"], stats["gaps"]),
            sub,
        ),
        Spacer(1, 6),
        # La légende est au-dessus du tableau : elle reste ainsi sur la première page, même
        # quand le tableau est long et se prolonge sur la suivante.
        _legend(),
        Spacer(1, 3),
        Paragraph("Dans chaque case : gérants disponibles / gérants requis, puis les membres disponibles. "
                  "Un créneau « soir · internes » ne compte que les internes.", sub),
        Spacer(1, 8),
        _planning_section(campaign),
    ]

    story.append(PageBreak())
    story.append(Paragraph("Synthèse par membre", heading))
    story.append(Paragraph(
        "%d membre(s) ont répondu sur %d attendu(s). Utilisez cette page pour relancer "
        "nominativement les absents." % (stats["answered_members"], stats["members"]), sub))
    story.append(Spacer(1, 8))
    member_rows = _member_section(campaign)
    members = Table(member_rows, colWidths=MEMBER_WIDTHS, repeatRows=1)
    members.setStyle(TableStyle(_table_style()))
    story.append(members)

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    buffer.seek(0)
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="planning-%d.pdf"' % campaign.pk
    return response
