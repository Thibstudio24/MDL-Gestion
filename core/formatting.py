"""Formatage tolérant des valeurs date/heure provenant des modèles."""
from __future__ import annotations

from datetime import date, datetime, time


def format_temporal(value: str | date | datetime | time, format_string: str) -> str:
    """Formate une date/heure ou renvoie sa valeur textuelle si elle est invalide."""
    if isinstance(value, str):
        for parser in (datetime.fromisoformat, date.fromisoformat, time.fromisoformat):
            try:
                value = parser(value)
                break
            except ValueError:
                continue
        else:
            return value
    return value.strftime(format_string)
