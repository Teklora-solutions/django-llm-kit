"""Start, run, cancel and watch background runs.

A background run is a run of a thread's graph that does not belong to the request that
started it. It keeps going when that request ends; anyone allowed to use the thread can
watch it (a snapshot of where it is, then its events live) or cancel it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from django.utils import timezone

from llm_kit.core.observability.context import context as observability_context
from llm_kit.models import BackgroundRun, Thread
from llm_kit.models.runs import ACTIVE, FINISHED, MEDIA, WAITING
from llm_kit.runtime import access, runs

logger = logging.getLogger("llm_kit")

RUN_KEY = "__llm_kit_background_run"  # configurable: the background run a graph is running in
POLL = 1.0  # seconds between checks for a cancel asked for elsewhere
HEARTBEAT = 10.0  # seconds between heartbeats (RUN_LOST_AFTER must be well above it)
WATCH_CHECK = 5.0  # seconds a quiet watcher waits before checking the run is still going

_PAYLOAD_KEYS = ("message", "input", "resume", "model")


class RunBusy(Exception):
    """The thread already has a queued or running background run."""

    def __init__(self, run: BackgroundRun | None = None):
        self.run = run
        super().__init__("This thread already has a run in progress.")


def _clean_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """What is kept to run later: the run payload without anything the server sets."""
    out = {k: payload[k] for k in _PAYLOAD_KEYS if k in payload}
    extra = payload.get("config")
    if isinstance(extra, dict):
        config: dict[str, Any] = {}
        configurable = {k: v for k, v in dict(extra.get("configurable") or {}).items() if not str(k).startswith("__")}
        if configurable:
            config["configurable"] = configurable
        if "recursion_limit" in extra:
            config["recursion_limit"] = extra["recursion_limit"]
        if config:
            out["config"] = config
    return out


def _owner(owner: Any = None, *, user=None, tenant: Any = None) -> access.Owner:
    if isinstance(owner, access.Owner):
        return owner
    return access.owner_for(user, tenant=tenant)


# ------------------------------------------------------------------ starting


def active_run(thread: Thread) -> BackgroundRun | None:
    """The thread's queued or running background run (a lost one is marked so first)."""
    for run in BackgroundRun.objects.filter(thread=thread, status__in=ACTIVE):
        if not _is_lost(run):
            return run
        _mark_lost(run)
    return None


def waiting_runs(thread: Thread):
    """The runs waiting their turn on ``thread``, in the order they will start."""
    return BackgroundRun.objects.filter(thread=thread, status=WAITING).order_by("created_at")


def start(
    thread: Thread,
    payload: dict[str, Any],
    owner: Any = None,
    *,
    user=None,
    tenant: Any = None,
    queue: bool | None = None,
    links: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    behind_interrupt: bool = False,
) -> BackgroundRun:
    """Start a run of ``thread``'s graph in the background and return it at once.

    ``payload`` is the usual run payload (``message``, ``input``, ``resume``, ``model``,
    ``config``). The run acts for ``owner`` (an ``access.Owner``) or ``user``/``tenant``.
    A bad payload (``runs.BadRequest``) or a caller over budget (``BudgetExceeded``) is
    refused here, before anything starts.

    A thread runs one run at a time. When it is busy, the run is refused (``RunBusy``), or
    with ``queue=True`` (default ``LLM_KIT["RUN_QUEUE"]``) saved as ``waiting`` and started
    when the runs before it have finished, in order. A ``resume`` never waits: it answers the
    interrupt the thread is stopped at, and a queue doesn't move past an unanswered interrupt.

    ``behind_interrupt``: with ``queue``, a thread stopped at an interrupt counts as busy too, so
    this run waits until a person has answered (and that run has finished) instead of starting
    over the question. Wakes use it for their standing threads.

    ``context``: facts only the server knows, for the run hooks (``run.context`` in the worker): a
    small JSON object, saved with the run. No transport sets it from a request.

    ``links``: ``BackgroundRun`` fields linking a background subagent to the run that started it
    (set by the harness; see ``llm_kit.background.subagents``).
    """
    from llm_kit import conf
    from llm_kit.core.hooks import check_context

    owner = _owner(owner, user=user, tenant=tenant)
    payload = dict(payload or {})
    context = check_context(context)  # ValueError before anything is saved
    if queue is None:
        queue = bool(conf.get("RUN_QUEUE"))
    if "resume" in payload:
        queue = False
    runs.validate_choice(thread.graph, payload.get("model"))
    runs.build_input(payload)
    runs.build_config(thread, payload, owner=owner)  # budgets, the config's shape
    executor = str(conf.get("RUN_EXECUTOR"))
    from llm_kit.background import executors

    submit = executors.get_executor(executor)  # an unknown executor fails before the row exists
    fields = {
        "thread": thread,
        "graph": thread.graph,
        "payload": _clean_payload(payload),
        "user": owner.user if owner.is_authenticated else None,
        "session_key": "" if owner.is_authenticated else owner.visitor_id,
        "tenant": owner.tenant_id,
        "executor": executor,
        "context": context,
        **(links or {}),
    }
    busy = active_run(thread)
    if queue and (busy is not None or waiting_runs(thread).exists() or (behind_interrupt and _at_interrupt(thread))):
        return _enqueue(fields)
    if busy is not None:
        raise RunBusy(busy)
    try:
        with transaction.atomic():
            run = BackgroundRun.objects.create(**fields)
    except IntegrityError:  # another run started in between
        if queue:
            return _enqueue(fields)
        raise RunBusy(active_run(thread)) from None
    transaction.on_commit(lambda: submit(run.run_id))
    return run


def _enqueue(fields: dict) -> BackgroundRun:
    run = BackgroundRun.objects.create(**fields, status=WAITING)
    thread_id = run.thread_id
    # The run in front may have finished while this was saved: then nothing would move the queue.
    transaction.on_commit(lambda: advance(thread_id))
    return run


def advance(thread) -> BackgroundRun | None:
    """Start the thread's next waiting run if nothing runs there (and it isn't stopped at an
    interrupt). Called whenever a run finishes; call it yourself after a run you made without
    ``llm_kit.background`` (the views do). Returns the run started, if any."""
    from llm_kit import conf
    from llm_kit.background import executors

    thread_id = getattr(thread, "pk", thread)
    nxt = BackgroundRun.objects.filter(thread_id=thread_id, status=WAITING).order_by("created_at").first()
    if nxt is None:
        return None
    thread = Thread.objects.get(pk=thread_id)
    if active_run(thread) is not None or _at_interrupt(thread):
        return None
    executor = str(conf.get("RUN_EXECUTOR"))
    try:
        with transaction.atomic():
            moved = BackgroundRun.objects.filter(pk=nxt.pk, status=WAITING).update(status="queued", executor=executor)
    except IntegrityError:  # something else started on the thread first
        return None
    if not moved:  # cancelled, or moved by someone else
        return None
    nxt.status, nxt.executor = "queued", executor
    submit = executors.get_executor(executor)
    transaction.on_commit(lambda: submit(nxt.run_id))
    return nxt


def _at_interrupt(thread: Thread) -> bool:
    try:
        from llm_kit.runtime.graphs import get_graph

        return bool(get_graph(thread.graph).get_state(thread.config).interrupts)
    except Exception:
        logger.warning("Could not read the state of thread %s", thread.pk, exc_info=True)
        return False


def _finished(run: BackgroundRun) -> None:
    """After this process moved ``run`` to a final status (only the one whose change took
    effect calls this): ``run_finished``, and the next waiting run on its thread may start."""
    transaction.on_commit(lambda: _announce(run.pk))
    if run.thread_id is None:  # a media job: no queue to move
        return
    try:
        advance(run.thread_id)
    except Exception:
        logger.exception("Could not start the next run on thread %s", run.thread_id)


def _announce(run_pk) -> None:
    from llm_kit.background.signals import run_finished

    run = BackgroundRun.objects.select_related("thread").get(pk=run_pk)
    signals = [("run_finished", run_finished)]
    if run.kind == MEDIA:
        from llm_kit.media.signals import media_job_finished

        signals.append(("media_job_finished", media_job_finished))
    for name, signal in signals:
        result = run.result if run.status == "done" or name == "run_finished" else None
        for receiver, response in signal.send_robust(
            sender=BackgroundRun, run=run, status=run.status, result=result, error=run.error
        ):
            if isinstance(response, Exception):
                logger.error("%s receiver %r failed for run %s", name, receiver, run.run_id, exc_info=response)


async def astart(thread: Thread, payload: dict[str, Any], owner: Any = None, **kw) -> BackgroundRun:
    return await sync_to_async(start)(thread, payload, owner, **kw)


async def aadvance(thread) -> BackgroundRun | None:
    return await sync_to_async(advance)(thread)


# ------------------------------------------------------------------ running


def execute(run_id: str) -> None:
    """Run a queued background run to its end (what every executor calls)."""
    asyncio.run(_execute_in_own_context(run_id))


async def _execute_in_own_context(run_id: str) -> None:
    """The run's database work gets a thread of its own: outside a request, asgiref would queue
    it behind every other piece of sync code in the process on one shared thread."""
    from asgiref.sync import ThreadSensitiveContext
    from django.db import connections

    async with ThreadSensitiveContext():
        try:
            await aexecute(run_id)
        finally:
            await sync_to_async(connections.close_all)()  # that thread's connections


async def aexecute(run_id: str) -> None:
    from llm_kit.background import log

    now = timezone.now()
    claimed = await BackgroundRun.objects.filter(pk=run_id, status="queued").aupdate(
        status="running", started_at=now, heartbeat_at=now
    )
    if not claimed:  # already taken, finished or cancelled (a task delivered twice)
        return
    run = await BackgroundRun.objects.select_related("thread", "user").aget(pk=run_id)
    log.open_writer(run.run_id)  # this process numbers and keeps the run's events
    try:
        await _run_claimed(run)
    finally:
        await log.close_writer(run.run_id)


async def _run_claimed(run: BackgroundRun) -> None:
    from llm_kit.background import executors, log

    await log.send(run.run_id, _status_event(run))
    task = asyncio.current_task()
    executors.register_local(run.run_id, asyncio.get_running_loop(), task)
    watchdog = asyncio.create_task(_watchdog(run.run_id, task))
    status, result, error = "done", None, ""
    try:
        if run.cancel_requested:
            raise asyncio.CancelledError
        if run.kind == MEDIA:
            status, result, error = await _run_media(run)
        else:
            status, result, error = await _run_graph(run)
    except asyncio.CancelledError:
        status = "cancelled"
        if task is not None:
            task.uncancel()
    except runs.RunRefused as exc:  # a run hook said no: its message is for people
        status, error = "error", str(exc)[:500]
        await log.send(run.run_id, {"event": "error", "data": {"message": error}})
    except Exception as exc:
        logger.exception("llm_kit background run %s failed", run.run_id)
        status, error = "error", runs.error_message(exc)[:500]
        await log.send(run.run_id, {"event": "error", "data": {"message": error}})
    finally:
        watchdog.cancel()
        executors.unregister_local(run.run_id)
        from llm_kit.background.events import flush

        await flush(run.run_id)  # your own events go out before the final status
    if status == "cancelled" and run.kind == MEDIA:  # what it got to (the provider's job id)
        result = await BackgroundRun.objects.filter(pk=run.pk).values_list("result", flat=True).afirst()
    # Only if still running: a run marked lost meanwhile (heartbeats delayed) stays lost, and was
    # announced as lost already.
    ended = await BackgroundRun.objects.filter(pk=run.pk, status="running").aupdate(
        status=status, ended_at=timezone.now(), result=result, error=error
    )
    if run.thread_id is not None:
        await Thread.objects.filter(pk=run.thread_id).aupdate(updated_at=timezone.now())
    run = await BackgroundRun.objects.aget(pk=run.pk)
    await log.send(run.run_id, _status_event(run))
    if ended:
        await sync_to_async(_finished)(run)
    else:
        logger.warning("Background run %s finished %s after it was marked %s", run.run_id, status, run.status)


async def _run_media(run: BackgroundRun) -> tuple[str, Any, str]:
    from llm_kit.background import log
    from llm_kit.core.media.errors import MediaJobTimeout
    from llm_kit.media import jobs

    try:
        return "done", await jobs.run(run), ""
    except MediaJobTimeout as exc:  # it may still finish at the provider: keep its id
        error = str(exc)[:500]
        await log.send(run.run_id, {"event": "error", "data": {"message": error}})
        return "error", {"job": {"id": exc.job_id, "model": exc.model}}, error


async def _run_graph(run: BackgroundRun) -> tuple[str, Any, str]:
    from llm_kit.background import log

    status, result, error = "done", None, ""
    from llm_kit.runtime.graphs import get_graph

    owner = access.Owner(user=run.user, tenant=run.tenant or None)
    config = await sync_to_async(runs.build_config)(run.thread, run.payload, owner=owner)
    config["run_id"] = run.id  # the recorded LLMRun has the same id
    config["configurable"][RUN_KEY] = run.run_id
    meta = config.setdefault("metadata", {})
    if "llm_kit_agent" in meta:
        meta["llm_kit_agent_run"] = run.run_id
    if run.agents:
        from llm_kit.background.subagents import inherit_limits

        inherit_limits(run, config)
    graph = get_graph(run.graph)
    # The run hooks run here, in the process that runs it, from the saved payload and owner.
    setup = await sync_to_async(runs.prepare)(
        run.thread, run.payload, owner=owner, background=True, config=config, context=run.context
    )
    # A run a wake started: its calls and run are tagged with the wake (monitoring: wake=, by="wake").
    wake = (run.context or {}).get("wake")
    tagged = observability_context(tags={"wake": str(wake)}) if wake else contextlib.nullcontext()
    with tagged:
        async for event in runs.astream_run(graph, setup.input, setup.config, setup.contexts):
            if event["event"] == "end":
                result = event["data"]
                status = "interrupted" if result.get("interrupts") else "done"
            elif event["event"] == "error":
                status, error = "error", str(event["data"].get("message", ""))[:500]
            await log.send(run.run_id, event)
    return status, result, error


async def _watchdog(run_id: str, task: asyncio.Task | None) -> None:
    """Heartbeats, and a cancel asked for from another process."""
    beat = 0.0
    notified = None
    while True:
        await asyncio.sleep(POLL)
        beat += POLL
        row = await BackgroundRun.objects.filter(pk=run_id).values_list("cancel_requested", "notified_at").afirst()
        if row is None or row[0]:
            if task is not None:
                task.cancel()
            return
        if row[1] is not None and row[1] != notified:  # a webhook: the media job checks now
            notified = row[1]
            from llm_kit.media.jobs import wake_local

            wake_local(run_id)
        if beat >= HEARTBEAT:
            beat = 0.0
            await BackgroundRun.objects.filter(pk=run_id).aupdate(heartbeat_at=timezone.now())


def _status_event(run: BackgroundRun) -> dict:
    return {"event": "status", "data": run.to_json()}


# ------------------------------------------------------------------ cancelling, status


def cancel(run: BackgroundRun) -> bool:
    """Ask ``run`` to stop (or, waiting, not to start). False when it had already finished."""
    from llm_kit.background import executors

    if BackgroundRun.objects.filter(pk=run.pk, status=WAITING).update(
        status="cancelled", cancel_requested=True, ended_at=timezone.now()
    ):
        run.status, run.cancel_requested = "cancelled", True
        _finished(run)
        return True
    # Not picked up yet: it ends here (a worker that takes it later finds it cancelled).
    if BackgroundRun.objects.filter(pk=run.pk, status="queued").update(
        status="cancelled", cancel_requested=True, ended_at=timezone.now()
    ):
        run.status, run.cancel_requested = "cancelled", True
        _finished(run)
        return True
    updated = BackgroundRun.objects.filter(pk=run.pk, status="running").update(cancel_requested=True)
    if updated:
        run.cancel_requested = True
        executors.cancel_local(run.run_id)
    return bool(updated)


def _is_lost(run: BackgroundRun) -> bool:
    from llm_kit import conf

    if run.status != "running" or run.heartbeat_at is None:
        return False
    return timezone.now() - run.heartbeat_at > timedelta(seconds=float(conf.get("RUN_LOST_AFTER")))


def _mark_lost(run: BackgroundRun) -> None:
    marked = BackgroundRun.objects.filter(pk=run.pk, status="running").update(status="lost", ended_at=timezone.now())
    run.status = "lost"
    if marked:
        _finished(run)


def refresh(run: BackgroundRun) -> BackgroundRun:
    """``run`` as it is now; a running run whose heartbeat stopped is marked ``lost``."""
    run.refresh_from_db()
    if _is_lost(run):
        _mark_lost(run)
    return run


def get_run(run_id, who) -> BackgroundRun:
    """A background run the requester may see (they may use its thread).

    Raises ``BackgroundRun.DoesNotExist`` or ``access.NotAllowed``."""
    run = BackgroundRun.objects.select_related("thread").get(pk=run_id)
    check_run(run, who)
    return refresh(run)


def check_run(run: BackgroundRun, who) -> None:
    """Raise ``access.NotAllowed`` unless the requester may use ``run``: its thread's rules, or for
    a media job (no thread) the same rules applied to who started it."""
    from llm_kit import conf

    if run.thread_id is not None:
        access.check_thread(run.thread, who)
        return
    owner = who if isinstance(who, access.Owner) else access.owner_for(who)
    if not access.can_use_api(owner):
        raise access.NotAllowed("Authentication required.")
    if run.tenant and owner.tenant_id and run.tenant != owner.tenant_id:
        raise access.NotAllowed("Not your run.")
    if run.user_id is not None:
        if owner.is_authenticated and run.user_id == owner.user.pk:
            return
        raise access.NotAllowed("Not your run.")
    if owner.is_staff:
        return
    if run.session_key and not conf.get("REQUIRE_AUTH") and not owner.is_authenticated:
        if owner.visitor_id and secrets.compare_digest(run.session_key, owner.visitor_id):
            return
    raise access.NotAllowed("Not your run.")


def runs_for(who):
    """Background runs the requester may list (on their threads, and their media jobs), newest first."""
    from django.db.models import Q

    from llm_kit import conf

    owner = who if isinstance(who, access.Owner) else access.owner_for(who)
    mine = Q(thread__in=access.threads_for(owner))
    if owner.is_authenticated:
        jobs = Q(kind=MEDIA, user=owner.user)
        if owner.tenant_id:
            jobs &= Q(tenant=owner.tenant_id) | Q(tenant="")
        mine |= jobs
    elif not conf.get("REQUIRE_AUTH") and owner.visitor_id:
        mine |= Q(kind=MEDIA, user__isnull=True, session_key=owner.visitor_id)
    return BackgroundRun.objects.filter(mine)


# ------------------------------------------------------------------ watching


async def _snapshot(run: BackgroundRun, seq: int | None = None, resync: bool = False) -> dict:
    if run.thread_id is None:  # a media job: its result so far is the whole state
        data = {"run": run.to_json(), "state": None, "queue": []}
        if seq is not None:
            data["seq"] = seq
        if resync:
            data["resync"] = True
        return {"event": "snapshot", "data": data}
    state = None
    try:
        from llm_kit.runtime.graphs import get_graph

        thread = await Thread.objects.aget(pk=run.thread_id)
        state = runs.state_to_json(await get_graph(run.graph).aget_state(thread.config))
    except Exception:
        logger.warning("Could not read the state of thread %s", run.thread_id, exc_info=True)
    queue = [
        r.to_json()
        async for r in BackgroundRun.objects.filter(thread_id=run.thread_id, status=WAITING).order_by("created_at")
    ]
    data = {"run": run.to_json(), "state": state, "queue": queue}
    if seq is not None:
        data["seq"] = seq  # the events after it follow
    if resync:
        data["resync"] = True
    return {"event": "snapshot", "data": data}


async def watch(run: BackgroundRun, after: int | None = None) -> AsyncIterator[dict]:
    """``run``'s events, ending with a ``status`` event once it has finished.

    ``after=None``: a ``snapshot`` first (the run, its thread's saved state, the queue, and
    ``seq``: the last event it covers), then the events after it. ``after=n``: the events after
    ``seq`` ``n`` from the run's event log, then live ones; ``after=0`` is every event from the
    first. With ``after``, a ``snapshot`` (``"resync": true``) comes only when events it asked
    for are no longer kept: it replaces what the watcher has, and the events after it follow.

    Each event has ``seq`` (no gaps) unless ``RUN_EVENT_LOG`` is ``"off"``. Check access first
    (``get_run``)."""
    from llm_kit.background.bus import get_bus
    from llm_kit.background.log import get_log

    log = get_log()
    run_id = run.run_id
    async with get_bus().subscribe(run_id) as queue:  # subscribed first: nothing falls in between
        run = await sync_to_async(refresh)(run)
        last = 0
        if after is None or log is None:
            last = await log.ahead(run_id) if log is not None else 0
            yield await _snapshot(run, last if log is not None else None)
            if not run.active:
                return
        else:
            last = max(0, int(after))
            backlog, complete = await log.aread(run_id, last)
            if not complete:  # what was asked for is gone: start again from a snapshot
                last = await log.ahead(run_id)
                yield await _snapshot(run, last, resync=True)
            for event in backlog:
                yield event
                last = event["seq"]
                if _is_final(event):
                    return
            if not run.active:
                yield _status_event(run)  # its final status was never kept (or sent elsewhere)
                return
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=WATCH_CHECK)
            except TimeoutError:
                run = await sync_to_async(refresh)(run)
                if not run.active:  # its last events went elsewhere, or it was lost
                    if log is not None:
                        for kept in (await log.aread(run_id, last))[0]:
                            yield kept
                            if _is_final(kept):
                                return
                    yield _status_event(run)
                    return
                continue
            seq = event.get("seq")
            if seq is not None and log is not None:
                if seq <= last:
                    continue  # already given (from the log)
                if seq > last + 1:  # missed some (a full queue): fill in from the log
                    missing = await _fill(log, run_id, last, seq)
                    if missing is None:
                        yield await _snapshot(await sync_to_async(refresh)(run), seq - 1, resync=True)
                    else:
                        for kept in missing:
                            yield kept
                last = seq
            yield event
            if _is_final(event):
                return


def _is_final(event: dict) -> bool:
    return event.get("event") == "status" and event["data"].get("status") in FINISHED


async def _fill(log, run_id: str, last: int, upto: int) -> list[dict] | None:
    """The events between ``last`` and ``upto`` from the log, waiting for a batch being written."""
    from llm_kit.background.log import FILL_TRIES, FLUSH_EVERY

    for attempt in range(FILL_TRIES):
        events, complete = await log.aread(run_id, last)
        events = [e for e in events if e["seq"] < upto]
        if complete and events and events[-1]["seq"] == upto - 1:
            return events
        await asyncio.sleep(FLUSH_EVERY * (attempt + 1))
    logger.warning("Background run %s: events %s-%s are no longer kept", run_id, last + 1, upto - 1)
    return None
