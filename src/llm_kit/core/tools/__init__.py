"""Tools behind permissions, in one catalogue filtered per caller (no framework needed).

::

    from llm_kit.core import tools

    @functools.partial(tools.register, permission=tools.AUTHENTICATED, category="crm")
    @langchain_core.tools.tool
    def lead_score(lead_id: int, config: RunnableConfig) -> str:
        caller = tools.caller_from(config)      # who the run is for, set by the server
        ...

    agent("crm.helper", ..., tools=tools.select(categories=["crm"]))   # or tools=["lead_score"]
    llm.bind_tools(tools.for_user(Owner(user=user_id, tenant=org_id)))

Named permissions (``"crm.view_lead"``) are checked with the user's ``has_perm``, else the
function given to ``set_permission_check``. The Django app's catalogue adds tools generated from
your models (``llm_kit.tools``) on the same engine.
"""

from __future__ import annotations

from typing import Any

from llm_kit.core.tools.caller import (
    _UNSET,
    AUTHENTICATED,
    CONFIG_KEY,
    PUBLIC,
    Caller,
    caller_for,
    caller_from,
    set_permission_check,
)
from llm_kit.core.tools.catalogue import (
    NO_CALLER,
    ToolCatalogue,
    ToolEntry,
    ToolSelection,
    _frozen,
    default_catalogue,
    set_default_catalogue,
)

__all__ = [
    "AUTHENTICATED",
    "CONFIG_KEY",
    "NO_CALLER",
    "PUBLIC",
    "Caller",
    "ToolCatalogue",
    "ToolEntry",
    "ToolSelection",
    "all_tools",
    "caller_for",
    "caller_from",
    "catalogue",
    "default_catalogue",
    "entries_for",
    "for_config",
    "for_user",
    "guidance",
    "register",
    "select",
    "set_default_catalogue",
    "set_permission_check",
]


def register(tool: Any, *, permission: Any, category: str = "custom", guidance: str = "", timeout: Any = None):
    """Add a hand-written tool to the default catalogue: see ``ToolCatalogue.register``."""
    return default_catalogue().register(
        tool, permission=permission, category=category, guidance=guidance, timeout=timeout
    )


def catalogue() -> list[ToolEntry]:
    return default_catalogue().catalogue()


def entries_for(user: Any, tenant: Any = _UNSET, **filters: Any) -> list[ToolEntry]:
    return default_catalogue().entries_for(user, tenant, **filters)


def for_user(user: Any, tenant: Any = _UNSET, **filters: Any) -> list:
    return default_catalogue().for_user(user, tenant, **filters)


def for_config(config: Any, **filters: Any) -> list:
    return default_catalogue().for_config(config, **filters)


def all_tools(**filters: Any) -> list:
    return default_catalogue().all_tools(**filters)


def guidance(tools: Any) -> str:
    return default_catalogue().guidance(tools)


def select(*, names=None, categories=None, kinds=None) -> ToolSelection:
    """Choose catalogue tools for an agent; each run gets the selected tools its caller may use.
    Reads the default catalogue when called, so it may be declared before the catalogue is set."""
    return ToolSelection(names=_frozen(names), categories=_frozen(categories), kinds=_frozen(kinds))
