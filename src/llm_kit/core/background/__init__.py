"""Background runs without a framework: runs that keep going without the request that started
them, that anyone allowed to use the thread can watch or cancel::

    from llm_kit.core.background import Background
    from llm_kit.core.threads import Owner, Threads

    threads = Threads(graphs=registry.get)
    runs = Background(graphs=registry, threads=threads.store)   # stores in memory by default

    thread = threads.create("support", me)
    run = runs.start(thread, {"message": "Audit last month's invoices"}, me)
    async for event in runs.watch(run):        # a snapshot, then live events
        ...
    runs.cancel(run)

Runs execute where ``RUN_EXECUTOR`` says (a thread here by default); their events reach
watchers through the bus (``RUN_EVENTS``) and are kept for replay in the event log
(``RUN_EVENT_LOG``). For several processes, give ``Background`` a shared ``RunStore`` and set
a shared bus and log (``bus.set_bus(RedisBus(url))``, ``log.set_log_store(RedisLogStore(client))``).
"""

from llm_kit.core.background.engine import (
    Background,
    RunBusy,
    RunNotFound,
    default_background,
    set_default_background,
)
from llm_kit.core.background.events import apublish, publish, run_id_of
from llm_kit.core.background.records import (
    ACTIVE,
    FINISHED,
    RUN_KEY,
    WAITING,
    Conflict,
    MemoryRunStore,
    RunRecord,
    RunStore,
)

__all__ = [
    "ACTIVE",
    "FINISHED",
    "RUN_KEY",
    "WAITING",
    "Background",
    "Conflict",
    "MemoryRunStore",
    "RunBusy",
    "RunNotFound",
    "RunRecord",
    "RunStore",
    "apublish",
    "default_background",
    "publish",
    "run_id_of",
    "set_default_background",
]
