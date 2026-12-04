"""llm_kit.core must stay importable and usable without Django."""

import subprocess
import sys
import textwrap


def run_isolated(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": "src", "PATH": ""},
    )


def test_core_never_imports_django():
    result = run_isolated(
        """
        import pkgutil, importlib, sys
        import llm_kit.core as core
        for mod in pkgutil.walk_packages(core.__path__, "llm_kit.core."):
            importlib.import_module(mod.name)
        bad = sorted(m for m in sys.modules if m == "django" or m.startswith("django."))
        assert not bad, bad
        print("ok")
        """
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_core_runs_a_graph_without_django():
    result = run_isolated(
        """
        import asyncio
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import START, END, MessagesState, StateGraph
        from langchain_core.messages import AIMessage
        from llm_kit.core import config
        from llm_kit.core.graphs import GraphRegistry
        from llm_kit.core.runs import astream_run, build_config, build_input

        def reply(state):
            return {"messages": [AIMessage(content=[{"type": "text", "text": "hi"}])]}

        b = StateGraph(MessagesState)
        b.add_node("reply", reply)
        b.add_edge(START, "reply")
        b.add_edge("reply", END)

        config.configure({"STREAM_MODES": ["updates"]})
        reg = GraphRegistry(targets=lambda: {"g": b}, checkpointer=InMemorySaver)

        async def main():
            cfg = build_config("t1", {"config": {"configurable": {"thread_id": "evil"}}})
            assert cfg["configurable"]["thread_id"] == "t1"
            return [e["event"] async for e in astream_run(reg.get(), build_input({"message": "x"}), cfg)]

        print(asyncio.run(main()))
        """
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['update', 'end']"


def test_message_text_flattens_blocks():
    from langchain_core.messages import AIMessage

    from llm_kit.core.serialize import message_text

    assert message_text(AIMessage(content="plain")) == "plain"
    assert message_text(AIMessage(content=[{"type": "text", "text": "a"}, {"type": "image_url"}, "b"])) == "ab"
    assert message_text(None) == ""


BLOCK_DJANGO = """
import sys

class _NoDjango:
    def find_spec(self, name, path=None, target=None):
        if name == "django" or name.startswith("django."):
            raise ImportError(f"Django is not installed here ({name})")

sys.meta_path.insert(0, _NoDjango())
"""


def test_touchpoints_and_agents_run_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
import asyncio
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from llm_kit.core import config
from llm_kit.core.agents import agent
from llm_kit.core.agents.runner import arun, run
from llm_kit.core.touchpoints import touchpoint

class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

def fake(ref, params, api_keys):  # the factory itself, not a dotted path
    return Fake(messages=iter([AIMessage(content="hi")] * 5))

config.configure({"RECORD_SINKS": []})
tp = touchpoint("solo.cheap", default="ollama/llama3", backend=fake)
assert tp.model().invoke("x").content == "hi"

@tool
def add(a: int, b: int) -> int:
    "Add two numbers."
    return a + b

agent("solo.helper", description="d", touchpoint="solo.cheap", tools=[add], prompt="Be brief.")
assert run("solo.helper", "say hi").text == "hi"
assert asyncio.run(arun("solo.helper", "again")).text == "hi"
assert not [m for m in sys.modules if m == "django" or m.startswith("django.")]
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_recording_media_and_background_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
import tempfile
from llm_kit.core import config, observability
from llm_kit.core.errors import ConfigError
from llm_kit.core.media import FileStorage, Media, set_default_storage
from llm_kit.core.observability import LogSink, build_sinks, recorder
from llm_kit.core.touchpoints import touchpoint

config.configure({})
observability.setup()  # RECORD_SINKS unset: the log sink
assert [type(s) for s in recorder.sinks] == [LogSink]
config.configure({"RECORD_SINKS": []})
observability.setup()
assert recorder.sinks == []
try:
    build_sinks(["database"])
    raise AssertionError("database sink built without Django")
except ConfigError as e:
    assert "Django" in str(e)

try:
    Media.of(b"x").save()
    raise AssertionError("saved without a storage")
except ConfigError:
    pass
with tempfile.TemporaryDirectory() as root:
    storage = FileStorage(root)
    set_default_storage(storage)
    first = Media.of(b"abc", mime_type="text/plain").save(name="a/b.txt")
    second = Media.of(b"def", mime_type="text/plain").save(name="a/b.txt")
    assert (first, second) == ("a/b.txt", "a/b_1.txt"), (first, second)
    assert storage.open(second).read() == b"def"
    try:
        storage.save("../escape.txt", open(storage.path(first), "rb"))
        raise AssertionError("saved outside the root")
    except ValueError:
        pass

print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_setup_wires_catalogue_keys_limits_breaker_and_budgets_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
import llm_kit.core
from llm_kit.core import observability
from llm_kit.core.errors import BudgetExceeded
from llm_kit.core.touchpoints import touchpoint
from llm_kit.core.touchpoints.env import default_env
from llm_kit.core.touchpoints.ratelimit import RateLimited

used = []

def fake(ref, params, api_keys):
    used.append((ref, list(api_keys)))
    reply = AIMessage(content="hi", usage_metadata={"input_tokens": 1000, "output_tokens": 1000, "total_tokens": 2000})
    return GenericFakeChatModel(messages=iter([reply] * 5))

class Keep:
    def __init__(self):
        self.calls = []
    def write(self, calls, runs, tools):
        self.calls += calls

sink = Keep()
env = llm_kit.core.setup(
    {"CREDENTIALS": lambda provider: "sk-test" if provider == "openai" else None,
     "RATE_LIMITS": {"anthropic/*": {"rpm": 1}}},
    overrides={"solo.over": {"default": "openai/gpt-4o-mini"}},
    sinks=[sink],
)
assert default_env() is env

# Catalogue: the bundled snapshot, by every kind of ref; prices for the recorder.
assert env.lookup("openai/gpt-4o-mini").ref == "openai/gpt-4o-mini"
assert env.lookup("openai:gpt-4o-mini").ref == "openai/gpt-4o-mini"
assert env.lookup("gpt-4o-mini").ref == "openai/gpt-4o-mini"  # a bare id: the first-party provider
assert env.lookup("nobody/nothing") is None
assert env.prices("openai/gpt-4o-mini")["price_input"]

# Keys from CREDENTIALS; an admin-style override picks the model.
tp = touchpoint("solo.over", default="openai/gpt-4.1", backend=fake)
assert tp.model().invoke("x").content == "hi"
assert used[-1] == ("openai/gpt-4o-mini", ["sk-test"]), used

# Recorded with a cost from the catalogue.
observability.flush()
call = sink.calls[-1]
assert call.model == "openai/gpt-4o-mini" and call.cost and call.cost > 0, call

# Rate limits from RATE_LIMITS (a pattern): the second call this minute has no slot.
limited = touchpoint("solo.limited", default="anthropic/claude-haiku-4-5", backend=fake)
import os
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test"
limited.model().invoke("x")
try:
    limited.model().invoke("x")
    raise AssertionError("no rate limit")
except RateLimited:
    pass

# The breaker: a provider that keeps failing is skipped for its fallback.
for _ in range(5):
    env.breaker.record("openai", False, "rate_limit")
assert env.circuit_open("openai")
both = touchpoint("solo.both", default="openai/gpt-4o-mini", fallbacks=["ollama/llama3"], backend=fake)
both.model().invoke("x")
assert used[-1][0] == "ollama/llama3", used[-1]

# Budgets: a touchpoint's daily budget, counted from recorded spend.
env.breaker.reset()
spender = touchpoint("solo.budget", default="openai/gpt-4o-mini", backend=fake, daily_budget="0.000001")
spender.model().invoke("x")
observability.flush()
try:
    spender.model()
    raise AssertionError("over budget, still allowed")
except BudgetExceeded:
    pass
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_threads_background_runs_and_streaming_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
import asyncio, json
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, END, MessagesState, StateGraph
from langchain_core.messages import AIMessage
from llm_kit.core import config
from llm_kit.core.background import Background, RunBusy, executors
from llm_kit.core.graphs import GraphRegistry
from llm_kit.core.streaming import RunServer
from llm_kit.core.threads import NotAllowed, Owner, Threads

def reply(state):
    return {"messages": [AIMessage(content="echo: " + state["messages"][-1].content)]}

b = StateGraph(MessagesState)
b.add_node("reply", reply)
b.add_edge(START, "reply")
b.add_edge("reply", END)
saver = InMemorySaver()
config.configure({"STREAM_MODES": ["updates"]})
reg = GraphRegistry(targets=lambda: {"chat": b}, checkpointer=lambda: saver)

finished = []
threads = Threads(graphs=reg.get)
bg = Background(graphs=reg, threads=threads.store, on_finished=[lambda **kw: finished.append(kw["status"])])
me, other = Owner(user="u1", tenant="t1"), Owner(user="u2", tenant="t1")

# Threads: owners, keys, the rules.
thread = threads.create("chat", me, title="hi")
assert [t.id for t in threads.for_owner(me)] == [thread.id] and threads.for_owner(other) == []
try:
    threads.get(thread.id, other)
    raise AssertionError("another user's thread")
except NotAllowed:
    pass
keyed = threads.open("chat", key="whatsapp:1", tenant="t1")
assert threads.open("chat", key="whatsapp:1", tenant="t1").id == keyed.id
assert threads.open("chat", key="whatsapp:1", tenant="t2").id != keyed.id
try:
    threads.get(keyed.id, me)
    raise AssertionError("a keyed thread is for code only")
except NotAllowed:
    pass

# A background run in a thread, watched from its first event.
run = bg.start(thread, {"message": "hi"}, me)
assert executors.join(run.run_id, 10)
run = bg.get_run(run.run_id, me)
assert run.status == "done", (run.status, run.error)
try:
    bg.get_run(run.run_id, other)
    raise AssertionError("another user's run")
except NotAllowed:
    pass

async def collect(it):
    return [e async for e in it]

events = asyncio.run(collect(bg.watch(run, after=0)))
assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
assert events[-1]["event"] == "status" and events[-1]["data"]["status"] == "done"
assert finished == ["done"]

# One run at a time: refused, or queued behind the busy one; a waiting run can be cancelled.
held = Background(graphs=reg, threads=threads.store, executor=lambda run_id: None)
first = held.start(thread, {"message": "a"}, me)
try:
    held.start(thread, {"message": "b"}, me)
    raise AssertionError("busy thread")
except RunBusy as e:
    assert e.run.run_id == first.run_id
second = held.start(thread, {"message": "b"}, me, queue=True)
assert second.status == "waiting" and [r.run_id for r in held.waiting_runs(thread)] == [second.run_id]
assert held.cancel(second) and held.get_run(second.run_id).status == "cancelled"
assert held.cancel(first) and held.active_run(thread) is None

# The SSE endpoints' logic: a framework only maps Reply to its response.
server = RunServer(threads, bg)

async def endpoints():
    assert (await server.stream({"message": "x"}, Owner())).status == 401
    reply = await server.stream(json.dumps({"message": "yo", "graph": "chat"}), me)
    text = "".join([chunk async for chunk in reply.sse()])
    assert text.startswith("event: thread") and "echo: yo" in text and "event: end" in text
    reply = await server.stream({"message": "again", "background": True}, me, thread_id=thread.id)
    got = [e async for e in reply.events]
    assert got[0]["event"] == "run" and got[-1]["data"]["status"] == "done"
    assert (await server.watch(got[0]["data"]["id"], other)).status == 404
    assert (await server.stream({"message": "x"}, other, thread_id=thread.id)).status == 403

asyncio.run(endpoints())
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_wakes_fire_tick_chain_and_pause_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, END, MessagesState, StateGraph
from langchain_core.messages import AIMessage
from llm_kit.core import config
from llm_kit.core.background import Background, executors
from llm_kit.core.graphs import GraphRegistry
from llm_kit.core.observability.spend import spend
from llm_kit.core.threads import Owner
from llm_kit.core.wakes import Wakes, after, every, set_default_wakes, wake

def reply(state):
    return {"messages": [AIMessage(content="did: " + state["messages"][-1].content)]}

b = StateGraph(MessagesState)
b.add_node("reply", reply)
b.add_edge(START, "reply")
b.add_edge("reply", END)
saver = InMemorySaver()
config.configure({"STREAM_MODES": ["updates"], "WAKE_PAUSE_AFTER": 2})
reg = GraphRegistry(targets=lambda: {"chat": b}, checkpointer=lambda: saver)

bg = Background(graphs=reg)
engine = Wakes(background=bg)
set_default_wakes(engine)  # where sources (after(), schedules) fire

# The ticker: a slot fires once, however many tickers run.
wake("x.hourly", graph="chat", when=every("1h"), task="hourly round", thread="new")
T0 = datetime(2026, 12, 4, 10, 20, tzinfo=UTC)
assert engine.tick(T0) == []
stale = engine.ensure_states(T0)
made = engine.tick(T0 + timedelta(hours=1))
assert [log.outcome for log in made] == ["started"] and made[0].at.hour == 11
engine.load_states = lambda now: stale  # a second ticker that read before the first claimed
assert engine.tick(T0 + timedelta(hours=1)) == []
del engine.load_states
assert executors.join(made[0].run.run_id, 10)

# A key makes a repeat harmless; a chained wake runs after the first one's run.
wake("x.first", graph="chat", when=every("1d"), task="first {data[n]}", thread="new")
wake("x.second", graph="chat", when=after(wake="x.first"), task="review: {data[summary]}", thread="new")
first = engine.fire("x.first", {"n": 1}, key="evt-1")
assert first.outcome == "started" and engine.fire("x.first", {"n": 1}, key="evt-1") is None
assert executors.join(first.run.run_id, 10)
second = [log for log in engine.store.logs if log.wake == "x.second"]
assert len(second) == 1 and second[0].depth == 1, second
assert second[0].data["summary"] == "did: first 1"
assert executors.join(second[0].run.run_id, 10)

# Standing threads: one per wake and user, and a second event queues behind a busy run.
held = Background(graphs=reg, executor=lambda run_id: None)
desk = Wakes(background=held)
wake("x.desk", graph="chat", when=every("1d"), task="desk", act_as="u1")
one, two = desk.fire("x.desk"), desk.fire("x.desk")
assert (one.outcome, two.outcome) == ("started", "queued")
assert one.run.thread_id == two.run.thread_id and one.run.user_id == "u1"

# Limits, budgets and pausing after failures in a row.
wake("x.capped", graph="chat", when=every("1d"), task="t", thread="new", limit="1/h")
assert [desk.fire("x.capped").outcome for _ in range(2)] == ["started", "limited"]
wake("x.priced", graph="chat", when=every("1d"), task="t", thread="new", budget=0.5)
assert desk.fire("x.priced").outcome == "started"
spend.observe(SimpleNamespace(status="ok", cost=Decimal("0.6"), tags={"wake": "x.priced"}, touchpoint="", key_owner=""))
over = desk.fire("x.priced")
assert over.outcome == "refused" and "budget" in over.error, over
paused = []
desk.on_paused.append(lambda **kw: paused.append(kw["wake"]))
wake("x.flaky", graph="chat", when=every("1d"), task=lambda e: 1 / 0, thread="new")
assert [desk.fire("x.flaky").outcome for _ in range(3)] == ["error", "error", "paused"]
assert paused == ["x.flaky"]
desk.resume("x.flaky")
assert desk.store.get_state("x.flaky").enabled
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_scoped_settings_keys_and_budgets_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
import llm_kit.core
from llm_kit.core import observability
from llm_kit.core.errors import BudgetExceeded
from llm_kit.core.scoped import KeyPolicy, Param, Settable, Setting
from llm_kit.core.scoped.registry import definition, register
from llm_kit.core.scoped.service import NotPermitted, default_scoped
from llm_kit.core.threads import Owner
from llm_kit.core.touchpoints import touchpoint
from llm_kit.core.touchpoints.policy import ClientChoice
from llm_kit.core.touchpoints.touchpoint import with_caller

used = []

def fake(ref, params, api_keys):
    used.append((ref, dict(params), list(api_keys)))
    reply = AIMessage(content="hi", usage_metadata={"input_tokens": 1000, "output_tokens": 1000, "total_tokens": 2000})
    return GenericFakeChatModel(messages=iter([reply] * 5))

env = llm_kit.core.setup({
    "CREDENTIALS": lambda provider: "sk-platform" if provider == "openai" else None,
    "ENCRYPTION_KEYS": ["a test encryption key"],
    "BYOK_SCOPES": ["tenant", "user"],
    "BUDGET_PERIODS": ["day"],
    "BUDGET_EDITORS": {"user": ["user"]},
    "SCOPE_PERMISSIONS": {"tenant": lambda user, tenant: user == "boss"},
})
scoped = default_scoped()
alice, boss = Owner(user="alice", tenant="acme"), Owner(user="boss", tenant="acme")
admin, visitor = Owner(user="root", staff=True), Owner(visitor="v1", tenant="acme")

tp = touchpoint(
    "solo.scoped",
    default="openai/gpt-4o-mini",
    choice=ClientChoice(allow=["openai/*"]),
    settable=Settable(
        model=("tenant", "user"),
        params={"temperature": Param("number", min=0, max=1, scopes=("user",))},
        keys=KeyPolicy.OWN_THEN_PLATFORM,
    ),
    backend=fake,
)

# Who may change what: users themselves, the tenant per SCOPE_PERMISSIONS, the platform its staff.
assert scoped.can_edit(alice, "user") and not scoped.can_edit(visitor, "user")
assert scoped.can_edit(boss, "tenant") and not scoped.can_edit(alice, "tenant")
assert scoped.can_edit(admin, "platform") and not scoped.can_edit(alice, "platform")
try:
    scoped.save(alice, "tenant", "model", "openai/gpt-4.1", touchpoint="solo.scoped")
    raise AssertionError("alice saved the tenant's model")
except NotPermitted:
    pass

# A saved model choice may name what the catalogue lists inside the touchpoint's bounds.
options = [o["value"] for o in definition("model", "solo.scoped").options(alice)]
assert "openai/gpt-4.1" in options and all(o.startswith("openai/") for o in options), options[:5]
try:
    scoped.save(boss, "tenant", "model", "anthropic/claude-haiku-4-5", touchpoint="solo.scoped")
    raise AssertionError("a model outside the bounds was saved")
except ValueError:
    pass

# Saved values apply to the caller's calls: the tenant's model, the user's temperature.
scoped.save(boss, "tenant", "model", "openai/gpt-4.1", touchpoint="solo.scoped")
scoped.save(alice, "user", "param.temperature", 0.3, touchpoint="solo.scoped")
tp.model(caller=alice).invoke("x")
assert used[-1][0] == "openai/gpt-4.1" and used[-1][1].get("temperature") == 0.3, used[-1]
tp.model().invoke("x")  # nobody: the defaults
assert used[-1][0] == "openai/gpt-4o-mini" and "temperature" not in used[-1][1], used[-1]

# Settings of your own: narrowest saved value, else the default; a platform admin acts on a tenant.
register(Setting("app.tone", type="choice", choices=["friendly", "formal"], default="friendly"))
assert scoped.value("app.tone", alice) == "friendly"
scoped.save(scoped.target(admin, "tenant", "acme"), "tenant", "app.tone", "formal")
assert scoped.value("app.tone", alice) == "formal"
try:
    scoped.target(alice, "tenant", "other")
    raise AssertionError("alice acted on another tenant")
except NotPermitted:
    pass
assert scoped.clear(boss, "tenant", "app.tone") and scoped.value("app.tone", alice) == "friendly"

# Keys a user brings: stored encrypted, listed without the secret, tried before the platform's.
row = scoped.add_key(alice, "user", "openai", "sk-alice-0123456789")
assert row["fingerprint"].startswith("…6789") and "sk-alice" not in str(scoped.list_keys(alice, "user"))
assert scoped.keys.list("user", "alice")[0].key_encrypted != "sk-alice-0123456789"
before = len(used)
tp.model(caller=alice).invoke("x")  # one attempt per owner: hers, then the platform's
assert [u[2] for u in used[before:]] == [["sk-alice-0123456789"], ["sk-platform"]], used[before:]
assert scoped.remove_key(alice, "user", row["id"])
before = len(used)
tp.model(caller=alice).invoke("x")
assert [u[2] for u in used[before:]] == [["sk-platform"]], used[before:]
try:
    scoped.add_key(visitor, "user", "openai", "sk-visitor-0123456789")
    raise AssertionError("a visitor stored a key")
except NotPermitted:
    pass

# Platform keys stored in the key store come after CREDENTIALS.
scoped.add_platform_key("anthropic", "sk-ant-stored-0123")
assert env.api_keys("anthropic")[:1] == ["sk-ant-stored-0123"], env.api_keys("anthropic")

# A user's own budget, counted from their recorded calls.
budget = scoped.set_budget(alice, "user", "day", "0.000001")
assert budget["amount"] == "0.000001" and budget["spent"] == "0.0000"
config = tp.run_config(with_caller(None, alice))
tp.model(config=config).invoke("x", config=config)
observability.flush()
try:
    tp.model(caller=alice)
    raise AssertionError("over budget, still allowed")
except BudgetExceeded:
    pass
tp.model(caller=boss)  # boss has no budget
assert scoped.remove_budget(alice, "user", "day")
tp.model(caller=alice)
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_tool_catalogue_per_caller_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
import functools
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from llm_kit.core import config, tools
from llm_kit.core.agents import agent
from llm_kit.core.agents.runner import run
from llm_kit.core.errors import ConfigError
from llm_kit.core.threads import Owner
from llm_kit.core.touchpoints import touchpoint

config.configure({"RECORD_SINKS": []})
seen = []

@functools.partial(tools.register, permission="crm.view", category="crm", guidance="- Score leads with lead_score.")
@tool
def lead_score(lead_id: int, config: RunnableConfig) -> str:
    "Score a lead."
    caller = tools.caller_from(config)
    seen.append((lead_id, caller.user_id, caller.tenant_id))
    return "42"

@functools.partial(tools.register, permission=tools.PUBLIC)
@tool
def clock() -> str:
    "The time."
    return "noon"

tools.set_permission_check(lambda user, permission: (user, permission) == ("alice", "crm.view"))
alice, bob, visitor = Owner(user="alice", tenant="acme"), Owner(user="bob"), Owner(visitor="v1")

# Each caller gets the tools they may use; named permissions go through the check given.
assert {e.name for e in tools.entries_for(alice)} == {"lead_score", "clock"}
assert {e.name for e in tools.entries_for(bob)} == {"clock"}
assert {e.name for e in tools.entries_for(visitor)} == {"clock"}
assert "Score leads" in tools.guidance(tools.for_user(alice))

# An unbound tool checks the run's caller on every call.
unbound = {t.name: t for t in tools.all_tools()}["lead_score"]
refused = unbound.invoke({"lead_id": 1}, config={"configurable": {tools.CONFIG_KEY: bob}})
assert refused.startswith("Refused"), refused
assert unbound.invoke({"lead_id": 1}, config={"configurable": {}}) == tools.NO_CALLER

# An agent with a selection: the run's caller decides which tools it gets, and the tool sees them.
replies = iter([
    AIMessage(content="", tool_calls=[{"name": "lead_score", "args": {"lead_id": 7}, "id": "c1"}]),
    AIMessage(content="It scores 42."),
])

class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

touchpoint("solo.tools", default="ollama/llama3", backend=lambda ref, params, keys: Fake(messages=replies))
agent("solo.crm", description="d", touchpoint="solo.tools", tools=tools.select(categories=["crm"]), prompt="Help.")
assert run("solo.crm", "score lead 7", caller=alice).text == "It scores 42."
assert seen == [(7, "alice", "acme")], seen
assert tools.select(categories=["crm"])({"configurable": {tools.CONFIG_KEY: bob}}) == []
assert tools.select(names=["nope"]).unknown_names() == ["nope"]

# Tools by name come from the catalogue; an unknown name says so.
agent("solo.named", description="d", touchpoint="solo.tools", tools=["nope"], prompt="Help.")
try:
    run("solo.named", "x", caller=alice)
    raise AssertionError("an unknown tool name ran")
except ConfigError as e:
    assert "nope" in str(e)
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_media_jobs_webhooks_and_background_subagents_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
import hashlib, hmac, json, tempfile, threading, time
from types import SimpleNamespace
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
import llm_kit.core
from llm_kit.core.agents import agent
from llm_kit.core.agents.runner import run
from llm_kit.core.background import Background, executors
from llm_kit.core.background.engine import set_default_background
from llm_kit.core.background.subagents import REPORT_PREFIX
from llm_kit.core.media import DONE, RUNNING, JobState, Media, MediaResult, FileStorage, set_default_storage
from llm_kit.core.media import webhooks
from llm_kit.core.threads import Owner, Threads
from llm_kit.core.touchpoints import touchpoint

llm_kit.core.setup({
    "RECORD_SINKS": [],
    "CREDENTIALS": lambda provider: "sk-test",
    "MEDIA_POLL_EVERY": 0,
    "MEDIA_WEBHOOK_POLL_EVERY": 60,
    "MEDIA_WEBHOOKS": {"acme": {"verify": "hmac", "header": "X-Signature", "secret": "s3cret", "id": "job"}},
}, catalogue=False)
root = tempfile.mkdtemp()
set_default_storage(FileStorage(root))
threads = Threads()
bg = Background(threads=threads.store)
set_default_background(bg)
me, other = Owner(user="u1", tenant="t1"), Owner(user="u2", tenant="t1")

# ---- A media job in the background, woken by the provider's webhook.
finished = threading.Event()

class Video:
    def __init__(self, ref, params, keys):
        pass
    def submit(self, kind, request, **params):
        return "job-1"
    def poll(self, kind, job_id):
        if finished.is_set():
            return JobState(DONE, result=MediaResult(kind, media=[Media(data=b"mp4", mime_type="video/mp4")]))
        return JobState(RUNNING, progress=0.5)

tp = touchpoint("solo.video", default="acme/video-1", media_backend=Video)
job = tp.start_video("a cat", owner=me)
assert job.kind == "media" and job.thread_id is None, job
deadline = time.time() + 10
while not ((bg.store.get(job.run_id).result or {}).get("job")) and time.time() < deadline:
    time.sleep(0.02)
assert bg.store.get(job.run_id).result["job"]["id"] == "job-1"
time.sleep(0.2)
assert bg.store.get(job.run_id).status == "running"  # checking rarely: webhooks are on for acme

body = json.dumps({"job": "job-1"}).encode()
unsigned = SimpleNamespace(headers={}, body=body)
assert webhooks.receive("acme", unsigned) == 401
assert webhooks.receive("nobody", unsigned) == 404
finished.set()
signed = SimpleNamespace(headers={"X-Signature": hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()}, body=body)
assert webhooks.receive("acme", signed) == 204
assert executors.join(job.run_id, 10)
done = bg.get_run(job.run_id, me)
assert done.status == "done", (done.status, done.error)
saved = done.result["media"][0]["name"]
assert saved.endswith(f"jobs/{job.run_id}/1.mp4") and open(f"{root}/{saved}", "rb").read() == b"mp4", saved
try:
    bg.get_run(job.run_id, other)
    raise AssertionError("another user's media job")
except Exception as e:
    assert type(e).__name__ == "NotAllowed"
assert webhooks.receive("acme", signed) == 202  # no running job has that id now

# ---- A subagent started in the background reports back to its parent's thread.
go = threading.Event()

class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

boss_replies = iter([
    AIMessage(content="", tool_calls=[{"name": "delegate", "id": "d1", "args": {
        "agent": "solo.researcher", "task": "Is invoice A-1 paid?", "background": True}}]),
    AIMessage(content="I started the researcher."),
    AIMessage(content="The researcher says it is paid."),
])
researcher_replies = iter([AIMessage(content="A-1 is paid.")])

def researcher_model(ref, params, keys):
    go.wait(10)  # the parent's turn ends first
    return Fake(messages=researcher_replies)

touchpoint("solo.boss.tp", default="ollama/boss", backend=lambda ref, params, keys: Fake(messages=boss_replies))
touchpoint("solo.researcher.tp", default="ollama/researcher", backend=researcher_model)
agent("solo.researcher", description="Looks things up.", touchpoint="solo.researcher.tp", prompt="Answer.")
agent("solo.boss", description="Delegates.", touchpoint="solo.boss.tp", prompt="Delegate.",
      subagents=["solo.researcher"], background_subagents=True)

parent = threads.create("solo.boss", me)
first = run("solo.boss", "Check A-1.", caller=me, thread_id=parent.id)
assert first.text == "I started the researcher.", first.text
go.set()
[child] = [r for r in bg.store.all() if r.parent_thread_id == parent.id]
assert child.agents == ["solo.boss", "solo.researcher"] and child.thread_id != parent.id, child
assert executors.join(child.run_id, 10)
assert bg.store.get(child.run_id).status == "done", bg.store.get(child.run_id).error
deadline = time.time() + 10
while time.time() < deadline:
    reports = [r for r in bg.store.all() if r.reports_on_id == child.run_id]
    if reports and executors.join(reports[0].run_id, 0.1) and bg.store.get(reports[0].run_id).status == "done":
        break
    time.sleep(0.05)
else:
    raise AssertionError(f"no report: {[(r.kind, r.status, r.error) for r in bg.store.all()]}")
messages = bg.graph("solo.boss").get_state(parent.config).values["messages"]
report = [m for m in messages if REPORT_PREFIX in str(m.content)]
assert report and "A-1 is paid." in report[0].content, [m.content for m in messages]
assert messages[-1].content == "The researcher says it is paid."
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_public_packages_run_on_core_without_django():
    result = run_isolated(
        BLOCK_DJANGO
        + """
from decimal import Decimal
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
import llm_kit.core
from llm_kit import agent, agents, background, scoped, tools, touchpoint, wakes
from llm_kit.core.background import executors
from llm_kit.core.threads import NotAllowed, Owner, Threads

class Fake(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

hooked = []

def hook(run):
    hooked.append((run.graph, run.owner.user_id, dict(run.context)))

plain = lambda ref, params, keys: Fake(messages=iter([AIMessage(content="ok")]))  # noqa: E731
llm_kit.core.setup({
    "RECORD_SINKS": [],
    "SCOPE_PERMISSIONS": {"user": lambda user, scope_id: True},
    "RUN_HOOKS": [hook],
    "MODEL_BACKEND": plain,              # a factory, not only a dotted path
}, catalogue=False)
me, other = Owner(user="u1", tenant="t1"), Owner(user="u2", tenant="t1")
seen = []

@tool
def whoami(config: RunnableConfig) -> str:
    \"\"\"Who is asking.\"\"\"
    caller = tools.caller_from(config)
    seen.append((caller.user_id, caller.tenant_id))
    return f"{caller.user_id}@{caller.tenant_id}"

tools.register(whoami, permission=tools.AUTHENTICATED, category="me")
assert [t.name for t in tools.for_user(me)] == ["whoami"]
assert tools.for_user(Owner(visitor="v1")) == []

call = AIMessage(content="", tool_calls=[{"name": "whoami", "args": {}, "id": "c1"}])
replies = iter([call, AIMessage(content="done")])

def model(ref, params, keys):
    return Fake(messages=replies)

touchpoint("pub.tp", default="ollama/fake", backend=model)
agent("pub.helper", description="Helps.", touchpoint="pub.tp", prompt="Help.", tools=tools.select(categories=["me"]))
touchpoint("pub.plain.tp", default="ollama/plain")    # MODEL_BACKEND
agent("pub.plain", description="Answers.", touchpoint="pub.plain.tp", prompt="Answer.")

# agents.run for a user and tenant: the tool sees them.
assert agents.run("pub.helper", "Who am I?", user="u1", tenant="t1").text == "done"
assert seen == [("u1", "t1")], seen

# Run hooks see the run's owner and context; a thread supplies the user and tenant.
assert ("pub.helper", "u1", {}) in hooked
threads = Threads()
mine = threads.create("pub.plain", me)
hooked.clear()
assert agents.run("pub.plain", "Hi.", thread=mine, context={"channel": "sms"}).text == "ok"
assert hooked == [("pub.plain", "u1", {"channel": "sms"})], hooked

# agents.start: a background run on a new thread, watched through llm_kit.background.
background.set_default_background(background.Background(threads=threads.store))
run = agents.start("pub.plain", "Anything new?", user="u1", tenant="t1")
assert executors.join(run.run_id, 10)
assert background.get_run(run.run_id, me).status == "done", background.get_run(run.run_id, me).error
try:
    background.get_run(run.run_id, other)
except NotAllowed:
    pass
else:
    raise AssertionError("another user saw the run")

# wakes: declared and fired through llm_kit.wakes, on the installed engine.
wakes.set_default_wakes(wakes.Wakes(background=background.default_background(), threads=threads))
wakes.wake("pub.ping", agent="pub.plain", when=wakes.every("1d"), task="ping {data[n]}", act_as="u1", thread="new")
log = wakes.fire("pub.ping", {"n": 1}, key="k1")
assert log.outcome == "started", log
assert executors.join(log.run.run_id, 10)
wakes.pause("pub.ping", "testing")
assert wakes.fire("pub.ping", {"n": 2}, key="k2").outcome != "started"
wakes.resume("pub.ping")
assert isinstance(wakes.spent_today("pub.ping"), Decimal)

# scoped: settings saved and read through llm_kit.scoped.
scoped.register(scoped.Setting("pub.tone", type="choice", choices=["friendly", "formal"], default="friendly"))
assert scoped.value("pub.tone", me) == "friendly"
scoped.save(me, "user", "pub.tone", "formal")
assert scoped.value("pub.tone", me) == "formal" and scoped.value("pub.tone", other) == "friendly"

# The Django app's own names say so.
for stmt, words in [
    ("from llm_kit.wakes import on_save", "INSTALLED_APPS"),
    ("from llm_kit.tools import expose", "INSTALLED_APPS"),
    ("from llm_kit.background import run_finished", "on_finished"),
    ("import llm_kit.catalogue", "env.lookup"),
]:
    try:
        exec(stmt)
    except ImportError as e:
        assert words in str(e), (stmt, e)
    else:
        raise AssertionError(stmt)

assert not [m for m in sys.modules if m == "django" or m.startswith("django.")]
print("ok")
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
