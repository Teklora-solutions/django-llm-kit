"""One health report, used by ``llm_kit_status`` and the admin dashboard."""

from __future__ import annotations

from datetime import timedelta
from typing import Any


def report() -> dict[str, Any]:
    from llm_kit import catalogue, monitoring
    from llm_kit.core.observability import recorder
    from llm_kit.core.touchpoints import all_touchpoints, problems
    from llm_kit.models import AlertEvent
    from llm_kit.monitoring.breaker import breaker
    from llm_kit.touchpoints.env import DjangoEnv

    env = DjangoEnv()
    tp_problems = {tp.name: p for tp in all_touchpoints() if (p := problems(tp, env))}
    open_circuits = {p: s for p, s in breaker.states().items() if s["state"] == "open"}
    last = catalogue.last_synced()
    day = monitoring.summary(period="24h")
    from django.utils import timezone

    alerts = list(
        AlertEvent.objects.filter(fired_at__gte=timezone.now() - timedelta(hours=24)).values_list("message", flat=True)[
            :10
        ]
    )
    issues = []
    if catalogue.is_stale():
        issues.append("catalogue is stale" if last else "catalogue was never synced")
    issues += [f"circuit open: {p} ({s['reason']})" for p, s in open_circuits.items()]
    issues += [f"touchpoint {n}: {x}" for n, ps in tp_problems.items() for x in ps]
    if recorder.dropped:
        issues.append(f"recorder dropped {recorder.dropped} records (queue full)")
    wake_issues = _wakes()
    issues += wake_issues
    return {
        "healthy": not issues,
        "issues": issues,
        "catalogue_last_synced": last,
        "open_circuits": open_circuits,
        "touchpoint_problems": tp_problems,
        "last_24h": {k: day[k] for k in ("calls", "errors", "error_rate", "cost", "fallback_rate", "unpriced")},
        "latency_ms_24h": day["latency_ms"],
        "alerts_24h": alerts,
        "wakes": wake_issues,
    }


def _wakes() -> list[str]:
    """Wakes that can't fire: nothing runs the ticker, or paused after failing."""
    from django.utils import timezone

    from llm_kit import conf
    from llm_kit.models import WakeState
    from llm_kit.wakes.spec import all_wakes
    from llm_kit.wakes.ticker import last_tick, needs_ticker

    found = []
    timed = needs_ticker()
    if timed:
        last = last_tick()
        every = float(conf.get("WAKE_TICK_EVERY"))
        if last is None or (timezone.now() - last).total_seconds() > 3 * every:
            when = f"since {last:%Y-%m-%d %H:%M}" if last else "ever"
            found.append(
                f"wakes {', '.join(timed[:5])} need the ticker, which hasn't run {when} "
                "(schedule manage.py llm_kit_wake or the llm_kit.wake_tick task every minute)"
            )
    declared = {w.name for w in all_wakes()}
    for state in WakeState.objects.filter(enabled=False, paused_by="failures", wake__in=declared):
        found.append(f"wake {state.wake} is paused: {state.paused_reason}")
    return found
