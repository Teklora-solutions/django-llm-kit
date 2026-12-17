"""django-llm-kit: LangGraph & LangChain for your Python app, with a Django app built in.

Most-used entry points::

    from llm_kit import touchpoint, ClientChoice, ServerChoice, agent
    from llm_kit import agents, tools, wakes, scoped, background

They work in any Python app (call ``llm_kit.core.setup()`` once at start-up). In a Django project
(``"llm_kit"`` in ``INSTALLED_APPS``) they keep their state in your database, and the Django app
adds ``get_graph``, ``DjangoSaver``, ``llm_kit.catalogue``, endpoints and the admin.
"""

__version__ = "0.3.0"

__all__ = [
    "AllModelsFailed",
    "ClientChoice",
    "EmptyResponse",
    "DjangoSaver",
    "KeyPolicy",
    "Param",
    "RetryPolicy",
    "ServerChoice",
    "Settable",
    "agent",
    "get_graph",
    "get_touchpoint",
    "touchpoint",
]

_CORE = {"touchpoint", "get_touchpoint", "ClientChoice", "ServerChoice", "RetryPolicy"}


def __getattr__(name):
    # Lazy imports so `import llm_kit` works before Django apps are loaded.
    if name in _CORE:
        from llm_kit.core import touchpoints

        return getattr(touchpoints, name)
    if name in ("Settable", "Param", "KeyPolicy"):
        from llm_kit.core import scoped

        return getattr(scoped, name)
    if name in ("AllModelsFailed", "EmptyResponse"):
        from llm_kit.core import errors

        return getattr(errors, name)
    if name == "agent":
        from llm_kit.core.agents import agent

        return agent
    if name == "DjangoSaver":
        from llm_kit.persistence.saver import DjangoSaver

        return DjangoSaver
    if name == "get_graph":
        from llm_kit.runtime.graphs import get_graph

        return get_graph
    raise AttributeError(f"module 'llm_kit' has no attribute {name!r}")
