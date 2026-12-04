"""Configure the recorder's sinks from ``LLM_KIT["RECORD_SINKS"]`` (called from ``AppConfig.ready``)."""

from __future__ import annotations

import logging

from llm_kit import conf
from llm_kit.core.observability import recorder
from llm_kit.core.observability.sinks import build_sinks as core_build_sinks

logger = logging.getLogger("llm_kit.observability")


def build_sinks(names) -> list:
    """Core sinks plus the Django app's ``"database"`` sink."""

    def database():
        from llm_kit.observability.sink import DatabaseSink

        return DatabaseSink()

    return core_build_sinks(names, {"database": database})


def configure() -> None:
    from llm_kit.core.observability.spend import spend
    from llm_kit.monitoring.breaker import observe
    from llm_kit.observability import spend_counter
    from llm_kit.observability.budgets import period_start, seed
    from llm_kit.observability.prices import lookup

    enabled = conf.get("OBSERVABILITY")
    names = conf.get("RECORD_SINKS")
    sinks = build_sinks(["database", "log"] if names is None else names) if enabled else []
    observers = [observe, spend.observe]
    counter = None
    if spend_counter.enabled():  # every process's spend, through the cache (Redis, Memcached)
        counter = spend_counter.CacheCounter()
        observers.append(spend_counter.SharedObserver(counter, period_start))
    recorder.configure(sinks, lookup, observers=observers if enabled else [])
    # Budgets: each period's recorded spend, plus what was spent since.
    spend.configure(seed, period_start, counter)
