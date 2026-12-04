"""A hand-written tool's own calls keep the run's handlers, without llm-kit's recorder (#55)."""

import asyncio

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from llm_kit.core.observability.handler import ObservabilityHandler
from llm_kit.core.tools import AUTHENTICATED, Caller, ToolCatalogue


class Seen(BaseCallbackHandler):
    def __init__(self):
        self.events = []

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.events.append("model_start")

    def on_llm_end(self, response, **kwargs):
        self.events.append("model_end")

    def on_tool_start(self, serialized, input_str, **kwargs):
        self.events.append("tool_start")


class Recorder(ObservabilityHandler):
    """The kit's recorder, counting what reaches it."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def on_tool_start(self, serialized, input_str, **kwargs):
        self.seen.append("tool_start")

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self.seen.append("model_start")

    def on_llm_end(self, response, **kwargs):
        pass

    def on_tool_end(self, output, **kwargs):
        pass

    def on_chain_start(self, *args, **kwargs):
        pass

    def on_chain_end(self, *args, **kwargs):
        pass


def _catalogue():
    catalogue = ToolCatalogue()

    @tool
    def summarise(text: str, config: RunnableConfig) -> str:
        """Summarise text with a model of its own."""
        model = GenericFakeChatModel(messages=iter([AIMessage(content="short")]))
        return model.invoke(text, config).content

    @tool
    async def asummarise(text: str, config: RunnableConfig) -> str:
        """The same, async."""
        model = GenericFakeChatModel(messages=iter([AIMessage(content="short")]))
        return (await model.ainvoke(text, config)).content

    catalogue.register(summarise, permission=AUTHENTICATED)
    catalogue.register(asummarise, permission=AUTHENTICATED)
    return catalogue


def test_a_tools_own_model_calls_reach_the_runs_handlers_but_not_the_recorder_twice():
    tools = {t.name: t for t in _catalogue().for_user(Caller(user="u1"))}
    seen, recorder = Seen(), Recorder()
    config = {"callbacks": [seen, recorder]}

    assert tools["summarise"].invoke({"text": "long"}, config) == "short"
    assert seen.events.count("model_start") == 1 and "model_end" in seen.events  # the inner model
    assert recorder.seen == ["tool_start"]  # the tool once; nothing inside it

    seen.events.clear()
    recorder.seen.clear()
    assert asyncio.run(tools["asummarise"].ainvoke({"text": "long"}, config)) == "short"
    assert seen.events.count("model_start") == 1
    assert recorder.seen == ["tool_start"]
