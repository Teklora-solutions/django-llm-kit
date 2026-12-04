"""Background runs as records, and where they are kept: the ``RunStore`` protocol and a store in
memory. The Django app's store is the ``BackgroundRun`` model.

Statuses: ``waiting`` (queued behind the thread's current run) → ``queued`` → ``running`` →
``interrupted`` / ``done`` / ``error`` / ``cancelled`` / ``lost`` (its heartbeats stopped). At
most one run per thread is ``queued`` or ``running``: the store enforces it (``Conflict``), so
two processes can't both start one.
"""

from __future__ import annotations

import itertools
import threading
import uuid
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ACTIVE",
    "FINISHED",
    "GRAPH",
    "MEDIA",
    "RUN_KEY",
    "WAITING",
    "Conflict",
    "MemoryRunStore",
    "RunRecord",
    "RunStore",
]

RUN_KEY = "__llm_kit_background_run"  # configurable: the background run a graph is running in

WAITING = "waiting"
ACTIVE = ("queued", "running")  # at most one per thread
FINISHED = ("interrupted", "done", "error", "cancelled", "lost")
GRAPH, MEDIA = "graph", "media"


class Conflict(Exception):
    """The thread already has a queued or running run."""


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass
class RunRecord:
    """One background run. Its ``id`` is also the recorded run's id."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    kind: str = GRAPH
    thread_id: str | None = None
    graph: str = ""
    status: str = "queued"
    payload: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)  # server-set, for run hooks
    user_id: str | None = None
    visitor_id: str = ""
    tenant: str = ""
    executor: str = ""
    created_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    heartbeat_at: datetime | None = None
    cancel_requested: bool = False
    notified_at: datetime | None = None
    error: str = ""
    result: Any = None
    # A subagent started in the background: where its answer goes, and the limits it inherited.
    parent_thread_id: str | None = None
    parent_run_id: str | None = None
    agents: list[str] = field(default_factory=list)
    limits: dict[str, Any] | None = None
    reports_on_id: str | None = None

    @property
    def pk(self) -> str:
        return self.id

    @property
    def run_id(self) -> str:
        return str(self.id)

    @property
    def active(self) -> bool:
        """Not finished yet: waiting, queued or running."""
        return self.status == WAITING or self.status in ACTIVE

    def to_json(self) -> dict:
        return {
            "id": self.run_id,
            "kind": self.kind,
            "thread": self.thread_id and str(self.thread_id),
            "graph": self.graph,
            "status": self.status,
            "created_at": _iso(self.created_at),
            "started_at": _iso(self.started_at),
            "ended_at": _iso(self.ended_at),
            "cancel_requested": self.cancel_requested,
            "error": self.error,
            "result": self.result,
            "parent_thread": str(self.parent_thread_id) if self.parent_thread_id else None,
            "reports_on": str(self.reports_on_id) if self.reports_on_id else None,
        }


@runtime_checkable
class RunStore(Protocol):
    """Background runs, kept somewhere every process that starts, runs or watches them can reach.
    Records may be any object with ``RunRecord``'s attributes."""

    def create(self, **fields: Any) -> Any:
        """Save a new run (``RunRecord`` fields). Raise ``Conflict`` if it would be a second
        ``queued``/``running`` run on its thread."""

    def get(self, run_id: str) -> Any | None: ...

    def for_thread(self, thread_id: str, statuses: tuple[str, ...]) -> list[Any]:
        """The thread's runs in these statuses, oldest first."""

    def update(self, run_id: str, *, status_in: tuple[str, ...] | None = None, **changes: Any) -> bool:
        """Change the run if its status is one of ``status_in`` (any, when None), atomically;
        whether it changed. Raise ``Conflict`` as ``create``."""

    # Optional: ``media_runs(job_id) -> [run ids]``, the active media runs whose provider job is
    # ``job_id``, so a provider's webhook reaches its job (``Background.notify_media``).


class MemoryRunStore:
    """Runs in this process (tests, scripts, the ``"thread"`` executor in one process)."""

    _names = {f.name for f in fields(RunRecord)}

    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._order: dict[str, int] = {}
        self._counter = itertools.count()
        self._lock = threading.Lock()

    def _busy(self, thread_id: Any, but: str | None = None) -> bool:
        return thread_id is not None and any(
            r.thread_id == thread_id and r.status in ACTIVE and r.id != but for r in self._runs.values()
        )

    def create(self, **values: Any) -> RunRecord:
        unknown = set(values) - self._names
        if unknown:
            raise TypeError(f"Unknown run fields: {', '.join(sorted(unknown))}.")
        run = RunRecord(**values)
        with self._lock:
            if run.status in ACTIVE and self._busy(run.thread_id):
                raise Conflict(run.thread_id)
            self._runs[run.id] = run
            self._order[run.id] = next(self._counter)
            return replace(run)

    def get(self, run_id: str) -> RunRecord | None:
        with self._lock:
            run = self._runs.get(str(run_id))
            return replace(run) if run else None

    def for_thread(self, thread_id: str, statuses: tuple[str, ...]) -> list[RunRecord]:
        with self._lock:
            found = [r for r in self._runs.values() if r.thread_id == thread_id and r.status in statuses]
            return [replace(r) for r in sorted(found, key=lambda r: self._order[r.id])]

    def update(self, run_id: str, *, status_in: tuple[str, ...] | None = None, **changes: Any) -> bool:
        with self._lock:
            run = self._runs.get(str(run_id))
            if run is None or (status_in is not None and run.status not in status_in):
                return False
            if changes.get("status") in ACTIVE and self._busy(run.thread_id, but=run.id):
                raise Conflict(run.thread_id)
            for name, value in changes.items():
                setattr(run, name, value)
            return True

    def media_runs(self, job_id: str) -> list[str]:
        """Active media runs whose provider job is ``job_id`` (for webhooks)."""
        with self._lock:
            return [
                r.id
                for r in self._runs.values()
                if r.kind == MEDIA
                and r.status in ACTIVE
                and job_id in {((r.result or {}).get("job") or {}).get(k) for k in ("id", "provider_id")}
            ]

    def all(self) -> list[RunRecord]:
        with self._lock:
            return [replace(r) for r in sorted(self._runs.values(), key=lambda r: self._order[r.id])]
