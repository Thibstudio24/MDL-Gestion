from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = _("Noyau")

    def ready(self):  # pragma: no cover - chargement des signaux
        from . import signals  # noqa: F401

        self._demarrer_pompe_centrale()

    @staticmethod
    def _demarrer_pompe_centrale() -> None:  # pragma: no cover - thread de fond
        """Démarre la pompe de fond de la centrale, sauf en test ou si désactivée.

        Sous runserver, seul le processus fils (RUN_MAIN) pompe : le reloader ne doit
        pas doubler les contacts.
        """
        import os
        import sys

        from django.conf import settings as s

        if getattr(s, "TESTING", False) or not getattr(s, "HUB_PUMP", True):
            return
        if "runserver" in " ".join(sys.argv) and os.environ.get("RUN_MAIN") != "true":
            return
        from core.hub_pump import demarrer

        demarrer()
