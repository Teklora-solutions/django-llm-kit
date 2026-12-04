"""Wakes: agents that start work on their own, when something happens.

Declare them next to your agents (``<your_app>/agents.py`` or ``<your_app>/wakes.py``, both
imported at start-up)::

    from llm_kit import wakes
    from llm_kit.wakes import after, cron, on_save

    wakes.wake(
        "billing.new-invoice",
        agent="billing.clerk",
        when=on_save(Invoice, created=True),
        task="Check invoice {data[pk]} for mistakes before it is sent.",
        act_as="billing-bot",
    )

    wakes.wake("billing.review", agent="billing.manager", when=after("billing.clerk"),
               task="Review what the clerk just did: {data[summary]}", budget=2)

    wakes.wake("billing.morning", agent="billing.clerk", when=cron("0 9 * * mon-fri"),
               task="Chase invoices overdue by more than a week.", act_as="billing-bot", limit="1/h")

Schedules and poll sources need the ticker every minute (``manage.py llm_kit_wake`` or the
``llm_kit.wake_tick`` task); webhooks arrive at ``POST llm/wakes/<slug>/`` (``on_webhook``).

Anything else can wake one too: ``wakes.fire("billing.inbox", data={"text": ...}, key=message_id)``
from a queue consumer or a command, a ``Source`` subclass that pushes events, or a ``PollSource``
subclass the ticker asks for new ones.

Each event is kept as a ``WakeLog`` row (what happened, what it started, or why it didn't), and
the run it starts has ``context["wake"]``, ``["wake_event"]`` and ``["wake_depth"]``.
"""

from llm_kit.wakes.fire import afire, fire, pause, resume, spent_today, wake_paused
from llm_kit.wakes.schedules import PollSource, at, cron, every
from llm_kit.wakes.sources import after, on_delete, on_save, on_signal
from llm_kit.wakes.spec import Source, UnknownWake, Wake, WakeEvent, WakeSpec, all_wakes, get_wake, remove, wake
from llm_kit.wakes.ticker import tick
from llm_kit.wakes.webhooks import on_webhook

__all__ = [
    "PollSource",
    "Source",
    "UnknownWake",
    "Wake",
    "WakeEvent",
    "WakeSpec",
    "afire",
    "after",
    "all_wakes",
    "at",
    "cron",
    "every",
    "fire",
    "get_wake",
    "on_delete",
    "on_save",
    "on_signal",
    "on_webhook",
    "pause",
    "remove",
    "resume",
    "spent_today",
    "tick",
    "wake",
    "wake_paused",
]
