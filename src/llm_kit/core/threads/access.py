"""Who owns a thread, and who may use it, without a framework.

A thread belongs to one of:

* a **user** (``user_id``);
* an anonymous **visitor** (``visitor_id``): an id your app keeps for them (a cookie, a device);
* an **external key** your code chose, e.g. ``"whatsapp:254700000000"``. Clients never pick these;
* **nobody**: created by code. Only staff and your own code can use it.

Rules for requests:

* ``REQUIRE_AUTH=True`` (default): only signed-in users, and only their own threads.
* ``REQUIRE_AUTH=False``: visitors may also create threads, and use and list only their own.
* Staff may open any thread that has no user (to inspect it); never another user's.
* With a tenant, a thread stamped with another tenant is refused.

The rules read only a few attributes, so the Django app's ``Owner`` and ``Thread`` use them too:
an owner has ``is_authenticated``, ``is_staff``, ``user_id``, ``visitor_id`` and ``tenant_id``; a
thread has ``user_id``, ``visitor_id`` and ``tenant``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any

from llm_kit.core import config

__all__ = ["NotAllowed", "Owner", "can_use_api", "check_thread", "may_use_as_owner", "owner_fields"]


class NotAllowed(PermissionError):
    pass


def _id(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "pk", value))


@dataclass(frozen=True)
class Owner:
    """The party a run acts for.

    ``user``: a signed-in user (an id, or your user object; its ``pk`` or itself is the id).
    ``visitor``: an anonymous visitor's id. ``tenant``: a tenant id. ``staff``: may inspect
    threads that have no user.
    """

    user: Any = None
    visitor: str = ""
    tenant: Any = None
    staff: bool = False

    @property
    def is_authenticated(self) -> bool:
        if self.user is None:
            return False
        return bool(getattr(self.user, "is_authenticated", True))

    @property
    def is_staff(self) -> bool:
        return self.is_authenticated and bool(self.staff or getattr(self.user, "is_staff", False))

    @property
    def user_id(self) -> str:
        return _id(self.user) if self.is_authenticated else ""

    @property
    def visitor_id(self) -> str:
        return self.visitor or ""

    @property
    def tenant_id(self) -> str:
        return _id(self.tenant)


NOBODY = Owner()


def can_use_api(owner: Any) -> bool:
    return bool(owner.is_authenticated) or not config.get("REQUIRE_AUTH")


def check_thread(thread: Any, owner: Any) -> None:
    """Raise ``NotAllowed`` unless ``owner`` may use ``thread``."""
    if not can_use_api(owner):
        raise NotAllowed("Authentication required.")
    may_use_as_owner(thread, owner, "thread")


def may_use_as_owner(item: Any, owner: Any, what: str) -> None:
    """The owner rules for anything stamped like a thread (a thread, a media job)."""
    tenant = item.tenant or ""
    if tenant and owner.tenant_id and tenant != owner.tenant_id:
        raise NotAllowed(f"Not your {what}.")
    if item.user_id is not None and item.user_id != "":
        if owner.is_authenticated and _id(item.user_id) == owner.user_id:
            return
        raise NotAllowed(f"Not your {what}.")
    if owner.is_staff:  # visitor, keyed and code threads: staff may inspect them
        return
    visitor = item.visitor_id or ""
    if visitor and not config.get("REQUIRE_AUTH") and not owner.is_authenticated:
        if owner.visitor_id and secrets.compare_digest(visitor, owner.visitor_id):
            return
    raise NotAllowed(f"Not your {what}.")


def owner_fields(owner: Any) -> dict[str, str]:
    """``user_id``/``tenant`` or ``visitor_id`` for a thread ``owner`` creates."""
    if owner.is_authenticated:
        return {"user_id": owner.user_id, "tenant": owner.tenant_id}
    if not config.get("REQUIRE_AUTH"):
        if not owner.visitor_id:
            raise NotAllowed("An anonymous owner needs a visitor id (Owner(visitor=...)).")
        return {"visitor_id": owner.visitor_id}
    raise NotAllowed("Authentication required.")
