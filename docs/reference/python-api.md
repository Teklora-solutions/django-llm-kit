---
description: The public Python entry points of django-llm-kit, by module.
---

# Python API

The names below are the supported public API. Anything else, in particular `llm_kit.core.*` internals not listed here, may change between minor versions before 1.0.

## `llm_kit`

| Name | What it is |
|---|---|
| `touchpoint(name, *, default, fallbacks=(), params=None, choice=None, requires=None, description="", backend=None, capture=None, retry=None, adapt_input=None, model_params=None, media_backend=None, fallback_on_refusal=False)` | declare a [touchpoint](../guides/touchpoints.md); returns a `Touchpoint`. `adapt_input(input, ref, info)` gives [each model input it can read](../guides/touchpoints.md#input-for-each-model). `model_params` gives [each model its own params](../guides/media.md#settings-for-each-model); `media_backend` and `fallback_on_refusal` are for [media](../guides/media.md) |
| `RetryPolicy(attempts=0, max_wait=0.0)`, `RetryPolicy.BATCH`, `.INTERACTIVE`, `.NEVER` | how long a call waits out a [short rate limit](../guides/touchpoints.md#rate-limits-and-fallbacks) before falling back |
| `AllModelsFailed` | raised when every model of a touchpoint failed; `errors` is `[(model, exception), …]` |
| `embed(inputs, **params)`, `aembed(...)` | one vector per input, lists [split into the model's batch size](../guides/touchpoints.md#one-vector-per-input); `EmbeddingCountMismatch` (`llm_kit.core.touchpoints.embeddings`) when a model returns a different number |
| `get_touchpoint(name)` | a declared touchpoint |
| `ServerChoice(on_requested="ignore")`, `ClientChoice(allow=("*",), requires={}, max_price_input=None, max_price_output=None, on_disallowed="reject", use_fallbacks=True)` | model choice policies |
| `agent(name, *, description, touchpoint, prompt, tools, subagents, output, max_steps, fork, defer_tools, essential, history, tool_result_chars)` | declare an [agent](../guides/agents.md); `@agent.code(name, …)` for Python agents |
| `get_graph(name=None)` | the compiled graph or agent, cached per process |
| `DjangoSaver(using="default")` | the ORM [checkpointer](../guides/checkpointer.md) |

### `Touchpoint`

| Method | Returns |
|---|---|
| `model(requested=None, *, config=None, retry=None, fallbacks=True, adapt_input=None, **params)` | a LangChain chat model with fallbacks and retry waits; `params` override the touchpoint's for this call; `fallbacks=False` uses only the resolved model; `adapt_input=False` turns the touchpoint's adapter off. The model your factory built is the result's `.bound` (it is never changed) |
| `complete(prompt, *, schema=None, requested=None, config=None, retry=None, fallbacks=True, **params)` | one-shot reply; a validated `schema` instance when given (native structured output, or JSON parsed from the reply) |
| `resolve(requested=None, *, config=None)` | the resolution: chosen model, fallbacks, who chose and why. Raises `ModelNotAllowed` or `TouchpointDisabled` |
| `image(prompt, *, n=None, size=None, quality=None, style=None, fetch=True, **params)`, `aimage(...)`, `edit_image(prompt, images, *, mask=None, n=None, size=None, quality=None, fetch=True, **params)`, `aedit_image(...)` | [images](../guides/media.md#images) as a `MediaResult`; also take `requested`, `config`, `retry`, `fallbacks` and `caller` |
| `speak(text, *, voice=None, format=None, speed=None, instructions=None, **params)`, `aspeak(...)`, `transcribe(audio, *, language=None, prompt=None, format=None, timestamps=None, temperature=None, **params)`, `atranscribe(...)` | [speech](../guides/media.md#speech) and [transcripts](../guides/media.md#transcription) as a `MediaResult` |
| `ocr(document, *, pages=None, **params)`, `aocr(...)` | the [text of a document](../guides/media.md#documents-ocr) as a `MediaResult` (`text`, `pages`) |
| `video(prompt, *, image=None, seconds=None, size=None, resolution=None, wait=None, **params)`, `avideo(...)` | a [video](../guides/media.md#video), waiting for it |
| `start_video(prompt, *, image=None, seconds=None, size=None, resolution=None, owner=None, user=None, tenant=None, requested=None, wait=None, **params)`, `start(kind, *, owner=None, user=None, tenant=None, requested=None, wait=None, params=None, **request)`, `astart_video(...)`, `astart(...)` | a [background media job](../guides/media.md#background-jobs): returns its `BackgroundRun` (`kind="media"`) at once |
| `generate(kind, *, requested=None, config=None, retry=None, fallbacks=True, caller=None, wait=None, params=None, **request)`, `agenerate(...)` | [media](../guides/media.md) of `kind` (`"image"`, `"video"`, `"speech"`, a kind you registered...); returns a `MediaResult` |

## `llm_kit.media`

`Media` (`Media.of(value)`, `read()`, `chunks()`, `save(storage=None, name=None)`, `to_json()`), `MediaResult`, `MediaKind`, `register_kind(kind)`, `get_kind(name)`, `all_kinds()`, `JobState` (`PENDING`, `RUNNING`, `DONE`, `FAILED`), `LiteLLMMedia`, `is_refusal(error)`, and the errors `ContentRefused`, `MediaJobFailed`, `MediaJobTimeout`, `NoMediaReturned`, `MediaTooLarge`, `UnsafeURL`. `llm_kit.media.signals.media_job_finished` (`run`, `status`, `result`, `error`): sent once when a [background media job](../guides/media.md#background-jobs) ends. `llm_kit.media.webhooks.receive` is the [webhook](../guides/media.md#webhooks) view; `llm_kit.core.media.webhooks.receive(provider, request)` does the same for any framework and returns the HTTP status. See [Generated media](../guides/media.md).

## `llm_kit.agents`

`run(name, task, *, user=None, tenant=None, thread_id=None, thread=None, join=True, retry=None, budget=None, **config) -> AgentResult`, `arun(...)`, `stream(...)` (async iterator of events). Inside a running agent, `run`/`arun` [join its request](../guides/agents.md#running-agents) unless `join=False`. `AgentResult` has `text`, `output`, `steps`, `stopped` and token counts. `time_left(config=None)`: seconds until the request's deadline, for tools ([time limits](../guides/agents.md#time-limits)); `None` outside an agent run.

`agent(..., background_subagents=True | [names])`: subagents it may [start in the background](../guides/agents.md#in-the-background). `agent(..., wakes=[wakes.Wake(...)])`: when it [starts work on its own](../guides/wakes.md#declaring-a-wake). `start(name, task, *, user=None, tenant=None, thread=None, model=None, queue=None, context=None, behind_interrupt=False) -> BackgroundRun`, `astart(...)`, `watch(run, after=None)`: run an agent [in the background](../guides/streaming.md#background-runs).

## `llm_kit.background`

`start(thread, payload, owner=None, *, user=None, tenant=None, queue=None, behind_interrupt=False) -> BackgroundRun` (`behind_interrupt`: with `queue`, also wait while the thread is stopped at an interrupt), `astart(...)`, `advance(thread)` (start the next waiting run), `waiting_runs(thread)`, `watch(run, after=None)` (async iterator: a `snapshot` then live events, or with `after=n` the events after `seq` `n`; then a final `status`), `cancel(run)`, `get_run(run_id, who)` (raises `BackgroundRun.DoesNotExist` or `access.NotAllowed`), `runs_for(who)`, `refresh(run)`, `active_run(thread)` (the thread's queued or running run, or `None`), `publish(target, event)` / `apublish(...)` and `run_id_of(target)` ([your own events](../guides/streaming.md#background-runs) to watchers), `execute(run_id)` (for your own executor), `RunBusy`, and the signal `run_finished` (`run`, `status`, `result`, `error`; [sent once](../guides/streaming.md#when-a-run-finishes)). See [Background runs](../guides/streaming.md#background-runs).

## `llm_kit.wakes`

`wake(name, *, when, task, agent=None, graph=None, thread="standing", busy="queue", act_as=None, tenant=None, for_each=None, model=None, context=None, budget=None, limit=None, enabled=True)`, `fire(name, data=None, *, key="", at=None, depth=0) -> WakeLog | None`, `afire(...)`; the sources `every(interval, start=None, catch_up="latest")`, `cron(expression, tz=None, catch_up="latest")`, `at(datetime)`, `on_save(Model, ...)`, `on_delete(Model, ...)`, `on_signal(signal, ...)`, `on_webhook(slug, data=None)`, `after(name, status=...)` / `after(wake=...)`; `Wake(when, task, name=None, **options)` (for `agent(..., wakes=[...])`), `Source` (subclass it: `connect(fire)`, `disconnect()`), `PollSource` (subclass it: `every`, `poll(since)`); `tick(now=None)` (one ticker run), `pause(name, reason=...)`, `resume(name)`, `spent_today(name)`, `get_wake(name)`, `all_wakes()`, `remove(name)`, `WakeEvent`, `WakeSpec`, `UnknownWake`, and the signal `wake_paused` (`wake`, `state`, `reason`). `llm_kit.wakes.webhooks.receive` is the webhook view. See [Waking agents](../guides/wakes.md).

## `llm_kit.core.hooks`

`RunSetup` (`graph`, `input`, `config`, `payload`, `owner`, `thread`, `background`, `context`; `set_state()`, `set_configurable()`, `add_callback()`, `enter()`), `RunRefused`, `HookFailed`, `prepare(...)`, `context_of(config)`. See [Run hooks](../guides/graphs.md#run-hooks).

## `llm_kit.ratelimits`

`limits_for(model)`, `limiter()`, `usage()`, `configured()`, `Limits`, `RateLimited`. See [Your account's rate limits](../guides/touchpoints.md#your-accounts-rate-limits).

## `llm_kit.tools`

`expose(model, **options)`, `register(tool, *, permission=…, category=…, timeout=None)`, `select(*, names, categories, kinds)`, `for_user(user, tenant=…)`, `for_config(config)`, `all_tools()`, `guidance(tools)`, `pending_for(user)`, `approve(proposal, by)`, `reject(proposal, by, reason="")`, `PUBLIC`, `Caller`. See [Model tools](../guides/tools.md).

## `llm_kit.catalogue`

`get(ref)`, `search(requires=…, max_price_input=…, usable_only=…)`, `has_credentials(provider)`, `is_stale()`. See [Catalogue](../guides/catalogue.md).

## `llm_kit.observability`

`context(*, user=None, tenant=None, tags=None)`, `flush(timeout=10.0)`, `classify_error(exc)`, `is_retryable(exc)`. See [Observability](../guides/observability.md).

## `llm_kit.monitoring`

`summary`, `timeseries`, `breakdown`, `errors`, `top`, `provider_health`, `readiness` (configured providers' credentials, no secrets). See [Monitoring](../guides/monitoring.md).

## `llm_kit.runtime`

| Name | What it is |
|---|---|
| `threads.open_thread(graph, *, key, user=None, tenant=None, title="")`, `threads.aopen_thread(...)` | get or create a [keyed thread](../guides/access.md#threads-your-code-keys) |
| `access.adopt_session_threads(request, user=None)` | move a visitor's threads to a user |
| `graphs.get_checkpointer()` | the configured checkpointer |

## Models

`llm_kit.models`: `Thread`, `BackgroundRun`, `RateLimit`, `LLMCall`, `LLMRun`, `ToolCall`, `ToolProposal`, `TouchpointOverride`, `WakeLog`, `WakeState`, `AgentOverride`, `ProviderKey`, `AlertRule`, `AlertEvent`, the `Catalogue*` tables and the `Checkpoint*` tables. All are registered in the admin.
