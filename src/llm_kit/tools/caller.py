"""Who a tool acts for. Always set by the server, never chosen by the model
(``llm_kit.core.tools.caller``; here the tenant comes from ``TENANT_RESOLVER``).

Runs started by llm-kit's views put a ``Caller`` in ``configurable["__llm_kit_caller"]``.
LangGraph never copies ``"__"`` keys into checkpoints, and ``build_config`` drops any
``"__"`` key a client sends, so a client can't pretend to be someone else.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any

from llm_kit import conf
from llm_kit.core.graphs import import_target
from llm_kit.core.tools.caller import _UNSET, AUTHENTICATED, CONFIG_KEY, PUBLIC, Caller, caller_from

__all__ = ["AUTHENTICATED", "CONFIG_KEY", "PUBLIC", "Caller", "caller_for", "caller_from", "resolve_tenant"]


@functools.lru_cache(maxsize=32)
def _context_params(fn) -> tuple[str, ...]:
    """Which of ``request`` / ``scope`` a resolver takes (by name, or through ``**kwargs``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return ()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return ("request", "scope")
    return tuple(name for name in ("request", "scope") if name in params)


def resolve_tenant(user, *, request=None, scope=None) -> Any:
    """``TENANT_RESOLVER(user)``, or ``(user, request=..., scope=...)`` when it takes them.

    ``request`` is the Django (or DRF) request, ``scope`` the Channels scope; both are None
    outside a request (``agents.run`` from a task). A resolver that raises Django's
    ``PermissionDenied`` (a tenant the user doesn't belong to) refuses the request:
    ``NotAllowed``, a 403 from the views and a 4403 close from the WebSocket consumer.
    """
    path = conf.get("TENANT_RESOLVER")
    if not path or user is None or not getattr(user, "is_authenticated", False):
        return None
    fn = import_target(path)
    context = {"request": request, "scope": scope}
    kwargs = {name: context[name] for name in _context_params(fn)}
    from django.core.exceptions import PermissionDenied

    try:
        return fn(user, **kwargs)
    except PermissionDenied as e:
        from llm_kit.runtime.access import NotAllowed

        raise NotAllowed(str(e) or "Not allowed for this tenant.") from e


def caller_for(user, tenant: Any = _UNSET) -> Caller:
    """A caller for ``user`` (a user, a ``Caller`` or an ``Owner``); the tenant comes from
    ``TENANT_RESOLVER`` unless given (or the ``Owner``'s)."""
    if isinstance(user, Caller):
        return user
    from llm_kit.core.threads.access import Owner as CoreOwner
    from llm_kit.runtime.access import Owner

    if isinstance(user, (Owner, CoreOwner)):
        owner_tenant = user.tenant if isinstance(user, Owner) else (user.tenant_id or None)
        user = user.user
        if tenant is _UNSET:
            tenant = owner_tenant
    return Caller(user=user, tenant=resolve_tenant(user) if tenant is _UNSET else tenant)
