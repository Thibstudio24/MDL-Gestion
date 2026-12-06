"""Web Push réel (pywebpush + VAPID). Échec → repli badge in-app + e-mail.

Un appareil n'est désactivé que sur un refus définitif du service de push
(abonnement révoqué, clé VAPID refusée) ou après ``MAX_FAILURES`` pannes
temporaires. Dans les deux cas il est réactivé tout seul à la prochaine
ouverture de l'application : le navigateur renvoie son abonnement courant
(``notifications.views.subscribe_device``), qui remet ``disabled`` à faux.
"""
from __future__ import annotations

import json

from django.conf import settings
from django.utils import timezone

from core.models import Setting

MAX_FAILURES = 10
TTL_SECONDS = 24 * 3600
PUSH_TIMEOUT = 10
# Réponses définitives du service de push : l'abonnement est mort, il faut se réabonner.
GONE_STATUSES = (404, 410)
REJECTED_STATUSES = (400, 401, 403)


def vapid_keys() -> tuple[str, str, str]:
    public = str(getattr(settings, "VAPID_PUBLIC_KEY", "") or Setting.value("push", "public_key", "") or "")
    private = str(getattr(settings, "VAPID_PRIVATE_KEY", "") or Setting.value("push", "private_key", "") or "")
    claims = str(getattr(settings, "VAPID_CLAIMS_EMAIL", "") or Setting.value("push", "claims_email", "") or "")
    return public, private, claims


def public_key() -> str:
    return vapid_keys()[0]


def _status_code(exc) -> int | None:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_label(exc, status: int | None) -> str:
    text = str(exc).strip().replace("\n", " ")
    if status:
        return ("HTTP %s — %s" % (status, text))[:200]
    return ("%s — %s" % (type(exc).__name__, text))[:200]


def _record_failure(device, exc) -> None:
    """Enregistre l'échec et désactive l'appareil s'il est définitif (ou trop de pannes)."""
    status = _status_code(exc)
    device.last_error = _error_label(exc, status)
    if status in GONE_STATUSES or status in REJECTED_STATUSES:
        device.disabled = True
    else:
        # Panne temporaire (réseau, 429, 5xx) : on compte, sans désactiver trop vite.
        device.failures = (device.failures or 0) + 1
        if device.failures >= MAX_FAILURES:
            device.disabled = True
    device.save(update_fields=["failures", "disabled", "last_error"])


def send_push(user, title: str, body: str = "", url: str = "") -> bool:
    """Envoie la notification à tous les appareils du membre. Retourne True si au moins un envoi passe."""
    public, private, claims = vapid_keys()
    if not (public and private):
        return False
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:  # pragma: no cover
        return False
    payload = json.dumps({"title": title, "body": body, "url": url or "/", "tag": "mdl"}, ensure_ascii=False)
    sent = False
    for device in list(user.push_devices.filter(disabled=False)):
        subscription = {"endpoint": device.endpoint, "keys": device.keys or {}}
        try:
            webpush(
                subscription_info=subscription,
                data=payload,
                vapid_private_key=private,
                vapid_claims={"sub": "mailto:%s" % (claims or "mdl@localhost")},
                ttl=TTL_SECONDS,
                timeout=PUSH_TIMEOUT,
            )
        except WebPushException as exc:
            _record_failure(device, exc)
        except Exception as exc:  # réseau coupé, délai dépassé… : panne temporaire
            _record_failure(device, exc)
        else:
            device.failures = 0
            device.last_success = timezone.now()
            device.last_error = ""
            device.save(update_fields=["failures", "last_success", "last_error"])
            sent = True
    return sent


def subscribe(user, subscription: dict, label: str = "", user_agent: str = ""):
    """Abonnement idempotent : le même endpoint ne crée pas de doublon.

    Un appareil qui avait été désactivé (abonnement expiré, clé VAPID changée)
    est réactivé ici : le navigateur vient de renvoyer un abonnement valide.
    """
    from notifications.models import PushDevice

    endpoint = (subscription or {}).get("endpoint", "")
    if not endpoint:
        return None
    keys = (subscription or {}).get("keys", {}) or {}
    device, _created = PushDevice.objects.update_or_create(
        endpoint=endpoint[:500],
        defaults={"user": user, "keys": keys, "ua": (user_agent or "")[:240], "label": label[:80],
                  "disabled": False, "failures": 0, "last_error": ""},
    )
    return device


def unsubscribe(user, endpoint: str) -> int:
    from notifications.models import PushDevice

    return PushDevice.objects.filter(user=user, endpoint=endpoint).delete()[0]


def device_state(user, endpoint: str) -> dict:
    """État d'un abonnement pour le navigateur : connu du serveur ? encore actif ?"""
    from notifications.models import PushDevice

    device = PushDevice.objects.filter(user=user, endpoint=(endpoint or "")[:500]).first()
    return {"known": device is not None, "disabled": bool(device and device.disabled)}


def device_count(user=None) -> int:
    from notifications.models import PushDevice

    queryset = PushDevice.objects.filter(disabled=False)
    return queryset.filter(user=user).count() if user is not None else queryset.count()
