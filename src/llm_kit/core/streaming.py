"""Streaming runs to a client without a framework: the server side of the SSE endpoints.

``RunServer`` does what the Django app's ``POST /stream/``, ``POST /threads/<id>/stream/`` and
``GET /runs/<id>/watch/`` do (checks, thread, run hooks, background runs, the queue) and returns
a ``Reply``: a status with a JSON body, or events. Your framework writes only the endpoint::

    server = RunServer(threads, background, graphs=registry)

    @app.post("/llm/stream/")                      # FastAPI, Starlette, aiohttp, ...
    async def stream(request):
        reply = await server.stream(await request.body(), owner_of(request))
        if reply.events is None:
            return JSONResponse(reply.body, status_code=reply.status)
        return StreamingResponse(reply.sse(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

The events and their format are those of ``llm_kit.core.runs``; ``sse()`` frames them as
Server-Sent Events, with ``id:`` set to each background event's ``seq`` (an ``EventSource``
reconnecting sends it back as ``Last-Event-ID``: pass it to ``watch(..., after=)``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from llm_kit.core import config as settings

__all__ = ["Reply", "RunServer", "sse", "with_keepalive"]

logger = logging.getLogger("llm_kit")


def sse(event: str, data: Any, seq: int | None = None) -> str:
    """One Server-Sent Event."""
    head = f"id: {seq}\n" if seq is not None else ""  # a reconnecting EventSource sends it back
    return f"{head}event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


_DONE = object()


async def with_keepalive(events: AsyncIterator[dict], interval: float | None) -> AsyncIterator[str]:
    """Format events as SSE, emitting a comment line when the run is quiet.

    The events are read by one task from start to end, so the run keeps one context: a
    ContextVar a run hook sets stays set for the whole run, and is reset where it was set."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=64)  # a slow client slows the run, not memory

    async def pump():
        it = events.__aiter__()
        try:
            async for item in it:
                await queue.put(item)
            await queue.put(_DONE)
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # handed to the reader, which raises it
            await queue.put(e)
        finally:
            if hasattr(it, "aclose"):
                with contextlib.suppress(BaseException):
                    await it.aclose()  # closed in this task, the one that started it

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=interval or None)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if item is _DONE:
                return
            if isinstance(item, BaseException):
                raise item
            yield sse(item["event"], item["data"], item.get("seq"))
    finally:
        if not task.done():
            task.cancel()  # the client left: stop the run's stream (a background run carries on)
        with contextlib.suppress(BaseException):
            await task


@dataclass
class Reply:
    """What to answer: ``events`` to stream, or ``status`` with a JSON ``body``."""

    status: int = 200
    body: dict[str, Any] | None = None
    events: AsyncIterator[dict] | None = None

    def sse(self, keepalive: float | None = None) -> AsyncIterator[str]:
        """The events as SSE text, with a keep-alive comment every ``SSE_KEEPALIVE`` seconds."""
        if self.events is None:
            raise ValueError("This reply has no events; answer with status and body.")
        interval = keepalive if keepalive is not None else settings.get("SSE_KEEPALIVE")
        return with_keepalive(self.events, interval)


def _error(status: int, message: str) -> Reply:
    return Reply(status, {"detail": message})


def _busy(run: Any) -> Reply:
    body: dict[str, Any] = {"detail": "This thread already has a run in progress."}
    if run is not None:
        body["run"] = run.to_json()
    return Reply(409, body)


class RunServer:
    """The stream and watch endpoints over ``threads`` (a ``Threads``) and ``background`` (a
    ``Background``). ``graphs``: a ``GraphRegistry`` (default: ``background``'s)."""

    def __init__(self, threads: Any, background: Any, *, graphs: Any = None) -> None:
        self.threads = threads
        self.background = background
        self.graphs = graphs if graphs is not None else background.graphs

    def _default_graph(self) -> str | None:
        default = getattr(self.graphs, "default_name", None)
        return default() if default is not None else None

    def _resolve(self, thread_id: Any, body: dict[str, Any], owner: Any) -> tuple[Any, bool]:
        """Sync: load (or create) the thread and validate the payload."""
        bg = self.background
        if thread_id is None:
            graph = body.get("graph") or self._default_graph()
            bg.graph(graph)  # raises UnknownGraph
            bg.validate_choice(graph, body.get("model"))  # before creating anything
            message = body.get("message")
            title = body.get("title") or (message if isinstance(message, str) else "")
            return self.threads.create(graph, owner, title=str(title)[:255]), True
        thread = self.threads.get(thread_id, owner)
        bg.validate_choice(thread.graph, body.get("model"))
        return thread, False

    def _prepare(self, thread: Any, body: dict[str, Any], owner: Any) -> Any:
        from llm_kit.core.hooks import prepare
        from llm_kit.core.runs import build_input

        bg = self.background
        config = bg.config_for(thread.thread_id, thread.graph, body, owner)
        return prepare(
            thread.graph,
            build_input(body),
            config,
            payload=body,
            owner=owner,
            thread=thread,
            graph_hook=bg.prepare_hook(thread.graph),
        )

    async def stream(self, body: Any, owner: Any, thread_id: Any = None) -> Reply:
        """Run on a thread (a new one when ``thread_id`` is None) and stream it.

        ``body``: the run payload (a dict, or JSON text/bytes). With ``"background": true`` the
        run is started detached: the reply streams it (``run``, then its events) but a client that
        leaves leaves it running. With ``"queue": true`` a busy thread doesn't refuse it."""
        from llm_kit.core.background.engine import RunBusy
        from llm_kit.core.errors import BadRequest, BudgetExceeded, UnknownGraph
        from llm_kit.core.hooks import HookFailed, RunRefused
        from llm_kit.core.runs import astream_run, error_message
        from llm_kit.core.threads import NotAllowed, ThreadNotFound, can_use_api

        if not can_use_api(owner):
            return _error(401, "Authentication required.")
        if isinstance(body, (bytes, str)):
            try:
                body = json.loads(body or b"{}")
            except ValueError:
                return _error(400, "Body must be a JSON object.")
        if not isinstance(body, dict):
            return _error(400, "Body must be a JSON object.")
        body = dict(body)
        bg = self.background
        queue = body.pop("queue", None)
        detached = body.pop("background", False) is True or queue is True
        failed = None  # a run hook that failed: the stream says so instead of running
        try:
            thread, created = await bg.call(self._resolve, thread_id, body, owner)
            if detached:
                run = await bg.astart(thread, body, owner, queue=queue if isinstance(queue, bool) else None)
            else:
                if (busy := await bg.call(bg.active_run, thread)) is not None:
                    raise RunBusy(busy)
                graph = await bg.call(bg.graph, thread.graph)
                try:
                    setup = await bg.call(self._prepare, thread, body, owner)
                except HookFailed as e:
                    logger.exception("Run hook failed for thread %s", thread.thread_id)
                    failed = error_message(e)
        except ThreadNotFound:
            return _error(404, "Thread not found.")
        except (NotAllowed, RunRefused) as e:
            return _error(403, str(e))
        except (UnknownGraph, BadRequest) as e:
            return _error(400, str(e))
        except BudgetExceeded as e:
            return _error(429, str(e))
        except RunBusy as e:
            return _busy(e.run)

        async def thread_event() -> AsyncIterator[dict]:
            if created:
                yield {"event": "thread", "data": {"id": thread.thread_id, "graph": thread.graph}}

        if detached:

            async def watching():
                async for item in thread_event():
                    yield item
                yield {"event": "run", "data": {"id": run.run_id, "status": run.status}}
                # From its first event. Leaving stops the watching, not the run.
                async for item in bg.watch(run, after=0):
                    yield item

            return Reply(events=watching())

        async def events():
            async for item in thread_event():
                yield item
            if failed is not None:
                yield {"event": "error", "data": {"message": failed}}
                return
            async for item in astream_run(graph, setup.input, setup.config, setup.contexts):
                yield item
            await bg.call(bg.touch_thread, thread.thread_id)
            await bg.aadvance(thread)  # a run queued meanwhile may start now

        return Reply(events=events())

    async def watch(self, run_id: Any, owner: Any, after: Any = None) -> Reply:
        """A background run's snapshot, then its events live, ending with a ``status`` event once
        it has finished. ``after`` (``?after=`` or the ``Last-Event-ID`` header): the events after
        that ``seq`` instead."""
        from llm_kit.core.background.engine import RunNotFound
        from llm_kit.core.threads import NotAllowed, can_use_api

        if not can_use_api(owner):
            return _error(401, "Authentication required.")
        bg = self.background
        try:
            run = await bg.call(bg.get_run, run_id, owner)
        except (RunNotFound, NotAllowed):
            return _error(404, "Run not found.")
        if after is not None:
            try:
                after = int(after)
            except (TypeError, ValueError):
                return _error(400, "after must be an event's seq (a whole number).")
            if after < 0:
                return _error(400, "after must be an event's seq (a whole number).")
        return Reply(events=bg.watch(run, after=after))

    async def cancel(self, run_id: Any, owner: Any) -> Reply:
        """Ask a background run to stop: 200 with the run, 404, or 409 when it had finished."""
        from llm_kit.core.background.engine import RunNotFound
        from llm_kit.core.threads import NotAllowed, can_use_api

        if not can_use_api(owner):
            return _error(401, "Authentication required.")
        bg = self.background
        try:
            run = await bg.call(bg.get_run, run_id, owner)
        except (RunNotFound, NotAllowed):
            return _error(404, "Run not found.")
        if not await bg.call(bg.cancel, run):
            return Reply(409, {"detail": "The run has already finished.", "run": run.to_json()})
        return Reply(200, run.to_json())
