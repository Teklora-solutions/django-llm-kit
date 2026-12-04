"""Subagents started in the background: ``delegate(agent, task, background=true)``.

The parent agent gets a task id at once and carries on. The subagent runs as a background run on
a thread of its own, for the same caller, recorded under the parent's run. It inherits the
request's limits: the agents above it (depth), the hand-offs left, and the budget left. When it
finishes, its answer is queued on the parent's thread as a message, so the parent agent picks it
up in a turn of its own and can tell the user.

It needs a ``Background`` with a thread store (``Background(threads=...)``): the parent's thread
must be saved for the answer to come back to it. ``Subagents`` holds the logic; the Django app's
``DjangoSubagents`` keeps threads and runs in its models.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

__all__ = ["REPORT_PREFIX", "Subagents"]

logger = logging.getLogger("llm_kit.agents")

REPORT_PREFIX = "[Automatic message, not from the user]"

_OUTCOME = {
    "done": "is done",
    "interrupted": "stopped to ask a question",
    "error": "failed",
    "cancelled": "was cancelled",
    "lost": "stopped unexpectedly (its worker went away)",
}


class Subagents:
    def __init__(self, background: Any) -> None:
        self.background = background

    # ================================================================== hooks

    @property
    def threads(self) -> Any:
        return self.background.threads

    def parent_thread(self, config: Any) -> Any | None:
        """The saved thread the run in ``config`` is on, or None."""
        thread_id = ((config or {}).get("configurable") or {}).get("thread_id")
        if self.threads is None or not thread_id:
            return None
        return self.threads.get(str(thread_id))

    def new_thread(self, parent: Any, agent: str, task: str) -> Any:
        """The subagent's thread: owned as the parent's, linked to it."""
        from llm_kit.core.threads.store import ThreadRecord

        return self.threads.create(
            ThreadRecord(
                graph=agent,
                user_id=parent.user_id,
                visitor_id=parent.visitor_id,
                tenant=parent.tenant,
                title=task[:255],
                metadata={"parent_thread": str(parent.pk)},
            )
        )

    def delete_thread(self, thread: Any) -> None:
        self.threads.delete(thread.thread_id)

    def owner(self, config: Any) -> Any:
        """Who the subagent's run acts for: the run's caller."""
        from llm_kit.core.threads.access import Owner
        from llm_kit.core.tools.caller import caller_from

        caller = caller_from(config)
        user = caller.user if caller is not None and caller.is_authenticated else None
        tenant = caller.tenant_id if caller is not None else None
        return Owner(user=user, tenant=tenant or None)

    def links(self, parent: Any, limits: dict[str, Any]) -> dict[str, Any]:
        """The fields that tie the subagent's run to its parent."""
        return {
            "parent_thread_id": parent.thread_id,
            "parent_run_id": limits.get("parent_run") or None,
            "agents": list(limits.get("agents") or []),
            "limits": {k: limits.get(k) for k in ("budget", "delegations", "max_depth")},
        }

    def report_links(self, run: Any) -> dict[str, Any]:
        return {"reports_on_id": run.run_id}

    def report_owner(self, run: Any) -> Any:
        return self.background.owner_of(run)

    def task(self, task_id: Any, parent: Any) -> Any | None:
        """The parent thread's background task ``task_id``, or None."""
        run = self.background.store.get(str(task_id).strip())
        if run is None or str(run.parent_thread_id or "") != str(parent.pk):
            return None
        return run

    def state(self, run: Any) -> Any:
        """The subagent thread's graph state values."""
        graph = self.background.graph(run.graph)
        return graph.get_state({"configurable": {"thread_id": str(run.thread_id)}}).values

    def thread_of(self, thread_id: Any) -> Any | None:
        return self.threads.get(str(thread_id)) if self.threads is not None else None

    # ================================================================== the agents' side

    def can_detach(self, config: Any) -> bool:
        """Only a run on a saved thread can be told its tasks' results later."""
        from llm_kit.core.agents.limits import is_ephemeral

        return not is_ephemeral(config) and self.parent_thread(config) is not None

    def start(self, agent: str, task: str, config: Any, limits: dict[str, Any]) -> dict[str, Any]:
        from llm_kit.core.agents.delegate import Refused
        from llm_kit.core.errors import BudgetExceeded
        from llm_kit.core.hooks import context_of

        parent = self.parent_thread(config)
        if parent is None:
            raise Refused("Background work needs a saved conversation; hand the task over without background.")
        child = self.new_thread(parent, agent, task)
        try:
            run = self.background.start(
                child,
                {"message": task},
                self.owner(config),
                context=context_of(config),  # the parent run's server-set context carries over
                links=self.links(parent, limits),
            )
        except BudgetExceeded as e:
            self.delete_thread(child)
            raise Refused(str(e)) from e
        return {"id": run.run_id, "status": run.status}

    def inherit_limits(self, run: Any, config: dict) -> None:
        """A background subagent's run tree: the agents above it, and the limits left when it started."""
        from llm_kit.core.agents.limits import STACK_KEY, TREE_KEY

        if not run.agents:
            return
        configurable, meta = config["configurable"], config.setdefault("metadata", {})
        configurable[STACK_KEY] = tuple(run.agents)
        meta["llm_kit_depth"] = len(run.agents) - 1
        if run.parent_run_id:
            meta["llm_kit_detached_from"] = str(run.parent_run_id)
        tree, limits = configurable.get(TREE_KEY), run.limits or {}
        if tree is None:
            return
        if limits.get("budget") is not None:
            tree.budget = Decimal(str(limits["budget"]))
        if limits.get("delegations") is not None:
            tree.max_delegations = int(limits["delegations"])
        if limits.get("max_depth") is not None:
            tree.max_depth = int(limits["max_depth"])

    def answer(self, run: Any) -> str:
        """What a finished background subagent came up with, as the model sees a hand-off's answer."""
        if run.status not in ("done", "interrupted"):
            return ""
        try:
            from llm_kit.core.agents.results import from_state
            from llm_kit.core.agents.spec import get_agent

            return from_state(get_agent(run.graph), self.state(run), str(run.thread_id)).for_model()
        except Exception:
            logger.warning("Could not read the answer of background task %s", run.run_id, exc_info=True)
            return ""

    def status(self, task_id: Any, config: Any) -> dict[str, Any] | None:
        parent = self.parent_thread(config)
        run = self.task(task_id, parent) if parent is not None else None
        if run is None:
            return None
        run = self.background.refresh(run)
        return {"status": run.status, "agent": run.graph, "answer": self.answer(run) or run.error}

    def cancel(self, task_id: Any, config: Any) -> bool | None:
        parent = self.parent_thread(config)
        run = self.task(task_id, parent) if parent is not None else None
        return None if run is None else self.background.cancel(run)

    # ================================================================== when it ends

    def report(self, run: Any, status: str, error: str) -> str:
        text = f"{REPORT_PREFIX} Background task {run.run_id} ({run.graph}) {_OUTCOME.get(status, status)}."
        if found := self.answer(run):
            text += f"\n\n{found}"
        elif error:
            text += f"\n\n{error}"
        return text + "\n\nTell the user what came of it."

    def report_to_parent(self, run: Any, status: str, error: str = "", **kwargs: Any) -> None:
        """Queue the task's outcome on the parent's thread, so the parent agent tells the user."""
        if not getattr(run, "parent_thread_id", None):
            return
        parent = self.thread_of(run.parent_thread_id)
        if parent is None:
            return
        message = {"role": "user", "content": self.report(run, status, error)}
        try:
            self.background.start(
                parent,
                {"input": {"messages": [message]}},
                self.report_owner(run),
                queue=True,
                links=self.report_links(run),
                context=run.context,  # e.g. which channel the answer goes back on
            )
        except Exception:
            logger.exception("Could not report background task %s to thread %s", run.run_id, parent.pk)
