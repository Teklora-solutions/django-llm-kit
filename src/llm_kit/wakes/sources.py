"""Built-in sources: a model saved or deleted, any Django signal, another run finishing.

Each one is a ``Source`` like one you would write yourself. Model and signal sources work out
their ``data`` when the event happens (the object as it was then) and fire once the
transaction commits, so a wake never sees a save that was rolled back, and a wake that fails
never breaks the code that saved.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction
from django.db.models import signals as model_signals

from llm_kit.core.wakes.sources import after
from llm_kit.core.wakes.spec import Source

logger = logging.getLogger("llm_kit")

__all__ = ["after", "on_delete", "on_save", "on_signal"]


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
