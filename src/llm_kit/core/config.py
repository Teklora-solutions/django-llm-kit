"""Configuration, independent of any web framework.

Adapters call ``configure(source)`` with a mapping, or a zero-argument callable
returning one; it is read on every ``get`` so settings overrides in tests work.
The Django adapter wires this to ``settings.LLM_KIT``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

DEFAULTS: dict[str, Any] = {
    "GRAPHS": {},
    "DEFAULT_GRAPH": None,
    "REQUIRE_AUTH": True,
    # Checkpointer for every graph: None (DjangoSaver), "postgres" (LangGraph's PostgresSaver on
    # Django's database), a saver/class/factory (dotted path), or {"sync": ..., "async": ...}.
    "CHECKPOINTER": None,
    # Move a visitor's threads to their account when they sign in (Django's user_logged_in).
    "ADOPT_SESSION_THREADS": True,
    # Stream modes requested from LangGraph for streamed runs ("custom" carries subagents' messages).
    "STREAM_MODES": ["messages", "updates", "custom"],
    # Seconds between SSE keep-alive comments (0 disables).
    "SSE_KEEPALIVE": 15,
    # Include exception type and message in client-facing error events.
    "EXPOSE_ERRORS": False,
    # Catalogue: source names / dotted paths (None = all built-ins), and the
    # age after which `llm_kit_status` reports the catalogue as stale.
    "CATALOGUE_SOURCES": None,
    "CATALOGUE_MAX_AGE_HOURS": 24,
    # Model construction: "auto" (LiteLLM if installed, else LangChain's
    # init_chat_model), "litellm", "langchain", or a dotted path to
    # fn(ref: str, params: dict, api_keys: list[str]) -> BaseChatModel.
    "MODEL_BACKEND": "auto",
    # Embeddings (touchpoint.embed): "auto", "litellm", "langchain", or a dotted path to
    # fn(ref, params, api_keys) -> Embedder | LangChain Embeddings.
    "EMBEDDING_BACKEND": "auto",
    # Extra kwargs for litellm.Router when a provider has several keys.
    "LITELLM_ROUTER": {"routing_strategy": "simple-shuffle", "num_retries": 0},
    # Waiting out a short rate limit (or overload) on a model before falling back to the next:
    # {"attempts": waits per model, "max_wait": longest wait in seconds}. Per touchpoint:
    # touchpoint(..., retry=RetryPolicy.BATCH); per call: model(retry=...) or agents.run(retry=...).
    "RETRY": {"attempts": 1, "max_wait": 6.0},
    # Keys for encrypting ProviderKey rows: a list, newest first (rotation).
    # Each is a Fernet key or any passphrase (hashed to one).
    "ENCRYPTION_KEYS": None,
    # Dotted path to fn(provider) -> secret | [secrets] | None, consulted before stored keys and env vars.
    "CREDENTIALS": None,
    # Observability: record every model call, tool call and run.
    "OBSERVABILITY": True,
    # Where records go: "database" (Django app), "log", "otel", or dotted paths to sink classes.
    # None: ["database", "log"] under the Django app, ["log"] without it.
    "RECORD_SINKS": None,
    # Store prompts/responses (off: only hashes). Per touchpoint: touchpoint(..., capture=True).
    "CAPTURE_CONTENT": False,
    # Mark stable prompt prefixes for provider prompt caching (Anthropic/Bedrock cache_control;
    # OpenAI/Gemini cache automatically and are left alone). "force" marks automatic providers
    # too. Per touchpoint: prompt_caching=True or "force".
    "PROMPT_CACHING": False,
    # Days to keep captured content and call rows (used by llm_kit_prune).
    "CONTENT_RETENTION_DAYS": 7,
    "CALL_RETENTION_DAYS": 90,
    # Circuit breaker per provider: {"failures": 5, "window": 60, "cooldown": 60, "quota_cooldown": 900}
    "CIRCUIT_BREAKER": {},
    # Monitoring API permission (dotted DRF permission class; default: staff only).
    "MONITORING_PERMISSION": None,
    # Bearer token accepted by /llm/metrics/ (Prometheus); staff sessions always work.
    "METRICS_TOKEN": None,
    # Scoped settings (llm_kit.scoped): who may change each scope's values,
    # {"platform"|"tenant"|"user": "dotted.path:fn(user, tenant) -> bool"}.
    "SCOPE_PERMISSIONS": {},
    # Dotted path to fn(tenant_id) -> users (or ids) in that tenant: lets tenant managers set one
    # member's budget, and gives settings pages a member list.
    "TENANT_MEMBERS": None,
    # Bring your own key: scopes that may store provider keys ("tenant", "user"; empty = off),
    # and whose keys touchpoints use unless Settable(keys=...) says (a KeyPolicy value).
    "BYOK_SCOPES": (),
    "KEY_POLICY": "platform_only",
    # Budgets saved per tenant, member or user (llm_kit.scoped.budgets): the periods they may
    # use (names, or {"name": "dotted.path:fn(now) -> start"}), and who may set each kind:
    # {"tenant" | "member" | "user": ["platform" | "tenant" | "user", ...]}. Empty = nobody.
    "BUDGET_PERIODS": ("day", "month"),
    "BUDGET_EDITORS": {},
    # Spend shared across processes for budgets: "auto" (Django's cache unless it is per-process),
    # "cache" (always), or None (each process sees others' spend every 30 s).
    "SPEND_COUNTER": "auto",
    # Model tools: dotted path to fn(user) -> tenant (instance or id) for the run's caller.
    "TENANT_RESOLVER": None,
    # Agents: how deep subagents may nest (0 = no delegation), how many hand-offs one request
    # may make in total, and seconds before a run stops starting new model calls.
    "AGENT_MAX_DEPTH": 2,
    "AGENT_MAX_DELEGATIONS": 8,
    "AGENT_TIMEOUT": 300,
    # Kept back from AGENT_TIMEOUT for the model to answer: each tool call may take at most the
    # time left less this, and with less than that left the agent is told to answer now.
    "AGENT_ANSWER_RESERVE": 25,
    # Seconds one tool call may take (0: no limit of its own); per tool: register(..., timeout=).
    "TOOL_TIMEOUT": 90,
    # Threads that run sync tool calls (a stuck one holds its thread until it ends).
    "TOOL_THREADS": 32,
    # The most inputs one embedding call to a model may take: {"vertex_ai/gemini-embedding-2": 1}
    # (patterns; the most specific wins; 0 for no limit). Lists are split into calls of that size.
    "EMBEDDING_BATCH_SIZE": {},
    # Embedding calls an aembed() runs at once when it splits a list.
    "EMBEDDING_CONCURRENCY": 4,
    # Tools loaded on demand (find_tools): agents with more tools than this defer them unless
    # they declare defer_tools; how many found tools stay bound (most recent first); and an
    # embedding touchpoint that lets find_tools search by meaning as well as by words.
    "DEFER_TOOLS_ABOVE": 20,
    "MAX_LOADED_TOOLS": 15,
    "TOOL_SEARCH_TOUCHPOINT": None,
    # USD one request (an agent and its subagents) may spend before its agents stop starting
    # model calls; None = no limit. Per run: agents.run(..., budget=0.5).
    "AGENT_BUDGET": None,
    # USD per day, from recorded calls: {"user": 5, "tenant": 50}. A request whose user or
    # tenant is over is refused before it starts.
    "DAILY_BUDGETS": {},
    # Background runs (llm_kit.background): where they execute ("thread" in this process,
    # "celery", "django_q", or "pkg.mod:fn" taking the run id), how watchers get their events
    # ("auto": the Channels layer when CHANNEL_LAYERS is set, else "local" to this process),
    # and after how many seconds without a heartbeat a running run counts as lost.
    # Run hooks: fn(run) called before every run, in the process that runs it (see llm_kit.core.hooks).
    # Per graph: GRAPHS[name] = {"graph": ..., "prepare": "pkg.mod:fn"}.
    "RUN_HOOKS": [],
    # Per-model rate limits of your provider accounts: {"gemini/*": {"rpm": 10, "tpm": 250000, "rpd": 500}}
    # (RateLimit rows win for the same pattern). Counted in Django's cache: "auto" (Redis with a
    # sliding window when the default cache is Redis, else the cache), "redis", "cache" or "off".
    "RATE_LIMITS": {},
    "RATE_LIMIT_BACKEND": "auto",
    "RUN_EXECUTOR": "thread",
    # Django-Q2 cluster background runs go to (q_options={"cluster": ...}; None = the default
    # cluster). Name it in Q_CLUSTER["ALT_CLUSTERS"] and run a qcluster worker for it
    # (Q_CLUSTER_NAME=<name>) to keep background runs off your other queues.
    "BACKGROUND_Q_CLUSTER": None,
    # A background run started on a busy thread waits its turn instead of being refused (409);
    # per call: "queue": true/false, start(..., queue=).
    "RUN_QUEUE": False,
    "RUN_EVENTS": "auto",
    # Each background run's events, kept so a watcher can start from any point (watch(after=n)):
    # "auto" (the cache below unless it is local memory, else this process), "cache", "memory"
    # or "off" (live events only). Capped per run, and dropped TTL seconds after its last event.
    "RUN_EVENT_LOG": "auto",
    "RUN_EVENT_LOG_CACHE": "default",
    "RUN_EVENT_LOG_SIZE": 2000,
    "RUN_EVENT_LOG_TTL": 300,
    "RUN_LOST_AFTER": 60,
    # Wakes (llm_kit.wakes): how many woken runs may wake another in a row before the chain is
    # stopped (wakes that wake each other: after(...) loops).
    "WAKE_MAX_DEPTH": 3,
    # After how many failures in a row (runs that end in error or lost, events that fail) a wake
    # is paused, and the wake_paused alert fires; 0: never.
    "WAKE_PAUSE_AFTER": 5,
    # How often the ticker (manage.py llm_kit_wake, the llm_kit.wake_tick task) is expected to run,
    # in seconds; llm_kit_status reports wakes as stuck after three times that without a tick.
    "WAKE_TICK_EVERY": 60,
    # A schedule slot this many seconds late counts as missed (catch_up="none").
    "WAKE_LATE_AFTER": 300,
    # Webhooks that wake agents (POST llm/wakes/<slug>/): {"billing-inbox": {"verify": "standard",
    # "secret": "whsec_..."}}; verify: "standard", "hmac" (with "header") or "pkg.mod:fn(request, config)".
    # "id": where the event's key is in the JSON body (dotted); bodies over the max size get 413.
    "WAKE_WEBHOOKS": {},
    "WAKE_WEBHOOK_MAX_BYTES": 65_536,
    # Generated media (tp.image(), video(), speak(), transcribe(), ocr(), generate()): the backend
    # ("auto"/"litellm", or "pkg.mod:factory"), how often a long job (video) is checked and how
    # long a call waits for one, where save() puts files (a STORAGES alias and a path prefix), the
    # most bytes the kit will load or save for one piece of media (0: no limit), how long a
    # download may take, and whether URLs on private addresses may be fetched (off: a URL a user
    # gave must not reach your own network).
    "MEDIA_BACKEND": "auto",
    "MEDIA_POLL_EVERY": 5,
    "MEDIA_JOB_WAIT": 900,
    "MEDIA_STORAGE": "default",
    "MEDIA_PATH": "llm_kit/media/",
    "MEDIA_MAX_BYTES": 1 << 30,
    "MEDIA_FETCH_TIMEOUT": 120,
    "MEDIA_FETCH_PRIVATE": False,
    # Background media jobs (tp.start_video(), tp.start()): how long one may wait for its provider,
    # providers whose webhooks are on ({"replicate": {"secret": "whsec_..."}}; see
    # llm_kit.media.webhooks), the URL they call ("https://.../llm/media/webhooks/{provider}/"),
    # and how often a job checks anyway while it waits for a webhook.
    "MEDIA_BACKGROUND_WAIT": 3600,
    "MEDIA_WEBHOOKS": {},
    "MEDIA_WEBHOOK_URL": "",
    "MEDIA_WEBHOOK_POLL_EVERY": 60,
}

_source: Callable[[], Mapping[str, Any]] = dict


def configure(source: Mapping[str, Any] | Callable[[], Mapping[str, Any]]) -> None:
    global _source
    _source = source if callable(source) else (lambda: source)


def get(key: str) -> Any:
    if key not in DEFAULTS:
        raise KeyError(f"Unknown llm-kit setting {key!r}")
    user = _source() or {}
    return user[key] if key in user else DEFAULTS[key]
