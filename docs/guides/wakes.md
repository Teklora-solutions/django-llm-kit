---
description: Agents that start work on their own, on a schedule, when another run finishes, when your code says so, or with Django when a model is saved or a webhook arrives. Each event is logged, deduplicated, limited and kept from looping.
---

# Waking agents

So far an agent works when someone asks it to: a chat message, an API call, `agents.run(...)`. A **wake** lets it start on its own: *when this happens, give this agent this task.* With wakes you can build an agent that does a job without being asked, an "autonomous employee": a clerk that checks every new invoice, chases late payers every morning and answers a supplier's webhook, while a reviewer reads what the clerk did.

A wake starts the agent as a [background run](streaming.md#background-runs), so everything those have still applies: the executor (`RUN_EXECUTOR`), the per-thread queue, [interrupts](streaming.md#human-in-the-loop) that wait for a person's approval, budgets, watching and cancelling.

Wakes work in any Python app. With Django, they also start from model saves, signals and webhooks ([below](#model-saves-signals-and-webhooks)), and their log and state are in the database and the admin. Settings on this page are `LLM_KIT` keys: `LLM_KIT = {...}` in a Django project's settings, `llm_kit.core.setup({...})` elsewhere.

Outside Django, install a `Wakes` engine on your `Background` at start-up, so that wakes start runs there and hear when they finish (`after`, and pausing after failures): see [Wakes](without-django.md#wakes). Its events and state are kept in memory unless you give it a store.

## Declaring a wake

Put wakes next to your agents, in a module your app imports at start-up. In a Django project, the app imports each installed app's `agents.py` and `wakes.py` for you, and a wake whose agent or graph doesn't exist stops start-up with an error.

```python
# billing/agents.py
from llm_kit import agent, wakes
from llm_kit.wakes import after, cron, every

agent("billing.clerk", description="Checks invoices and chases payments.", touchpoint="billing.clerk", tools=...)

wakes.wake(
    "billing.morning-round",
    agent="billing.clerk",
    when=cron("0 9 * * mon-fri", tz="Africa/Nairobi"),
    task="Chase invoices more than 7 days overdue. Today is {date}.",
    act_as="billing-bot",
)

wakes.wake(
    "billing.new-invoice",
    agent="billing.clerk",
    when=wakes.Source(),                      # fired from your code: see "Your own triggers"
    task="Check invoice {data[pk]} for mistakes before it is sent.",
    act_as="billing-bot",
)
```

| argument | default | |
|---|---|---|
| `agent` / `graph` | one of them | what runs; a graph gets the task as its `message` |
| `when` | required | a source, or a list of them ([below](#sources)) |
| `task` | required | a template (`{data[...]}`, `{event.source}`, `{date}`, `{now}`) or `fn(event) -> str`; returning `None` or `""` means *not this time* |
| `thread` | `"standing"` | `"standing"`: one thread for this wake (per user and tenant), so the agent keeps its history from one wake to the next; `"new"`: a fresh thread each time; `fn(event) -> key`: the thread with that [external key](access.md#threads-your-code-keys), e.g. `lambda e: f"customer:{e.data['customer']}"` |
| `busy` | `"queue"` | the thread already has a run, or is waiting for a person's answer: `"queue"` (wait its turn) or `"skip"` (drop this event; right for "check X" jobs) |
| `act_as` | `None` | the user the run acts for, or `fn(event) -> user`. With Django, a user or a username; elsewhere a user id. Their budgets and tool access apply |
| `tenant` | `None` | a tenant or `fn(event) -> tenant`; with Django, otherwise `TENANT_RESOLVER` for `act_as` |
| `for_each` | `None` | `fn(event) -> targets`: [fan out](#one-run-per-user-or-tenant), one run per user, `(user, tenant)` pair or `Owner` |
| `context` | `None` | a dict or `fn(event) -> dict` of server-set facts for [run hooks](graphs.md#run-hooks) and tools |
| `budget` | `None` | USD per day across the runs this wake started; past it, it starts no more until tomorrow |
| `limit` | `None` | at most this many runs started per window: `"10/h"`, `"100/d"`, `"3/15m"` |
| `model` | `None` | a model for the run (as `agents.start(..., model=)`) |
| `enabled` | `True` | `False` declares it switched off; its events are logged as `paused` |

!!! warning "A wake without `act_as` has no user"
    Its runs act for nobody, so only the tenant's daily budget applies, and with no tenant **no budget applies at all**. Give such wakes a `budget`, or an `act_as` user.

Re-declaring a name replaces the wake and disconnects its old sources. `wakes.remove(name)` forgets one, `wakes.get_wake(name)` and `wakes.all_wakes()` list them. With Django, `manage.py llm_kit_agents` lists each agent's wakes.

You can also list them with the agent. `wakes.Wake(when, task, name=None, **options)` takes `wake()`'s arguments except `agent`/`graph`:

```python
agent(
    "billing.clerk",
    description="Checks invoices and chases payments.",
    touchpoint="billing.clerk",
    wakes=[
        wakes.Wake(cron("0 9 * * mon-fri"), "Do the morning round.", name="billing.morning", act_as="billing-bot"),
        wakes.Wake(every("1h"), "Look for payments that came in.", name="billing.hourly", act_as="billing-bot"),
    ],
)
```

A wake without a `name` is called `<agent>.wake-<n>`; name them, so reordering the list doesn't rename them (their state and log go by name). Wakes dropped from the list are removed when the agent is declared again.

## Sources

| source | fires when | `event.data` |
|---|---|---|
| `every("15m", start=None, catch_up="latest")` | every interval: `"30s"`, `"15m"`, `"2h"`, `"1d"`, `"1w"` or a `timedelta`, on its boundaries (`every("1h")` is on the hour, UTC) or counted from `start` | `{"slot"}` |
| `cron("0 9 * * mon-fri", tz=None, catch_up="latest")` | a cron line, in `tz` (default: Django's `TIME_ZONE`; elsewhere UTC unless you call `wakes.set_default_timezone(...)`). Needs `pip install "django-llm-kit[cron]"` | `{"slot"}` |
| `at(datetime)` | once (a naive datetime is read in the same default time zone) | `{"slot"}` |
| `after("agent.or.graph", status=("done",))` / `after(wake="name")` | a background run of that agent (or one that wake started) finished | `run_id`, `graph`, `status`, `thread_id`, `error`, `summary` (its last answer) |
| `wakes.Source()`, or a `Source` of yours | your code calls `fire`, or your source pushes an event ([below](#your-own-triggers)) | what you pass |
| a `PollSource` of yours | the ticker asks it for new items ([below](#your-own-triggers)) | what it yields |
| `on_save`, `on_delete`, `on_signal`, `on_webhook` | with Django: a model is saved or deleted, a signal is sent, a webhook arrives ([below](#model-saves-signals-and-webhooks)) | |

Keep `data` small: ids and the few fields the task needs, not whole records. It is capped at 16 KB.

### Schedules and the ticker

Schedules (`every`, `cron`, `at`) and poll sources are fired by the **ticker**: `wakes.tick()`. Call it every minute, from cron, a scheduler or a loop in a worker.

With Django, it is a command and a task:

```bash
python manage.py llm_kit_wake               # one tick, from cron: * * * * *
python manage.py llm_kit_wake --loop 60     # or a small worker that ticks every 60 s
```

```python
CELERY_BEAT_SCHEDULE = {"llm-kit-wakes": {"task": "llm_kit.wake_tick", "schedule": 60}}
# Django-Q2:
schedule("llm_kit.wakes.tasks.run_wake_tick", schedule_type="I", minutes=1)
```

The ticker:

- **A new wake counts from now.** The first tick after a deploy records where the schedule starts; it never fires a backlog.
- **Each slot fires once.** Several tickers can run at once (outside Django, when they share the `Wakes` store): each wake's due slots are claimed by one of them, and a slot's key is its time.
- **Missed slots.** When the ticker was down, `catch_up` decides: `"latest"` (default) fires once for the newest missed slot, `"none"` skips them (only a slot less than `WAKE_LATE_AFTER` seconds late fires), `"all"` fires each one, at most the newest 10.
- **Is it running?** With Django, `llm_kit_status` reports wakes that need the ticker when it hasn't run for three times `WAKE_TICK_EVERY`.

With Django, an admin can replace a wake's schedule without a deploy: *LLM Kit → Wake states*, *schedule override* (`every 15m`, or a cron line). Blank goes back to the code's.

### Chaining agents

```python
wakes.wake(
    "billing.review",
    agent="billing.manager",
    when=after("billing.clerk"),
    task="Review what the clerk just did and correct anything wrong:\n\n{data[summary]}",
    budget=2,
)
```

Wakes that wake each other (A after B, B after A) would never stop. Each run a wake starts carries its depth, `after` passes it on plus one, and an event deeper than `WAKE_MAX_DEPTH` (default 3) is refused.

### Your own triggers

Anything can wake an agent with `fire`:

```python
from llm_kit import wakes

wakes.wake("support.inbox", agent="support.agent", when=wakes.Source(), task="A customer wrote:\n\n{data[text]}",
           thread=lambda e: f"email:{e.data['sender']}")

# in your queue consumer, your web route, a command...
wakes.fire("support.inbox", {"sender": msg.sender, "text": msg.body[:4000]}, key=msg.message_id)
await wakes.afire(...)
```

`when=wakes.Source()` declares a wake that only `fire` reaches. `key` makes repeats harmless: a second event with the same key for the same wake is dropped and `fire` returns `None`.

**Something that pushes events** (a message bus, a socket): subclass `Source`. `connect(fire)` is called when the wake is declared, and `disconnect()` when it is replaced or removed. `fire` takes `data`, `key`, `at` and `depth`, and never raises into your code.

```python
class RedisChannel(wakes.Source):
    kind = "redis"

    def __init__(self, channel):
        self.channel = channel

    def connect(self, fire):
        subscribe(self.channel, lambda msg: fire(data={"text": msg.text}, key=msg.id))
```

**Something you have to go and look at** (a mailbox, a partner's API, a folder): subclass `PollSource`. The ticker calls `poll(since)` every `every`, with when it last looked (`None` the first time), and each item it yields wakes the agent once:

```python
class UnreadMail(wakes.PollSource):
    kind = "mail"
    every = "5m"

    def poll(self, since):
        for msg in mailbox.unread(since=since):
            yield {"from": msg.sender, "subject": msg.subject}, msg.message_id   # (data, key), or just data

wakes.wake("support.mail", agent="support.agent", when=UnreadMail(), task="Answer: {data[subject]}")
```

A poll that raises is recorded on the wake and counts as a failure. A wake has at most one `PollSource`.

## Model saves, signals and webhooks

These sources need the Django app (`from llm_kit.wakes import on_save, on_delete, on_signal, on_webhook`). Elsewhere, call `wakes.fire` from your own hooks and routes, or write a `Source`.

| source | fires when | `event.data` |
|---|---|---|
| `on_save(Model, created=None, when=fn(obj), data=fn(obj), key=fn(obj))` | an instance is saved; `created=True` only new ones, `False` only changes | `{"model", "pk", "created"}`, or what `data` returns |
| `on_delete(Model, when=, data=, key=)` | an instance is deleted (read before it's gone) | `{"model", "pk"}`, or `data` |
| `on_signal(signal, sender=None, when=, data=, key=)` | any Django signal, yours included; the callables get the signal's keyword arguments | what `data` returns |
| `on_webhook("slug", data=fn(body, request))` | a signed `POST llm/wakes/<slug>/` ([below](#webhooks)) | the JSON body, or what `data` returns |

```python
from llm_kit.wakes import on_save

from billing.models import Invoice

wakes.wake(
    "billing.new-invoice",
    agent="billing.clerk",
    when=on_save(Invoice, created=True),
    task="Check invoice {data[pk]} for mistakes before it is sent.",
    act_as="billing-bot",
)
```

Model and signal sources work out the event when it happens, then fire **after the transaction commits**: a save that is rolled back wakes nothing. A wake that fails never breaks the save or the code that sent the signal. The error goes to the log and to the [wake log](#the-wake-log). (Inside a test wrapped in a transaction, such as Django's `TestCase`, nothing commits, so nothing fires. Use `TransactionTestCase` or call `fire()`.)

### Webhooks

```python
wakes.wake(
    "support.inbox",
    agent="support.agent",
    when=on_webhook("helpdesk", data=lambda body, request: {"from": body["from"], "text": body["text"][:4000]}),
    task="A customer wrote:\n\n{data[text]}",
    thread=lambda e: f"email:{e.data['from']}",
)
```

```python
# settings.py: how its requests are checked. Secrets belong here, never in the declaration.
LLM_KIT = {
    "WAKE_WEBHOOKS": {
        "helpdesk": {"verify": "standard", "secret": "whsec_..."},                       # Standard Webhooks / Svix
        "shop": {"verify": "hmac", "header": "X-Shop-Signature", "secret": "...", "id": "event.id"},
        "partner": {"verify": "myapp.hooks:verify"},                                       # fn(request, config) -> bool
    },
}
```

The view is `POST llm/wakes/<slug>/` in `llm_kit.transport.sse.urls`. The event's key, which drops a redelivered request, is at `id` in the body (a dotted path) or the `webhook-id` header. Answers:

| status | |
|---|---|
| 202 | accepted: `{"events": [{"wake", "event", "outcome"}]}` |
| 200 | seen before (same key): nothing started |
| 400 | not a JSON object |
| 401 | the signature check failed |
| 404 | no `WAKE_WEBHOOKS` entry for the slug, or no wake listening on it |
| 413 | the body is over `WAKE_WEBHOOK_MAX_BYTES`, or its data over 16 KB (use `data=` to keep only what the task needs) |

`data=` returning `None` ignores the request (an event type you don't care about). System checks: `llm_kit.E004` when a wake listens on a slug without a usable entry, `llm_kit.W007` when an entry has no wake.

## One run per user or tenant

`for_each` turns one event into one run per target, each acting for its own user and tenant, in its own standing thread:

```python
wakes.wake(
    "crm.weekly-digest",
    agent="crm.assistant",
    when=cron("0 8 * * mon"),
    task="Write my weekly digest: deals that moved, customers who went quiet.",
    for_each=lambda event: digest_subscribers(),   # users (Django) or user ids, (user, tenant) pairs, or Owners
    budget=20,
    limit="500/d",
)
```

The event's wake-log row is `fanned_out`, with one row under it per target (with Django, `WakeLog.targets`). `budget` and `limit` count every run the wake starts, across all its targets.

## Keeping it in check

- **`budget`**: USD per day across the wake's runs (and their subagents), from the recorded runs. Over it, events are `refused` until tomorrow. `wakes.spent_today(name)` is what it has spent.
- **`limit`**: runs started per window. Over it, events are logged as `limited`.
- **Failures in a row pause it.** An event that fails, or a run it started that ends in `error` or `lost`, counts as a failure; a run that ends `done` (or waiting at an interrupt) resets the count. At `WAKE_PAUSE_AFTER` (default 5) in a row, the wake is paused. `wakes.resume(name)` switches it back on once fixed and resets the count; `wakes.pause(name, reason)` pauses one yourself. You hear about a pause:
    - outside Django, through the functions you give `Wakes(on_paused=[...])` (`wake`, `state`, `reason`);
    - with Django, through the `llm_kit.wakes.wake_paused` signal (the same arguments), `llm_kit_status`, and an [alert rule](monitoring.md#alerts) of kind `wake_paused`. *Resume* is also in the admin.
- **Loops** stop at `WAKE_MAX_DEPTH`.
- **Approval**: an agent whose tools need a person's approval stops at an [interrupt](streaming.md#human-in-the-loop). A wake treats a thread stopped at a question as busy: with `busy="queue"` the next run waits until a person has answered (it never starts over the question), with `"skip"` the event is dropped.

## What it costs

Every model call and run a woken run makes is recorded with the tag `{"wake": name}`, so your [recording](observability.md) sinks can split spend by wake. With Django, [monitoring](monitoring.md) does it for you:

```python
from llm_kit import monitoring

monitoring.breakdown(by="wake", period="7d")       # per wake: calls, errors, cost, tokens, p95 (None: not woken)
monitoring.summary(wake="billing.morning", period="30d")
monitoring.timeseries("cost", bucket="day", group_by="wake")
monitoring.top(by="wake", metric="cost")
```

The same in the JSON API (`/llm/api/monitoring/breakdown/?by=wake`, `?wake=billing.morning` on every endpoint). The admin dashboard shows a *By wake* table once anything was woken.

## The wake log

Every event that reaches a wake is kept in the wake log: with Django, a `WakeLog` row (*LLM Kit → Wake logs* in the admin); elsewhere, a record in the `Wakes` engine's store. `fire` returns it. It records what happened, the run it started, or why it didn't:

| outcome | |
|---|---|
| `started` / `queued` | a run was started, or is waiting its turn on the thread |
| `fanned_out` | `for_each`: see the rows under it |
| `skipped_busy` | `busy="skip"` and the thread had a run or an unanswered question |
| `skipped_task` | the task came out empty |
| `paused` | the wake is switched off, in code or in the admin |
| `limited` | over its `limit` |
| `refused` | over its budget or the user's/tenant's, too deep in a chain, `act_as` isn't a user, the task template needs data the event doesn't have... (`error` says which) |
| `error` | something unexpected; the traceback is in the log |

The run itself has `context["wake"]`, `context["wake_event"]` (the log entry's id) and `context["wake_depth"]`, so run hooks and tools can tell a woken run from a person's (`llm_kit.core.hooks.context_of(config)`).

With Django, `llm_kit_prune` deletes old rows with the calls (`--calls`), and *LLM Kit → Wake states* lists every declared wake: what it runs, when, its next slot, last outcome and failures. Actions: **Fire now**, **Pause**, **Resume**.

## Recipe: an autonomous employee

An agent that works a desk on its own is an agent, a few wakes, a standing thread and limits:

```python
# billing/agents.py
from llm_kit import agent, tools, wakes
from llm_kit.wakes import after, cron

agent(
    "billing.clerk",
    description="Runs the billing desk: checks invoices, chases payments, answers the payment provider.",
    touchpoint="billing.clerk",
    prompt="You are the billing clerk for {tenant}. Today is {date}. Note what you did in one line at the end.",
    tools=tools.select(categories=["billing"]),        # sending a reminder needs approval: an interrupt
)

common = {"agent": "billing.clerk", "act_as": "billing-bot", "budget": 5}   # one desk, one thread, $5 a day

wakes.wake("billing.morning", when=cron("0 9 * * mon-fri"), task="Do the morning round.", **common)
wakes.wake("billing.new-invoice", when=wakes.Source(),             # fire() where invoices are created
           task="Check invoice {data[pk]} before it is sent.", limit="60/h", **common)
wakes.wake("billing.provider", when=wakes.Source(),                # fire() from the provider's webhook route
           task="The payment provider says: {data[type]} for invoice {data[invoice]}.", **common)

agent("billing.manager", description="Reviews the clerk's work.", touchpoint="billing.manager", tools=...)
wakes.wake("billing.review", agent="billing.manager", when=after("billing.clerk"),
           task="Check this and fix anything wrong:\n\n{data[summary]}", act_as="billing-bot", budget=2)
```

With Django, `on_save(Invoice, created=True)` and `on_webhook("payments")` can take the place of the two `fire` calls.

1. **One desk.** Every wake of the clerk uses the standing thread of `billing-bot`, so the clerk remembers this morning's round when the webhook comes in, and works through them one at a time (`busy="queue"`).
2. **Its own identity.** `billing-bot` is a real user (with Django, a username) with only the permissions the clerk needs. Its [tools](tools.md) see what that user may see.
3. **Approval** for anything that leaves the building: the reminder tool needs a person's approval, so the run stops at an interrupt and the desk waits.
4. **Limits**: `budget` per wake, the bot's own [daily budget](agents.md#budgets), `limit` for the noisy source, and auto-pause when it keeps failing.
5. **Running it**: a worker executor, the ticker every minute, and word of a paused wake to the team's channel.

## Deployment

- Use a worker executor for agents that wake on their own: with Django, `RUN_EXECUTOR="celery"` or `"django_q"`; elsewhere, your task queue (see [Background runs](without-django.md#background-runs)). With the default `"thread"`, a run is lost when the process restarts, and nobody is watching to notice (with Django, system check `llm_kit.W006`).
- Run the ticker every minute if you have schedules or poll sources.
- Outside Django with several processes or tickers, give `Wakes` a shared store (see [Wakes](without-django.md#wakes)).
- Tell someone when a wake is paused: `on_paused`, or with Django an alert rule of kind `wake_paused`, and run `llm_kit_status` in your health checks.
