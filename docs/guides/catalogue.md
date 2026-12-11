---
description: The model catalogue holds prices, limits and capabilities for about 12,600 models from models.dev, OpenRouter and LiteLLM, for checking touchpoints and pricing calls.
---

# Model catalogue

Metadata for about 12,600 models (prices, context limits, capabilities, modalities, release and deprecation dates), merged from **models.dev**, **OpenRouter** and **LiteLLM**. Touchpoints are checked against it, and call costs are priced from it.

A snapshot of the catalogue is bundled with llm-kit. Where it is kept depends on where llm-kit runs:

- **In any Python app**, `llm_kit.core.setup()` loads the bundled snapshot into memory at the first lookup. `env.sync_catalogue()` refreshes it.
- **With Django**, the catalogue is in your database, synced by a management command or a scheduled task. It has [overrides and a change log](#overrides-and-changes) in the admin.

## Looking models up

```python
import llm_kit.core

env = llm_kit.core.setup({})

m = env.lookup("anthropic/claude-sonnet-5-5")    # also "anthropic:…" or a bare id; None if unknown
m.ref                                            # "anthropic/claude-sonnet-5-5"
m.values["price_input"], m.values["context_window"], m.values["tool_call"]   # USD per 1M tokens, ints, bools
env.prices("openai/gpt-4o-mini")                 # the price_* values, as the recorder uses them
env.refs()                                       # every model the catalogue lists
```

`setup(catalogue=False)` runs without a catalogue: nothing can be checked against `requires`, and calls are unpriced. `setup(catalogue=store)` keeps it in a `CatalogueStore` of your own (see [Several processes](without-django.md#several-processes)).

Models are keyed by LiteLLM provider names, so `m.ref` is a valid LiteLLM model string.

### With Django

`llm_kit.catalogue` queries the catalogue in your database. Outside Django, importing it raises `ImportError`; use `env.lookup()` instead.

```python
from llm_kit import catalogue

m = catalogue.get("anthropic/claude-sonnet-5-5")   # also "anthropic:…" or a bare id
m.price_input, m.context_window, m.tool_call        # USD per 1M tokens, ints, bools
catalogue.search(requires={"tool_call": True, "input": ["image"]}, max_price_input=3, usable_only=True)
catalogue.has_credentials("gemini")                 # key env var names come from models.dev
```

## Syncing

The catalogue is never refreshed during a call. Refresh it at start-up or on a schedule.

Outside Django:

```python
report = env.sync_catalogue()                     # conditional requests; safe to run often
env.sync_catalogue(force=True)                    # ignore ETags and re-parse every source
env.sync_catalogue(snapshot="only")               # bundled snapshot, no network
print(report.summary())
```

### With Django

```
python manage.py llm_kit_sync_catalogue            # conditional requests; safe to run often
python manage.py llm_kit_sync_catalogue --offline  # bundled snapshot, no network
python manage.py llm_kit_sync_catalogue --force    # ignore ETags and re-parse every source
python manage.py llm_kit_sync_catalogue --source openrouter   # only some sources (repeatable)
```

Schedule it every few hours:

- Celery Beat: the task `llm_kit.sync_catalogue`.
- Django-Q2 or anything that calls a function: `llm_kit.tasks.run_catalogue_sync`.
- cron: the management command.

When the catalogue is older than `CATALOGUE_MAX_AGE_HOURS` (24), `catalogue.is_stale()` is true and `llm_kit_status` reports it.

## How sources are merged

- Each field comes from the best source for it. Prices prefer LiteLLM; capabilities prefer models.dev; a provider's own API (OpenRouter) wins for its own models. What a model *does* (`kind`) prefers LiteLLM's mode — including `decisions` and its older `evaluation` mode for the same models — then models.dev's type.
- A source that fails keeps its previous data; nothing is marked removed because of a network error.
- Only changed rows are written.
- With Django, the admin shows which source supplied each field, and where sources disagree.

## Overrides and changes

These are the Django app's, in the admin:

- **Overrides** (*Catalogue overrides* in the admin): correct any field, hide a model, or add a private or self-hosted one. They apply immediately and survive syncs.
- **Change log** (*Catalogue changes* in the admin): added, removed, restored, price changes, capability changes, deprecations. The first sync is a silent baseline.
- A `catalogue_change` [alert rule](monitoring.md#alerts) tells you when a model one of your touchpoints uses is removed, deprecated or changes price.

## Sources

`CATALOGUE_SOURCES` limits the sources, by name or dotted path to your own source class. The default is all built-in sources: `models.dev` (fetched with `?type=all`, since the plain feed omits specialized types), `openrouter`, `openrouter-embeddings`, `openrouter-decisions` (OpenRouter lists decision models only under `output_modalities=decisions`) and `litellm`.

Decision models (Decisions APIs / System One: typed questions answered with probabilities, no generated text) are catalogued with `kind="decision"`, like `embedding`, `image` or `rerank` — so `catalogue.search(kind="decision")` and a touchpoint's `requires={"kind": "decision"}` find them. Calling one is your code's job for now: `litellm.decisions(model=..., input=state, questions=[...])`.
