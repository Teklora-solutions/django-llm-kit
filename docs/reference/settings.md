---
description: Every llm-kit setting (LLM_KIT in Django, or llm_kit.core.setup() elsewhere), with its default and meaning.
---

# Settings

All settings live in one dict: `LLM_KIT` in a Django project's `settings.py`, or the dict given to `llm_kit.core.setup()` elsewhere (a function instead of the dict is read on every use).

```python
LLM_KIT = {                       # Django settings.py
    "GRAPHS": {...},
    "REQUIRE_AUTH": True,
    ...
}

llm_kit.core.setup({...})         # any other Python app: the same keys
```

Some keys only mean something to the Django app (its endpoints, admin, database and cache); their descriptions say so.

## Graphs and transports

| Key | Default | Meaning |
|---|---|---|
| `GRAPHS` | `{}` | name → dotted path, or `{"graph": path, "touchpoint": name, "prepare": hook}`. See [Graphs](../guides/graphs.md) |
| `RUN_HOOKS` | `[]` | [run hooks](../guides/graphs.md#run-hooks) called before every run, wherever it runs: server-set state, configurable keys, context managers |
| `DEFAULT_GRAPH` | `None` | graph used when a request doesn't name one; falls back to the only graph |
| `CHECKPOINTER` | `None` | `None` (`DjangoSaver`), `"postgres"`, a dotted path, or `{"sync": …, "async": …}`. See [Checkpointers](../guides/checkpointer.md) |
| `STREAM_MODES` | `["messages", "updates", "custom"]` | LangGraph stream modes for SSE/WebSocket runs (`custom` carries subagents' messages) |
| `SSE_KEEPALIVE` | `15` | seconds between keep-alive comments; `0` turns them off |
| `EXPOSE_ERRORS` | `DEBUG` | include exception details in `error` events |
| `RATE_LIMITS` | `{}` | your accounts' [per-model limits](../guides/touchpoints.md#your-accounts-rate-limits): `{"provider/model" or pattern: {"rpm", "tpm", "rpd"}}` (`RateLimit` rows win) |
| `RATE_LIMIT_BACKEND` | `"auto"` | where the counts live: `"auto"` (Redis when the default cache is Redis, else the cache), `"redis"`, `"cache"`, `"off"` |
| `RUN_EXECUTOR` | `"thread"` | where [background runs](../guides/streaming.md#background-runs) execute: `"thread"`, `"celery"`, `"django_q"` or `"pkg.module:fn"` |
| `BACKGROUND_Q_CLUSTER` | `None` | Django-Q2 cluster background runs go to (`q_options={"cluster": ...}`), for queue isolation; name it in `Q_CLUSTER["ALT_CLUSTERS"]` and run a `qcluster` worker for it |
| `RUN_EVENTS` | `"auto"` | how background runs' events reach watchers: `"channels"` (the channel layer), `"local"` (this process), `"auto"` (channels when `CHANNEL_LAYERS` is set) |
| `RUN_EVENT_LOG` | `"auto"` | where background runs' events are kept so [watchers can start from any point](../guides/streaming.md#background-runs): `"cache"`, `"memory"` (this process), `"auto"` (the cache when it is shared, else memory), `"off"` |
| `RUN_EVENT_LOG_CACHE` | `"default"` | the Django cache alias for `RUN_EVENT_LOG = "cache"` |
| `RUN_EVENT_LOG_SIZE` | `2000` | events kept per run; older ones are dropped |
| `RUN_EVENT_LOG_TTL` | `300` | seconds a run's events are kept after its last one |
| `RUN_QUEUE` | `False` | background runs on a busy thread [wait their turn](../guides/streaming.md#queued-follow-ups) instead of being refused; per call `"queue"` |
| `RUN_LOST_AFTER` | `60` | seconds without a heartbeat before a running background run is marked `lost` |
| `WAKE_MAX_DEPTH` | `3` | how many woken runs may [wake another](../guides/wakes.md#chaining-agents) in a row before the chain is stopped |
| `WAKE_PAUSE_AFTER` | `5` | failures in a row after which a wake is [paused](../guides/wakes.md#keeping-it-in-check) and `wake_paused` fires; `0`: never |
| `WAKE_TICK_EVERY` | `60` | seconds between [ticker](../guides/wakes.md#schedules-and-the-ticker) runs you schedule; `llm_kit_status` complains after three times that without a tick |
| `WAKE_LATE_AFTER` | `300` | seconds after which a schedule slot counts as missed (`catch_up="none"`) |
| `WAKE_WEBHOOKS` | `{}` | how requests to [`llm/wakes/<slug>/`](../guides/wakes.md#webhooks) are checked: `{slug: {"verify": "standard" \| "hmac" \| "pkg.mod:fn", "secret", "header", "id"}}` |
| `WAKE_WEBHOOK_MAX_BYTES` | `65536` | larger wake webhook bodies get 413 |

## Access

| Key | Default | Meaning |
|---|---|---|
| `REQUIRE_AUTH` | `True` | every endpoint needs a signed-in user; `False` lets visitors chat on their own threads |
| `ADOPT_SESSION_THREADS` | `True` | move a visitor's threads to their account when they sign in |
| `SCOPE_PERMISSIONS` | `{}` | who may change each scope's saved settings: `{"platform" \| "tenant" \| "user": "dotted.path:fn(user, tenant) -> bool"}` ([details](../guides/settings.md#who-may-change-what)) |
| `BYOK_SCOPES` | `()` | scopes that may store their own provider keys: `"tenant"`, `"user"` ([bring your own key](../guides/settings.md#bring-your-own-key)) |
| `KEY_POLICY` | `"platform_only"` | whose keys touchpoints use unless `Settable(keys=)` says: `platform_only`, `own_only`, `own_then_platform`, `tenant_chooses` |
| `BUDGET_PERIODS` | `("day", "month")` | periods tenant, member and user budgets may use; names, or `{"name": "dotted.path:fn(now) -> start"}` |
| `BUDGET_EDITORS` | `{}` | who may set each kind of budget: `{"tenant" \| "member" \| "user": ["platform" \| "tenant" \| "user"]}` ([budgets](../guides/settings.md#budgets)) |
| `SPEND_COUNTER` | `"auto"` | budgets see every process's spend at once through Django's cache: `"auto"` (unless the cache is per-process), `"cache"`, or `None` |
| `TENANT_MEMBERS` | `None` | dotted path to `fn(tenant_id) -> users or ids`: lets tenant managers set one member's budget, and lists members for pickers |
| `TENANT_RESOLVER` | `None` | dotted path to `fn(user) -> tenant`, or `fn(user, request=None, scope=None)` to pick a tenant per request ([users in several tenants](../guides/access.md#users-in-several-tenants)); scopes threads, model tools and call records |

## Models and keys

| Key | Default | Meaning |
|---|---|---|
| `MODEL_BACKEND` | `"auto"` | `litellm`, `langchain`, a dotted path to `fn(ref, params, api_keys) -> BaseChatModel`, or that function itself |
| `EMBEDDING_BACKEND` | `"auto"` | `litellm`, `langchain`, or a dotted path to `fn(ref, params, api_keys)` returning an embedder ([embeddings](../guides/touchpoints.md#embeddings)) |
| `EMBEDDING_BATCH_SIZE` | `{}` | the most inputs one embedding call to a model may take, `{"vertex_ai/gemini-embedding-2": 1}` (patterns; `0`: no limit). Lists are [split into calls of that size](../guides/touchpoints.md#one-vector-per-input) |
| `EMBEDDING_CONCURRENCY` | `4` | calls `aembed()` runs at once when it splits a list |
| `MEDIA_BACKEND` | `"auto"` | who makes [media](../guides/media.md): `litellm` (`auto` is the same), or a dotted path to `fn(ref, params, api_keys)` returning a [media backend](../guides/media.md#your-own-backend) |
| `MEDIA_POLL_EVERY` | `5` | seconds between checks on a [long job](../guides/media.md#long-jobs) (a video) |
| `MEDIA_JOB_WAIT` | `900` | seconds a call waits for a long job before `MediaJobTimeout`; per call: `wait=` |
| `MEDIA_STORAGE` | `"default"` | the `STORAGES` alias `Media.save()` uses |
| `MEDIA_PATH` | `"llm_kit/media/"` | where `Media.save()` names files when you don't |
| `MEDIA_MAX_BYTES` | `1073741824` | the most bytes the kit loads or saves for one piece of media (`0`: no limit) |
| `MEDIA_FETCH_TIMEOUT` | `120` | seconds a download of media may take |
| `MEDIA_FETCH_PRIVATE` | `False` | let the kit fetch URLs on private addresses (off: a URL a user gave can't reach your own network) |
| `MEDIA_BACKGROUND_WAIT` | `3600` | seconds a [background media job](../guides/media.md#background-jobs) waits for its provider; per job: `wait=` |
| `MEDIA_WEBHOOKS` | `{}` | providers whose [webhooks](../guides/media.md#webhooks) are on: `{"replicate": {"secret": "whsec_..."}}` (`verify`, `secret`, `id`, `param`) |
| `MEDIA_WEBHOOK_URL` | `""` | the URL providers call, with `{provider}`: `"https://app.example.com/llm/media/webhooks/{provider}/"` |
| `MEDIA_WEBHOOK_POLL_EVERY` | `60` | seconds between checks on a job while a webhook can come for it |
| `LITELLM_ROUTER` | `{"routing_strategy": "simple-shuffle", "num_retries": 0}` | kwargs for the LiteLLM Router used with key pools |
| `CREDENTIALS` | `None` | dotted path to `fn(provider)` returning a secret, a list of secrets, or `None`; asked before stored keys and env vars |
| `ENCRYPTION_KEYS` | `None` | Fernet keys or passphrases for provider keys stored in the database, newest first |
| `RETRY` | `{"attempts": 1, "max_wait": 6.0}` | waiting out a short rate limit on a model before falling back: waits per model and the longest wait in seconds. Per touchpoint or call: `retry=` ([details](../guides/touchpoints.md#rate-limits-and-fallbacks)) |
| `CATALOGUE_SOURCES` | all | source names or dotted paths |
| `CATALOGUE_MAX_AGE_HOURS` | `24` | when the catalogue counts as stale |

## Agents

| Key | Default | Meaning |
|---|---|---|
| `AGENT_MAX_DEPTH` | `2` | how deep subagents may nest (`0`: no delegation) |
| `AGENT_MAX_DELEGATIONS` | `8` | hand-offs per request, across all its agents |
| `AGENT_TIMEOUT` | `300` | seconds after which a request's agents start no new model call |
| `AGENT_ANSWER_RESERVE` | `25` | seconds of `AGENT_TIMEOUT` kept back for the answer: a tool call may take at most the rest, and with less than that left the agent answers without tools |
| `TOOL_TIMEOUT` | `90` | seconds one tool call may take (`0`: no limit of its own); per tool `tools.register(..., timeout=)` |
| `TOOL_THREADS` | `32` | threads that run sync tool calls under a time limit |
| `DEFER_TOOLS_ABOVE` | `20` | agents with more tools than this load them on demand through `find_tools`, unless they declare `defer_tools` ([many tools](../guides/agents.md#many-tools)) |
| `MAX_LOADED_TOOLS` | `15` | how many found tools stay bound, most recently found first |
| `TOOL_SEARCH_TOUCHPOINT` | `None` | an embedding touchpoint; `find_tools` then searches by meaning as well as by words |
| `AGENT_BUDGET` | `None` | USD a request may spend; then its agents stop with `stopped="budget"` (per run: `agents.run(budget=)`; [budgets](../guides/agents.md#budgets)) |
| `DAILY_BUDGETS` | `{}` | USD per day for `"user"` and `"tenant"` (a request over it is refused, 429), and `"touchpoints": {name: USD}` (calls over it raise `BudgetExceeded`); from recorded calls |

## Recording and monitoring

| Key | Default | Meaning |
|---|---|---|
| `OBSERVABILITY` | `True` | record calls, runs and tool calls |
| `RECORD_SINKS` | `["database", "log"]` (without Django: `["log"]`) | `database`, `log`, `otel`, or dotted paths to sink classes |
| `CAPTURE_CONTENT` | `False` | store prompts and responses (per touchpoint: `capture=`) |
| `PROMPT_CACHING` | `False` | mark stable prompt prefixes for provider prompt caching where explicit marking is needed; `"force"` also marks automatic providers such as Gemini (per touchpoint: `prompt_caching=`) |
| `CONTENT_RETENTION_DAYS` | `7` | captured content kept this long by `llm_kit_prune` |
| `CALL_RETENTION_DAYS` | `90` | calls, runs and tool calls kept this long by `llm_kit_prune` |
| `CIRCUIT_BREAKER` | `{}` | overrides of `{"failures": 5, "window": 60, "cooldown": 60, "quota_cooldown": 900}` |
| `MONITORING_PERMISSION` | staff only | dotted path to a DRF permission class for `/llm/api/monitoring/` |
| `METRICS_TOKEN` | `None` | bearer token for `/llm/metrics/` |
