"""Timed sources (see ``llm_kit.core.wakes.schedules``): naive datetimes and ``cron()`` without
``tz=`` are read in Django's ``TIME_ZONE``."""

from __future__ import annotations

from django.utils import timezone

from llm_kit.core.wakes.schedules import (
    CATCH_UP,
    MAX_CATCH_UP,
    PollSource,
    Timed,
    at,
    cron,
    duration,
    every,
    parse_schedule,
    set_default_timezone,
    timed_sources,
)

__all__ = [
    "CATCH_UP",
    "MAX_CATCH_UP",
    "PollSource",
    "Timed",
    "at",
    "cron",
    "duration",
    "every",
    "parse_schedule",
    "timed_sources",
]

set_default_timezone(timezone.get_default_timezone)
