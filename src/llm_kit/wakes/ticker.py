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

import logging
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from llm_kit.wakes.schedules import PollSource, Timed, parse_schedule, timed_sources
from llm_kit.wakes.spec import WakeSpec, all_wakes

logger = logging.getLogger("llm_kit")


def schedule_of(spec: WakeSpec, state=None) -> list[Timed]:
    """The wake's timed sources: the admin's override in place of its schedules, if set."""
    timed = timed_sources(spec.sources)
    override = (getattr(state, "schedule_override", "") or "").strip()
    if not override:
        return timed
    try:
        replaced = parse_schedule(override)
    except Exception:  # noqa: BLE001 - checked when saved; a bad row mustn't stop the ticker
        logger.warning("Wake %s: ignoring the schedule override %r", spec.name, override)
        return timed
    return [s for s in timed if isinstance(s, PollSource)] + [replaced]


def next_slot(sources: list[Timed], after: datetime) -> datetime | None:
    found = [n for s in sources if (n := s.next_after(after)) is not None]
    return min(found) if found else None


def ensure_states(now: datetime | None = None) -> dict:
    """A ``WakeState`` for every declared wake, by name; a new timed wake counts from ``now``."""
    from llm_kit.models import WakeState

    now = now or timezone.now()
    specs = all_wakes()
    states = {s.wake: s for s in WakeState.objects.filter(wake__in=[w.name for w in specs])}
    for spec in specs:
        state = states.get(spec.name)
        sources = schedule_of(spec, state)
        if state is None:
            state, _ = WakeState.objects.get_or_create(
                wake=spec.name,
                defaults={"checked_until": now if sources else None, "next_at": next_slot(sources, now)},
            )
            states[spec.name] = state
        elif sources and state.checked_until is None:  # a schedule added to a wake that had none
            WakeState.objects.filter(pk=state.pk, checked_until__isnull=True).update(
                checked_until=now, next_at=next_slot(sources, now)
            )
            state.refresh_from_db()
        elif not sources and state.next_at is not None:  # its schedule was removed
            WakeState.objects.filter(pk=state.pk).update(next_at=None, checked_until=None)
            state.refresh_from_db()
    return states


def reschedule(state, now: datetime | None = None) -> None:
    """Start the wake's schedule again from ``now`` (after its override changed)."""
    from llm_kit.models import WakeState
    from llm_kit.wakes.spec import _registry

    now = now or timezone.now()
    spec = _registry.get(state.wake)
    sources = schedule_of(spec, state) if spec else []
    nxt = next_slot(sources, now) if sources else None
    WakeState.objects.filter(pk=state.pk).update(checked_until=now if sources else None, next_at=nxt)
    state.checked_until, state.next_at = (now if sources else None), nxt


def tick(now: datetime | None = None) -> list:
    """Fire every due schedule slot and run due poll sources. Returns the ``WakeLog`` rows made."""
    from llm_kit import conf
    from llm_kit.models import WakeState

    now = now or timezone.now()
    states = ensure_states(now)
    WakeState.objects.update(ticked_at=now)
    late_after = timedelta(seconds=float(conf.get("WAKE_LATE_AFTER")))
    made: list = []
    for spec in all_wakes():
        state = states.get(spec.name)
        if state is None or not state.enabled or state.next_at is None or state.next_at > now:
            continue
        sources = schedule_of(spec, state)
        since = state.checked_until or now
        claimed = (
            WakeState.objects.filter(pk=state.pk, next_at=state.next_at)
            .filter(Q(checked_until=state.checked_until) if state.checked_until else Q(checked_until__isnull=True))
            .update(checked_until=now, next_at=next_slot(sources, now))
        )
        if not claimed:  # another ticker has it
            continue
        for source in sources:
            if isinstance(source, PollSource):
                if source.slots(since, now):
                    made += _poll(spec, source, state.last_polled_at, now)
            else:
                made += _fire_slots(spec, source, source.due(source.slots(since, now), now, late_after))
    return made


def _fire_slots(spec: WakeSpec, source: Timed, slots: list[datetime]) -> list:
    from llm_kit.wakes.fire import fire_from

    fire = fire_from(spec.name, source)
    made = []
    for slot in slots:
        log = fire(data={"slot": slot.isoformat()}, key=f"schedule:{slot.isoformat()}", at=slot)
        if log is not None:
            made.append(log)
    return made


def _poll(spec: WakeSpec, source: PollSource, since: datetime | None, now: datetime) -> list:
    from llm_kit.models import WakeState
    from llm_kit.wakes.fire import fire_from, record_error

    try:
        items = list(source.poll(since) or ())
    except Exception as e:  # noqa: BLE001 - recorded on the wake, and counted as a failure
        logger.exception("Wake %s: %s failed", spec.name, source.describe())
        return [record_error(spec.name, source.kind, f"{type(e).__name__}: {e}")]
    WakeState.objects.filter(wake=spec.name).update(last_polled_at=now)
    fire = fire_from(spec.name, source)
    made = []
    for item in items:
        data, key = item if isinstance(item, tuple) else (item, "")
        log = fire(data=data, key=str(key or ""), at=now)
        if log is not None:
            made.append(log)
    return made


def last_tick() -> datetime | None:
    from django.db.models import Max

    from llm_kit.models import WakeState

    return WakeState.objects.aggregate(last=Max("ticked_at"))["last"]


def needs_ticker() -> list[str]:
    """Declared wakes that only the ticker can fire (schedules, polls)."""
    return [w.name for w in all_wakes() if w.enabled and timed_sources(w.sources)]
