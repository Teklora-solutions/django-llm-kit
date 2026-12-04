"""Wakes without a framework: agents that start work on their own, when something happens::

    from llm_kit.core import wakes
    from llm_kit.core.wakes import after, cron, every

    wakes.wake("billing.morning", agent="billing.clerk", when=cron("0 9 * * mon-fri"),
               task="Chase invoices overdue by more than a week.", act_as="bot-user-id", limit="1/h")
    wakes.wake("billing.review", agent="billing.manager", when=after("billing.clerk"),
               task="Review what the clerk just did: {data[summary]}", budget=2)

    engine = wakes.Wakes(background=runs)      # events and state in memory; Wakes(MyWakeStore(), ...)
    wakes.set_default_wakes(engine)            # where sources fire
    engine.tick()                              # every minute: schedules and polls
    engine.fire("billing.inbox", {"text": ...}, key=message_id)

Model, signal and webhook sources are the Django app's (``llm_kit.wakes``).
"""

from llm_kit.core.wakes.engine import Wakes, default_wakes, fire, set_default_wakes
from llm_kit.core.wakes.schedules import PollSource, at, cron, every, set_default_timezone
from llm_kit.core.wakes.sources import after
from llm_kit.core.wakes.spec import (
    Source,
    UnknownWake,
    Wake,
    WakeEvent,
    WakeSpec,
    all_wakes,
    get_wake,
    remove,
    wake,
)
from llm_kit.core.wakes.store import Duplicate, MemoryWakeStore, WakeLogRecord, WakeStateRecord, WakeStore

__all__ = [
    "Duplicate",
    "MemoryWakeStore",
    "PollSource",
    "Source",
    "UnknownWake",
    "Wake",
    "WakeEvent",
    "WakeLogRecord",
    "WakeSpec",
    "WakeStateRecord",
    "WakeStore",
    "Wakes",
    "after",
    "all_wakes",
    "at",
    "cron",
    "default_wakes",
    "every",
    "fire",
    "get_wake",
    "remove",
    "set_default_timezone",
    "set_default_wakes",
    "wake",
]
