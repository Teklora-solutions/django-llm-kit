---
description: Install django-llm-kit, declare a touchpoint and an agent, and run it, in any Python app or in a Django project.
---

# Getting started

llm-kit runs in any Python app: a script, a worker, FastAPI or another framework. In a Django project, the Django app adds the database tables, endpoints and admin. Start with [Any Python app](#any-python-app) or go straight to [In a Django project](#in-a-django-project).

## Install

```
pip install "django-llm-kit[litellm]"   # any Python app
pip install "django-llm-kit[all]"       # a Django project: the Django app and every integration
```

Pick extras to suit:

| Extra | Adds | Needed for |
|---|---|---|
| `litellm` | `langchain-litellm` | the default model backend (every provider through one dependency) |
| `django` | Django 5.0+ | the Django app (a Django project already has it) |
| `drf` | Django REST Framework | the Django app's REST API, monitoring and tools endpoints |
| `channels` | Django Channels | the Django app's WebSocket consumer |
| `crypto` | `cryptography` | provider keys your users bring, stored encrypted |
| `otel` | OpenTelemetry API | the `otel` record sink |
| `redis` | `redis` | sharing rate limits, run events and replay between processes |
| `cron` | `croniter` | `cron()` wakes |
| `postgres` | `langgraph-checkpoint-postgres`, `psycopg` | `CHECKPOINTER = "postgres"` |

Without `litellm`, touchpoints use LangChain's `init_chat_model`, which needs the provider's own `langchain-*` package (for example `langchain-anthropic`).

Set the provider keys as environment variables (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, …). See [Touchpoints](guides/touchpoints.md) for other key sources.

## Any Python app

```python
import llm_kit.core
from llm_kit import agent, agents, touchpoint

llm_kit.core.setup()     # once at start-up; optional settings: the same keys as Django's LLM_KIT

touchpoint(
    "app.chat",
    default="anthropic/claude-sonnet-5-5",
    fallbacks=["gemini/gemini-3.8-flash"],
)
agent("app.helper", description="Answers questions.", touchpoint="app.chat", prompt="Be brief.")

result = agents.run("app.helper", "What is LangGraph?", user="u1")
print(result.text)
```

A **touchpoint** is one place your code calls a model: its default, fallbacks and who may pick the model. An **agent** runs on a touchpoint, with tools and subagents if you give it some. Every call is recorded with its tokens and cost (to the log by default).

From here:

- [Agents and subagents](guides/agents.md), [Tools](guides/tools.md), [Waking agents](guides/wakes.md): what agents can do.
- [Outside Django](guides/without-django.md): keep threads, runs and settings in your own database, share state between processes, and serve runs over HTTP (FastAPI shown).

## In a Django project

### Configure

```python
# settings.py
INSTALLED_APPS = [
    "daphne",            # optional: makes `runserver` ASGI so SSE/WebSockets stream
    ...,
    "rest_framework",    # optional
    "channels",          # optional
    "llm_kit",
]

LLM_KIT = {
    # "touchpoint": the policy a client's "model" choice is checked against
    "GRAPHS": {"assistant": {"graph": "myapp.graphs:builder", "touchpoint": "myapp.chat"}},
}
```

### Declare a touchpoint

A touchpoint is one place your code calls a model. Put touchpoints in `<app>/touchpoints.py`; that module is imported at startup.

```python
# myapp/touchpoints.py
from llm_kit import ClientChoice, touchpoint

chat = touchpoint(
    "myapp.chat",
    default="anthropic/claude-sonnet-5-5",
    fallbacks=["gemini/gemini-3.8-flash"],
    requires={"tool_call": True},
    choice=ClientChoice(allow=("anthropic/*", "gemini/*"), max_price_input=5),
)
```

### Write a graph

```python
# myapp/graphs.py
from langgraph.graph import START, END, MessagesState, StateGraph
from myapp.touchpoints import chat

def call_model(state: MessagesState, config):
    llm = chat.model(config=config)   # the client's pick if allowed, else the default; with fallbacks
    return {"messages": [llm.invoke(state["messages"], config)]}

builder = StateGraph(MessagesState)   # uncompiled: llm-kit compiles it with the checkpointer
builder.add_node("model", call_model)
builder.add_edge(START, "model")
builder.add_edge("model", END)
```

You don't have to write graphs by hand: an [agent](guides/agents.md) declared with `agent(...)` is a graph too.

### Add the URLs

```python
# urls.py
urlpatterns = [
    path("llm/", include("llm_kit.transport.sse.urls")),      # SSE streaming (+ /llm/metrics/)
    path("llm/api/", include("llm_kit.transport.api.urls")),  # REST API (needs DRF)
]
```

```
python manage.py migrate
python manage.py llm_kit_sync_catalogue     # or --offline to load the bundled snapshot
```

### Stream a reply

```
curl -N -X POST localhost:8000/llm/stream/ -H 'Content-Type: application/json' \
     -b cookies.txt -H "X-CSRFToken: $CSRF" -d '{"message": "Hello!", "model": "gemini/gemini-3.8-flash"}'

event: thread
data: {"id": "6f1c…", "graph": "assistant"}

event: token
data: {"node": "model", "message": {"id": "run-…", "type": "AIMessageChunk", "content": "Hi"}}
…
event: end
data: {"next": [], "interrupts": []}
```

The SSE views use Django sessions, so the request needs a session cookie and a CSRF token. See [Streaming and APIs](guides/streaming.md) for the payload, the events, the REST API and WebSockets.

### Check your setup

```
python manage.py check                   # includes llm-kit's system checks
python manage.py llm_kit_touchpoints     # what each touchpoint resolves to, and problems
python manage.py llm_kit_status          # catalogue age, open circuits, last 24 h
```

## Try the example project

The repository has a runnable demo: a streaming chat page with a model picker, an agent that hands questions to a read-only subagent, and a `Note` model exposed as agent tools.

```
git clone https://github.com/Teklora-solutions/django-llm-kit
cd django-llm-kit && uv venv && uv pip install -e ".[dev]"
cd example
python manage.py migrate
ANTHROPIC_API_KEY=… python manage.py runserver        # or LLM_KIT_DEMO_OFFLINE=1 for an echo model
```

Open <http://localhost:8000>. Offline, a message containing "research" shows the hand-off to the subagent.
