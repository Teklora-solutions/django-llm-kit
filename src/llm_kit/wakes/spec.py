"""Declaring wakes: *when this happens, give this agent this task* (see ``llm_kit.core.wakes.spec``)."""

from __future__ import annotations

from llm_kit.core.wakes.spec import (
    BUSY,
    THREADS,
    Source,
    UnknownWake,
    Wake,
    WakeEvent,
    WakeSpec,
    _registry,
    all_wakes,
    declare_agent_wakes,
    get_wake,
    parse_limit,
    remove,
    wake,
)
from llm_kit.core.wakes.spec import check as _check

__all__ = [
    "BUSY",
    "THREADS",
    "Source",
    "UnknownWake",
    "Wake",
    "WakeEvent",
    "WakeSpec",
    "_registry",
    "all_wakes",
    "check",
    "declare_agent_wakes",
    "get_wake",
    "parse_limit",
    "remove",
    "wake",
]


def check() -> list[str]:
    """Problems with the wake declarations: targets that aren't agents or graphs in ``GRAPHS``."""
    from llm_kit.runtime.graphs import graph_names

    return _check(graph_names())
