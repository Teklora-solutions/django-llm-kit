"""Media made in the background: a video takes minutes, longer than a request should wait.

``tp.start_video(...)`` (or ``tp.start(kind, ...)``) saves a background run with
``kind="media"`` and returns it at once (``Background.start_media``). It runs where background
runs run (``RUN_EXECUTOR``: a thread, a task queue, your own), with everything they have:

* ``background.watch(run)``: ``progress`` events (``submitted``, then the provider's status and
  progress), a ``media`` event with the result, then the final ``status``;
* ``background.cancel(run)`` from any process (the provider's job is cancelled too when it can be);
* lost-run detection and ``on_finished``.

The job's media are saved to storage (``set_default_storage``, under ``MEDIA_PATH``/jobs/<run id>/)
before the run is ``done``; ``run.result`` has their names and URLs, the text, units, cost and
model. While it runs, ``run.result["job"]`` has the provider's job id. A provider's webhook
(``llm_kit.core.media.webhooks.receive``) makes the job check at once.

A media job has no thread. Who may watch or cancel it is decided by who started it (the same
rules as threads: its user, its visitor, staff).
"""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any

from llm_kit.core import config as conf
from llm_kit.core.errors import BadRequest
from llm_kit.core.media import backends as mb
from llm_kit.core.media.calls import JobWatcher
from llm_kit.core.media.types import Media, MediaResult

__all__ = ["INPUT_LIMIT", "RunWatcher", "keep", "pack", "request_config", "run_media", "unpack", "wake_local"]

logger = logging.getLogger("llm_kit")

INPUT_LIMIT = 25 << 20  # bytes of media a job may be given inline (pass a URL for more)


# ------------------------------------------------------------------ the request, saved


def _pack(value: Any, budget: list[int]) -> Any:
    if isinstance(value, Media):
        if value.url is not None and value.data is None:
            return {"__media__": {"url": value.url, "mime_type": value.mime_type, "name": value.name}}
        data = value.read()
        budget[0] += len(data)
        if budget[0] > INPUT_LIMIT:
            raise BadRequest("Media given to a background job is too large to keep with it; pass a URL instead.")
        packed = {"data": base64.b64encode(data).decode(), "mime_type": value.mime_type, "name": value.name}
        return {"__media__": packed}
    if isinstance(value, (list, tuple)):
        return [_pack(v, budget) for v in value]
    if isinstance(value, dict):
        return {k: _pack(v, budget) for k, v in value.items()}
    return value


def pack(request: dict[str, Any]) -> dict[str, Any]:
    """``request`` as JSON to keep with the run: media inline (base64) or as their URLs."""
    import json

    packed = _pack(request, [0])
    try:
        json.dumps(packed)
    except TypeError as e:
        raise BadRequest(f"A background media job's request must be JSON (or media): {e}") from e
    return packed


def unpack(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"__media__"}:
            return Media.of(value["__media__"])
        return {k: unpack(v) for k, v in value.items()}
    if isinstance(value, list):
        return [unpack(v) for v in value]
    return value


def request_config(owner: Any, run_id: str | None = None) -> dict[str, Any]:
    """The config a job's media call runs with: its caller (keys, saved settings, budgets)."""
    from llm_kit.core.touchpoints.touchpoint import with_caller

    config: dict[str, Any] = {"metadata": {"llm_kit_media_job": run_id}} if run_id else {}
    if owner is not None and (owner.is_authenticated or owner.tenant_id):
        return with_caller(config, owner)
    return config


# ------------------------------------------------------------------ running (in the worker)

_wakes: dict[str, asyncio.Event] = {}


def wake_local(run_id: str) -> None:
    """A webhook said the job changed: check it now (called by the run's watchdog)."""
    event = _wakes.get(run_id)
    if event is not None:
        event.set()


class RunWatcher(JobWatcher):
    """Reports a job's progress on its background run, and waits between checks until a webhook
    (``wake_local``) or the next check is due."""

    def __init__(self, run: Any, background: Any = None) -> None:
        self.run = run
        self.background = background
        self.job: dict[str, Any] = {}
        self.backend: Any = None
        self.kind = (run.payload or {}).get("kind", "")
        self.last: tuple | None = None

    def extra_params(self, ref: str, backend: Any = None) -> dict[str, Any]:
        from llm_kit.core.media import webhooks

        return webhooks.submit_params(ref, backend)

    async def save_job(self) -> None:
        bg = self.background
        await bg.call(bg.store.update, self.run.run_id, result={"job": self.job})

    async def submitted(self, ref: str, job_id: str, backend: Any) -> None:
        from llm_kit.core.background import log

        provider_id = job_id
        if callable(getattr(backend, "provider_job_id", None)):
            provider_id = backend.provider_job_id(job_id)
        self.backend = backend
        self.job = {"id": job_id, "provider_id": provider_id, "model": ref}
        await self.save_job()
        data = {"status": "submitted", "model": ref, "job": job_id}
        await log.send(self.run.run_id, {"event": "progress", "data": data})

    async def progress(self, ref: str, job_id: str, state: mb.JobState) -> None:
        from llm_kit.core.background import log

        now = (state.status, state.progress)
        if now == self.last:
            return
        self.last = now
        data = {"status": state.status, "progress": state.progress, "model": ref}
        await log.send(self.run.run_id, {"event": "progress", "data": data})

    async def pause(self, ref: str, seconds: float) -> None:
        from llm_kit.core.media import webhooks

        if webhooks.expected(ref, self.backend):  # the provider says when: check rarely meanwhile
            seconds = max(seconds, float(conf.get("MEDIA_WEBHOOK_POLL_EVERY") or 60))
        event = _wakes.setdefault(self.run.run_id, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=seconds)
        except TimeoutError:
            pass
        event.clear()


async def run_media(background: Any, run: Any, watcher: RunWatcher | None = None) -> dict[str, Any]:
    """Make a media job's media (what a ``Background`` runs for ``kind="media"``). Returns
    ``run.result``. Raises like a media call (``ContentRefused``, ``MediaJobTimeout``...)."""
    from llm_kit.core.background import log
    from llm_kit.core.media import calls
    from llm_kit.core.media.kinds import get_kind
    from llm_kit.core.touchpoints.touchpoint import get_touchpoint

    payload = run.payload or {}
    tp = get_touchpoint(payload["touchpoint"])
    kind = get_kind(payload["kind"])
    config = request_config(background.owner_of(run), run.run_id)
    call = await background.call(tp._media, kind.name, payload.get("model"), config)
    request = unpack(payload.get("request") or {})
    wait = payload.get("wait") or conf.get("MEDIA_BACKGROUND_WAIT")
    watcher = watcher or RunWatcher(run, background)
    _wakes[run.run_id] = asyncio.Event()
    try:
        result = await calls.run_async(call, request, payload.get("params") or {}, wait, watcher)
    except asyncio.CancelledError:
        if watcher.job and watcher.backend is not None:
            try:
                await asyncio.shield(mb.acancel(watcher.backend, kind.name, watcher.job["id"]))
            except Exception:
                logger.warning("Could not cancel media job %s at the provider", watcher.job["id"], exc_info=True)
        raise
    finally:
        _wakes.pop(run.run_id, None)
    await calls.afetched(result)
    kept = await keep(result, run.run_id, call=background.call)
    if watcher.job:
        kept["job"] = watcher.job
    await log.send(run.run_id, {"event": "media", "data": kept})
    return kept


async def keep(result: MediaResult, run_id: str, *, call: Any = None) -> dict[str, Any]:
    """Save the result's media to storage; the result as JSON with their names and URLs.
    ``call``: how sync code runs from here (default: a worker thread)."""
    from llm_kit.core.media.types import default_storage

    call = call or asyncio.to_thread
    storage = await call(default_storage)
    prefix = str(conf.get("MEDIA_PATH") or "llm_kit/media/").rstrip("/")
    out = result.to_json()
    for i, (media, entry) in enumerate(zip(result.media, out["media"], strict=True), start=1):
        saved = await media.asave(storage, f"{prefix}/jobs/{run_id}/{i}{media.extension}")
        entry["name"] = saved
        try:
            entry["url"] = await asyncio.to_thread(storage.url, saved)
        except Exception:  # a storage without URLs
            entry.pop("url", None)
    return out
