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

tp = touchpoint("solo.video", default="ollama/llama3")
try:
    tp.start_video("a cat")
    raise AssertionError("started background media without a framework")
except ConfigError as e:
    assert "background" in str(e)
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
