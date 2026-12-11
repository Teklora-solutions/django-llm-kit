"""Background runs on the installed ``Background`` (``default_background()``), as functions with
the Django app's signatures: what ``llm_kit.background`` is without Django."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

from llm_kit.core.background.engine import default_background

__all__ = [
    "aadvance",
    "active_run",
    "advance",
    "aexecute",
    "astart",
    "cancel",
    "execute",
    "get_run",
    "refresh",
    "start",
    "waiting_runs",
    "watch",
    "watch_sync",
]


def owner_of(owner: Any = None, user: Any = None, tenant: Any = None) -> Any:
    """``owner``, or an ``Owner`` for ``user`` (an id or a user object) in ``tenant``."""
    if owner is not None:
        return owner
    from llm_kit.core.threads import Owner

    return Owner(user=user, tenant=tenant)


def start(thread: Any, payload: dict[str, Any], owner: Any = None, *, user: Any = None, tenant: Any = None, **kw: Any):
    """Start a run of ``thread``'s graph in the background (``Background.start``)."""
    return default_background().start(thread, payload, owner_of(owner, user, tenant), **kw)


async def astart(
    thread: Any, payload: dict[str, Any], owner: Any = None, *, user: Any = None, tenant: Any = None, **kw: Any
):
    return await default_background().astart(thread, payload, owner_of(owner, user, tenant), **kw)


def cancel(run: Any) -> bool:
    return default_background().cancel(run)


def get_run(run_id: str, who: Any = None) -> Any:
    """The run, if ``who`` may use its thread (``NotAllowed`` otherwise, ``RunNotFound``)."""
    return default_background().get_run(run_id, who)


def refresh(run: Any) -> Any:
    return default_background().refresh(run)


def watch(run: Any, after: int | None = None) -> AsyncIterator[dict]:
    return default_background().watch(run, after=after)


def watch_sync(run: Any, after: int | None = None) -> Iterator[dict]:
    """``watch`` for synchronous code: the same events, on a loop thread to the side."""
    from llm_kit.core.syncstream import sync_stream

    return sync_stream(watch(run, after=after))


def execute(run_id: str) -> None:
    default_background().execute(run_id)


async def aexecute(run_id: str) -> None:
    await default_background().aexecute(run_id)


def advance(thread: Any) -> Any:
    return default_background().advance(thread)


async def aadvance(thread: Any) -> Any:
    return await default_background().aadvance(thread)


def active_run(thread: Any) -> Any:
    return default_background().active_run(thread)


def waiting_runs(thread: Any) -> list:
    return default_background().waiting_runs(thread)
