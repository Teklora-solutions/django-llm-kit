"""Provider prompt caching: mark the stable prefix so repeats bill at the cache-read rate.

Some providers cache automatically (OpenAI, Gemini implicit caching); Anthropic and Bedrock
only cache what a request marks with ``cache_control``. When a touchpoint enables
``prompt_caching`` (itself, or ``LLM_KIT["PROMPT_CACHING"]``), each candidate that needs
explicit marking gets the last block of its system message — or of its first message when
there is no system message — marked ``{"cache_control": {"type": "ephemeral"}}``. A user
``adapt_input`` still runs first; marking applies to what it returns, per candidate.
``prompt_caching="force"`` marks every candidate, including automatic providers and models
the catalogue says cannot prompt-cache (for providers such as Gemini where explicit marking
works better than implicit caching).

Marking copies rather than mutating: the caller's messages (reused on a retry, or for the
next candidate) are left as they were. A block the caller already marked is left alone.
Below a provider's minimum prefix length the mark is a no-op server-side, so no length
check is needed here. Cached-token pricing/recording needs no help: usage comes back as
``cache_read``/``cache_creation`` and the catalogue's cache prices apply.
"""

from __future__ import annotations

import inspect
from typing import Any

from llm_kit.core.touchpoints.env import provider_of

CACHE_CONTROL = {"type": "ephemeral"}
CACHE_CONTROL_KEY = "cache_control"


def needs_explicit_marking(ref: str, info: Any, force: bool = False) -> bool:
    """Whether ``ref`` needs a cache_control mark (vs caching on its own).

    Anthropic-shaped refs (``anthropic/…``, ``bedrock/anthropic.…``, ``vertex_ai/claude-…``,
    ``openrouter/anthropic/…``) unless the catalogue says the model cannot prompt-cache.
    Automatic providers (OpenAI, Gemini) are left alone: a mark they don't expect could
    error, and they cache repeated prefixes without one. ``force=True`` marks any candidate,
    bypassing both the provider-shape check and the catalogue.
    """
    if force:
        return True
    values = getattr(info, "values", None) or {}
    if values.get("prompt_caching") is False:
        return False
    ref = ref.lower()
    return provider_of(ref) == "bedrock" or "anthropic" in ref or "claude" in ref


def _role(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("role") or message.get("type") or "")
    return str(getattr(message, "type", "") or "")


def _marked(content: Any) -> Any:
    """``content`` with its last block marked, or None when there is nothing markable."""
    if isinstance(content, str):
        if not content:
            return None
        return [{"type": "text", "text": content, CACHE_CONTROL_KEY: dict(CACHE_CONTROL)}]
    if isinstance(content, (list, tuple)):
        blocks = [dict(b) if isinstance(b, dict) else b for b in content]
        for block in reversed(blocks):
            if isinstance(block, dict) and "cache_control" not in block and block.get("type") != "tool_result":
                block[CACHE_CONTROL_KEY] = dict(CACHE_CONTROL)
                return blocks
        return None  # every block already marked (or none markable)
    return None


def _with_content(message: Any, content: Any) -> Any:
    if isinstance(message, dict):
        return {**message, "content": content}
    model_copy = getattr(message, "model_copy", None)
    if model_copy is not None:
        return model_copy(update={"content": content})
    return message


def mark(messages: Any) -> Any:
    """A copy of ``messages`` with the stable prefix marked for prompt caching."""
    if isinstance(messages, str):
        marked = _marked(messages)
        if marked is None:
            return messages
        from langchain_core.messages import HumanMessage

        return [HumanMessage(content=marked)]
    if isinstance(messages, dict):  # {"messages": [...]} chain input
        inner = messages.get("messages")
        if isinstance(inner, (list, tuple)):
            return {**messages, "messages": mark(list(inner))}
        return messages
    if not isinstance(messages, (list, tuple)):
        messages = [messages]
    target = None
    for index, message in enumerate(messages):
        role = _role(message)
        if role == "system":
            target = index
            break
        if target is None and role != "tool":
            target = index
    if target is None:
        return messages
    message = messages[target]
    content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
    marked = _marked(content)
    if marked is None:
        return messages
    return [*messages[:target], _with_content(message, marked), *messages[target + 1 :]]


def adapt_for_caching(user_adapt: Any, force: bool = False) -> Any:
    """``fn(input, ref, info)``: the user's adapter (if any), then the mark when wanted."""

    def wants(ref: str, info: Any) -> bool:
        return force or needs_explicit_marking(ref, info)

    def adapt(input: Any, ref: str, info: Any) -> Any:
        if user_adapt is None:
            return mark(input) if wants(ref, info) else input

        async def _finish(adapted: Any) -> Any:
            return mark(adapted) if wants(ref, info) else adapted

        out = user_adapt(input, ref, info)
        if inspect.isawaitable(out):

            async def _awaited() -> Any:
                return await _finish(await out)

            return _awaited()
        return mark(out) if wants(ref, info) else out

    return adapt
