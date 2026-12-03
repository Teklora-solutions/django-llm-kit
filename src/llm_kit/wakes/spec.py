"""Declaring wakes: *when this happens, give this agent this task*.

A wake joins sources (what happens) to a target (an agent or graph) and says how the run is
started: the task, the thread, who it acts for, what to do when the agent is busy. Every source
ends in the same place, ``llm_kit.wakes.fire``, which starts the run with ``agents.start``.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from llm_kit.core.errors import ConfigError, LLMKitError

_NAME = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)*$")
THREADS = ("standing", "new")
BUSY = ("queue", "skip")


class UnknownWake(LLMKitError, LookupError):
    pass


@dataclass
class WakeEvent:
    """What happened, as a wake sees it (and as its ``WakeLog`` row keeps it)."""

    wake: str
    source: str
    data: dict[str, Any] = field(default_factory=dict)
    key: str = ""  # idempotency: a second event with the same key for this wake is dropped
    at: datetime | None = None  # when it happened (a schedule's slot, not when it was noticed)
    depth: int = 0  # how many woken runs led here (see WAKE_MAX_DEPTH)
    id: int | None = None  # its WakeLog row, once saved


class Source:
    """Something that wakes an agent. Subclass it for a trigger of your own::

        class RedisChannel(wakes.Source):
            kind = "redis"

            def __init__(self, channel):
                self.channel = channel

            def connect(self, fire):
                subscribe(self.channel, lambda msg: fire(data={"text": msg}, key=msg.id))

    ``connect(fire)`` is called when the wake is declared; ``fire(data=None, key="", at=None,
    depth=0)`` starts the wake (it returns the ``WakeLog`` row, or ``None`` for a duplicate
    ``key``). ``disconnect()`` is called when the wake is declared again or removed.

    For a one-off trigger you don't need a class: call ``llm_kit.wakes.fire(name, data=...)``.
    """

    kind = "custom"
    wake_name: str = ""  # the wake it belongs to, set before connect (a source belongs to one wake)

    def bind(self, name: str) -> None:
        self.wake_name = name

    def connect(self, fire: Callable[..., Any]) -> None:
        pass

    def disconnect(self) -> None:
        pass

    def describe(self) -> str:
        return self.kind


@dataclass(frozen=True, eq=False)
class WakeSpec:
    name: str
    target: str  # agent or graph name
    is_agent: bool
    sources: tuple[Source, ...]
    task: str | Callable[[WakeEvent], str | None]
    thread: str | Callable[[WakeEvent], str] = "standing"
    busy: str = "queue"
    act_as: Any = None  # user | username | fn(event) -> user | None
    tenant: Any = None  # tenant | fn(event) -> tenant | None
    model: str | None = None
    context: Mapping[str, Any] | Callable[[WakeEvent], Mapping[str, Any]] | None = None
    budget: float | None = None  # USD per day across the runs this wake started
    limit: tuple[int, int] | None = None  # (runs, seconds): at most that many started per window
    for_each: Callable[[WakeEvent], Iterable[Any]] | None = None  # fan out: one run per target
    enabled: bool = True
    description: str = ""


_registry: dict[str, WakeSpec] = {}
_lock = threading.Lock()


def wake(
    name: str,
    *,
    when: Source | Sequence[Source],
    task: str | Callable[[WakeEvent], str | None],
    agent: str | None = None,
    graph: str | None = None,
    thread: str | Callable[[WakeEvent], str] = "standing",
    busy: str = "queue",
    act_as: Any = None,
    tenant: Any = None,
    model: str | None = None,
    context: Mapping[str, Any] | Callable[[WakeEvent], Mapping[str, Any]] | None = None,
    budget: float | None = None,
    limit: str | None = None,
    for_each: Callable[[WakeEvent], Iterable[Any]] | None = None,
    enabled: bool = True,
    description: str = "",
) -> WakeSpec:
    """Declare a wake. Re-declaring a name replaces it (and disconnects the old sources).

    Args:
        when: a source (``on_save``, ``on_signal``, ``after``, your own ``Source``) or a list.
        task: a template (``{event.data[pk]}``, ``{data[pk]}``, ``{date}``, ``{now}``) or
            ``fn(event) -> str | None``; ``None`` (or ``""``) means "not this time".
        agent / graph: what runs; give one. A graph is given the task as its ``message``.
        thread: ``"standing"``: one thread for this wake (per tenant), so the agent keeps its
            history from one wake to the next; ``"new"``: a fresh thread each time;
            ``fn(event) -> key``: the thread with that external key (e.g. one per customer).
        busy: when its thread already has a run: ``"queue"`` (wait its turn) or ``"skip"``.
        act_as: the user the run acts for (budgets and tool access are theirs): a user, a
            username or ``fn(event) -> user``. None: no user (only the tenant's budget applies,
            so give ``budget``).
        tenant: a tenant or ``fn(event) -> tenant``; None: ``TENANT_RESOLVER`` for ``act_as``.
        context: server-set facts for run hooks and tools, merged with ``wake``, ``wake_event``
            and ``wake_depth``.
        budget: USD per day across the runs this wake started; past it, it starts no more.
        limit: at most this many runs started per window, e.g. ``"10/h"``, ``"100/d"``,
            ``"3/15m"``; past it, events are logged as ``limited``.
        for_each: ``fn(event) -> targets``: fan out, one run per target (a user, a
            ``(user, tenant)`` pair or an ``access.Owner``), each in its own standing thread.
        enabled: False declares it switched off.
    """
    if not _NAME.match(name or ""):
        raise ConfigError(f"Wake name {name!r} must be lowercase dotted words, like 'billing.morning-round'.")
    if bool(agent) == bool(graph):
        raise ConfigError(f"Wake {name!r}: give agent= or graph=, not both or neither.")
    sources = (when,) if isinstance(when, Source) else tuple(when or ())
    if not sources or not all(isinstance(s, Source) for s in sources):
        raise ConfigError(f"Wake {name!r}: when= takes sources (on_save(...), after(...), a Source).")
    if not (callable(task) or (isinstance(task, str) and task.strip())):
        raise ConfigError(f"Wake {name!r}: task= is a template or fn(event) -> str.")
    if not (callable(thread) or thread in THREADS):
        raise ConfigError(f"Wake {name!r}: thread= is 'standing', 'new' or fn(event) -> key.")
    if busy not in BUSY:
        raise ConfigError(f"Wake {name!r}: busy= is 'queue' or 'skip'.")
    if budget is not None and budget < 0:
        raise ConfigError(f"Wake {name!r}: budget= is USD per day, 0 or more.")
    if for_each is not None and not callable(for_each):
        raise ConfigError(f"Wake {name!r}: for_each= is fn(event) -> users, (user, tenant) pairs or owners.")
    from llm_kit.wakes.schedules import PollSource

    if sum(isinstance(s, PollSource) for s in sources) > 1:
        raise ConfigError(f"Wake {name!r}: at most one PollSource per wake (declare one wake per poller).")
    spec = WakeSpec(
        name=name,
        target=agent or graph,
        is_agent=bool(agent),
        sources=sources,
        task=task,
        thread=thread,
        busy=busy,
        act_as=act_as,
        tenant=tenant,
        model=model,
        context=context,
        budget=budget,
        limit=parse_limit(limit, name),
        for_each=for_each,
        enabled=enabled,
        description=description,
    )
    from llm_kit.wakes.fire import fire_from

    with _lock:
        old = _registry.get(name)
        if old is not None:
            _disconnect(old)
        _registry[name] = spec
        for source in sources:
            source.bind(name)
            source.connect(fire_from(name, source))
    return spec


_LIMIT = re.compile(r"^\s*(\d+)\s*/\s*(\d*)\s*(s|m|h|d)\s*$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_limit(limit: str | None, name: str = "") -> tuple[int, int] | None:
    """``"10/h"`` -> ``(10, 3600)``; ``"3/15m"`` -> ``(3, 900)``."""
    if limit is None:
        return None
    m = _LIMIT.match(str(limit))
    if not m or int(m.group(1)) < 1:
        raise ConfigError(f"Wake {name!r}: limit= is runs per window, like '10/h', '100/d' or '3/15m'.")
    return int(m.group(1)), int(m.group(2) or 1) * _UNIT[m.group(3)]


def _disconnect(spec: WakeSpec) -> None:
    for source in spec.sources:
        try:
            source.disconnect()
        except Exception:  # noqa: BLE001 - one bad source mustn't keep the others connected
            import logging

            logging.getLogger("llm_kit").warning("Wake %s: disconnecting %r failed", spec.name, source, exc_info=True)


def get_wake(name: str) -> WakeSpec:
    try:
        return _registry[name]
    except KeyError:
        raise UnknownWake(f"Unknown wake {name!r}. Declared: {', '.join(sorted(_registry)) or 'none'}.") from None


def all_wakes() -> list[WakeSpec]:
    return sorted(_registry.values(), key=lambda w: w.name)


def remove(name: str) -> None:
    """Forget a wake and disconnect its sources (tests; wakes you declare at run time)."""
    with _lock:
        spec = _registry.pop(name, None)
        if spec is not None:
            _disconnect(spec)


def check() -> list[str]:
    """Problems with the wake declarations: targets that aren't agents or graphs."""
    from llm_kit.core.agents import all_agents
    from llm_kit.runtime.graphs import graph_names

    agents = {a.name for a in all_agents()}
    graphs = set(graph_names())
    found = []
    for spec in all_wakes():
        if spec.is_agent and spec.target not in agents:
            found.append(f"wake {spec.name}: agent {spec.target!r} is not declared")
        elif not spec.is_agent and spec.target not in graphs:
            found.append(f"wake {spec.name}: graph {spec.target!r} is not in GRAPHS")
    return found


# ------------------------------------------------------------------ agent(..., wakes=[...])


class Wake:
    """A wake declared with its agent: ``agent("billing.clerk", ..., wakes=[Wake(cron("0 9 * * *"),
    "Do the morning round.")])``. Takes ``wake()``'s arguments but ``agent``/``graph``; its name
    defaults to ``"<agent>.wake-<n>"`` (give one, so reordering the list doesn't rename it)."""

    def __init__(self, when: Source | Sequence[Source], task: Any, *, name: str | None = None, **options: Any):
        if "agent" in options or "graph" in options:
            raise ConfigError("Wake(...) inside agent(..., wakes=) runs that agent; leave out agent=/graph=.")
        self.when, self.task, self.name, self.options = when, task, name, options

    def __repr__(self) -> str:
        return f"Wake({self.name or '?'})"


_by_agent: dict[str, list[str]] = {}  # agent -> the wakes its declaration made


def declare_agent_wakes(spec: Any) -> None:
    """Declare (or re-declare) the wakes listed in an agent's ``wakes=``; ones dropped from the list
    are removed. Hooked into agent registration at start-up."""
    names = []
    for i, item in enumerate(getattr(spec, "wakes", ()) or (), 1):
        if not isinstance(item, Wake):
            raise ConfigError(f"Agent {spec.name!r}: wakes= takes wakes.Wake(when, task, ...), not {item!r}.")
        name = item.name or f"{spec.name}.wake-{i}"
        wake(name, agent=spec.name, when=item.when, task=item.task, **item.options)
        names.append(name)
    for old in set(_by_agent.get(spec.name, ())) - set(names):
        remove(old)
    _by_agent[spec.name] = names
