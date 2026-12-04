"""Which settings exist: ones you register, and the ones touchpoints' ``Settable`` declare."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from typing import Any

from llm_kit.core.errors import ConfigError
from llm_kit.core.scoped import Setting, touchpoint_settings

_registered: dict[str, Setting] = {}
_lock = threading.Lock()


def register(setting: Setting) -> Setting:
    """Add a setting not tied to a touchpoint (re-registering a key replaces it)."""
    if setting.touchpoint:
        raise ConfigError(f"Setting {setting.key!r}: touchpoint settings come from touchpoint(settable=...).")
    if setting.key == "model" or setting.key.startswith("param."):
        raise ConfigError(f"Setting key {setting.key!r} is reserved for touchpoint settings.")
    with _lock:
        _registered[setting.key] = setting
    return setting


_options_source: Callable[[Any, Any], list[dict]] | None = None


def set_model_options(fn: Callable[[Any, Any], list[dict]] | None) -> None:
    """Where a saved model choice's options come from: ``fn(tp, owner) -> [{"value", "label", ...}]``
    (the Django app reads its catalogue tables). Default: ``llm_kit.core.scoped.options``."""
    global _options_source
    _options_source = fn


def _model_options(tp: Any, owner: Any) -> list[dict]:
    if _options_source is not None:
        return _options_source(tp, owner)
    from llm_kit.core.scoped.options import model_options

    return model_options(tp, owner)


def unregister(key: str) -> None:
    with _lock:
        _registered.pop(key, None)


def _with_model_options(setting: Setting, tp) -> Setting:
    if setting.type != "model":
        return setting

    def options(owner=None):
        return _model_options(tp, owner)

    return dataclasses.replace(setting, choices=options)


def definitions(touchpoint: str | None = None, scope: str | None = None) -> list[Setting]:
    """Every setting (or those of one touchpoint; ``""`` for the ones tied to none), optionally
    only those ``scope`` may save. Registered ones first, then each touchpoint's."""
    from llm_kit.core.touchpoints import all_touchpoints

    out: list[Setting] = []
    if touchpoint in (None, ""):
        with _lock:
            out += list(_registered.values())
        out += _builtin()
    for tp in all_touchpoints():
        if touchpoint not in (None, tp.name):
            continue
        out += [_with_model_options(s, tp) for s in touchpoint_settings(tp)]
    if scope is not None:
        out = [s for s in out if scope in s.scopes]
    return out


def _builtin() -> list[Setting]:
    """``keys.policy``: when tenants may bring keys and a touchpoint lets them choose how they're used."""
    from llm_kit.core import config as conf
    from llm_kit.core.scoped import KeyPolicy
    from llm_kit.core.touchpoints import all_touchpoints

    if "tenant" not in (conf.get("BYOK_SCOPES") or ()):
        return []
    policies = {conf.get("KEY_POLICY")} | {tp.settable.keys for tp in all_touchpoints() if tp.settable is not None}
    if KeyPolicy.TENANT_CHOOSES not in policies:
        return []
    return [
        Setting(
            key="keys.policy",
            type="choice",
            label="Whose API keys",
            help="Use only your own provider keys, or fall back to the platform's when yours are missing or fail.",
            choices=(
                {"value": KeyPolicy.OWN_ONLY, "label": "Only ours"},
                {"value": KeyPolicy.OWN_THEN_PLATFORM, "label": "Ours, then the platform's"},
            ),
            default=KeyPolicy.OWN_THEN_PLATFORM,
            scopes=("tenant",),
        )
    ]


def definition(key: str, touchpoint: str = "") -> Setting | None:
    for setting in definitions(touchpoint or ""):
        if setting.key == key and setting.touchpoint == (touchpoint or ""):
            return setting
    return None
