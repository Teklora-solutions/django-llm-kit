"""Run the wake ticker every minute (Celery Beat: ``llm_kit.wake_tick``; Django-Q2/cron: the function)."""

from __future__ import annotations


def run_wake_tick() -> str:
    from llm_kit.wakes.ticker import tick

    return f"{len(tick())} wake event(s)"


try:
    from celery import shared_task
except ImportError:  # pragma: no cover
    pass
else:
    wake_tick = shared_task(name="llm_kit.wake_tick")(run_wake_tick)
