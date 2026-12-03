"""Firing a wake: the one path every source ends in.

``fire(name, data=..., key=...)`` saves a ``WakeLog`` row (the audit trail, and the idempotency
check: a second event with the same ``key`` is dropped), then decides whether and how to start
the run: switched off, too deep in a chain of wakes, over its budget or limit, no task this time,
thread busy. If it starts one, the run's ``context`` says which wake and event started it.

Failures in a row (events that fail, runs that end in ``error`` or ``lost``) are counted on the
wake's ``WakeState``; at ``WAKE_PAUSE_AFTER`` the wake is paused and ``wake_paused`` is sent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from django.db.models import F
from django.dispatch import Signal
from django.utils import timezone

from llm_kit.wakes.spec import Source, WakeEvent, WakeSpec, get_wake

logger = logging.getLogger("llm_kit")

# WakeLog.outcome
PENDING, STARTED, QUEUED, FANNED_OUT = "pending", "started", "queued", "fanned_out"
SKIPPED_BUSY, SKIPPED_TASK, PAUSED, LIMITED = "skipped_busy", "skipped_task", "paused", "limited"
REFUSED, ERROR = "refused", "error"

wake_paused = Signal()
"""Sent when a wake is paused after ``WAKE_PAUSE_AFTER`` failures in a row: ``wake`` (its name),
``state`` (the ``WakeState``) and ``reason``. The ``wake_paused`` alert kind reports it too."""


class _Stop(Exception):
    def __init__(self, outcome: str, message: str = ""):
        super().__init__(message)
        self.outcome, self.message = outcome, message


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
    from llm_kit.core.hooks import check_context

    spec = get_wake(name)
    event = WakeEvent(
        wake=name,
        source=source,
        data=check_context(data),
        key=str(key or "")[:255],
        at=at or timezone.now(),
        depth=int(depth),
    )
    log = _record(spec, event)
    if log is None:
        return None
    try:
        _check(spec, event)
        targets = _targets(spec, event)
    except _Stop as stop:
        return _finish(spec, log, outcome=stop.outcome, error=stop.message)
    except Exception as e:  # noqa: BLE001 - recorded on the row; a wake never breaks its caller
        logger.exception("Wake %s failed", name)
        return _finish(spec, log, outcome=ERROR, error=f"{type(e).__name__}: {e}")
    if targets is None:
        return _run_one(spec, event, log, None)
    outcomes = [_run_one(spec, event, _child(spec, event, log), target).outcome for target in targets]
    _finish(spec, log, outcome=FANNED_OUT)
    if ERROR in outcomes:
        failed(name, f"{outcomes.count(ERROR)} of {len(outcomes)} fanned-out runs failed to start")
    return log


async def afire(name: str, data: dict[str, Any] | None = None, **kwargs):
    return await sync_to_async(fire)(name, data, **kwargs)


def fire_from(name: str, source: Source) -> Callable[..., Any]:
    """The ``fire`` a source is connected with: it never raises into the code that triggered it."""

    def fire_source(data=None, key: str = "", at=None, depth: int = 0):
        try:
            return fire(name, data, key=key, at=at, depth=depth, source=source.kind)
        except Exception:  # noqa: BLE001 - e.g. a model save must not fail because a wake did
            logger.exception("Wake %s: an event from %s was dropped", name, source.describe())
            return None

    return fire_source


def record_error(name: str, source: str, error: str):
    """A source failed before it had an event (a poll that raised): log it and count it."""
    from llm_kit.models import WakeLog

    spec = get_wake(name)
    log = WakeLog.objects.create(wake=name, source=source, at=timezone.now(), outcome=PENDING)
    return _finish(spec, log, outcome=ERROR, error=error)


# ------------------------------------------------------------------ steps


def _record(spec: WakeSpec, event: WakeEvent):
    from llm_kit.models import WakeLog

    try:
        with transaction.atomic():
            log = WakeLog.objects.create(
                wake=spec.name,
                source=event.source,
                key=event.key,
                data=event.data,
                at=event.at,
                depth=event.depth,
                outcome=PENDING,
            )
    except IntegrityError:
        if not event.key:
            raise
        logger.info("Wake %s: event %r was already handled", spec.name, event.key)
        return None
    event.id = log.pk
    return log


def _child(spec: WakeSpec, event: WakeEvent, parent):
    from llm_kit.models import WakeLog

    return WakeLog.objects.create(
        wake=spec.name,
        source=event.source,
        data=event.data,
        at=event.at,
        depth=event.depth,
        outcome=PENDING,
        parent=parent,
    )


def _check(spec: WakeSpec, event: WakeEvent) -> None:
    """Whether this wake may start anything now (before working out a task or targets)."""
    from llm_kit import conf
    from llm_kit.models import WakeState

    if not spec.enabled:
        raise _Stop(PAUSED, "Switched off in code (enabled=False).")
    off = WakeState.objects.filter(wake=spec.name, enabled=False).values_list("paused_reason", flat=True).first()
    if off is not None:
        raise _Stop(PAUSED, off or "Paused.")
    limit = int(conf.get("WAKE_MAX_DEPTH"))
    if event.depth > limit:
        raise _Stop(REFUSED, f"Woken {event.depth} times in a row (WAKE_MAX_DEPTH={limit}): stopped a loop.")
    _check_budget(spec)


def _targets(spec: WakeSpec, event: WakeEvent) -> list | None:
    if spec.for_each is None:
        return None
    return list(spec.for_each(event) or ())


def _run_one(spec: WakeSpec, event: WakeEvent, log, target):
    try:
        _check_limit(spec)
        run = _start(spec, event, target)
    except _Stop as stop:
        return _finish(spec, log, outcome=stop.outcome, error=stop.message)
    except Exception as e:  # noqa: BLE001 - recorded on the row; a wake never breaks its caller
        logger.exception("Wake %s failed to start a run", spec.name)
        return _finish(spec, log, outcome=ERROR, error=f"{type(e).__name__}: {e}")
    log.run, log.tenant = run, run.tenant
    return _finish(spec, log, outcome=QUEUED if run.status == "waiting" else STARTED)


def _finish(spec: WakeSpec, log, *, outcome: str, error: str = ""):
    log.outcome, log.error = outcome, error[:500]
    log.save(update_fields=["outcome", "error", "run", "tenant"])
    if log.parent_id is None:
        _note(spec.name, outcome, error)
    return log


def _start(spec: WakeSpec, event: WakeEvent, target):
    from django.core.exceptions import ObjectDoesNotExist

    from llm_kit import agents, background
    from llm_kit.background import RunBusy
    from llm_kit.core.agents import UnknownAgent
    from llm_kit.core.errors import BadRequest, BudgetExceeded, UnknownGraph
    from llm_kit.runtime.access import NotAllowed

    task = _task(spec, event)
    if not task:
        raise _Stop(SKIPPED_TASK, "The task was empty: nothing to do this time.")
    try:
        user, tenant = _identity(spec, event, target)
        thread = _thread(spec, event, user, tenant)
        queue = spec.busy == "queue"
        if thread is not None and not queue and _busy(thread):
            raise _Stop(SKIPPED_BUSY, "The thread already has a run.")
        context = {
            **dict(_call(spec.context, event) or {}),
            "wake": spec.name,
            "wake_event": event.id,
            "wake_depth": event.depth,
        }
        if spec.is_agent:
            return agents.start(
                spec.target,
                task,
                user=user,
                tenant=tenant,
                thread=thread,
                model=spec.model,
                queue=queue,
                context=context,
                behind_interrupt=queue,
            )
        if thread is None:
            thread = _new_thread(spec, task, user, tenant)
        payload = {"message": task, **({"model": spec.model} if spec.model else {})}
        return background.start(
            thread, payload, user=user, tenant=tenant, queue=queue, context=context, behind_interrupt=queue
        )
    except RunBusy as e:
        raise _Stop(SKIPPED_BUSY, "The thread already has a run.") from e
    except (
        BudgetExceeded,
        UnknownAgent,
        UnknownGraph,
        BadRequest,
        NotAllowed,
        ObjectDoesNotExist,  # act_as names no user
        ValueError,  # e.g. the thread for that key runs another graph
        LookupError,
    ) as e:
        raise _Stop(REFUSED, f"{type(e).__name__}: {e}") from e


def _call(value: Any, event: WakeEvent) -> Any:
    return value(event) if callable(value) else value


def _task(spec: WakeSpec, event: WakeEvent) -> str:
    if callable(spec.task):
        out = spec.task(event)
        return "" if out is None else str(out).strip()
    now = timezone.localtime()
    try:
        return spec.task.format(event=event, data=event.data, date=now.date().isoformat(), now=now.isoformat()).strip()
    except (KeyError, IndexError, AttributeError) as e:
        raise _Stop(REFUSED, f"The task template needs {e}, which this event doesn't have.") from e


def _identity(spec: WakeSpec, event: WakeEvent, target):
    """(user, tenant) for one run: the fan-out target's, else ``act_as`` / ``tenant``."""
    from django.contrib.auth import get_user_model

    from llm_kit.runtime.access import Owner

    if target is None:
        user, tenant = _call(spec.act_as, event), _call(spec.tenant, event)
    elif isinstance(target, Owner):
        user, tenant = target.user, target.tenant
    elif isinstance(target, (tuple, list)) and len(target) == 2:
        user, tenant = target
    else:
        user, tenant = target, _call(spec.tenant, event)
    if isinstance(user, str):
        model = get_user_model()
        user = model.objects.get(**{model.USERNAME_FIELD: user})
    return user, tenant


def _thread(spec: WakeSpec, event: WakeEvent, user, tenant):
    """The thread to run in, or None for a new one.

    A standing thread is one per wake, user and tenant: a run never lands in a thread that
    belongs to someone else."""
    from llm_kit.runtime import access
    from llm_kit.runtime.threads import open_thread

    if spec.thread == "new":
        return None
    owner = access.owner_for(user, tenant=tenant)
    if spec.thread == "standing":
        key = f"wake:{spec.name}" + (f":u{owner.user.pk}" if owner.is_authenticated else "")
    else:
        key = str(_call(spec.thread, event) or "")
    if not key:
        return None
    return open_thread(
        spec.target,
        key=key,
        user=owner.user if owner.is_authenticated else None,
        tenant=owner.tenant_id,
        title=f"Woken by {spec.name}"[:255],
    )


def _new_thread(spec: WakeSpec, task: str, user, tenant):
    from llm_kit.models import Thread
    from llm_kit.runtime import access

    owner = access.owner_for(user, tenant=tenant)
    return Thread.objects.create(
        graph=spec.target,
        user=owner.user if owner.is_authenticated else None,
        tenant=owner.tenant_id,
        title=task[:255],
    )


def _busy(thread) -> bool:
    """A run in progress or waiting, or a question a person hasn't answered yet."""
    from llm_kit import background
    from llm_kit.background.service import _at_interrupt

    if background.active_run(thread) is not None or background.waiting_runs(thread).exists():
        return True
    return _at_interrupt(thread)


# ------------------------------------------------------------------ budget and limit


def spent_today(name: str) -> Decimal:
    """USD recorded today for the runs wake ``name`` started (their subagents included)."""
    from django.db.models import Sum

    from llm_kit.models import BackgroundRun, LLMRun

    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    runs = BackgroundRun.objects.filter(context__wake=name, created_at__gte=start).values("id")
    total = LLMRun.objects.filter(run_id__in=runs).aggregate(total=Sum("cost"))["total"]
    return total or Decimal(0)


def _check_budget(spec: WakeSpec) -> None:
    if spec.budget is None:
        return
    spent = spent_today(spec.name)
    if spent >= Decimal(str(spec.budget)):
        raise _Stop(REFUSED, f"Over its budget: ${spent:.4f} of ${spec.budget} today.")


def _check_limit(spec: WakeSpec) -> None:
    from llm_kit.models import WakeLog

    if spec.limit is None:
        return
    runs, seconds = spec.limit
    since = timezone.now() - timedelta(seconds=seconds)
    started = WakeLog.objects.filter(wake=spec.name, outcome__in=(STARTED, QUEUED), received_at__gte=since).count()
    if started >= runs:
        raise _Stop(LIMITED, f"Started {started} runs in the last {seconds} s (limit {runs}).")


# ------------------------------------------------------------------ state: last outcome, failures


def state_for(name: str):
    from llm_kit.models import WakeState

    state, _ = WakeState.objects.get_or_create(wake=name)
    return state


def _note(name: str, outcome: str, error: str = "") -> None:
    from llm_kit.models import WakeState

    state_for(name)
    fields: dict[str, Any] = {"last_outcome": outcome}
    if outcome in (STARTED, QUEUED, FANNED_OUT):
        fields["last_fired_at"] = timezone.now()
    WakeState.objects.filter(wake=name).update(**fields)
    if outcome == ERROR:
        failed(name, error or "an event failed")


def failed(name: str, reason: str) -> None:
    """Count a failure of wake ``name``; at ``WAKE_PAUSE_AFTER`` in a row, pause it."""
    from llm_kit import conf
    from llm_kit.models import WakeState

    state_for(name)
    WakeState.objects.filter(wake=name).update(failures=F("failures") + 1)
    after = int(conf.get("WAKE_PAUSE_AFTER") or 0)
    if not after:
        return
    state = WakeState.objects.get(wake=name)
    if state.failures < after or not state.enabled:
        return
    why = f"Paused after {state.failures} failures in a row; the last: {reason}"[:300]
    paused = WakeState.objects.filter(wake=name, enabled=True).update(
        enabled=False, paused_by="failures", paused_reason=why, paused_at=timezone.now()
    )
    if paused:  # only the process whose change took effect tells anyone
        state.refresh_from_db()
        logger.warning("Wake %s: %s", name, why)
        wake_paused.send_robust(sender=type(state), wake=name, state=state, reason=why)


def succeeded(name: str) -> None:
    from llm_kit.models import WakeState

    WakeState.objects.filter(wake=name, failures__gt=0).update(failures=0)


def resume(name: str) -> None:
    """Switch a paused wake back on (the admin's *Resume*), its failure count reset."""
    from llm_kit.models import WakeState

    state_for(name)
    WakeState.objects.filter(wake=name).update(enabled=True, paused_by="", paused_reason="", paused_at=None, failures=0)


def pause(name: str, reason: str = "Paused in the admin.") -> None:
    from llm_kit.models import WakeState

    state_for(name)
    WakeState.objects.filter(wake=name).update(
        enabled=False, paused_by="admin", paused_reason=reason[:300], paused_at=timezone.now()
    )
