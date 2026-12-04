"""Each background run's events, kept for a while so a watcher can start from any point (see
``llm_kit.core.background.log``).

Where it lives (``RUN_EVENT_LOG``): ``"cache"``, the Django cache ``RUN_EVENT_LOG_CACHE``
(Redis, Memcached: shared by every process); ``"memory"``, this process only (enough with the
thread executor and one web process); ``"auto"`` (the default), the cache unless it is a local
memory or dummy cache; ``"off"``, no log: watchers get live events only and no ``seq``.
"""

from __future__ import annotations

from llm_kit import conf
from llm_kit.core.background.log import (
    CHUNK,
    FILL_TRIES,
    FLUSH_EVERY,
    CacheStore,
    EventLog,
    MemoryStore,
    Writer,
    _memory,
    close_writer,
    open_writer,
    send,
)

__all__ = [
    "CHUNK",
    "FILL_TRIES",
    "FLUSH_EVERY",
    "CacheStore",
    "EventLog",
    "MemoryStore",
    "Writer",
    "close_writer",
    "get_log",
    "open_writer",
    "send",
]

_LOCAL_CACHES = ("django.core.cache.backends.locmem.LocMemCache", "django.core.cache.backends.dummy.DummyCache")


def get_log() -> EventLog | None:
    """The configured log, or ``None`` when ``RUN_EVENT_LOG`` is ``"off"``."""
    from llm_kit.core.errors import ConfigError

    kind = conf.get("RUN_EVENT_LOG") or "off"
    size, ttl = conf.get("RUN_EVENT_LOG_SIZE"), conf.get("RUN_EVENT_LOG_TTL")
    if kind == "off":
        return None
    if kind == "memory":
        return EventLog(_memory, size, ttl)
    if kind in ("cache", "auto"):
        from django.conf import settings
        from django.core.cache import caches

        alias = conf.get("RUN_EVENT_LOG_CACHE")
        backend = settings.CACHES.get(alias, {}).get("BACKEND", "") if alias in settings.CACHES else ""
        if kind == "auto" and (not backend or backend in _LOCAL_CACHES):
            return EventLog(_memory, size, ttl)
        if alias not in settings.CACHES:
            raise ConfigError(f"RUN_EVENT_LOG_CACHE={alias!r} is not in CACHES.")
        return EventLog(CacheStore(caches[alias]), size, ttl)
    raise ConfigError(f'RUN_EVENT_LOG must be "auto", "cache", "memory" or "off", not {kind!r}.')
