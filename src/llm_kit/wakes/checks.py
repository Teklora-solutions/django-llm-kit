"""System checks for wakes."""

from __future__ import annotations

from django.core import checks


@checks.register("llm_kit")
def woken_runs_survive_restarts(app_configs=None, **kwargs):
    from llm_kit import conf
    from llm_kit.wakes.spec import all_wakes

    if not all_wakes() or conf.get("RUN_EXECUTOR") != "thread":
        return []
    return [
        checks.Warning(
            'Wakes start background runs, and with RUN_EXECUTOR="thread" a run is lost whenever the web process '
            "restarts (a deploy), with nobody watching to notice.",
            hint='Run them on workers: RUN_EXECUTOR="celery" or "django_q".',
            id="llm_kit.W006",
        )
    ]


@checks.register("llm_kit")
def wake_webhooks_can_be_checked(app_configs=None, **kwargs):
    from llm_kit import conf
    from llm_kit.runtime.webhooks import config_problem
    from llm_kit.wakes.webhooks import listening, slugs

    configured = conf.get("WAKE_WEBHOOKS") or {}
    found = []
    for slug in slugs():
        names = ", ".join(n for n, _ in listening(slug))
        if slug not in configured:
            found.append(
                checks.Error(
                    f"Wake(s) {names} listen on webhook {slug!r}, but WAKE_WEBHOOKS has no entry for it: "
                    "every request would get 404.",
                    hint=f'LLM_KIT["WAKE_WEBHOOKS"]["{slug}"] = {{"verify": "standard", "secret": "whsec_..."}}',
                    id="llm_kit.E004",
                )
            )
        elif problem := config_problem(configured[slug]):
            found.append(
                checks.Error(f'WAKE_WEBHOOKS["{slug}"] {problem}: every request would get 401.', id="llm_kit.E004")
            )
    for slug in sorted(set(configured) - set(slugs())):
        found.append(
            checks.Warning(
                f'WAKE_WEBHOOKS["{slug}"] is set, but no wake listens on it (on_webhook("{slug}")).',
                id="llm_kit.W007",
            )
        )
    return found
