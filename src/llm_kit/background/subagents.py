"""Subagents started in the background: ``delegate(agent, task, background=true)``.

The parent agent gets a task id at once and carries on. The subagent runs as a
``BackgroundRun`` on a thread of its own, for the same caller, recorded under the parent's run.
It inherits the request's limits: the agents above it (depth), the hand-offs left, and the
budget left. When it finishes (``run_finished``), its answer is queued on the parent's thread
as a message, so the parent agent picks it up in a turn of its own and can tell the user.

The logic is ``llm_kit.core.background.subagents.Subagents``; ``DjangoSubagents`` keeps the
threads and runs in the ``Thread`` and ``BackgroundRun`` models.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.dispatch import receiver

from llm_kit.background.signals import run_finished
from llm_kit.core.background.subagents import REPORT_PREFIX, Subagents
from llm_kit.models import BackgroundRun, Thread

__all__ = [
    "REPORT_PREFIX",
    "DjangoSubagents",
    "answer",
    "can_detach",
    "cancel",
    "inherit_limits",
    "report",
    "report_to_parent",
    "start",
    "status",
]


class DjangoSubagents(Subagents):
    def parent_thread(self, config) -> Thread | None:
        thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
        try:
            return Thread.objects.get(pk=uuid.UUID(str(thread_id)))
        except (ValueError, TypeError, Thread.DoesNotExist):
            return None

    def new_thread(self, parent: Thread, agent: str, task: str) -> Thread:
        return Thread.objects.create(
            graph=agent,
            user=parent.user,
            session_key=parent.session_key,
            tenant=parent.tenant,
            title=task[:255],
            metadata={"parent_thread": str(parent.pk)},
        )

    def delete_thread(self, thread: Thread) -> None:
        thread.delete()

    def owner(self, config) -> Any:
        from llm_kit.runtime import access
        from llm_kit.tools.caller import caller_from

        caller = caller_from(config)
        user = caller.user if caller is not None and caller.is_authenticated else None
        tenant = caller.tenant if caller is not None else None
        return access.Owner(user=user, tenant=tenant)

    def links(self, parent: Thread, limits: dict[str, Any]) -> dict[str, Any]:
        parent_run = limits.get("parent_run") or ""
        return {
            "parent_thread": parent,
            "parent_run_id": uuid.UUID(parent_run) if parent_run else None,
            "agents": list(limits.get("agents") or []),
            "limits": {k: limits.get(k) for k in ("budget", "delegations", "max_depth")},
        }

    def report_links(self, run: BackgroundRun) -> dict[str, Any]:
        return {"reports_on": run}

    def report_owner(self, run: BackgroundRun) -> Any:
        from llm_kit.runtime import access

        return access.Owner(user=run.user, tenant=run.tenant or None)

    def task(self, task_id, parent: Thread) -> BackgroundRun | None:
        try:
            return BackgroundRun.objects.get(pk=uuid.UUID(str(task_id).strip()), parent_thread=parent)
        except (ValueError, TypeError, BackgroundRun.DoesNotExist):
            return None

    def state(self, run: BackgroundRun) -> Any:
        from llm_kit.runtime.graphs import get_graph

        thread = Thread.objects.get(pk=run.thread_id)
        return get_graph(run.graph).get_state(thread.config).values

    def thread_of(self, thread_id) -> Thread | None:
        return Thread.objects.filter(pk=thread_id).first()


def _subagents() -> DjangoSubagents:
    from llm_kit.background.service import engine

    return engine.subagents


def can_detach(config) -> bool:
    """Only a run on a saved thread (a ``Thread``) can be told its tasks' results later."""
    return _subagents().can_detach(config)


def start(agent: str, task: str, config, limits: dict[str, Any]) -> dict[str, Any]:
    return _subagents().start(agent, task, config, limits)


def inherit_limits(run: BackgroundRun, config: dict) -> None:
    """A background subagent's run tree: the agents above it, and the limits left when it started."""
    _subagents().inherit_limits(run, config)


def answer(run: BackgroundRun) -> str:
    """What a finished background subagent came up with, as the model sees a hand-off's answer."""
    return _subagents().answer(run)


def status(task_id, config) -> dict[str, Any] | None:
    return _subagents().status(task_id, config)


def cancel(task_id, config) -> bool | None:
    return _subagents().cancel(task_id, config)


def report(run: BackgroundRun, status: str, error: str) -> str:
    return _subagents().report(run, status, error)


@receiver(run_finished, dispatch_uid="llm_kit_report_background_task")
def report_to_parent(sender, run: BackgroundRun, status: str, error: str = "", **kwargs) -> None:
    """Queue the task's outcome on the parent's thread, so the parent agent tells the user."""
    _subagents().report_to_parent(run, status, error)
