"""What the harness needs from its host. The Django adapter supplies ``DjangoAgentEnv``."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Any

from langchain_core.tools import BaseTool

from llm_kit.core.agents.spec import AgentOverride
from llm_kit.core.errors import ConfigError


class AgentEnv:
    """Defaults for running without a framework: tools from the default catalogue
    (``llm_kit.core.tools``), in-memory checkpoints."""

    def __init__(self) -> None:
        self._graphs: dict[str, Any] = {}
        self._lock = threading.Lock()

    def named_tools(self, names: Sequence[str], config: Any) -> list[BaseTool]:
        """Tools from the catalogue by name, for the run's caller."""
        from llm_kit.core.tools import default_catalogue

        catalogue = default_catalogue()
        unknown = sorted(n for n in names if catalogue.get(n) is None)
        if unknown:
            raise ConfigError(f"No tools named {unknown} in the catalogue (llm_kit.core.tools.register).")
        return catalogue.for_config(config, names=set(names))

    def permitted(self, tools: Sequence[BaseTool], config: Any) -> list[BaseTool]:
        """The tools the run's caller may use (catalogue tools are checked; others pass)."""
        from llm_kit.core.tools import default_catalogue

        return default_catalogue().permitted(tools, config)

    def guidance(self, tools: Sequence[BaseTool]) -> str:
        """System-prompt lines about these tools."""
        from llm_kit.core.tools import default_catalogue

        return default_catalogue().guidance(tools)

    def prompt_vars(self, config: Any) -> dict[str, Any]:
        """Values for prompt templates beyond date/now/agent (e.g. user, tenant)."""
        return {}

    def override(self, name: str) -> AgentOverride | None:
        return None

    # Tool calls under a time limit (see ``llm_kit.core.agents.toolcalls``).

    def in_transaction(self) -> bool:
        """Whether this thread is inside a database transaction (a sync tool then runs here)."""
        return False

    def run_tool_thread(self, call):
        """Run a sync tool call on a tool thread; close what the thread opened (database
        connections) when it ends, even when the call was abandoned long before."""
        return call()

    # Background subagents: on the default ``Background`` when it has a thread store
    # (``Background(threads=...)``); a framework with its own background work overrides these.

    def _subagents(self) -> Any:
        from llm_kit.core.background.engine import default_background

        background = default_background()
        return background.subagents if background.threads is not None else None

    def can_detach(self, config: Any) -> bool:
        """Whether this run may start subagents in the background (a saved thread to report to)."""
        subagents = self._subagents()
        return subagents is not None and subagents.can_detach(config)

    def start_detached(self, agent: str, task: str, config: Any, limits: dict[str, Any]) -> dict[str, Any]:
        """Start ``agent`` on ``task`` in the background for this run; return ``{"id", "status"}``.

        ``limits``: ``agents`` (names from the root agent down to it), ``budget`` (USD left, or
        None), ``delegations`` (hand-offs left), ``max_depth``, ``parent_run`` (the parent agent's
        recorded run id). When it finishes, its answer comes back to the run's thread."""
        subagents = self._subagents()
        if subagents is None:
            raise ConfigError(
                "Starting subagents in the background needs a Background with a thread store: "
                "set_default_background(Background(threads=...))."
            )
        return subagents.start(agent, task, config, limits)

    def task_status(self, task_id: str, config: Any) -> dict[str, Any] | None:
        """A background task this run's thread started: ``status``, ``agent``, ``answer``; None if unknown."""
        subagents = self._subagents()
        return subagents.status(task_id, config) if subagents is not None else None

    def cancel_task(self, task_id: str, config: Any) -> bool | None:
        """Stop a background task this run's thread started. None if unknown, False if already over."""
        subagents = self._subagents()
        return subagents.cancel(task_id, config) if subagents is not None else None

    def graph(self, name: str, *, ephemeral: bool = False) -> Any:
        """The compiled graph for an agent, with a checkpointer (subagents run on it).

        ``ephemeral``: for a throwaway run, a graph whose state stays in memory. Without a
        framework both are in memory."""
        from langgraph.checkpoint.memory import InMemorySaver

        from llm_kit.core.agents.harness import build
        from llm_kit.core.agents.spec import get_agent

        with self._lock:
            if name not in self._graphs:
                self._graphs[name] = build(get_agent(name), InMemorySaver())
            return self._graphs[name]


_default: AgentEnv | None = None


def set_default_env(env: AgentEnv) -> None:
    global _default
    _default = env


def default_env() -> AgentEnv:
    global _default
    if _default is None:
        _default = AgentEnv()
    return _default
