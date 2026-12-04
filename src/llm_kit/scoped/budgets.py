"""Spending limits a tenant, a user, or each member of a tenant has, set by whoever you allow.

Which periods exist, and who may set each kind of budget, is yours to decide::

    LLM_KIT = {
        "BUDGET_PERIODS": ["day", "month"],               # or {"quarter": "myapp.periods:quarter_start"}
        "BUDGET_EDITORS": {                               # budget scope -> scopes that may set it
            "tenant": ["platform"],                       # your admins set each tenant's limit
            "member": ["platform", "tenant"],             # tenant managers set a per-member limit
            "user": ["user"],                             # users cap themselves
        },
    }

Budgets are checked before every model call (``Touchpoint.model``/``complete``/``embed``):
over one, the call raises ``BudgetExceeded`` and an agent stops with ``stopped="budget"``.
"""

from __future__ import annotations

from typing import Any

from llm_kit.core.observability.spend import SpendKey
from llm_kit.core.scoped.service import _SELF, BUDGET_SCOPES, COUNTS
from llm_kit.scoped.service import engine

__all__ = [
    "BUDGET_SCOPES",
    "COUNTS",
    "applying",
    "can_set",
    "check_all",
    "describe",
    "editors",
    "invalidate",
    "key_for",
    "list_for",
    "member_overrides",
    "periods",
    "remove_budget",
    "resets_at",
    "set_budget",
    "stored",
]


def periods() -> list[str]:
    return engine.periods()


def editors(scope: str) -> tuple[str, ...]:
    return engine.editors(scope)


def can_set(who, scope: str) -> bool:
    return engine.can_set(who, scope)


def stored(scope: str, scope_id: str) -> list[dict[str, Any]]:
    return engine.stored_budgets(scope, scope_id)


def invalidate(scope: str, scope_id: str) -> None:
    engine.budgets_changed(scope, scope_id)


def key_for(scope: str, who, budget: dict[str, Any]) -> SpendKey:
    return engine.key_for(scope, who, budget)


def applying(who, touchpoint: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    """``(scope, budget)`` for every budget that limits ``who`` (and ``touchpoint``, if given)."""
    return engine.applying(who, touchpoint)


def check_all(who, tp) -> None:
    """Raise ``BudgetExceeded`` when any budget limiting ``who``'s calls of ``tp`` is used up."""
    engine.check_all(who, tp)


def resets_at(period: str):
    return engine.resets_at(period)


def describe(scope: str, who, budget: dict[str, Any], key: Any = _SELF) -> dict[str, Any]:
    return engine.describe_budget(scope, who, budget, key)


def list_for(who, scope: str, member: Any = None) -> list[dict[str, Any]]:
    """The scope's budgets with what was spent. For ``member`` budgets: the all-members ones,
    or, with ``member``, the ones set for that member."""
    return engine.list_budgets(who, scope, member)


def member_overrides(who) -> list[dict[str, Any]]:
    """Members of ``who``'s tenant who have budgets of their own: ``[{"member", "budgets"}]``."""
    return engine.member_overrides(who)


def set_budget(
    who, scope: str, period: str, amount: Any, *, touchpoint: str = "", counts: str = "all", member: Any = None
):
    """Set (or replace) a budget. ``member`` (a user id): a ``member`` budget for that member only,
    replacing the all-members one for them."""
    return engine.set_budget(who, scope, period, amount, touchpoint=touchpoint, counts=counts, member=member)


def remove_budget(who, scope: str, period: str, *, touchpoint: str = "", member: Any = None) -> bool:
    return engine.remove_budget(who, scope, period, touchpoint=touchpoint, member=member)
