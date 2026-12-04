"""Threads your code keeps by a key of its choosing (a WhatsApp number, a ticket, a hunt)::

    from llm_kit.runtime.threads import open_thread

    thread = open_thread("support.assistant", key=f"whatsapp:{jid}", tenant=business.pk)
    result = agents.run("support.assistant", text, thread=thread)

The key is unique per tenant. Clients can never choose or look up a key; only your code
can. A keyed thread with no user is usable only by your code (and staff, to inspect it).
"""

from __future__ import annotations

import uuid
from typing import Any

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from llm_kit.core.threads import KeyTaken, ThreadRecord, open_keyed
from llm_kit.models import Thread

__all__ = ["DjangoThreadStore", "aopen_thread", "open_thread"]


class DjangoThreadStore:
    """``llm_kit.core.threads.ThreadStore`` on the ``Thread`` model (records are model instances)."""

    def create(self, thread: ThreadRecord) -> Thread:
        try:
            with transaction.atomic():
                return Thread.objects.create(
                    id=uuid.UUID(str(thread.id)),
                    graph=thread.graph,
                    user_id=thread.user_id or None,
                    session_key=thread.visitor_id,
                    external_key=thread.external_key,
                    tenant=thread.tenant,
                    title=thread.title,
                    metadata=thread.metadata,
                )
        except IntegrityError as e:
            if thread.external_key:
                raise KeyTaken(thread.external_key) from e
            raise

    def get(self, thread_id: str) -> Thread | None:
        try:
            return Thread.objects.get(pk=thread_id)
        except (Thread.DoesNotExist, ValidationError, ValueError):  # unknown, or not a UUID
            return None

    def by_key(self, key: str, tenant: str = "") -> Thread | None:
        return Thread.objects.filter(external_key=key, tenant=tenant).first()

    def owned_by(self, *, user_id: str | None = None, visitor_id: str | None = None, tenant: str = "") -> list:
        if user_id:
            qs = Thread.objects.filter(user_id=user_id)
            if tenant:
                qs = qs.filter(Q(tenant=tenant) | Q(tenant=""))
            return list(qs)
        if visitor_id:
            return list(Thread.objects.filter(user__isnull=True, session_key=visitor_id))
        return []

    def update(self, thread_id: str, **fields: Any) -> None:
        if "visitor_id" in fields:
            fields["session_key"] = fields.pop("visitor_id")
        Thread.objects.filter(pk=thread_id).update(**fields, updated_at=timezone.now())

    def delete(self, thread_id: str) -> bool:
        return Thread.objects.filter(pk=thread_id).delete()[0] > 0

    def adopt(self, visitor_id: str, user_id: str, tenant: str = "") -> int:
        return Thread.objects.filter(user__isnull=True, session_key=visitor_id).update(
            user_id=user_id, session_key="", tenant=tenant
        )


def open_thread(graph: str, *, key: str, user=None, tenant: Any = None, title: str = "") -> Thread:
    """The thread for ``key`` (within ``tenant``), created on first use.

    An existing thread keeps its graph and owner; asking for a different graph raises
    ``ValueError`` rather than silently mixing two graphs' state in one thread.
    """
    if not key:
        raise ValueError("open_thread needs a non-empty key.")
    from llm_kit.core.threads import Owner
    from llm_kit.runtime.graphs import get_graph

    get_graph(graph)  # raises UnknownGraph
    owner = Owner(user=user if getattr(user, "is_authenticated", False) else None)
    return open_keyed(DjangoThreadStore(), graph, key=key, owner=owner, tenant=tenant, title=title)


async def aopen_thread(graph: str, *, key: str, user=None, tenant: Any = None, title: str = "") -> Thread:
    return await sync_to_async(open_thread)(graph, key=key, user=user, tenant=tenant, title=title)
