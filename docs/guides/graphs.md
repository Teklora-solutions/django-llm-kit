---
description: Register LangGraph graphs by name; llm-kit compiles them with a checkpointer and runs them for clients, background runs and wakes, with server-side run hooks.
---

# Graphs

Register a LangGraph graph under a name, and llm-kit compiles it with a checkpointer and runs it by that name: for clients ([streaming](streaming.md)), [background runs](streaming.md#background-runs) and [wakes](wakes.md).

With Django, each entry in `LLM_KIT["GRAPHS"]` names a graph that clients can run through the [streaming views, REST API and WebSocket](streaming.md):

```python
LLM_KIT = {
    "GRAPHS": {
        "assistant": {"graph": "myapp.graphs:builder", "touchpoint": "myapp.chat"},
        "summariser": "myapp.graphs.summariser",
    },
    "DEFAULT_GRAPH": "assistant",
}
```

Outside Django, put the same entries in a `GraphRegistry`, with the checkpointer to compile them with. Give it to your `Threads`, `Background` and `RunServer` (see [Outside Django](without-django.md#threads)):

```python
from langgraph.checkpoint.memory import InMemorySaver
from llm_kit.core.graphs import GraphRegistry

saver = InMemorySaver()                  # or a checkpointer on your database
registry = GraphRegistry(
    targets=lambda: {
        "assistant": {"graph": "myapp.graphs:builder", "touchpoint": "myapp.chat"},
        "summariser": "myapp.graphs.summariser",
    },
    checkpointer=lambda: saver,
    default=lambda: "assistant",
)
runs = Background(graphs=registry, threads=threads.store)
```

`targets` is read on every lookup, so it may return entries that change.

## What a graph entry can point at

The value is a dotted path (`pkg.mod:attr` or `pkg.mod.attr`), or the object itself, to one of:

| Target | What llm-kit does |
|---|---|
| uncompiled `StateGraph` | `builder.compile(checkpointer=<configured checkpointer>)` |
| compiled graph | attaches the checkpointer unless it already has one |
| `fn(checkpointer)` factory | calls it; use this for `create_agent(..., checkpointer=checkpointer)` or custom compile options |

Or a dict `{"graph": <path>, "touchpoint": "<name>", "prepare": "<hook>"}`. The touchpoint is the policy a client's `"model"` choice is checked against. Without a touchpoint, a request that sends `"model"` is rejected with 400. `prepare` is a [run hook](#run-hooks) for this graph.

With Django, graph modules are imported at startup, so touchpoints declared in them are registered before the first request. Elsewhere, `registry.import_modules()` does the same.

## Agents are graphs too

Every [agent](agents.md) declared with `agent(...)` can run as a graph under its own name.

- With Django, it needs no entry in `GRAPHS`. Agent names must not clash with `GRAPHS` keys; this is checked at startup.
- Outside Django, a `Background` without `graphs=` runs the declared agents by name. With a registry, it runs what the registry lists, so list the agents you want there too, as factories:

```python
from llm_kit.core.agents import build, get_agent

targets = {
    "assistant": {"graph": "myapp.graphs:builder", "touchpoint": "myapp.chat"},
    "crm.assistant": {"graph": lambda checkpointer: build(get_agent("crm.assistant"), checkpointer),
                      "touchpoint": "crm.assistant"},
}
```

## Using a graph in your own code

```python
import llm_kit

graph = llm_kit.get_graph("assistant")    # with Django: compiled, cached per process
graph = registry.get("assistant")         # elsewhere: the same, from your registry
graph.invoke({"messages": [("user", "hi")]}, {"configurable": {"thread_id": "abc"}})
```

The default graph (`DEFAULT_GRAPH` with Django, `default=` on a registry) is the one used when a request doesn't say; if only one graph is registered, that one is the default.

## Choosing the model inside a node

Inside a node, ask the touchpoint for a model with the run's config. The config carries the client's pick (if the policy allows it) and the caller:

```python
def call_model(state, config):
    llm = chat.model(config=config)
    return {"messages": [llm.invoke(state["messages"], config)]}
```

Passing `config` on to `invoke` keeps the call inside the run, so tokens stream to the client and the call is recorded against the run.

## Run hooks

Some of a run's input isn't the client's to decide: what the caller may do, who the answer is for, which tools are allowed, where to record activity. A run hook sets it on the server, every time a graph runs:

- background runs, in whichever process or worker runs them;
- `agents.run`/`arun` from your code (and `agents.stream`, with Django);
- with Django, the SSE, REST and WebSocket views; elsewhere, `RunServer`.

Hooks are listed in the `RUN_HOOKS` setting (`LLM_KIT`, or `llm_kit.core.setup({...})` outside Django), and per graph in its entry's `prepare`:

```python
LLM_KIT = {
    "RUN_HOOKS": ["myapp.llm:prepare"],           # every graph and agent
    "GRAPHS": {"support": {"graph": "myapp.graphs:support", "prepare": "myapp.llm:support_only"}},
}

# myapp/llm.py
def prepare(run):
    user = run.owner.user
    run.set_state(
        audience="staff" if user and user.is_staff else "customer",
        can_refund=bool(user and user.has_perm("shop.refund")),
    )
    run.set_configurable(__corpus=f"kb-{run.owner.tenant_id}")   # server-only
    run.add_callback(ActivityRecorder(run.thread))
    return [use_channel("web"), telemetry_row(run)]              # context managers, sync or async
```

A hook is a plain function (it may query the database) called with a `RunSetup` just before the run, in the process that runs it. A hook may:

- **set state** with `run.set_state(...)`. The keys are merged over the graph's input after the client's, so a client can't set or replace them; when resuming an interrupt they become the `Command`'s `update`. Set every key your graph relies on, every time. `run.input` can also be changed in place, for example to turn attachments into content blocks.
- **set configuration** with `run.set_configurable(...)`, which overrides the client's. Keys starting with `__` never come from a client.
- **add callbacks** with `run.add_callback(cb)`.
- **wrap the run** by returning context managers (or calling `run.enter(cm)`). They are entered around the whole run, in order, in the task that runs it, and exited when it ends however it ends. This is the place to set ContextVars your tools read, or write a row in `finally`.

It sees `run.graph`, `run.owner` (`user`, `tenant`; with Django the user is a user object, elsewhere what the run's `Owner` holds), `run.thread`, `run.payload` (a read-only copy of what the client sent), `run.background` and `run.context`.

### Server-set context

The payload is shaped by the client. Facts only your server knows go in `context` instead: the channel a message came in on, an API key's narrowed permissions, attachment ids you've already checked against the caller. Your own views and tasks pass it:

```python
background.start(thread, {"message": text}, user=user, context={"channel": "chat", "attachments": [42]})
agents.start(..., context={...})
agents.run("support.assistant", text, user=user, context={"channel": "api", "scopes": ["orders:read"]})
setup = runtime.runs.prepare(thread, payload, owner=owner, context={...})   # with Django, if you run graphs yourself
```

Outside Django, `llm_kit.core.hooks.prepare(...)` is what to call if you run graphs yourself.

Hooks get it read-only as `run.context`. Tools can read it with `llm_kit.core.hooks.context_of(config)`. No transport ever sets it from a request: a `"context"` key in a client's body is ignored, and `__llm_kit_context` in its `configurable` is dropped like every `__` key. So it is empty for runs the built-in views start, unless your own view passes it.

It must be a small JSON object (16 KB at most), because it is saved with a background run for the worker. A background subagent inherits its parent run's context, and so does the report of its answer.

For a background run, the hooks run in the worker, from the saved payload and owner, not when the run is queued. A permission change between queueing and running is seen. Nothing the hooks return is stored.

**Errors fail the run before anything runs.** Raise `llm_kit.core.hooks.RunRefused("…")` to refuse it: a 403 with your message (from the Django views or `RunServer`), a WebSocket `error`, or a background run in status `error` with that message. Anything else a hook raises, or a context manager raises on entering, is an `error` event (details only with `EXPOSE_ERRORS`), a 500 from the REST API, or status `error`, and is logged. Hooks run in order: `RUN_HOOKS`, then the graph's `prepare`. With Django, a run started inside another agent's request (`agents.run` from a tool) doesn't run them again: it is part of that request. Outside Django, such a run is a request of its own and runs them.

