---
description: Use llm-kit in a script, a worker, FastAPI or another framework: set-up, your own stores, several processes, and serving runs over HTTP.
---

# Outside Django

The public packages (`llm_kit.agents`, `tools`, `wakes`, `scoped`, `background`, `media`) work in any Python app, and the guides' examples run as they are. In a Django project the Django app sets them up and keeps their state in your database. This page is the same set-up done another way: start-up, where state is kept, several processes, and HTTP routes.

All of it is in `llm_kit.core`, which never imports Django. A name that only the Django app has (`wakes.on_save`, `tools.expose`, `llm_kit.catalogue`...) raises an `ImportError` that says so.

## Install

```
pip install django-llm-kit                       # the core only
pip install "django-llm-kit[litellm]"            # plus the default model backend
```

Django is in the `[django]` extra (and in `[all]`). A Django project already has Django, so nothing changes there.

## Set up

One call at start-up does what the Django app does when it starts. Import the modules that declare your touchpoints, agents, tools and wakes yourself (the Django app finds `touchpoints.py`, `agents.py` and the rest in each app):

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
from llm_kit import agent, agents, touchpoint

cheap = touchpoint("app.cheap", default="openai/gpt-4o-mini", fallbacks=["anthropic/claude-haiku-5-5"])
reply = cheap.model().invoke("Say hello.")

agent("app.helper", description="Answers briefly.", touchpoint="app.cheap", tools=[my_tool], prompt="Be brief.")
result = agents.run("app.helper", "What is 2 + 2?", user=user_id)
print(result.text)
```

`backend=` takes a built-in name (`"litellm"`, `"langchain"`), a dotted path, or the factory function itself: `fn(ref, params, api_keys) -> BaseChatModel`.

Agents take tool objects, names from the tool catalogue, or a selection of it (see [Tools](#tools)). Checkpoints stay in memory: a thread lasts as long as the process. For your own storage, pass an `AgentEnv` whose `graph()` builds with your checkpointer (`llm_kit.core.agents.build(spec, checkpointer)`).

## Tools

The tool catalogue works as the Django app's: tools behind permissions, and each run gets the ones its caller may use. Register hand-written tools, then give agents names or a selection:

```python
import functools
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from llm_kit import tools
from llm_kit.core.threads import Owner

@functools.partial(tools.register, permission="crm.view_lead", category="crm",
                   guidance="- Score a lead with lead_score before suggesting a follow-up.")
@tool
def lead_score(lead_id: int, config: RunnableConfig) -> str:
    """Score a lead."""
    caller = tools.caller_from(config)          # set by the server, never by the model
    return score(lead_id, org=caller.tenant_id)

tools.set_permission_check(lambda user, permission: permission in roles_of(user))

agent("crm.helper", ..., tools=tools.select(categories=["crm"]))      # or tools=["lead_score"]
agents.run("crm.helper", "How warm is lead 7?", user=user_id, tenant=org_id)
llm.bind_tools(tools.for_user(Owner(user=user_id, tenant=org_id)))    # outside an agent
```

The permissions are the Django app's. A named permission is checked with the user's `has_perm`, or with your `set_permission_check` function when the user has no `has_perm` (a user id, for example). Without either, it is refused. The other permissions are:

- `tools.AUTHENTICATED`: any signed-in user.
- `tools.PUBLIC`: anyone, including visitors and runs with no user.
- A function that takes the user.

Tools that aren't bound to a caller (`tools.all_tools()`, for a `ToolNode` built once) check the run's caller on every call. Pass `user=`/`tenant=` (or `caller=`, an `Owner`) to `agents.run()`, or put it in the config with `with_caller(config, owner)`. The catalogue is a `ToolCatalogue`. A framework adds its own tools through `sources`, as the Django app adds tools built from your models.

## Threads

A thread is a conversation's identity and owner; its messages live in the graph's checkpointer under the thread's id.

```python
from llm_kit.core.threads import Owner, Threads

threads = Threads(graphs=registry.get)        # in memory; Threads(MyThreadStore(), ...) for your database
me = Owner(user=user_id, tenant=shop_id)      # visitor=... for anonymous use (REQUIRE_AUTH=False)

thread = threads.create("support", me, title="Refund")
thread = threads.get(thread_id, me)           # NotAllowed unless it's theirs
mine = threads.for_owner(me)
keyed = threads.open("support", key=f"whatsapp:{number}", tenant=shop_id)   # your code's, never a client's
threads.adopt(visitor_id, me)                 # a visitor signed in
```

The rules are the Django app's: with `REQUIRE_AUTH` (the default) only signed-in users, and only their own threads; staff may open threads that have no user; a thread stamped with another tenant is refused. A `ThreadStore` has `create`, `get`, `by_key`, `owned_by`, `update`, `delete` and `adopt`; `llm_kit.runtime.threads.DjangoThreadStore` is a worked example.

## Background runs

Runs that keep going without the request that started them, that their owner can watch or cancel:

```python
from llm_kit import agents, background
from llm_kit.core.background import Background

runs = Background(graphs=registry, threads=threads.store, on_finished=[notify])
background.set_default_background(runs)     # what agents.start, background.*, wakes and media jobs use

run = agents.start("support", "Audit last month's invoices", user=user_id)   # on a new thread

run = runs.start(thread, {"message": "Audit last month's invoices"}, me)   # RunBusy if one is running
run = runs.start(thread, {"message": "And March"}, me, queue=True)         # or wait its turn
async for event in runs.watch(run):            # a snapshot, then live events, then a final status
    ...
async for event in runs.watch(run, after=41):  # every event after seq 41 (a reconnect)
    ...
runs.cancel(run)
run = runs.get_run(run_id, me)                 # NotAllowed unless they may use its thread
```

Runs execute where `RUN_EXECUTOR` says: `"thread"` (here) by default, or `"pkg.module:submit"`, called with the run id, for your task queue; the worker calls `runs.execute(run_id)` with the same stores. Run hooks (`RUN_HOOKS`, `GRAPHS[...]["prepare"]`) run in the process that runs the run. Without `graphs=`, a run's graph is the registered agent of that name.

For several processes, all three parts must be shared:

```python
import redis
from llm_kit.core.background import bus, log

runs = Background(MyRunStore(), graphs=registry, threads=MyThreadStore())
bus.set_bus(bus.RedisBus("redis://localhost:6379/0"))                       # events to every watcher
log.set_log_store(log.RedisLogStore(redis.Redis.from_url("redis://...")))   # events kept for replay
```

A `RunStore` has `create`, `get`, `for_thread` and `update(run_id, status_in=..., **changes)`, which changes a run only if its status is one of `status_in`. It must refuse a second `queued` or `running` run on a thread (`Conflict`), atomically: a unique index does it. The `BackgroundRun` model (a partial unique constraint) and `llm_kit.background.service.DjangoRunStore` show how. An optional `media_runs(job_id)` lets a provider's webhook reach its media job (below).

### Subagents in the background

An agent with `background_subagents` can hand a long task to a subagent and carry on (`delegate(..., background=true)`). The subagent runs as a background run on a thread of its own, for the same caller, with the limits it inherited. When it finishes, its answer is queued on the parent's thread, so the parent agent takes it up in a turn of its own. The background has to know the threads, and the parent's run has to be on a saved one:

```python
runs = Background(threads=threads.store)
set_default_background(runs)

agent("billing.boss", ..., subagents=["billing.researcher"], background_subagents=True)
thread = threads.create("billing.boss", me)
run("billing.boss", "Check every unpaid invoice.", caller=me, thread_id=thread.id)
```

`check_task` and `cancel_task` work as under Django. `Background.subagents` is a `Subagents` from `llm_kit.core.background.subagents`. Override its hooks for threads kept elsewhere: `parent_thread`, `new_thread`, `task` and `state`.

## Streaming to a client

`RunServer` is the server side of the SSE endpoints: the checks, the thread, the run hooks, background runs and the queue. Your framework maps its `Reply` to a response:

```python
from llm_kit.core.streaming import RunServer

server = RunServer(threads, runs)

@app.post("/llm/stream/")                       # FastAPI here; any async framework
async def stream(request: Request):
    reply = await server.stream(await request.body(), owner_of(request))
    return respond(reply)

@app.get("/llm/runs/{run_id}/watch/")
async def watch(run_id: str, request: Request):
    after = request.query_params.get("after") or request.headers.get("last-event-id")
    return respond(await server.watch(run_id, owner_of(request), after))

def respond(reply):
    if reply.events is None:
        return JSONResponse(reply.body, status_code=reply.status)
    return StreamingResponse(reply.sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
```

`server.stream(body, owner, thread_id=None)` takes the same body as the Django endpoints (`message`, `input`, `resume`, `model`, `config`, and `background`/`queue`), and `server.cancel(run_id, owner)` stops a background run. The events are those in the [streaming guide](streaming.md).

## Wakes

Agents that start work on their own: *when this happens, give this agent this task*. Declare wakes as in the [wakes guide](wakes.md); a `Wakes` engine fires them as background runs:

```python
from llm_kit import wakes

wakes.wake("billing.morning", agent="billing.clerk", when=wakes.cron("0 9 * * mon-fri"),
           task="Chase invoices overdue by more than a week.", act_as=bot_user_id, limit="1/h")
wakes.wake("billing.review", agent="billing.manager", when=wakes.after(wake="billing.morning"),
           task="Review what the clerk did: {data[summary]}", budget=2)

wakes.set_default_wakes(wakes.Wakes(background=runs, threads=threads, on_paused=[alert]))

wakes.tick()                           # every minute (cron, a scheduler, a loop): schedules and polls
wakes.fire("billing.inbox", {"text": text}, key=message_id)   # from a queue consumer, a webhook route
```

Everything the Django app does applies: keys that drop repeats, standing threads per wake and user, `busy="queue"` / `"skip"`, never starting over an unanswered question, `for_each` fan-out, `limit`, a daily `budget` (from recorded spend: calls of woken runs are tagged with the wake), `WAKE_MAX_DEPTH`, and pausing after `WAKE_PAUSE_AFTER` failures in a row (`wakes.resume(name)` switches it back on). `act_as` is a user id here (the Django app looks up a username). Naive datetimes and `cron()` without `tz=` are UTC unless you call `wakes.set_default_timezone(...)`.

Events and state are kept in memory. For several processes (or tickers), give `Wakes` a shared `WakeStore`: an event log whose non-empty `key` is unique per wake, and a state per wake whose `update_state(name, expect={...}, ...)` changes it only if the `expect` fields still hold. That compare-and-set is how two tickers never fire the same slot. The `WakeLog` and `WakeState` models and `llm_kit.wakes.fire.DjangoWakeStore` show how.

Model, signal and webhook sources (`on_save`, `on_delete`, `on_signal`, `on_webhook`) are the Django app's; elsewhere, call `wakes.fire` from your own hooks or write a `Source`.

## Settings, keys and budgets your users manage

Tenants and users can save a model choice and parameters for a touchpoint (`settable=`), settings of your own, provider keys they bring, and spending limits. It works as in the [Django app](settings.md). `setup()` installs a `Scoped` service that keeps all of these in memory. Calls made for a caller (`tp.model(caller=owner)`, or inside a run for that owner) use what was saved for them:

```python
from llm_kit.core.scoped import Param, Settable, Setting
from llm_kit.core.scoped.registry import register
from llm_kit.core.scoped.service import default_scoped
from llm_kit.core.threads import Owner

env = llm_kit.core.setup({
    "ENCRYPTION_KEYS": [os.environ["KEYS_SECRET"]],     # stored keys are Fernet-encrypted ([crypto] extra)
    "BYOK_SCOPES": ["tenant", "user"],
    "SCOPE_PERMISSIONS": {"tenant": lambda user, tenant: is_workspace_admin(user, tenant)},
    "BUDGET_PERIODS": ["day", "month"],
    "BUDGET_EDITORS": {"user": ["user"], "tenant": ["platform"]},
})
scoped = default_scoped()
me = Owner(user=user_id, tenant=workspace_id)

scoped.save(me, "user", "param.temperature", 0.2, touchpoint="support.chat")
register(Setting("app.tone", type="choice", choices=["friendly", "formal"], default="friendly"))
tone = scoped.value("app.tone", me)                     # user's, else tenant's, else platform's, else default
scoped.add_key(me, "user", "openai", secret, verify=True)
scoped.set_budget(me, "user", "day", "5")
support.model(caller=me).invoke(messages)              # their model, temperature, key and budget
```

The rules are the Django app's:

- Who may edit each scope: users edit their own values, and tenants follow `SCOPE_PERMISSIONS`. The platform scope belongs to owners with `staff=True`, unless `SCOPE_PERMISSIONS["platform"]` says otherwise. A platform admin acts on another tenant or user with `scoped.target(admin, "tenant", id)`.
- Saved values are validated against their declaration. Model choices stay inside the touchpoint's bounds and the catalogue.
- The key policies are the same: `KEY_POLICY` and `Settable(keys=)`.
- Budgets apply per tenant, per member and per user.

Platform keys you add with `scoped.add_platform_key(provider, key)` come after `CREDENTIALS`.

The `Scoped` methods are what an API route would call:

- `list_keys`, `add_key`, `test_key`, `remove_key`
- `list_budgets`, `set_budget`, `remove_budget`, `member_overrides`
- `can_edit`, `value`, `save`, `clear`

To keep data in your database, pass `setup(scoped=Scoped(values=..., budgets=..., keys=...))`. Each argument implements one of the `ValuesStore`, `BudgetStore` and `KeyStore` protocols from `llm_kit.core.scoped.store`. The Django stores in `llm_kit.scoped.service` show how. A subclass can change the hooks:

- `is_platform_admin`
- `updated_by`
- `now`
- the `*_changed` methods, which drop caches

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

### Media in the background

A video takes minutes, longer than a request should wait. `tp.start_video(...)` (or `tp.start(kind, ...)`) starts a media job on the default `Background` and returns its run at once. Watch the run like any other background run: `progress` events, then a `media` event, then its status. Cancel it with `runs.cancel(run)`, which cancels the provider's job too when it can. When it is done, the media are saved to the default storage (under `MEDIA_PATH/jobs/<run id>/`), and `run.result` has their names, plus URLs when the storage gives them:

```python
job = video.start_video("A cat surfing at dawn", owner=me, seconds=8)
...
runs.get_run(job.run_id, me).result["media"][0]["name"]
```

The job acts for `owner`: their keys, saved settings and budgets. A refusal comes before anything is saved. Who may watch or cancel a job follows the thread rules, applied to whoever started it.

A provider's webhook makes the job check at once, instead of waiting for its next check. Turn webhooks on with `MEDIA_WEBHOOKS` (see [Settings](../reference/settings.md)). Your route then answers with the status `receive` returns:

```python
from llm_kit.core.media import webhooks

@app.post("/llm/media/webhooks/{provider}/")
async def media_webhook(provider: str, request: Request):
    hook = SimpleNamespace(headers=request.headers, body=await request.body())
    return Response(status_code=webhooks.receive(provider, hook))
```

`receive` checks the signature (Standard Webhooks, HMAC, fal's keys or your own function) and finds the running job. With several processes, it needs a `RunStore` with `media_runs`.

## What needs Django

These use the database, the cache or Django's request handling. Another framework would need its own versions:

- `DjangoSaver` (checkpoints in your database), and the ready-made endpoints (SSE views, DRF, Channels, the media webhook route)
- The `media_job_finished` signal (`on_finished` sees media runs too: `run.kind == "media"`)
- Wakes from model saves, signals and webhook routes (`on_save`, `on_delete`, `on_signal`, `on_webhook`), and the admin's wake controls
- Tools built from your models, and agent overrides made in the admin
- The ready-made settings, keys and budgets endpoints and template tags (`llm/api/settings/`, `{% llm_kit_settings %}`)
- Monitoring queries, alerts and the admin

The interfaces they plug into are in the core: `AgentEnv` (tools, checkpoints, background work), `ResolutionEnv` (keys, catalogue, overrides, rate limits), and the catalogue, tool catalogue, thread, run, wake, scoped-values, budget and key stores. The Django app is one implementation of each.
