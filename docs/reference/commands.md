---
description: The llm_kit management commands, their options and exit codes.
---

# Management commands

These are the Django app's (`python manage.py <command>`). Outside Django the same work is a call: `env.sync_catalogue()` for the catalogue, `wakes.tick()` for the wake ticker (see [Outside Django](../guides/without-django.md)).

| Command | What it does |
|---|---|
| `llm_kit_sync_catalogue [--offline] [--force] [--source NAME]…` | Refresh the [model catalogue](../guides/catalogue.md). `--offline` loads the bundled snapshot; `--force` ignores ETags; `--source` limits the sources (repeatable). |
| `llm_kit_touchpoints [--check]` | List [touchpoints](../guides/touchpoints.md), what each resolves to, and problems (missing from the catalogue, deprecated, unpriced, no key). `--check` exits with an error if there are any. |
| `llm_kit_agents [--user NAME]` | List [agents](../guides/agents.md): model, tools, subagents, wakes, limits and admin overrides. With `--user`, the tools that user gets. |
| `llm_kit_tools [--user NAME]` | List [model tools](../guides/tools.md) and hand-written tools, their scope and permissions. With `--user`, only that user's tools. |
| `llm_kit_status [--no-fail]` | Health summary: catalogue age, open circuits, touchpoint problems, last 24 h. Exits 1 when unhealthy unless `--no-fail`. |
| `llm_kit_wake [--loop SECONDS]` | Fire the [wakes](../guides/wakes.md#schedules-and-the-ticker) whose schedule is due and run their poll sources. Run it every minute, or with `--loop 60` as a small worker. |
| `llm_kit_check_alerts` | Evaluate enabled [alert rules](../guides/monitoring.md#alerts) and deliver the ones that fire. |
| `llm_kit_prune [--dry-run] [--calls DAYS] [--content DAYS] [--changes DAYS] [--threads DAYS]` | Delete old calls, runs, finished background runs, tool calls and wake events, clear captured content, delete old catalogue changes and alerts (180 days). Threads are deleted only with `--threads`. |

## Celery tasks

If Celery is installed, these tasks are registered:

| Task | Same as |
|---|---|
| `llm_kit.sync_catalogue` | `llm_kit_sync_catalogue` |
| `llm_kit.check_alerts` | `llm_kit_check_alerts` |
| `llm_kit.wake_tick` | `llm_kit_wake` |

Without Celery, call `llm_kit.tasks.run_catalogue_sync()`, `llm_kit.monitoring.tasks.run_alert_checks()` or `llm_kit.wakes.tasks.run_wake_tick()` from your own scheduler.
