---
description: Every model call, tool call and run is recorded with tokens, cost, latency, fallbacks and classified errors, to JSON logs, OpenTelemetry, your own sink, or with Django the database.
---

# Observability

Every call through a touchpoint, and every graph or agent run started through llm-kit, is recorded. There is nothing to add to your code. Recording starts with the Django app, or with `llm_kit.core.setup()` elsewhere (see [Outside Django](without-django.md#recording)).

## What is recorded

| Record | What it holds |
|---|---|
| **LLM call** (one per attempt) | touchpoint, graph/node, agent, thread, user, tenant; requested → resolved → used → served model; who chose it; fallback index; input/output/cached/reasoning tokens (estimated and flagged when a provider sends none); cost; latency and time to first token; status and error class |
| **LLM run** (graph run, agent run or `complete()`) | totals: calls, tool calls, tokens, cost, unpriced calls, duration; status (`ok`, `error`, `interrupted`, `cancelled`); parent run and depth for subagents |
| **Tool call** | name, duration, status, input/output hashes |

- **Cost** comes from the [catalogue](catalogue.md), including cached-token and long-context pricing. A model without a known price is flagged `unpriced`; it is never counted as $0.
- **A failed primary and the fallback that answered are two records**, so you can see how often each provider fails.
- **Content is not stored** by default, only hashes. Opt in per touchpoint with `touchpoint(..., capture=True)` or globally with `CAPTURE_CONTENT`. With Django, captured content is cleared after `CONTENT_RETENTION_DAYS` by `llm_kit_prune`.

## Errors

Errors are classified the same way for every provider and client library:

`rate_limit`, `quota_exhausted`, `timeout`, `auth`, `overloaded`, `context_length`, `content_filter`, `empty_response`, `bad_request`, `connection`.

`rate_limit` and `quota_exhausted` are kept apart because they need different handling: one passes in seconds, the other needs a person. Use the classifier in your own code too:

```python
from llm_kit.observability import classify_error, is_retryable

kind = classify_error(exc)
```

## Who a call is for

Each record has a user, a tenant and tags. Set them around your calls:

```python
from llm_kit import observability

with observability.context(user=user_id, tenant=org_id, tags={"job": "nightly"}):
    summarise.complete(text)
```

Contexts nest: an inner one inherits the outer one's values and overrides those it sets. Calls made for a caller (a run with `caller=`, or `tp.model(caller=owner)`) record that caller already, and with Django so do requests through llm-kit's endpoints. Use a context for the rest: workers, scripts, management commands.

## It never slows a call down

Callbacks only enqueue records; a background thread prices and writes them in batches. A failing sink never breaks a call. `observability.flush()` waits for pending writes, for tests and scripts that exit right after.

## Sinks

`RECORD_SINKS` says where records go. The default is `["log"]`, and `["database", "log"]` with Django.

| Sink | Writes |
|---|---|
| `"log"` | one JSON line per record on the `llm_kit.calls` logger, never including content |
| `"otel"` | OpenTelemetry spans with the GenAI semantic conventions (`[otel]` extra) |
| `"myapp.sinks:Sink"` | your own class with `write(calls, runs, tools)` |
| `"database"` | Django only: the *LLM calls*, *LLM runs* and *Tool calls* tables (`LLMCall`, `LLMRun`, `ToolCall`), which the admin and [monitoring](monitoring.md) read |

`OBSERVABILITY: False` turns recording off.

## What isn't recorded

Every llm-kit call goes through LangChain, so the LangChain callback sees them all. Direct `litellm.completion()` calls in your own code bypass touchpoints and are not recorded.
