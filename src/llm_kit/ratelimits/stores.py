"""Shared counts for rate limits, in Django's cache (the stores are in
``llm_kit.core.touchpoints.ratelimit_stores``).

``CacheStore`` works with any cache backend that has atomic ``incr`` (Redis, Memcached; the
local-memory cache counts per process). ``RedisStore`` is used when the default cache is Redis
(Django's ``RedisCache`` or django-redis): a sliding one-minute window, so it never goes over.
"""

from __future__ import annotations

from llm_kit.core.touchpoints.ratelimit_stores import PREFIX, RedisStore
from llm_kit.core.touchpoints.ratelimit_stores import CacheStore as _CacheStore

__all__ = ["PREFIX", "CacheStore", "RedisStore", "redis_client"]


class CacheStore(_CacheStore):
    """Counts in a Django cache (default: ``django.core.cache.cache``)."""

    def __init__(self, cache=None) -> None:
        if cache is None:
            from django.core.cache import cache
        super().__init__(cache)


def redis_client(cache):
    """The raw client behind a Django Redis cache (Django's own, or django-redis), or None."""
    client = getattr(cache, "client", None)
    if client is not None and hasattr(client, "get_client"):  # django-redis
        try:
            return client.get_client(write=True)
        except TypeError:
            pass
    inner = getattr(cache, "_cache", None)  # django.core.cache.backends.redis.RedisCache
    if inner is not None and hasattr(inner, "get_client"):
        return inner.get_client(None, write=True)
    return None
