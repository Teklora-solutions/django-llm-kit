"""Media made in the background: a video takes minutes, longer than a request should wait.

``tp.start_video(...)`` (or ``tp.start(kind, ...)``) saves a ``BackgroundRun`` with
``kind="media"`` and returns it at once. It runs where background runs run (``RUN_EXECUTOR``:
a thread, Celery, Django-Q2 or your own), with everything background runs have:

* ``background.watch(run)`` (SSE ``llm/runs/<id>/watch/``, WebSocket ``watch``): ``progress``
  events (``submitted``, then the provider's status and progress), a ``media`` event with the
  result, then the final ``status``;
* ``run.cancel()`` from any process (the provider's job is cancelled too when it can be);
* lost-run detection, and the ``run_finished`` signal, plus ``media_job_finished`` (below).

The job's media are saved to storage (``MEDIA_STORAGE``, under ``MEDIA_PATH``/jobs/<run id>/)
before the run is ``done``; ``run.result`` has their names and URLs, the text, units, cost and
model. While it runs, ``run.result["job"]`` has the provider's job id.

A media job has no thread. Who may watch or cancel it is decided by who started it (the same
rules as threads: its user, its visitor, staff). The logic is ``llm_kit.core.media.jobs`` and
``Background.start_media``; here runs are ``BackgroundRun`` rows.
"""

from __future__ import annotations

import asyncio  # noqa: F401  (tests patch asyncio.wait_for through this module)
from typing import Any

from asgiref.sync import sync_to_async

from llm_kit.core.media.jobs import INPUT_LIMIT, RunWatcher, keep, pack, unpack, wake_local
from llm_kit.models import BackgroundRun

__all__ = [
    "INPUT_LIMIT",
    "astart",
    "keep",
    "notify",
    "pack",
    "run",
    "start",
    "unpack",
    "wake_local",
]


def _engine():
    from llm_kit.background.service import engine

    return engine


def start(
    tp: Any,
    kind: str,
    request: dict[str, Any],
    *,
    params: dict[str, Any] | None = None,
    requested: str | None = None,
    owner: Any = None,
    user=None,
    tenant: Any = None,
    wait: float | None = None,
) -> BackgroundRun:
    """Start a media job in the background and return its ``BackgroundRun`` at once.

    It acts for ``owner`` (an ``access.Owner``) or ``user``/``tenant``: their keys, saved
    settings and budgets. A caller over budget, a model they may not use or a missing key is
    refused here, before anything is saved."""
    from llm_kit.background.service import _owner

    owner = _owner(owner, user=user, tenant=tenant)
    return _engine().start_media(tp, kind, request, params=params, requested=requested, owner=owner, wait=wait)


async def astart(tp: Any, kind: str, request: dict[str, Any], **kw: Any) -> BackgroundRun:
    return await sync_to_async(start)(tp, kind, request, **kw)


class _Watcher(RunWatcher):
    def __init__(self, run: BackgroundRun, background: Any = None) -> None:
        super().__init__(run, background if background is not None else _engine())


async def run(run: BackgroundRun) -> dict[str, Any]:
    """Make a media job's media (what ``background`` runs for ``kind="media"``). Returns
    ``run.result``. Raises like a media call (``ContentRefused``, ``MediaJobTimeout``...)."""
    from llm_kit.core.media.jobs import run_media

    engine = _engine()
    return await run_media(engine, run, _Watcher(run, engine))


def notify(job_id: str) -> int:
    """A provider said job ``job_id`` changed: its running media job checks it now. Returns how
    many runs were told (0 when no running job has that id)."""
    return _engine().notify_media(job_id)
