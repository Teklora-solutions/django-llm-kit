"""Who a tool acts for. Always set by the server, never chosen by the model.

A run's caller is kept in ``configurable["__llm_kit_caller"]``. LangGraph never copies ``"__"``
keys into checkpoints, and ``build_config`` drops any ``"__"`` key a client sends, so a client
can't pretend to be someone else.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = [
    "AUTHENTICATED",
    "CONFIG_KEY",
    "PUBLIC",
    "Caller",
    "caller_for",
    "caller_from",
    "set_permission_check",
]

CONFIG_KEY = "__llm_kit_caller"

# Permission meaning "any signed-in user" (for hand-written tools).
AUTHENTICATED = "__authenticated__"
# Permission meaning "anyone": anonymous visitors and runs with no user (a scheduled job). Only for
# hand-written tools that read public data (site search, the time); never for tools on your data.
PUBLIC = "__public__"

_UNSET: Any = object()
_permission_check: Callable[[Any, str], bool] | None = None


def set_permission_check(fn: Callable[[Any, str], bool] | None) -> None:
    """How a named permission (``"crm.view_lead"``) is checked for a user without ``has_perm``
    (an id, your own user object): ``fn(user, permission) -> bool``. Without one, it is refused."""
    global _permission_check
    _permission_check = fn


def _is_id(user: Any) -> bool:
    return isinstance(user, (str, int)) and not isinstance(user, bool) and user != ""


@dataclass(frozen=True)
class Caller:
    """A user (an id, or your user object) and their tenant (an instance or an id)."""

    user: Any = None
    tenant: Any = None

    @property
    def is_authenticated(self) -> bool:
        if self.user is None:
            return False
        return _is_id(self.user) or bool(getattr(self.user, "is_authenticated", False))

    @property
    def user_id(self) -> Any:
        return getattr(self.user, "pk", self.user) if self.is_authenticated else None

    @property
    def tenant_id(self) -> Any:
        return getattr(self.tenant, "pk", self.tenant)

    def has_perm(self, permission: Any) -> bool:
        if permission == PUBLIC:
            return True
        if not self.is_authenticated or getattr(self.user, "is_active", True) is False:
            return False
        if permission == AUTHENTICATED:
            return True
        if callable(permission):
            return bool(permission(self.user))
        has_perm = getattr(self.user, "has_perm", None)
        if has_perm is not None:
            return bool(has_perm(permission))
        return bool(_permission_check(self.user, permission)) if _permission_check is not None else False


def caller_for(user: Any, tenant: Any = _UNSET) -> Caller:
    """A caller for ``user`` (a user, an id, a ``Caller`` or an ``Owner``)."""
    if isinstance(user, Caller):
        return user
    if tenant is _UNSET and hasattr(user, "tenant_id") and hasattr(user, "user"):  # an Owner
        return Caller(user=user.user, tenant=user.tenant_id or None)
    return Caller(user=user, tenant=None if tenant is _UNSET else tenant)


def caller_from(config: Any) -> Caller | None:
    """The caller the server put in a run's config, or None. An ``Owner`` there (``tp.model(caller=)``,
    a background run) counts as its user and tenant."""
    value = ((config or {}).get("configurable") or {}).get(CONFIG_KEY)
    if isinstance(value, Caller):
        return value
    if value is not None and hasattr(value, "user") and hasattr(value, "tenant_id"):
        return Caller(user=value.user, tenant=value.tenant_id or None)
    return None
