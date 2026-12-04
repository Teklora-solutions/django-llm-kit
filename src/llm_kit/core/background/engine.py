"""Start, run, cancel and watch background runs, on any ``RunStore``.

A background run is a run of a thread's graph that does not belong to the request that
started it. It keeps going when that request ends; anyone allowed to use the thread can
watch it (a snapshot of where it is, then its events live) or cancel it.

``Background`` holds the logic; what differs between frameworks (where runs are kept, when a
transaction commits, who the owner is, how a run is prepared) is a method to override. The
Django app's is ``llm_kit.background.service.DjangoBackground``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from llm_kit.core import config as settings
from llm_kit.core.background import executors, log
from llm_kit.core.background.records import (
    ACTIVE,
    FINISHED,
    GRAPH,
    MEDIA,
    RUN_KEY,
    WAITING,
    Conflict,
    MemoryRunStore,
)
from llm_kit.core.errors import LLMKitError
from llm_kit.core.threads.access import NOBODY, NotAllowed, Owner, can_use_api, check_thread, may_use_as_owner

__all__ = ["Background", "RunBusy", "RunNotFound", "default_background", "set_default_background"]

logger = logging.getLogger("llm_kit")

_PAYLOAD_KEYS = ("message", "input", "resume", "model")


class RunBusy(Exception):
    """The thread already has a queued or running background run."""

    def __init__(self, run: Any = None):
        self.run = run
        super().__init__("This thread already has a run in progress.")


class RunNotFound(LLMKitError, LookupError):
    pass


def clean_payload(payload: dict[str, Any]) -> dict[str, Any]:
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


def _thread_id(thread: Any) -> str:
    return str(getattr(thread, "thread_id", None) or getattr(thread, "pk", thread))


def _is_final(event: dict) -> bool:
    return event.get("event") == "status" and event["data"].get("status") in FINISHED


def _status_event(run: Any) -> dict:
    return {"event": "status", "data": run.to_json()}


class Background:
    """Background runs kept in ``store`` (default: in memory).

    * ``graphs``: a ``GraphRegistry`` or a function ``name -> compiled graph``; by default a
      registered agent's graph (``llm_kit.core.agents``).
    * ``threads``: a ``ThreadStore``, to check who may see a run and to bump a thread's
      ``updated_at`` after each run.
    * ``executor``: a ``RUN_EXECUTOR`` name or a function ``submit(run_id)`` (default the setting).
    * ``on_finished``: functions called as ``fn(run=, status=, result=, error=)`` once a run has
      finished (after it is saved), whatever way it ended.
    """

    POLL = 1.0  # seconds between checks for a cancel asked for elsewhere
    HEARTBEAT = 10.0  # seconds between heartbeats (RUN_LOST_AFTER must be well above it)
    WATCH_CHECK = 5.0  # seconds a quiet watcher waits before checking the run is still going

    def __init__(
        self,
        store: Any = None,
        *,
        graphs: Any = None,
        threads: Any = None,
        executor: str | Callable[[str], None] | None = None,
        on_finished: list[Callable[..., None]] | None = None,
    ) -> None:
        self.store = store if store is not None else MemoryRunStore()
        self.graphs = graphs
        self.threads = threads
        self.executor = executor
        self.on_finished = list(on_finished or [])
        self.runners: dict[str, Callable[[Any], Any]] = {GRAPH: self._run_graph, MEDIA: self._run_media}
        from llm_kit.core.background.subagents import Subagents

        self.subagents = Subagents(self)
        # A background subagent's outcome goes back to its parent's thread.
        self.on_finished.append(self._report_subagent)

    # ================================================================== hooks

    def now(self) -> datetime:
        return datetime.now(UTC)

    def on_commit(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` once what was just saved is visible to other processes."""
        fn()

    async def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a sync store call from async code."""
        return await asyncio.to_thread(fn, *args, **kwargs)

    def thread_done(self) -> None:
        """Called in the thread executor's thread once its run is over (close connections)."""

    def as_owner(self, owner: Any) -> Any:
        return NOBODY if owner is None else owner

    def graph(self, name: str) -> Any:
        graphs = self.graphs
        if graphs is None:
            from llm_kit.core.agents.env import default_env
            from llm_kit.core.agents.spec import UnknownAgent, get_agent
            from llm_kit.core.errors import UnknownGraph

            try:
                get_agent(name)
            except UnknownAgent:
                raise UnknownGraph(f"Unknown graph {name!r}: pass Background(graphs=...).") from None
            return default_env().graph(name)
        return graphs.get(name) if hasattr(graphs, "get") else graphs(name)

    def prepare_hook(self, name: str) -> Any:
        hook = getattr(self.graphs, "prepare_hook", None)
        return hook(name) if hook is not None else None

    def executor_name(self) -> Any:
        return self.executor if self.executor is not None else str(settings.get("RUN_EXECUTOR"))

    def submitter(self, name: Any) -> Callable[[str], None]:
        submit = executors.get_executor(name)
        if submit is executors.thread_executor:  # on this instance's stores
            return lambda run_id: executors.thread_executor(run_id, self)
        return submit

    def check(self, thread: Any, payload: dict[str, Any], owner: Any) -> None:
        """Refuse a bad run before anything is saved (``BadRequest``)."""
        from llm_kit.core.runs import build_config, build_input

        self.validate_choice(thread.graph, payload.get("model"))
        build_input(payload)
        build_config(_thread_id(thread), payload)

    def validate_choice(self, graph: str, requested: str | None) -> None:
        """Check a client's ``"model"`` against the graph's touchpoint."""
        if not requested:
            return
        from llm_kit.core.errors import BadRequest
        from llm_kit.core.touchpoints import get_touchpoint

        name = getattr(self.graphs, "touchpoint_name", lambda _: None)(graph)
        if name is None:
            raise BadRequest(f"Graph {graph!r} does not accept a model choice (no touchpoint declared).")
        try:
            get_touchpoint(name).resolve(requested)
        except BadRequest:
            raise
        except LLMKitError as e:
            raise BadRequest(str(e)) from e

    def run_fields(self, thread: Any, owner: Any) -> dict[str, Any]:
        """The run's thread and owner, as the store saves them."""
        return {"thread_id": _thread_id(thread), "graph": thread.graph, **self.owner_fields(owner)}

    def owner_fields(self, owner: Any) -> dict[str, Any]:
        """Who a run acts for, as the store saves it (also for a media job, which has no thread)."""
        return {
            "user_id": owner.user_id or None,
            "visitor_id": "" if owner.is_authenticated else owner.visitor_id,
            "tenant": owner.tenant_id,
            "created_at": self.now(),
        }

    def owner_of(self, run: Any) -> Any:
        """Who the run acts for, as when it was started."""
        return Owner(user=run.user_id, visitor=run.visitor_id, tenant=run.tenant or None)

    def config_for(self, thread_id: str, graph: str, payload: dict[str, Any], owner: Any) -> dict[str, Any]:
        """A run's config: the thread, its caller (``owner``), an agent's run tree."""
        from llm_kit.core.runs import build_config
        from llm_kit.core.touchpoints.touchpoint import with_caller

        metadata = {"llm_kit_graph": graph}
        if owner.is_authenticated:
            metadata["user_id"] = owner.user_id
        if owner.tenant_id:
            metadata["tenant"] = owner.tenant_id
        config = build_config(str(thread_id), payload, metadata)
        if owner.is_authenticated or owner.tenant_id:
            config = with_caller(config, owner)
        from llm_kit.core.agents.spec import UnknownAgent, get_agent

        try:
            spec = get_agent(graph)
        except UnknownAgent:
            return config
        from llm_kit.core.agents.runner import root_config

        return root_config(spec, config)

    def run_config(self, run: Any, owner: Any) -> dict[str, Any]:
        """A background run's config: ``config_for``, with the run's id."""
        config = self.config_for(str(run.thread_id), run.graph, {**run.payload}, owner)
        config["run_id"] = uuid.UUID(run.run_id)  # the recorded run has the same id
        config["configurable"][RUN_KEY] = run.run_id
        if "llm_kit_agent" in config.get("metadata", {}):
            config["metadata"]["llm_kit_agent_run"] = run.run_id
        self.subagents.inherit_limits(run, config)
        return config

    async def prepare(self, run: Any) -> Any:
        """The run's input, config and context managers, after the run hooks (a ``RunSetup``)."""
        return await self.call(self._prepare, run)

    def _prepare(self, run: Any) -> Any:
        from llm_kit.core.hooks import prepare
        from llm_kit.core.runs import build_input

        owner = self.owner_of(run)
        thread = self.threads.get(str(run.thread_id)) if self.threads is not None else None
        return prepare(
            run.graph,
            build_input(run.payload),
            self.run_config(run, owner),
            payload=run.payload,
            owner=owner,
            thread=thread,
            background=True,
            graph_hook=self.prepare_hook(run.graph),
            context=run.context,
        )

    def touch_thread(self, thread_id: Any) -> None:
        if self.threads is not None:
            self.threads.update(str(thread_id))

    def reload(self, run: Any) -> Any:
        """``run`` with what the store has now (in place)."""
        fresh = self.store.get(run.run_id)
        if fresh is not None:
            for name, value in vars(fresh).items():
                with contextlib.suppress(AttributeError):
                    setattr(run, name, value)
        return run

    def announce(self, run_id: str) -> None:
        """Tell ``on_finished`` (after the final status is saved)."""
        run = self.store.get(run_id)
        if run is None:
            return
        for fn in self.on_finished:
            try:
                fn(run=run, status=run.status, result=run.result, error=run.error)
            except Exception:
                logger.exception("on_finished %r failed for run %s", fn, run_id)

    def _report_subagent(self, **kwargs: Any) -> None:
        self.subagents.report_to_parent(**kwargs)

    def notified(self, run_id: str) -> None:
        """The run's ``notified_at`` changed (a webhook for a media job): look now."""
        from llm_kit.core.media.jobs import wake_local

        wake_local(run_id)

    def notify_media(self, job_id: str) -> int:
        """A provider said job ``job_id`` changed: its running media job checks it now. Returns how
        many runs were told (0 when no running job has that id). Needs a store with ``media_runs``."""
        find = getattr(self.store, "media_runs", None)
        if find is None:
            return 0
        now = self.now()
        return sum(bool(self.store.update(run_id, status_in=ACTIVE, notified_at=now)) for run_id in find(job_id))

    # ================================================================== starting

    def active_run(self, thread: Any) -> Any | None:
        """The thread's queued or running run (a lost one is marked so first)."""
        for run in self.store.for_thread(_thread_id(thread), ACTIVE):
            if not self.is_lost(run):
                return run
            self.mark_lost(run)
        return None

    def waiting_runs(self, thread: Any) -> list[Any]:
        """The runs waiting their turn on ``thread``, in the order they will start."""
        return self.store.for_thread(_thread_id(thread), (WAITING,))

    def start(
        self,
        thread: Any,
        payload: dict[str, Any],
        owner: Any = None,
        *,
        queue: bool | None = None,
        links: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        behind_interrupt: bool = False,
    ) -> Any:
        """Start a run of ``thread``'s graph in the background and return it at once.

        ``payload`` is the usual run payload (``message``, ``input``, ``resume``, ``model``,
        ``config``); the run acts for ``owner``. A thread runs one run at a time: when it is busy
        the run is refused (``RunBusy``), or with ``queue=True`` (default ``RUN_QUEUE``) saved as
        ``waiting`` and started when the runs before it have finished. A ``resume`` never waits.
        ``behind_interrupt``: with ``queue``, a thread stopped at an interrupt counts as busy.
        ``context``: server-set facts for the run hooks. ``links``: more fields to save."""
        from llm_kit.core.hooks import check_context

        owner = self.as_owner(owner)
        payload = dict(payload or {})
        context = check_context(context)  # ValueError before anything is saved
        if queue is None:
            queue = bool(settings.get("RUN_QUEUE"))
        if "resume" in payload:
            queue = False
        self.check(thread, payload, owner)
        executor = self.executor_name()
        submit = self.submitter(executor)  # an unknown executor fails before the run exists
        fields = {
            **self.run_fields(thread, owner),
            "payload": clean_payload(payload),
            "executor": executor if isinstance(executor, str) else getattr(executor, "__name__", "custom"),
            "context": context,
            **(links or {}),
        }
        busy = self.active_run(thread)
        if queue and (
            busy is not None or self.waiting_runs(thread) or (behind_interrupt and self.at_interrupt(thread))
        ):
            return self._enqueue(fields, _thread_id(thread))
        if busy is not None:
            raise RunBusy(busy)
        try:
            run = self.store.create(**fields)
        except Conflict:  # another run started in between
            if queue:
                return self._enqueue(fields, _thread_id(thread))
            raise RunBusy(self.active_run(thread)) from None
        self.on_commit(lambda: submit(run.run_id))
        return run

    def _enqueue(self, fields: dict, thread_id: str) -> Any:
        run = self.store.create(**fields, status=WAITING)
        # The run in front may have finished while this was saved: then nothing would move the queue.
        self.on_commit(lambda: self.advance(thread_id))
        return run

    def advance(self, thread: Any) -> Any | None:
        """Start the thread's next waiting run if nothing runs there (and it isn't stopped at an
        interrupt). Called whenever a run finishes; call it yourself after a run you made
        without the background (a streamed run). Returns the run started, if any."""
        waiting = self.waiting_runs(thread)
        if not waiting:
            return None
        nxt = waiting[0]
        if self.active_run(thread) is not None or self.at_interrupt(thread, nxt.graph):
            return None
        executor = self.executor_name()
        name = executor if isinstance(executor, str) else getattr(executor, "__name__", "custom")
        try:
            moved = self.store.update(nxt.run_id, status_in=(WAITING,), status="queued", executor=name)
        except Conflict:  # something else started on the thread first
            return None
        if not moved:  # cancelled, or moved by someone else
            return None
        nxt.status, nxt.executor = "queued", name
        submit = self.submitter(executor)
        self.on_commit(lambda: submit(nxt.run_id))
        return nxt

    def at_interrupt(self, thread: Any, graph: str | None = None) -> bool:
        """Whether the thread's graph is stopped at an interrupt."""
        try:
            name = graph or thread.graph
            return bool(self.graph(name).get_state({"configurable": {"thread_id": _thread_id(thread)}}).interrupts)
        except Exception:
            logger.warning("Could not read the state of thread %s", _thread_id(thread), exc_info=True)
            return False

    def finished(self, run: Any) -> None:
        """After this process moved ``run`` to a final status (only the one whose change took
        effect calls this): ``on_finished``, and the next waiting run on its thread may start."""
        run_id = run.run_id
        self.on_commit(lambda: self.announce(run_id))
        if run.thread_id is None:  # a media job: no queue to move
            return
        try:
            self.advance(run.thread_id)
        except Exception:
            logger.exception("Could not start the next run on thread %s", run.thread_id)

    async def astart(self, thread: Any, payload: dict[str, Any], owner: Any = None, **kw: Any) -> Any:
        return await self.call(self.start, thread, payload, owner, **kw)

    async def aadvance(self, thread: Any) -> Any | None:
        return await self.call(self.advance, thread)

    def start_media(
        self,
        tp: Any,
        kind: str,
        request: dict[str, Any],
        *,
        params: dict[str, Any] | None = None,
        requested: str | None = None,
        owner: Any = None,
        wait: float | None = None,
    ) -> Any:
        """Start a media job in the background and return its run at once (``Touchpoint.start``).

        It acts for ``owner``: their keys, saved settings and budgets. A caller over budget, a
        model they may not use or a missing key is refused here, before anything is saved."""
        import json

        from llm_kit.core.errors import BadRequest
        from llm_kit.core.media import jobs
        from llm_kit.core.media.kinds import get_kind
        from llm_kit.core.touchpoints.touchpoint import get_touchpoint

        tp = get_touchpoint(tp) if isinstance(tp, str) else tp
        kind = get_kind(kind)
        owner = self.as_owner(owner)
        tp._media(kind.name, requested, jobs.request_config(owner))  # budgets, the model, keys: refused now
        try:
            json.dumps(params or {})
        except TypeError as e:
            raise BadRequest(f"A background media job's params must be JSON: {e}") from e
        executor = self.executor_name()
        submit = self.submitter(executor)
        run = self.store.create(
            kind=MEDIA,
            payload={
                "touchpoint": tp.name,
                "kind": kind.name,
                "request": jobs.pack(request),
                "params": dict(params or {}),
                "model": requested,
                "wait": wait,
            },
            executor=executor if isinstance(executor, str) else getattr(executor, "__name__", "custom"),
            **self.owner_fields(owner),
        )
        self.on_commit(lambda: submit(run.run_id))
        return run

    async def astart_media(self, tp: Any, kind: str, request: dict[str, Any], **kw: Any) -> Any:
        return await self.call(lambda: self.start_media(tp, kind, request, **kw))

    # ================================================================== running

    def execute(self, run_id: str) -> None:
        """Run a queued background run to its end (what every executor calls)."""
        asyncio.run(self._execute_in_context(str(run_id)))

    async def _execute_in_context(self, run_id: str) -> None:
        await self.aexecute(run_id)

    async def aexecute(self, run_id: str) -> None:
        now = self.now()
        claimed = await self.call(
            self.store.update, run_id, status_in=("queued",), status="running", started_at=now, heartbeat_at=now
        )
        if not claimed:  # already taken, finished or cancelled (a task delivered twice)
            return
        run = await self.call(self.store.get, run_id)
        log.open_writer(run.run_id)  # this process numbers and keeps the run's events
        try:
            await self._run_claimed(run)
        finally:
            await log.close_writer(run.run_id)

    async def _run_claimed(self, run: Any) -> None:
        from llm_kit.core.background.events import flush
        from llm_kit.core.hooks import RunRefused
        from llm_kit.core.runs import error_message

        await log.send(run.run_id, _status_event(run))
        task = asyncio.current_task()
        executors.register_local(run.run_id, asyncio.get_running_loop(), task)
        watchdog = asyncio.create_task(self._watchdog(run.run_id, task))
        status, result, error = "done", None, ""
        try:
            if run.cancel_requested:
                raise asyncio.CancelledError
            runner = self.runners.get(run.kind)
            if runner is None:
                raise LLMKitError(f"No runner for background runs of kind {run.kind!r}.")
            status, result, error = await runner(run)
        except asyncio.CancelledError:
            status = "cancelled"
            if task is not None:
                task.uncancel()
        except RunRefused as exc:  # a run hook said no: its message is for people
            status, error = "error", str(exc)[:500]
            await log.send(run.run_id, {"event": "error", "data": {"message": error}})
        except Exception as exc:
            logger.exception("llm_kit background run %s failed", run.run_id)
            status, error = "error", error_message(exc)[:500]
            await log.send(run.run_id, {"event": "error", "data": {"message": error}})
        finally:
            watchdog.cancel()
            executors.unregister_local(run.run_id)
            await flush(run.run_id)  # your own events go out before the final status
        if status == "cancelled":  # what it got to (a media job's provider id)
            saved = await self.call(self.store.get, run.run_id)
            result = saved.result if saved is not None else None
        # Only if still running: a run marked lost meanwhile (heartbeats delayed) stays lost, and
        # was announced as lost already.
        ended = await self.call(
            self.store.update,
            run.run_id,
            status_in=("running",),
            status=status,
            ended_at=self.now(),
            result=result,
            error=error,
        )
        if run.thread_id is not None:
            await self.call(self.touch_thread, run.thread_id)
        run = await self.call(self.store.get, run.run_id)
        await log.send(run.run_id, _status_event(run))
        if ended:
            await self.call(self.finished, run)
        else:
            logger.warning("Background run %s finished %s after it was marked %s", run.run_id, status, run.status)

    async def _run_media(self, run: Any) -> tuple[str, Any, str]:
        from llm_kit.core.media.errors import MediaJobTimeout

        try:
            return "done", await self.media_result(run), ""
        except MediaJobTimeout as exc:  # it may still finish at the provider: keep its id
            error = str(exc)[:500]
            await log.send(run.run_id, {"event": "error", "data": {"message": error}})
            return "error", {"job": {"id": exc.job_id, "model": exc.model}}, error

    async def media_result(self, run: Any) -> dict[str, Any]:
        """Make a media job's media (``llm_kit.core.media.jobs.run_media``)."""
        from llm_kit.core.media.jobs import run_media

        return await run_media(self, run)

    async def _run_graph(self, run: Any) -> tuple[str, Any, str]:
        from llm_kit.core.observability.context import context as observability_context
        from llm_kit.core.runs import astream_run

        status, result, error = "done", None, ""
        graph = await self.call(self.graph, run.graph)
        # The run hooks run here, in the process that runs it, from the saved payload and owner.
        setup = await self.prepare(run)
        # A run a wake started: its calls and run are tagged with the wake.
        wake = (run.context or {}).get("wake")
        tagged = observability_context(tags={"wake": str(wake)}) if wake else contextlib.nullcontext()
        with tagged:
            async for event in astream_run(graph, setup.input, setup.config, setup.contexts):
                if event["event"] == "end":
                    result = event["data"]
                    status = "interrupted" if result.get("interrupts") else "done"
                elif event["event"] == "error":
                    status, error = "error", str(event["data"].get("message", ""))[:500]
                await log.send(run.run_id, event)
        return status, result, error

    async def _watchdog(self, run_id: str, task: asyncio.Task | None) -> None:
        """Heartbeats, and a cancel asked for from another process."""
        beat = 0.0
        notified = None
        while True:
            await asyncio.sleep(self.POLL)
            beat += self.POLL
            row = await self.call(self.store.get, run_id)
            if row is None or row.cancel_requested:
                if task is not None:
                    task.cancel()
                return
            if row.notified_at is not None and row.notified_at != notified:
                notified = row.notified_at
                self.notified(run_id)
            if beat >= self.HEARTBEAT:
                beat = 0.0
                await self.call(self.store.update, run_id, heartbeat_at=self.now())

    # ================================================================== cancelling, status

    def cancel(self, run: Any) -> bool:
        """Ask ``run`` to stop (or, waiting, not to start). False when it had already finished."""
        for status in (WAITING, "queued"):  # not picked up yet: it ends here
            if self.store.update(
                run.run_id, status_in=(status,), status="cancelled", cancel_requested=True, ended_at=self.now()
            ):
                run.status, run.cancel_requested = "cancelled", True
                self.finished(run)
                return True
        updated = self.store.update(run.run_id, status_in=("running",), cancel_requested=True)
        if updated:
            run.cancel_requested = True
            executors.cancel_local(run.run_id)
        return bool(updated)

    def is_lost(self, run: Any) -> bool:
        if run.status != "running" or run.heartbeat_at is None:
            return False
        return self.now() - run.heartbeat_at > timedelta(seconds=float(settings.get("RUN_LOST_AFTER")))

    def mark_lost(self, run: Any) -> None:
        marked = self.store.update(run.run_id, status_in=("running",), status="lost", ended_at=self.now())
        run.status = "lost"
        if marked:
            self.finished(run)

    def refresh(self, run: Any) -> Any:
        """``run`` as it is now; a running run whose heartbeat stopped is marked ``lost``."""
        run = self.reload(run)
        if self.is_lost(run):
            self.mark_lost(run)
        return run

    def get_run(self, run_id: str, owner: Any = None) -> Any:
        """A run ``owner`` may see (they may use its thread; ``None``: your code, unchecked).
        Raises ``RunNotFound`` or ``NotAllowed``."""
        run = self.store.get(str(run_id))
        if run is None:
            raise RunNotFound(f"No background run {run_id}.")
        if owner is not None:
            self.check_run(run, owner)
        return self.refresh(run)

    def check_run(self, run: Any, owner: Any) -> None:
        if not can_use_api(owner):
            raise NotAllowed("Authentication required.")
        if run.thread_id is not None and self.threads is not None:
            thread = self.threads.get(str(run.thread_id))
            if thread is None:
                raise NotAllowed("Not your run.")
            check_thread(thread, owner)
            return
        may_use_as_owner(run, owner, "run")

    # ================================================================== watching

    def _graph_state(self, run: Any) -> Any:
        from llm_kit.core.serialize import state_to_json

        return state_to_json(self.graph(run.graph).get_state({"configurable": {"thread_id": str(run.thread_id)}}))

    async def _snapshot(self, run: Any, seq: int | None = None, resync: bool = False) -> dict:
        state, queue = None, []
        if run.thread_id is not None:
            try:
                state = await self.call(self._graph_state, run)
            except Exception:
                logger.warning("Could not read the state of thread %s", run.thread_id, exc_info=True)
            queue = [r.to_json() for r in await self.call(self.waiting_runs, run.thread_id)]
        data = {"run": run.to_json(), "state": state, "queue": queue}
        if seq is not None:
            data["seq"] = seq  # the events after it follow
        if resync:
            data["resync"] = True
        return {"event": "snapshot", "data": data}

    async def watch(self, run: Any, after: int | None = None) -> AsyncIterator[dict]:
        """``run``'s events, ending with a ``status`` event once it has finished.

        ``after=None``: a ``snapshot`` first (the run, its thread's saved state, the queue, and
        ``seq``: the last event it covers), then the events after it. ``after=n``: the events
        after ``seq`` ``n`` from the run's event log, then live ones; ``after=0`` is every event
        from the first. With ``after``, a ``snapshot`` (``"resync": true``) comes only when events
        it asked for are no longer kept: it replaces what the watcher has.

        Each event has ``seq`` (no gaps) unless ``RUN_EVENT_LOG`` is ``"off"``. Check access
        first (``get_run``)."""
        from llm_kit.core.background.bus import get_bus

        events_log = log.get_log()
        run_id = run.run_id
        async with get_bus().subscribe(run_id) as queue:  # subscribed first: nothing falls in between
            run = await self.call(self.refresh, run)
            last = 0
            if after is None or events_log is None:
                last = await events_log.ahead(run_id) if events_log is not None else 0
                yield await self._snapshot(run, last if events_log is not None else None)
                if not run.active:
                    return
            else:
                last = max(0, int(after))
                backlog, complete = await events_log.aread(run_id, last)
                if not complete:  # what was asked for is gone: start again from a snapshot
                    last = await events_log.ahead(run_id)
                    yield await self._snapshot(run, last, resync=True)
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
                    event = await asyncio.wait_for(queue.get(), timeout=self.WATCH_CHECK)
                except TimeoutError:
                    run = await self.call(self.refresh, run)
                    if not run.active:  # its last events went elsewhere, or it was lost
                        if events_log is not None:
                            for kept in (await events_log.aread(run_id, last))[0]:
                                yield kept
                                if _is_final(kept):
                                    return
                        yield _status_event(run)
                        return
                    continue
                seq = event.get("seq")
                if seq is not None and events_log is not None:
                    if seq <= last:
                        continue  # already given (from the log)
                    if seq > last + 1:  # missed some (a full queue): fill in from the log
                        missing = await self._fill(events_log, run_id, last, seq)
                        if missing is None:
                            run = await self.call(self.refresh, run)
                            yield await self._snapshot(run, seq - 1, resync=True)
                        else:
                            for kept in missing:
                                yield kept
                    last = seq
                yield event
                if _is_final(event):
                    return

    async def _fill(self, events_log: Any, run_id: str, last: int, upto: int) -> list[dict] | None:
        """The events between ``last`` and ``upto`` from the log, waiting for a batch being written."""
        for attempt in range(log.FILL_TRIES):
            events, complete = await events_log.aread(run_id, last)
            events = [e for e in events if e["seq"] < upto]
            if complete and events and events[-1]["seq"] == upto - 1:
                return events
            await asyncio.sleep(log.FLUSH_EVERY * (attempt + 1))
        logger.warning("Background run %s: events %s-%s are no longer kept", run_id, last + 1, upto - 1)
        return None


_default: Background | None = None


def set_default_background(background: Background | None) -> None:
    """The ``Background`` the executors run runs on (the Django app installs its own)."""
    global _default
    _default = background


def default_background() -> Background:
    global _default
    if _default is None:
        _default = Background()
    return _default
