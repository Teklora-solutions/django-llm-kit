---
description: django-llm-kit brings LangGraph and LangChain to your Python app, with model policies, agents, wakes, budgets, background runs and cost tracking; in Django, with the database, endpoints and admin too.
---

# django-llm-kit

LangGraph and LangChain for your Python app. Declare your touchpoints, agents, tools and wakes in code: llm-kit picks each call's model and falls back when a provider fails, keeps agents and tools within what their caller may do, runs long work in the background, and records every call and what it cost. In a Django project, the Django app adds the database storage, the HTTP and WebSocket endpoints, and the admin screens.

```
pip install "django-llm-kit[litellm]"   # any Python app
pip install "django-llm-kit[all]"       # a Django project
```

Then see [Getting started](getting-started.md).

## What you get

| Feature | In one line | Guide |
|---|---|---|
| **Graphs** | Register a LangGraph graph by dotted path; it is compiled with a checkpointer and run, streamed and resumed like an agent. | [Graphs](guides/graphs.md) |
| **Touchpoints** | Each place your code calls a model declares its default, fallbacks, required capabilities and who may pick the model. Admins can narrow it without a deploy. | [Touchpoints](guides/touchpoints.md) |
| **Generated media** | Images, video, speech, transcripts and document text through touchpoints, with the same keys, fallbacks, records and budgets as chat; videos as background jobs. | [Generated media](guides/media.md) |
| **Agents and subagents** | One harness runs every agent; a subagent is the same harness with another model, prompt and tools. Work can go to a subagent in the background, which reports back when it's done. | [Agents](guides/agents.md) |
| **Waking agents** | Agents that start work on their own: on a schedule, when a model is saved, a signed webhook arrives or another agent finishes. | [Waking agents](guides/wakes.md) |
| **Tools** | Register tools behind permissions; each run gets only the tools its caller may use, and a tool always knows who is asking. With Django, tools are also generated from your models, limited to the caller's rows, with approvals. | [Model tools](guides/tools.md) |
| **Model catalogue** | Prices, limits and capabilities for about 12,600 models from models.dev, OpenRouter and LiteLLM. | [Catalogue](guides/catalogue.md) |
| **Observability** | Every model call, tool call and run recorded: tokens, cost, latency, fallbacks, classified errors. | [Observability](guides/observability.md) |
| **Monitoring** | A per-provider circuit breaker everywhere; with Django, query functions, a JSON API, an admin dashboard, alerts and Prometheus. | [Monitoring](guides/monitoring.md) |
| **Checkpointer** | Graph state in LangGraph's savers (memory, Postgres, your own); with Django, `DjangoSaver` keeps it in your database. | [Checkpointers](guides/checkpointer.md) |
| **Streaming and APIs** | One payload and one set of events, served by `RunServer` in any async framework, or by the Django app's SSE views, DRF API and Channels consumer. Background runs outlive the request and can be watched or cancelled from anywhere. | [Streaming and APIs](guides/streaming.md) |
| **Access control** | Threads belong to a user, a visitor, a key your code chose, or nobody; tenants are isolated. | [Access control](guides/access.md) |
| **Settings your users manage** | Tenants and users pick their model and parameters, bring their own API keys and set spending limits, within rules you set in code. | [Settings](guides/settings.md) |
| **Outside Django** | Keep threads, runs, wakes and settings in your own database or Redis, share state between processes, and serve runs over HTTP. | [Outside Django](guides/without-django.md) |

## How it fits together

```mermaid
flowchart LR
    C[Client] -->|SSE / REST / WebSocket| T[Transports]
    T --> A[Access control]
    A --> G[Graph or agent]
    G --> TP[Touchpoint]
    TP -->|resolves model via| CAT[Catalogue]
    TP --> P[(Model provider)]
    G --> TL[Model tools]
    G --> CK[(Checkpointer)]
    TP -. callbacks .-> O[Recorder]
    O --> DB[(Calls, runs, tool calls)]
    DB --> M[Monitoring]
    M -->|circuit state| TP
```

Everything model-related goes through a **touchpoint**, so every call is checked against the catalogue, can fall back to another provider, and is recorded. The logic lives in `llm_kit.core`, which never imports Django. The public packages (`llm_kit.agents`, `tools`, `wakes`, `scoped`, `background`) run on it in any Python app; in a Django project they keep their state in your database through the Django app, so the same code works in both.

## Requirements

- Python 3.11+
- For the Django app: Django 5.0+ (5.1+ recommended for SQLite's `transaction_mode`)
- LangGraph 1.1.5+ (with langgraph-checkpoint 4.3+) and LangChain 1.0+ (langchain-core 1.2.5+)
- For streaming: an async framework (an ASGI server such as Daphne or Uvicorn). Under WSGI, Django's SSE views work but buffer the whole reply.

## For AI assistants

Every page of these docs is also published as plain Markdown: add `.md` to a page's path (for example [`guides/agents.md`](https://teklora-solutions.github.io/django-llm-kit/guides/agents.md)). [`llms.txt`](https://teklora-solutions.github.io/django-llm-kit/llms.txt) lists all pages with a one-line summary, and [`llms-full.txt`](https://teklora-solutions.github.io/django-llm-kit/llms-full.txt) holds the whole documentation in one file.

## Next

Start with [Getting started](getting-started.md).
