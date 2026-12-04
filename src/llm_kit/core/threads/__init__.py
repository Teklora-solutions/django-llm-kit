"""Threads without a framework: who owns a conversation, who may use it, and where it's kept::

    from llm_kit.core.threads import Owner, Threads

    threads = Threads()                      # in memory; Threads(MyStore()) for your database
    me = Owner(user=request_user_id, tenant=shop_id)

    thread = threads.create("support", me)   # a user's thread
    thread = threads.get(thread_id, me)      # NotAllowed unless it's theirs
    mine = threads.for_owner(me)
    thread = threads.open("support", key=f"whatsapp:{number}", tenant=shop_id)  # your code's

The rules are those of the Django app (``REQUIRE_AUTH``, visitors, staff, tenants); see
``llm_kit.core.threads.access``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from llm_kit.core.errors import LLMKitError
from llm_kit.core.threads.access import (
    NOBODY,
    NotAllowed,
    Owner,
    can_use_api,
    check_thread,
    may_use_as_owner,
    owner_fields,
)
from llm_kit.core.threads.store import KeyTaken, MemoryThreadStore, ThreadRecord, ThreadStore

__all__ = [
    "NOBODY",
    "KeyTaken",
    "MemoryThreadStore",
    "NotAllowed",
    "Owner",
    "ThreadNotFound",
    "ThreadRecord",
    "ThreadStore",
    "Threads",
    "can_use_api",
    "check_thread",
    "may_use_as_owner",
    "open_keyed",
    "owner_fields",
]


class ThreadNotFound(LLMKitError, LookupError):
    pass


def _tenant_id(tenant: Any) -> str:
    if tenant is None:
        return ""
    return str(getattr(tenant, "pk", tenant))


def open_keyed(store: Any, graph: str, *, key: str, owner: Any = NOBODY, tenant: Any = None, title: str = "") -> Any:
    """The thread for ``key`` (within ``tenant``) in ``store``, created on first use.

    An existing thread keeps its graph and owner; asking for a different graph raises
    ``ValueError`` rather than silently mixing two graphs' state in one thread."""
    if not key:
        raise ValueError("open_thread needs a non-empty key.")
    tenant_id = _tenant_id(tenant)
    thread = store.by_key(key, tenant_id)
    if thread is None:
        record = ThreadRecord(
            graph=graph, external_key=key, tenant=tenant_id, title=title, user_id=owner.user_id or None
        )
        try:
            thread = store.create(record)
        except KeyTaken:  # created by someone else in between
            thread = store.by_key(key, tenant_id)
    if thread.graph != graph:
        raise ValueError(f"Thread for key {key!r} runs graph {thread.graph!r}, not {graph!r}.")
    return thread


class Threads:
    """Threads in a ``ThreadStore`` (default: in memory), with the ownership rules applied.

    ``graphs``: a function that raises for an unknown graph name (e.g. a ``GraphRegistry``'s
    ``get``), checked when a thread is made."""

    def __init__(self, store: Any = None, *, graphs: Callable[[str], Any] | None = None) -> None:
        self.store = store if store is not None else MemoryThreadStore()
        self._graphs = graphs

    def _check_graph(self, graph: str) -> None:
        if self._graphs is not None:
            self._graphs(graph)  # raises UnknownGraph

    def create(self, graph: str, owner: Any = NOBODY, *, title: str = "", metadata: dict | None = None) -> Any:
        """A new thread for ``owner`` (a user, or a visitor when ``REQUIRE_AUTH`` is off).
        ``NOBODY``: a thread for your code only (and staff)."""
        self._check_graph(graph)
        fields = owner_fields(owner) if owner is not NOBODY else {}
        return self.store.create(ThreadRecord(graph=graph, title=title, metadata=dict(metadata or {}), **fields))

    def open(self, graph: str, *, key: str, owner: Any = NOBODY, tenant: Any = None, title: str = "") -> Any:
        """The thread your code keeps by ``key`` (unique per tenant), created on first use.
        Clients can never choose or look up a key."""
        self._check_graph(graph)
        return open_keyed(self.store, graph, key=key, owner=owner, tenant=tenant, title=title)

    def get(self, thread_id: str, owner: Any = None) -> Any:
        """The thread, checked against ``owner`` (``None``: your code, unchecked).
        Raises ``ThreadNotFound`` or ``NotAllowed``."""
        thread = self.store.get(str(thread_id))
        if thread is None:
            raise ThreadNotFound(f"No thread {thread_id}.")
        if owner is not None:
            check_thread(thread, owner)
        return thread

    def for_owner(self, owner: Any) -> list:
        """The threads ``owner`` may list: their own (a user's, or a visitor's)."""
        from llm_kit.core import config

        if owner.is_authenticated:
            return self.store.owned_by(user_id=owner.user_id, tenant=owner.tenant_id)
        if not config.get("REQUIRE_AUTH") and owner.visitor_id:
            return self.store.owned_by(visitor_id=owner.visitor_id)
        return []

    def adopt(self, visitor_id: str, user: Any) -> int:
        """Give a visitor's threads to ``user`` (an ``Owner``) after they sign in."""
        if not visitor_id or not user.is_authenticated:
            return 0
        return self.store.adopt(visitor_id, user.user_id, user.tenant_id)

    def touch(self, thread: Any) -> None:
        self.store.update(getattr(thread, "thread_id", thread))

    def delete(self, thread: Any, owner: Any = None) -> bool:
        thread = self.get(getattr(thread, "thread_id", thread), owner)
        return self.store.delete(thread.thread_id)
