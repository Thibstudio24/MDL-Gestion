"""Middlewares : mur de connexion, en-têtes de sécurité, maintenance, contexte d'audit."""
from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render, resolve_url
from django.urls import Resolver404, resolve
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from core.models import Setting

CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src 'self' data: blob:; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "form-action 'self'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)
PERMISSIONS_POLICY = (
    "geolocation=(), camera=(), microphone=(), payment=(), usb=(), "
    "accelerometer=(), gyroscope=(), magnetometer=()"
)
# URL accessibles sans session (mur de connexion strict partout ailleurs)
PUBLIC_URLS = getattr(settings, "MDL_PUBLIC_URLS", ())


class RequireLoginMiddleware:
    """Exige une session pour toute URL non listée en public (aucun formulaire public)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if not any(path.startswith(prefix) for prefix in PUBLIC_URLS):
            user = getattr(request, "user", None)
            if user is None or not user.is_authenticated:
                if path.startswith("/api/") or request.headers.get("x-requested-with") == "fetch":
                    return HttpResponse("{}", status=401, content_type="application/json")
                return redirect("%s?next=%s" % (resolve_url(settings.LOGIN_URL), path))
            if getattr(user, "must_change_password", False) and path != "/connexion/bienvenue/":
                try:
                    match = resolve(path)
                except Resolver404:
                    match = None
                if match is None or match.url_name not in {"welcome", "logout", "theme_css", "manifest",
                                                            "service_worker", "offline"}:
                    return redirect("auth:welcome")
            # Le rôle peut imposer l'A2F : l'inscription est demandée dès la
            # première connexion. Tant que le délai court, le membre peut
            # reporter ; passé le délai, l'écran d'activation est obligatoire.
            if getattr(user, "two_factor_pending", False):
                exemptes = {"twofa_setup", "twofa", "twofa_disable", "logout", "welcome",
                            "theme_css", "manifest", "service_worker", "offline"}
                try:
                    match = resolve(path)
                except Resolver404:
                    match = None
                if match is None or match.url_name not in exemptes:
                    report = request.session.get("twofa_deferred")
                    if user.two_factor_overdue or not report:
                        return redirect("auth:twofa_setup")
            now = timezone.now()
            previous = user.last_seen
            if previous is None or (now - previous) > timedelta(minutes=5):
                user.last_seen = now
                user._meta.concrete_model.objects.filter(pk=user.pk).update(last_seen=now)
        return self.get_response(request)


class CharteGateMiddleware:
    """Acceptation obligatoire de la charte : fenêtre centrale bloquante tant qu'elle manque.

    Tant que le membre n'a pas accepté la version courante de la charte, le serveur ne
    rend aucune page du site : il affiche seulement la fenêtre d'acceptation (403) et
    refuse les requêtes de données. Seuls restent accessibles l'acceptation elle-même,
    la déconnexion, l'écran de déblocage et les fichiers nécessaires à l'affichage.
    """

    EXEMPT_NAMES = {"charte_accept", "logout", "deblocage", "theme_css", "manifest",
                    "service_worker", "offline", "health", "favicon", "robots"}
    EXEMPT_PREFIXES = ("/static/", "/theme.css", "/manifest.webmanifest", "/service-worker.js",
                       "/hors-ligne/", "/sante/", "/favicon.ico", "/robots.txt", "/deblocage/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return self.get_response(request)
        path = request.path
        if path.startswith(self.EXEMPT_PREFIXES):
            return self.get_response(request)
        try:
            match = resolve(path)
        except Resolver404:
            match = None
        if match is not None and match.url_name in self.EXEMPT_NAMES:
            return self.get_response(request)
        from accounts import services

        document = services.charte_a_accepter(user)
        if document is None:
            return self.get_response(request)
        if path.startswith("/api/") or request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"error": "charte_requise",
                                 "detail": "Acceptation de la charte obligatoire."}, status=403)
        response = render(request, "accounts/charte_gate.html",
                          services.contexte_charte(request, document, next_url=request.get_full_path()),
                          status=403)
        add_never_cache_headers(response)
        return response


class SecurityHeadersMiddleware:
    """CSP, HSTS et en-têtes durcis (pas de COOP/COEP : viewer PDF et push en ont besoin)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "same-origin"
        response["X-Content-Type-Options"] = "nosniff"
        response["Permissions-Policy"] = PERMISSIONS_POLICY
        csp = CSP if settings.DEBUG else CSP + "; upgrade-insecure-requests"
        response["Content-Security-Policy"] = csp
        response["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        if not settings.DEBUG:
            response["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response


class MaintenanceModeMiddleware:
    """Mode maintenance : message + liste des comptes exclus."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        active = settings.MAINTENANCE
        message = settings.MAINTENANCE_MESSAGE
        excluded = []
        try:
            app = Setting.data().get("app", {})
            active = active or bool(app.get("maintenance"))
            message = message or app.get("maintenance_message") or ""
            excluded = app.get("exclus_maintenance") or []
        except Exception:
            pass
        user = getattr(request, "user", None)
        is_excluded = bool(user and getattr(user, "is_authenticated", False) and (
            user.email in excluded or getattr(user, "is_administrator_flag", False)
        ))
        if active and not is_excluded and request.path not in ("/sante/", "/static/"):
            if request.path.startswith("/static/") or request.path.startswith("/theme.css"):
                return self.get_response(request)
            return render(request, "core/maintenance.html", {"message": message}, status=503)
        return self.get_response(request)


class AuditContextMiddleware:
    """Expose IP + user-agent au journal d'audit (écrit par audit.services)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.client_ip = (
            request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or request.META.get("REMOTE_ADDR", "")
        )
        request.user_agent = request.headers.get("user-agent", "")[:240]
        request.origin = "web"
        return self.get_response(request)

class BaseUrlMiddleware:
    """Déduit et mémorise l'URL de base du site pour les liens des courriels.

    Tant que ``BASE_URL`` est vide, le premier hôte concret vu en requête est
    écrit dans ``config/instance.json`` (``app.base_url``) et appliqué au
    processus : les courriels du web, de la pompe et du cron produisent alors
    des liens ``https://site/page`` sans rien configurer. Un ``app.base_url``
    ou ``MDL_BASE_URL`` posé à la main reste prioritaire (lu au démarrage).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not str(getattr(settings, "BASE_URL", "") or ""):
            self._memorise(request)
        return self.get_response(request)

    @staticmethod
    def _memorise(request):
        host = request.get_host()
        if not host or any(x in host for x in ("testserver", "localhost", "127.0.0.1")):
            return
        from config import settings as instance

        config = instance.read_instance()
        app = dict(config.get("app") or {})
        app["base_url"] = "https://%s" % host
        config["app"] = app
        try:
            instance.write_instance(config)
        except OSError:  # répertoire config non accessible : on n'insiste pas
            return
        settings.BASE_URL = app["base_url"]

class VerrouCentraleMiddleware:
    """Instance verrouillée (ordre de la centrale ou 14 jours sans contact) :
    tout le site renvoie vers l'écran de déblocage, qui reste public."""

    EXEMPTS = ("/deblocage/", "/static/", "/theme.css", "/favicon.ico", "/sante/",
               "/service-worker.js", "/manifest.webmanifest", "/robots.txt")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(self.EXEMPTS) and self._verrou():
            return redirect("/deblocage/")
        return self.get_response(request)

    @staticmethod
    def _verrou() -> bool:
        from django.core.cache import cache

        from core import centrale
        from core.models import Installation

        try:
            etat = cache.get("verrou_centrale")
            if etat is None:
                etat = centrale.etat_verrou(Installation.get())[0]
                cache.set("verrou_centrale", etat, 60)
            return bool(etat)
        except Exception:  # base absente, migrations en cours… : jamais bloquant
            return False
