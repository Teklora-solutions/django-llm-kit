"""Provider keys a tenant or user brings (BYOK): list, add, remove. Secrets are write-only.

The logic is ``llm_kit.core.scoped.service.Scoped``; keys are ``ProviderKey`` rows here."""

from __future__ import annotations

from typing import Any

from llm_kit.core.scoped.service import KeyRefused, Scoped
from llm_kit.scoped.service import engine

__all__ = [
    "KeyRefused",
    "add_key",
    "byok_scopes",
    "describe",
    "list_keys",
    "remove_key",
    "suggested_providers",
    "test_key",
]

describe = Scoped.describe_key


def byok_scopes() -> tuple[str, ...]:
    return engine.byok_scopes()


def list_keys(who, scope: str) -> list[dict[str, Any]]:
    return engine.list_keys(who, scope)


def add_key(who, scope: str, provider: str, key: str, label: str = "", *, verify: bool = False) -> dict[str, Any]:
    """Store a key for ``who``'s ``scope``. With ``verify``, try it first and refuse it if the
    provider does (``KeyRefused``); the result is recorded on the key either way."""
    return engine.add_key(who, scope, provider, key, label, verify=verify)


def test_key(who, scope: str, key_id: int) -> dict[str, Any] | None:
    """Try one of the scope's keys now; returns its description with the result, or None."""
    return engine.test_key(who, scope, key_id)


def remove_key(who, scope: str, key_id: int) -> bool:
    return engine.remove_key(who, scope, key_id)


def suggested_providers() -> list[str]:
    """Providers your touchpoints may call (their defaults and fallbacks), for a key form."""
    return engine.suggested_providers()
