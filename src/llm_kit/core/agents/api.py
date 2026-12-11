"""Running agents from code on the installed engines, with the Django app's signatures: what
``llm_kit.agents.run`` / ``start`` are without Django.

``user`` and ``tenant`` (or ``caller``, an ``Owner``) say who the run is for: its tools, saved
settings, keys and budgets follow them. A run without ``thread`` / ``thread_id`` is throwaway.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

from llm_kit.core.agents import runner
from llm_kit.core.agents.results import AgentResult
from llm_kit.core.agents.spec import get_agent

__all__ = ["arun", "astart", "run", "start", "watch", "watch_sync"]


def _thread_id(thread: Any) -> str:
    return str(getattr(thread, "thread_id", None) or getattr(thread, "pk", thread))


def _caller(caller: Any, user: Any, tenant: Any) -> Any:
    if caller is not None or (user is None and tenant is None):
        return caller
    from llm_kit.core.background.api import owner_of

    return owner_of(None, user, tenant)


def _config(config: dict | None, thread_id: str | None, retry: Any, budget: Any) -> dict:
    from llm_kit.core.agents.limits import EPHEMERAL_KEY, TREE_KEY, Tree
    from llm_kit.core.observability.handler import get_handler
    from llm_kit.core.touchpoints.retry import RETRY_KEY, RetryPolicy

    config = dict(config or {})
    configurable = dict(config.get("configurable") or {})
    if retry is not None:
        configurable[RETRY_KEY] = RetryPolicy.coerce(retry)
    configurable.setdefault(TREE_KEY, Tree.new(budget))
    if thread_id is None:  # nothing will continue it: its state stays in memory
        configurable[EPHEMERAL_KEY] = True
    config["configurable"] = configurable
    if (handler := get_handler()) is not None:  # recorded, alongside any callbacks of your own
        mine = config.get("callbacks") or []
        config["callbacks"] = [handler, *(mine if isinstance(mine, list) else [mine])]
    return config


def _owner(who: Any) -> Any:
    """The ``Owner`` a run's hooks see, for a caller (an ``Owner``, a ``Caller`` or ``None``)."""
    from llm_kit.core.threads import Owner

    if who is None:
        return Owner()
    if isinstance(who, Owner):
        return who
    return Owner(user=getattr(who, "user", None), tenant=getattr(who, "tenant_id", None) or None)


def _prepare(name, task, *, user, tenant, caller, thread_id, thread, retry, budget, config, context):
    """The run's config, with its caller, run through the run hooks (``RUN_HOOKS`` and the
    graph's ``prepare``). A ``thread`` supplies the thread id, and the user and tenant when not given."""
    from langchain_core.messages import HumanMessage

    from llm_kit.core.background.engine import default_background
    from llm_kit.core.hooks import check_context, prepare
    from llm_kit.core.touchpoints.touchpoint import with_caller

    spec = get_agent(name)
    if thread is not None:
        if getattr(thread, "graph", name) != name:
            raise ValueError(f"Thread {_thread_id(thread)} runs {thread.graph!r}, not {name!r}.")
        if caller is None:
            user = user if user is not None else (getattr(thread, "user_id", None) or None)
            tenant = tenant if tenant is not None else (getattr(thread, "tenant", None) or None)
        thread_id = _thread_id(thread)
    who = _caller(caller, user, tenant)
    cfg = runner.root_config(spec, with_caller(_config(config, thread_id, retry, budget), who), thread_id)
    return prepare(
        name,
        {"messages": [HumanMessage(content=task)]},
        cfg,
        payload={"message": task},
        owner=_owner(who),
        thread=thread,
        graph_hook=default_background().prepare_hook(name),
        context=check_context(context),
    )


def run(
    name: str,
    task: str,
    *,
    user: Any = None,
    tenant: Any = None,
    caller: Any = None,
    thread_id: str | None = None,
    thread: Any = None,
    retry: Any = None,
    budget: Any = None,
    context: dict | None = None,
    config: dict | None = None,
) -> AgentResult:
    """Run agent ``name`` on ``task`` to the end. ``thread`` or ``thread_id`` continues a conversation.

    ``context``: facts only your server knows, for the run hooks (``run.context``): a small JSON object."""
    from llm_kit.core.hooks import entered

    setup = _prepare(
        name,
        task,
        user=user,
        tenant=tenant,
        caller=caller,
        thread_id=thread_id,
        thread=thread,
        retry=retry,
        budget=budget,
        config=config,
        context=context,
    )
    with entered(setup.contexts):
        return runner.run(name, task, config=setup.config, input=setup.input)


async def arun(
    name: str,
    task: str,
    *,
    user: Any = None,
    tenant: Any = None,
    caller: Any = None,
    thread_id: str | None = None,
    thread: Any = None,
    retry: Any = None,
    budget: Any = None,
    context: dict | None = None,
    config: dict | None = None,
) -> AgentResult:
    import asyncio

    from llm_kit.core.hooks import aentered

    setup = await asyncio.to_thread(
        _prepare,
        name,
        task,
        user=user,
        tenant=tenant,
        caller=caller,
        thread_id=thread_id,
        thread=thread,
        retry=retry,
        budget=budget,
        config=config,
        context=context,
    )
    async with aentered(setup.contexts):
        return await runner.arun(name, task, config=setup.config, input=setup.input)


def start(
    name: str,
    task: str,
    *,
    user: Any = None,
    tenant: Any = None,
    caller: Any = None,
    thread: Any = None,
    model: str | None = None,
    queue: bool | None = None,
    context: dict | None = None,
    behind_interrupt: bool = False,
) -> Any:
    """Start agent ``name`` on ``task`` in the background (on the installed ``Background``) and
    return the run at once. Without ``thread`` a new one is made for it, in the background's
    thread store. ``RunBusy`` when ``thread`` has a run in progress, unless ``queue=True``."""
    from llm_kit.core.background.api import owner_of
    from llm_kit.core.background.engine import default_background
    from llm_kit.core.threads import Threads

    get_agent(name)  # UnknownAgent before anything is created
    background = default_background()
    owner = caller if caller is not None else owner_of(None, user, tenant)
    if thread is None:
        thread = Threads(background.threads).create(name, owner, title=str(task)[:255])
    payload: dict[str, Any] = {"message": task}
    if model is not None:
        payload["model"] = model
    return background.start(thread, payload, owner, queue=queue, context=context, behind_interrupt=behind_interrupt)


async def astart(name: str, task: str, **kwargs: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(start, name, task, **kwargs)


def watch(run: Any, after: int | None = None) -> AsyncIterator[dict]:
    """A background run's events: a snapshot, then what it does, until a final ``status``."""
    from llm_kit.core.background.api import watch as watch_run

    return watch_run(run, after=after)


def watch_sync(run: Any, after: int | None = None) -> Iterator[dict]:
    """``watch`` for synchronous code: the same events, produced on a loop thread to the side."""
    from llm_kit.core.syncstream import sync_stream

    return sync_stream(watch(run, after=after))
