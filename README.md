# django-llm-kit

[![CI](https://github.com/Teklora-solutions/django-llm-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/Teklora-solutions/django-llm-kit/actions/workflows/ci.yml)
[![Docs](https://github.com/Teklora-solutions/django-llm-kit/actions/workflows/docs.yml/badge.svg)](https://teklora-solutions.github.io/django-llm-kit/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Teklora-solutions/django-llm-kit/blob/master/LICENSE)

LangGraph and LangChain for your Python app. Declare your touchpoints, agents, tools and wakes in code: llm-kit picks each call's model and falls back when a provider fails, keeps agents and tools within what their caller may do, runs long work in the background, and records every call and what it cost. In a Django project, the Django app adds the database storage, the HTTP and WebSocket endpoints, and the admin screens.

**Documentation: https://teklora-solutions.github.io/django-llm-kit/** · for AI assistants: [`llms.txt`](https://teklora-solutions.github.io/django-llm-kit/llms.txt), [`llms-full.txt`](https://teklora-solutions.github.io/django-llm-kit/llms-full.txt), and every page as Markdown.

- **[Touchpoints](https://teklora-solutions.github.io/django-llm-kit/guides/touchpoints/)**: each place your code calls a model declares its model, fallbacks, required capabilities and **who may choose the model** (server, or client within limits). Admins can narrow it without a deploy.
- **[Generated media](https://teklora-solutions.github.io/django-llm-kit/guides/media/)**: images, video, speech, transcripts and document text through touchpoints, for every provider LiteLLM supports, with the same keys, fallbacks, records and budgets as chat. Videos run as background jobs, with provider webhooks.
- **[Agents and subagents](https://teklora-solutions.github.io/django-llm-kit/guides/agents/)**: one harness runs every agent; a subagent is the same harness with another model, prompt and tools. Delegation (or work handed to a subagent in the background, which reports back when done), limits, budgets, history windows, admin overrides, and a recorded run tree.
- **[Waking agents](https://teklora-solutions.github.io/django-llm-kit/guides/wakes/)**: agents that start work on their own, on a schedule, when a model is saved, a signed webhook arrives or another agent finishes, or from triggers you write. Deduplicated, budgeted, rate-limited, paused when they keep failing, and logged.
- **[Tools](https://teklora-solutions.github.io/django-llm-kit/guides/tools/)**: register tools behind permissions; each run gets only the tools its caller may use, and a tool always knows who is asking. With Django, declare what agents may see on a model and get find/save tools limited to the caller's rows, with approval before changes.
- **[Model catalogue](https://teklora-solutions.github.io/django-llm-kit/guides/catalogue/)**: prices, limits and capabilities for ~12,600 models, synced from models.dev, OpenRouter and LiteLLM.
- **[Observability](https://teklora-solutions.github.io/django-llm-kit/guides/observability/)**: every model call, tool call and run recorded: tokens, cost, latency, time to first token, which model answered after fallbacks, and classified errors. Database, JSON logs, OpenTelemetry.
- **[Monitoring](https://teklora-solutions.github.io/django-llm-kit/guides/monitoring/)**: with Django, query functions, JSON API, an admin dashboard, a per-provider circuit breaker, alerts (email/webhook/signal), `llm_kit_status`, Prometheus.
- **[Checkpointers](https://teklora-solutions.github.io/django-llm-kit/guides/checkpointer/)**: LangGraph's savers (memory, Postgres, your own); with Django, `DjangoSaver` keeps state in your database (SQLite, Postgres, MySQL).
- **[Streaming and APIs](https://teklora-solutions.github.io/django-llm-kit/guides/streaming/)**: one payload and one set of events, served by `RunServer` in any async framework, or by the Django app's SSE views, DRF API and Channels WebSocket consumer. Background runs outlive the request: closing the tab or a deploy doesn't stop them, and anyone allowed can watch or cancel them from anywhere.
- **[Access control](https://teklora-solutions.github.io/django-llm-kit/guides/access/)**: threads belong to a user, a visitor, a key your code chose, or nobody; tenants are isolated.
- **[Settings your users manage](https://teklora-solutions.github.io/django-llm-kit/guides/settings/)**: tenants and users pick their model and parameters, bring their own API keys and set spending limits, within rules you set in code. With Django, through a JSON API or ready-made templates.
- **[Outside Django](https://teklora-solutions.github.io/django-llm-kit/guides/without-django/)**: keep threads, runs, wakes and settings in your own database or Redis, share state between processes, and serve runs from FastAPI or any async framework.

```
pip install "django-llm-kit[litellm]"   # any Python app
pip install "django-llm-kit[all]"       # a Django project: django + drf + channels + litellm + crypto + otel + cron
```

The ready-made HTTP routes, the admin, monitoring, tools built from your models and `DjangoSaver` are the parts that need Django.

Requires Python 3.11+, LangGraph 1.1.5+ and LangChain 1.0+ (langchain-core 1.2.5+); the Django app needs Django 5.0+ (5.0, 5.2 and 6.0 are tested in CI).

## Quick start

```python
import llm_kit.core
from llm_kit import agent, agents, touchpoint

llm_kit.core.setup()     # once at start-up (a Django project skips this: the app does it)

touchpoint("app.chat", default="anthropic/claude-sonnet-5-5", fallbacks=["gemini/gemini-3.8-flash"])
agent("app.helper", description="Answers questions.", touchpoint="app.chat", prompt="Be brief.")

print(agents.run("app.helper", "What is LangGraph?", user="u1").text)
```

### In a Django project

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

```python
# myapp/touchpoints.py  (imported automatically at startup)
from llm_kit import ClientChoice, touchpoint

chat = touchpoint(
    "myapp.chat",
    default="anthropic/claude-sonnet-5-5",
    fallbacks=["gemini/gemini-3.8-flash"],
    requires={"tool_call": True},
    choice=ClientChoice(allow=("anthropic/*", "gemini/*"), max_price_input=5),
)
```

```python
# myapp/graphs.py
from langgraph.graph import START, END, MessagesState, StateGraph
from myapp.touchpoints import chat

def call_model(state: MessagesState, config):
    llm = chat.model(config=config)          # the client's pick if allowed, else the default; with fallbacks
    return {"messages": [llm.invoke(state["messages"], config)]}

builder = StateGraph(MessagesState)          # uncompiled: llm-kit compiles it with DjangoSaver
builder.add_node("model", call_model)
builder.add_edge(START, "model")
builder.add_edge("model", END)
```

```python
# urls.py
urlpatterns = [
    path("llm/", include("llm_kit.transport.sse.urls")),          # SSE streaming
    path("llm/api/", include("llm_kit.transport.api.urls")),  # REST API (needs DRF)
]
```

```
python manage.py migrate
```

Then stream a reply:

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

See [Getting started](https://teklora-solutions.github.io/django-llm-kit/getting-started/) for the rest, and the [guides](https://teklora-solutions.github.io/django-llm-kit/) for each feature.

## Example project

```
git clone https://github.com/Teklora-solutions/django-llm-kit && cd django-llm-kit
uv venv && uv pip install -e ".[dev]"
cd example && python manage.py migrate
ANTHROPIC_API_KEY=… python manage.py runserver        # or LLM_KIT_DEMO_OFFLINE=1 for an echo model
```

Open http://localhost:8000 for a streaming chat page with a model picker. It runs the `chat.assistant` agent (`example/chat/agents.py`), which hands questions about your notes to a read-only `chat.researcher` on another model. Offline, a message containing "research" shows the hand-off. Sign in (`python manage.py createsuperuser`) and open http://localhost:8000/settings/ for a user's AI settings page (model, temperature, their own API keys, a spending limit), built from llm-kit's [settings templates](https://teklora-solutions.github.io/django-llm-kit/guides/settings/).

## Status

Beta. The API may still change before 1.0; every breaking change is listed in the [changelog](https://github.com/Teklora-solutions/django-llm-kit/blob/master/CHANGELOG.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](https://github.com/Teklora-solutions/django-llm-kit/blob/master/CONTRIBUTING.md); report security issues privately as described in [SECURITY.md](https://github.com/Teklora-solutions/django-llm-kit/blob/master/SECURITY.md).

## License

[MIT](https://github.com/Teklora-solutions/django-llm-kit/blob/master/LICENSE)
