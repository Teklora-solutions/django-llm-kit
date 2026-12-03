"""Built-in sources: a model saved or deleted, any Django signal, another run finishing.

Each one is a ``Source`` like one you would write yourself. Model and signal sources work out
their ``data`` when the event happens (the object as it was then) and fire once the
transaction commits, so a wake never sees a save that was rolled back, and a wake that fails
never breaks the code that saved.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from django.db import transaction
from django.db.models import signals as model_signals

from llm_kit.wakes.spec import Source

logger = logging.getLogger("llm_kit")


def _label(model) -> str:
    return getattr(getattr(model, "_meta", None), "label", None) or str(model)


class _SignalSource(Source):
    """Connects to a Django signal; ``fire`` runs after the current transaction commits."""

    signal: Any = None
    sender: Any = None

    def __init__(self):
        self._fire = None
        self._uid = f"llm_kit.wakes:{id(self)}"

    def connect(self, fire) -> None:
        self._fire = fire
        self.signal.connect(self._receive, sender=self.sender, weak=False, dispatch_uid=self._uid)

    def disconnect(self) -> None:
        self.signal.disconnect(sender=self.sender, dispatch_uid=self._uid)
        self._fire = None

    def _receive(self, **kwargs) -> None:
        fire = self._fire
        if fire is None:
            return
        try:
            found = self.event(**kwargs)
        except Exception:  # noqa: BLE001 - never break the code that sent the signal
            logger.exception("Wake source %s failed to read its event", self.describe())
            return
        if found is None:
            return
        data, key = found
        transaction.on_commit(lambda: fire(data=data, key=key))

    def event(self, **kwargs) -> tuple[dict, str] | None:  # pragma: no cover - overridden
        raise NotImplementedError


class on_save(_SignalSource):  # noqa: N801 - reads as a declaration: when=on_save(Invoice)
    """An instance of ``model`` was saved.

    Args:
        created: True: only new instances; False: only changes; None: both.
        when: ``fn(obj) -> bool``: only when it says so (``lambda inv: inv.status == "sent"``).
        data: ``fn(obj) -> dict`` for ``event.data`` (ids and the few fields the task needs).
            Default: ``{"model": "app.Model", "pk": ..., "created": ...}``.
        key: ``fn(obj) -> str``: an idempotency key (a second event with it is dropped).
    """

    kind = "save"
    signal = model_signals.post_save

    def __init__(self, model, *, created: bool | None = None, when=None, data=None, key=None):
        super().__init__()
        self.sender, self.created, self.when, self.data, self.key = model, created, when, data, key

    def describe(self) -> str:
        return f"save of {_label(self.sender)}"

    def event(self, instance=None, created=False, raw=False, **kwargs):
        if raw or (self.created is not None and bool(created) != self.created):
            return None
        if self.when is not None and not self.when(instance):
            return None
        data = self.data(instance) if self.data else {"model": _label(self.sender), "pk": instance.pk}
        if not self.data:
            data["created"] = bool(created)
        return data, str(self.key(instance)) if self.key else ""


class on_delete(_SignalSource):  # noqa: N801
    """An instance of ``model`` was deleted. ``data`` and ``key`` are read before it is gone."""

    kind = "delete"
    signal = model_signals.post_delete

    def __init__(self, model, *, when=None, data=None, key=None):
        super().__init__()
        self.sender, self.when, self.data, self.key = model, when, data, key

    def describe(self) -> str:
        return f"delete of {_label(self.sender)}"

    def event(self, instance=None, **kwargs):
        if self.when is not None and not self.when(instance):
            return None
        data = self.data(instance) if self.data else {"model": _label(self.sender), "pk": instance.pk}
        return data, str(self.key(instance)) if self.key else ""


class on_signal(_SignalSource):  # noqa: N801
    """Any Django signal, yours included.

    ``data``, ``when`` and ``key`` take the signal's keyword arguments
    (``sender`` among them): ``on_signal(order_paid, data=lambda order, **kw: {"pk": order.pk})``.
    """

    kind = "signal"

    def __init__(self, signal, *, sender=None, when=None, data=None, key=None):
        super().__init__()
        self.signal, self.sender, self.when, self.data, self.key = signal, sender, when, data, key

    def describe(self) -> str:
        return f"signal {getattr(self.signal, '__name__', self.signal)!r}"

    def event(self, **kwargs):
        kwargs.pop("signal", None)
        if self.when is not None and not self.when(**kwargs):
            return None
        data = dict(self.data(**kwargs)) if self.data else {}
        return data, str(self.key(**kwargs)) if self.key else ""


class after(Source):  # noqa: N801
    """Another background run finished: chain one agent's work into the next.

    ``after("billing.clerk")``: a run of that agent (or graph) finished; ``after(wake="billing.inbox")``:
    a run that wake started finished. ``status``: the final statuses that count (``done``,
    ``interrupted``, ``error``, ``cancelled``, ``lost``).

    ``event.data``: ``run_id``, ``graph``, ``status``, ``thread_id``, ``error`` and ``summary`` (the
    run's last answer, cut to 2,000 characters). Each run wakes it once (its key is the run id).
    A run started by a wake passes its depth on, so wakes that wake each other stop at
    ``WAKE_MAX_DEPTH``.
    """

    kind = "after"

    def __init__(self, name: str | None = None, *, wake: str | None = None, status: Iterable[str] = ("done",)):
        if bool(name) == bool(wake):
            from llm_kit.core.errors import ConfigError

            raise ConfigError("after() takes an agent or graph name, or wake=, not both.")
        self.name, self.wake, self.status = name, wake, frozenset(status)
        self._fire: Callable | None = None
        self._uid = f"llm_kit.wakes:{id(self)}"

    def describe(self) -> str:
        return f"after {self.name or 'wake ' + self.wake}"

    def connect(self, fire) -> None:
        from llm_kit.background.signals import run_finished

        self._fire = fire
        run_finished.connect(self._receive, weak=False, dispatch_uid=self._uid)

    def disconnect(self) -> None:
        from llm_kit.background.signals import run_finished

        run_finished.disconnect(dispatch_uid=self._uid)
        self._fire = None

    def _receive(self, sender=None, run=None, status="", result=None, error="", **kwargs) -> None:
        fire = self._fire
        if fire is None or run is None or status not in self.status:
            return
        context = run.context or {}
        if self.name and run.graph != self.name:
            return
        if self.wake and context.get("wake") != self.wake:
            return
        depth = int(context.get("wake_depth", 0)) + 1 if context.get("wake") else 0
        data = {
            "run_id": str(run.pk),
            "graph": run.graph,
            "status": status,
            "thread_id": str(run.thread_id) if run.thread_id else None,
            "error": error or "",
            "summary": _summary(run),
        }
        fire(data=data, key=f"run:{run.pk}", depth=depth)


def _summary(run) -> str:
    """The run's last answer: the newest AI message on its thread, cut."""
    if run.thread_id is None:
        return ""
    try:
        from llm_kit.runtime.graphs import get_graph

        state = get_graph(run.graph).get_state(run.thread.config)
        for message in reversed((state.values or {}).get("messages") or []):
            if getattr(message, "type", "") == "ai" and message.content:
                text = message.content if isinstance(message.content, str) else str(message.content)
                return text[:2000]
    except Exception:  # noqa: BLE001 - a summary is a convenience
        logger.debug("No summary for run %s", run.pk, exc_info=True)
    return ""
