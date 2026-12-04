---
description: Choose where LangGraph state is stored - in memory, LangGraph's PostgresSaver or your own saver in any Python app, and DjangoSaver on any Django database.
---

# Checkpointers

A thread's state (its messages, where the graph stopped, pending interrupts) is kept by a LangGraph checkpointer. Any LangGraph saver works: `InMemorySaver`, `PostgresSaver`, or your own. `DjangoSaver`, which keeps checkpoints in your Django database, is the Django app's and the default there.

## In any Python app

Graphs you compile yourself take a checkpointer as usual (`builder.compile(checkpointer=saver)`). Agents keep their checkpoints in memory, so a thread lasts as long as the process. To keep them elsewhere, install an `AgentEnv` whose `graph()` builds agents with your checkpointer:

```python
from llm_kit.core.agents import AgentEnv, build, get_agent, set_default_env
from llm_kit.core.checkpointers import build_checkpointer


class SavedAgents(AgentEnv):
    def __init__(self, checkpointer):
        super().__init__()
        self.checkpointer = build_checkpointer(checkpointer)
        self.graphs = {}

    def graph(self, name, *, ephemeral=False):
        if name not in self.graphs:
            self.graphs[name] = build(get_agent(name), self.checkpointer)
        return self.graphs[name]


set_default_env(SavedAgents(my_saver))
```

`build_checkpointer` takes a saver instance, a saver class, a zero-argument factory (or a dotted path to one), or `{"sync": factory, "async": factory}`, and returns a saver usable from sync and async code:

- **One async saver per event loop.** An async connection pool belongs to the loop that opened it. A Celery task that calls `asyncio.run` gets a new loop each time, and a shared saver would fail on the second task. With an `"async"` factory, llm-kit makes one async saver per running loop and closes the savers of loops that have finished.
- **Missing halves are filled in.** A sync-only saver (`PostgresSaver`) is run in a worker thread for async code. An async-only factory serves sync code from one background loop.

## With Django

Every graph and agent uses one checkpointer, set by `LLM_KIT["CHECKPOINTER"]`. Besides `None` and `"postgres"`, it takes what `build_checkpointer` takes:

| Value | Meaning |
|---|---|
| `None` (default) | `DjangoSaver`: llm-kit's tables, on any database Django supports (SQLite, Postgres, MySQL) |
| `"postgres"` | LangGraph's own `PostgresSaver`/`AsyncPostgresSaver`, on Django's Postgres database (`[postgres]` extra). Tables are created on first use, once per process, under an advisory lock so processes starting together don't race |
| `"myapp.ai:saver"` | a saver instance, a saver class, or a zero-argument factory |
| `{"sync": "myapp.ai:saver", "async": "myapp.ai:asaver"}` | separate factories for sync and async code; the async one may be a coroutine |

A project that already has an `AsyncPostgresSaver` can point at its factory, and its existing threads keep working.

- **Shut down cleanly.** With pooled savers (`"postgres"`, or a sync/async dict), `llm_kit.runtime.graphs.get_checkpointer().close()` frees the connections.
- **Deleting a `Thread`** deletes its state from whichever checkpointer is configured. With `DjangoSaver` its subagents' threads go too; other savers have no way to find those by prefix, so they stay in that checkpointer.

## Using DjangoSaver directly

```python
from llm_kit import DjangoSaver

graph = builder.compile(checkpointer=DjangoSaver())          # or DjangoSaver(using="replica")
graph.invoke({"messages": [("user", "hi")]}, {"configurable": {"thread_id": "abc"}})
```

It needs the Django app (`"llm_kit"` in `INSTALLED_APPS`) for its tables. It implements the sync and async LangGraph checkpointer API: `get_tuple`, `list` (with `filter`, `before`, `limit`), `put`, `put_writes`, `delete_thread`, `copy_thread`. That covers interrupts, time travel and forking.

Channel values are stored once per version in `CheckpointBlob` and shared across checkpoints, so long chats don't duplicate their history at every step. The checkpoint tables use plain string thread ids, so `DjangoSaver` works without llm-kit's `Thread` model. Checkpoints are visible read-only in the admin.

`prune` (deleting old checkpoints inside a thread) is not implemented, because LangGraph's delta channels make a naive version break state. `llm_kit_prune --threads DAYS` deletes whole idle threads instead.

## SQLite

With `DjangoSaver` on SQLite: LangGraph writes checkpoints from worker threads. Set this to avoid "database is locked" under concurrent load (Django 5.1+):

```python
DATABASES["default"]["OPTIONS"] = {"transaction_mode": "IMMEDIATE", "timeout": 20}
```

For tests on SQLite, see [Testing](testing.md).
