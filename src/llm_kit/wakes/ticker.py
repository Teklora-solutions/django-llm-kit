"""The ticker: fires schedules that are due and runs poll sources. Run it every minute::

    manage.py llm_kit_wake               # one tick (cron: * * * * *)
    manage.py llm_kit_wake --loop 60     # tick every 60 s until stopped (a small deployment's worker)

    CELERY_BEAT_SCHEDULE = {"llm-kit-wakes": {"task": "llm_kit.wake_tick", "schedule": 60}}

    from django_q.tasks import schedule
    schedule("llm_kit.wakes.tasks.run_wake_tick", schedule_type="I", minutes=1)

Any number of tickers may run at once: each wake's due slots are claimed by one of them (a
compare-and-set on its ``WakeState``), and a slot's key is its time, so it fires once. A wake
declared for the first time starts counting from now: a deploy never fires a backlog.
"""

from __future__ import annotations

from datetime import datetime

from llm_kit.core.wakes.engine import next_slot, schedule_of

__all__ = ["ensure_states", "last_tick", "needs_ticker", "next_slot", "reschedule", "schedule_of", "tick"]


def _engine():
    from llm_kit.wakes.fire import engine

    return engine


def ensure_states(now: datetime | None = None) -> dict:
    """A ``WakeState`` for every declared wake, by name; a new timed wake counts from ``now``."""
    return _engine().ensure_states(now)


def reschedule(state, now: datetime | None = None) -> None:
    """Start the wake's schedule again from ``now`` (after its override changed)."""
    _engine().reschedule(state, now)


def tick(now: datetime | None = None) -> list:
    """Fire every due schedule slot and run due poll sources. Returns the ``WakeLog`` rows made."""
    return _engine().tick(now)


def last_tick() -> datetime | None:
    return _engine().last_tick()


def needs_ticker() -> list[str]:
    """Declared wakes that only the ticker can fire (schedules, polls)."""
    return _engine().needs_ticker()
