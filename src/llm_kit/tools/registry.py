"""The tool catalogue: generated model tools plus hand-written ones, filtered per caller.

The catalogue is ``llm_kit.core.tools.ToolCatalogue``; ``DjangoToolCatalogue`` adds a tool source
for models. Loaded once at start-up (``LLMKitConfig.ready``): every model with an inner
``AgentAccess`` class, every ``expose()`` call and every ``register()`` call made in
an app's ``agent_tools.py``. A bad declaration raises ``ImproperlyConfigured`` there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from langchain_core.tools import BaseTool, StructuredTool

from llm_kit.core.tools.catalogue import NO_CALLER, ToolCatalogue, ToolSelection
from llm_kit.core.tools.catalogue import ToolEntry as _CoreToolEntry
from llm_kit.tools import ops
from llm_kit.tools.caller import _UNSET, Caller, caller_for
from llm_kit.tools.schemas import find_schema, save_schema
from llm_kit.tools.scope import scoped
from llm_kit.tools.spec import PROTECTED_FIELD_NAMES, AccessSpec

__all__ = [
    "NO_CALLER",
    "DjangoToolCatalogue",
    "ToolEntry",
    "ToolSelection",
    "all_tools",
    "catalogue",
    "entries_for",
    "expose",
    "for_config",
    "for_user",
    "guidance",
    "load",
    "register",
    "reset",
    "scoped_rows",
    "select",
    "spec_for_label",
    "specs",
    "tool_catalogue",
]


class ToolEntry(_CoreToolEntry):
    """A catalogue entry; ``find`` and ``save`` tools act on a model (``spec``)."""

    @property
    def writes(self) -> str:
        return self.spec.writes if self.kind == "save" else "none"

    def execute(self, caller: Caller, config, kwargs: dict) -> Any:
        if self.kind == "find":
            return ops.find(self.spec, caller, **kwargs)
        if self.kind == "save":
            return ops.save(self.spec, caller, config, **kwargs)
        return super().execute(caller, config, kwargs)


class DjangoToolCatalogue(ToolCatalogue):
    """The core catalogue plus tools generated from models (``AgentAccess``, ``expose``)."""

    def __init__(self) -> None:
        super().__init__(sources=[_load_models])
        self.specs: dict[type, AccessSpec] = {}

    def error(self, message: str) -> Exception:
        return ImproperlyConfigured(message)

    def caller_for(self, user, tenant: Any = _UNSET) -> Caller:
        return caller_for(user, tenant)  # the tenant from TENANT_RESOLVER

    def check(self) -> None:
        for spec in self.specs.values():
            spec.check_links(self.specs)

    def reset(self) -> None:
        super().reset()
        self.specs.clear()


def _load_models(catalogue: ToolCatalogue) -> None:
    for model in apps.get_models():
        declaration = getattr(model, "AgentAccess", None)
        if declaration is not None:
            _add_spec(AccessSpec(model, declaration))


tool_catalogue = DjangoToolCatalogue()
_specs = tool_catalogue.specs
_entries = tool_catalogue._entries


# ------------------------------------------------------------------ declaring


def expose(model, declaration: Any = None, **options) -> None:
    """Declare agent access for a model you can't edit (``User``, a third-party app's model).

    Takes the same options as an inner ``AgentAccess`` class, as keywords or as a class.
    """
    if declaration is not None and options:
        raise TypeError("pass a declaration class or keyword options, not both")

    def add():
        if getattr(model, "AgentAccess", None) is not None:
            raise ImproperlyConfigured(f"{model._meta.label} already declares AgentAccess; don't also expose() it")
        _add_spec(AccessSpec(model, declaration if declaration is not None else options, source="expose()"))

    tool_catalogue.when_loaded(add)


def register(
    tool: BaseTool | Callable,
    *,
    permission: Any,
    category: str = "custom",
    guidance: str = "",
    timeout: float | None = None,
) -> BaseTool:
    """Add a hand-written tool to the catalogue, behind a permission (``"app.codename"``,
    ``tools.AUTHENTICATED``, ``tools.PUBLIC`` (anyone, including visitors and runs with no
    user), or a callable taking the user). Usable as a decorator::

        @functools.partial(tools.register, permission="crm.view_lead", category="crm")
        @langchain_core.tools.tool
        def lead_score(lead_id: int, config: RunnableConfig) -> str: ...

    ``timeout``: seconds one call may take (default ``TOOL_TIMEOUT``; 0 for no limit of its
    own). Past it the model gets an error result saying the tool didn't finish, and the run
    goes on. Report a failure by raising ``langchain_core.tools.ToolException``: the model
    reads its message as an error result.
    """
    return tool_catalogue.register(tool, permission=permission, category=category, guidance=guidance, timeout=timeout)


def _add_entry(entry: ToolEntry) -> None:
    tool_catalogue.add(entry)


def _add_spec(spec: AccessSpec) -> None:
    if spec.model in _specs:
        raise ImproperlyConfigured(f"{spec.label} is exposed to agents twice")
    _specs[spec.model] = spec
    if spec.paused:
        return
    category = spec.model._meta.app_label
    plural = spec.model._meta.verbose_name_plural
    label = spec.model._meta.verbose_name
    tool_catalogue.add(
        ToolEntry(
            name=spec.find_name,
            description=(
                f"Look up {plural}: {spec.description}. Shows {', '.join(spec.fields)}. Give an id to see one in full."
            ),
            category=category,
            kind="find",
            permissions=(spec.permission,),
            args_schema=find_schema(spec),
            guidance=spec.guidance_text
            or f"- For questions about {spec.description}, use `{spec.find_name}`; look one up by id before "
            "describing it in detail.",
            spec=spec,
            metadata={"llm_kit_model": spec.label},
        )
    )
    if spec.writes == "none":
        return
    verbs = " or ".join(v for v, ok in (("create one", spec.creates), ("change one by id", spec.updates)) if ok)
    read_only = [n for n in spec.fields if n not in spec.saved_fields and n in PROTECTED_FIELD_NAMES]
    notes = ""
    if spec.writes == "approval":
        notes += " Every save is a proposal: nothing changes until a person approves it."
    elif spec.approval_fields:
        notes += f" Changing {' or '.join(spec.approval_fields)} is a proposal a person must approve."
    if read_only:
        notes += f" It cannot change {' or '.join(read_only)}: a person does that, so say so instead of saving."
    tool_catalogue.add(
        ToolEntry(
            name=spec.save_name,
            description=(
                f"Save {_a(label)} ({spec.description}): {verbs}. Can set {', '.join(spec.saved_fields)}; "
                f"fields left out are not changed.{notes}"
            ),
            category=category,
            kind="save",
            permissions=tuple(
                p for p, ok in ((spec.add_permission, spec.creates), (spec.change_permission, spec.updates)) if ok
            ),
            args_schema=save_schema(spec),
            guidance=f"- Only call `{spec.save_name}` when the person asked you to record or change {_a(label)}; "
            "find it first so you change the right one rather than creating a duplicate, and say what you saved.",
            spec=spec,
            metadata={"llm_kit_model": spec.label, "llm_kit_writes": spec.writes},
        )
    )


def _a(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def load() -> None:
    """Read every declaration (idempotent). Raises ImproperlyConfigured on a bad one."""
    tool_catalogue.load()


def reset() -> None:
    """Forget everything (tests). The next use reloads model declarations; expose()/register() calls
    made in agent_tools modules are not repeated."""
    tool_catalogue.reset()


# ------------------------------------------------------------------ querying


def specs() -> dict[type, AccessSpec]:
    load()
    return dict(_specs)


def spec_for_label(label: str) -> AccessSpec | None:
    load()
    return next((s for s in _specs.values() if s.label == label), None)


def scoped_rows(model, caller: Caller):
    """The caller's rows of an exposed model (none for a model agents can't see)."""
    load()
    spec = _specs.get(model)
    return scoped(spec, caller) if spec is not None else model._default_manager.none()


def catalogue() -> list[ToolEntry]:
    """Every tool, whoever may use it."""
    return tool_catalogue.catalogue()


def entries_for(user, tenant: Any = _UNSET, *, names=None, categories=None, kinds=None) -> list[ToolEntry]:
    return tool_catalogue.entries_for(user, tenant, names=names, categories=categories, kinds=kinds)


def for_user(user, tenant: Any = _UNSET, *, names=None, categories=None, kinds=None) -> list[StructuredTool]:
    """The tools ``user`` may use, bound to them: ``llm.bind_tools(tools.for_user(request.user))``.

    ``tenant`` defaults to ``TENANT_RESOLVER(user)``. ``kinds``: any of "find", "save", "custom".
    """
    return tool_catalogue.for_user(user, tenant, names=names, categories=categories, kinds=kinds)


def for_config(config, **filters) -> list[StructuredTool]:
    """``for_user`` for the caller the server put in a run's config (none: no tools)."""
    return tool_catalogue.for_config(config, **filters)


def select(*, names=None, categories=None, kinds=None) -> ToolSelection:
    """Choose catalogue tools for an agent: ``agent(..., tools=tools.select(kinds=["find"]))``.

    ``kinds``: any of "find", "save", "custom". Each run gets the selected tools its caller may use.
    """
    return tool_catalogue.select(names=names, categories=categories, kinds=kinds)


def all_tools(*, names=None, categories=None, kinds=None) -> list[StructuredTool]:
    """Every tool, unbound: each call reads the caller from the run's config and checks its
    permission. For a ``ToolNode`` built once at import; bind the model with ``for_config``."""
    return tool_catalogue.all_tools(names=names, categories=categories, kinds=kinds)


def guidance(tools: Iterable[BaseTool]) -> str:
    """System-prompt lines for these tools (one per tool that has guidance)."""
    return tool_catalogue.guidance(tools)
