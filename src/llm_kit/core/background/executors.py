"""Where background runs execute: ``LLM_KIT["RUN_EXECUTOR"]``.

* ``"thread"`` (default): a thread in this process. Nothing to set up; a run is lost if the
  process stops (a deploy, a restart), and is then marked ``lost``.
* ``"pkg.module:function"``: your own (a task queue); it is called with the run id (a string)
  once the run is saved, and must arrange for ``execute(run_id)`` to be called somewhere with
  the same stores.

``register("name", submit)`` adds a named one (the Django app adds ``"celery"`` and
``"django_q"``).
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable

__all__ = ["cancel_local", "get_executor", "join", "register", "register_local", "thread_executor"]

_lock = threading.Lock()
_running: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Task | None]] = {}
_threads: dict[str, threading.Thread] = {}


def thread_executor(run_id: str, background=None) -> None:
    """Run ``run_id`` on a thread here, on ``background`` (default: the installed one)."""
    if background is None:
        from llm_kit.core.background.engine import default_background

        background = default_background()

    def target():
        try:
            background.execute(run_id)
        finally:
            background.thread_done()
            with _lock:
                _threads.pop(run_id, None)

    thread = threading.Thread(target=target, daemon=True, name=f"llm-kit-run-{run_id[:8]}")
    with _lock:
        _threads[run_id] = thread
    thread.start()


_named: dict[str, Callable[[str], None]] = {"thread": thread_executor}


def register(name: str, submit: Callable[[str], None]) -> None:
    """Make ``RUN_EXECUTOR=name`` call ``submit(run_id)``."""
    _named[name] = submit


def get_executor(name: str) -> Callable[[str], None]:
    if callable(name):
        return name
    if name in _named:
        return _named[name]
    if ":" not in name and "." not in name:
        from llm_kit.core.errors import ConfigError

        known = ", ".join(f'"{n}"' for n in _named)
        raise ConfigError(f'RUN_EXECUTOR must be {known} or "pkg.module:function", not {name!r}.')
    from llm_kit.core.graphs import import_target

    return import_target(name)


# ------------------------------------------------------------------ runs executing in this process


def register_local(run_id: str, loop: asyncio.AbstractEventLoop, task: asyncio.Task | None) -> None:
    with _lock:
        _running[run_id] = (loop, task)


def unregister_local(run_id: str) -> None:
    with _lock:
        _running.pop(run_id, None)


def cancel_local(run_id: str) -> bool:
    """Cancel a run executing in this process at once (others notice the flag within a second)."""
    with _lock:
        entry = _running.get(run_id)
    if entry is None or entry[1] is None:
        return False
    loop, task = entry
    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(task.cancel)
        return True
    return False


def join(run_id: str, timeout: float | None = None) -> bool:
    """Wait for a run started by the thread executor in this process (tests, scripts).
    True once it has finished (or was never running here)."""
    with _lock:
        thread = _threads.get(run_id)
    if thread is None:
        return True
    thread.join(timeout)
    return not thread.is_alive()
