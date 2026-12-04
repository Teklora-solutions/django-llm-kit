"""Options a UI shows for a setting: the models a saved choice may name.

Without a framework they come from the env's catalogue (``LocalEnv``), checked as resolution
checks a client's pick: allow patterns (code and override), capabilities, price caps, not
hidden, and a key for the provider (keys the asker brought count)."""

from __future__ import annotations

from typing import Any

from llm_kit.core.errors import _usd


def choice_for(tp: Any):
    """The ``ClientChoice`` that bounds a saved model choice for ``tp``."""
    from llm_kit.core.touchpoints.policy import ClientChoice

    if isinstance(tp.choice, ClientChoice):
        return tp.choice
    return ClientChoice(allow=tp.settable.model_allow if tp.settable is not None else ("*",))


def model_options(tp: Any, owner: Any = None, limit: int = 200, env: Any = None) -> list[dict]:
    from llm_kit.core.touchpoints.env import default_env
    from llm_kit.core.touchpoints.resolve import check_client_pick

    env = env or default_env()
    refs = getattr(env, "refs", None)
    if refs is None:  # an env without a catalogue to list
        return []
    if owner is not None and getattr(env, "for_caller", None) is not None:
        env = env.for_caller(owner).for_touchpoint(tp)
    choice = choice_for(tp)
    override = env.override(tp.name)
    narrowed = list(override.allow) if override is not None and override.allow is not None else None
    kind = tp.requires.get("kind", "chat")
    out = []
    for ref in refs():
        info = env.lookup(ref)
        if info is None or (info.values or {}).get("kind", "chat") != kind:
            continue
        if check_client_pick(tp, ref, info, choice, narrowed, env):
            continue
        values = info.values or {}
        out.append(
            {
                "value": ref,
                "label": values.get("name") or ref,
                "price_input": None if values.get("price_input") is None else _usd(values["price_input"]),
                "price_output": None if values.get("price_output") is None else _usd(values["price_output"]),
                "context_window": values.get("context_window"),
            }
        )
        if len(out) >= limit:
            break
    return out
