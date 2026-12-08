"""Pompe de fond : garde le contact avec la centrale sans dépendre du cron.

Un thread démon, démarré par ``core.apps.CoreConfig.ready``, vérifie toutes les
``HUB_PUMP_SECONDS`` si le contact est dû — au plus une fois par heure, et un seul
processus web à la fois (voir ``core.services.hub_ping_si_echu``) — puis l'établit.
Le cron ``mdl_cron`` et le bouton « Tester le contact » restent des déclencheurs
de plus. Désactivable : ``hub.pump = false`` dans instance.json ou ``MDL_HUB_PUMP=0``
(le cron reste alors le seul contact automatique).
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger("mdl")

_demarree = False


def demarrer() -> None:
    global _demarree
    if _demarree:
        return
    _demarree = True
    threading.Thread(target=_boucle, name="mdl-hub-pump", daemon=True).start()
    logger.info("pompe de la centrale démarrée")


def _boucle() -> None:
    import time

    from django.conf import settings
    from django.db import close_old_connections

    from core.services import hub_ping_si_echu

    while True:
        intervalle = max(60, int(getattr(settings, "HUB_PUMP_SECONDS", 600)))
        time.sleep(intervalle)
        try:
            hub_ping_si_echu()
        except Exception:  # noqa: BLE001 - la pompe ne doit jamais mourir
            logger.debug("pompe de la centrale : passe en échec", exc_info=True)
        finally:
            close_old_connections()
