---
description: Tools behind permissions, in one catalogue filtered per caller; with Django, tools generated from your models with AgentAccess, scoped to the caller's rows, with approval proposals.
---

# Model tools

Tools live in one catalogue, each behind a permission. Every run gets only the tools its caller may use, and a tool reads who the caller is from the run, never from the model.

- **Hand-written tools** that you register work in any Python app.
- **Tools generated from your Django models** (`find_<plural>`, `save_<name>`) need the Django app: see [Tools from your Django models](#tools-from-your-django-models).

## Registering tools

Register a tool with a permission, in a module your app imports at start-up. In a Django project, the app imports each installed app's `agent_tools.py` for you.

```python
import functools

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from llm_kit import tools

@functools.partial(tools.register, permission="crm.view_lead", category="crm",
                   guidance="- Score a lead with lead_score before suggesting a follow-up.")
@tool
def lead_score(lead_id: int, config: RunnableConfig) -> str:
    """Score a lead."""
    caller = tools.caller_from(config)          # set by the server, never by the model
    return score(lead_id, org=caller.tenant_id)

tools.register(site_search, permission=tools.PUBLIC, category="site")         # anyone: visitors, and runs with no user
tools.register(read_page, permission=tools.AUTHENTICATED, timeout=30)         # each call may take 30 s (default TOOL_TIMEOUT)
```

`register` takes a LangChain tool or a plain function. Report a failure by raising `langchain_core.tools.ToolException` (see [failures](agents.md#tools)).

## Permissions

A tool's `permission` is one of:

- A named permission such as `"crm.view_lead"`. It is checked with the user's `has_perm`, so a Django user's permissions apply. For a user without `has_perm` (a user id, for example), it is checked with the function you give `tools.set_permission_check(fn(user, permission) -> bool)`. Without either, it is refused.
- `tools.AUTHENTICATED`: any signed-in user.
- `tools.PUBLIC`: anyone, including anonymous visitors and runs with no user. Use it only for tools that read public data.
- A function that takes the user.

Permissions are checked when tools are listed or bound, and again on every call. Anonymous users get no tools, except public ones.

```python
tools.set_permission_check(lambda user, permission: permission in roles_of(user))   # users without has_perm
```

## Using the tools

```python
from llm_kit import tools

llm.bind_tools(tools.for_user(user))               # what this user may use, bound to them
ToolNode(tools.all_tools())                        # in a graph built once: each call reads the run's caller
llm.bind_tools(tools.for_config(config))           # inside a node: the caller the server put in config
system_prompt += tools.guidance(bound_tools)       # one usage line per tool
```

`for_user(user, tenant=...)` takes the user and their tenant. `user` can also be an `Owner` (`from llm_kit.core.threads import Owner`) that carries both. With Django, `user` is usually a user object and the tenant defaults to `TENANT_RESOLVER(user)`; elsewhere it is a user id or your own user object. `entries_for(user)` returns the catalogue entries instead of tools, and `catalogue()` lists every entry.

[Agents](agents.md) take `tools=tools.select(names=..., categories=..., kinds=...)` (kinds: `"custom"` for hand-written tools; with Django also `"find"` and `"save"`), or tool names, and do this for you.

## The caller is set by the server

A run carries its caller, a `Caller(user, tenant)`, in the run config: `tools.caller_from(config)` reads it, and `tools.caller_for(user, tenant)` makes one. Clients can't set it (every client-sent `configurable` key starting with `__` is dropped), it is never written to checkpoints, and a tool with no caller refuses to run.

Who sets it:

- `agents.run(..., user=, tenant=)`, background runs and wakes, for the owner they run for.
- With Django, llm-kit's views. The tenant comes from `TENANT_RESOLVER(user)` (which may also take the [request](access.md#users-in-several-tenants)).
- Elsewhere, `RunServer` for the owner you pass it (see [Streaming to a client](without-django.md#streaming-to-a-client)), and `caller=` on `agents.run`. For a graph of your own, tools that aren't bound to a caller (`tools.all_tools()`) read it from the config: see [Tools](without-django.md#tools).

## Tools from your Django models

This part needs the Django app. Declare what agents may see on a model, and llm-kit generates the tools:

- `find_<plural>`: search, filter, page, or look up by id.
- `save_<name>`: create, or update by id. Only if the model allows writes.

There are no delete tools. Generated tools join the same catalogue as hand-written ones, and `select(kinds=["find"])` picks the read-only ones.

### Declaring access

```python
class Invoice(models.Model):
    ...
    class AgentAccess:
        description = "invoices we sent to customers"
        fields = ["number", "customer", "total", "status", "issued_on"]   # nothing else is shown
        search_fields = ["number", "customer__name"]
        filter_fields = ["status", "issued_on", "customer"]              # dates get _from / _to
        tenant_field = "organisation"     # whose rows: owner_field, tenant_field, agent_queryset, or unscoped = "why"
        writes = "direct"                 # "none" | "direct" | "approval"
        writable_fields = ["total", "customer", "issued_on"]
        approval_fields = ["status"]      # proposed by the agent, applied when a person approves
```

Every model must say whose rows a caller sees: `owner_field`, `tenant_field`, an `agent_queryset(queryset, caller)` function that returns a narrowed queryset, or `unscoped = "reason"` to make the choice explicit.

For models you can't edit (third-party apps, `User`), put the same options in `<app>/agent_tools.py`:

```python
from llm_kit import tools

tools.expose(User, fields=["username", "first_name"], owner_field="pk", name="account", plural="accounts")
```

### Scoping

- Every query and write is limited to the caller's rows.
- On create, the owner and tenant are filled in by the server.
- A writable link (foreign key) only accepts rows the caller can see.
- A write that would move a row out of the caller's scope is rolled back.

### Model permissions

- Django's view/add/change permissions by default; set `permission` / `write_permission` to override.
- Generated tools can't be public.

### Approvals

- `writes = "approval"`, or a change to any of `approval_fields`, creates a `ToolProposal` instead of writing.
- `tools.pending_for(user)`, `tools.approve(p, by=user)` and `tools.reject(p, by=user, reason=...)`, plus admin actions and the JSON API.
- Approving refuses if the record changed since it was proposed.
- Signals: `proposal_created`, `proposal_decided`.

### Refused at startup

- Fields that look like secrets (password, token, api_key…), binary or vector columns.
- Writable links to users or file fields.
- Fields like `status`/`is_active` as direct writes (use `approval_fields`).
- Creates that would miss a required field.
- A model with no declared scope.
- Duplicate tool names.

`paused = "why"` keeps a declaration checked but hidden.

## Inspecting tools

- `tools.catalogue()` lists every tool, and `tools.entries_for(user)` the ones a user may use.
- With Django:
    - `GET /llm/api/tools/` lists the current user's tools with their JSON schemas.
    - `GET /llm/api/tools/proposals/`, and `POST .../<id>/approve/` or `.../<id>/reject/`.
    - `python manage.py llm_kit_tools [--user name]`.
- Tool calls are recorded like everything else (*Tool calls* in the Django admin).
