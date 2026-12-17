# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [semantic versioning](https://semver.org/) (before 1.0, minor versions may break things; each break is listed).

## [Unreleased]

### Added

- Wakes: agents that start work on their own ([guide](docs/guides/wakes.md)). `wakes.wake(name, agent=, when=, task=)` declares *when this happens, give this agent this task*, and the run starts as a background run.
  - **Sources:**
    - Schedules: `every("15m")`, `cron("0 9 * * mon-fri", tz=)` (needs the new `cron` extra, `croniter`) and `at(datetime)`.
    - Models and signals: `on_save(Model)`, `on_delete(Model)` and `on_signal(signal)`. They fire after the commit and never break the save.
    - `on_webhook(slug)`: signed requests to `POST llm/wakes/<slug>/`, checked as `WAKE_WEBHOOKS` says (Standard Webhooks, HMAC or your own function). Redeliveries are dropped.
    - `after("agent")` / `after(wake=)` chain agents and pass the previous run's answer on.
    - Triggers of your own: `fire(name, data, key=)` / `afire`, a `Source` subclass that pushes events, or a `PollSource` subclass the ticker asks for new items.
  - **The ticker** fires schedules and polls: `manage.py llm_kit_wake [--loop 60]`, the Celery task `llm_kit.wake_tick` or `llm_kit.wakes.tasks.run_wake_tick`. Run it every minute. Any number may run at once and each slot fires once. A new wake never fires a backlog, and `catch_up` (`latest`, `none`, `all`) says what happens to the slots missed while it was down.
  - **How it runs:**
    - In one standing thread per wake and user (the agent keeps its history), a new thread each time, or one per key you choose.
    - When the thread is busy or waiting for a person's answer, the event queues behind it or is skipped. It never starts over an unanswered question.
    - Each wake sets who the run acts as and its tenant. `for_each` starts one run per user or tenant.
  - **Limits:** a daily `budget` in USD per wake and a `limit` of runs per window. Chains of wakes stop at `WAKE_MAX_DEPTH`. After `WAKE_PAUSE_AFTER` failures in a row (events that fail, runs that end in error or lost) a wake is paused: the `wake_paused` signal, a `wake_paused` alert kind, and an issue in `llm_kit_status`.
  - **Records and admin** (migration 0023):
    - `WakeLog` keeps every event: what it started, or why nothing started.
    - `WakeState` keeps each wake's on/off state, next slot, last outcome and failures. In the admin you can fire a wake now, pause or resume it, and override its schedule without a deploy.
    - Runs carry `context["wake"]`, `["wake_event"]` and `["wake_depth"]`. `llm_kit_agents` lists each agent's wakes, and `llm_kit_prune` deletes old events.
  - **Checks:** a wake whose agent or graph doesn't exist stops start-up. `llm_kit.W006` warns when wakes run on the `"thread"` executor, `llm_kit.E004` reports a webhook slug that can't be checked, and `llm_kit.W007` reports a `WAKE_WEBHOOKS` entry no wake uses.
- `agent(..., wakes=[wakes.Wake(when, task, ...)])`: declare an agent's wakes with it. Wakes dropped from the list are removed when it is declared again.
- Monitoring by wake: woken runs tag their calls and runs `{"wake": name}`, and every monitoring query (and the JSON API) takes `wake=` as a filter, `by="wake"` / `group_by="wake"`. The admin dashboard has a *By wake* table.
- `background.start(..., behind_interrupt=True)` and `agents.start(..., behind_interrupt=True)`: with `queue`, a thread stopped at an interrupt counts as busy, so the run waits for the answer.

- Touchpoint prompt caching: `touchpoint(..., prompt_caching=True)` (or `PROMPT_CACHING` in settings) marks the last block of the system/first message with Anthropic-style `cache_control` for candidates whose provider needs explicit marking (Anthropic/Bedrock shapes the catalogue doesn't say can't cache), after any `adapt_input` and per candidate. OpenAI/Gemini, which cache automatically, are left alone. `prompt_caching="force"` (or `PROMPT_CACHING="force"`) marks every candidate, including automatic providers and models the catalogue says can't cache ([guide](docs/guides/touchpoints.md#prompt-caching)). Cache reads/writes were already recorded and priced from the catalogue; now the kit asks for them too.
- Decision models (Decisions APIs / System One) in the catalogue, as `kind="decision"` ([guide](docs/guides/catalogue.md)): models.dev is now fetched with `?type=all` (the plain feed omits specialized types), OpenRouter gained an `openrouter-decisions` source (`output_modalities=decisions`, mirroring `openrouter-embeddings`), and LiteLLM's `decisions` and older `evaluation` modes both map to `decision` (Jev, Clef, Liquid D1, Gemini Decision, Microsoft Decision, …). `catalogue.search(kind="decision")` and `requires={"kind": "decision"}` find them; calling one is still your code's job (`litellm.decisions(...)`). The bundled offline snapshot was rebuilt to include the new source.
- `llm_kit.core` installs and runs without Django ([guide](docs/guides/without-django.md)). Touchpoints, agents, media and recording work in a script, a worker or another framework.
  - `observability.setup()` starts recording without the Django app. `build_sinks` moved into `llm_kit.core.observability`.
  - `Media.save()` takes any storage with `save(name, file)`. `FileStorage(root)` saves to a folder, and `set_default_storage()` sets the one used when none is given.
  - `touchpoint(backend=)` takes the factory function itself, as well as a name or dotted path.
  - `llm_kit.core.setup(settings)` does at start-up what the Django app does: the bundled model catalogue (`env.sync_catalogue()` to refresh), overrides, keys from `CREDENTIALS` and environment variables, `RATE_LIMITS`, the circuit breaker, recording with catalogue prices, and touchpoint budgets. Each keeps its state in memory unless given a shared store (`rate_limit_store=`, `breaker_store=`, `catalogue=`, `spend_counter=`, `spend_seed=`).
  - Moved into the core for any framework: the Redis rate-limit store (`llm_kit.core.touchpoints.ratelimit_stores.RedisStore`, which takes a `redis.Redis` client), `RATE_LIMITS` pattern matching, `CREDENTIALS`, `BUDGET_PERIODS`, `CATALOGUE_SOURCES` and catalogue ref lookup. The Django names still import.
  - Threads: `llm_kit.core.threads`. `Threads(store)` creates, opens by key, gets, lists and adopts threads with the Django app's ownership rules (`REQUIRE_AUTH`, visitors, staff, tenants). An `Owner(user=, visitor=, tenant=, staff=)` says who a run acts for. `ThreadStore` is the storage interface, and `MemoryThreadStore` and Django's `DjangoThreadStore` implement it.
  - Background runs: `llm_kit.core.background.Background(store, graphs=, threads=)` starts, queues, runs, cancels and watches runs, marks lost runs and replays events, as `llm_kit.background` does. `RunStore` is the storage interface, implemented by `MemoryRunStore` and the `BackgroundRun` model. The thread executor, the event log and the bus moved here. `RedisBus(url)` and `RedisLogStore(client)` share events between processes. The Django app is `DjangoBackground` on the same engine.
  - Streaming: `llm_kit.core.streaming.RunServer(threads, background)` does what the SSE endpoints do (stream, watch, cancel) and returns a `Reply`: a status with a JSON body, or events with `reply.sse()`. Another framework writes only the route. `sse()` and `with_keepalive()` moved here.
  - Wakes: `llm_kit.core.wakes`. Declarations (`wake`, `Wake`, `every`, `cron`, `at`, `PollSource`, `after`) moved here. `Wakes(store, background=, threads=)` fires wakes and runs the ticker as the Django app does: keys, standing threads, limits, budgets, fan-out, depth and pausing after failures. `WakeStore` is the storage interface, implemented by `MemoryWakeStore` and the `WakeLog`/`WakeState` models. A wake's daily budget comes from spend tracked per wake (`SpendKey(scope="wake")`). Under Django, `DjangoWakes` runs on the same engine and the `llm_kit.wakes` names still import.
  - Settings, keys and budgets your users manage: `llm_kit.core.scoped.service.Scoped` saves and reads scoped values, provider keys tenants and users bring, and their budgets. It applies the same rules as `llm_kit.scoped`: permissions, `target()` for platform admins, validation, key policies, and budgets per tenant, member and user. `setup()` installs one, and calls made for a caller use their saved model, parameters, keys and budgets. `ValuesStore`, `BudgetStore` and `KeyStore` are the storage interfaces. The Memory stores and the `ScopedSetting`, `ScopedBudget` and `ProviderKey` models implement them. Fernet encryption and the settings registry moved into `llm_kit.core.scoped` (`crypto`, `registry`). Platform keys stored with `add_platform_key` come after `CREDENTIALS`. Under Django, `DjangoScoped` runs on the same engine and the `llm_kit.scoped` and `llm_kit.credentials` names still import.
  - Tools: `llm_kit.core.tools`. The catalogue (`register`, `select`, `for_user`, `for_config`, `all_tools`, `guidance`) and `Caller` moved here, with the same per-caller permission checks. A named permission is checked with `has_perm`, or with `set_permission_check(fn)` for users that are ids. Without Django, agents take tool names and selections from the catalogue, and `run()`/`arun()` take `caller=`. A `ToolCatalogue` adds a framework's own tools through `sources`. Under Django, `DjangoToolCatalogue` adds the tools built from your models on the same engine, and the `llm_kit.tools` names still import.
  - Media jobs in the background: `tp.start()` / `start_video()` run on the default `Background` (`Background.start_media`). They have progress events, cancelling at the provider, saving to the default storage and lost-run detection, as under Django. `llm_kit.core.media.jobs` holds the job logic. `llm_kit.core.media.webhooks.receive(provider, request)` handles a provider's webhook for any framework. The webhook checks moved to `llm_kit.core.webhooks` and `llm_kit.core.media.webhooks`, and the old names still import. A `RunStore` may add `media_runs(job_id)` so webhooks reach their job.
  - Subagents in the background: `llm_kit.core.background.subagents.Subagents` (`Background.subagents`) starts them, passes on their limits, answers `check_task`/`cancel_task` and reports their answer to the parent's thread, on any `Background` with a thread store. Under Django, `DjangoSubagents` runs on the same engine.

- Synchronous streaming for sync workers: `agents.stream_sync(...)` (Django app), `agents.watch_sync(run)` and `background.watch_sync(run)` give the same events as `stream`/`watch`, produced on a loop thread, so a Django-Q/RQ/Celery task or sync view needs no event-loop bridging of its own ([#66](https://github.com/Teklora-solutions/django-llm-kit/issues/66)).
- `AgentResult.cached_tokens`: the run's cache-read input tokens, summed over its attempts like the recorded calls' `cache_read_tokens` ([#68](https://github.com/Teklora-solutions/django-llm-kit/issues/68)).
- `LLM_KIT["BACKGROUND_Q_CLUSTER"]`: with `RUN_EXECUTOR="django_q"`, background runs go to this Django-Q2 cluster (`q_options={"cluster": ...}`), so they can have their own queue and `qcluster` worker ([#64](https://github.com/Teklora-solutions/django-llm-kit/issues/64)).

### Changed

- `llm_kit.agents`, `llm_kit.tools`, `llm_kit.wakes`, `llm_kit.scoped` and `llm_kit.background` now import and work in any Python app, on `llm_kit.core`'s engines (set up with `llm_kit.core.setup()`), so the same code runs in Django and elsewhere. In a Django project they are unchanged. Outside Django, `agents.run`/`start` take a user id (or `caller=`), and the names only the Django app has (`wakes.on_save`, `tools.expose`, `background.run_finished`, `import llm_kit.catalogue`...) raise an `ImportError` that says so. The docs now lead with any Python app and label the Django app's parts.
- Django moved to the new `django` extra (also in `all`). A Django project already has Django, so nothing changes there. `asgiref` is now a direct dependency.
- `RECORD_SINKS` defaults to `None`: `["database", "log"]` under the Django app, as before, and `["log"]` without it.
- The Standard Webhooks and HMAC checks moved from `llm_kit.media.webhooks` to `llm_kit.runtime.webhooks`, shared by media jobs and wakes. The old names still import.
- A call made for an `Owner` whose `user` is an id (`Owner(user="u1")`) is now recorded with that user, so their user budgets count it.

### Fixed

- A model response with no generations (for example Gemini with no candidates) is retried per the touchpoint `RetryPolicy` and falls back to the next model instead of crashing with a bare `IndexError`; with one model it raises `llm_kit.EmptyResponse` ([#69](https://github.com/Teklora-solutions/django-llm-kit/issues/69)).
- The bundled `llm_kit` migrations include the `CatalogueModel.kind` help-text change from 0024, so `makemigrations --check` is clean on a fresh project ([#72](https://github.com/Teklora-solutions/django-llm-kit/issues/72)).
- Structured answers tell the model the schema's field names and types when its backend has no native structured output, so the JSON the fallback parses has the right shape ([#61](https://github.com/Teklora-solutions/django-llm-kit/issues/61)).
- A code agent's `ctx.run()`/`ctx.arun()` no longer uses up a hand-off from `AGENT_MAX_DELEGATIONS`: it is chosen in Python, not by the model. The `delegate` tool and background starts still do, and depth, pause, time and budget limits still apply ([#60](https://github.com/Teklora-solutions/django-llm-kit/issues/60)).
- A code agent that returns a Pydantic model now gives a validated instance in `AgentResult.output`, like a model agent's `output=`. The checkpoint keeps JSON plus the class's import path ([#59](https://github.com/Teklora-solutions/django-llm-kit/issues/59)).
- A budget of 500 is listed as `"500"`, not `"5E+2"`.
- `MODEL_BACKEND` may be the factory function itself, not only a dotted path.
- In Django, `llm_kit.tools.caller_for` (and `for_user`, `entries_for`) take an `Owner`, and `llm_kit.tools.set_permission_check` is exported there too.
- `AgentResult.text` no longer carries the harness's `(Stopped: ...)` placeholder when a run stops early: it is what the model said before stopping (empty if it said nothing), and `stopped` says why. The note stays in the thread for the model's next turn; a paused agent's text is still its pause reason ([#67](https://github.com/Teklora-solutions/django-llm-kit/issues/67)).
- `django_app()` recognises the app under a custom AppConfig path in `INSTALLED_APPS` (via the app registry), so `llm_kit.catalogue` and friends work with a config subclass ([#65](https://github.com/Teklora-solutions/django-llm-kit/issues/65)).
- Django 6.0 is verified: CI runs the suite on Django 6.0 (SQLite and the Postgres checkpointer), the supported range is stated in the README, and a deprecated bare `select_related()` no longer trips Django 6's warning ([#63](https://github.com/Teklora-solutions/django-llm-kit/issues/63)).
- A hand-written tool (`tools.register`) no longer drops the run's callback handlers. Before, models the tool called were invisible to the project's own handlers (`run.add_callback(...)`, tracers). Only llm-kit's recorder is left out, so the tool call is still recorded once ([#55](https://github.com/Teklora-solutions/django-llm-kit/issues/55)).

## [0.3.0] - 2026-11-17

### Added

- Generated media through touchpoints (#48): `tp.generate(kind, **request)` / `agenerate` make images, video, speech, transcripts, document text, and kinds you register (`register_kind(MediaKind(...))`). They get the same keys, rate limits, retry waits, fallbacks, records and budgets as chat and embeddings ([guide](docs/guides/media.md)).
  - **Backends:** LiteLLM by default (`MEDIA_BACKEND`), or `touchpoint(..., media_backend=)` with your own `fn(ref, params, api_keys)`.
  - **Long jobs** (video) are submitted, then checked every `MEDIA_POLL_EVERY` seconds for at most `MEDIA_JOB_WAIT`. A job that runs out of time raises `MediaJobTimeout` with its id and is never sent to the next model.
  - **Refusals:** a provider's content-policy refusal raises `ContentRefused` and doesn't try the next model unless the touchpoint has `fallback_on_refusal=True`.
  - **`Media`** takes bytes, paths, URLs, `data:` URIs and files, and streams into Django storage (`save()`, `MEDIA_STORAGE`, `MEDIA_PATH`). Fetching is limited to public http(s) URLs, checked as each connection opens (`MEDIA_FETCH_PRIVATE`), and to `MEDIA_MAX_BYTES`. A string is never read as a file path.
  - **Records and prices:** `LLMCall.units` records what a media call was billed by (images, seconds, characters...) (migration 0021). The cost is what the backend reported, else the units times the catalogue's per-unit prices.
- Images (#48): `tp.image(prompt, n=, size=, quality=, style=)` and `tp.edit_image(prompt, images, mask=)`, with async forms, through LiteLLM's `image_generation` and `image_edit` for every provider it supports. Images returned as URLs are downloaded before the call returns (`fetch=False` keeps the URLs). `revised_prompt`, image tokens and LiteLLM's reported cost are kept.
- Speech and transcription (#48). `tp.speak(text, voice=, format=, speed=, instructions=)` reads text aloud. `tp.transcribe(audio, language=, prompt=, format=, timestamps=)` writes speech down, with `language`, `duration`, `segments` and `words` when the provider gives them. Both have async forms and go through LiteLLM's `speech` and `transcription`. Units are characters and seconds, plus audio tokens for models billed by tokens. WAV clips are measured by the kit when the provider doesn't say.
- Video and background media jobs (#48).
  - **Video:** `tp.video(prompt, image=, seconds=, size=, resolution=)` waits for the video, through LiteLLM's `video_generation`, `video_status` and `video_content` (OpenAI, Google, Runway, fal, Replicate, xAI, MiniMax...).
  - **Background jobs:** `tp.start_video(...)` and `tp.start(kind, ...)` run media as a `BackgroundRun` with `kind="media"` and no thread, on the background executors. They come with watch events (`progress`, `media`, `status`), cancelling (at the provider too), lost-run detection and the `run_finished` signal, plus the new `media_job_finished` signal. Their media are saved to storage, and `run.result` has the names, URLs and the provider's job id. The job's owner may watch, list (`GET llm/api/runs/?kind=media`) and cancel it (migration 0022).
  - **Provider webhooks:** `POST llm/media/webhooks/<provider>/` (`MEDIA_WEBHOOKS`, `MEDIA_WEBHOOK_URL`) wakes a job so it checks the provider at once. Checks: Standard Webhooks (Replicate, OpenAI), HMAC, fal's ED25519, or your own function. Status checks stay on as a safety net, every `MEDIA_WEBHOOK_POLL_EVERY` seconds only while a webhook can actually come (the provider's dashboard has the URL, or the backend sends it). System checks `llm_kit.E003`, `llm_kit.W004` and `llm_kit.W005` report settings that can't work, W005 when the media backend can't send the URL (fal and Replicate through LiteLLM). fal's keys are fetched again when a signature matches none (they may have been rotated), at most every 5 minutes, and a failed fetch doesn't hold up other webhooks.
- OCR (#48): `tp.ocr(document, pages=)` and `aocr` read a PDF or image through LiteLLM's `ocr` (Mistral, Azure Document Intelligence, Cohere...). The text comes back as Markdown, with each page's text, and calls are priced per page (`ocr_cost_per_page`, `annotation_cost_per_page`). The media guide shows how to add a kind of your own (music, say), from its backend to the catalogue entry.
- Checked against the providers' own documentation and LiteLLM's code:
  - **fal public keys:** webhook signatures are checked with keys from `https://rest.fal.ai/.well-known/jwks.json`, fal's published address.
  - **fal starting image:** fal video models get it as a string, as fal requires: a URL as it is, bytes and files as a `data:` URI. fal behind a proxy prefix (`litellm_proxy/fal_ai/...`) is recognised too.
  - **Which providers can send webhooks** is now documented: OpenAI through its dashboard. fal and Replicate need a backend of your own, because LiteLLM's video calls don't send fal's `fal_webhook` query parameter and LiteLLM has no Replicate video.
- `touchpoint(..., model_params={ref or pattern: params})`: parameters for one model only, over `params`, for chat, embeddings and media.
- The catalogue keeps media models' prices by unit (`price_units`: per image, second, character, pixel, resolution...).

- Tool calls have a time limit, so a tool that hangs no longer holds an agent until the request gives up.
  - **The limit:** each call may take `TOOL_TIMEOUT` seconds (90), or per tool `tools.register(..., timeout=)` / `metadata={"llm_kit_timeout": s}`.
  - **Past it:** the call ends as an error result (`status="error"`) that tells the model the tool didn't finish and its result is unknown, and the run goes on. LangChain's callbacks record the call as failed.
  - **How a call ends:** async tools are cancelled. Sync tools run on a pool of `TOOL_THREADS` threads and are abandoned at the limit; their database connections are checked before and after each call. Inside a database transaction a sync tool still runs where it was called.
- The request's deadline leaves time to answer. `AGENT_ANSWER_RESERVE` (25 s) of `AGENT_TIMEOUT` is kept back.
  - **Tool calls:** each one gets at most the time left less the reserve.
  - **Near the end:** the model is offered no tools and is told to answer now with what it has, saying what it couldn't check. Tools can read `agents.time_left(config)`.
- Background runs keep their events, so a watcher can start from any point. Every event has `seq` (1, 2, 3, … with no gaps: the SSE `id:`, `"seq"` over WebSocket), and `watch(run, after=n)`, `?after=n`, a `Last-Event-ID` header or WebSocket `"after"` replay what came after `n`, then go on live. The starter, a late watcher and a reconnecting client miss nothing, and a watcher whose queue overflowed fills the gap from the log. If events asked for are gone, a `snapshot` with `"resync": true` comes first.
  - The log is kept in the Django cache when it is shared, otherwise in memory (`RUN_EVENT_LOG`, `RUN_EVENT_LOG_CACHE`). It is capped at `RUN_EVENT_LOG_SIZE` (2,000) events per run and dropped after `RUN_EVENT_LOG_TTL` (300 s). Tokens are written in batches every 100 ms.
  - The new system check `llm_kit.W003` warns about a worker executor with a log in memory.

- `background.publish(target, event)` / `apublish`: send your own events (named with a dot, like `myapp.outcome`) to a background run's watchers, before its final `status`. `target` is a hook's `RunSetup`, a run's config, a `BackgroundRun` or an id; `background.run_id_of(target)` gives the id. Outside a background run nothing is sent.

- `background.active_run(thread)` is now exported from `llm_kit.background`: the thread's queued or running background run, or `None`.

- `touchpoint(..., adapt_input=fn)` and `model(adapt_input=)`: `fn(input, ref, info)` is called for each model just before it is tried, fallbacks included, so each gets input it can read (audio or a transcript; a file reference only the provider that holds it can open). It works for invoke, ainvoke, stream and astream, after `bind_tools` and `with_structured_output`, and before the rate-limit slot. It may be async. A model it raises for is skipped.

- Per-model rate limits: requests per minute, tokens per minute and requests per day for each model, from `RATE_LIMITS` or `RateLimit` rows (patterns like `gemini/*`; set by people, never synced). Counts are shared across processes in Django's cache: with Redis, one atomic script with a sliding window. A slot is taken before every chat and embedding call. At a limit the call waits up to the retry policy's `max_wait`, then moves to the next fallback, then raises `RateLimited` (classified `rate_limit` or `quota_exhausted`). Tokens are counted after each call, and refused requests take no slot. Calls on brought keys aren't counted. `GET llm/api/monitoring/rate-limits/` shows use against limits (migration 0020).

- Run hooks: `RUN_HOOKS` and `GRAPHS[name]["prepare"]` name functions called before every run, in the process that runs it: SSE, REST, WebSocket, background runs (in the worker, from the saved payload and owner) and `agents.run`/`arun`/`stream`. A hook sets server-only state (merged over the client's input), `configurable` keys and callbacks, and returns context managers entered around the whole run. `RunRefused` refuses a run (403); any other error fails it cleanly before it starts. Server-set `context=` (on `background.start`, `agents.run`/`arun`/`stream`/`start` and `runtime.runs.prepare`) reaches hooks as `run.context` and tools through `context_of(config)`. It is never set from a request, and is saved with background runs (migration 0020).

- Provider readiness: `monitoring.readiness()` and `GET llm/api/monitoring/readiness/` list every provider your touchpoints are configured with (defaults and fallbacks, after overrides), including ones that have never had a call. Each says whether credentials are present, where they come from (`CREDENTIALS`, database, environment, or none needed) and how stored keys did in their last test, without returning secrets. Touchpoints get `ready` and `failover_ready` (#33).

- Background subagents: `agent(..., background_subagents=True | [names])` gives `delegate` a `background` argument. The subagent starts as a `BackgroundRun` linked to the parent (`parent_thread`, `parent_run_id`, recorded under the parent's run) with the request's remaining hand-offs, depth and budget. The parent gets a task id at once. When the task finishes, its answer is queued on the parent's thread as a message, so the parent agent tells the user. `check_task` and `cancel_task` tools follow or stop the thread's tasks (migration 0018).

- `llm_kit.background.run_finished` signal (`run`, `status`, `result`, `error`): sent once per background run when it is done, interrupted, errors, is cancelled (also before it started) or is lost. It comes from whichever process notices: the worker, the canceller, or whoever marks it lost. Hook messages and push notifications to it without keeping watchers open.

- Queued follow-ups: a background run started on a busy thread with `"queue": true` (`background.start(..., queue=True)`, `agents.start(..., queue=True)`, or `RUN_QUEUE`) waits as `waiting` instead of getting 409, and starts when the runs before it finish, in order. Waiting runs are listed in `llm/api/runs/` and in the watch snapshot's `queue`, and can be cancelled. Lost and cancelled runs let the queue move on. An unanswered interrupt holds it, and a `resume` never waits (migration 0017).

- Background runs: start a run detached from the request (`"background": true` on SSE, REST and WebSocket runs; `agents.start()`, `background.start()`), so it keeps going when the client leaves. Anyone who may use the thread can watch it (`GET llm/runs/<id>/watch/`, WebSocket `watch`, `background.watch()`): a snapshot of where it is, then its events live. They can also cancel it from any process. `GET llm/api/runs/` lists them. Runs execute where `RUN_EXECUTOR` says: a thread (default), Celery, Django-Q2 or your own function. Their events cross processes through the Channels layer (`RUN_EVENTS`). New `BackgroundRun` table (migration 0016). A thread runs one at a time: a second run while one is going gets 409.

- Budgets across processes: with Redis or Memcached as Django's cache, priced calls are added to shared counters for the budgets they count towards, so every worker sees all spend at once instead of on the next 30-second read (`SPEND_COUNTER`, default `"auto"`).

- Managing other scopes: platform admins pass `scope_id` to the settings, keys and budgets APIs and template tags to manage any tenant or user, and may change every scope. Tenant managers can set one member's budget (`member=`), which replaces the all-members budget for that member. Membership is checked with the new `TENANT_MEMBERS` hook, which also lists members for pickers.

- `caller=` on `model()`, `complete()`, `acomplete()`, `embed()` and `aembed()`: who a call outside a request or agent run is for. Their saved settings, keys and budgets apply, and the call records their user and tenant. A caller given in `config` is now recorded too (#24).

- Testing provider keys: one tiny call with the key alone, with the result stored on the key (migration 0015). Available as `POST llm/api/keys/<id>/test/`, `verify` when adding a key (a refused key isn't saved), a Test button in the keys template, and an admin action.

- The example project has a `/settings/` page built from the settings templates.
- Settings templates: `{% llm_kit_settings %}`, `{% llm_kit_keys %}` and `{% llm_kit_budgets %}` render settings, brought keys and budgets as forms. They post to new views under `llm/settings/` and can be overridden template by template.

- Budgets per tenant, per member of a tenant, and per user, for any period (`BUDGET_PERIODS`: day, week, month or your own), optionally for one touchpoint and optionally counting only calls on platform keys. `BUDGET_EDITORS` decides who sets them. Checked before every call. `GET/PUT/DELETE llm/api/budgets/` returns spent, remaining and when the period resets. New `ScopedBudget` table (migration 0014). The spend tracker now keeps a total per scope, touchpoint and period.

- Bring your own key: tenants and users store provider keys (`BYOK_SCOPES`, `GET/POST/DELETE llm/api/keys/`). Each touchpoint's `KeyPolicy` (`Settable(keys=)` or `KEY_POLICY`) decides whose keys a call uses: `platform_only`, `own_only` (raises `NoKey` without one), `own_then_platform` (theirs, then yours as the next attempt), or `tenant_chooses`. Calls record `key_owner` (migration 0013).

- Scoped settings: `touchpoint(..., settable=Settable(model=..., params=...))` lets tenants and users save a model choice and parameters, kept within the touchpoint's choice. `llm_kit.scoped.register(Setting(...))` and `scoped.value()` add your own settings. `SCOPE_PERMISSIONS` decides who may change each scope. `GET/PATCH/DELETE llm/api/settings/` describes and saves them for UIs. New `ScopedSetting` table (migration 0012).

- Daily budgets per touchpoint: `touchpoint(..., daily_budget=)` or `DAILY_BUDGETS["touchpoints"]`. Checked before every call against a running total kept in memory and re-read from recorded calls every 30 s. Calls over the limit raise `BudgetExceeded`, and agents stop with `stopped="budget"`.

- Many tools: agents with more than `DEFER_TOOLS_ABOVE` tools load them on demand. The prompt gets a category overview instead of every schema. `find_tools` ranks by words, with rarer words counting more, takes a `category`, and can search by meaning through `TOOL_SEARCH_TOUCHPOINT`. Only the `MAX_LOADED_TOOLS` most recently found tools stay bound.

- Embeddings: `touchpoint.embed()` / `aembed()` with the same resolution, keys, fallbacks, retry waits, circuit breaker and recording as chat calls. Inputs may be media parts for backends that take them. `EMBEDDING_BACKEND` setting; `LLMCall.kind` (`chat` or `embedding`, migration 0011).

- A touchpoint called inside a running agent without a `config` (`complete()`, `acomplete()`, `model()` with `run_config()`) joins that agent's request: recorded in its run tree, counted in its totals, and using its `retry` policy.
- `TENANT_RESOLVER` may take `request` and `scope`: the HTTP views pass the request and the WebSocket consumer the Channels scope, so a user in several tenants can pick one per request (a header, say). Raising `PermissionDenied` refuses the request (403, or WebSocket close 4403).
- Budgets: `AGENT_BUDGET` / `agents.run(budget=)` cap what a request may spend (its agents stop with `stopped="budget"`), and `DAILY_BUDGETS` refuses requests from a user or tenant over its daily spend (`BudgetExceeded`, 429).

### Changed

- The catalogue labels media models with what they do: `image`, `image_edit`, `video`, `speech`, `transcription`, `ocr`, `realtime`, `music`, `rerank`, `moderation`. These replace the broad `audio` and `image`, and models are re-labelled on the next catalogue sync. `requires={"kind": "audio"}` matches nothing after that: use `speech` or `transcription`. LiteLLM decides a model's kind over the other sources.
- Tool errors shown to the model: a `ToolException`'s message (how a tool reports a failure) and invalid arguments are shown as before. For any other exception only its class name is shown, unless `EXPOSE_ERRORS`; the text used to include the exception's message.
- Sync tools in an agent run now run on llm-kit's tool threads (outside a database transaction), so they can be stopped at their time limit. ContextVars carry over; `threading.local` values don't.
- Starting a background run over SSE or WebSocket streams it from its first event (`thread`, `run`, then the run's events with `seq`), instead of `run` then a `snapshot`. Watching a run (`watch/`, WebSocket `watch` without `after`) still begins with a `snapshot`.
- A touchpoint's model is no longer changed by llm-kit. The touchpoint's metadata, tags and recording handler used to be set on the object the backend factory returned. A factory that returns one shared model (and llm-kit's own cached LiteLLM routers) gained another handler on every build, so calls were recorded more and more times. `model()` now returns the factory's model wrapped in a `TouchpointModel` (a `RunnableBinding`: the model is `.bound`, its attributes are forwarded, and `bind_tools`/`with_structured_output` keep the config). Code that checked `isinstance(tp.model(), SomeChatModel)` should check `.bound`.
- `defer_tools` defaults to `None` (defer when there are more than `DEFER_TOOLS_ABOVE` tools) instead of `False`. Pass `defer_tools=False` to keep every tool bound.

### Fixed

- Embeddings always come back one vector per input.
  - **The bug:** on Vertex AI, Gemini embedding models other than `gemini-embedding-001` embed a list as one input. Through LiteLLM, `embed([t1, …, tN])` silently returned a single vector, and a caller pairing vectors with passages stored the wrong ones.
  - **Splitting:** lists are now split into calls of at most the model's batch size, in order: `EMBEDDING_BATCH_SIZE`, a backend's `max_batch`, LiteLLM's model info, then llm-kit's list (one input for those Vertex models). Each call takes its own rate-limit slot and is recorded, and `aembed()` runs up to `EMBEDDING_CONCURRENCY` at once.
  - **A wrong count is an error:** a reply with a different number of vectors raises `EmbeddingCountMismatch`, naming the model, and the next fallback embeds the whole list again.
- The Postgres checkpointer no longer races to create its tables. LangGraph's `setup()` reads the highest applied migration, then inserts the missing ones. On a fresh database, or after an upgrade that adds a migration, two event loops or processes starting together inserted the same version, and a run failed with `UniqueViolation` on `checkpoint_migrations_pkey`. Setup now runs once per process and database, under a Postgres advisory lock.
- Minimum versions that actually work: `langgraph-checkpoint>=4.3.0` (`DjangoSaver` needs `writes_sort_key`; with 4.1 Django failed at start-up), `langchain-core>=1.2.5` (what `langgraph-checkpoint` 4.3 needs, though it declares less) and `langgraph>=1.1.5` (earlier 1.x break with the `langgraph-prebuilt` they allow). CI now also runs on the lowest allowed versions (#35).
- The SSE views read each event in a new task, so a ContextVar set during a run didn't reliably reach its later steps. They now read the whole run in one task.
- Budget totals started at $0 recorded spend for up to 30 s on a freshly booted host (monotonic time under the refresh interval made a never-read total look fresh).
- A tenant member could read another member's own budget and spend (`GET llm/api/budgets/?scope=member&member=<id>`). Seeing someone else's member budget now needs the same permission as setting it.
- `embed()` ignored a touchpoint's dotted-path or callable `backend=` and fell back to `EMBEDDING_BACKEND`. It now uses `touchpoint(embedding_backend=)`, then `backend=`, then the setting. A factory that returns a chat model raises an error that names it (#17).

## [0.2.0] - 2026-11-14

### Added

- **Touchpoints:** each place your code calls a model declares its default, fallbacks, required capabilities and whether clients may pick the model. Admin overrides can narrow it without a deploy. Backends: LiteLLM (with key pools), LangChain `init_chat_model`, or your own factory. Provider keys from env vars, a `CREDENTIALS` hook, or encrypted in the database.
- **Model catalogue:** prices, limits and capabilities for about 12,600 models, merged from models.dev, OpenRouter and LiteLLM, with admin overrides, a change log and an offline snapshot.
- **Observability:** every model call, tool call and run recorded with tokens, cost, latency, fallbacks and classified errors. Sinks: database, JSON log, OpenTelemetry, or your own.
- **Monitoring:** query functions, JSON API, admin dashboard, per-provider circuit breaker, alert rules, `llm_kit_status`, Prometheus metrics and `llm_kit_prune`.
- **Agent tools from Django models:** `AgentAccess` declarations generate find/save tools scoped to the caller's rows, with Django permissions and approval proposals.
- **Agents and subagents:** one harness for every agent; subagents are the same harness with another model, prompt and tools. Delegation, depth/hand-off/time limits, history windows, deferred tools, admin overrides and a recorded run tree.
- **Thread ownership:** threads belong to a user, a visitor's session, a key your code chose, or nobody; visitor threads move to the account at sign-in; tenant isolation.
- **Checkpointer choice:** `CHECKPOINTER` can be `DjangoSaver`, LangGraph's `PostgresSaver`, or your own saver or factories, with one async saver per event loop.
- **Waiting out rate limits:** a short rate limit or overload is waited out on the same model before falling back, as long as the touchpoint's `RetryPolicy` allows (`RETRY` setting, `touchpoint(retry=)`, `model(retry=)`, `agents.run(retry=)`). Daily quotas are never waited out.
- `AllModelsFailed` when every model of a touchpoint fails, listing each model's error.
- `model(fallbacks=False)` / `complete(fallbacks=False)`: only the resolved model, for one call.
- `agents.run` inside a running agent joins its request: same caller and limits, recorded in its run tree, streamed with it (`join=False` for a separate request).
- Documentation site with Markdown versions of every page and `llms.txt`.

### Changed

- The package is split into a Django-free core (`llm_kit.core`) and Django adapters grouped by feature. URL includes moved to `llm_kit.transport.sse.urls`, `llm_kit.transport.api.urls` and `llm_kit.transport.ws.routing`.
- With `REQUIRE_AUTH=False`, threads with no owner are staff-only; visitors use only their own threads.
- `EXPOSE_ERRORS` controls error details in events (defaults to `DEBUG`).
- `Touchpoint.model()` returns the chat model itself only when there is one candidate and nothing to wait for (`retry="never"`); otherwise a `TouchpointChatModel`.
- Gemini's per-minute 429 ("exceeded your current quota … PerMinute") is classified as `rate_limit`, not `quota_exhausted`, so the circuit breaker no longer gives it the long quota cooldown.

### Fixed

- Provider errors that carry their HTTP status only in the message (LangChain's Google client: "503 UNAVAILABLE", "429 RESOURCE_EXHAUSTED") are classified, so they are waited out and counted by the circuit breaker.
- The Postgres checkpointer's per-loop connection pool could make `asyncio.run` hang at exit when a pool worker was cancelled mid-job.

### Removed

- The v0.1 `LLMModel` table, the `MODELS` and `DEFAULT_MODEL` settings, and `GET models/`. Use touchpoints and the catalogue instead.

## [0.1.0] - 2026-11-01

First version: `DjangoSaver` checkpointer, SSE streaming views, DRF API, Channels WebSocket consumer, and a model table.
