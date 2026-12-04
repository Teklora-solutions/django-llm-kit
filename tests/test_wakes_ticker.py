"""Timed wakes: every / cron / at, the ticker, catch-up after downtime, poll sources."""

from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command

from llm_kit import wakes
from llm_kit.core.errors import ConfigError
from llm_kit.models import WakeLog, WakeState
from llm_kit.wakes import PollSource, at, cron, every
from llm_kit.wakes.schedules import parse_schedule
from llm_kit.wakes.ticker import reschedule, tick

pytestmark = pytest.mark.django_db(transaction=True)

T0 = datetime(2026, 12, 4, 10, 20, tzinfo=UTC)  # a Friday


def hours(n):
    return timedelta(hours=n)


# --- the schedules themselves


def test_every_is_on_the_interval_boundaries():
    assert every("1h").next_after(T0) == datetime(2026, 12, 4, 11, 0, tzinfo=UTC)
    assert every("15m").next_after(T0) == datetime(2026, 12, 4, 10, 30, tzinfo=UTC)
    assert every(timedelta(days=1)).next_after(T0) == datetime(2026, 12, 5, tzinfo=UTC)
    start = datetime(2026, 12, 4, 10, 5, tzinfo=UTC)
    assert every("30m", start=start).next_after(T0) == datetime(2026, 12, 4, 10, 35, tzinfo=UTC)
    assert every("1h").slots(T0, T0 + hours(3)) == [T0.replace(minute=0) + hours(i) for i in (1, 2, 3)]
    for bad in ("soon", "0m", -5, "5y"):
        with pytest.raises(ConfigError):
            every(bad)


def test_cron_in_a_time_zone():
    weekdays = cron("0 9 * * mon-fri", tz="Africa/Nairobi")  # UTC+3
    # Friday 13:20 in Nairobi: the next one is Monday 09:00 there, 06:00 UTC.
    assert weekdays.next_after(T0) == datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
    assert weekdays.describe() == "cron '0 9 * * mon-fri' (Africa/Nairobi)"
    with pytest.raises(ConfigError, match="cron line"):
        cron("every day at nine")
    with pytest.raises(ConfigError, match="time zone"):
        cron("0 9 * * *", tz="Mars/Olympus")


def test_at_is_once():
    once = at(T0 + hours(1))
    assert once.next_after(T0) == T0 + hours(1)
    assert once.next_after(T0 + hours(2)) is None


def test_admin_schedules_are_parsed():
    assert isinstance(parse_schedule("every 15m"), every) and parse_schedule("15m").interval == timedelta(minutes=15)
    assert isinstance(parse_schedule("0 9 * * *"), cron)
    with pytest.raises(ConfigError):
        parse_schedule("whenever")


def test_catch_up_policies():
    slots = [T0 + hours(i) for i in range(1, 6)]
    now = slots[-1] + timedelta(minutes=1)
    late = timedelta(minutes=5)
    assert every("1h").due(slots, now, late) == slots[-1:]
    assert every("1h", catch_up="all").due(slots, now, late) == slots
    assert every("1h", catch_up="none").due(slots, now, late) == slots[-1:]  # one minute late: on time
    assert every("1h", catch_up="none").due(slots, now + hours(1), late) == []
    with pytest.raises(ConfigError):
        every("1h", catch_up="sometimes")


# --- the ticker


def logs(name):
    return list(WakeLog.objects.filter(wake=name).order_by("at"))


def test_a_new_wake_counts_from_now_and_fires_each_slot_once(declare_wake, no_worker):
    declare_wake("x.hourly", graph="chat", when=every("1h"), task="Hourly round ({data[slot]})", thread="new")
    assert tick(T0) == []  # first sight: no backlog
    state = WakeState.objects.get(wake="x.hourly")
    assert state.checked_until == T0 and state.next_at == datetime(2026, 12, 4, 11, tzinfo=UTC)

    assert tick(T0 + timedelta(minutes=30)) == []  # not due yet
    made = tick(datetime(2026, 12, 4, 11, 0, 30, tzinfo=UTC))
    assert [log.outcome for log in made] == ["started"]
    assert made[0].key == "schedule:2026-12-04T11:00:00+00:00" and made[0].source == "schedule"
    assert made[0].run.payload["message"] == "Hourly round (2026-12-04T11:00:00+00:00)"
    assert tick(datetime(2026, 12, 4, 11, 0, 40, tzinfo=UTC)) == []  # same slot: nothing


def test_after_downtime_catch_up_decides(declare_wake, no_worker):
    declare_wake("x.latest", graph="chat", when=every("1h"), task="t", thread="new")
    declare_wake("x.all", graph="chat", when=every("1h", catch_up="all"), task="t", thread="new")
    declare_wake("x.none", graph="chat", when=every("1h", catch_up="none"), task="t", thread="new")
    tick(T0)
    tick(T0 + hours(5))  # down for five hours: slots 11:00 .. 15:00 missed, 15:20 now
    assert [log.at.hour for log in logs("x.latest")] == [15]
    assert [log.at.hour for log in logs("x.all")] == [11, 12, 13, 14, 15]
    assert logs("x.none") == []  # 20 minutes late is past WAKE_LATE_AFTER


def test_two_tickers_never_fire_a_slot_twice(declare_wake, no_worker, monkeypatch):
    from llm_kit.wakes import ticker

    declare_wake("x.shared", graph="chat", when=every("1h"), task="t", thread="new")
    tick(T0)
    stale = ticker.ensure_states(T0)  # what a second ticker read before the first claimed
    now = T0 + hours(1)
    assert len(tick(now)) == 1
    monkeypatch.setattr(ticker, "ensure_states", lambda now=None: stale)
    assert tick(now) == []  # its claim fails: the state moved on
    assert len(logs("x.shared")) == 1


def test_one_off_and_paused_and_overridden(declare_wake, no_worker):
    declare_wake("x.once", graph="chat", when=at(T0 + hours(1)), task="t", thread="new")
    declare_wake("x.paused", graph="chat", when=every("1h"), task="t", thread="new")
    tick(T0)
    wakes.pause("x.paused")
    tick(T0 + hours(2))
    tick(T0 + hours(30))
    assert len(logs("x.once")) == 1 and logs("x.paused") == []

    state = WakeState.objects.get(wake="x.paused")
    wakes.resume("x.paused")
    state.schedule_override = "every 15m"
    state.save(update_fields=["schedule_override"])
    reschedule(state, T0 + hours(30))
    assert WakeState.objects.get(wake="x.paused").next_at == T0 + hours(30) + timedelta(minutes=10)
    assert len(tick(T0 + hours(30) + timedelta(minutes=10))) == 1


class Inbox(PollSource):
    kind = "inbox"
    every = "5m"
    items: list = []
    seen: list = []

    def poll(self, since):
        self.seen.append(since)
        if self.items == "boom":
            raise ConnectionError("mail server down")
        return list(self.items)


def test_a_poll_source_wakes_once_per_new_item(declare_wake, no_worker):
    Inbox.items, Inbox.seen = [({"subject": "Invoice?"}, "m1"), {"subject": "no key"}], []
    declare_wake("x.inbox", graph="chat", when=Inbox(), task="Answer: {data[subject]}", thread="new")
    tick(T0)
    first = tick(T0 + timedelta(minutes=5))
    assert [(log.source, log.key, log.outcome) for log in first] == [
        ("inbox", "m1", "started"),
        ("inbox", "", "started"),
    ]
    assert Inbox.seen == [None]

    Inbox.items = [({"subject": "Invoice?"}, "m1")]  # the same message again: dropped
    assert tick(T0 + timedelta(minutes=10)) == []
    assert Inbox.seen[-1] == T0 + timedelta(minutes=5)

    Inbox.items = "boom"
    failed = tick(T0 + timedelta(minutes=15))
    assert failed[0].outcome == "error" and "mail server down" in failed[0].error
    assert WakeState.objects.get(wake="x.inbox").failures == 1


def test_one_poll_source_per_wake(declare_wake):
    with pytest.raises(ConfigError, match="one PollSource"):
        wakes.wake("x.two", graph="chat", when=[Inbox(), Inbox()], task="t")


def test_the_command_and_the_task_tick(declare_wake, no_worker):
    from llm_kit.tasks import run_wake_tick

    declare_wake("x.minutely", graph="chat", when=every("1m"), task="t", thread="new")
    call_command("llm_kit_wake", stdout=StringIO())  # first sight
    from django.utils import timezone

    ago = timezone.now() - timedelta(minutes=1)
    WakeState.objects.filter(wake="x.minutely").update(next_at=ago, checked_until=ago - timedelta(minutes=1))
    out = StringIO()
    call_command("llm_kit_wake", stdout=out)
    assert "x.minutely [schedule] started" in out.getvalue()
    assert run_wake_tick().endswith("wake event(s)")
