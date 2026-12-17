---
description: The public Python entry points of django-llm-kit, by module.
---

# Python API

The names below are the supported public API. They work in any Python app unless marked **(Django)**: those need the Django app (`"llm_kit"` in `INSTALLED_APPS`), and importing one elsewhere raises an `ImportError` that says so. In a Django project the same names keep their state in your database. Outside Django, call `llm_kit.core.setup()` first (see [Outside Django](../guides/without-django.md)).

Anything else, in particular `llm_kit.core.*` internals not listed here, may change between minor versions before 1.0.

## `llm_kit`

| Name | What it is |
|---|---|
| `touchpoint(name, *, default, fallbacks=(), params=None, choice=None, requires=None, description="", backend=None, capture=None, retry=None, adapt_input=None, model_params=None, media_backend=None, fallback_on_refusal=False, prompt_caching=None)` | declare a [touchpoint](../guides/touchpoints.md); returns a `Touchpoint`. `adapt_input(input, ref, info)` gives [each model input it can read](../guides/touchpoints.md#input-for-each-model). `model_params` gives [each model its own params](../guides/media.md#settings-for-each-model); `media_backend` and `fallback_on_refusal` are for [media](../guides/media.md); `prompt_caching="force"` marks automatic providers too ([caching](../guides/touchpoints.md#prompt-caching)) |
| `RetryPolicy(attempts=0, max_wait=0.0)`, `RetryPolicy.BATCH`, `.INTERACTIVE`, `.NEVER` | how long a call waits out a [short rate limit](../guides/touchpoints.md#rate-limits-and-fallbacks) before falling back |
| `AllModelsFailed` | raised when every model of a touchpoint failed; `errors` is `[(model, exception), …]` |
| `EmptyResponse` | raised when a model returns a response with no generations and there is no other model to fall back to; retried per `RetryPolicy` first |
| `get_touchpoint(name)` | a declared touchpoint |
| `ServerChoice(on_requested="ignore")`, `ClientChoice(allow=("*",), requires={}, max_price_input=None, max_price_output=None, on_disallowed="reject", use_fallbacks=True)` | model choice policies |
| `agent(name, *, description, touchpoint, prompt, tools, subagents, output, max_steps, fork, defer_tools, essential, history, tool_result_chars)` | declare an [agent](../guides/agents.md); `@agent.code(name, …)` for Python agents |
| `get_graph(name=None)` | **(Django)** the compiled graph or agent, cached per process |
| `DjangoSaver(using="default")` | **(Django)** the ORM [checkpointer](../guides/checkpointer.md) |

### `Touchpoint`

| Method | Returns |
|---|---|
| `model(requested=None, *, config=None, retry=None, fallbacks=True, adapt_input=None, **params)` | a LangChain chat model with fallbacks and retry waits; `params` override the touchpoint's for this call; `fallbacks=False` uses only the resolved model; `adapt_input=False` turns the touchpoint's adapter off. The model your factory built is the result's `.bound` (it is never changed) |
| `complete(prompt, *, schema=None, requested=None, config=None, retry=None, fallbacks=True, **params)` | one-shot reply; a validated `schema` instance when given (native structured output, or JSON parsed from the reply) |
| `embed(inputs, **params)`, `aembed(...)` | one vector per input, lists [split into the model's batch size](../guides/touchpoints.md#one-vector-per-input); `EmbeddingCountMismatch` (`llm_kit.core.touchpoints.embeddings`) when a model returns a different number |
| `resolve(requested=None, *, config=None)` | the resolution: chosen model, fallbacks, who chose and why. Raises `ModelNotAllowed` or `TouchpointDisabled` |
| `image(prompt, *, n=None, size=None, quality=None, style=None, fetch=True, **params)`, `aimage(...)`, `edit_image(prompt, images, *, mask=None, n=None, size=None, quality=None, fetch=True, **params)`, `aedit_image(...)` | [images](../guides/media.md#images) as a `MediaResult`; also take `requested`, `config`, `retry`, `fallbacks` and `caller` |
| `speak(text, *, voice=None, format=None, speed=None, instructions=None, **params)`, `aspeak(...)`, `transcribe(audio, *, language=None, prompt=None, format=None, timestamps=None, temperature=None, **params)`, `atranscribe(...)` | [speech](../guides/media.md#speech) and [transcripts](../guides/media.md#transcription) as a `MediaResult` |
| `ocr(document, *, pages=None, **params)`, `aocr(...)` | the [text of a document](../guides/media.md#documents-ocr) as a `MediaResult` (`text`, `pages`) |
| `video(prompt, *, image=None, seconds=None, size=None, resolution=None, wait=None, **params)`, `avideo(...)` | a [video](../guides/media.md#video), waiting for it |
| `start_video(prompt, *, image=None, seconds=None, size=None, resolution=None, owner=None, user=None, tenant=None, requested=None, wait=None, **params)`, `start(kind, *, owner=None, user=None, tenant=None, requested=None, wait=None, params=None, **request)`, `astart_video(...)`, `astart(...)` | a [background media job](../guides/media.md#background-jobs): returns its run (`kind="media"`) at once |
| `generate(kind, *, requested=None, config=None, retry=None, fallbacks=True, caller=None, wait=None, params=None, **request)`, `agenerate(...)` | [media](../guides/media.md) of `kind` (`"image"`, `"video"`, `"speech"`, a kind you registered...); returns a `MediaResult` |

## `llm_kit.media`

`Media` (`Media.of(value)`, `read()`, `chunks()`, `save(storage=None, name=None)`, `to_json()`), `MediaResult`, `MediaKind`, `register_kind(kind)`, `get_kind(name)`, `all_kinds()`, `JobState` (`PENDING`, `RUNNING`, `DONE`, `FAILED`), `LiteLLMMedia`, `is_refusal(error)`, and the errors `ContentRefused`, `MediaJobFailed`, `MediaJobTimeout`, `NoMediaReturned`, `MediaTooLarge`, `UnsafeURL`. **(Django)** `llm_kit.media.signals.media_job_finished` (`run`, `status`, `result`, `error`): sent once when a [background media job](../guides/media.md#background-jobs) ends (elsewhere, `Background(on_finished=[...])` sees media runs too). **(Django)** `llm_kit.media.webhooks.receive` is the [webhook](../guides/media.md#webhooks) view; elsewhere, `llm_kit.core.media.webhooks.receive(provider, request)` returns the HTTP status for your own route. See [Generated media](../guides/media.md).

## `llm_kit.agents`

`run(name, task, *, user=None, tenant=None, thread_id=None, thread=None, retry=None, budget=None, context=None) -> AgentResult`, `arun(...)`. `user` is a user object in Django, a user id elsewhere (or pass `caller=`, an `Owner`, and `config=`); `thread` supplies the user and tenant when not given; [run hooks](../guides/graphs.md#run-hooks) run first. **(Django)** also `join=True` and `**config`, and `stream(...)` (async iterator of events) with `stream_sync(...)` for synchronous code; inside a running agent, `run`/`arun` [join its request](../guides/agents.md#running-agents) unless `join=False`. `AgentResult` has `text` (no stop placeholder when a run stops early; see [Running agents](../guides/agents.md#running-agents)), `output`, `steps`, `stopped` and token counts (`input_tokens`, `output_tokens`, `cached_tokens`). `time_left(config=None)`: seconds until the request's deadline, for tools ([time limits](../guides/agents.md#time-limits)); `None` outside an agent run.

`agent(..., background_subagents=True | [names])`: subagents it may [start in the background](../guides/agents.md#in-the-background). `agent(..., wakes=[wakes.Wake(...)])`: when it [starts work on its own](../guides/wakes.md#declaring-a-wake). `start(name, task, *, user=None, tenant=None, thread=None, model=None, queue=None, context=None, behind_interrupt=False)`, `astart(...)`, `watch(run, after=None)` and `watch_sync(run, after=None)` (the same events, for synchronous code): run an agent [in the background](../guides/streaming.md#background-runs); returns the run (a `BackgroundRun` in Django).

## `llm_kit.background`

`start(thread, payload, owner=None, *, user=None, tenant=None, queue=None, behind_interrupt=False) -> BackgroundRun` (`behind_interrupt`: with `queue`, also wait while the thread is stopped at an interrupt), `astart(...)`, `advance(thread)` (start the next waiting run), `waiting_runs(thread)`, `watch(run, after=None)` (async iterator: a `snapshot` then live events, or with `after=n` the events after `seq` `n`; then a final `status`) and `watch_sync(run, after=None)` (the same, for synchronous code), `cancel(run)`, `get_run(run_id, who)` (raises `NotAllowed`, and `BackgroundRun.DoesNotExist` in Django or `RunNotFound` elsewhere), **(Django)** `runs_for(who)`, `refresh(run)`, `active_run(thread)` (the thread's queued or running run, or `None`), `publish(target, event)` / `apublish(...)` and `run_id_of(target)` ([your own events](../guides/streaming.md#background-runs) to watchers), `execute(run_id)` (for your own executor), `RunBusy`, and **(Django)** the signal `run_finished` (`run`, `status`, `result`, `error`; [sent once](../guides/streaming.md#when-a-run-finishes)); elsewhere, `Background(on_finished=[...])`. Outside Django also `Background`, `set_default_background(background)` and `default_background()`. See [Background runs](../guides/streaming.md#background-runs).

## `llm_kit.wakes`

`wake(name, *, when, task, agent=None, graph=None, thread="standing", busy="queue", act_as=None, tenant=None, for_each=None, model=None, context=None, budget=None, limit=None, enabled=True)`, `fire(name, data=None, *, key="", at=None, depth=0) -> WakeLog | None`, `afire(...)`; the sources `every(interval, start=None, catch_up="latest")`, `cron(expression, tz=None, catch_up="latest")`, `at(datetime)`, **(Django)** `on_save(Model, ...)`, **(Django)** `on_delete(Model, ...)`, **(Django)** `on_signal(signal, ...)`, **(Django)** `on_webhook(slug, data=None)`, `after(name, status=...)` / `after(wake=...)`; `Wake(when, task, name=None, **options)` (for `agent(..., wakes=[...])`), `Source` (subclass it: `connect(fire)`, `disconnect()`), `PollSource` (subclass it: `every`, `poll(since)`); `tick(now=None)` (one ticker run), `pause(name, reason=...)`, `resume(name)`, `spent_today(name)`, `get_wake(name)`, `all_wakes()`, `remove(name)`, `WakeEvent`, `WakeSpec`, `UnknownWake`, and **(Django)** the signal `wake_paused` (`wake`, `state`, `reason`). **(Django)** `llm_kit.wakes.webhooks.receive` is the webhook view. Outside Django also `Wakes`, `set_default_wakes(engine)` and `set_default_timezone(tz)`; call `tick()` every minute yourself. See [Waking agents](../guides/wakes.md).

## `llm_kit.scoped`

`Setting(key, type=..., ...)`, `register(setting)`, `unregister(key)`, `definition(key, touchpoint="")`, `definitions(touchpoint=None, scope=None)`, `value(key, who=None, *, touchpoint="", default=None)` (the user's, else the tenant's, else the platform's), `save(who, scope, key, new_value, *, touchpoint="")`, `clear(who, scope, key, *, touchpoint="")`, `can_edit(who, scope)`, `scope_ids(who)`, `NotPermitted`, `UnknownSetting`, and `Settable`, `Param`, `KeyPolicy`, `SCOPES`. Keys and budgets: `llm_kit.core.scoped.service.default_scoped()` (below). See [Settings your users manage](../guides/settings.md).

## `llm_kit.core.hooks`

`RunSetup` (`graph`, `input`, `config`, `payload`, `owner`, `thread`, `background`, `context`; `set_state()`, `set_configurable()`, `add_callback()`, `enter()`), `RunRefused`, `HookFailed`, `prepare(...)`, `context_of(config)`. See [Run hooks](../guides/graphs.md#run-hooks).

## `llm_kit.ratelimits`

**(Django)** `limits_for(model)`, `limiter()`, `usage()`, `configured()`, `Limits`, `RateLimited`. See [Your account's rate limits](../guides/touchpoints.md#your-accounts-rate-limits).

## `llm_kit.tools`

`register(tool, *, permission=…, category=…, guidance="", timeout=None)`, `select(*, names, categories, kinds)`, `for_user(user, tenant=…)`, `for_config(config)`, `all_tools()`, `entries_for(user, tenant=…)`, `guidance(tools)`, `caller_for(user, tenant=…)`, `caller_from(config)`, `AUTHENTICATED`, `PUBLIC`, `Caller`; outside Django also `set_permission_check(fn)` (how a named permission is checked for a user without `has_perm`). **(Django)** tools from your models: `expose(model, **options)` and `AgentAccess`; approvals: `pending_for(user)`, `approve(proposal, by)`, `reject(proposal, by, reason="")`. See [Tools](../guides/tools.md).

## `llm_kit.catalogue`

**(Django)** The catalogue in your database: `get(ref)`, `search(requires=…, max_price_input=…, usable_only=…)`, `has_credentials(provider)`, `is_stale()`. Elsewhere, `env = llm_kit.core.setup()` gives `env.lookup(ref)`, `env.refs()`, `env.prices(ref)` and `env.sync_catalogue()`. See [Catalogue](../guides/catalogue.md).

## `llm_kit.observability`

`context(*, user=None, tenant=None, tags=None)`, `flush(timeout=10.0)`, `classify_error(exc)`, `is_retryable(exc)`. See [Observability](../guides/observability.md).

## `llm_kit.monitoring`

**(Django)** `summary`, `timeseries`, `breakdown`, `errors`, `top`, `provider_health`, `readiness` (configured providers' credentials, no secrets). See [Monitoring](../guides/monitoring.md).

## `llm_kit.runtime`

**(Django)** Outside Django, threads are `llm_kit.core.threads.Threads` (below).

| Name | What it is |
|---|---|
| `threads.open_thread(graph, *, key, user=None, tenant=None, title="")`, `threads.aopen_thread(...)` | get or create a [keyed thread](../guides/access.md#threads-your-code-keys) |
| `access.adopt_session_threads(request, user=None)` | move a visitor's threads to a user |
| `graphs.get_checkpointer()` | the configured checkpointer |

## `llm_kit.core`: set-up and stores

What the Django app sets up in a Django project: start-up, the engines behind the names above, and the store interfaces for keeping their state in your own database. See [Outside Django](../guides/without-django.md).

| Module | Names |
|---|---|
| `llm_kit.core` | `setup(settings=None, *, catalogue=None, overrides=None, rate_limit_store=None, breaker_store=None, sinks=None, observers=None, spend_seed=None, spend_counter=None, scoped=None) -> LocalEnv`; `llm_kit.core.local.LocalEnv` (`lookup`, `refs`, `prices`, `api_keys`, `sync_catalogue`, `for_caller`) |
| `llm_kit.core.agents` | `agent(...)`, `run(name, task, *, config=None, thread_id=None, caller=None)`, `arun(...)`, `AgentEnv` (override `named_tools`, `permitted`, `graph`, `start_detached`, ...), `set_default_env(env)` |
| `llm_kit.core.tools` | `register(tool, *, permission, category="custom", guidance="", timeout=None)`, `select(*, names, categories, kinds)`, `for_user(user, tenant=…)`, `for_config(config)`, `all_tools()`, `entries_for(user)`, `catalogue()`, `guidance(tools)`, `Caller`, `caller_for`, `caller_from(config)`, `AUTHENTICATED`, `PUBLIC`, `set_permission_check(fn)`, `ToolCatalogue(sources=)`, `ToolEntry`, `ToolSelection`, `set_default_catalogue` |
| `llm_kit.core.threads` | `Threads(store=None, graphs=None)` (`create`, `open`, `get`, `for_owner`, `adopt`, `touch`, `delete`), `Owner(user=, visitor=, tenant=, staff=)`, `NOBODY`, `NotAllowed`, `ThreadNotFound`; the store: `ThreadStore`, `MemoryThreadStore`, `ThreadRecord`, `KeyTaken` |
| `llm_kit.core.background` | `Background(store=None, *, graphs=None, threads=None, executor=None, on_finished=None)` (`start`, `astart`, `advance`, `start_media`, `notify_media`, `execute`, `cancel`, `get_run`, `watch`, `refresh`, `subagents`), `RunBusy`, `RunNotFound`, `set_default_background`, `default_background`; the store: `RunStore` (optional `media_runs`), `MemoryRunStore`, `RunRecord`, `Conflict`; `bus.RedisBus(url)`, `bus.set_bus`, `log.RedisLogStore(client)`, `log.set_log_store`, `executors.register(name, fn)`, `executors.join(run_id, timeout)`; `subagents.Subagents` |
| `llm_kit.core.streaming` | `RunServer(threads, background)` (`stream`, `watch`, `cancel`) returning a `Reply` (`status`, `body`, `events`, `sse()`), `sse(events)`, `with_keepalive(events, interval)` |
| `llm_kit.core.wakes` | the declarations (`wake`, `Wake`, `every`, `cron`, `at`, `after`, `Source`, `PollSource`), `Wakes(store=None, *, background=None, threads=None, on_paused=None)` (`fire`, `afire`, `tick`, `pause`, `resume`, `last_tick`), `set_default_wakes`, `set_default_timezone`; the store: `WakeStore`, `MemoryWakeStore`, `Duplicate` |
| `llm_kit.core.scoped` | `Settable`, `Param`, `Setting`, `KeyPolicy`, `SCOPES`; `registry.register(setting)`, `registry.definition(key, touchpoint="")`, `registry.definitions(...)`; `service.Scoped(values=None, budgets=None, keys=None)` (`can_edit`, `target`, `value`, `save`, `clear`, `set_budget`, `remove_budget`, `list_budgets`, `member_overrides`, `add_key`, `add_platform_key`, `list_keys`, `test_key`, `remove_key`, `env(base, caller)`), `service.default_scoped`, `service.set_default_scoped`, `NotPermitted`, `UnknownSetting`, `KeyRefused`; the stores: `store.ValuesStore`, `store.BudgetStore`, `store.KeyStore` and their `Memory*` versions; `crypto.encrypt`, `crypto.decrypt`, `crypto.rotate` |
| `llm_kit.core.media` | as `llm_kit.media` above, plus `FileStorage(root)`, `set_default_storage(storage)`; `jobs.pack`, `jobs.unpack`; `webhooks.receive(provider, request, notify=None) -> status`, `webhooks.submit_params`, `webhooks.expected` |
| `llm_kit.core.webhooks` | `verified(request, config)`, `verify_standard`, `verify_hmac`, `config_problem(config)`, `value_at(body, path)` |
| `llm_kit.core.observability` | `setup(sinks=None, *, price_lookup=None, observers=None)`, `flush()`, `build_sinks(names)`, `LogSink` |

## Models

**(Django)** `llm_kit.models`: `Thread`, `BackgroundRun`, `RateLimit`, `LLMCall`, `LLMRun`, `ToolCall`, `ToolProposal`, `TouchpointOverride`, `WakeLog`, `WakeState`, `AgentOverride`, `ProviderKey`, `AlertRule`, `AlertEvent`, the `Catalogue*` tables and the `Checkpoint*` tables. All are registered in the admin.
