---
description: Declare agents and subagents in code; one harness runs them all, with delegation, limits, history windows, deferred tools and a recorded run tree.
---

# Agents and subagents

One harness runs every agent. An agent is a declaration: its model (a [touchpoint](touchpoints.md)), its prompt and its tools. A subagent is the same harness with a different declaration, the way Claude Code's subagents are Claude Code with another model, prompt and tool set.

Agents work in any Python app. Settings on this page are `LLM_KIT` keys: `LLM_KIT = {...}` in a Django project's settings, `llm_kit.core.setup({...})` elsewhere (see [Outside Django](without-django.md#set-up)). What only the Django app does is marked as such.

## Declaring agents

Declare agents in a module your app imports at start-up. In a Django project, the app imports each installed app's `agents.py` for you.

```python
# crm/agents.py
from llm_kit import agent, tools

agent(
    "crm.assistant",
    description="Answers staff questions about customers and invoices.",
    touchpoint="crm.assistant",                       # model policy, client choice, fallbacks, overrides
    prompt="You help {user}. Today is {date}.",       # template ({date} {now} {user} {tenant} {agent}) or fn(ctx)
    tools=[current_time, tools.select(categories=["crm"])],
    subagents=["crm.researcher"],
    max_steps=12,
)

agent(
    "crm.researcher",
    description="Looks through invoices to answer one question; reports facts with ids. Changes nothing.",
    touchpoint="crm.cheap",                           # another model
    prompt="Answer the task from the records. Quote ids.",
    tools=tools.select(kinds=["find"]),               # read-only
    output=ResearchReport,                            # optional pydantic shape for the answer
)

@agent.code("crm.weekly_report", description="Builds the weekly report.", subagents=["crm.researcher"])
def weekly_report(task, ctx):                         # Python instead of a model loop
    facts = ctx.run("crm.researcher", "What was invoiced this week?")
    return facts.output
```

A code agent can return text, a dict or a Pydantic model. When it returns a model, `result.output` is a validated instance, just as with a model agent's `output=`. The checkpoint keeps the answer as JSON plus the model's import path, so define the class at module level; a class defined inside a function comes back as a dict.

The `description` is what a parent agent sees when it decides whom to hand work to, so write it for the model. When a model can't produce native structured output, the fallback prompt includes the schema's field names and types, so its reply can still be parsed into `output=`.

## Running agents

**From code:**

```python
from llm_kit import agents

result = agents.run("crm.researcher", "Which invoices are overdue?", user=user, tenant=org)
result.text, result.output, result.steps, result.stopped   # plus input/output/cached token counts

result = await agents.arun(...)                 # async

run = agents.start("crm.researcher", "Audit last month's invoices", user=user)
async for event in agents.watch(run):           # a snapshot, then live events (after=n: from seq n)
    ...
```

`user` and `tenant` say whom the run is for: its tools, saved settings, keys and budgets are theirs. With Django, `user` is a user object. Elsewhere it is a user id (or your own user object), or pass `caller=Owner(user=..., tenant=...)` (`from llm_kit.core.threads import Owner`).

`agents.start` runs the agent [in the background](streaming.md#background-runs), on a new thread unless you pass `thread=`. It returns at once, keeps going without the request, and can be watched or cancelled from anywhere.

- Pass `thread=` (a `Thread`) or `thread_id=` to continue a conversation.
- Without either, the run is **throwaway**: it and its subagents keep their state in memory, never in the checkpointer's database, and it is freed when the run ends. The recorded calls and runs are kept. This also means a throwaway run works inside a test transaction (Django's `TestCase`).
- For threads your code owns (a WhatsApp number, a ticket), see [keyed threads](access.md#threads-your-code-keys).
- `retry=` sets how long this run's model calls wait out a short rate limit (see [rate limits and fallbacks](touchpoints.md#rate-limits-and-fallbacks)).

**Streaming:** with Django, `agents.stream(...)` is an async iterator of `token` / `message` / `update` / `end` / `error` events. Elsewhere, stream to a client with `RunServer` (see [Streaming to a client](without-django.md#streaming-to-a-client)), or start the run with `agents.start` and `agents.watch` it. Synchronous code (a sync view, a Django-Q/RQ/Celery task) has `agents.stream_sync(...)` and `agents.watch_sync(run)` (also `background.watch_sync`): the same events, produced on a loop thread to the side, so no event-loop bridging is needed. Closing a `stream_sync` iterator closes its stream; a background run a watcher walks away from keeps going.

When a run stops early (`result.ok` is false), `result.text` is only what the model said before stopping -- empty if it said nothing -- never the harness's `(Stopped: ...)` note (that note stays in the thread for the model's next turn); `result.stopped` says why. A paused agent is the exception: its text is the pause reason. `result.cached_tokens` counts the run's cache-read input tokens, as the recorded calls' `cache_read_tokens` do.

**Over HTTP:** every agent is a graph by its name. With Django, `POST /llm/stream/` with `{"graph": "crm.assistant", "message": "…"}`, threads, the WebSocket and the model picker work without listing the agent in `GRAPHS`. Elsewhere, `RunServer` runs agents by name too.

**Inside another agent's run, with Django** (from a tool, a code agent, or an orchestrator they call), `agents.run` **joins that request** instead of starting a new one:

- it acts for the same caller, unless you pass `user=` or `tenant=`;
- it shares the request's limits (depth, timeout and budget; it doesn't use up a hand-off, because your code chose it, not the model — the same goes for a code agent's `ctx.run()`/`ctx.arun()`);
- it runs on its own thread under the parent's, `<thread>/<agent>/<id>`;
- it is recorded as a subagent run in the request's tree, so the request's cost includes it;
- its messages stream to the client like a subagent's.

Pass `join=False` to start a separate request. `agents.stream` always starts one. Outside Django, `agents.run` always starts a separate request; a code agent's `ctx.run(...)` and the `delegate` tool run subagents inside the request in both.

A touchpoint called there without a `config` (`tp.complete(...)`, or `tp.model().invoke(..., tp.run_config())`) joins the request too: the call is recorded in its run tree, counts towards its cost, and uses its `retry` policy. It doesn't use the request's model choice, which is for the agent's own touchpoint.

## The loop

model → tools → model, until the model answers or reaches `max_steps`. On its last step the model is told to answer. Each step reads the declaration and admin overrides again, so a change in the admin applies to runs already in progress.

## Tools

- Tools are always limited to what the **caller** may use. See [Model tools](tools.md) for permissions and scoping.
- The tool node refuses any call outside the agent's own set, so a parent's tools never reach a subagent.
- `tools.select(names=…, categories=…, kinds=…)` picks registered tools lazily, per caller.
- **Public tools:** a tool registered with `permission=tools.PUBLIC` is offered to anonymous visitors and to runs with no user (a scheduled job). Use it only for tools that read public data. Tools generated from your Django models can't be public.
- **Loading tools on demand:** see [many tools](#many-tools) below.
- **Failures:** any exception from a tool becomes an error result (`status="error"`) that the model reads, and the run goes on.
  - **Showing the reason:** report a failure by raising `langchain_core.tools.ToolException`; its message is what the model sees. A failure returned as a plain string looks like success to the model and to UIs.
  - **Other exceptions:** only the exception's class name is shown (with `EXPOSE_ERRORS`, the message too). Invalid arguments are shown in full, so the model can correct its call.
- **Time limits:** each tool call has a time limit; see [Time limits](#time-limits) below.

### Time limits

Each tool call may take at most `TOOL_TIMEOUT` seconds (90). Set it per tool with `tools.register(..., timeout=30)`, or `metadata={"llm_kit_timeout": 30}` on a tool object; `0` means no limit of its own.

- **Past the limit:** the call ends as an error result saying the tool didn't finish and its result is unknown. The model reads that and goes on: it can try something else, or answer with what it has. LangChain's callbacks record the call as failed, not left open.
- **Async tools** are cancelled at the limit.
- **Sync tools** run on a thread of their own (a pool of `TOOL_THREADS`, 32), because a Python thread can't be stopped. At the limit the call is abandoned: it finishes on that thread and its result is dropped. ContextVars, and so `tools.caller_from()` and your run hooks' values, carry over. `threading.local` values don't.
- **With Django**, the tool thread's database connections are checked before and after each call, as a request's are (`CONN_MAX_AGE` applies). Inside a database transaction, for example `ATOMIC_REQUESTS` or a test in Django's `TestCase`, a sync tool runs where it was called, because it must see the transaction's data. It can't be abandoned there.

**The deadline leaves time to answer.** A request's agents have `AGENT_TIMEOUT` seconds (300), and `AGENT_ANSWER_RESERVE` (25) of those are kept back for the answer:

- A tool call may take at most the time left less the reserve, if that is shorter than its own timeout.
- With less than that left (under 5 seconds), no tool starts.
- At that point the model is offered no tools and told to answer now with what it has, saying what it couldn't check. A tool call it makes anyway isn't run, and the run stops as `timeout`.
- A subagent (`delegate`) isn't cut off by `TOOL_TIMEOUT`: it keeps to the same deadline itself, answering from what it has when time is nearly up.

Tools can read the time left with `agents.time_left(config)`: seconds until the deadline, or `None` outside an agent run. Give a tool that works in steps (pages, retries) its own budget from it.

### Many tools

Every bound tool's name, description and argument schema goes into every model call. With dozens of tools that crowds the context and makes the model choose worse. So an agent that can use more than `DEFER_TOOLS_ABOVE` tools (default 20) **defers** them:

- The model gets its `essential` tools, a `find_tools` tool, and a one-line overview of the rest by category, such as `34 more tools are available (billing (12), crm (9), reports (8), other (5))`.
- `find_tools(query, category=None)` searches the deferred tools and loads the best matches, which the model can call from its next step. The search covers names, categories, descriptions and argument names, and words that few tools share count most. With a `category` and no query, it loads that category's first tools. When nothing matches, the reply lists the categories again.
- Found tools stay loaded for the thread. Only the `MAX_LOADED_TOOLS` most recently found stay bound (default 15), so a long conversation doesn't build the context back up.

```python
agent("ops.assistant", ..., tools=tools.select(), essential=["whoami"])   # deferred once over the threshold
agent("crm.writer", ..., defer_tools=True)                                # always deferred
agent("crm.quick", ..., defer_tools=False)                                # never deferred
```

To search by meaning as well as by words, so that "money customers owe" finds `find_invoices`, point `TOOL_SEARCH_TOUCHPOINT` at an [embedding touchpoint](touchpoints.md#embeddings). Each tool is embedded once per process, and each search embeds the query. If the embedding call fails, the search falls back to words.

Deferral keeps the prompt small. It doesn't change which tools the agent may use.
- **Long tool results:** `tool_result_chars=12000` cuts each tool result to that many characters, with a note saying how much was left out, so one fetched page can't fill the context window.

## Handing work over

- An agent with `subagents` gets one `delegate(agent, task)` tool.
- The subagent runs as the same user, on its own checkpointed thread `<thread>/<agent>/<call id>`. It sees only the task, or the parent's conversation with `fork=True`.
- Its answer (or its `output` as JSON) is the tool result.
- A code agent's `ctx.run()`/`ctx.arun()` also starts a subagent, but doesn't use up a hand-off: your Python chose it, not the model. Depth, paused agents, the deadline and the budget still apply. The `delegate` tool and starting a background subagent do use a hand-off.
- Its messages stream to the client as `token`/`message` events with `agent` and `depth` set, so a UI can show them nested.

### In the background

A long task needn't hold up the conversation. With `background_subagents`, the agent may start a subagent [in the background](streaming.md#background-runs) and carry on:

```python
agent(
    "shop.assistant",
    ...,
    subagents=["shop.researcher", "shop.writer"],
    background_subagents=["shop.researcher"],   # or True: all of them
)
```

- `delegate` gets a `background` argument. With `background: true` the tool answers at once with a task id ("I've started on that"), and the subagent runs as a `BackgroundRun` on a thread of its own, for the same caller.
- When it finishes (done, failed, cancelled or lost), its answer is [queued](streaming.md#queued-follow-ups) on the parent's thread as a message starting `[Automatic message, not from the user]`. The parent agent picks it up in a turn of its own and tells the user. To deliver that reply (for example as a chat message), hook the end of the report run: the [`run_finished`](streaming.md#when-a-run-finishes) signal with Django, `Background(on_finished=[...])` elsewhere. The report run's `reports_on` is the task.
- `check_task(task_id)` and `cancel_task(task_id)` let the parent follow or stop the tasks its thread started (and only those).
- Limits carry over. Starting one uses up a hand-off. It runs one level deeper, with the request's remaining hand-offs and budget (at the time it started), and is recorded under the parent's run (`parent_run_id`). It gets its own `AGENT_TIMEOUT`, since the request that started it may have ended. Its cost is recorded on its own run, not added to the parent's.
- It needs a saved conversation to report to: the option is offered only to the agent running on a saved thread (not a throwaway `agents.run`, and not a subagent, whose thread isn't one).
- Outside Django, the default `Background` must have a thread store, and the parent must run on one of its threads (see [Subagents in the background](without-django.md#subagents-in-the-background)). With Django, the app's background and threads are used.

## Limits per request

| Setting | Default | Meaning |
|---|---|---|
| `AGENT_MAX_DEPTH` | `2` | how deep subagents may nest (`0`: no delegation) |
| `AGENT_MAX_DELEGATIONS` | `8` | hand-offs per request, across all its agents |
| `AGENT_TIMEOUT` | `300` | seconds after which a request's agents start no new model call |
| `AGENT_ANSWER_RESERVE` | `25` | seconds of `AGENT_TIMEOUT` kept back for the answer: tools get no more than the rest ([time limits](#time-limits)) |
| `TOOL_TIMEOUT` | `90` | seconds one tool call may take (`0`: no limit); per tool `register(..., timeout=)` |
| `AGENT_BUDGET` | `None` | USD a request may spend before its agents start no new model call |

No agent can hand work to itself or to an agent above it. The timeout is cooperative for model calls: it is checked before each model call and hand-off, and doesn't stop a model call in progress. Tool calls have [their own limits](#time-limits).

## Budgets

A request keeps a running total of what its calls cost, its subagents' included, as each call ends. Before each step, an agent checks it against the request's budget. Once the budget is reached, the agent makes no more model calls and runs no more tools, and the run ends with `stopped="budget"`:

```python
result = agents.run("crm.researcher", task, user=user, budget=0.50)   # USD; default AGENT_BUDGET
if result.stopped == "budget":
    ...
```

- A call already under way finishes. A request can go over its budget by about one call.
- Prices come from the [catalogue](catalogue.md). A model with no known price adds nothing.
- The total needs recording on (`OBSERVABILITY`, the default). It doesn't need a sink, so `RECORD_SINKS: []` is fine.
- A run inside another agent's request shares that request's budget. Passing `budget=` there raises `ConfigError`.

With Django, daily limits per user and per tenant come from recorded calls:

```python
LLM_KIT = {"DAILY_BUDGETS": {"user": 5, "tenant": 50}}   # USD since local midnight
```

Elsewhere, give users and tenants spending limits with [`Scoped`](without-django.md#settings-keys-and-budgets-your-users-manage) budgets.

A touchpoint can have a daily limit too, across every call made through it, whoever makes them:

```python
digest = touchpoint("crm.digest", default="anthropic/claude-haiku-5-5", daily_budget=20)
LLM_KIT = {"DAILY_BUDGETS": {"touchpoints": {"crm.digest": 10}}}   # sets or overrides it without a deploy
```

Once the touchpoint has reached its limit, `model()`, `complete()` and `embed()` raise `BudgetExceeded`, and an agent using it stops with `stopped="budget"`. The check runs before every call without querying the database each time. Each process reads the period's recorded spend, at most every 30 seconds, and adds what has been spent since. Outside Django the spend is kept per process unless you give `setup()` shared stores (see [Several processes](without-django.md#several-processes)). With Django:

- With a shared cache (Redis or Memcached as Django's default cache), every process adds each priced call to counters in the cache, so all workers see each other's spend at once. This is `SPEND_COUNTER = "auto"`, the default. Use `"cache"` to force it, or `None` to turn it off.
- With a per-process cache (Django's default `LocMemCache`), each process adds only its own calls, and sees other processes' spend at the next read.

Either way a limit can be passed by about one call: a call already under way finishes.

With Django, a request from a user or tenant that has reached its `DAILY_BUDGETS` limit is refused before it starts. `agents.run` raises `BudgetExceeded`, the HTTP views answer 429, and the WebSocket consumer sends an `error` event. Calls are written in the background, so the day's total can miss the last few seconds of spend. `DAILY_BUDGETS` for users and tenants needs the `database` sink.

## History window

`history=2000` sends each model call only the newest ~2000 tokens of the conversation, starting at a user message. The checkpoint still keeps everything.

## Admin overrides

With Django, *Agent overrides* in the admin can append to or replace the prompt, lower `max_steps`, narrow the tools, or pause an agent. They narrow the declaration in code, never widen it. To change an agent's model, override its touchpoint.

## Recording

Every call and run carries its agent. A subagent's run links to its parent (`parent_run_id`, `depth`), and the request's run counts every call under it, so its cost includes its subagents. Your [recording](observability.md) sinks get these fields. With Django, the admin shows the run tree, and [monitoring](monitoring.md) filters and breaks down by `agent`.

## Checked at startup

With Django, unknown subagents, touchpoints or tool names, agents that delegate in a circle, and names that clash with `GRAPHS` raise at startup. `python manage.py llm_kit_agents [--user name]` lists agents, their model, tools, subagents and limits, and the tools a given user gets.

Elsewhere, `llm_kit.core.agents.problems()` returns what is wrong with the declarations as a whole (unknown subagents, agents that delegate in a circle); call it at start-up and raise if it isn't empty.
