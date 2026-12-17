"""prompt_caching: llm-kit marks the stable prefix for providers that need explicit marking.

Recording/pricing of cache reads and writes is covered in test_observability_core; here the
mark itself, its gating, and that it composes with adapt_input per candidate.
"""

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from llm_kit.core.touchpoints import ModelInfo, touchpoint
from llm_kit.core.touchpoints.prompt_cache import CACHE_CONTROL, mark, needs_explicit_marking
from tests.test_touchpoints_core import CHAT, FakeEnv

SEEN: list = []


class Capturing(GenericFakeChatModel):
    ref_name: str = ""

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        SEEN.append((self.ref_name, list(messages)))
        self.messages = iter([AIMessage(content="ok")])
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kw)


class DownNow(Capturing):
    def _generate(self, messages, stop=None, run_manager=None, **kw):
        SEEN.append((self.ref_name, list(messages)))
        raise ConnectionError("provider down")


def backend(ref, params, keys):
    model = DownNow if ref.startswith("down/") else Capturing
    return model(messages=iter([]), ref_name=ref)


def tp(**kw):
    kw.setdefault("default", "anthropic/claude-sonnet-5-5")
    return touchpoint("t.cache", backend=backend, **kw)


def env_with(**values_by_ref):
    catalogue = {ref: ModelInfo(ref, {**CHAT, **values}) for ref, values in values_by_ref.items()}
    return FakeEnv(catalogue=catalogue)


def blocks(message):
    return message.content if isinstance(message.content, list) else None


# ------------------------------------------------------------------ the mark


def test_system_message_is_marked_and_the_original_untouched():
    msgs = [SystemMessage(content="be brief"), HumanMessage(content="hi")]
    out = mark(msgs)
    assert blocks(out[0]) == [{"type": "text", "text": "be brief", "cache_control": CACHE_CONTROL}]
    assert out[1] is msgs[1]
    assert msgs[0].content == "be brief"  # caller's copy unchanged (fallbacks/retries reuse it)


def test_first_message_when_there_is_no_system_message():
    out = mark([HumanMessage(content=[{"type": "text", "text": "template"}])])
    assert blocks(out[0])[0]["cache_control"] == CACHE_CONTROL


def test_already_marked_and_unmarkable_inputs_are_left_alone():
    marked = [SystemMessage(content=[{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}])]
    assert mark(marked)[0].content == marked[0].content
    assert mark([]) == []
    assert mark([HumanMessage(content="")]) == [HumanMessage(content="")]


def test_dict_messages_and_a_plain_string():
    out = mark([{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}])
    assert out[0]["content"][0]["cache_control"] == CACHE_CONTROL
    assert out[1]["content"] == "u"
    out = mark("hello")
    assert blocks(out[0])[0]["cache_control"] == CACHE_CONTROL


def test_needs_explicit_marking_gates_on_catalogue_and_provider_shape():
    caching = ModelInfo("anthropic/claude-x", {**CHAT, "prompt_caching": True})
    cannot = ModelInfo("anthropic/claude-x", {**CHAT, "prompt_caching": False})
    assert needs_explicit_marking("anthropic/claude-sonnet-5-5", caching)
    assert needs_explicit_marking("anthropic/claude-sonnet-5-5", None)  # unknown model, Anthropic shape
    assert needs_explicit_marking("bedrock/anthropic.claude-3-5-sonnet", None)
    assert needs_explicit_marking("vertex_ai/claude-sonnet-5-5", caching)
    assert not needs_explicit_marking("anthropic/claude-sonnet-5-5", cannot)  # catalogue says no
    # Automatic providers cache repeated prefixes themselves; a foreign mark could error there.
    assert not needs_explicit_marking("openai/gpt-5.5", ModelInfo("openai/gpt-5.5", {**CHAT, "prompt_caching": True}))
    assert not needs_explicit_marking("gemini/gemini-3.8-flash", caching)
    # force bypasses the provider-shape check and the catalogue.
    assert needs_explicit_marking("gemini/gemini-3.8-flash", None, force=True)
    assert needs_explicit_marking("openai/gpt-5.5", cannot, force=True)


# ------------------------------------------------------------------ through a touchpoint


def setup_function():
    SEEN.clear()


def test_enabled_touchpoint_marks_for_anthropic_only():
    env = env_with(
        **{
            "anthropic/claude-sonnet-5-5": {"prompt_caching": True},
            "gemini/gemini-3.8-flash": {"prompt_caching": True},
        }
    )
    t = tp(prompt_caching=True, fallbacks=["gemini/gemini-3.8-flash"])
    t.model(env=env, retry="never").invoke([SystemMessage(content="sys"), HumanMessage(content="hi")])
    ((ref, messages),) = SEEN
    assert ref.startswith("anthropic/")
    assert blocks(messages[0])[0]["cache_control"] == CACHE_CONTROL


def test_each_candidate_gets_its_own_marking():
    env = env_with(**{"gemini/gemini-3.8-flash": {"prompt_caching": True}})
    env.catalogue["down/model"] = ModelInfo("down/model", CHAT)
    env.keys["down"] = ["d"]
    t = tp(default="down/model", fallbacks=["gemini/gemini-3.8-flash"], prompt_caching=True)
    t.model(env=env, retry="never").invoke([SystemMessage(content="sys")])
    assert [ref for ref, _ in SEEN] == ["down/model", "gemini/gemini-3.8-flash"]
    assert SEEN[1][1][0].content == "sys"  # the automatic provider got no foreign mark


def test_off_by_default_and_config_and_touchpoint_precedence(monkeypatch):
    from llm_kit.core import config

    env = env_with(**{"anthropic/claude-sonnet-5-5": {"prompt_caching": True}})
    msgs = [SystemMessage(content="sys")]

    tp().model(env=env, retry="never").invoke(msgs)  # default off
    assert SEEN[-1][1][0].content == "sys"

    real = config.get
    monkeypatch.setattr(config, "get", lambda key: True if key == "PROMPT_CACHING" else real(key))
    tp().model(env=env, retry="never").invoke(msgs)  # on via LLM_KIT["PROMPT_CACHING"]
    assert blocks(SEEN[-1][1][0])[0]["cache_control"] == CACHE_CONTROL

    tp(prompt_caching=False).model(env=env, retry="never").invoke(msgs)  # touchpoint wins over config
    assert SEEN[-1][1][0].content == "sys"


def test_catalogue_saying_no_caching_wins():
    env = env_with(**{"anthropic/claude-sonnet-5-5": {"prompt_caching": False}})
    tp(prompt_caching=True).model(env=env, retry="never").invoke([SystemMessage(content="sys")])
    assert SEEN[-1][1][0].content == "sys"


def test_force_marks_automatic_providers_and_overrides_catalogue_false():
    env = env_with(**{"gemini/gemini-3.8-flash": {"prompt_caching": False}})
    t = tp(default="gemini/gemini-3.8-flash", prompt_caching="force")
    t.model(env=env, retry="never").invoke([SystemMessage(content="sys")])
    assert blocks(SEEN[-1][1][0])[0]["cache_control"] == CACHE_CONTROL


def test_force_from_config_and_invalid_value(monkeypatch):
    from llm_kit.core import config

    env = env_with(**{"gemini/gemini-3.8-flash": {"prompt_caching": True}})
    msgs = [SystemMessage(content="sys")]
    real = config.get
    monkeypatch.setattr(config, "get", lambda key: "force" if key == "PROMPT_CACHING" else real(key))
    tp(default="gemini/gemini-3.8-flash").model(env=env, retry="never").invoke(msgs)
    assert blocks(SEEN[-1][1][0])[0]["cache_control"] == CACHE_CONTROL

    tp(prompt_caching=False).model(env=env, retry="never").invoke(msgs)  # touchpoint wins over config
    assert SEEN[-1][1][0].content == "sys"

    import pytest

    from llm_kit.core.errors import ConfigError

    with pytest.raises(ConfigError, match="prompt_caching"):
        tp(prompt_caching="yes")


def test_composes_after_a_user_adapt_input_sync_and_async():
    def shout(input, ref, info):
        return [SystemMessage(content="SHOUT"), HumanMessage(content="hi")]

    async def ashout(input, ref, info):
        return shout(input, ref, info)

    env = env_with(**{"anthropic/claude-sonnet-5-5": {"prompt_caching": True}})
    t = tp(prompt_caching=True, adapt_input=shout)
    t.model(env=env, retry="never").invoke([HumanMessage(content="hi")])
    assert blocks(SEEN[-1][1][0]) == [{"type": "text", "text": "SHOUT", "cache_control": CACHE_CONTROL}]

    t2 = tp(prompt_caching=True, adapt_input=ashout)
    import asyncio

    asyncio.run(t2.model(env=env, retry="never").ainvoke([HumanMessage(content="hi")]))
    assert blocks(SEEN[-1][1][0])[0]["text"] == "SHOUT"
    assert blocks(SEEN[-1][1][0])[0]["cache_control"] == CACHE_CONTROL
