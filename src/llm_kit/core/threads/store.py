"""Where threads are kept: the ``ThreadStore`` protocol and an in-memory store.

A thread is a conversation's identity and owner; its messages live in the graph's checkpointer
under ``thread_id``. Write a ``ThreadStore`` on your database to keep threads; the Django app's
is ``llm_kit.runtime.threads.DjangoThreadStore``.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

__all__ = ["KeyTaken", "MemoryThreadStore", "ThreadRecord", "ThreadStore"]


def _now() -> datetime:
    return datetime.now(UTC)


class KeyTaken(Exception):
    """Another thread already has this external key in this tenant."""


@dataclass
class ThreadRecord:
    """A thread. Its ``id`` is the LangGraph ``thread_id``."""

    graph: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str | None = None
    visitor_id: str = ""
    external_key: str = ""
    tenant: str = ""
    title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)

    @property
    def pk(self) -> str:
        return self.id

    @property
    def thread_id(self) -> str:
        return str(self.id)

    @property
    def config(self) -> dict:
        return {"configurable": {"thread_id": self.thread_id}}

    @property
    def owner_label(self) -> str:
        if self.user_id:
            return f"user {self.user_id}"
        if self.external_key:
            return self.external_key
        if self.visitor_id:
            return "visitor"
        return "nobody (code only)"


@runtime_checkable
class ThreadStore(Protocol):
    """Threads, kept somewhere. Records may be any object with ``ThreadRecord``'s attributes."""

    def create(self, thread: ThreadRecord) -> Any:
        """Save a new thread; raise ``KeyTaken`` if its (tenant, external key) is in use."""

    def get(self, thread_id: str) -> Any | None: ...

    def by_key(self, key: str, tenant: str = "") -> Any | None: ...

    def owned_by(self, *, user_id: str | None = None, visitor_id: str | None = None, tenant: str = "") -> list[Any]:
        """A user's threads (in ``tenant`` or stamped with none), or a visitor's (with no user);
        most recently updated first."""

    def update(self, thread_id: str, **fields: Any) -> None:
        """Change ``title``, ``metadata`` or the owner fields; ``updated_at`` becomes now."""

    def delete(self, thread_id: str) -> bool: ...

    def adopt(self, visitor_id: str, user_id: str, tenant: str = "") -> int:
        """Give a visitor's threads (with no user) to ``user_id``; how many moved."""


class MemoryThreadStore:
    """Threads in this process (tests, scripts, a single process)."""

    def __init__(self) -> None:
        self._threads: dict[str, ThreadRecord] = {}
        self._lock = threading.Lock()

    def create(self, thread: ThreadRecord) -> ThreadRecord:
        with self._lock:
            if thread.external_key and self._by_key(thread.external_key, thread.tenant) is not None:
                raise KeyTaken(thread.external_key)
            self._threads[thread.thread_id] = thread
            return replace(thread)

    def get(self, thread_id: str) -> ThreadRecord | None:
        with self._lock:
            thread = self._threads.get(str(thread_id))
            return replace(thread) if thread else None

    def _by_key(self, key: str, tenant: str) -> ThreadRecord | None:
        return next((t for t in self._threads.values() if t.external_key == key and t.tenant == tenant), None)

    def by_key(self, key: str, tenant: str = "") -> ThreadRecord | None:
        with self._lock:
            thread = self._by_key(key, tenant)
            return replace(thread) if thread else None

    def owned_by(self, *, user_id: str | None = None, visitor_id: str | None = None, tenant: str = "") -> list:
        with self._lock:
            if user_id:
                found = [t for t in self._threads.values() if t.user_id == user_id]
                if tenant:
                    found = [t for t in found if t.tenant in ("", tenant)]
            elif visitor_id:
                found = [t for t in self._threads.values() if not t.user_id and t.visitor_id == visitor_id]
            else:
                found = []
            return [replace(t) for t in sorted(found, key=lambda t: t.updated_at, reverse=True)]

    def update(self, thread_id: str, **fields: Any) -> None:
        with self._lock:
            thread = self._threads.get(str(thread_id))
            if thread is not None:
                for name, value in fields.items():
                    setattr(thread, name, value)
                thread.updated_at = _now()

    def delete(self, thread_id: str) -> bool:
        with self._lock:
            return self._threads.pop(str(thread_id), None) is not None

    def adopt(self, visitor_id: str, user_id: str, tenant: str = "") -> int:
        moved = 0
        with self._lock:
            for t in self._threads.values():
                if not t.user_id and visitor_id and t.visitor_id == visitor_id:
                    t.user_id, t.visitor_id, t.tenant, t.updated_at = user_id, "", tenant, _now()
                    moved += 1
        return moved
