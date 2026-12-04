---
description: Let tenants and users save their own model choice, parameters, settings, provider keys and budgets, within limits you set in code; in the Django app, show them through a JSON API or templates.
---

# Settings your users manage

Some choices belong to your customers, not to your code. A workspace might pick the model its assistant uses, and a user might turn its temperature down. You decide which settings exist, who may change them, and what values are allowed. llm-kit stores the values and applies them on every call.

This works in any Python app: `llm_kit.scoped` reads and saves values, and the `Scoped` service (`llm_kit.core.scoped.service.default_scoped()`) also manages keys and budgets. Outside Django they are kept in memory unless you give it stores (see [Outside Django](without-django.md#settings-keys-and-budgets-your-users-manage)). In a Django project they are kept in the database, and the Django app adds a [JSON API](#the-settings-api), [template tags](#django-templates) and admin pages to show and change them.

## Scopes

Each saved value belongs to a **scope**. From broadest to narrowest:

| Scope | Whose | Its id comes from |
|---|---|---|
| `platform` | yours: every tenant and user | |
| `tenant` | a workspace and its members | the caller's tenant: the `Owner`'s `tenant`, or `TENANT_RESOLVER` in the Django app ([access control](access.md#users-in-several-tenants)) |
| `user` | one signed-in user | the caller's user (the request's user in the Django app's views) |

A narrower scope's value wins: a user's choice beats their tenant's, which beats the platform's, which beats your code. A client's explicit choice for one request (`{"model": ...}`) still comes first.

## Model choice and parameters

Declare what may be saved for a touchpoint with `settable`:

```python
from llm_kit import ClientChoice, Param, Settable, touchpoint

support = touchpoint(
    "support.chat",
    default="anthropic/claude-sonnet-5-5",
    choice=ClientChoice(allow=["anthropic/*", "openai/*"], max_price_output=20),
    settable=Settable(
        model=("tenant", "user"),                        # who may save a model choice
        params={"temperature": Param("number", min=0, max=1, scopes=("user",))},
    ),
)
```

- A saved model is checked like a client's pick: against the touchpoint's `ClientChoice` (allow patterns, `requires`, price caps), an admin's `allow`, and whether there's a key for its provider. If a saved model isn't allowed any more (you narrowed the choice, or the model was hidden), it is ignored and the call uses the default; the resolution's `notes` say why. For a touchpoint that uses `ServerChoice`, `Settable(model_allow=[...])` bounds saved choices instead.
- Only the params you declare can be saved, each checked against its `Param` (`number`, `integer`, `boolean`, `choice`, `text`; `min`, `max`, `choices`).
- `Resolution.chosen_by` is `"tenant"` or `"user"` when a saved choice was used, and every call records it.

Saved values apply wherever the caller is known: `agents.run(user=...)`, background runs, touchpoint calls made inside a running agent, and the Django app's views and WebSocket consumer. Elsewhere, such as a task or your own route, say who a call is for with `caller=`. It takes a `Caller`, an `Owner` or a user:

```python
from llm_kit.tools import caller_for

vectors = search.embed(chunks, caller=caller_for(document.owner, tenant=document.workspace))
summary = digest.complete(text, caller=user)
```

Their saved settings, keys and budgets then apply, and the call is recorded with their user and tenant. Passing `config={"configurable": {"__llm_kit_caller": caller}}` does the same. Code that calls a touchpoint with no caller gets your code's settings.

## Your own settings

Register settings that aren't tied to a touchpoint, and read them anywhere:

```python
from llm_kit import scoped
from llm_kit.scoped import Setting

scoped.register(Setting("support.tone", type="choice", choices=["friendly", "formal"], default="friendly",
                        label="Tone", help="How the assistant writes.", scopes=("tenant", "user")))

tone = scoped.value("support.tone", caller)   # the user's, else the tenant's, else the platform's, else the default
```

`caller` is anything that says who is asking: an `Owner`, a `Caller` or a user. Save a value with `scoped.save(caller, "user", "support.tone", "formal")` and remove it with `scoped.clear(...)`; `scoped.can_edit(caller, scope)` says whether they may.

`choices` can be a function `fn(owner) -> [...]` when the options depend on who is asking. Register settings at start-up, in the module that declares your touchpoints (or your Django app's `ready()`).

## Bring your own key

Tenants and users can store their own provider keys, so their calls bill their provider account rather than yours. Turn it on for the scopes you want, in `LLM_KIT` (or `llm_kit.core.setup({...})` outside Django):

```python
LLM_KIT = {
    "BYOK_SCOPES": ("tenant",),            # who may store keys ("tenant", "user")
    "KEY_POLICY": "own_then_platform",     # the default for every touchpoint
}
```

Each touchpoint uses one **key policy**: `Settable(keys=...)`, otherwise `KEY_POLICY`:

| `KeyPolicy` | Whose keys a call uses |
|---|---|
| `PLATFORM_ONLY` (default) | yours only |
| `OWN_ONLY` | only the keys the caller's user or tenant stored. Fallbacks to providers they have no key for are skipped. With no key at all the call raises `NoKey` before contacting anyone, and your keys are never used for them |
| `OWN_THEN_PLATFORM` | the user's keys, then the tenant's, then yours. Each one is a separate attempt, so yours are used when they have no key for that provider, or when theirs fails |
| `TENANT_CHOOSES` | the tenant picks `own_only` or `own_then_platform` with the `keys.policy` setting (default `own_then_platform`) |

```python
from llm_kit import KeyPolicy, Settable, touchpoint

touchpoint("support.chat", default="anthropic/claude-sonnet-5-5", settable=Settable(keys=KeyPolicy.OWN_ONLY))
```

Every call records whose key it used (`key_owner`: `platform`, `tenant` or `user`), for billing and for the monitoring filters. Calls without a caller, and callers whose tenant brought nothing, use your keys unless the policy is `OWN_ONLY`. Local models (Ollama and other keyless providers) need no key under any policy.

Stored keys are encrypted (`ENCRYPTION_KEYS`; the `[crypto]` extra) and are never returned, only a fingerprint (`…3456 1a2b3c4d`). In code:

```python
from llm_kit.core.scoped.service import default_scoped

keys = default_scoped()
keys.add_key(caller, "tenant", "anthropic", secret, label="production", verify=True)   # KeyRefused if the provider refuses it
keys.list_keys(caller, "tenant")
keys.test_key(caller, "tenant", key_id)
keys.remove_key(caller, "tenant", key_id)
```

The Django app's API does the same over HTTP:

```
GET    llm/api/keys/?scope=tenant     {"scope", "editable", "providers": ["anthropic", "openai"], "keys": [{"id", "provider", "label", "fingerprint", "active", "created_at", "works", "checked_at", "check_error"}]}
POST   llm/api/keys/                  {"scope": "tenant", "provider": "anthropic", "key": "sk-...", "label": "production"}
DELETE llm/api/keys/<id>/?scope=tenant
```

Each key can be tested with one tiny call (`test_key`, or `verify=True` when adding it): a few tokens on the cheapest model your touchpoints use for that provider, sent with that key alone. The result is stored on the key (`works`, `checked_at`, `check_error`). A rate limit or quota error still counts as working, because the provider accepted the key. In the Django app's API:

```
POST   llm/api/keys/<id>/test/?scope=tenant
POST   llm/api/keys/   {..., "verify": true}     # test first; a refused key isn't saved (400)
```

Anyone in the scope can list its keys. Adding and removing keys follows `SCOPE_PERMISSIONS`, as for settings.

With Django, the keys template has a **Test** button per key and a "Check it works first" box, on by default, and your admins can test any keys with the **Test the selected keys** action in the admin. The API's `providers` lists the providers your touchpoints call, to fill a dropdown, and the model options in `llm/api/settings/` count the keys the asker brought.

## Budgets

Tenants and users can have their own spending limits, and you decide who sets them: your admins (a plan's limit), a tenant's managers (a cap for each member), or users themselves.

```python
LLM_KIT = {
    "BUDGET_PERIODS": ["day", "month"],          # or {"quarter": "myapp.billing:quarter_start"}
    "BUDGET_EDITORS": {                          # kind of budget -> scopes that may set it
        "tenant": ["platform"],                  # a workspace's total, set by you
        "member": ["platform", "tenant"],        # each member of a workspace, set by you or its managers
        "user": ["user"],                        # a user's own cap
    },
}
```

| Budget scope | Limits |
|---|---|
| `tenant` | everything a workspace's members spend together |
| `member` | each member of a workspace, separately |
| `user` | one user, across workspaces |

A budget has a period, an amount in USD, an optional touchpoint (blank means all of them), and `counts`. Set `counts` to `"platform_keys"` to leave out calls made with keys the tenant or user [brought](#bring-your-own-key), so a plan limit covers only what you pay for. Periods are `day`, `week` (from Monday) and `month` in your time zone, or your own as `{"name": "dotted.path:fn(now) -> start"}`. Only the periods listed in `BUDGET_PERIODS` can be used. No one can set budgets until `BUDGET_EDITORS` says who.

Before every call (`model()`, `complete()`, `embed()`), each budget that applies to the caller is checked against a running total, without a database query per call (see [budgets](agents.md#budgets) for how the total is kept). Once a budget is used up, the call raises `BudgetExceeded`, for example "The workspace budget of $50 is used up ($50.12 spent this month).", and an agent stops with `stopped="budget"`.

In code, set and read them on the `Scoped` service:

```python
budgets = default_scoped()
budgets.set_budget(caller, "member", "day", "2")            # touchpoint=, counts="platform_keys", member=
budgets.list_budgets(caller, "tenant")                      # with spent, remaining and resets_at
budgets.remove_budget(caller, "member", "day")
```

With Django, your admins can set any tenant's or user's budget under **Scoped budgets** in the admin, and the API does the same over HTTP:

```
GET    llm/api/budgets/?scope=tenant
PUT    llm/api/budgets/   {"scope": "member", "period": "day", "amount": "2", "touchpoint": "", "counts": "all"}
DELETE llm/api/budgets/   {"scope": "member", "period": "day"}
```

The API's `GET` returns what a UI needs to show "$3.10 of $10 this month":

```json
{"scope": "tenant", "periods": ["day", "month"], "editable": false,
 "budgets": [{"scope": "tenant", "touchpoint": "", "period": "month", "amount": "10", "counts": "all",
              "spent": "3.1000", "remaining": "6.9000", "resets_at": "2026-12-01T00:00:00+03:00"}]}
```

The budget belongs to the requester's own tenant or user, unless a platform admin names another (see below). `editable` says whether they may change it.

### One member's budget

A tenant's managers can give one member a budget of their own, which replaces the all-members budget for that member: `set_budget(caller, "member", "day", "10", member=user_id)`, or `PUT llm/api/budgets/ {"scope": "member", "member": <user id>, "period": "day", "amount": "10"}` in the Django app. llm-kit has to know who belongs to a tenant, so say how to find out:

```python
LLM_KIT = {"TENANT_MEMBERS": "myapp.tenancy:member_ids"}   # fn(tenant_id) -> users or user ids
```

`GET llm/api/budgets/?scope=member` then also returns `members` (ids, for a picker) and `member_budgets` (`member_overrides(caller)` in code). The budgets template shows members' own budgets and a "For" picker. Without `TENANT_MEMBERS`, only platform admins can set one member's budget.

## Managing other tenants and users

Platform admins (those who may change the `platform` scope) may change every scope. In code, `default_scoped().target(admin, "tenant", 42)` stands for that tenant: pass it as the caller. In the Django app, add `scope_id` to manage a given tenant's or user's settings, keys or budgets from your own staff pages:

```
GET  llm/api/settings/?scope=tenant&scope_id=42
PUT  llm/api/budgets/   {"scope": "tenant", "scope_id": 42, "period": "month", "amount": "500"}
```

```django
{% llm_kit_settings scope="tenant" scope_id=workspace.pk %}
{% llm_kit_budgets scope="tenant" scope_id=workspace.pk %}
```

For anyone else, `scope_id` is refused (403, or a template that shows nothing).

## Who may change what

`LLM_KIT["SCOPE_PERMISSIONS"]` maps a scope to `fn(user, tenant) -> bool`:

```python
LLM_KIT = {"SCOPE_PERMISSIONS": {"tenant": "myapp.permissions:manages_workspace"}}
```

Without a function, the defaults are:

- `platform`: owners with `staff=True` outside Django; in the Django app, users with the `llm_kit.change_scopedsetting` permission (superusers have it). They may change every other scope too.
- `tenant`: nobody. Say who manages a workspace before tenants can save anything.
- `user`: the user themselves.

A setting can also limit its own scopes (`scopes=("user",)`), so even a tenant manager can't save it for the whole tenant.

## The settings API

The JSON API is the Django app's. Include `llm_kit.transport.api.urls` (see [streaming and APIs](streaming.md)), then:

```
GET    llm/api/settings/?scope=user[&touchpoint=support.chat]
PATCH  llm/api/settings/   {"scope": "tenant", "touchpoint": "support.chat", "key": "model", "value": "openai/gpt-5"}
DELETE llm/api/settings/   {"scope": "tenant", "touchpoint": "support.chat", "key": "model"}
```

`GET` returns everything the scope may save, grouped into sections your UI can render as they come:

```json
{
  "scope": "user",
  "editable": true,
  "sections": [
    {"touchpoint": "", "title": "General", "settings": [
      {"key": "support.tone", "type": "choice", "label": "Tone", "value": null,
       "inherited": {"value": "formal", "scope": "tenant"}, "default": "friendly",
       "options": ["friendly", "formal"], "editable": true}
    ]},
    {"touchpoint": "support.chat", "title": "support.chat", "description": "...", "settings": [
      {"key": "model", "type": "model", "value": "openai/gpt-5", "inherited": null,
       "options": [{"value": "anthropic/claude-sonnet-5-5", "label": "Claude Sonnet 5.5",
                    "price_input": "3", "price_output": "15", "context_window": 1000000}]},
      {"key": "param.temperature", "type": "number", "min": 0, "max": 1, "value": 0.3}
    ]}
  ]
}
```

`value` is what this scope saved (null: nothing), and `inherited` is what it gets otherwise. `PATCH` and `DELETE` return the setting's new description. Errors: 400 for a value that isn't allowed, 403 when the requester may not change that scope, and 404 for an unknown setting or a scope the requester doesn't have (no tenant, say). The scope's id always comes from the request, never from the body.

Admins see and edit every saved value under **Scoped settings** in the Django admin.

## Django templates

The same sections as server-rendered forms, for pages you build with Django templates. They post to llm-kit's views (included with `llm_kit.transport.sse.urls`), which save through the same checks as the API and redirect back with a message:

```django
{% load llm_kit %}

<h2>Workspace AI settings</h2>
{% llm_kit_settings scope="tenant" %}
{% llm_kit_keys scope="tenant" %}
{% llm_kit_budgets scope="member" %}

<h2>Mine</h2>
{% llm_kit_settings scope="user" touchpoint="support.chat" %}
```

- The tags need `request` in the template context (`django.template.context_processors.request`) and use the CSRF token. Messages appear if `django.contrib.messages` is installed.
- Someone who may not change a scope sees its values with the inputs disabled. Someone who doesn't have the scope (no tenant, say) sees a short note.
- The HTML is plain and has no classes beyond `llm-kit-*` hooks, so your CSS styles it. To change the markup, override any template in your project: `llm_kit/settings/sections.html`, `section.html`, `setting.html`, `fields/<type>.html` (`text`, `number`, `integer`, `boolean`, `choice`, `model`), `keys.html` and `budgets.html`.

The example project's `/settings/` page (`example/chat/templates/chat/settings.html`) uses all three tags, with a stylesheet of about 30 lines.
