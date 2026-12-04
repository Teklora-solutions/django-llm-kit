"""Running an agent from code: ``run(name, task)`` returns an ``AgentResult``.

The run gets fresh limits (depth, hand-offs, timeout) shared with every subagent it starts.
With ``nested=True`` (an agent run started inside another agent's run, see
``llm_kit.agents.run``) it shares the parent's limits instead and its messages are
forwarded to the parent's stream, like a subagent's.
"""

from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import HumanMessage

from llm_kit.core.agents.env import AgentEnv, default_env
from llm_kit.core.agents.limits import REQUEST_KEY, STACK_KEY, TREE_KEY, Tree, is_ephemeral
from llm_kit.core.agents.results import AgentResult, from_state
from llm_kit.core.agents.spec import AgentSpec, get_agent


def root_config(spec: AgentSpec, config: dict[str, Any] | None = None, thread_id: str | None = None) -> dict:
    """``config`` for the agent a request starts: its own run tree, the agent named in the metadata."""
    config = dict(config or {})
    configurable = dict(config.get("configurable") or {})
    configurable["thread_id"] = str(thread_id or configurable.get("thread_id") or uuid.uuid4())
    configurable.setdefault(TREE_KEY, Tree.new())
    configurable.setdefault(STACK_KEY, (spec.name,))
    config["configurable"] = configurable
    # The root run gets a known id, so its tools (a background subagent) can name it as parent.
    config["run_id"] = config.get("run_id") or uuid.uuid4()
    config["metadata"] = {
        "llm_kit_graph": spec.name,
        "llm_kit_thread": configurable["thread_id"],
        **(config.get("metadata") or {}),
        "llm_kit_agent": spec.name,
        "llm_kit_depth": len(configurable[STACK_KEY]) - 1,
        REQUEST_KEY: configurable[TREE_KEY].id,
    }
    config["metadata"].setdefault("llm_kit_agent_run", str(config["run_id"]))
    config.setdefault("recursion_limit", 2 * spec.max_steps + 8)
    return config


def _with_caller(config: dict | None, caller: Any) -> dict | None:
    from llm_kit.core.touchpoints.touchpoint import with_caller

    return with_caller(config, caller)


def _start(name, task, config, env, thread_id, input=None):
    spec = name if isinstance(name, AgentSpec) else get_agent(name)
    env = env or default_env()
    config = root_config(spec, config, thread_id)
    graph = env.graph(spec.name, ephemeral=is_ephemeral(config))
    return spec, graph, input if input is not None else {"messages": [HumanMessage(content=task)]}, config


def run(
    name: str | AgentSpec,
    task: str,
    *,
    config: dict | None = None,
    env: AgentEnv | None = None,
    thread_id: str | None = None,
    nested: bool = False,
    input: Any = None,
    caller: Any = None,
) -> AgentResult:
    """``input``: the graph input to use instead of the task as one user message (from run hooks).
    ``caller`` (an ``Owner``, a ``Caller`` or a user id): who the run is for; catalogue tools,
    saved settings, keys and budgets follow it."""
    spec, graph, start, config = _start(name, task, _with_caller(config, caller), env, thread_id, input)
    if nested:
        from llm_kit.core.agents.delegate import drive

        state = drive(graph, start, config)
    else:
        state = graph.invoke(start, config)
    return from_state(spec, state, config["configurable"]["thread_id"])


async def arun(
    name: str | AgentSpec,
    task: str,
    *,
    config: dict | None = None,
    env: AgentEnv | None = None,
    thread_id: str | None = None,
    nested: bool = False,
    input: Any = None,
    caller: Any = None,
) -> AgentResult:
    """``input``: the graph input to use instead of the task as one user message (from run hooks).
    ``caller`` (an ``Owner``, a ``Caller`` or a user id): who the run is for; catalogue tools,
    saved settings, keys and budgets follow it."""
    spec, graph, start, config = _start(name, task, _with_caller(config, caller), env, thread_id, input)
    if nested:
        from llm_kit.core.agents.delegate import adrive

        state = await adrive(graph, start, config)
    else:
        state = await graph.ainvoke(start, config)
    return from_state(spec, state, config["configurable"]["thread_id"])
