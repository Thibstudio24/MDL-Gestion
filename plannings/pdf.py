"""Export PDF du planning de la salle (reportlab, aucune dépendance système).

**Une seule page A4 paysage**, sans en-tête ni pied de page et avec des marges
fines : c'est la feuille qu'on imprime et qu'on affiche sur la porte du foyer.
Les jours en colonnes, les créneaux en lignes, et dans chaque case les membres
disponibles. La couleur de la case donne l'état du créneau : vert quand tous les
gérants requis sont là, jaune quand il y a au moins un gérant mais pas tous
(créneau qui en demande au moins deux), rouge quand il n'y a personne.

Pour tenir sur cette page, le tableau est resserré tant qu'il le faut : police,
interligne et marges des cases d'abord, nombre de noms par case ensuite. Si rien
n'y suffit (campagne très dense), il se prolonge sur une deuxième page plutôt que
de devenir illisible.

Mêmes couleurs que les autres exports PDF de l'application ; dates en ``d/m/Y``
et heures en ``H:M``, comme partout ailleurs.
"""
from __future__ import annotations

import io
from xml.sax.saxutils import escape

from django.http import HttpResponse
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.export import brand_lines
from plannings import services

HEADER_BG = colors.HexColor("#33556E")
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

#: Marges fines : la feuille est faite pour être affichée, pas pour être reliée.
MARGIN = 8 * mm
#: Largeurs en points ; A4 paysage (841,89 pt) moins 16 mm de marges ≈ 797 pt.
CONTENT_WIDTH = landscape(A4)[0] - 2 * MARGIN
HOUR_WIDTH = 78
DAY_WIDTH_MAX = 200

#: Au-delà, la case ne liste plus les noms un par un : la ligne ne tiendrait plus sur la page.
MAX_NAMES = 12

#: Essais successifs pour tenir sur une page : (échelle des polices, noms par case au plus).
FIT_STEPS = [
    (1.0, 12), (0.95, 12), (0.9, 12), (0.9, 8), (0.85, 8),
    (0.8, 8), (0.8, 6), (0.75, 6), (0.7, 6), (0.7, 4),
]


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


def _styles(scale: float = 1.0) -> dict:
    """Styles des cellules ; ``scale`` resserre police et interligne pour tenir sur la page."""
    base = getSampleStyleSheet()["Normal"]
    return {
        "hour": ParagraphStyle("hour", parent=base, fontName="Helvetica-Bold", fontSize=8.5 * scale,
                               leading=10 * scale, textColor=INK),
        "count": {state: ParagraphStyle("count-" + state, parent=base, fontSize=7 * scale, leading=8.5 * scale,
                                        textColor=STATE_INK[state]) for state in STATE_BG},
        "names": ParagraphStyle("names", parent=base, fontSize=7.5 * scale, leading=9 * scale, textColor=INK),
        "legend": ParagraphStyle("legend", parent=base, fontSize=7.5 * scale, leading=9 * scale, textColor=INK),
    }


def _hour_flow(row: dict, styles: dict) -> Paragraph:
    """Première colonne : l'horaire, avec la mention « soir · internes » si le créneau est réservé."""
    text = "%s – %s" % (row["start"].strftime("%H:%M"), row["end"].strftime("%H:%M"))
    if row["evening"]:
        text += "<br/><font size='6.5' color='#5A6570'>soir · internes</font>"
    return Paragraph(text, styles["hour"])


def _cell_flow(cell: dict | None, styles: dict, max_names: int = MAX_NAMES) -> list | str:
    """Une case : « disponibles/requis » (avec l'intitulé), puis les noms des membres."""
    if cell is None:
        return ""  # pas de créneau ce jour-là : case neutre, sans texte
    head = "<b>%d/%d</b>" % (len(cell["members"]), cell["capacity"])
    if cell["slot"].label:
        head += " · <i>%s</i>" % escape(cell["slot"].label)
    names = [escape(member.get_full_name() or member.email) for member in cell["members"]]
    if len(names) > max_names:
        names = names[:max_names] + ["+ %d autre(s)" % (len(names) - max_names)]
    body = "<br/>".join(names) if names else "—"
    return [Paragraph(head, styles["count"][cell["state"]]), Paragraph(body, styles["names"])]


def _planning_style(data: dict, scale: float = 1.0) -> list:
    """Commandes de style du tableau : en-tête, quadrillage et couleur de fond de chaque case."""
    padding = 4 * scale
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8.5 * scale),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, GRID),
        ("BOX", (0, 0), (-1, -1), 0.6, GRID),
        ("LEFTPADDING", (0, 0), (-1, -1), padding),
        ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
        ("BACKGROUND", (0, 1), (0, -1), colors.white),
    ]
    for row_index, row in enumerate(data["rows"], start=1):
        for col_index, cell in enumerate(row["cells"], start=1):
            style.append(("BACKGROUND", (col_index, row_index), (col_index, row_index),
                          STATE_BG[cell["state"]] if cell else EMPTY_BG))
    return style


def _planning_section(campaign, scale: float = 1.0, max_names: int = MAX_NAMES) -> Table:
    """Le tableau jours × créneaux, chaque case colorée selon sa couverture."""
    data = planning_table(campaign)
    styles = _styles(scale)
    if not data["rows"]:
        vide = Table([[Paragraph("Aucun créneau dans cette campagne", styles["names"])]],
                     colWidths=[HOUR_WIDTH * 3], hAlign="CENTER")
        vide.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, GRID),
                                  ("TOPPADDING", (0, 0), (-1, -1), 8),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
        return vide
    rows = [["Horaire"] + [day["label"].capitalize() for day in data["days"]]]
    for row in data["rows"]:
        rows.append([_hour_flow(row, styles)] + [_cell_flow(cell, styles, max_names) for cell in row["cells"]])
    day_width = min(DAY_WIDTH_MAX, (CONTENT_WIDTH - HOUR_WIDTH) / max(len(data["days"]), 1))
    table = Table(rows, colWidths=[HOUR_WIDTH] + [day_width] * len(data["days"]), repeatRows=1, hAlign="CENTER")
    table.setStyle(TableStyle(_planning_style(data, scale)))
    return table


def _legend(scale: float = 1.0) -> Table:
    """Légende : un carré de la couleur de chaque état, avec son explication."""
    styles = _styles(scale)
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


def _build(campaign, scale: float, max_names: int) -> tuple[bytes, int]:
    """Le document pour une échelle donnée, et son nombre de pages."""
    buffer = io.BytesIO()
    nom, _full = brand_lines()
    stats = services.campaign_stats(campaign)
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=MARGIN, bottomMargin=MARGIN,
                            title="Planning %s" % campaign.label, author=nom)
    styles = getSampleStyleSheet()
    heading = ParagraphStyle("h", parent=styles["Title"], fontSize=14, spaceAfter=3)
    sub = ParagraphStyle("s", parent=styles["Normal"], fontSize=8.5, leading=10.5, textColor=MUTED)

    story = [
        Paragraph("Planning de la salle — %s" % campaign.label, heading),
        Paragraph(
            "%s · réponses du %s au %s · %d %% de réponses · %d créneau(x) sans gérant"
            % (campaign.get_week_display(), campaign.start_date.strftime("%d/%m/%Y"),
               campaign.end_date.strftime("%d/%m/%Y"), stats["reponse_pct"], stats["gaps"]),
            sub,
        ),
        Spacer(1, 5),
        # La légende est au-dessus du tableau : elle reste lisible même quand le tableau est long.
        _legend(scale),
        Spacer(1, 3),
        Paragraph("Dans chaque case : gérants disponibles / gérants requis, puis les membres disponibles. "
                  "Un créneau « soir · internes » ne compte que les internes.", sub),
        Spacer(1, 6),
        _planning_section(campaign, scale, max_names),
    ]
    doc.build(story)
    return buffer.getvalue(), doc.page


def campaign_pdf(campaign) -> HttpResponse:
    """Le PDF d'une campagne : le tableau du planning, sur une seule page."""
    payload = b""
    for scale, max_names in FIT_STEPS:
        payload, pages = _build(campaign, scale, max_names)
        if pages <= 1:
            break
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="planning-%d.pdf"' % campaign.pk
    return response
