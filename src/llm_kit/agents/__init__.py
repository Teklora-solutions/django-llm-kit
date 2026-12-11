"""Agents: one harness, and every agent (and subagent) is a declaration run by it.

Declare them in a module you import at start-up (in Django, ``<your_app>/agents.py`` is imported for you)::

    from llm_kit import agent, tools

    agent(
        "crm.assistant",
        description="Answers staff questions about customers and invoices.",
        touchpoint="crm.assistant",
        prompt="You help {user} with customers and invoices. Today is {date}.",
        tools=tools.select(categories=["crm"]),
        subagents=["crm.researcher"],
    )

Each agent is a graph by its name (streaming endpoints, threads, checkpoints), can hand
work to its subagents with the ``delegate`` tool, and can be run from code::

    llm_kit.agents.run("crm.researcher", "Which invoices are overdue?", user=user)

or started in the background, to watch (or leave) while it works::

    run = llm_kit.agents.start("crm.researcher", "Audit last month's invoices", user=user)

``user`` is a user object in a Django project, a user id elsewhere.
"""

from llm_kit.core.agents import (
    AgentContext,
    AgentOverride,
    AgentResult,
    AgentSpec,
    PromptContext,
    Refused,
    UnknownAgent,
    agent,
    all_agents,
    get_agent,
    time_left,
)
from llm_kit.core.framework import django_app

_DJANGO = django_app()

if _DJANGO:
    from llm_kit.agents.run import arun, astart, config_for, run, start, stream, stream_sync, watch, watch_sync
else:
    from llm_kit.core.agents.api import arun, astart, run, start, watch, watch_sync
    from llm_kit.core.framework import needs_django

    __getattr__ = needs_django(__name__, {"stream", "stream_sync", "config_for"}, "Elsewhere, stream with RunServer.")

__all__ = [
    "AgentContext",
    "AgentOverride",
    "AgentResult",
    "AgentSpec",
    "PromptContext",
    "Refused",
    "UnknownAgent",
    "agent",
    "all_agents",
    "arun",
    "astart",
    "get_agent",
    "run",
    "start",
    "time_left",
    "watch",
    "watch_sync",
]
if _DJANGO:
    __all__ += ["config_for", "stream", "stream_sync"]
