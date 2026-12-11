"""Drive an async iterator from synchronous code (sync views, task workers).

``sync_stream(aiterable)`` runs the async iterator on a dedicated thread with its own event
loop and yields its events to the caller as they arrive, so a synchronous worker (a Django-Q,
RQ or Celery task, a WSGI view) can consume ``agents.stream(...)`` / ``agents.watch(...)``
without bridging loops itself. Closing the returned iterator stops the producer: the async
iterator is closed, which cancels a streamed run's remaining work (a background run keeps
going, as it does for any watcher that goes away).

Calling it from inside a running event loop raises ``RuntimeError``: blocking that loop to
wait for the producer thread would deadlock, and ``async for`` is right there.
"""

from __future__ import annotations

import asyncio
import contextlib
import queue
import threading
from collections.abc import AsyncIterator, Iterator
from typing import Any, TypeVar

__all__ = ["sync_stream"]

T = TypeVar("T")

_END = object()


class _Failed:
    def __init__(self, exc: BaseException):
        self.exc = exc


async def _produce(aiterable: AsyncIterator[T], out: queue.Queue[Any], stop: asyncio.Event) -> None:
    agen = aiterable.__aiter__()
    try:
        while not stop.is_set():
            nxt = asyncio.ensure_future(agen.__anext__())
            stopped = asyncio.ensure_future(stop.wait())
            done, _ = await asyncio.wait({nxt, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if nxt not in done:  # the consumer went away: stop pulling, close below
                nxt.cancel()
                with contextlib.suppress(asyncio.CancelledError, RuntimeError):
                    await nxt
                break
            stopped.cancel()
            try:
                item = nxt.result()
            except StopAsyncIteration:
                break
            out.put(item)
    except BaseException as exc:  # delivered to the consumer, from its own stack
        out.put(_Failed(exc))
    finally:
        with contextlib.suppress(Exception, RuntimeError):
            await agen.aclose()
        out.put(_END)


def sync_stream(aiterable: AsyncIterator[T], *, thread_name: str = "llm-kit-sync-stream") -> Iterator[T]:
    """A synchronous iterator over ``aiterable``'s events, produced on its own loop thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("sync_stream() was called from inside a running event loop; use `async for` instead.")
    out: queue.Queue[Any] = queue.Queue()
    stop = threading.Event()

    def target() -> None:
        loop = asyncio.new_event_loop()
        stop_event: asyncio.Event | None = None

        def ask_stop() -> None:
            if loop.is_running() and stop_event is not None:
                loop.call_soon_threadsafe(stop_event.set)

        watcher = threading.Thread(target=lambda: (stop.wait(), ask_stop()), daemon=True)
        watcher.start()

        async def main() -> None:
            nonlocal stop_event
            stop_event = asyncio.Event()
            if stop.is_set():
                stop_event.set()
            await _produce(aiterable, out, stop_event)

        try:
            loop.run_until_complete(main())
        except BaseException as exc:  # _produce reports its own failures; this is a safety net
            out.put(_Failed(exc))
            out.put(_END)
        finally:
            with contextlib.suppress(RuntimeError):
                loop.close()

    thread = threading.Thread(target=target, name=thread_name, daemon=True)
    thread.start()
    try:
        while True:
            item = out.get()
            if item is _END:
                break
            if isinstance(item, _Failed):
                raise item.exc
            yield item
    finally:
        stop.set()
        thread.join()
