"""Finding a model in the catalogue by the ref people write: ``provider/model_id`` (LiteLLM style),
``provider:model_id`` (``init_chat_model`` style), or a bare model id."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeVar

from llm_kit.core.catalogue.fields import normalise_provider

# Providers that make their own models; preferred when a bare model id is ambiguous.
FIRST_PARTY = ("anthropic", "openai", "gemini", "mistral", "xai", "deepseek", "cohere", "moonshot", "dashscope")

T = TypeVar("T")

__all__ = ["FIRST_PARTY", "find", "split_ref"]


def split_ref(ref: str) -> tuple[str | None, str]:
    """``(provider, model_id)``; the provider is None for a bare id."""
    if "/" in ref:
        provider, model_id = ref.split("/", 1)
        return normalise_provider(provider), model_id
    if ":" in ref:
        provider, model_id = ref.split(":", 1)
        return normalise_provider(provider), model_id
    return None, ref


def find(
    ref: str,
    exact: Callable[[str, str], T | None],
    by_id: Callable[[str], Iterable[T]],
    provider_of: Callable[[T], str],
) -> T | None:
    """The model ``ref`` names, using ``exact(provider, model_id)`` and ``by_id(model_id)`` lookups.

    A prefix is only taken as a provider if that lookup finds something, so ids that contain ``:``
    or ``/`` themselves (Bedrock ``...-v1:0``, OpenAI ``ft:gpt-5:acme``) still resolve. A bare id
    that several providers serve resolves to the first-party provider if there is one, else None.
    """
    ref = ref.strip()
    provider, model_id = split_ref(ref)
    if provider:
        found = exact(provider, model_id)
        if found is not None:
            return found
    candidates = list(by_id(ref))
    if len(candidates) == 1:
        return candidates[0]
    for p in FIRST_PARTY:
        for c in candidates:
            if provider_of(c) == p:
                return c
    return None
