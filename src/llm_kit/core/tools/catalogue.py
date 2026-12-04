"""The tool catalogue: tools behind permissions, filtered per caller.

``register(tool, permission=...)`` adds a hand-written tool. A framework adds tools of its own
through ``sources`` (the Django app's: tools generated from models). Each run gets the tools its
caller may use, and an unbound tool checks the run's caller on every call::

    from llm_kit.core import tools

    @functools.partial(tools.register, permission=tools.AUTHENTICATED, category="crm")
    @langchain_core.tools.tool
    def lead_score(lead_id: int, config: RunnableConfig) -> str: ...

    agent("crm.helper", ..., tools=tools.select(categories=["crm"]))
    llm.bind_tools(tools.for_user(Owner(user=user_id, tenant=org_id)))
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from langchain_core.tools import tool as as_tool

from llm_kit.core.errors import ConfigError
from llm_kit.core.tools.caller import _UNSET, CONFIG_KEY, PUBLIC, Caller, caller_for, caller_from

__all__ = [
    "NO_CALLER",
    "ToolCatalogue",
    "ToolEntry",
    "ToolSelection",
    "default_catalogue",
    "set_default_catalogue",
]

NO_CALLER = "Refused: no signed-in user was given for this tool call, so it can't run."


@dataclass
class ToolEntry:
    """One tool in the catalogue. ``kind`` is ``"custom"`` for a hand-written tool (``inner``);
    a framework's own kinds (the Django app's ``"find"`` and ``"save"``) override ``execute``."""

    name: str
    description: str
    category: str
    kind: str
    permissions: tuple  # allowed if the caller holds any of them
    args_schema: Any
    guidance: str = ""
    spec: Any = None  # what a framework's own kinds act on
    inner: BaseTool | None = None
    metadata: dict = field(default_factory=dict)
    timeout: float | None = None  # seconds one call may take; None: TOOL_TIMEOUT, 0: no limit of its own

    @property
    def writes(self) -> str:
        return "none"

    def allowed(self, caller: Caller | None) -> bool:
        return caller is not None and any(caller.has_perm(p) for p in self.permissions)

    def refusal(self, caller: Caller | None) -> str | None:
        if caller is None:
            return NO_CALLER
        if self.allowed(caller):
            return None
        if not caller.is_authenticated:
            return NO_CALLER
        return f"Refused: you don't have permission to use {self.name}."

    def _inner_config(self, caller: Caller, config: Any) -> dict:
        config = dict(config or {})
        # Hand-written tools read the caller with tools.caller_from(config). The kit's recorder is
        # left out (the tool call is recorded once, by the outer tool), your own handlers stay:
        # models the tool calls are seen by them, nested under the tool's run.
        config["configurable"] = {**(config.get("configurable") or {}), CONFIG_KEY: caller}
        config["callbacks"] = _without_recorder(config.get("callbacks"))
        return config

    def execute(self, caller: Caller, config: Any, kwargs: dict) -> Any:
        if self.inner is None:
            raise ConfigError(f"Tool {self.name!r} of kind {self.kind!r} has nothing to run.")
        return self.inner.invoke(kwargs, self._inner_config(caller, config))

    def to_thread(self, fn: Callable) -> Callable:
        """``fn`` as a coroutine function running in a worker thread (sync work under asyncio)."""
        from asgiref.sync import sync_to_async

        return sync_to_async(fn, thread_sensitive=True)

    def tool(self, caller: Caller | None = None) -> StructuredTool:
        """A LangChain tool. Bound to ``caller``, or reading the caller from the run's config."""
        entry = self

        def run(config: RunnableConfig, **kwargs):
            who = caller or caller_from(config)
            return entry.refusal(who) or entry.execute(who, config, kwargs)

        async def arun(config: RunnableConfig, **kwargs):
            who = caller or caller_from(config)
            if entry.kind == "custom":
                refusal = await entry.to_thread(entry.refusal)(who)
                return refusal or await entry.inner.ainvoke(kwargs, entry._inner_config(who, config))
            return await entry.to_thread(run)(config, **kwargs)

        from llm_kit.core.agents.toolcalls import SYNC_KEY, TIMEOUT_KEY, is_async

        metadata = {"llm_kit_category": self.category, "llm_kit_kind": self.kind, **self.metadata}
        if self.timeout is not None:
            metadata[TIMEOUT_KEY] = self.timeout
        if self.kind != "custom" or not is_async(self.inner):
            metadata[SYNC_KEY] = True  # its coroutine only hands sync work to a thread
        return StructuredTool(
            name=self.name,
            description=self.description,
            args_schema=self.args_schema,
            func=run,
            coroutine=arun,
            metadata=metadata,
        )


def _without_recorder(callbacks: Any) -> Any:
    """``callbacks`` (a list or a callback manager) without llm-kit's own recorder."""
    from langchain_core.callbacks import BaseCallbackManager

    from llm_kit.core.observability.handler import ObservabilityHandler

    def keep(handlers: list) -> list:
        return [h for h in handlers if not isinstance(h, ObservabilityHandler)]

    if callbacks is None:
        return []
    if isinstance(callbacks, BaseCallbackManager):
        manager = callbacks.copy()
        manager.handlers, manager.inheritable_handlers = keep(manager.handlers), keep(manager.inheritable_handlers)
        return manager
    return keep(list(callbacks))


def _frozen(value: Any) -> frozenset | None:
    return None if value is None else frozenset([value] if isinstance(value, str) else value)


class ToolCatalogue:
    """Tools behind permissions. ``sources``: functions run once at the first use (``load``), each
    adding a framework's own tools with ``add``. A subclass may change ``error`` (the exception a bad
    declaration raises), ``caller_for`` (who a user is) and ``check`` (run once everything is in)."""

    def __init__(self, sources: Iterable[Callable[[ToolCatalogue], None]] = ()) -> None:
        self.sources = list(sources)
        self._entries: dict[str, ToolEntry] = {}
        self._queued: list[Callable[[], None]] = []
        self._loaded = False
        self._lock = threading.RLock()

    # -------------------------------------------------------------- hooks

    def error(self, message: str) -> Exception:
        return ConfigError(message)

    def caller_for(self, user: Any, tenant: Any = _UNSET) -> Caller:
        return caller_for(user, tenant)

    def caller_from(self, config: Any) -> Caller | None:
        return caller_from(config)

    def check(self) -> None:
        """Every tool is in: raise ``error(...)`` on a problem across declarations."""

    # -------------------------------------------------------------- declaring

    def register(
        self,
        tool: BaseTool | Callable,
        *,
        permission: Any,
        category: str = "custom",
        guidance: str = "",
        timeout: float | None = None,
    ) -> BaseTool:
        """Add a hand-written tool behind a permission (``"app.codename"``, ``AUTHENTICATED``,
        ``PUBLIC`` (anyone, including visitors and runs with no user), or a callable taking the
        user). ``timeout``: seconds one call may take (default ``TOOL_TIMEOUT``; 0 for no limit of
        its own). Report a failure by raising ``langchain_core.tools.ToolException``."""
        inner = tool if isinstance(tool, BaseTool) else as_tool(tool)
        if permission is None:
            raise self.error(
                f"tool {inner.name!r}: give a permission (tools.AUTHENTICATED for any signed-in user, "
                "tools.PUBLIC for anyone)"
            )
        entry = ToolEntry(
            name=inner.name,
            description=inner.description,
            category=category,
            kind="custom",
            permissions=(permission,),
            args_schema=inner.args_schema,
            guidance=guidance,
            inner=inner,
            timeout=timeout,
        )
        self.when_loaded(lambda: self.add(entry))
        return inner

    def when_loaded(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` once the catalogue is loaded (now, if it is)."""
        with self._lock:
            if self._loaded:
                fn()
                self.check()
            else:
                self._queued.append(fn)

    def add(self, entry: ToolEntry) -> None:
        if entry.kind != "custom" and PUBLIC in entry.permissions:
            raise self.error(f"tool {entry.name!r}: tools on your models can't be PUBLIC; give a permission")
        with self._lock:
            if entry.name in self._entries:
                raise self.error(f"two tools are named {entry.name!r}; set name= or plural= in one of the declarations")
            self._entries[entry.name] = entry

    def load(self) -> None:
        """Read every declaration (idempotent). Raises ``error(...)`` on a bad one."""
        with self._lock:
            if self._loaded:
                return
            for source in self.sources:
                source(self)
            queued, self._queued[:] = list(self._queued), []
            for fn in queued:
                fn()
            self.check()
            self._loaded = True

    def reset(self) -> None:
        """Forget everything (tests). Sources run again at the next use; ``register`` calls aren't repeated."""
        with self._lock:
            self._entries.clear()
            self._queued.clear()
            self._loaded = False

    # -------------------------------------------------------------- querying

    def catalogue(self) -> list[ToolEntry]:
        """Every tool, whoever may use it."""
        self.load()
        return list(self._entries.values())

    def get(self, name: str) -> ToolEntry | None:
        self.load()
        return self._entries.get(name)

    def select_entries(self, names=None, categories=None, kinds=None) -> Iterable[ToolEntry]:
        for entry in self.catalogue():
            if names is not None and entry.name not in names:
                continue
            if categories is not None and entry.category not in categories:
                continue
            if kinds is not None and entry.kind not in kinds:
                continue
            yield entry

    def entries_for(self, user: Any, tenant: Any = _UNSET, *, names=None, categories=None, kinds=None):
        caller = self.caller_for(user, tenant)
        return [e for e in self.select_entries(names, categories, kinds) if e.allowed(caller)]

    def for_user(self, user: Any, tenant: Any = _UNSET, *, names=None, categories=None, kinds=None):
        """The tools ``user`` may use, bound to them: ``llm.bind_tools(tools.for_user(owner))``."""
        caller = self.caller_for(user, tenant)
        return [e.tool(caller) for e in self.entries_for(caller, names=names, categories=categories, kinds=kinds)]

    def for_config(self, config: Any, **filters: Any) -> list[StructuredTool]:
        """``for_user`` for the caller the server put in a run's config (none: no tools)."""
        caller = self.caller_from(config)
        return self.for_user(caller, **filters) if caller is not None else []

    def all_tools(self, *, names=None, categories=None, kinds=None) -> list[StructuredTool]:
        """Every tool, unbound: each call reads the caller from the run's config and checks its
        permission. For a ``ToolNode`` built once at import; bind the model with ``for_config``."""
        return [e.tool() for e in self.select_entries(names, categories, kinds)]

    def select(self, *, names=None, categories=None, kinds=None) -> ToolSelection:
        """Choose tools for an agent: ``agent(..., tools=tools.select(kinds=["find"]))``."""
        return ToolSelection(names=_frozen(names), categories=_frozen(categories), kinds=_frozen(kinds), source=self)

    def permitted(self, tools: Sequence[BaseTool], config: Any) -> list[BaseTool]:
        """Catalogue tools only for a caller allowed to use them; other tools pass."""
        entries = {e.name: e for e in self.catalogue()}
        caller = self.caller_from(config)
        return [t for t in tools if t.name not in entries or entries[t.name].allowed(caller)]

    def guidance(self, tools: Iterable[BaseTool]) -> str:
        """System-prompt lines for these tools (one per tool that has guidance)."""
        self.load()
        lines = [self._entries[t.name].guidance for t in tools if t.name in self._entries]
        return "\n".join(line for line in lines if line)


@dataclass(frozen=True)
class ToolSelection:
    """Part of the catalogue, for an agent's ``tools=``: called with a run's config, it returns
    the selected tools that run's caller may use."""

    names: frozenset | None = None
    categories: frozenset | None = None
    kinds: frozenset | None = None
    source: ToolCatalogue | None = field(default=None, compare=False, repr=False)

    @property
    def catalogue(self) -> ToolCatalogue:
        return self.source if self.source is not None else default_catalogue()

    def __call__(self, config: Any) -> list[StructuredTool]:
        return self.catalogue.for_config(config, names=self.names, categories=self.categories, kinds=self.kinds)

    def entries(self) -> list[ToolEntry]:
        """Every catalogue entry it selects, whoever the caller."""
        return list(self.catalogue.select_entries(self.names, self.categories, self.kinds))

    def unknown_names(self) -> list[str]:
        known = {e.name for e in self.catalogue.catalogue()}
        return sorted(n for n in self.names or () if n not in known)


_default: ToolCatalogue | None = None
_default_lock = threading.Lock()


def set_default_catalogue(catalogue: ToolCatalogue | None) -> None:
    global _default
    _default = catalogue


def default_catalogue() -> ToolCatalogue:
    global _default
    with _default_lock:
        if _default is None:
            _default = ToolCatalogue()
        return _default
