---
description: Declare agents and subagents in code; one harness runs them all, with delegation, limits, history windows, deferred tools, admin overrides and a recorded run tree.
---

# Agents and subagents

One harness runs every agent. An agent is a declaration: its model (a [touchpoint](touchpoints.md)), its prompt and its tools. A subagent is the same harness with a different declaration, the way Claude Code's subagents are Claude Code with another model, prompt and tool set.

## Declaring agents

Put declarations in `<app>/agents.py`; it is imported at startup.

```python
# myapp/agents.py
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

The `description` is what a parent agent sees when it decides whom to hand work to, so write it for the model.

## Running agents

**Over HTTP:** every agent is a graph by its name. `POST /llm/stream/` with `{"graph": "crm.assistant", "message": "…"}`, threads, the WebSocket and the model picker work without listing the agent in `GRAPHS`.

**From code:**

```python
from llm_kit import agents

result = agents.run("crm.researcher", "Which invoices are overdue?", user=request.user)
result.text, result.output, result.steps, result.stopped   # plus token counts

result = await agents.arun(...)                 # async
async for event in agents.stream(...):          # token / message / update / end / error events
    ...

run = agents.start("crm.researcher", "Audit last month's invoices", user=request.user)
async for event in agents.watch(run):           # a snapshot, then live events (after=n: from seq n)
    ...
```

`agents.start` runs the agent [in the background](streaming.md#background-runs), on a new thread unless you pass `thread=`. It returns at once, keeps going without the request, and can be watched or cancelled from anywhere.

- Pass `thread=` (a `Thread`) or `thread_id=` to continue a conversation.
- Without either, the run is **throwaway**: it and its subagents keep their state in memory, never in the database, and it is freed when the run ends. The recorded calls and runs are kept. This also means a throwaway run works inside a test transaction (Django's `TestCase`).
- For threads your code owns (a WhatsApp number, a ticket), see [keyed threads](access.md#threads-your-code-keys).
- `retry=` sets how long this run's model calls wait out a short rate limit (see [rate limits and fallbacks](touchpoints.md#rate-limits-and-fallbacks)).

**Inside another agent's run** (from a tool, a code agent, or an orchestrator they call), `agents.run` **joins that request** instead of starting a new one:

- it acts for the same caller, unless you pass `user=` or `tenant=`;
- it shares the request's limits (depth and timeout; it doesn't use up a hand-off, because your code chose it, not the model);
- it runs on its own thread under the parent's, `<thread>/<agent>/<id>`;
- it is recorded as a subagent run in the request's tree, so the request's cost includes it;
- its messages stream to the client like a subagent's.

Pass `join=False` to start a separate request. `agents.stream` always starts one.

A touchpoint called there without a `config` (`tp.complete(...)`, or `tp.model().invoke(..., tp.run_config())`) joins the request too: the call is recorded in its run tree, counts towards its cost, and uses its `retry` policy. It doesn't use the request's model choice, which is for the agent's own touchpoint.

## The loop

model → tools → model, until the model answers or reaches `max_steps`. On its last step the model is told to answer. Each step reads the declaration and admin overrides again, so a change in the admin applies to runs already in progress.

## Tools

- Tools are always limited to what the **caller** may use. See [Model tools](tools.md) for permissions and scoping.
- The tool node refuses any call outside the agent's own set, so a parent's tools never reach a subagent.
- `tools.select(names=…, categories=…, kinds=…)` picks registered tools lazily, per caller.
- **Public tools:** a tool registered with `permission=tools.PUBLIC` is offered to anonymous visitors and to runs with no user (a Celery task). Use it only for tools that read public data. Tools generated from your models can't be public.
- **Loading tools on demand:** see [many tools](#many-tools) below.
- **Failures:** any exception from a tool becomes an error result (`status="error"`) that the model reads, and the run goes on.
  - **Showing the reason:** report a failure by raising `langchain_core.tools.ToolException`; its message is what the model sees. A failure returned as a plain string looks like success to the model and to UIs.
  - **Other exceptions:** only the exception's class name is shown (with `EXPOSE_ERRORS`, the message too). Invalid arguments are shown in full, so the model can correct its call.
- **Time limits:** each tool call has a time limit; see [Time limits](#time-limits) below.

### Time limits

Each tool call may take at most `TOOL_TIMEOUT` seconds (90). Set it per tool with `tools.register(..., timeout=30)`, or `metadata={"llm_kit_timeout": 30}` on a tool object; `0` means no limit of its own.

- **Past the limit:** the call ends as an error result saying the tool didn't finish and its result is unknown. The model reads that and goes on: it can try something else, or answer with what it has. LangChain's callbacks record the call as failed, not left open.
- **Async tools** are cancelled at the limit.
- **Sync tools** run on a thread of their own (a pool of `TOOL_THREADS`, 32), because a Python thread can't be stopped. At the limit the call is abandoned: it finishes on that thread and its result is dropped. The thread's database connections are checked before and after each call, as a request's are (`CONN_MAX_AGE` applies). ContextVars, and so `tools.caller_from()` and your run hooks' values, carry over. `threading.local` values don't.
- **Inside a database transaction**, for example `ATOMIC_REQUESTS` or a test in Django's `TestCase`, a sync tool runs where it was called, because it must see the transaction's data. It can't be abandoned there.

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
- When it finishes (done, failed, cancelled or lost), its answer is [queued](streaming.md#queued-follow-ups) on the parent's thread as a message starting `[Automatic message, not from the user]`. The parent agent picks it up in a turn of its own and tells the user. Hook [`run_finished`](streaming.md#when-a-run-finishes) to deliver that reply (for example as a chat message): the report run's `reports_on` is the task.
- `check_task(task_id)` and `cancel_task(task_id)` let the parent follow or stop the tasks its thread started (and only those).
- Limits carry over. Starting one uses up a hand-off. It runs one level deeper, with the request's remaining hand-offs and budget (at the time it started), and is recorded under the parent's run (`LLMRun.parent_run_id`). It gets its own `AGENT_TIMEOUT`, since the request that started it may have ended. Its cost is recorded on its own run, not added to the parent's.
- It needs a saved conversation to report to: the option is offered only to the agent running on a `Thread` (not a throwaway `agents.run`, and not a subagent, whose thread isn't one).
- Without Django, it runs on a `Background` that has a thread store. See [Without Django](without-django.md#subagents-in-the-background).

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

Daily limits per user and per tenant come from recorded calls:

```python
LLM_KIT = {"DAILY_BUDGETS": {"user": 5, "tenant": 50}}   # USD since local midnight
```

A touchpoint can have a daily limit too, across every call made through it, whoever makes them:

```python
digest = touchpoint("crm.digest", default="anthropic/claude-haiku-5-5", daily_budget=20)
LLM_KIT = {"DAILY_BUDGETS": {"touchpoints": {"crm.digest": 10}}}   # sets or overrides it without a deploy
```

Once the touchpoint has reached its limit, `model()`, `complete()` and `embed()` raise `BudgetExceeded`, and an agent using it stops with `stopped="budget"`. The check runs before every call without querying the database each time. Each process reads the period's recorded spend, at most every 30 seconds, and adds what has been spent since:

- With a shared cache (Redis or Memcached as Django's default cache), every process adds each priced call to counters in the cache, so all workers see each other's spend at once. This is `SPEND_COUNTER = "auto"`, the default. Use `"cache"` to force it, or `None` to turn it off.
- With a per-process cache (Django's default `LocMemCache`), each process adds only its own calls, and sees other processes' spend at the next read.

Either way a limit can be passed by about one call: a call already under way finishes.

A request from a user or tenant that has reached its limit is refused before it starts. `agents.run` raises `BudgetExceeded`, the HTTP views answer 429, and the WebSocket consumer sends an `error` event. Calls are written in the background, so the day's total can miss the last few seconds of spend. `DAILY_BUDGETS` needs the `database` sink.

## History window

`history=2000` sends each model call only the newest ~2000 tokens of the conversation, starting at a user message. The checkpoint still keeps everything.

## Admin overrides

*Agent overrides* in the admin can append to or replace the prompt, lower `max_steps`, narrow the tools, or pause an agent. They narrow the declaration in code, never widen it. To change an agent's model, override its touchpoint.

## Recording

Every call and run carries its agent. A subagent's run links to its parent (`parent_run_id`, `depth`), and the request's run counts every call under it, so its cost includes its subagents. The admin shows the run tree, and [monitoring](monitoring.md) filters and breaks down by `agent`.

## Checked at startup

Unknown subagents, touchpoints or tool names, agents that delegate in a circle, and names that clash with `GRAPHS` raise at startup. `python manage.py llm_kit_agents [--user name]` lists agents, their model, tools, subagents and limits, and the tools a given user gets.
