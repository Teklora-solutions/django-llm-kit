"""Agents: one harness for every agent, delegation to subagents, limits, and the run tree."""

import json

import pytest
from langchain_core.messages import ToolMessage
from pydantic import BaseModel

from llm_kit import agents
from llm_kit.core.agents import spec as agent_spec
from llm_kit.core.errors import ConfigError
from llm_kit.runtime.graphs import get_graph, graph_names
from tests.graphs import SCRIPTS, SEEN, call

pytestmark = pytest.mark.django_db(transaction=True)

A, R, H = "ollama/script-assistant", "ollama/script-researcher", "ollama/script-helper"


class Answer(BaseModel):
    x: int


@pytest.fixture(autouse=True)
def scripts():
    SCRIPTS.clear()
    SEEN.clear()
    yield SCRIPTS
    SCRIPTS.clear()
    SEEN.clear()


@pytest.fixture
def temp_agents():
    """Declare agents for one test; they are removed afterwards."""
    names = []

    def declare(name, **options):
        names.append(name)
        options.setdefault("description", f"{name} for a test")
        options.setdefault("touchpoint", "tests.helper")
        return agents.agent(name, **options)

    yield declare
    for name in names:
        agent_spec._unregister(name)


def seen(ref):
    return [s for s in SEEN if s["ref"] == ref]


def tool_replies(result):
    return [m.content for m in result.messages if isinstance(m, ToolMessage)]


# ------------------------------------------------------------- declarations


@pytest.mark.parametrize(
    "name, options, error",
    [
        ("Bad Name", {"description": "x", "touchpoint": "t"}, "lowercase dotted"),
        ("t.a", {"description": " ", "touchpoint": "t"}, "give a description"),
        ("t.a", {"description": "x"}, "give a touchpoint"),
        ("t.a", {"description": "x", "touchpoint": "t", "subagents": ["t.a"]}, "lists itself"),
        ("t.a", {"description": "x", "touchpoint": "t", "tools": "find_invoices"}, "tools must be a list"),
        ("t.a", {"description": "x", "touchpoint": "t", "tools": [42]}, "not a tool"),
        ("t.a", {"description": "x", "touchpoint": "t", "max_steps": 0}, "at least 1"),
        ("t.a", {"description": "x", "touchpoint": "t", "essential": ["x"], "defer_tools": False}, "defer_tools"),
        ("t.a", {"description": "x", "touchpoint": "t", "output": dict}, "pydantic"),
    ],
)
def test_bad_declarations_are_refused(name, options, error):
    with pytest.raises(ConfigError, match=error):
        agent_spec.AgentSpec(name=name, **options)


def test_code_agents_take_no_model_settings():
    with pytest.raises(ConfigError, match="no touchpoint"):
        agent_spec.AgentSpec(name="t.code", description="x", touchpoint="t", code=lambda task, ctx: "")


def test_startup_check_reports_what_does_not_fit(temp_agents, settings):
    from llm_kit.agents.registry import check

    assert check() == []
    temp_agents("t.lost", subagents=["t.nobody"], touchpoint="t.unknown", tools=["no_such_tool"])
    temp_agents("t.ping", subagents=["t.pong"])
    temp_agents("t.pong", subagents=["t.ping"])
    settings.LLM_KIT = {
        **settings.LLM_KIT,
        "GRAPHS": {**settings.LLM_KIT["GRAPHS"], "t.ping": "tests.graphs:chat_builder"},
    }
    found = "\n".join(check())
    assert "subagent 't.nobody' is not a declared agent" in found
    assert "touchpoint 't.unknown' is not declared" in found
    assert "tool 'no_such_tool' is not in the tool catalogue" in found
    assert "delegate in a circle: t.ping -> t.pong -> t.ping" in found
    assert "t.ping: an agent and a GRAPHS entry share this name" in found


def test_every_agent_is_a_graph(client, user):
    assert {"tests.assistant", "tests.researcher", "tests.newsroom"} <= set(graph_names())
    assert get_graph("tests.assistant").name == "tests.assistant"
    client.force_login(user)
    listed = {g["name"]: g["touchpoint"] for g in client.get("/llm/api/graphs/").json()}
    assert listed["tests.assistant"] == "tests.assistant"
    assert listed["tests.newsroom"] is None


# ------------------------------------------------------------- the harness


def test_prompt_and_tools_come_from_the_declaration_and_the_caller(world, scripts):
    scripts[A] = ["hello"]
    result = agents.run("tests.assistant", "hi", user=world["alice"])
    assert (result.text, result.steps, result.stopped) == ("hello", 1, "done")
    step = seen(A)[0]
    assert f"You help Alice of tenant {world['acme'].pk}" in step["system"]
    assert 'Keep {braces} and {"json": 1} as written.' in step["system"]
    assert "`whoami` says who you are." in step["system"]  # tool guidance
    assert "`tests.researcher`: Looks invoices up" in step["system"]  # the agents it can hand work to
    assert {"find_invoices", "save_invoice", "find_customers", "whoami", "delegate"} <= set(step["tools"])
    assert "find_accounts" not in step["tools"]  # category "auth", not selected


def test_a_caller_without_permissions_gets_fewer_tools(world, scripts):
    agents.run("tests.assistant", "hi", user=world["carol"])
    assert set(seen(A)[0]["tools"]) == {"whoami", "delegate"}


def test_tools_act_for_the_caller(world, scripts):
    scripts[A] = [call("find_invoices"), "two invoices"]
    result = agents.run("tests.assistant", "list invoices", user=world["alice"])
    (reply,) = tool_replies(result)
    assert "A-1" in reply and "A-2" in reply and "G-1" not in reply
    assert result.steps == 2


def test_a_tool_outside_the_agents_set_is_refused(world, scripts):
    from tests.testapp.models import Invoice

    invoice = Invoice.objects.get(number="A-1")
    scripts[R] = [call("save_invoice", {"id": invoice.pk, "total": 1}), "could not", call("Report", {"answer": "no"})]
    result = agents.run("tests.researcher", "change A-1", user=world["alice"])
    assert tool_replies(result) == ["Refused: save_invoice is not one of tests.researcher's tools."]
    invoice.refresh_from_db()
    assert invoice.total == 10


def test_the_last_step_asks_for_an_answer_then_stops(world, scripts):
    scripts[A] = [call("whoami") for _ in range(4)]
    result = agents.run("tests.assistant", "loop", user=world["alice"])
    assert (result.stopped, result.steps) == ("max_steps", 4)
    assert "This is your last step" in seen(A)[-1]["system"]
    assert "This is your last step" not in seen(A)[-2]["system"]
    assert tool_replies(result)[-1] == "Not run: the step limit was reached."
    # The stop note stays in the thread (the next turn still runs above), but not in .text:
    # that is what callers send to users (#67).
    assert result.text == ""
    assert any("reached the limit of 4 steps" in str(m.content) for m in result.messages)
    # The conversation is still valid: the next turn runs.
    scripts[A] = ["fine"]
    assert agents.run("tests.assistant", "again", user=world["alice"], thread_id=result.thread_id).text == "fine"


def test_a_stopped_results_text_holds_only_what_the_model_said():
    """The '(Stopped: ...)' placeholder never reaches .text; a partial answer does (#67)."""
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, HumanMessage

    from llm_kit.core.agents.results import from_state

    spec = SimpleNamespace(name="t.x", output=None)

    def synthetic(text):
        return AIMessage(content=text, response_metadata={"llm_kit_synthetic": True})

    def result_of(last, stopped):
        return from_state(spec, {"messages": [HumanMessage(content="hi"), last], "stopped": stopped})

    partial = result_of(synthetic("I found A-1\n\n(Stopped: reached the limit of 4 steps.)"), "max_steps")
    assert partial.text == "I found A-1" and not partial.ok and partial.stopped == "max_steps"
    assert result_of(synthetic("(Stopped: reached the limit of 4 steps.)"), "max_steps").text == ""
    assert result_of(synthetic("Stopped: this request ran out of time."), "timeout").text == ""
    assert result_of(synthetic("t.x is paused: maintenance"), "paused").text == "t.x is paused: maintenance"
    assert result_of(AIMessage(content="all done"), "done").text == "all done"


def test_a_results_token_counts_include_cache_reads():
    """cached_tokens sums the attempts' cache reads, like the records' cache_read_tokens (#68)."""
    from types import SimpleNamespace

    from langchain_core.messages import AIMessage, HumanMessage

    from llm_kit.core.agents.results import from_state

    spec = SimpleNamespace(name="t.x", output=None)

    def usage(cache_read):
        return {
            "input_tokens": 100,
            "output_tokens": 5,
            "total_tokens": 105,
            "input_token_details": {"cache_read": cache_read},
        }

    messages = [
        HumanMessage(content="hi"),
        AIMessage(content="part", usage_metadata=usage(40)),
        AIMessage(content="done", usage_metadata=usage(2)),
        AIMessage(
            content="done",
            usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "cache_read_tokens": 3},
        ),
    ]
    result = from_state(spec, {"messages": messages, "stopped": ""})
    assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (201, 11, 45)


def test_a_code_results_schema_is_found_by_its_full_module_path():
    """The checkpoint's output_schema resolves however dotted the module path is (#59)."""
    from types import SimpleNamespace

    from llm_kit.core.agents.results import from_state
    from tests.testapp.agents import Report

    spec = SimpleNamespace(name="t.x", output=None)
    state = {"output": {"answer": "open", "ids": [1]}, "output_schema": f"{Report.__module__}.{Report.__qualname__}"}
    assert type(from_state(spec, state).output) is Report


def test_stream_sync_gives_the_events_to_synchronous_code(world, scripts):
    """A sync worker can stream a run's events without bridging an event loop itself (#66)."""
    scripts[A] = ["hello there"]
    events = list(agents.stream_sync("tests.assistant", "hi", user=world["alice"]))
    assert events[-1]["event"] == "end"
    assert "hello there" in str(events)


def test_structured_output(world, scripts):
    scripts[R] = [
        call("find_invoices", {"query": "A-1"}),
        "A-1 is open",
        call("Report", {"answer": "open", "ids": [1]}),
    ]
    result = agents.run("tests.researcher", "is A-1 open?", user=world["alice"])
    assert result.output.answer == "open" and result.output.ids == [1]
    assert result.for_model() == '{"answer":"open","ids":[1]}'


def test_structured_fallback_tells_the_model_the_shape(world, scripts, monkeypatch):
    """Without native structured output, the model must be told what JSON to write (#61)."""
    import importlib

    from llm_kit.core.agents.harness import _schema_hint
    from tests.testapp.agents import Report

    touchpoint_module = importlib.import_module("llm_kit.core.touchpoints.touchpoint")

    hint = _schema_hint(Report)
    assert "'answer' (string, required)" in hint
    assert "'ids' (array of integer)" in hint

    monkeypatch.setattr(touchpoint_module, "_structured", lambda llm, schema: None)
    scripts[R] = ["I found A-1", '{"answer": "open", "ids": [1]}']
    result = agents.run("tests.researcher", "is A-1 open?", user=world["alice"])
    assert result.output.answer == "open" and result.output.ids == [1]
    assert hint in seen(R)[-1]["messages"][-1].content


async def test_async_structured_fallback_tells_the_model_the_shape(world, scripts, monkeypatch):
    import importlib

    touchpoint_module = importlib.import_module("llm_kit.core.touchpoints.touchpoint")
    monkeypatch.setattr(touchpoint_module, "_structured", lambda llm, schema: None)
    scripts[R] = ["I found A-1", '{"answer": "open", "ids": [7]}']
    result = await agents.arun("tests.researcher", "is A-1 open?", user=world["alice"])
    assert result.output.ids == [7]
    assert "'answer' (string, required)" in seen(R)[-1]["messages"][-1].content


# ------------------------------------------------------------- delegation


def test_delegating_to_a_subagent(world, scripts):
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "Is A-1 paid?"}, id="d1"), "A-1 is open"]
    scripts[R] = [call("find_invoices", {"query": "A-1"}), "open", call("Report", {"answer": "open", "ids": [7]})]
    result = agents.run("tests.assistant", "is A-1 paid?", user=world["alice"], thread_id="deleg-1")

    assert result.text == "A-1 is open"
    assert tool_replies(result) == ['{"answer":"open","ids":[7]}']
    first = seen(R)[0]
    assert [m.type for m in first["messages"]] == ["system", "human"]  # fresh: only the task
    assert first["messages"][-1].content == "Is A-1 paid?"
    assert "save_invoice" not in first["tools"] and "find_invoices" in first["tools"]
    assert "delegate" in first["tools"]  # depth 1 may still hand off (to tests.helper)
    assert "A-1" in seen(R)[1]["messages"][-1].content  # the find ran for alice
    # The subagent's own thread is checkpointed.
    child = get_graph("tests.researcher").get_state(
        {"configurable": {"thread_id": f"{result.thread_id}/tests.researcher/d1"}}
    )
    assert child.values["output"] == {"answer": "open", "ids": [7]}


def test_fork_starts_from_the_parents_conversation(world, scripts, temp_agents):
    temp_agents("t.parent", touchpoint="tests.assistant", subagents=["t.forked"])
    temp_agents("t.forked", fork=True)
    scripts[A] = [call("delegate", {"agent": "t.forked", "task": "continue"}), "ok"]
    agents.run("t.parent", "remember the word kiwi", user=world["alice"])
    messages = seen(H)[0]["messages"]
    assert [m.type for m in messages] == ["system", "human", "human"]
    assert messages[1].content == "remember the word kiwi" and messages[2].content == "continue"


def test_subagents_are_not_offered_past_the_depth_limit(world, scripts, settings):
    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DEPTH": 1}
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "x"}), "ok"]
    scripts[R] = ["nothing", call("Report", {"answer": "-"})]
    agents.run("tests.assistant", "x", user=world["alice"])
    assert "delegate" in seen(A)[0]["tools"]
    assert "delegate" not in seen(R)[0]["tools"]


def test_no_handing_back_up_the_chain(world, scripts, temp_agents):
    temp_agents("t.ping", touchpoint="tests.assistant", subagents=["t.pong"])
    temp_agents("t.pong", subagents=["t.ping"])
    scripts[A] = [call("delegate", {"agent": "t.pong", "task": "x"}), "ok"]
    scripts[H] = [call("delegate", {"agent": "t.ping", "task": "back to you"}), "fine, I did it"]
    result = agents.run("t.ping", "x", user=world["alice"])
    assert "delegate" not in seen(H)[0]["tools"]  # t.ping is above it
    assert tool_replies(result) == ["fine, I did it"]
    pong = seen(H)[1]["messages"]
    assert pong[-1].content == "Refused: delegate is not one of t.pong's tools."


def test_hand_offs_per_request_are_limited(world, scripts, settings):
    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DELEGATIONS": 1}
    task = {"agent": "tests.researcher", "task": "x"}
    scripts[A] = [call("delegate", task), call("delegate", task), "done"]
    scripts[R] = ["r", call("Report", {"answer": "r"})]
    result = agents.run("tests.assistant", "x", user=world["alice"])
    assert tool_replies(result) == [
        '{"answer":"r","ids":[]}',
        "Refused: This request already handed off 1 tasks; finish it yourself.",
    ]


def test_a_failing_subagent_becomes_a_message(world, scripts, temp_agents):
    temp_agents("t.parent", touchpoint="tests.assistant", subagents=["t.broken"])

    @agents.agent.code("t.broken", description="always fails")
    def broken(task, ctx):
        raise RuntimeError("boom")

    try:
        scripts[A] = [call("delegate", {"agent": "t.broken", "task": "x"}), "sorry"]
        result = agents.run("t.parent", "x", user=world["alice"])
    finally:
        agent_spec._unregister("t.broken")
    assert tool_replies(result) == ["t.broken failed before finishing; do the task another way or tell the user."]
    assert result.text == "sorry"


def test_code_agents_run_subagents(world, scripts):
    scripts[R] = ["found", call("Report", {"answer": "all paid"})]
    result = agents.run("tests.newsroom", "any unpaid invoices?", user=world["alice"])
    assert result.output["headline"] == "ALL PAID"
    assert result.output["user"] == "alice"
    assert seen(R)[0]["messages"][-1].content == "any unpaid invoices?"


def test_code_agent_returning_a_model_gives_a_validated_object(world):
    """A code agent's Pydantic return is typed like a model agent's ``output=`` (#59)."""
    from tests.testapp.agents import Report

    @agents.agent.code("t.typed", description="returns a model")
    def typed(task, ctx):
        return Answer(x=1)

    try:
        result = agents.run("t.typed", "hi", user=world["alice"], thread_id="typed-1")
        state = get_graph("t.typed").get_state({"configurable": {"thread_id": "typed-1"}})
    finally:
        agent_spec._unregister("t.typed")
    assert type(result.output) is Answer and result.output.x == 1
    assert result.for_model() == '{"x":1}'
    assert state.values["output"] == {"x": 1}  # the checkpoint stays JSON
    assert state.values["output_schema"] == f"{Answer.__module__}.{Answer.__qualname__}"

    @agents.agent.code("t.forward", description="forwards a typed answer", subagents=["tests.researcher"])
    def forward(task, ctx):
        return ctx.run("tests.researcher", task)

    try:
        from tests.graphs import SCRIPTS

        SCRIPTS[R] = ["found it", call("Report", {"answer": "paid", "ids": [3]})]
        forwarded = agents.run("t.forward", "is A-1 paid?", user=world["alice"])
    finally:
        agent_spec._unregister("t.forward")
    assert type(forwarded.output) is Report and forwarded.output.ids == [3]


async def test_async_code_agent_returning_a_model_gives_a_validated_object(world):
    @agents.agent.code("t.atyped", description="returns a model")
    async def typed(task, ctx):
        return Answer(x=2)

    try:
        result = await agents.arun("t.atyped", "hi", user=world["alice"])
    finally:
        agent_spec._unregister("t.atyped")
    assert type(result.output) is Answer and result.output.x == 2


def test_code_agent_returning_a_local_model_stays_a_dict(world):
    """Classes that can't be imported from a module have no path to re-validate from."""

    class Local(BaseModel):
        y: int

    @agents.agent.code("t.local", description="returns a local model")
    def local(task, ctx):
        return Local(y=3)

    try:
        result = agents.run("t.local", "hi", user=world["alice"])
    finally:
        agent_spec._unregister("t.local")
    assert result.output == {"y": 3}


def test_code_agent_runs_beyond_the_hand_off_limit(world, scripts, settings):
    """A Python loop in a code agent isn't a hand-off chosen by the model (#60)."""
    from llm_kit.core.agents.delegate import Refused

    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DELEGATIONS": 2}
    scripts[H] = ["ok"] * 5

    @agents.agent.code("t.loop", description="Loops over a subagent", subagents=["tests.helper"])
    def loop(task, ctx):
        return ",".join(ctx.run("tests.helper", f"step {i}").text for i in range(5))

    try:
        result = agents.run("t.loop", "go", user=world["alice"])
    finally:
        agent_spec._unregister("t.loop")
    assert result.text == "ok,ok,ok,ok,ok"
    assert len(seen(H)) == 5

    @agents.agent.code("t.deep", description="Too deep to run a subagent", subagents=["tests.helper"])
    def deep(task, ctx):
        return ctx.run("tests.helper", "x").text

    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DEPTH": 0}
    try:
        with pytest.raises(Refused, match="nested any deeper"):
            agents.run("t.deep", "go", user=world["alice"])
    finally:
        agent_spec._unregister("t.deep")


async def test_async_code_agent_runs_beyond_the_hand_off_limit(world, scripts, settings):
    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DELEGATIONS": 1}
    scripts[H] = ["ok"] * 5

    @agents.agent.code("t.aloop", description="Loops over a subagent", subagents=["tests.helper"])
    async def loop(task, ctx):
        texts = []
        for i in range(5):
            texts.append((await ctx.arun("tests.helper", f"step {i}")).text)
        return ",".join(texts)

    try:
        result = await agents.arun("t.aloop", "go", user=world["alice"])
    finally:
        agent_spec._unregister("t.aloop")
    assert result.text == "ok,ok,ok,ok,ok"


def test_a_model_agent_can_delegate_to_a_code_agent(world, scripts):
    scripts[A] = [call("delegate", {"agent": "tests.newsroom", "task": "headline please"}), "done"]
    scripts[R] = ["found", call("Report", {"answer": "quiet day"})]
    result = agents.run("tests.assistant", "x", user=world["alice"])
    assert json.loads(tool_replies(result)[0])["headline"] == "QUIET DAY"


def test_clients_cannot_set_the_run_tree(world):
    from llm_kit.models import Thread
    from llm_kit.runtime.runs import build_config

    thread = Thread.objects.create(graph="tests.assistant", user=world["alice"])
    evil = {"config": {"configurable": {"__llm_kit_agents": ["x"], "__llm_kit_tree": "x"}}}
    config = build_config(thread, evil, world["alice"])
    assert config["configurable"]["__llm_kit_agents"] == ("tests.assistant",)
    assert config["configurable"]["__llm_kit_tree"].max_delegations == 8


# ------------------------------------------------------------- streaming and recording


async def test_subagent_output_streams_labelled(async_client, world, scripts):
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "look"}), "all good"]
    scripts[R] = ["looked", call("Report", {"answer": "fine"})]
    await async_client.aforce_login(world["alice"])
    body = {"graph": "tests.assistant", "message": "check"}
    r = await async_client.post("/llm/stream/", json.dumps(body), content_type="application/json")
    text = "".join([c.decode() async for c in r.streaming_content])
    events = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
    labelled = {(e.get("agent"), e.get("depth")) for e in events if isinstance(e, dict) and "agent" in e}
    assert ("tests.assistant", 0) in labelled
    assert ("tests.researcher", 1) in labelled
    assert "event: end" in text


def test_a_request_is_a_tree_of_runs(world, scripts, settings):
    from django.db.models import Count

    from llm_kit import monitoring
    from llm_kit.core.observability import flush, recorder
    from llm_kit.models import LLMCall, LLMRun
    from llm_kit.observability.setup import configure

    flush()  # records still queued from earlier tests must not land in this one
    settings.LLM_KIT = {**settings.LLM_KIT, "RECORD_SINKS": ["database"]}
    configure()
    try:
        scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "look"}), "all good"]
        scripts[R] = [call("find_invoices"), "looked", call("Report", {"answer": "fine"})]
        result = agents.run("tests.assistant", "check", user=world["alice"])
        assert flush()
    finally:
        recorder.configure([], None)

    root = LLMRun.objects.get(thread_id=result.thread_id)
    sub = LLMRun.objects.get(parent_run_id=root.run_id)
    assert (root.agent, root.depth, root.parent_run_id) == ("tests.assistant", 0, None)
    call_id = result.messages[0].tool_calls[0]["id"]
    assert (sub.agent, sub.depth, sub.thread_id) == (
        "tests.researcher",
        1,
        f"{result.thread_id}/tests.researcher/{call_id}",
    )
    assert (root.calls, sub.calls) == (5, 3)  # the request's run includes its subagent's calls
    assert (root.tool_calls, sub.tool_calls) == (2, 1)
    by_agent = dict(LLMCall.objects.filter(run_id=root.run_id).values_list("agent").annotate(n=Count("id")))
    assert by_agent == {"tests.assistant": 2, "tests.researcher": 3}

    assert monitoring.summary(period="1h")["runs"] == 1  # requests, not their subagent runs
    assert monitoring.summary(period="1h", agent="tests.researcher")["runs"] == 1
    rows = {r["key"]: r["calls"] for r in monitoring.breakdown(by="agent", period="1h")["rows"]}
    assert rows == {"tests.assistant": 2, "tests.researcher": 3}


async def test_arun(world, scripts):
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "x"}), "async done"]
    scripts[R] = ["r", call("Report", {"answer": "r"})]
    result = await agents.arun("tests.assistant", "x", user=world["alice"])
    assert result.text == "async done"
    assert tool_replies(result) == ['{"answer":"r","ids":[]}']


# ------------------------------------------------------------- admin overrides


def override(agent, **fields):
    from llm_kit.models import AgentOverride

    return AgentOverride.objects.create(agent=agent, **fields)


def test_an_override_appends_to_or_replaces_the_prompt(world, scripts):
    row = override("tests.assistant", prompt="Answer in French for {user}.")
    agents.run("tests.assistant", "hi", user=world["alice"])
    system = seen(A)[-1]["system"]
    assert "You help Alice" in system and "Answer in French for Alice." in system

    row.prompt_mode = "replace"
    row.save()
    agents.run("tests.assistant", "hi", user=world["alice"])
    system = seen(A)[-1]["system"]
    assert "You help Alice" not in system and system.startswith("Answer in French for Alice.")


def test_an_override_only_narrows(world, scripts):
    override("tests.assistant", max_steps=50, tools=["find_invoices", "find_accounts"])
    scripts[A] = [call("save_invoice", {"id": 1, "total": 0}), "ok"]
    result = agents.run("tests.assistant", "x", user=world["alice"])
    assert set(seen(A)[0]["tools"]) == {"find_invoices", "delegate"}  # find_accounts was never its tool
    assert tool_replies(result) == ["Refused: save_invoice is not one of tests.assistant's tools."]

    from llm_kit.models import AgentOverride

    AgentOverride.objects.filter(agent="tests.assistant").update(max_steps=1)
    from llm_kit.agents.overrides import invalidate

    invalidate()  # .update() sends no signal
    agents.run("tests.assistant", "x", user=world["alice"])
    assert "This is your last step" in seen(A)[-1]["system"]


def test_a_paused_agent_answers_without_a_model(world, scripts):
    override("tests.assistant", paused="being retrained")
    result = agents.run("tests.assistant", "hi", user=world["alice"])
    assert (result.text, result.stopped, result.steps) == ("tests.assistant is paused: being retrained", "paused", 0)
    assert seen(A) == []


def test_a_paused_subagent_is_not_offered(world, scripts):
    override("tests.researcher", paused="maintenance")
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "x"}), "ok"]
    result = agents.run("tests.assistant", "x", user=world["alice"])
    assert "tests.researcher" not in seen(A)[0]["system"]
    (reply,) = tool_replies(result)  # not in the delegate tool's choices any more
    assert reply.startswith("Error: delegate failed") and "Input should be 'tests.newsroom'" in reply


def test_admin_form_checks_overrides(admin_client):
    data = {"agent": "tests.assistant", "prompt_mode": "append", "tools": '["find_invoices", "nope"]'}
    r = admin_client.post("/admin/llm_kit/agentoverride/add/", data)
    assert "Not among this agent&#x27;s tools: nope." in r.content.decode()
    r = admin_client.post(
        "/admin/llm_kit/agentoverride/add/", {"agent": "tests.newsroom", "prompt_mode": "append", "prompt": "x"}
    )
    assert "A code agent runs Python" in r.content.decode()
    r = admin_client.post("/admin/llm_kit/agentoverride/add/", {**data, "tools": '["find_invoices"]'})
    assert r.status_code == 302
    from llm_kit.models import AgentOverride

    pk = AgentOverride.objects.get(agent="tests.assistant").pk
    page = admin_client.get(f"/admin/llm_kit/agentoverride/{pk}/change/").content.decode()
    assert "tests.assistant" in page and "find_invoices" in page and "You help {user}" in page


# ------------------------------------------------------------- loading tools on demand


def test_deferred_tools_load_when_found(world, scripts, temp_agents):
    from llm_kit import tools

    temp_agents(
        "t.lazy",
        touchpoint="tests.assistant",
        tools=tools.select(categories=["testapp"]),
        defer_tools=True,
        essential=["whoami"],
    )
    scripts[A] = [call("find_tools", {"query": "overdue invoices"}), call("find_invoices"), "found them"]
    result = agents.run("t.lazy", "overdue?", user=world["alice"], thread_id="lazy-1")
    first, second = seen(A)[0], seen(A)[1]
    assert set(first["tools"]) == {"whoami", "find_tools"}
    assert "8 more tools are available (testapp (8)): call `find_tools`" in first["system"]
    assert "find_invoices" in tool_replies(result)[0]
    assert {"find_invoices", "save_invoice"} <= set(second["tools"])  # loaded for the next step
    assert "A-1" in tool_replies(result)[1]
    # Loaded tools stay loaded in the thread.
    agents.run("t.lazy", "again", user=world["alice"], thread_id=result.thread_id)
    assert "find_invoices" in seen(A)[-1]["tools"]


def test_many_tools_are_deferred_without_declaring_it(world, scripts, temp_agents, settings):
    from llm_kit import tools

    temp_agents("t.many", touchpoint="tests.assistant", tools=tools.select(categories=["testapp"]))
    scripts[A] = ["hi"]
    agents.run("t.many", "x", user=world["alice"])
    assert "find_tools" not in seen(A)[-1]["tools"]  # 9 tools: under DEFER_TOOLS_ABOVE

    settings.LLM_KIT = {**settings.LLM_KIT, "DEFER_TOOLS_ABOVE": 5}
    scripts[A] = ["hi"]
    agents.run("t.many", "x", user=world["alice"])
    assert set(seen(A)[-1]["tools"]) == {"find_tools"}

    temp_agents("t.never", touchpoint="tests.assistant", tools=tools.select(categories=["testapp"]), defer_tools=False)
    scripts[A] = ["hi"]
    agents.run("t.never", "x", user=world["alice"])
    assert "find_tools" not in seen(A)[-1]["tools"]


def test_only_the_most_recently_found_tools_stay_loaded(world, scripts, temp_agents, settings):
    from llm_kit import tools

    settings.LLM_KIT = {**settings.LLM_KIT, "MAX_LOADED_TOOLS": 2}
    temp_agents("t.lazy", touchpoint="tests.assistant", tools=tools.select(categories=["testapp"]), defer_tools=True)
    scripts[A] = [
        call("find_tools", {"query": "invoices"}),
        call("find_tools", {"query": "notes"}),
        "done",
    ]
    agents.run("t.lazy", "x", user=world["alice"])
    last = set(seen(A)[-1]["tools"]) - {"find_tools"}
    assert len(last) == 2 and all("note" in name for name in last)


# ------------------------------------------------------------- command and admin


def test_agents_command(world):
    from io import StringIO

    from django.core.management import call_command

    override("tests.helper", paused="off for now")
    out = StringIO()
    call_command("llm_kit_agents", stdout=out)
    text = out.getvalue()
    assert "tests.assistant  [touchpoint tests.assistant]" in text
    assert "subagents: tests.researcher, tests.newsroom" in text
    assert "tests.newsroom  [code]" in text
    assert "paused: off for now" in text
    assert "problem" not in text

    out = StringIO()
    call_command("llm_kit_agents", "--user", "carol", stdout=out)
    assert "tools: whoami" in out.getvalue()


def test_run_tree_in_the_admin(admin_client):
    import uuid

    from django.utils import timezone

    from llm_kit.models import LLMRun

    root = LLMRun.objects.create(
        run_id=uuid.uuid4(), name="tests.assistant", agent="tests.assistant", started_at=timezone.now()
    )
    child = LLMRun.objects.create(
        run_id=uuid.uuid4(),
        name="tests.researcher",
        agent="tests.researcher",
        parent_run_id=root.run_id,
        depth=1,
        started_at=timezone.now(),
    )
    page = admin_client.get(f"/admin/llm_kit/llmrun/{child.pk}/change/").content.decode()
    assert "tests.assistant</a>" in page and "tests.researcher</a>" in page and "(this run)" in page
    listing = admin_client.get("/admin/llm_kit/llmrun/").content.decode()
    assert "↳ tests.researcher (depth 1)" in listing


# ----------------------------------------------------- public tools, history


def test_public_tools_reach_visitors_and_runs_without_a_user(temp_agents, scripts, world):
    from llm_kit.tools import registry as tool_registry

    temp_agents("t.front", tools=tools_select_public(), touchpoint="tests.helper")
    scripts[H] = ["ok", "ok", "ok"]
    agents.run("t.front", "hours?")  # a Celery-style run: no user
    assert seen(H)[-1]["tools"] == ["opening_hours"]
    from django.contrib.auth.models import AnonymousUser

    agents.run("t.front", "hours?", user=AnonymousUser())
    assert seen(H)[-1]["tools"] == ["opening_hours"]
    # Anyone gets public tools, and only those: carol (no permissions) gets whoami too.
    assert [e.name for e in tool_registry.entries_for(None)] == ["opening_hours"]
    assert {"opening_hours", "whoami"} <= {e.name for e in tool_registry.entries_for(world["carol"])}


def test_model_tools_cannot_be_public():
    from django.core.exceptions import ImproperlyConfigured

    from llm_kit.tools import registry as tool_registry
    from llm_kit.tools.caller import PUBLIC

    entry = tool_registry.ToolEntry("x", "x", "c", "find", (PUBLIC,), None)
    with pytest.raises(ImproperlyConfigured, match="can't be PUBLIC"):
        tool_registry._add_entry(entry)


def test_history_limits_what_the_model_sees_not_what_is_kept(temp_agents, scripts):
    temp_agents("t.short", history=60, touchpoint="tests.helper")
    scripts[H] = ["first answer " * 10, "second answer " * 10, "third"]
    thread = "short-1"
    agents.run("t.short", "first question " * 10, thread_id=thread)
    agents.run("t.short", "second question " * 10, thread_id=thread)
    agents.run("t.short", "third question", thread_id=thread)
    sent = [m.content for m in seen(H)[-1]["messages"] if m.type != "system"]
    assert not any("first question" in c for c in sent)  # trimmed away
    assert sent[-1] == "third question"
    state = get_graph("t.short").get_state({"configurable": {"thread_id": thread}})
    assert len(state.values["messages"]) == 6  # the checkpoint keeps everything


def tools_select_public():
    from llm_kit import tools

    return tools.select(categories=["public"])


def test_long_tool_results_are_cut_with_a_note(temp_agents, scripts):
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    @tool
    def big_page() -> str:
        """A long page."""
        return "x" * 500

    temp_agents("t.reader", tools=[big_page], tool_result_chars=100)
    scripts[H] = [AIMessage(content="", tool_calls=[{"name": "big_page", "args": {}, "id": "b1"}]), "read it"]
    result = agents.run("t.reader", "read")
    (reply,) = tool_replies(result)
    assert reply.startswith("x" * 100) and "400 characters omitted" in reply


def _saved(thread_id):
    from llm_kit.runtime.graphs import get_checkpointer

    return get_checkpointer().get_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}) is not None


def test_a_throwaway_run_leaves_no_saved_state(world, scripts):
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "A-1?"}, id="d9"), "done"]
    scripts[R] = [call("Report", {"answer": "open"})]
    result = agents.run("tests.assistant", "check A-1", user=world["alice"])  # no thread: throwaway
    assert result.text == "done"
    assert not _saved(result.thread_id)
    assert not _saved(f"{result.thread_id}/tests.researcher/d9")  # nor its subagent's


def test_deleting_a_thread_deletes_its_subagents_threads(world, scripts):
    from llm_kit.models import Thread

    thread = Thread.objects.create(graph="tests.assistant", user=world["alice"])
    scripts[A] = [call("delegate", {"agent": "tests.researcher", "task": "A-1?"}, id="d8"), "done"]
    scripts[R] = [call("Report", {"answer": "open"})]
    agents.run("tests.assistant", "check A-1", thread=thread)
    child = f"{thread.thread_id}/tests.researcher/d8"
    assert _saved(thread.thread_id) and _saved(child)
    thread.delete()
    assert not _saved(thread.thread_id)
    from llm_kit.persistence.saver import DjangoSaver
    from llm_kit.runtime.graphs import get_checkpointer

    if isinstance(get_checkpointer(), DjangoSaver):  # other savers have no way to find them by prefix
        assert not _saved(child)


def test_your_own_callbacks_run_alongside_recording(temp_agents, scripts):
    from langchain_core.callbacks import BaseCallbackHandler

    class Ends(BaseCallbackHandler):
        def __init__(self):
            self.ends = 0

        def on_llm_end(self, response, **kwargs):
            self.ends += 1

    mine = Ends()
    temp_agents("t.watched")
    scripts[H] = ["hi"]
    agents.run("t.watched", "hello", callbacks=[mine])
    assert mine.ends == 1


# ------------------------------------------------------------- agents.run inside a running agent


@pytest.fixture
def code_agent():
    names = []

    def declare(name, fn):
        names.append(name)
        return agents.agent.code(name, description=f"{name} for a test")(fn)

    yield declare
    for name in names:
        agent_spec._unregister(name)


def _recorded(settings):
    from llm_kit.core.observability import flush
    from llm_kit.observability.setup import configure

    flush()
    settings.LLM_KIT = {**settings.LLM_KIT, "RECORD_SINKS": ["database"]}
    configure()


def test_agents_run_inside_an_agent_joins_its_request(world, scripts, settings, code_agent):
    from llm_kit.core.observability import flush, recorder
    from llm_kit.models import LLMRun

    seen_inside = {}

    def orchestrate(task, ctx):
        # Not a declared subagent: plain code that runs an agent, as an orchestrator would.
        report = agents.run("tests.researcher", task)
        seen_inside["thread"] = report.thread_id
        return {"answer": report.output.answer}

    code_agent("t.orchestrator", orchestrate)
    _recorded(settings)
    try:
        scripts[R] = ["found", call("Report", {"answer": "joined"})]
        result = agents.run("t.orchestrator", "look", user=world["alice"], thread_id="orch-1")
        assert flush()
    finally:
        recorder.configure([], None)

    assert result.output == {"answer": "joined"}
    assert seen_inside["thread"].startswith("orch-1/tests.researcher/")
    root = LLMRun.objects.get(thread_id="orch-1", parent_run_id=None)
    sub = LLMRun.objects.get(parent_run_id=root.run_id)
    assert (sub.agent, sub.depth, sub.thread_id) == ("tests.researcher", 1, seen_inside["thread"])
    assert sub.user == str(world["alice"].pk)  # the request's caller
    assert root.calls == 2  # the nested run's model call counts towards the request
    assert "find_invoices" in seen(R)[0]["tools"]  # alice's tools: it acted for her


def test_a_nested_run_is_limited_by_the_requests_depth(world, scripts, settings, code_agent):
    from llm_kit.core.agents.delegate import Refused

    settings.LLM_KIT = {**settings.LLM_KIT, "AGENT_MAX_DEPTH": 0}

    def orchestrate(task, ctx):
        try:
            agents.run("tests.researcher", task)
        except Refused as e:
            return f"refused: {e}"
        return "ran"

    code_agent("t.orchestrator", orchestrate)
    assert agents.run("t.orchestrator", "x", user=world["alice"]).text.startswith("refused: ")


def test_join_false_starts_a_separate_request(world, scripts, settings, code_agent):
    from llm_kit.core.observability import flush, recorder
    from llm_kit.models import LLMRun

    def orchestrate(task, ctx):
        return agents.run("tests.researcher", task, user=ctx.caller.user, join=False).output.answer

    code_agent("t.orchestrator", orchestrate)
    _recorded(settings)
    try:
        scripts[R] = ["found", call("Report", {"answer": "apart"})]
        agents.run("t.orchestrator", "x", user=world["alice"], thread_id="orch-2")
        assert flush()
    finally:
        recorder.configure([], None)
    assert LLMRun.objects.filter(parent_run_id__isnull=False).count() == 0
    assert LLMRun.objects.filter(agent="tests.researcher", depth=0).count() == 1


def test_agents_run_retry_reaches_the_model_calls(world, scripts, monkeypatch):
    from llm_kit.core.touchpoints import RetryPolicy, get_touchpoint

    seen_policies = []
    original = type(get_touchpoint("tests.researcher")).model

    def spy(self, *a, **kw):
        llm = original(self, *a, **kw)
        seen_policies.append(getattr(llm, "retry", None))
        return llm

    monkeypatch.setattr(type(get_touchpoint("tests.researcher")), "model", spy)
    scripts[R] = ["found", call("Report", {"answer": "ok"})]
    agents.run("tests.researcher", "x", user=world["alice"], retry="batch")
    assert seen_policies and all(p == RetryPolicy.BATCH for p in seen_policies)


def test_a_touchpoint_called_inside_an_agent_joins_its_run(world, scripts, settings, code_agent):
    from llm_kit.core.observability import flush, recorder
    from llm_kit.core.touchpoints import RetryPolicy, get_touchpoint
    from llm_kit.models import LLMCall, LLMRun

    seen_inside = {}

    def orchestrate(task, ctx):
        helper = get_touchpoint("tests.helper")
        seen_inside["retry"] = helper.model().retry  # the request's policy, no config passed
        return helper.complete(task).content  # no config: joins the running agent

    code_agent("t.orchestrator", orchestrate)
    _recorded(settings)
    try:
        scripts[H] = ["helped"]
        result = agents.run("t.orchestrator", "help", user=world["alice"], thread_id="orch-3", retry="batch")
        assert flush()
    finally:
        recorder.configure([], None)

    assert result.text == "helped"
    assert seen_inside["retry"] == RetryPolicy.BATCH
    assert LLMRun.objects.count() == 1  # no separate run for the touchpoint call
    root = LLMRun.objects.get()
    assert (root.thread_id, root.calls) == ("orch-3", 1)
    call_row = LLMCall.objects.get()
    assert (call_row.run_id, call_row.touchpoint) == (root.run_id, "tests.helper")
    assert call_row.user == str(world["alice"].pk)


def test_a_touchpoint_called_outside_an_agent_is_its_own_run(settings, scripts):
    from llm_kit.core.observability import flush, recorder
    from llm_kit.core.touchpoints import get_touchpoint
    from llm_kit.models import LLMRun

    _recorded(settings)
    try:
        scripts[H] = ["alone"]
        assert get_touchpoint("tests.helper").complete("hi").content == "alone"
        assert flush()
    finally:
        recorder.configure([], None)
    assert list(LLMRun.objects.values_list("name", flat=True)) == ["tests.helper"]
