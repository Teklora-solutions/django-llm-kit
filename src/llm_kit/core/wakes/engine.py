"""Firing wakes and the ticker, on any ``WakeStore``.

``fire(name, data=..., key=...)`` keeps the event (the audit trail, and the idempotency check: a
second event with the same ``key`` is dropped), then decides whether and how to start the run:
switched off, too deep in a chain of wakes, over its budget or limit, no task this time, thread
busy. If it starts one, the run's ``context`` says which wake and event started it.

Failures in a row (events that fail, runs that end in ``error`` or ``lost``) are counted on the
wake's state; at ``WAKE_PAUSE_AFTER`` the wake is paused and ``on_paused`` is told.

``tick()`` fires every schedule slot that is due and runs poll sources: call it every minute.
Any number of tickers may run at once: each wake's due slots are claimed by one of them (a
compare-and-set on its state), and a slot's key is its time, so it fires once. A wake declared
for the first time starts counting from now: a deploy never fires a backlog.

``Wakes`` holds the logic; what differs between frameworks (where events and state are kept,
who a run acts for, how it starts) is a method to override. The Django app's is
``llm_kit.wakes.fire.DjangoWakes``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from llm_kit.core import config as settings
from llm_kit.core.wakes.schedules import PollSource, Timed, default_timezone, parse_schedule, timed_sources
from llm_kit.core.wakes.spec import Source, WakeEvent, WakeSpec, all_wakes, get_wake
from llm_kit.core.wakes.store import Duplicate, MemoryWakeStore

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
    "Wakes",
    "default_wakes",
    "fire",
    "fire_from",
    "set_default_wakes",
]

logger = logging.getLogger("llm_kit")

# An event's outcome
PENDING, STARTED, QUEUED, FANNED_OUT = "pending", "started", "queued", "fanned_out"
SKIPPED_BUSY, SKIPPED_TASK, PAUSED, LIMITED = "skipped_busy", "skipped_task", "paused", "limited"
REFUSED, ERROR = "refused", "error"


class _Stop(Exception):
    def __init__(self, outcome: str, message: str = ""):
        super().__init__(message)
        self.outcome, self.message = outcome, message


def _call(value: Any, event: WakeEvent) -> Any:
    return value(event) if callable(value) else value


def schedule_of(spec: WakeSpec, state: Any = None) -> list[Timed]:
    """The wake's timed sources: an override (``state.schedule_override``) in place of its schedules."""
    timed = timed_sources(spec.sources)
    override = (getattr(state, "schedule_override", "") or "").strip()
    if not override:
        return timed
    try:
        replaced = parse_schedule(override)
    except Exception:  # noqa: BLE001 - checked when saved; a bad row mustn't stop the ticker
        logger.warning("Wake %s: ignoring the schedule override %r", spec.name, override)
        return timed
    return [s for s in timed if isinstance(s, PollSource)] + [replaced]


def next_slot(sources: list[Timed], after: datetime) -> datetime | None:
    found = [n for s in sources if (n := s.next_after(after)) is not None]
    return min(found) if found else None


class Wakes:
    """Wakes whose events and state are kept in ``store`` (default: in memory), starting runs on
    ``background`` (a ``llm_kit.core.background.Background``; default: the installed one) in
    ``threads`` (a ``Threads``, for standing and keyed threads).

    ``on_paused``: functions called as ``fn(wake=, state=, reason=)`` when failures pause a wake.
    Runs that ``background`` finishes are counted (failures in a row) and passed to ``after()``
    sources."""

    def __init__(
        self,
        store: Any = None,
        *,
        background: Any = None,
        threads: Any = None,
        on_paused: list[Callable[..., None]] | None = None,
    ) -> None:
        self.store = store if store is not None else MemoryWakeStore()
        self._background = background
        self.threads = threads
        self.on_paused = list(on_paused or [])
        self._own_threads: Any = None
        if background is not None:
            background.on_finished.append(self.run_finished)

    # ================================================================== hooks

    @property
    def background(self) -> Any:
        if self._background is None:
            from llm_kit.core.background.engine import default_background

            return default_background()
        return self._background

    @property
    def thread_service(self) -> Any:
        """``threads``, else the background's thread store, else threads in memory."""
        from llm_kit.core.threads import Threads

        if self.threads is not None:
            return self.threads
        if getattr(self.background, "threads", None) is not None:
            return Threads(self.background.threads)
        if self._own_threads is None:
            self._own_threads = Threads()
        return self._own_threads

    def now(self) -> datetime:
        return datetime.now(UTC)

    def local_now(self) -> datetime:
        """Now in the local time zone: ``{date}``/``{now}`` in tasks, and when a day's budget starts."""
        return datetime.now(default_timezone())

    def refusals(self) -> tuple[type[BaseException], ...]:
        """Errors that refuse an event (``refused``) rather than fail it (``error``)."""
        from llm_kit.core.agents.spec import UnknownAgent
        from llm_kit.core.errors import BadRequest, BudgetExceeded, UnknownGraph
        from llm_kit.core.threads import NotAllowed

        return (BudgetExceeded, UnknownAgent, UnknownGraph, BadRequest, NotAllowed, ValueError, LookupError)

    def owner(self, user: Any, tenant: Any) -> Any:
        """Who a run acts for, from ``act_as``/``tenant`` (or a fan-out target)."""
        from llm_kit.core.threads import Owner

        if isinstance(user, Owner):
            return user
        return Owner(user=user, tenant=tenant)

    def identity(self, spec: WakeSpec, event: WakeEvent, target: Any) -> tuple[Any, Any]:
        """(user, tenant) for one run: the fan-out target's, else ``act_as`` / ``tenant``."""
        from llm_kit.core.threads import Owner

        if target is None:
            return _call(spec.act_as, event), _call(spec.tenant, event)
        if isinstance(target, Owner):
            return target.user, target.tenant
        if isinstance(target, (tuple, list)) and len(target) == 2:
            return target[0], target[1]
        return target, _call(spec.tenant, event)

    def open_thread(self, spec: WakeSpec, key: str, owner: Any, title: str) -> Any:
        from llm_kit.core.threads import Owner

        user = Owner(user=owner.user) if owner.is_authenticated else Owner()
        return self.thread_service.open(spec.target, key=key, owner=user, tenant=owner.tenant_id, title=title)

    def new_thread(self, spec: WakeSpec, task: str, owner: Any) -> Any:
        from llm_kit.core.threads import ThreadRecord

        record = ThreadRecord(
            graph=spec.target, user_id=owner.user_id or None, tenant=owner.tenant_id, title=task[:255]
        )
        return self.thread_service.store.create(record)

    def busy(self, thread: Any) -> bool:
        """A run in progress or waiting, or a question a person hasn't answered yet."""
        bg = self.background
        if bg.active_run(thread) is not None or bg.waiting_runs(thread):
            return True
        return bg.at_interrupt(thread)

    def start_run(self, spec: WakeSpec, task: str, thread: Any, owner: Any, *, queue: bool, context: dict) -> Any:
        """Start the run (an agent's or a graph's: both are graphs to the background)."""
        if thread is None:
            thread = self.new_thread(spec, task, owner)
        payload = {"message": task, **({"model": spec.model} if spec.model else {})}
        return self.background.start(thread, payload, owner, queue=queue, context=context, behind_interrupt=queue)

    def spent_today(self, name: str) -> Decimal:
        """USD recorded today for the runs wake ``name`` started (calls tagged with the wake)."""
        from llm_kit.core.observability.spend import SpendKey, spend

        return spend.spent(SpendKey(scope="wake", scope_id=name, period="day"))

    def paused(self, name: str, state: Any, reason: str) -> None:
        for fn in self.on_paused:
            try:
                fn(wake=name, state=state, reason=reason)
            except Exception:
                logger.exception("on_paused %r failed for wake %s", fn, name)

    # ================================================================== firing

    def fire(
        self,
        name: str,
        data: dict[str, Any] | None = None,
        *,
        key: str = "",
        at: datetime | None = None,
        depth: int = 0,
        source: str = "manual",
    ) -> Any:
        """Wake ``name`` now and return its event, or ``None`` when ``key`` was seen before.

        The event's ``outcome`` says what happened (``started``, ``queued``, ``fanned_out``,
        ``skipped_busy``, ``skipped_task``, ``paused``, ``limited``, ``refused``, ``error``) and
        ``run`` is the run it started. ``data`` is a small JSON object (ids, not records); ``key``
        makes repeats harmless. Raises ``UnknownWake``, and ``ValueError`` for ``data`` that
        isn't a small JSON object."""
        from llm_kit.core.hooks import check_context

        spec = get_wake(name)
        event = WakeEvent(
            wake=name,
            source=source,
            data=check_context(data),
            key=str(key or "")[:255],
            at=at or self.now(),
            depth=int(depth),
        )
        log = self._record(spec, event)
        if log is None:
            return None
        try:
            self._check(spec, event)
            targets = self._targets(spec, event)
        except _Stop as stop:
            return self._finish(spec, log, outcome=stop.outcome, error=stop.message)
        except Exception as e:  # noqa: BLE001 - recorded on the event; a wake never breaks its caller
            logger.exception("Wake %s failed", name)
            return self._finish(spec, log, outcome=ERROR, error=f"{type(e).__name__}: {e}")
        if targets is None:
            return self._run_one(spec, event, log, None)
        outcomes = [self._run_one(spec, event, self._child(spec, event, log), t).outcome for t in targets]
        self._finish(spec, log, outcome=FANNED_OUT)
        if ERROR in outcomes:
            self.failed(name, f"{outcomes.count(ERROR)} of {len(outcomes)} fanned-out runs failed to start")
        return log

    async def afire(self, name: str, data: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        return await self.background.call(self.fire, name, data, **kwargs)

    def record_error(self, name: str, source: str, error: str) -> Any:
        """A source failed before it had an event (a poll that raised): log it and count it."""
        spec = get_wake(name)
        log = self.store.add_log(wake=name, source=source, at=self.now(), outcome=PENDING)
        return self._finish(spec, log, outcome=ERROR, error=error)

    def _record(self, spec: WakeSpec, event: WakeEvent) -> Any:
        try:
            log = self.store.add_log(
                wake=spec.name,
                source=event.source,
                key=event.key,
                data=event.data,
                at=event.at,
                depth=event.depth,
                outcome=PENDING,
            )
        except Duplicate:
            logger.info("Wake %s: event %r was already handled", spec.name, event.key)
            return None
        event.id = log.pk
        return log

    def _child(self, spec: WakeSpec, event: WakeEvent, parent: Any) -> Any:
        return self.store.add_log(
            wake=spec.name,
            source=event.source,
            data=event.data,
            at=event.at,
            depth=event.depth,
            outcome=PENDING,
            parent=parent,
        )

    def _check(self, spec: WakeSpec, event: WakeEvent) -> None:
        """Whether this wake may start anything now (before working out a task or targets)."""
        if not spec.enabled:
            raise _Stop(PAUSED, "Switched off in code (enabled=False).")
        state = self.store.get_state(spec.name)
        if state is not None and not state.enabled:
            raise _Stop(PAUSED, state.paused_reason or "Paused.")
        limit = int(settings.get("WAKE_MAX_DEPTH"))
        if event.depth > limit:
            raise _Stop(REFUSED, f"Woken {event.depth} times in a row (WAKE_MAX_DEPTH={limit}): stopped a loop.")
        self._check_budget(spec)

    def _targets(self, spec: WakeSpec, event: WakeEvent) -> list | None:
        if spec.for_each is None:
            return None
        return list(spec.for_each(event) or ())

    def _run_one(self, spec: WakeSpec, event: WakeEvent, log: Any, target: Any) -> Any:
        try:
            self._check_limit(spec)
            run = self._start(spec, event, target)
        except _Stop as stop:
            return self._finish(spec, log, outcome=stop.outcome, error=stop.message)
        except Exception as e:  # noqa: BLE001 - recorded on the event; a wake never breaks its caller
            logger.exception("Wake %s failed to start a run", spec.name)
            return self._finish(spec, log, outcome=ERROR, error=f"{type(e).__name__}: {e}")
        outcome = QUEUED if run.status == "waiting" else STARTED
        return self._finish(spec, log, outcome=outcome, run=run, tenant=run.tenant)

    def _finish(
        self, spec: WakeSpec, log: Any, *, outcome: str, error: str = "", run: Any = None, tenant: Any = None
    ) -> Any:
        run = run if run is not None else getattr(log, "run", None)
        tenant = tenant if tenant is not None else getattr(log, "tenant", "")
        self.store.save_log(log, outcome=outcome, error=error[:500], run=run, tenant=tenant or "")
        if log.parent_id is None:
            self._note(spec.name, outcome, error)
        return log

    def _start(self, spec: WakeSpec, event: WakeEvent, target: Any) -> Any:
        from llm_kit.core.background.engine import RunBusy

        task = self._task(spec, event)
        if not task:
            raise _Stop(SKIPPED_TASK, "The task was empty: nothing to do this time.")
        try:
            user, tenant = self.identity(spec, event, target)
            owner = self.owner(user, tenant)
            thread = self._thread(spec, event, owner)
            queue = spec.busy == "queue"
            if thread is not None and not queue and self.busy(thread):
                raise _Stop(SKIPPED_BUSY, "The thread already has a run.")
            context = {
                **dict(_call(spec.context, event) or {}),
                "wake": spec.name,
                "wake_event": event.id,
                "wake_depth": event.depth,
            }
            return self.start_run(spec, task, thread, owner, queue=queue, context=context)
        except RunBusy as e:
            raise _Stop(SKIPPED_BUSY, "The thread already has a run.") from e
        except self.refusals() as e:
            raise _Stop(REFUSED, f"{type(e).__name__}: {e}") from e

    def _task(self, spec: WakeSpec, event: WakeEvent) -> str:
        if callable(spec.task):
            out = spec.task(event)
            return "" if out is None else str(out).strip()
        now = self.local_now()
        try:
            return spec.task.format(
                event=event, data=event.data, date=now.date().isoformat(), now=now.isoformat()
            ).strip()
        except (KeyError, IndexError, AttributeError) as e:
            raise _Stop(REFUSED, f"The task template needs {e}, which this event doesn't have.") from e

    def _thread(self, spec: WakeSpec, event: WakeEvent, owner: Any) -> Any:
        """The thread to run in, or None for a new one.

        A standing thread is one per wake, user and tenant: a run never lands in a thread that
        belongs to someone else."""
        if spec.thread == "new":
            return None
        if spec.thread == "standing":
            key = f"wake:{spec.name}" + (f":u{owner.user_id}" if owner.is_authenticated else "")
        else:
            key = str(_call(spec.thread, event) or "")
        if not key:
            return None
        return self.open_thread(spec, key, owner, f"Woken by {spec.name}"[:255])

    # ================================================================== budget and limit

    def _check_budget(self, spec: WakeSpec) -> None:
        if spec.budget is None:
            return
        spent = self.spent_today(spec.name)
        if spent >= Decimal(str(spec.budget)):
            raise _Stop(REFUSED, f"Over its budget: ${spent:.4f} of ${spec.budget} today.")

    def _check_limit(self, spec: WakeSpec) -> None:
        if spec.limit is None:
            return
        runs, seconds = spec.limit
        since = self.now() - timedelta(seconds=seconds)
        started = self.store.count_started(spec.name, (STARTED, QUEUED), since)
        if started >= runs:
            raise _Stop(LIMITED, f"Started {started} runs in the last {seconds} s (limit {runs}).")

    # ================================================================== state: last outcome, failures

    def state_for(self, name: str) -> Any:
        return self.store.ensure_state(name)

    def _note(self, name: str, outcome: str, error: str = "") -> None:
        self.state_for(name)
        fields: dict[str, Any] = {"last_outcome": outcome}
        if outcome in (STARTED, QUEUED, FANNED_OUT):
            fields["last_fired_at"] = self.now()
        self.store.update_state(name, **fields)
        if outcome == ERROR:
            self.failed(name, error or "an event failed")

    def failed(self, name: str, reason: str) -> None:
        """Count a failure of wake ``name``; at ``WAKE_PAUSE_AFTER`` in a row, pause it."""
        failures = self.store.add_failure(name)
        after = int(settings.get("WAKE_PAUSE_AFTER") or 0)
        if not after or failures < after:
            return
        state = self.store.get_state(name)
        if state is None or not state.enabled:
            return
        why = f"Paused after {failures} failures in a row; the last: {reason}"[:300]
        paused = self.store.update_state(
            name, expect={"enabled": True}, enabled=False, paused_by="failures", paused_reason=why, paused_at=self.now()
        )
        if paused:  # only the process whose change took effect tells anyone
            logger.warning("Wake %s: %s", name, why)
            self.paused(name, self.store.get_state(name), why)

    def succeeded(self, name: str) -> None:
        state = self.store.get_state(name)
        if state is not None and state.failures:
            self.store.update_state(name, failures=0)

    def resume(self, name: str) -> None:
        """Switch a paused wake back on, its failure count reset."""
        self.state_for(name)
        self.store.update_state(name, enabled=True, paused_by="", paused_reason="", paused_at=None, failures=0)

    def pause(self, name: str, reason: str = "Paused.") -> None:
        self.state_for(name)
        self.store.update_state(
            name, enabled=False, paused_by="admin", paused_reason=reason[:300], paused_at=self.now()
        )

    def run_finished(self, run: Any = None, status: str = "", result: Any = None, error: str = "", **kw: Any) -> None:
        """A background run finished: count it for the wake that started it, and tell ``after()``."""
        from llm_kit.core.wakes.sources import run_finished

        name = (getattr(run, "context", None) or {}).get("wake")
        if name:
            if status in ("error", "lost"):
                self.failed(name, f"run {run.pk} ended {status}" + (f": {error}" if error else ""))
            elif status in ("done", "interrupted"):
                self.succeeded(name)
        run_finished(run, status, result, error, self.background)

    # ================================================================== the ticker

    def load_states(self, now: datetime) -> dict:
        """The states ``tick`` works from (a hook: tests make a stale one)."""
        return self.ensure_states(now)

    def ensure_states(self, now: datetime | None = None) -> dict:
        """A state for every declared wake, by name; a new timed wake counts from ``now``."""
        now = now or self.now()
        specs = all_wakes()
        states = self.store.states([w.name for w in specs])
        for spec in specs:
            state = states.get(spec.name)
            sources = schedule_of(spec, state)
            if state is None:
                states[spec.name] = self.store.ensure_state(
                    spec.name, checked_until=now if sources else None, next_at=next_slot(sources, now)
                )
            elif sources and state.checked_until is None:  # a schedule added to a wake that had none
                self.store.update_state(
                    spec.name, expect={"checked_until": None}, checked_until=now, next_at=next_slot(sources, now)
                )
                states[spec.name] = self.store.get_state(spec.name)
            elif not sources and state.next_at is not None:  # its schedule was removed
                self.store.update_state(spec.name, next_at=None, checked_until=None)
                states[spec.name] = self.store.get_state(spec.name)
        return states

    def reschedule(self, state: Any, now: datetime | None = None) -> None:
        """Start the wake's schedule again from ``now`` (after its override changed)."""
        from llm_kit.core.wakes.spec import _registry

        now = now or self.now()
        spec = _registry.get(state.wake)
        sources = schedule_of(spec, state) if spec else []
        nxt = next_slot(sources, now) if sources else None
        self.store.update_state(state.wake, checked_until=now if sources else None, next_at=nxt)
        state.checked_until, state.next_at = (now if sources else None), nxt

    def tick(self, now: datetime | None = None) -> list:
        """Fire every due schedule slot and run due poll sources. Returns the events made."""
        now = now or self.now()
        states = self.load_states(now)
        self.store.tick_all(now)
        late_after = timedelta(seconds=float(settings.get("WAKE_LATE_AFTER")))
        made: list = []
        for spec in all_wakes():
            state = states.get(spec.name)
            if state is None or not state.enabled or state.next_at is None or state.next_at > now:
                continue
            sources = schedule_of(spec, state)
            since = state.checked_until or now
            claimed = self.store.update_state(
                spec.name,
                expect={"next_at": state.next_at, "checked_until": state.checked_until},
                checked_until=now,
                next_at=next_slot(sources, now),
            )
            if not claimed:  # another ticker has it
                continue
            for source in sources:
                if isinstance(source, PollSource):
                    if source.slots(since, now):
                        made += self._poll(spec, source, state.last_polled_at, now)
                else:
                    made += self._fire_slots(spec, source, source.due(source.slots(since, now), now, late_after))
        return made

    def _fire_slots(self, spec: WakeSpec, source: Timed, slots: list[datetime]) -> list:
        fire = self.fire_from(spec.name, source)
        made = []
        for slot in slots:
            log = fire(data={"slot": slot.isoformat()}, key=f"schedule:{slot.isoformat()}", at=slot)
            if log is not None:
                made.append(log)
        return made

    def _poll(self, spec: WakeSpec, source: PollSource, since: datetime | None, now: datetime) -> list:
        try:
            items = list(source.poll(since) or ())
        except Exception as e:  # noqa: BLE001 - recorded on the wake, and counted as a failure
            logger.exception("Wake %s: %s failed", spec.name, source.describe())
            return [self.record_error(spec.name, source.kind, f"{type(e).__name__}: {e}")]
        self.store.update_state(spec.name, last_polled_at=now)
        fire = self.fire_from(spec.name, source)
        made = []
        for item in items:
            data, key = item if isinstance(item, tuple) else (item, "")
            log = fire(data=data, key=str(key or ""), at=now)
            if log is not None:
                made.append(log)
        return made

    def fire_from(self, name: str, source: Source) -> Callable[..., Any]:
        """The ``fire`` a source is connected with: it never raises into the code that triggered it."""

        def fire_source(data=None, key: str = "", at=None, depth: int = 0):
            try:
                return self.fire(name, data, key=key, at=at, depth=depth, source=source.kind)
            except Exception:  # noqa: BLE001 - e.g. a model save must not fail because a wake did
                logger.exception("Wake %s: an event from %s was dropped", name, source.describe())
                return None

        return fire_source

    def last_tick(self) -> datetime | None:
        return self.store.last_tick()

    def needs_ticker(self) -> list[str]:
        """Declared wakes that only the ticker can fire (schedules, polls)."""
        return [w.name for w in all_wakes() if w.enabled and timed_sources(w.sources)]


_default: Wakes | None = None


def set_default_wakes(wakes: Wakes | None) -> None:
    """The ``Wakes`` that sources fire into (the Django app installs its own)."""
    global _default
    _default = wakes


def default_wakes() -> Wakes:
    global _default
    if _default is None:
        _default = Wakes()
    return _default


def fire(name: str, data: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    """``fire`` on the installed ``Wakes``."""
    return default_wakes().fire(name, data, **kwargs)


def fire_from(name: str, source: Source) -> Callable[..., Any]:
    """What a source is connected with when its wake is declared: it fires into whichever
    ``Wakes`` is installed when the event comes."""

    def fire_source(data=None, key: str = "", at=None, depth: int = 0):
        return default_wakes().fire_from(name, source)(data=data, key=key, at=at, depth=depth)

    return fire_source
