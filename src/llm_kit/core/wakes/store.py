"""What the server keeps about wakes, and where: the ``WakeStore`` protocol and a store in memory.

* An event log: one entry per event that reached a wake (what happened, the run it started or
  why it didn't). A non-empty ``key`` is unique per wake, so a redelivered webhook or a schedule
  slot claimed twice is dropped (``Duplicate``).
* A state per wake: switched off or not, its schedule's progress, the last outcome, failures in
  a row. ``update_state(..., expect=...)`` is a compare-and-set: it is how two tickers never
  fire the same slot.

The Django app's store is the ``WakeLog`` and ``WakeState`` models.
"""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

__all__ = ["Duplicate", "MemoryWakeStore", "WakeLogRecord", "WakeStateRecord", "WakeStore"]


class Duplicate(Exception):
    """This wake already has an event with this key."""


@dataclass
class WakeLogRecord:
    """One event that reached a wake (``WakeLog`` in the Django app)."""

    wake: str
    source: str
    key: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    at: datetime | None = None
    received_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    depth: int = 0
    outcome: str = "pending"
    error: str = ""
    run: Any = None  # the background run it started
    parent: Any = None  # the fanned-out event this one is a target of
    tenant: str = ""
    id: int = 0

    @property
    def pk(self) -> int:
        return self.id

    @property
    def parent_id(self) -> int | None:
        return self.parent.id if self.parent is not None else None


@dataclass
class WakeStateRecord:
    """What is kept about one wake (``WakeState`` in the Django app)."""

    wake: str
    enabled: bool = True
    paused_by: str = ""  # "admin" | "failures"
    paused_reason: str = ""
    paused_at: datetime | None = None
    schedule_override: str = ""
    checked_until: datetime | None = None  # schedule slots up to here are handled
    next_at: datetime | None = None
    last_polled_at: datetime | None = None
    last_fired_at: datetime | None = None
    last_outcome: str = ""
    failures: int = 0
    ticked_at: datetime | None = None

    @property
    def pk(self) -> str:
        return self.wake


@runtime_checkable
class WakeStore(Protocol):
    def add_log(self, **fields: Any) -> Any:
        """Save an event (``WakeLogRecord`` fields); ``Duplicate`` if its non-empty key is taken."""

    def save_log(self, log: Any, *, outcome: str, error: str, run: Any, tenant: str) -> None:
        """Save the event's outcome, error, run and tenant."""

    def count_started(self, wake: str, outcomes: tuple[str, ...], since: datetime) -> int:
        """Events of ``wake`` received since ``since`` with one of ``outcomes``."""

    def get_state(self, wake: str) -> Any | None: ...

    def states(self, wakes: list[str]) -> dict[str, Any]: ...

    def ensure_state(self, wake: str, **defaults: Any) -> Any:
        """The wake's state, made with ``defaults`` if it has none (atomically)."""

    def update_state(self, wake: str, *, expect: dict[str, Any] | None = None, **changes: Any) -> bool:
        """Change the state if each ``expect`` field has that value (``None``: unset); whether it did."""

    def add_failure(self, wake: str) -> int:
        """One more failure in a row (atomically); the new count."""

    def tick_all(self, at: datetime) -> None:
        """Every state's ``ticked_at``."""

    def last_tick(self) -> datetime | None: ...


class MemoryWakeStore:
    """Wakes' events and state in this process."""

    _log_fields = {f.name for f in fields(WakeLogRecord)}

    def __init__(self) -> None:
        self.logs: list[WakeLogRecord] = []
        self._states: dict[str, WakeStateRecord] = {}
        self._ids = itertools.count(1)
        self._lock = threading.RLock()

    def add_log(self, **values: Any) -> WakeLogRecord:
        unknown = set(values) - self._log_fields
        if unknown:
            raise TypeError(f"Unknown wake log fields: {', '.join(sorted(unknown))}.")
        with self._lock:
            key = values.get("key") or ""
            if key and any(log.wake == values["wake"] and log.key == key for log in self.logs):
                raise Duplicate(key)
            log = WakeLogRecord(**values, id=next(self._ids))
            self.logs.append(log)
            return log

    def save_log(self, log: WakeLogRecord, *, outcome: str, error: str, run: Any, tenant: str) -> None:
        with self._lock:
            log.outcome, log.error, log.run, log.tenant = outcome, error, run, tenant

    def count_started(self, wake: str, outcomes: tuple[str, ...], since: datetime) -> int:
        with self._lock:
            return sum(
                1 for log in self.logs if log.wake == wake and log.outcome in outcomes and log.received_at >= since
            )

    # States are handed out as copies: what a ticker read stays what it read.

    def get_state(self, wake: str) -> WakeStateRecord | None:
        with self._lock:
            state = self._states.get(wake)
            return replace(state) if state is not None else None

    def states(self, wakes: list[str]) -> dict[str, WakeStateRecord]:
        with self._lock:
            return {w: replace(self._states[w]) for w in wakes if w in self._states}

    def ensure_state(self, wake: str, **defaults: Any) -> WakeStateRecord:
        with self._lock:
            if wake not in self._states:
                self._states[wake] = WakeStateRecord(wake=wake, **defaults)
            return replace(self._states[wake])

    def update_state(self, wake: str, *, expect: dict[str, Any] | None = None, **changes: Any) -> bool:
        with self._lock:
            state = self._states.get(wake)
            if state is None or any(getattr(state, k) != v for k, v in (expect or {}).items()):
                return False
            for name, value in changes.items():
                setattr(state, name, value)
            return True

    def add_failure(self, wake: str) -> int:
        with self._lock:
            self.ensure_state(wake)
            self._states[wake].failures += 1
            return self._states[wake].failures

    def tick_all(self, at: datetime) -> None:
        with self._lock:
            for state in self._states.values():
                state.ticked_at = at

    def last_tick(self) -> datetime | None:
        with self._lock:
            ticks = [s.ticked_at for s in self._states.values() if s.ticked_at is not None]
            return max(ticks) if ticks else None
