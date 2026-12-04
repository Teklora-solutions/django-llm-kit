"""Where scoped values, budgets and provider keys are kept: three small protocols and stores in
memory. The Django app's are the ``ScopedSetting``, ``ScopedBudget`` and ``ProviderKey`` models.

A scope is ``(scope, scope_id)``: ``("platform", "")``, ``("tenant", "<id>")``,
``("user", "<id>")``, and for budgets also ``("member", "<tenant id>:<user id>")`` or
``("member", "<tenant id>")`` (every member).
"""

from __future__ import annotations

import hashlib
import itertools
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "BudgetStore",
    "KeyRecord",
    "KeyStore",
    "MemoryBudgetStore",
    "MemoryKeyStore",
    "MemoryValuesStore",
    "ValuesStore",
]


# ------------------------------------------------------------------ values


@runtime_checkable
class ValuesStore(Protocol):
    def load(self, scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
        """``{(touchpoint, key): value}`` saved by one scope (``touchpoint`` "" when none)."""

    def save(self, scope: str, scope_id: str, touchpoint: str, key: str, value: Any, by: Any = None) -> None: ...

    def delete(self, scope: str, scope_id: str, touchpoint: str, key: str) -> bool: ...


class MemoryValuesStore:
    def __init__(self) -> None:
        self._values: dict[tuple[str, str], dict[tuple[str, str], Any]] = {}
        self._lock = threading.Lock()

    def load(self, scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
        with self._lock:
            return dict(self._values.get((scope, scope_id), {}))

    def save(self, scope: str, scope_id: str, touchpoint: str, key: str, value: Any, by: Any = None) -> None:
        with self._lock:
            self._values.setdefault((scope, scope_id), {})[(touchpoint, key)] = value

    def delete(self, scope: str, scope_id: str, touchpoint: str, key: str) -> bool:
        with self._lock:
            return self._values.get((scope, scope_id), {}).pop((touchpoint, key), None) is not None


# ------------------------------------------------------------------ budgets


@runtime_checkable
class BudgetStore(Protocol):
    def load(self, scope: str, scope_id: str) -> list[dict[str, Any]]:
        """``[{"touchpoint", "period", "amount" (Decimal), "counts"}]`` set for one scope."""

    def save(
        self, scope: str, scope_id: str, touchpoint: str, period: str, amount: Decimal, counts: str, by: Any = None
    ) -> None:
        """Set or replace the budget for ``(scope, scope_id, touchpoint, period)``."""

    def delete(self, scope: str, scope_id: str, touchpoint: str, period: str) -> bool: ...

    def scope_ids(self, scope: str, prefix: str) -> list[str]:
        """The distinct ``scope_id`` values of ``scope`` starting with ``prefix``."""


class MemoryBudgetStore:
    def __init__(self) -> None:
        self._budgets: dict[tuple[str, str], dict[tuple[str, str], dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def load(self, scope: str, scope_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(b) for b in self._budgets.get((scope, scope_id), {}).values()]

    def save(
        self, scope: str, scope_id: str, touchpoint: str, period: str, amount: Decimal, counts: str, by: Any = None
    ) -> None:
        budget = {"touchpoint": touchpoint, "period": period, "amount": Decimal(amount), "counts": counts}
        with self._lock:
            self._budgets.setdefault((scope, scope_id), {})[(touchpoint, period)] = budget

    def delete(self, scope: str, scope_id: str, touchpoint: str, period: str) -> bool:
        with self._lock:
            return self._budgets.get((scope, scope_id), {}).pop((touchpoint, period), None) is not None

    def scope_ids(self, scope: str, prefix: str) -> list[str]:
        with self._lock:
            return sorted(
                {sid for (s, sid), found in self._budgets.items() if s == scope and found and sid.startswith(prefix)}
            )


# ------------------------------------------------------------------ provider keys


@dataclass
class KeyRecord:
    """A provider key: the platform's (``scope`` ""), or one a tenant or user brought. The secret
    is kept encrypted (``llm_kit.core.scoped.crypto``: ``ENCRYPTION_KEYS``)."""

    provider: str
    scope: str = ""
    scope_id: str = ""
    label: str = ""
    key_encrypted: str = ""
    fingerprint: str = ""
    active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_checked_at: datetime | None = None
    last_check_ok: bool | None = None
    last_check_error: str = ""
    id: int = 0

    @property
    def pk(self) -> int:
        return self.id

    def set_key(self, plaintext: str) -> None:
        from llm_kit.core.scoped.crypto import encrypt

        plaintext = plaintext.strip()
        self.key_encrypted = encrypt(plaintext)
        self.fingerprint = f"…{plaintext[-4:]} {hashlib.sha256(plaintext.encode()).hexdigest()[:8]}"

    def get_key(self) -> str:
        from llm_kit.core.scoped.crypto import decrypt

        return decrypt(self.key_encrypted)


@runtime_checkable
class KeyStore(Protocol):
    def new(self, **fields: Any) -> Any:
        """An unsaved key record (``KeyRecord`` fields) with ``set_key``/``get_key``."""

    def add(self, record: Any) -> Any:
        """Save a new key record."""

    def list(self, scope: str, scope_id: str, *, active_only: bool = False) -> list[Any]: ...

    def get(self, scope: str, scope_id: str, key_id: Any) -> Any | None: ...

    def checked(self, record: Any, *, ok: bool, error: str, at: datetime) -> None:
        """Record the result of a test call on the key."""

    def delete(self, record: Any) -> None: ...


class MemoryKeyStore:
    def __init__(self) -> None:
        self._keys: dict[int, KeyRecord] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def new(self, **fields: Any) -> KeyRecord:
        return KeyRecord(**fields)

    def add(self, record: KeyRecord) -> KeyRecord:
        with self._lock:
            record.id = next(self._ids)
            self._keys[record.id] = replace(record)
            return record

    def list(self, scope: str, scope_id: str, *, active_only: bool = False) -> list[KeyRecord]:
        with self._lock:
            found = [k for k in self._keys.values() if k.scope == scope and k.scope_id == scope_id]
            return [
                replace(k) for k in sorted(found, key=lambda k: (k.provider, k.label)) if k.active or not active_only
            ]

    def get(self, scope: str, scope_id: str, key_id: Any) -> KeyRecord | None:
        with self._lock:
            try:
                found = self._keys.get(int(key_id))
            except (TypeError, ValueError):
                return None
            return replace(found) if found and (found.scope, found.scope_id) == (scope, scope_id) else None

    def checked(self, record: KeyRecord, *, ok: bool, error: str, at: datetime) -> None:
        record.last_checked_at, record.last_check_ok, record.last_check_error = at, ok, error
        with self._lock:
            if record.id in self._keys:
                self._keys[record.id] = replace(record)

    def delete(self, record: KeyRecord) -> None:
        with self._lock:
            self._keys.pop(record.id, None)
