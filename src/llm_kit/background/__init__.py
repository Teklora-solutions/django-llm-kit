"""Background runs: runs that keep going without the request that started them, and that
anyone allowed to use the thread can watch or cancel::

    from llm_kit import background

    run = background.start(thread, {"message": "Audit last month's invoices"}, user=request.user)
    ...
    async for event in background.watch(run):   # a snapshot, then live events
        ...
    async for event in background.watch(run, after=41):  # every event after seq 41
        ...
    run.cancel()

Outside Django they run on the installed ``Background`` (``set_default_background``).
Agents: ``llm_kit.agents.start(name, task, user=...)``. Over HTTP and WebSocket: send
``"background": true`` with a run, and watch with ``llm/runs/<id>/watch/`` (see the
streaming guide). Where runs execute: ``RUN_EXECUTOR``; how events reach watchers:
``RUN_EVENTS``; where they are kept for replay: ``RUN_EVENT_LOG``.
"""

from llm_kit.core.framework import django_app

if django_app():
    from llm_kit.background.events import apublish, publish, run_id_of
    from llm_kit.background.service import (
        RunBusy,
        aadvance,
        active_run,
        advance,
        aexecute,
        astart,
        cancel,
        execute,
        get_run,
        refresh,
        runs_for,
        start,
        waiting_runs,
        watch,
        watch_sync,
    )
    from llm_kit.background.signals import run_finished

    __all__ = [
        "RunBusy",
        "aadvance",
        "active_run",
        "advance",
        "aexecute",
        "apublish",
        "astart",
        "cancel",
        "execute",
        "get_run",
        "publish",
        "refresh",
        "run_finished",
        "run_id_of",
        "runs_for",
        "start",
        "waiting_runs",
        "watch",
        "watch_sync",
    ]

else:
    from llm_kit.core.background import (
        Background,
        RunBusy,
        RunNotFound,
        apublish,
        default_background,
        publish,
        run_id_of,
        set_default_background,
    )
    from llm_kit.core.background.api import (
        aadvance,
        active_run,
        advance,
        aexecute,
        astart,
        cancel,
        execute,
        get_run,
        refresh,
        start,
        waiting_runs,
        watch,
        watch_sync,
    )
    from llm_kit.core.framework import needs_django

    __all__ = [
        "Background",
        "RunBusy",
        "RunNotFound",
        "aadvance",
        "active_run",
        "advance",
        "aexecute",
        "apublish",
        "astart",
        "cancel",
        "default_background",
        "execute",
        "get_run",
        "publish",
        "refresh",
        "run_id_of",
        "set_default_background",
        "start",
        "waiting_runs",
        "watch",
        "watch_sync",
    ]

    __getattr__ = needs_django(
        __name__,
        {"run_finished", "runs_for"},
        "Elsewhere, pass on_finished=[...] to Background.",
    )
