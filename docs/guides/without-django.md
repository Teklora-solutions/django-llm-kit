# Without Django

The engine is in `llm_kit.core`, and none of it imports Django: touchpoints, agents and subagents, structured output, retries and fallbacks, media, recording and checkpointer routing. You can use it in a script, a worker, or another web framework.

## Install

```
pip install django-llm-kit                       # the core only
pip install "django-llm-kit[litellm]"            # plus the default model backend
```

Django is in the `[django]` extra (and in `[all]`). A Django project already has Django, so nothing changes there.

## Configure

The settings are the same keys as `LLM_KIT` (see [Settings](../reference/settings.md)), given to `configure` as a dict or a function that returns one:

```python
from llm_kit.core import config

config.configure({"RETRY": {"attempts": 2, "max_wait": 10}})
```

API keys come from environment variables: `OPENAI_API_KEY`, or `OPENAI_API_KEYS` for several (comma-separated). To get keys from somewhere else (a vault), install a `ResolutionEnv` with `llm_kit.core.touchpoints.set_default_env`: its `api_keys(provider)` returns them. The `CREDENTIALS` setting is read by the Django app only.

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

Nothing is recorded until you start the recorder:

```python
from llm_kit.core import observability

observability.setup()                      # RECORD_SINKS, else ["log"]
observability.setup(["log", "otel"])       # or say which
observability.setup([MySink()], price_lookup=my_prices)
```

A sink is any object with `write(calls, runs, tools)`. Without `price_lookup` (`fn(model_ref) -> Prices | None`), calls are recorded without a cost. The `"database"` sink needs the Django app. Call `observability.flush()` before a script exits.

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
- Rate limits shared between processes, provider keys stored encrypted in the database, overrides your users manage
- The model catalogue's stored copy, monitoring, alerts and the admin

The interfaces they plug into are in the core: `AgentEnv` (tools, checkpoints, background work), `ResolutionEnv` (keys, catalogue, overrides, rate limits) and the catalogue's storage interface. The Django app is one implementation of each.
