---
description: Who may use a thread - users, anonymous visitors, keys your code chose, staff - and how tenants are isolated, in any Python app and in the Django app.
---

# Access control

A thread belongs to a **user**, an anonymous **visitor**, a **key your code chose**, or **nobody** (made by code). The rules below are the same in any Python app and in the Django app; only where the owner comes from differs.

- With `REQUIRE_AUTH: True` (the default), only signed-in users may use threads, and users see only their own.
- With `REQUIRE_AUTH: False`, visitors may chat too. Their threads are tied to a visitor id, so other visitors can't use them even if they know the thread id.
- When a visitor signs in, their threads can move to their account.
- Staff may open threads that have no user (visitor, keyed or code threads), to inspect them; never another user's.
- A thread stamped with a tenant is refused to owners in another tenant. The same tenant scopes [model tools](tools.md) and is recorded on every call.

## Who the owner is

In code, the owner is an `Owner` you build from what your app knows; `Threads` applies the rules:

```python
from llm_kit.core.threads import NotAllowed, Owner, Threads

threads = Threads()                                   # in memory; Threads(MyThreadStore()) for your database
me = Owner(user=user_id, tenant=shop_id)              # visitor=..., staff=True as needed

thread = threads.create("support", me)
threads.get(thread.thread_id, Owner(user=other_id))   # NotAllowed
threads.adopt(visitor_id, me)                         # a visitor signed in: their threads are now theirs
```

`llm_kit.core.threads.NOBODY` is the owner of threads made by code. See [Threads](without-django.md#threads) for the store interface.

**With Django**, the owner comes from the request, and threads are `Thread` rows:

- Every endpoint needs a signed-in user unless `REQUIRE_AUTH` is off. A visitor's id is random and kept in their session data. Over WebSocket this needs `SessionMiddlewareStack` and a session started by an earlier page load.
- When a visitor signs in, their threads move to their account (`ADOPT_SESSION_THREADS`, on by default). Django rotates the session key at login but keeps the session data, which is why the id lives in the data. Call `llm_kit.runtime.access.adopt_session_threads(request, user)` yourself if you sign users in some other way.
- Staff are users with `is_staff`.
- With `TENANT_RESOLVER` (a dotted path to `fn(user) -> tenant`), new threads are stamped with the user's tenant.

## Users in several tenants

In code, the tenant is the one you put in the `Owner`, so pick it per request as you like.

In the Django app, when a user belongs to several workspaces and the client picks one per request (a header, a URL argument, the session), give the resolver a `request` or `scope` parameter. llm-kit passes the Django (or DRF) request from the HTTP views, and the Channels scope from the WebSocket consumer. Outside a request (`agents.run` from a task), both are `None`:

```python
from django.core.exceptions import PermissionDenied


def workspace_for(user, request=None, scope=None):
    if request is not None:
        picked = request.headers.get("X-Workspace-Id")
    elif scope is not None:
        picked = dict(scope["headers"]).get(b"x-workspace-id", b"").decode()
    else:
        picked = None
    if not picked:
        return user.default_workspace_id
    if not Membership.objects.filter(user=user, workspace_id=picked).exists():
        raise PermissionDenied("Not a member of that workspace.")
    return int(picked)
```

The tenant it returns stamps new threads, limits which threads are listed and opened, scopes model tools and is recorded on calls and runs. Raising `PermissionDenied` refuses the request: 403 from the SSE and API views, and close code 4403 from the WebSocket consumer. A resolver that takes only `user` keeps working.

## Threads your code keys

For conversations that belong to something other than a signed-in user (a WhatsApp number, a ticket, a job). Clients can never pick or look up a key; only your code can:

```python
from llm_kit import agents

thread = threads.open("support.assistant", key=f"whatsapp:{jid}", tenant=business_id)  # get or create
result = agents.run("support.assistant", text, thread=thread)   # the thread supplies the tenant
```

With Django, `llm_kit.runtime.threads.open_thread(graph, key=..., user=None, tenant=None, title="")` does the same and returns a `Thread` (`aopen_thread` is the async form). 

Keys are unique per tenant.

## Model choice is access control too

A client's `"model"` is checked against the graph's [touchpoint](touchpoints.md) policy. With `ServerChoice` (the default) it is ignored or rejected; with `ClientChoice` it must match the allowed patterns, capabilities and price caps, and have an API key.
