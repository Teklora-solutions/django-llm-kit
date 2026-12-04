"""Recording every model call, tool call and run: tokens, cost, latency, fallbacks, errors.

from llm_kit.core.observability import context, classify_error

with context(user=user.pk, tenant="acme"):
    ...
"""

from collections.abc import Callable
from typing import Any

from llm_kit.core.observability.classify import RETRYABLE, classify_error, is_retryable
from llm_kit.core.observability.context import context, current
from llm_kit.core.observability.cost import PriceLookup
from llm_kit.core.observability.handler import ObservabilityHandler, get_handler, handler
from llm_kit.core.observability.recorder import Recorder, Sink, recorder
from llm_kit.core.observability.records import CallRecord, RunRecord, ToolRecord
from llm_kit.core.observability.sinks import LogSink, OTelSink, build_sinks


def setup(
    sinks: Any = None,
    *,
    price_lookup: PriceLookup | None = None,
    observers: list[Callable[[CallRecord], None]] | None = None,
) -> None:
    """Start recording without a framework (the Django app does this itself at start-up).

    ``sinks``: ``RECORD_SINKS``-style names or sink objects; default ``RECORD_SINKS``, else
    ``["log"]``. Nothing is recorded when ``OBSERVABILITY`` is off. ``price_lookup``:
    ``fn(model_ref) -> Prices | None``, for costs; without it calls are recorded without a cost.
    """
    from llm_kit.core import config

    if not config.get("OBSERVABILITY"):
        recorder.configure([], None, [])
        return
    if sinks is None:
        sinks = config.get("RECORD_SINKS")
    names = ["log"] if sinks is None else sinks
    recorder.configure(build_sinks(names), price_lookup, observers)


def flush(timeout: float = 10.0) -> bool:
    """Wait for pending records to be written (tests, scripts, before exit)."""
    return recorder.flush(timeout)


__all__ = [
    "RETRYABLE",
    "CallRecord",
    "LogSink",
    "OTelSink",
    "ObservabilityHandler",
    "Recorder",
    "RunRecord",
    "Sink",
    "ToolRecord",
    "classify_error",
    "context",
    "current",
    "flush",
    "get_handler",
    "build_sinks",
    "handler",
    "is_retryable",
    "recorder",
    "setup",
]
