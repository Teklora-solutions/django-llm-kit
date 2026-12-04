"""How a background run's events reach the people watching it, as they happen (nothing is stored).

A bus has ``async publish(run_id, event)`` and ``subscribe(run_id)``, an async context manager
giving an ``asyncio.Queue`` of the run's events. ``LLM_KIT["RUN_EVENTS"]``:

* ``"local"``: watchers in this process only. Enough with the ``"thread"`` executor and one
  web process.
* ``"channels"``: a shared bus, so a run in a worker reaches a watcher in any process: the one
  given to ``set_bus`` (``RedisBus``, or ``ChannelsBus`` over a Channels layer). The Django app
  uses its ``CHANNEL_LAYERS``.
* ``"auto"`` (default): the shared bus when there is one, else ``"local"``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import weakref
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from typing import Any

QUEUE_SIZE = 1000  # per watcher; past it a slow watcher misses tokens, never other events


def _put(queue: asyncio.Queue, event: dict) -> None:
    if queue.full():
        if event.get("event") == "token":
            return
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()  # make room: the oldest goes
    queue.put_nowait(event)


class LocalBus:
    name = "local"

    def __init__(self) -> None:
        self._watchers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = defaultdict(set)
        self._lock = threading.Lock()

    async def publish(self, run_id: str, event: dict) -> None:
        with self._lock:
            watchers = list(self._watchers.get(run_id, ()))
        for loop, queue in watchers:
            with contextlib.suppress(RuntimeError):  # that watcher's loop has closed
                loop.call_soon_threadsafe(_put, queue, event)

    @contextlib.asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue]:
        entry = (asyncio.get_running_loop(), asyncio.Queue(QUEUE_SIZE))
        with self._lock:
            self._watchers[run_id].add(entry)
        try:
            yield entry[1]
        finally:
            with self._lock:
                self._watchers[run_id].discard(entry)
                if not self._watchers[run_id]:
                    del self._watchers[run_id]


def _group(run_id: str) -> str:
    return f"llm_kit.run.{run_id.replace('-', '')}"


class ChannelsBus:
    """Events go through a Channels group per run."""

    name = "channels"

    def __init__(self, layer: Any) -> None:
        self.layer = layer

    async def publish(self, run_id: str, event: dict) -> None:
        await self.layer.group_send(_group(run_id), {"type": "llm_kit.run.event", "event": event})

    @contextlib.asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue]:
        channel = await self.layer.new_channel()
        await self.layer.group_add(_group(run_id), channel)
        queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)

        async def pump():
            while True:
                message = await self.layer.receive(channel)
                if isinstance(message, dict) and isinstance(message.get("event"), dict):
                    _put(queue, message["event"])

        task = asyncio.create_task(pump())
        try:
            yield queue
        finally:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            await self.layer.group_discard(_group(run_id), channel)


class RedisBus:
    """Events through Redis pub/sub (``redis.asyncio``), a channel per run. Give it the URL: each
    event loop (a run has its own) gets its own connection."""

    name = "redis"

    def __init__(self, url: str, **options: Any) -> None:
        self.url, self.options = url, options
        self._clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _client(self):
        import redis.asyncio as redis

        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None:
            client = self._clients[loop] = redis.Redis.from_url(self.url, **self.options)
        return client

    async def publish(self, run_id: str, event: dict) -> None:
        await self._client().publish(_group(run_id), json.dumps(event))

    @contextlib.asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue]:
        pubsub = self._client().pubsub()
        await pubsub.subscribe(_group(run_id))
        queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)

        async def pump():
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message and message.get("type") == "message":
                    with contextlib.suppress(ValueError, TypeError):
                        _put(queue, json.loads(message["data"]))

        task = asyncio.create_task(pump())
        try:
            yield queue
        finally:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(_group(run_id))
                await pubsub.aclose()


_local = LocalBus()
_shared: Any = None
_factory: Callable[[], Any] | None = None


def set_bus(bus: Any) -> None:
    """The shared bus for ``RUN_EVENTS`` ``"channels"``/``"auto"`` (``None``: none)."""
    global _shared
    _shared = bus


def set_bus_factory(factory: Callable[[], Any] | None) -> None:
    """Replace how the bus is chosen (the Django app reads ``CHANNEL_LAYERS``)."""
    global _factory
    _factory = factory


def get_bus() -> Any:
    if _factory is not None:
        return _factory()
    from llm_kit.core import config
    from llm_kit.core.errors import ConfigError

    mode = config.get("RUN_EVENTS")
    if mode not in ("auto", "local", "channels"):
        raise ConfigError(f'RUN_EVENTS must be "auto", "local" or "channels", not {mode!r}.')
    if mode == "local" or (mode == "auto" and _shared is None):
        return _local
    if _shared is None:
        raise ConfigError('RUN_EVENTS="channels" needs a shared bus: background.bus.set_bus(RedisBus(url)).')
    return _shared
