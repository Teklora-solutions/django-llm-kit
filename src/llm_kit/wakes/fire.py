"""Firing a wake: the one path every source ends in (the logic is ``llm_kit.core.wakes.engine``).

``fire(name, data=..., key=...)`` saves a ``WakeLog`` row (the audit trail, and the idempotency
check: a second event with the same ``key`` is dropped), then decides whether and how to start
the run: switched off, too deep in a chain of wakes, over its budget or limit, no task this time,
thread busy. If it starts one, the run's ``context`` says which wake and event started it.

Failures in a row (events that fail, runs that end in ``error`` or ``lost``) are counted on the
wake's ``WakeState``; at ``WAKE_PAUSE_AFTER`` the wake is paused and ``wake_paused`` is sent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.dispatch import Signal
from django.utils import timezone

from llm_kit.core.wakes.engine import (
    ERROR,
    FANNED_OUT,
    LIMITED,
    PAUSED,
    PENDING,
    QUEUED,
    REFUSED,
    SKIPPED_BUSY,
    SKIPPED_TASK,
    STARTED,
    Wakes,
)
from llm_kit.core.wakes.spec import Source, WakeEvent, WakeSpec
from llm_kit.core.wakes.store import Duplicate

__all__ = [
    "ERROR",
    "FANNED_OUT",
    "LIMITED",
    "PAUSED",
    "PENDING",
    "QUEUED",
    "REFUSED",
    "SKIPPED_BUSY",
    "SKIPPED_TASK",
    "STARTED",
    "DjangoWakeStore",
    "DjangoWakes",
    "afire",
    "engine",
    "failed",
    "fire",
    "fire_from",
    "pause",
    "record_error",
    "resume",
    "spent_today",
    "state_for",
    "succeeded",
    "wake_paused",
]

wake_paused = Signal()
"""Sent when a wake is paused after ``WAKE_PAUSE_AFTER`` failures in a row: ``wake`` (its name),
``state`` (the ``WakeState``) and ``reason``. The ``wake_paused`` alert kind reports it too."""


class DjangoWakeStore:
    """``llm_kit.core.wakes.WakeStore`` on the ``WakeLog`` and ``WakeState`` models."""

    def add_log(self, **fields: Any):
        from llm_kit.models import WakeLog

        try:
            with transaction.atomic():
                return WakeLog.objects.create(**fields)
        except IntegrityError:
            if not fields.get("key"):
                raise
            raise Duplicate(fields["key"]) from None

    def save_log(self, log, *, outcome: str, error: str, run: Any, tenant: str) -> None:
        log.outcome, log.error, log.run, log.tenant = outcome, error, run, tenant
        log.save(update_fields=["outcome", "error", "run", "tenant"])

    def count_started(self, wake: str, outcomes: tuple[str, ...], since: datetime) -> int:
        from llm_kit.models import WakeLog

        return WakeLog.objects.filter(wake=wake, outcome__in=outcomes, received_at__gte=since).count()

    def get_state(self, wake: str):
        from llm_kit.models import WakeState

        return WakeState.objects.filter(wake=wake).first()

    def states(self, wakes: list[str]) -> dict:
        from llm_kit.models import WakeState

        return {s.wake: s for s in WakeState.objects.filter(wake__in=wakes)}

    def ensure_state(self, wake: str, **defaults: Any):
        from llm_kit.models import WakeState

        state, _ = WakeState.objects.get_or_create(wake=wake, defaults=defaults)
        return state

    def update_state(self, wake: str, *, expect: dict[str, Any] | None = None, **changes: Any) -> bool:
        from llm_kit.models import WakeState

        rows = WakeState.objects.filter(wake=wake)
        for name, value in (expect or {}).items():
            rows = rows.filter(**({f"{name}__isnull": True} if value is None else {name: value}))
        return bool(rows.update(**changes))

    def add_failure(self, wake: str) -> int:
        from llm_kit.models import WakeState

        self.ensure_state(wake)
        WakeState.objects.filter(wake=wake).update(failures=F("failures") + 1)
        return WakeState.objects.get(wake=wake).failures

    def tick_all(self, at: datetime) -> None:
        from llm_kit.models import WakeState

        WakeState.objects.update(ticked_at=at)

    def last_tick(self) -> datetime | None:
        from llm_kit.models import WakeState

        return WakeState.objects.aggregate(last=Max("ticked_at"))["last"]


class DjangoWakes(Wakes):
    def __init__(self) -> None:
        super().__init__(DjangoWakeStore())

    def now(self) -> datetime:
        return timezone.now()

    def local_now(self) -> datetime:
        return timezone.localtime()

    def refusals(self) -> tuple[type[BaseException], ...]:
        from django.core.exceptions import ObjectDoesNotExist

        return (*super().refusals(), ObjectDoesNotExist)  # ObjectDoesNotExist: act_as names no user

    def owner(self, user: Any, tenant: Any):
        from llm_kit.runtime import access

        return access.owner_for(user, tenant=tenant)

    def identity(self, spec: WakeSpec, event: WakeEvent, target: Any) -> tuple[Any, Any]:
        from django.contrib.auth import get_user_model

        from llm_kit.runtime.access import Owner

        if isinstance(target, Owner):
            user, tenant = target.user, target.tenant
        else:
            user, tenant = super().identity(spec, event, target)
        if isinstance(user, str):
            model = get_user_model()
            user = model.objects.get(**{model.USERNAME_FIELD: user})
        return user, tenant

    def open_thread(self, spec: WakeSpec, key: str, owner: Any, title: str):
        from llm_kit.runtime.threads import open_thread

        user = owner.user if owner.is_authenticated else None
        return open_thread(spec.target, key=key, user=user, tenant=owner.tenant_id, title=title)

    def new_thread(self, spec: WakeSpec, task: str, owner: Any):
        from llm_kit.models import Thread

        user = owner.user if owner.is_authenticated else None
        return Thread.objects.create(graph=spec.target, user=user, tenant=owner.tenant_id, title=task[:255])

    def busy(self, thread: Any) -> bool:
        from llm_kit import background
        from llm_kit.background.service import _at_interrupt

        if background.active_run(thread) is not None or background.waiting_runs(thread).exists():
            return True
        return _at_interrupt(thread)

    def start_run(self, spec: WakeSpec, task: str, thread: Any, owner: Any, *, queue: bool, context: dict):
        from llm_kit import agents, background

        user = owner.user if owner.is_authenticated else None
        if spec.is_agent:
            return agents.start(
                spec.target,
                task,
                user=user,
                tenant=owner.tenant,
                thread=thread,
                model=spec.model,
                queue=queue,
                context=context,
                behind_interrupt=queue,
            )
        if thread is None:
            thread = self.new_thread(spec, task, owner)
        payload = {"message": task, **({"model": spec.model} if spec.model else {})}
        return background.start(thread, payload, owner, queue=queue, context=context, behind_interrupt=queue)

    def spent_today(self, name: str) -> Decimal:
        from django.db.models import Sum

        from llm_kit.models import BackgroundRun, LLMRun

        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        runs = BackgroundRun.objects.filter(context__wake=name, created_at__gte=start).values("id")
        total = LLMRun.objects.filter(run_id__in=runs).aggregate(total=Sum("cost"))["total"]
        return total or Decimal(0)

    def paused(self, name: str, state: Any, reason: str) -> None:
        wake_paused.send_robust(sender=type(state), wake=name, state=state, reason=reason)
        super().paused(name, state, reason)

    async def afire(self, name: str, data: dict[str, Any] | None = None, **kwargs: Any):
        return await sync_to_async(self.fire)(name, data, **kwargs)

    def load_states(self, now: datetime) -> dict:
        from llm_kit.wakes import ticker

        return ticker.ensure_states(now)  # looked up each time: tests replace it


engine = DjangoWakes()


def fire(
    name: str,
    data: dict[str, Any] | None = None,
    *,
    key: str = "",
    at: datetime | None = None,
    depth: int = 0,
    source: str = "manual",
):
    """Wake ``name`` now and return its ``WakeLog`` row, or ``None`` when ``key`` was seen before.

    The row's ``outcome`` says what happened (``started``, ``queued``, ``fanned_out``,
    ``skipped_busy``, ``skipped_task``, ``paused``, ``limited``, ``refused``, ``error``) and
    ``run`` is the run it started. Call it from anything that should wake an agent: a queue
    consumer, a mail poller, a command. ``data`` is a small JSON object (ids, not records);
    ``key`` makes repeats harmless.
    Raises ``UnknownWake``, and ``ValueError`` for ``data`` that isn't a small JSON object.
    """
    return engine.fire(name, data, key=key, at=at, depth=depth, source=source)


async def afire(name: str, data: dict[str, Any] | None = None, **kwargs):
    return await engine.afire(name, data, **kwargs)


def fire_from(name: str, source: Source) -> Callable[..., Any]:
    """The ``fire`` a source is connected with: it never raises into the code that triggered it."""
    return engine.fire_from(name, source)


def record_error(name: str, source: str, error: str):
    """A source failed before it had an event (a poll that raised): log it and count it."""
    return engine.record_error(name, source, error)


def spent_today(name: str) -> Decimal:
    """USD recorded today for the runs wake ``name`` started (their subagents included)."""
    return engine.spent_today(name)


def state_for(name: str):
    return engine.state_for(name)


def failed(name: str, reason: str) -> None:
    """Count a failure of wake ``name``; at ``WAKE_PAUSE_AFTER`` in a row, pause it."""
    engine.failed(name, reason)


def succeeded(name: str) -> None:
    engine.succeeded(name)


def resume(name: str) -> None:
    """Switch a paused wake back on (the admin's *Resume*), its failure count reset."""
    engine.resume(name)


def pause(name: str, reason: str = "Paused in the admin.") -> None:
    engine.pause(name, reason)
