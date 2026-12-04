"""Saved settings on the installed ``Scoped`` service (``default_scoped()``), as functions with the
Django app's signatures: what ``llm_kit.scoped`` is without Django."""

from __future__ import annotations

from typing import Any

from llm_kit.core.scoped.registry import definition, definitions, register, unregister
from llm_kit.core.scoped.service import NotPermitted, UnknownSetting, default_scoped

__all__ = [
    "NotPermitted",
    "UnknownSetting",
    "can_edit",
    "clear",
    "definition",
    "definitions",
    "register",
    "save",
    "scope_ids",
    "unregister",
    "value",
]


def value(key: str, who: Any = None, *, touchpoint: str = "", default: Any = None) -> Any:
    """The saved value that applies to ``who``: the user's, else the tenant's, else the platform's."""
    return default_scoped().value(key, who, touchpoint=touchpoint, default=default)


def save(who: Any, scope: str, key: str, new_value: Any, *, touchpoint: str = "") -> Any:
    return default_scoped().save(who, scope, key, new_value, touchpoint=touchpoint)


def clear(who: Any, scope: str, key: str, *, touchpoint: str = "") -> bool:
    return default_scoped().clear(who, scope, key, touchpoint=touchpoint)


def can_edit(who: Any, scope: str) -> bool:
    return default_scoped().can_edit(who, scope)


def scope_ids(who: Any) -> dict[str, str | None]:
    return default_scoped().scope_ids(who)
