"""Timed sources, driven by the ticker (``Wakes.tick()``; in Django ``manage.py llm_kit_wake``):
``every("15m")``, ``cron("0 9 * * mon-fri", tz="Africa/Nairobi")``, ``at(datetime)``, and
``PollSource`` for "go and look whether something new happened" triggers of your own.

A schedule's slots are fixed points in time (``every("1h")`` is on the hour, in every process),
so two tickers, a restart or a slow tick never make a slot fire twice: a slot's key is its time.
When the ticker was down, ``catch_up`` says what happens to the slots it missed:

* ``"latest"`` (default): fire once, for the newest missed slot;
* ``"none"``: skip them; only a slot that is less than ``WAKE_LATE_AFTER`` seconds late fires;
* ``"all"``: fire each, at most the newest 10.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from llm_kit.core.errors import ConfigError
from llm_kit.core.wakes.spec import Source

CATCH_UP = ("latest", "none", "all")
MAX_CATCH_UP = 10
_EPOCH = datetime(1970, 1, 5, tzinfo=UTC)  # a Monday, so weekly intervals start on Mondays
_DURATION = re.compile(r"^\s*(\d+)\s*(s|m|h|d|w)\s*$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def duration(value: Any) -> timedelta:
    """``"15m"``, ``"2h"``, ``"1d"``, seconds or a ``timedelta``."""
    if isinstance(value, timedelta):
        out = value
    elif isinstance(value, (int, float)):
        out = timedelta(seconds=value)
    elif isinstance(value, str) and (m := _DURATION.match(value)):
        out = timedelta(seconds=int(m.group(1)) * _UNITS[m.group(2)])
    else:
        raise ConfigError(f"{value!r} is not a duration: use '30s', '15m', '2h', '1d', '1w' or a timedelta.")
    if out <= timedelta(0):
        raise ConfigError(f"A duration must be positive, not {value!r}.")
    return out


_default_zone: Callable[[], Any] | None = None


def set_default_timezone(zone: Callable[[], Any] | None) -> None:
    """Where naive datetimes and ``cron()`` without ``tz=`` are read: a function returning a
    ``tzinfo`` (the Django app gives its ``TIME_ZONE``). Default: UTC."""
    global _default_zone
    _default_zone = zone


def default_timezone() -> Any:
    return _default_zone() if _default_zone is not None else UTC


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None and dt.utcoffset() is not None else dt.replace(tzinfo=default_timezone())


class Timed(Source):
    """A source the ticker drives: it knows its next slot after any moment."""

    kind = "schedule"
    catch_up = "latest"

    def connect(self, fire) -> None:  # the ticker fires timed sources
        pass

    def next_after(self, moment: datetime) -> datetime | None:  # pragma: no cover - overridden
        raise NotImplementedError

    def slots(self, after: datetime, upto: datetime) -> list[datetime]:
        """The slots in ``(after, upto]``, oldest first (at most the newest 1,000)."""
        found: list[datetime] = []
        moment = after
        while (nxt := self.next_after(moment)) is not None and nxt <= upto:
            found.append(nxt)
            if len(found) > 1000:
                found = found[-MAX_CATCH_UP:]
            moment = nxt
        return found

    def due(self, slots: list[datetime], now: datetime, late_after: timedelta) -> list[datetime]:
        """Which of the slots to fire, by ``catch_up``."""
        if not slots:
            return []
        if self.catch_up == "all":
            return slots[-MAX_CATCH_UP:]
        if self.catch_up == "none":
            return [s for s in slots[-1:] if now - s <= late_after]
        return slots[-1:]

    def _check_catch_up(self, catch_up: str) -> str:
        if catch_up not in CATCH_UP:
            raise ConfigError(f"catch_up is one of {', '.join(CATCH_UP)}, not {catch_up!r}.")
        return catch_up


class every(Timed):  # noqa: N801 - reads as a declaration: when=every("15m")
    """Every ``interval`` (``"15m"``, ``"2h"``, ``"1d"``, a ``timedelta``): on the interval's
    boundaries (``every("1h")`` is on the hour, UTC), or counted from ``start``."""

    def __init__(self, interval: Any, *, start: datetime | None = None, catch_up: str = "latest"):
        self.interval = duration(interval)
        self.start = _aware(start) if start is not None else _EPOCH
        self.catch_up = self._check_catch_up(catch_up)

    def describe(self) -> str:
        return f"every {_human(self.interval)}"

    def next_after(self, moment: datetime) -> datetime:
        if moment < self.start:
            return self.start
        steps = (moment - self.start) // self.interval + 1
        return self.start + steps * self.interval


class cron(Timed):  # noqa: N801
    """A cron line (``"0 9 * * mon-fri"``: weekdays at 09:00) in ``tz`` (default: ``default_timezone()``,
    the ``TIME_ZONE`` under Django).
    Needs ``croniter``: ``pip install "django-llm-kit[cron]"``."""

    def __init__(self, expression: str, *, tz: str | None = None, catch_up: str = "latest"):
        try:
            from croniter import croniter
        except ImportError:
            raise ConfigError('cron() needs croniter: pip install "django-llm-kit[cron]".') from None
        if not croniter.is_valid(expression):
            raise ConfigError(f"{expression!r} is not a cron line (minute hour day month weekday).")
        self.expression, self.tz = expression.strip(), tz
        if tz is not None:
            _zone(tz)
        self.catch_up = self._check_catch_up(catch_up)

    def describe(self) -> str:
        return f"cron {self.expression!r}" + (f" ({self.tz})" if self.tz else "")

    def next_after(self, moment: datetime) -> datetime:
        from croniter import croniter

        zone = _zone(self.tz) if self.tz else default_timezone()
        return croniter(self.expression, moment.astimezone(zone)).get_next(datetime)


class at(Timed):  # noqa: N801
    """Once, at ``when`` (a one-off: "remind them Friday at 10"). Late, it still fires once."""

    def __init__(self, when: datetime, *, catch_up: str = "latest"):
        self.when = _aware(when)
        self.catch_up = self._check_catch_up(catch_up)

    def describe(self) -> str:
        return f"at {self.when.isoformat()}"

    def next_after(self, moment: datetime) -> datetime | None:
        return self.when if self.when > moment else None


class PollSource(Timed):
    """Go and look, every ``every``: a mailbox, a partner's API, a folder. Subclass it::

        class UnreadMail(wakes.PollSource):
            kind = "mail"

            def poll(self, since):
                for msg in mailbox.unread():
                    yield {"from": msg.sender, "subject": msg.subject}, msg.message_id

    ``poll(since)`` gets when it last looked (``None`` the first time) and yields ``data`` dicts
    or ``(data, key)`` pairs; each one wakes the agent once (a key seen before is dropped). The
    ticker keeps the time it last looked, and an exception is recorded on the wake (and counts
    towards ``WAKE_PAUSE_AFTER``). A wake has at most one ``PollSource``.
    """

    kind = "poll"
    every: Any = "5m"

    def __init__(self, every: Any = None):
        if every is not None:
            self.every = every

    @property
    def interval(self) -> timedelta:
        return duration(self.every)

    def describe(self) -> str:
        return f"{self.kind} every {_human(self.interval)}"

    def next_after(self, moment: datetime) -> datetime:
        steps = (moment - _EPOCH) // self.interval + 1
        return _EPOCH + steps * self.interval

    def poll(self, since: datetime | None) -> Iterable[Any]:  # pragma: no cover - overridden
        raise NotImplementedError


def parse_schedule(text: str) -> Timed:
    """An admin's schedule: ``"every 15m"`` / ``"15m"``, or a cron line."""
    text = (text or "").strip()
    interval = text.removeprefix("every").strip()
    if _DURATION.match(interval):
        return every(interval)
    return cron(text)


def timed_sources(sources: Iterable[Source]) -> list[Timed]:
    return [s for s in sources if isinstance(s, Timed)]


def _zone(name: str):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"Unknown time zone {name!r}.") from None


def _human(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"
