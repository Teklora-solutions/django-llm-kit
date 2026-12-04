# Without Django

The engine is in `llm_kit.core`, and none of it imports Django: touchpoints, agents and subagents, structured output, retries and fallbacks, media, recording and checkpointer routing. You can use it in a script, a worker, or another web framework.

## Install

```
pip install django-llm-kit                       # the core only
pip install "django-llm-kit[litellm]"            # plus the default model backend
```

Django is in the `[django]` extra (and in `[all]`). A Django project already has Django, so nothing changes there.

## Set up

One call at start-up does what the Django app does when it starts:

```python
import llm_kit.core

env = llm_kit.core.setup({
    "RATE_LIMITS": {"openai/*": {"rpm": 500}},
    "DAILY_BUDGETS": {"touchpoints": {"app.cheap": 20}},
})
```

The dict holds the same keys as `LLM_KIT` (see [Settings](../reference/settings.md)); pass a function instead to have them read on every use. `setup` then wires:

| Piece | Without a framework |
|---|---|
| Model catalogue | the bundled snapshot, loaded at the first lookup. `env.sync_catalogue()` refreshes it from models.dev, OpenRouter and LiteLLM |
| Overrides | `setup(overrides={"app.cheap": {"default": "openai/gpt-4.1"}})`: the changes an admin makes under Django |
| API keys | `CREDENTIALS` (`fn(provider) -> key or [keys]`), then environment variables: `OPENAI_API_KEY`, or `OPENAI_API_KEYS` for several, comma-separated |
| Rate limits | `RATE_LIMITS`, counted per process |
| Circuit breaker | `CIRCUIT_BREAKER`: a provider that keeps failing is skipped for the fallbacks |
| Recording | sinks from `RECORD_SINKS` (default `["log"]`), costs from catalogue prices |
| Budgets | `DAILY_BUDGETS["touchpoints"]` and `daily_budget=`, from recorded spend |

### Several processes

Everything above is kept in memory, per process. Give `setup` shared stores to make several processes act as one:

```python
import redis
from llm_kit.core.touchpoints.ratelimit_stores import RedisStore

client = redis.Redis.from_url("redis://localhost:6379/0")
env = llm_kit.core.setup(
    settings,
    rate_limit_store=RedisStore(client),   # one rate-limit budget per model
    breaker_store=my_breaker_store,        # get(key), set(key, value, ttl), delete(key)
    catalogue=my_catalogue_store,          # a CatalogueStore: load() and save(...)
    spend_counter=my_counter,              # observability.spend.Counter: get/add per budget
    spend_seed=my_recorded_spend,          # fn(SpendKey, start) -> Decimal: budgets that outlive a process
)
```

Each store is a small interface. The Django app's versions, on its cache and database, are in `llm_kit.ratelimits.stores`, `llm_kit.monitoring.breaker`, `llm_kit.catalogue.store` and `llm_kit.observability`; read them as worked examples.

## Touchpoints and agents

```python
from llm_kit.core.agents import agent, arun, run
from llm_kit.core.touchpoints import touchpoint

cheap = touchpoint("app.cheap", default="openai/gpt-4o-mini", fallbacks=["anthropic/claude-haiku-5-5"])
reply = cheap.model().invoke("Say hello.")

agent("app.helper", description="Answers briefly.", touchpoint="app.cheap", tools=[my_tool], prompt="Be brief.")
result = run("app.helper", "What is 2 + 2?")
print(result.text)
```

`backend=` takes a built-in name (`"litellm"`, `"langchain"`), a dotted path, or the factory function itself: `fn(ref, params, api_keys) -> BaseChatModel`.

Agents take tool objects. Tool names (the catalogue of tools built from your models) need the Django app. Checkpoints stay in memory: a thread lasts as long as the process. For your own storage, pass an `AgentEnv` whose `graph()` builds with your checkpointer (`llm_kit.core.agents.build(spec, checkpointer)`).

## Recording

`setup` starts the recorder. To start it on its own, or with other sinks:

```python
from llm_kit.core import observability

observability.setup()                      # RECORD_SINKS, else ["log"]
observability.setup(["log", "otel"])       # or say which
observability.setup([MySink()], price_lookup=env.prices)
```

A sink is any object with `write(calls, runs, tools)`. `price_lookup` is `fn(model_ref) -> {"price_input": ..., ...} | None`; without it, calls are recorded without a cost. The `"database"` sink needs the Django app. Call `observability.flush()` before a script exits.

## Media

Generating media works the same way (`tp.image()`, `tp.video()`, `tp.speak()`, ...). To keep it, give `save()` a storage, or install a default one:

```python
from llm_kit.core.media import FileStorage, set_default_storage

set_default_storage(FileStorage("/srv/media"))
name = result.media[0].save()
```

A storage is anything with `save(name, file) -> name`, so a Django storage or your own S3 wrapper also fits.

## What needs Django

These use the database, the cache or Django's request handling. Another framework would need its own versions:

- Threads saved per user, visitor or tenant, and `DjangoSaver`
- Streaming and REST endpoints (SSE views, DRF, Channels)
- Background runs: `tp.start()` / `start_video()`, subagents that run in the background, wakes
- Tools built from your models, and agent overrides made in the admin
- Provider keys stored encrypted in the database, and settings, keys and budgets your users manage
- Monitoring queries, alerts and the admin

The interfaces they plug into are in the core: `AgentEnv` (tools, checkpoints, background work), `ResolutionEnv` (keys, catalogue, overrides, rate limits) and the catalogue's storage interface. The Django app is one implementation of each.
