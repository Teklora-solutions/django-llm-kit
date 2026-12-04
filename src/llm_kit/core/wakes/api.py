"""Wakes on the installed ``Wakes`` engine (``default_wakes()``), as functions with the Django
app's signatures: what ``llm_kit.wakes`` is without Django."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from llm_kit.core.wakes.engine import default_wakes, fire

__all__ = ["afire", "fire", "pause", "resume", "spent_today", "tick"]


async def afire(name: str, data: dict[str, Any] | None = None, **kwargs: Any) -> Any:
    return await default_wakes().afire(name, data, **kwargs)


def pause(name: str, reason: str = "Paused.") -> None:
    default_wakes().pause(name, reason)


def resume(name: str) -> None:
    default_wakes().resume(name)


def spent_today(name: str) -> Decimal:
    return default_wakes().spent_today(name)


def tick(now: datetime | None = None) -> list:
    """One ticker run: fire the schedules and polls that are due (call it every minute)."""
    return default_wakes().tick(now)
