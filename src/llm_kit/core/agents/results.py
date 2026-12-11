"""What running an agent returns."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel


@dataclass
class AgentResult:
    agent: str
    text: str  # the final answer
    output: Any = None  # an instance of the agent's ``output`` schema, if it has one
    messages: list = field(default_factory=list)  # this turn's messages
    steps: int = 0  # model calls this turn
    stopped: str = "done"  # done | max_steps | timeout | budget | paused
    thread_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0  # cache-read input tokens this turn (records carry cache_read_tokens)

    @property
    def ok(self) -> bool:
        return self.stopped == "done"

    def for_model(self) -> str:
        """What a parent agent gets back from ``delegate``."""
        if self.output is not None and hasattr(self.output, "model_dump_json"):
            return self.output.model_dump_json()
        return self.text or "(no answer)"


def this_turn(messages: list) -> list:
    """Messages after the last human message (the current turn)."""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            return messages[i + 1 :]
    return list(messages)


def _schema_from_path(path: str) -> type[BaseModel] | None:
    """Import a schema the checkpoint recorded by name; local classes can't be re-imported.

    The path is ``module.qualname``, both of which may contain dots, so try the longest
    module prefix first."""
    if not path or "<locals>" in path:
        return None
    from importlib import import_module

    parts = path.split(".")
    for i in range(len(parts) - 1, 0, -1):
        try:
            obj: Any = import_module(".".join(parts[:i]))
            for attr in parts[i:]:
                obj = getattr(obj, attr)
        except (ImportError, AttributeError, ValueError):
            continue
        return obj if isinstance(obj, type) and issubclass(obj, BaseModel) else None
    return None


def _result_text(final, stopped: str) -> str:
    """The answer in ``final``, without the harness's stop note.

    A run that stopped early leaves a synthetic ``(Stopped: ...)`` message in the thread (the
    model still sees it next turn), but ``text`` is what callers send to users: it carries only
    what the model actually said before stopping -- empty when it said nothing."""
    if final is None:
        return ""
    from llm_kit.core.serialize import message_text

    text = message_text(final)
    if stopped in ("done", "paused") or not (final.response_metadata or {}).get("llm_kit_synthetic"):
        # A paused agent's reason is its answer, not a placeholder: it stays.
        return text
    said, sep, _ = text.partition("\n\n(Stopped:")
    return said.rstrip() if sep else ""


def from_state(spec, state: dict, thread_id: str = "") -> AgentResult:
    messages = list(state.get("messages") or [])
    turn = this_turn(messages)
    ai = [m for m in turn if isinstance(m, AIMessage)]
    final = next((m for m in reversed(ai) if not m.tool_calls), ai[-1] if ai else None)
    output = state.get("output")
    schema = spec.output or _schema_from_path(state.get("output_schema") or "")
    if output is not None and schema is not None:
        output = schema.model_validate(output)
    usage = [m.usage_metadata or {} for m in ai]
    stopped = state.get("stopped") or "done"
    return AgentResult(
        agent=spec.name,
        text=_result_text(final, stopped),
        output=output,
        messages=turn,
        steps=sum(1 for m in ai if not (m.response_metadata or {}).get("llm_kit_synthetic")),
        stopped=stopped,
        thread_id=thread_id,
        input_tokens=sum(int(u.get("input_tokens") or 0) for u in usage),
        output_tokens=sum(int(u.get("output_tokens") or 0) for u in usage),
        cached_tokens=sum(
            int((u.get("input_token_details") or {}).get("cache_read") or u.get("cache_read_tokens") or 0)
            for u in usage
        ),
    )
