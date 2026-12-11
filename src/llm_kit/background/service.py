"""Start, run, cancel and watch background runs.

A background run is a run of a thread's graph that does not belong to the request that
started it. It keeps going when that request ends; anyone allowed to use the thread can
watch it (a snapshot of where it is, then its events live) or cancel it.

The logic is ``llm_kit.core.background.Background``; ``DjangoBackground`` keeps runs in the
``BackgroundRun`` model, starts work once the transaction commits, sends ``run_finished`` and runs
media jobs.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from llm_kit.core.background.engine import Background, RunBusy
from llm_kit.core.background.records import RUN_KEY, Conflict
from llm_kit.core.threads import access as rules
from llm_kit.models import BackgroundRun, Thread
from llm_kit.models.runs import MEDIA, WAITING
from llm_kit.runtime import access, runs

__all__ = [
    "RUN_KEY",
    "DjangoBackground",
    "DjangoRunStore",
    "RunBusy",
    "aadvance",
    "active_run",
    "advance",
    "aexecute",
    "astart",
    "cancel",
    "check_run",
    "engine",
    "execute",
    "get_run",
    "refresh",
    "runs_for",
    "start",
    "waiting_runs",
    "watch",
    "watch_sync",
]

logger = logging.getLogger("llm_kit")


class DjangoRunStore:
    """``llm_kit.core.background.RunStore`` on the ``BackgroundRun`` model."""

    def create(self, **fields: Any) -> BackgroundRun:
        try:
            with transaction.atomic():
                return BackgroundRun.objects.create(**fields)
        except IntegrityError as e:  # a second active run on the thread
            raise Conflict(str(fields.get("thread"))) from e

    def get(self, run_id: str) -> BackgroundRun | None:
        try:
            return BackgroundRun.objects.select_related("thread", "user").get(pk=run_id)
        except (BackgroundRun.DoesNotExist, ValidationError, ValueError):
            return None

    def for_thread(self, thread_id: str, statuses: tuple[str, ...]) -> list[BackgroundRun]:
        return list(BackgroundRun.objects.filter(thread_id=thread_id, status__in=statuses).order_by("created_at"))

    def media_runs(self, job_id: str) -> list[str]:
        from django.db.models import Q

        from llm_kit.models.runs import ACTIVE

        rows = BackgroundRun.objects.filter(
            Q(result__job__provider_id=job_id) | Q(result__job__id=job_id), kind=MEDIA, status__in=ACTIVE
        )
        return [str(pk) for pk in rows.values_list("pk", flat=True)]

    def update(self, run_id: str, *, status_in: tuple[str, ...] | None = None, **changes: Any) -> bool:
        rows = BackgroundRun.objects.filter(pk=run_id)
        if status_in is not None:
            rows = rows.filter(status__in=status_in)
        try:
            with transaction.atomic():
                return bool(rows.update(**changes))
        except IntegrityError as e:
            raise Conflict(str(run_id)) from e


def _owner(owner: Any = None, *, user=None, tenant: Any = None) -> access.Owner:
    if isinstance(owner, access.Owner):
        return owner
    return access.owner_for(user, tenant=tenant)


class DjangoBackground(Background):
    def __init__(self) -> None:
        super().__init__(DjangoRunStore())
        from llm_kit.background.subagents import DjangoSubagents

        self.subagents = DjangoSubagents(self)

    def now(self):
        return timezone.now()

    def on_commit(self, fn) -> None:
        transaction.on_commit(fn)

    async def call(self, fn, *args: Any, **kwargs: Any) -> Any:
        return await sync_to_async(fn)(*args, **kwargs)

    def thread_done(self) -> None:
        from django.db import connections

        connections.close_all()

    def as_owner(self, owner: Any) -> access.Owner:
        return _owner(owner)

    def graph(self, name: str) -> Any:
        from llm_kit.runtime.graphs import get_graph

        return get_graph(name)

    def prepare_hook(self, name: str) -> Any:
        from llm_kit.runtime.graphs import prepare_hook

        return prepare_hook(name)

    def submitter(self, name: Any):
        from llm_kit.background import executors  # noqa: F401  (registers celery, django_q)

        return super().submitter(name)

    def check(self, thread: Thread, payload: dict[str, Any], owner: access.Owner) -> None:
        runs.validate_choice(thread.graph, payload.get("model"))
        runs.build_input(payload)
        runs.build_config(thread, payload, owner=owner)  # budgets, the config's shape

    def run_fields(self, thread: Thread, owner: access.Owner) -> dict[str, Any]:
        return {"thread": thread, "graph": thread.graph, **self.owner_fields(owner)}

    def owner_fields(self, owner: access.Owner) -> dict[str, Any]:
        return {
            "user": owner.user if owner.is_authenticated else None,
            "session_key": "" if owner.is_authenticated else owner.visitor_id,
            "tenant": owner.tenant_id,
        }

    def owner_of(self, run: BackgroundRun) -> access.Owner:
        return access.Owner(user=run.user, tenant=run.tenant or None)

    async def prepare(self, run: BackgroundRun):
        owner = self.owner_of(run)
        config = await sync_to_async(runs.build_config)(run.thread, run.payload, owner=owner)
        config["run_id"] = run.id  # the recorded LLMRun has the same id
        config["configurable"][RUN_KEY] = run.run_id
        meta = config.setdefault("metadata", {})
        if "llm_kit_agent" in meta:
            meta["llm_kit_agent_run"] = run.run_id
        self.subagents.inherit_limits(run, config)
        # The run hooks run here, in the process that runs it, from the saved payload and owner.
        return await sync_to_async(runs.prepare)(
            run.thread, run.payload, owner=owner, background=True, config=config, context=run.context
        )

    def touch_thread(self, thread_id: Any) -> None:
        Thread.objects.filter(pk=thread_id).update(updated_at=timezone.now())

    def reload(self, run: BackgroundRun) -> BackgroundRun:
        run.refresh_from_db()
        return run

    def announce(self, run_id: str) -> None:
        from llm_kit.background.signals import run_finished

        run = BackgroundRun.objects.select_related("thread").get(pk=run_id)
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

    async def _execute_in_context(self, run_id: str) -> None:
        """The run's database work gets a thread of its own: outside a request, asgiref would
        queue it behind every other piece of sync code in the process on one shared thread."""
        from asgiref.sync import ThreadSensitiveContext
        from django.db import connections

        async with ThreadSensitiveContext():
            try:
                await self.aexecute(run_id)
            finally:
                await sync_to_async(connections.close_all)()  # that thread's connections

    async def media_result(self, run: BackgroundRun) -> dict[str, Any]:
        from llm_kit.media import jobs

        return await jobs.run(run)


engine = DjangoBackground()


# ------------------------------------------------------------------ starting


def active_run(thread: Thread) -> BackgroundRun | None:
    """The thread's queued or running background run (a lost one is marked so first)."""
    return engine.active_run(thread)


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
    return engine.start(
        thread,
        payload,
        _owner(owner, user=user, tenant=tenant),
        queue=queue,
        links=links,
        context=context,
        behind_interrupt=behind_interrupt,
    )


def advance(thread) -> BackgroundRun | None:
    """Start the thread's next waiting run if nothing runs there (and it isn't stopped at an
    interrupt). Called whenever a run finishes; call it yourself after a run you made without
    ``llm_kit.background`` (the views do). Returns the run started, if any."""
    return engine.advance(getattr(thread, "pk", thread))


def _at_interrupt(thread: Thread) -> bool:
    return engine.at_interrupt(thread)


async def astart(thread: Thread, payload: dict[str, Any], owner: Any = None, **kw) -> BackgroundRun:
    return await sync_to_async(start)(thread, payload, owner, **kw)


async def aadvance(thread) -> BackgroundRun | None:
    return await sync_to_async(advance)(thread)


# ------------------------------------------------------------------ running


def execute(run_id: str) -> None:
    """Run a queued background run to its end (what every executor calls)."""
    engine.execute(run_id)


async def aexecute(run_id: str) -> None:
    await engine.aexecute(str(run_id))


# ------------------------------------------------------------------ cancelling, status


def cancel(run: BackgroundRun) -> bool:
    """Ask ``run`` to stop (or, waiting, not to start). False when it had already finished."""
    return engine.cancel(run)


def refresh(run: BackgroundRun) -> BackgroundRun:
    """``run`` as it is now; a running run whose heartbeat stopped is marked ``lost``."""
    return engine.refresh(run)


def get_run(run_id, who) -> BackgroundRun:
    """A background run the requester may see (they may use its thread).

    Raises ``BackgroundRun.DoesNotExist`` or ``access.NotAllowed``."""
    run = BackgroundRun.objects.select_related("thread").get(pk=run_id)
    check_run(run, who)
    return refresh(run)


def check_run(run: BackgroundRun, who) -> None:
    """Raise ``access.NotAllowed`` unless the requester may use ``run``: its thread's rules, or for
    a media job (no thread) the same rules applied to who started it."""
    if run.thread_id is not None:
        access.check_thread(run.thread, who)
        return
    owner = who if isinstance(who, access.Owner) else access.owner_for(who)
    if not access.can_use_api(owner):
        raise access.NotAllowed("Authentication required.")
    rules.may_use_as_owner(run, owner, "run")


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


def watch(run: BackgroundRun, after: int | None = None) -> AsyncIterator[dict]:
    """``run``'s events, ending with a ``status`` event once it has finished.

    ``after=None``: a ``snapshot`` first (the run, its thread's saved state, the queue, and
    ``seq``: the last event it covers), then the events after it. ``after=n``: the events after
    ``seq`` ``n`` from the run's event log, then live ones; ``after=0`` is every event from the
    first. With ``after``, a ``snapshot`` (``"resync": true``) comes only when events it asked
    for are no longer kept: it replaces what the watcher has, and the events after it follow.

    Each event has ``seq`` (no gaps) unless ``RUN_EVENT_LOG`` is ``"off"``. Check access first
    (``get_run``)."""
    return engine.watch(run, after)


def watch_sync(run: BackgroundRun, after: int | None = None) -> Iterator[dict]:
    """``watch`` for synchronous code: the same events, produced on a loop thread to the side."""
    from llm_kit.core.syncstream import sync_stream

    return sync_stream(watch(run, after))
