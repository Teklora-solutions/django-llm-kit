"""The ``after()`` source: another background run finished. Model and signal sources are the
Django app's (``llm_kit.wakes.sources``)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from typing import Any

from llm_kit.core.wakes.spec import Source

logger = logging.getLogger("llm_kit")

__all__ = ["after", "run_finished", "summary"]

_listeners: dict[str, after] = {}
_lock = threading.Lock()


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
        self._fire = fire
        with _lock:
            _listeners[self._uid] = self

    def disconnect(self) -> None:
        with _lock:
            _listeners.pop(self._uid, None)
        self._fire = None

    def _receive(self, sender=None, run=None, status="", result=None, error="", background=None, **kwargs) -> None:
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
            "summary": summary(run, background),
        }
        fire(data=data, key=f"run:{run.pk}", depth=depth)


def summary(run, background: Any = None) -> str:
    """The run's last answer: the newest AI message on its thread, cut. ``background``: the
    ``Background`` that ran it (default: the installed one)."""
    if run.thread_id is None:
        return ""
    try:
        from llm_kit.core.background.engine import default_background

        config = {"configurable": {"thread_id": str(run.thread_id)}}
        state = (background or default_background()).graph(run.graph).get_state(config)
        for message in reversed((state.values or {}).get("messages") or []):
            if getattr(message, "type", "") == "ai" and message.content:
                text = message.content if isinstance(message.content, str) else str(message.content)
                return text[:2000]
    except Exception:  # noqa: BLE001 - a summary is a convenience
        logger.debug("No summary for run %s", run.pk, exc_info=True)
    return ""


def run_finished(run: Any, status: str, result: Any = None, error: str = "", background: Any = None) -> None:
    """Tell every ``after()`` source a background run finished (the engine calls it)."""
    with _lock:
        listeners = list(_listeners.values())
    for listener in listeners:
        try:
            listener._receive(run=run, status=status, result=result, error=error, background=background)
        except Exception:  # noqa: BLE001 - one source mustn't stop the others
            logger.exception("Wake source %s failed for run %s", listener.describe(), run.pk)
