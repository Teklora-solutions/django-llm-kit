"""Which framework the public packages (``llm_kit.agents``, ``tools``, ``wakes``...) run on.

With the Django app configured (``"llm_kit"`` in ``INSTALLED_APPS``) they are the Django app's
modules; otherwise they are ``llm_kit.core``'s, on the engines ``llm_kit.core.setup()`` (or
your code) installed. Each package decides once, when it is first imported.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable
from typing import Any

__all__ = ["django_app", "needs_django"]


def django_app() -> bool:
    """True when Django settings are configured and name the ``llm_kit`` app (by any AppConfig path).

    Django is only looked at when there is a sign of a Django project (``DJANGO_SETTINGS_MODULE``,
    or settings already imported), so a plain Python program never imports it."""
    if not os.environ.get("DJANGO_SETTINGS_MODULE") and "django.conf" not in sys.modules:
        return False
    try:
        from django.conf import settings
    except ImportError:
        return False
    try:
        if not settings.configured and not os.environ.get("DJANGO_SETTINGS_MODULE"):
            return False
        installed = list(settings.INSTALLED_APPS)
    except Exception:  # settings that can't be read: not a Django project we can use
        return False
    try:
        from django.apps import apps

        if apps.ready:  # the registry knows every AppConfig, whatever path INSTALLED_APPS named
            return apps.is_installed("llm_kit") or any(config.name == "llm_kit" for config in apps.get_app_configs())
    except Exception:  # no usable registry yet: fall through to the string match
        pass
    return any(app == "llm_kit" or str(app).startswith("llm_kit.") for app in installed)


def needs_django(module: str, names: Iterable[str], instead: str = "") -> Callable[[str], Any]:
    """A module ``__getattr__`` for the Django-only ``names`` of ``module`` outside Django:
    importing one raises an ``ImportError`` that says so (and what to use ``instead``)."""
    django_only = frozenset(names)

    def __getattr__(name: str) -> Any:
        if name in django_only:
            hint = f" {instead}" if instead else ""
            raise ImportError(
                f'{module}.{name} needs the Django app: add "llm_kit" to INSTALLED_APPS.{hint}',
                name=module,
            )
        raise AttributeError(f"module {module!r} has no attribute {name!r}")

    return __getattr__
