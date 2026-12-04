"""Scoped settings, budgets and provider keys without a framework: reading, saving, who may
change what, and the env that applies them to one caller's model calls.

``Scoped`` holds the logic over three stores (``llm_kit.core.scoped.store``); what differs
between frameworks (who a user is, who is a platform admin, how a key is tried) is a method to
override. The Django app's is ``llm_kit.scoped.service.DjangoScoped``.

``who`` everywhere is an ``Owner`` (``llm_kit.core.threads``), a touchpoint ``Caller``, or a user:
anything with ``user`` and ``tenant_id``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from llm_kit.core import config as conf
from llm_kit.core.observability.spend import SpendKey, check
from llm_kit.core.scoped import SCOPES, KeyPolicy, Setting
from llm_kit.core.scoped.store import MemoryBudgetStore, MemoryKeyStore, MemoryValuesStore

__all__ = [
    "BUDGET_SCOPES",
    "COUNTS",
    "KeyCheck",
    "KeyRefused",
    "NotPermitted",
    "Scoped",
    "ScopedEnv",
    "Target",
    "UnknownSetting",
    "default_scoped",
    "set_default_scoped",
]

BUDGET_SCOPES = ("tenant", "member", "user")
COUNTS = ("all", "platform_keys")
# A refusal for these reasons still proves the provider accepted the key.
_KEY_ACCEPTED = ("rate_limit", "overloaded", "quota_exhausted", "context_length", "bad_request")


class NotPermitted(PermissionError):
    pass


class UnknownSetting(LookupError):
    pass


class KeyRefused(ValueError):
    """``add_key(..., verify=True)``: the provider refused the key; it wasn't saved."""


class KeyCheck:
    def __init__(self, ok: bool, model: str = "", error: str = "", message: str = "") -> None:
        self.ok, self.model, self.error, self.message = ok, model, error, message


class Target:
    """A platform admin acting on another tenant's or user's values (``target``)."""

    tenant = None

    def __init__(self, user: Any, ids: dict[str, str | None], who: Any = None) -> None:
        self.user, self.ids, self.who = user, ids, who

    @property
    def tenant_id(self) -> str | None:
        return self.ids.get("tenant")

    @property
    def is_staff(self) -> bool:
        return bool(getattr(self.who, "is_staff", False))


_SELF = object()


class Scoped:
    """Scoped values, budgets and keys in ``values``, ``budgets`` and ``keys`` stores (default: in
    memory). Platform admins: owners with ``staff=True`` unless ``SCOPE_PERMISSIONS["platform"]``
    says otherwise."""

    def __init__(self, values: Any = None, budgets: Any = None, keys: Any = None) -> None:
        self.values = values if values is not None else MemoryValuesStore()
        self.budgets = budgets if budgets is not None else MemoryBudgetStore()
        self.keys = keys if keys is not None else MemoryKeyStore()
        self._decrypted: dict[tuple[str, str], dict[str, list[str]]] = {}

    # ================================================================== hooks

    def now(self) -> datetime:
        return datetime.now(UTC)

    def user_of(self, who: Any) -> Any:
        return getattr(who, "user", who)

    def signed_in(self, user: Any) -> bool:
        """A signed-in, active user (ids count as signed in)."""
        if user is None:
            return False
        return bool(getattr(user, "is_authenticated", True)) and bool(getattr(user, "is_active", True))

    def user_id(self, user: Any) -> str:
        return str(getattr(user, "pk", user))

    def is_platform_admin(self, who: Any) -> bool:
        """Whether ``who`` may change platform values when ``SCOPE_PERMISSIONS`` says nothing."""
        return bool(getattr(who, "is_staff", False) or getattr(self.user_of(who), "is_staff", False))

    def updated_by(self, who: Any) -> Any:
        return None

    def values_changed(self, scope: str, scope_id: str) -> None:
        """A scope's values changed (drop caches)."""

    def budgets_changed(self, scope: str, scope_id: str) -> None:
        """A scope's budgets changed (drop caches)."""

    def keys_changed(self, scope: str, scope_id: str) -> None:
        """A scope's keys changed (drop caches)."""
        self._decrypted.pop((scope, scope_id), None)

    def period_start(self, period: str) -> datetime:
        from llm_kit.core.observability.spend import configured_period_start

        return configured_period_start(period)

    # ================================================================== who

    def scope_ids(self, who: Any) -> dict[str, str | None]:
        """The id each scope has for ``who``: None when it has none."""
        if isinstance(who, Target):
            return dict(who.ids)
        user = self.user_of(who)
        tenant = getattr(who, "tenant_id", None)
        signed_in = user is not None and bool(getattr(user, "is_authenticated", isinstance(user, (str, int))))
        return {
            "platform": "",
            "tenant": None if tenant in (None, "") else str(tenant),
            "user": self.user_id(user) if signed_in else None,
        }

    def target(self, who: Any, scope: str, scope_id: Any = None) -> Any:
        """``who`` itself, or, with ``scope_id``, the tenant or user with that id. Only someone who
        may edit the platform scope may act on another tenant or user."""
        if scope_id in (None, ""):
            return who
        if not self.can_edit(who, "platform"):
            raise NotPermitted("Only platform admins can manage another tenant's or user's settings.")
        ids: dict[str, str | None] = {"platform": "", "tenant": None, "user": None}
        if scope in ("tenant", "member"):
            ids["tenant"] = str(scope_id)
        elif scope == "user":
            ids["user"] = str(scope_id)
        else:
            raise ValueError(f"scope_id only applies to tenant, member and user scopes, not {scope!r}.")
        return Target(self.user_of(who), ids, who)

    def _hook(self, scope: str) -> Any:
        hook = (conf.get("SCOPE_PERMISSIONS") or {}).get(scope)
        if not hook:
            return None
        from llm_kit.core.graphs import import_target

        return import_target(hook) if isinstance(hook, str) else hook

    def platform_editor(self, who: Any) -> bool:
        hook = self._hook("platform")
        if hook is not None:
            return bool(hook(self.user_of(who), None))
        return self.is_platform_admin(who)

    def can_edit(self, who: Any, scope: str) -> bool:
        """Whether ``who`` may change ``scope``'s values: ``SCOPE_PERMISSIONS[scope]`` decides
        (``fn(user, tenant) -> bool``). Without one: the platform needs a platform admin, a tenant
        nobody (configure it), a user themselves."""
        user = self.user_of(who)
        if not self.signed_in(user):
            return False
        if self.scope_ids(who).get(scope) is None:
            return False
        if scope != "platform" and self.platform_editor(who):  # your admins may change every scope
            return True
        hook = self._hook(scope)
        if hook is not None:
            return bool(hook(user, getattr(who, "tenant", None)))
        if scope == "platform":
            return self.is_platform_admin(who)
        return scope == "user"

    def members(self, tenant_id: Any) -> list[str] | None:
        """The user ids of a tenant's members (``TENANT_MEMBERS``), or None when it isn't set."""
        hook = conf.get("TENANT_MEMBERS")
        if not hook or tenant_id in (None, ""):
            return None
        from llm_kit.core.graphs import import_target

        found = (import_target(hook) if isinstance(hook, str) else hook)(tenant_id)
        return [str(getattr(m, "pk", m)) for m in found]

    # ================================================================== values

    def stored(self, scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
        return self.values.load(scope, scope_id)

    def lookup(self, key: str, who: Any, touchpoint: str = "", scopes=SCOPES) -> tuple[Any, str] | None:
        """The narrowest saved value for ``who`` among ``scopes``, with the scope that saved it."""
        ids = self.scope_ids(who)
        for scope in reversed(SCOPES):
            if scope not in scopes or ids.get(scope) is None:
                continue
            values = self.stored(scope, ids[scope])
            if (touchpoint, key) in values:
                return values[(touchpoint, key)], scope
        return None

    def inherited(self, key: str, who: Any, scope: str, touchpoint: str = "", scopes=SCOPES) -> tuple[Any, str] | None:
        """What ``scope`` would get if it saved nothing: the value of a broader scope."""
        broader = SCOPES[: SCOPES.index(scope)]
        return self.lookup(key, who, touchpoint, scopes=[s for s in scopes if s in broader])

    def value(self, key: str, who: Any = None, *, touchpoint: str = "", default: Any = None) -> Any:
        """The value ``who`` gets: their own, else their tenant's, else the platform's, else the
        setting's default (or ``default``)."""
        from llm_kit.core.scoped.registry import definition

        setting = definition(key, touchpoint)
        scopes = setting.scopes if setting else SCOPES
        found = self.lookup(key, who, touchpoint, scopes=scopes) if who is not None else None
        if found is None and who is None:
            found = self.lookup(key, None, touchpoint, scopes=("platform",))
        if found is not None:
            return found[0]
        if setting is not None and setting.default is not None:
            return setting.default
        return default

    def _setting(self, key: str, touchpoint: str) -> Setting:
        from llm_kit.core.scoped.registry import definition

        setting = definition(key, touchpoint)
        if setting is None:
            where = f" for touchpoint {touchpoint!r}" if touchpoint else ""
            raise UnknownSetting(f"There is no setting {key!r}{where}.")
        return setting

    def _check(self, who: Any, scope: str, setting: Setting) -> str:
        if scope not in setting.scopes:
            raise NotPermitted(f"{setting.key!r} can't be set by a {scope}.")
        if not self.can_edit(who, scope):
            raise NotPermitted(f"You can't change {scope} settings.")
        return self.scope_ids(who)[scope] or ""

    def save(self, who: Any, scope: str, key: str, new_value: Any, *, touchpoint: str = "") -> Any:
        """Save ``new_value`` for ``who``'s ``scope``. Raises ``UnknownSetting``, ``NotPermitted`` or
        ``ValueError`` (the value isn't allowed). Returns the stored value."""
        setting = self._setting(key, touchpoint)
        scope_id = self._check(who, scope, setting)
        cleaned = setting.clean(new_value, who)
        self.values.save(scope, scope_id, touchpoint or "", key, cleaned, self.updated_by(who))
        self.values_changed(scope, scope_id)
        return cleaned

    def clear(self, who: Any, scope: str, key: str, *, touchpoint: str = "") -> bool:
        """Remove ``scope``'s value so it inherits again. True if there was one."""
        setting = self._setting(key, touchpoint)
        scope_id = self._check(who, scope, setting)
        deleted = self.values.delete(scope, scope_id, touchpoint or "", key)
        self.values_changed(scope, scope_id)
        return bool(deleted)

    # ================================================================== budgets

    def periods(self) -> list[str]:
        configured = conf.get("BUDGET_PERIODS")
        return list(configured.keys() if isinstance(configured, dict) else configured or ())

    def editors(self, scope: str) -> tuple[str, ...]:
        return tuple((conf.get("BUDGET_EDITORS") or {}).get(scope) or ())

    def _budget_target(self, who: Any, scope: str) -> str | None:
        """The scope id a budget of ``scope`` has for ``who`` (member budgets live on the tenant)."""
        ids = self.scope_ids(who)
        return ids["tenant"] if scope in ("tenant", "member") else ids["user"]

    def can_set(self, who: Any, scope: str) -> bool:
        return any(self.can_edit(who, editor) for editor in self.editors(scope))

    def stored_budgets(self, scope: str, scope_id: str) -> list[dict[str, Any]]:
        return self.budgets.load(scope, scope_id)

    def key_for(self, scope: str, who: Any, budget: dict[str, Any]) -> SpendKey:
        ids = self.scope_ids(who)
        if scope == "member":
            scope_id = f"{ids['tenant']}:{ids['user']}"
        else:
            scope_id = ids["tenant" if scope == "tenant" else "user"]
        return SpendKey(scope, scope_id, budget["touchpoint"], budget["period"], budget["counts"])

    def applying(self, who: Any, touchpoint: str | None = None) -> list[tuple[str, dict[str, Any]]]:
        """``(scope, budget)`` for every budget that limits ``who`` (and ``touchpoint``, if given)."""
        ids = self.scope_ids(who)
        out = []
        for scope in BUDGET_SCOPES:
            scope_id = self._budget_target(who, scope)
            if scope_id is None or (scope == "member" and ids["user"] is None):
                continue
            found = self.stored_budgets(scope, scope_id)
            if scope == "member":  # a budget set for this member replaces the all-members one
                own = self.stored_budgets("member", f"{scope_id}:{ids['user']}")
                mine = {(b["touchpoint"], b["period"]) for b in own}
                found = [*own, *(b for b in found if (b["touchpoint"], b["period"]) not in mine)]
            for budget in found:
                if touchpoint is None or budget["touchpoint"] in ("", touchpoint):
                    out.append((scope, budget))
        return out

    def check_all(self, who: Any, tp: Any) -> None:
        """Raise ``BudgetExceeded`` when any budget limiting ``who``'s calls of ``tp`` is used up."""
        for scope, budget in self.applying(who, tp.name):
            label = {"tenant": "workspace", "member": "per-member", "user": "personal"}[scope]
            if budget["touchpoint"]:
                label += f" {budget['touchpoint']!r}"
            check(self.key_for(scope, who, budget), Decimal(budget["amount"]), label)

    def resets_at(self, period: str) -> datetime | None:
        start = self.period_start(period)
        if period == "day":
            return start + timedelta(days=1)
        if period == "week":
            return start + timedelta(days=7)
        if period == "month":
            return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return None

    def describe_budget(self, scope: str, who: Any, budget: dict[str, Any], key: Any = _SELF) -> dict[str, Any]:
        from llm_kit.core.observability.spend import spend

        if key is _SELF:
            key = self.key_for(scope, who, budget)
        spent = spend.spent(key) if key is not None else Decimal(0)
        amount = Decimal(budget["amount"])
        ends = self.resets_at(budget["period"])
        return {
            "scope": scope,
            "touchpoint": budget["touchpoint"],
            "period": budget["period"],
            "amount": format(amount.normalize(), "f"),  # "500", not "5E+2"
            "counts": budget["counts"],
            "spent": str(spent.quantize(Decimal("0.0001"))),
            "remaining": str(max(amount - spent, Decimal(0)).quantize(Decimal("0.0001"))),
            "resets_at": ends.isoformat() if ends else None,
        }

    def list_budgets(self, who: Any, scope: str, member: Any = None) -> list[dict[str, Any]]:
        """The scope's budgets with what was spent. For ``member`` budgets: the all-members ones,
        or, with ``member``, the ones set for that member."""
        scope_id = self._budget_target(who, scope)
        if scope_id is None:
            raise NotPermitted(f"You have no {scope}.")
        if scope == "member" and member not in (None, ""):
            if str(member) != str(self.scope_ids(who)["user"]) and not self.can_set(who, scope):
                raise NotPermitted("You can't see other members' budgets.")
            self._check_member(who, scope_id, member)
            key_id = f"{scope_id}:{member}"
            out = []
            for b in self.stored_budgets("member", key_id):
                key = SpendKey("member", key_id, b["touchpoint"], b["period"], b["counts"])
                out.append({**self.describe_budget(scope, who, b, key=key), "member": str(member)})
            return out
        if scope == "member" and self.scope_ids(who)["user"] is None:  # an admin acting on a tenant
            return [
                {**self.describe_budget(scope, who, b, key=None), "spent": None, "remaining": None}
                for b in self.stored_budgets(scope, scope_id)
            ]
        return [self.describe_budget(scope, who, b) for b in self.stored_budgets(scope, scope_id)]

    def member_overrides(self, who: Any) -> list[dict[str, Any]]:
        """Members of ``who``'s tenant who have budgets of their own: ``[{"member", "budgets"}]``."""
        tenant = self._budget_target(who, "member")
        if tenant is None:
            return []
        ids = self.budgets.scope_ids("member", f"{tenant}:")
        return [
            {"member": i.split(":", 1)[1], "budgets": self.list_budgets(who, "member", i.split(":", 1)[1])} for i in ids
        ]

    def _check_member(self, who: Any, tenant_id: str, member: Any) -> None:
        """A tenant manager may name a member only if ``TENANT_MEMBERS`` says they belong; your
        admins may name anyone."""
        known = self.members(tenant_id)
        if known is not None:
            if str(member) not in known:
                raise ValueError(f"User {member} isn't a member of this tenant.")
            return
        if not self.platform_editor(who):
            raise NotPermitted("Setting one member's budget needs LLM_KIT['TENANT_MEMBERS'] to check membership.")

    def _checked_budget(self, who: Any, scope: str, touchpoint: str, period: str, member: Any = None) -> str:
        if scope not in BUDGET_SCOPES:
            raise ValueError(f"scope must be one of {', '.join(BUDGET_SCOPES)}.")
        if period not in self.periods():
            raise ValueError(f"period must be one of {', '.join(self.periods()) or '(none: set BUDGET_PERIODS)'}.")
        if touchpoint:
            from llm_kit.core.touchpoints import get_touchpoint

            try:
                get_touchpoint(touchpoint)
            except LookupError:
                raise ValueError(f"There is no touchpoint {touchpoint!r}.") from None
        scope_id = self._budget_target(who, scope)
        if scope_id is None:
            raise NotPermitted(f"You have no {scope}.")
        if not self.can_set(who, scope):
            raise NotPermitted(f"You can't set {scope} budgets.")
        if member not in (None, ""):
            if scope != "member":
                raise ValueError("member only applies to member budgets.")
            self._check_member(who, scope_id, member)
            return f"{scope_id}:{member}"
        return scope_id

    def set_budget(
        self,
        who: Any,
        scope: str,
        period: str,
        amount: Any,
        *,
        touchpoint: str = "",
        counts: str = "all",
        member: Any = None,
    ) -> dict[str, Any]:
        """Set (or replace) a budget. ``member`` (a user id): a ``member`` budget for that member
        only, replacing the all-members one for them."""
        scope_id = self._checked_budget(who, scope, touchpoint, period, member)
        try:
            amount = Decimal(str(amount))
        except InvalidOperation:
            raise ValueError("amount must be a number (USD).") from None
        if amount < 0:
            raise ValueError("amount can't be negative.")
        if counts not in COUNTS:
            raise ValueError(f"counts must be one of {', '.join(COUNTS)}.")
        self.budgets.save(scope, scope_id, touchpoint, period, amount, counts, self.updated_by(who))
        self.budgets_changed(scope, scope_id)
        budget = {"touchpoint": touchpoint, "period": period, "amount": amount, "counts": counts}
        if member not in (None, ""):
            key = SpendKey("member", scope_id, touchpoint, period, counts)
            return {**self.describe_budget(scope, who, budget, key=key), "member": str(member)}
        return self.describe_budget(scope, who, budget)

    def remove_budget(self, who: Any, scope: str, period: str, *, touchpoint: str = "", member: Any = None) -> bool:
        scope_id = self._checked_budget(who, scope, touchpoint, period, member)
        deleted = self.budgets.delete(scope, scope_id, touchpoint, period)
        self.budgets_changed(scope, scope_id)
        return bool(deleted)

    # ================================================================== provider keys (BYOK)

    def byok_scopes(self) -> tuple[str, ...]:
        return tuple(conf.get("BYOK_SCOPES") or ())

    def _key_scope_id(self, who: Any, scope: str, editing: bool) -> str:
        if scope not in self.byok_scopes():
            raise NotPermitted(f"A {scope} can't bring its own keys here.")
        scope_id = self.scope_ids(who).get(scope)
        if scope_id is None:
            raise NotPermitted(f"You have no {scope}.")
        if editing and not self.can_edit(who, scope):
            raise NotPermitted(f"You can't change {scope} keys.")
        return scope_id

    @staticmethod
    def describe_key(row: Any) -> dict[str, Any]:
        return {
            "id": row.pk,
            "provider": row.provider,
            "label": row.label,
            "fingerprint": row.fingerprint,
            "active": row.active,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
            "works": row.last_check_ok,
            "check_error": row.last_check_error,
        }

    def list_keys(self, who: Any, scope: str) -> list[dict[str, Any]]:
        scope_id = self._key_scope_id(who, scope, editing=False)
        return [self.describe_key(r) for r in self.keys.list(scope, scope_id)]

    def add_key(
        self, who: Any, scope: str, provider: str, key: str, label: str = "", *, verify: bool = False
    ) -> dict[str, Any]:
        """Store a key for ``who``'s ``scope``. With ``verify``, try it first and refuse it if the
        provider does (``KeyRefused``); the result is recorded on the key either way."""
        scope_id = self._key_scope_id(who, scope, editing=True)
        return self._add_key(scope, scope_id, provider, key, label, verify=verify)

    def add_platform_key(self, provider: str, key: str, label: str = "", *, verify: bool = False) -> dict[str, Any]:
        """Store one of your own provider keys (used for everyone)."""
        return self._add_key("", "", provider, key, label, verify=verify)

    def _add_key(self, scope: str, scope_id: str, provider: str, key: str, label: str, *, verify: bool) -> dict:
        from llm_kit.core.catalogue.fields import normalise_provider

        provider = normalise_provider((provider or "").strip())
        if not provider:
            raise ValueError("Give the provider, e.g. anthropic.")
        if not isinstance(key, str) or len(key.strip()) < 8:
            raise ValueError("That doesn't look like an API key.")
        row = self.keys.new(provider=provider, label=(label or "")[:100], scope=scope, scope_id=scope_id)
        row.set_key(key)
        if verify:
            result = self.check_key(provider, key.strip())
            if not result.ok:
                raise KeyRefused(f"{provider} refused the key: {result.message}")
            row.last_checked_at, row.last_check_ok = self.now(), True
        row = self.keys.add(row)
        self.keys_changed(scope, scope_id)
        return self.describe_key(row)

    def test_key(self, who: Any, scope: str, key_id: Any) -> dict[str, Any] | None:
        """Try one of the scope's keys now; returns its description with the result, or None."""
        scope_id = self._key_scope_id(who, scope, editing=True)
        row = self.keys.get(scope, scope_id, key_id)
        if row is None:
            return None
        result = self.check_stored(row)
        return {**self.describe_key(row), "message": result.message, "model": result.model}

    def remove_key(self, who: Any, scope: str, key_id: Any) -> bool:
        scope_id = self._key_scope_id(who, scope, editing=True)
        row = self.keys.get(scope, scope_id, key_id)
        if row is None:
            return False
        self.keys.delete(row)
        self.keys_changed(scope, scope_id)
        return True

    def scoped_keys(self, scope: str, scope_id: str) -> dict[str, list[str]]:
        """``{provider: [keys]}`` stored for a scope (``""``: the platform's), decrypted (kept
        until ``keys_changed``)."""
        found = self._decrypted.get((scope, scope_id))
        if found is None:
            if len(self._decrypted) > 10_000:
                self._decrypted.clear()
            found = self._decrypted[(scope, scope_id)] = self.load_keys(scope, scope_id)
        return found

    def load_keys(self, scope: str, scope_id: str) -> dict[str, list[str]]:
        import logging

        from llm_kit.core.catalogue.fields import normalise_provider

        out: dict[str, list[str]] = {}
        for row in self.keys.list(scope, scope_id, active_only=True):
            try:
                out.setdefault(normalise_provider(row.provider), []).append(row.get_key())
            except Exception as e:  # undecryptable row: skip, but say so
                logging.getLogger("llm_kit").error(
                    "llm_kit: cannot decrypt provider key %s (%s): %s", row.pk, row.provider, type(e).__name__
                )
        return out

    def model_for(self, provider: str) -> str | None:
        """A cheap chat model of ``provider`` to try a key on: the cheapest your touchpoints use,
        else the cheapest the env's catalogue lists."""
        from llm_kit.core.catalogue.fields import normalise_provider
        from llm_kit.core.touchpoints import all_touchpoints
        from llm_kit.core.touchpoints.env import default_env, provider_of

        provider = normalise_provider(provider)
        used = [ref for tp in all_touchpoints() for ref in (tp.default, *tp.fallbacks) if provider_of(ref) == provider]
        env = default_env()
        priced = []
        for ref in getattr(env, "refs", lambda: [])():
            if provider_of(ref) != provider:
                continue
            info = env.lookup(ref)
            values = (info.values or {}) if info is not None else {}
            if values.get("kind", "chat") == "chat" and values.get("price_input") is not None:
                priced.append((Decimal(str(values["price_input"])), ref))
        priced.sort()
        if used:
            cheapest = [ref for _, ref in priced if ref in used]
            return cheapest[0] if cheapest else used[0]
        return priced[0][1] if priced else None

    def check_key(self, provider: str, secret: str) -> KeyCheck:
        """Call a model of ``provider`` once with ``secret`` (and no other key)."""
        from langchain_core.messages import HumanMessage

        from llm_kit.core.observability.classify import classify_error
        from llm_kit.core.touchpoints.backends import get_factory

        ref = self.model_for(provider)
        if ref is None:
            return KeyCheck(
                ok=False, error="no_model", message=f"No model of {provider!r} is known to test the key on."
            )
        try:
            get_factory(None)(ref, {"max_tokens": 5, "temperature": 0}, [secret]).invoke([HumanMessage("Reply OK.")])
        except Exception as e:
            kind = classify_error(e)
            if kind in _KEY_ACCEPTED:
                return KeyCheck(ok=True, model=ref, message=f"The key works ({kind} on the test call).")
            return KeyCheck(ok=False, model=ref, error=kind or "error", message=f"{type(e).__name__}: {e}"[:300])
        return KeyCheck(ok=True, model=ref, message="The key works.")

    def check_stored(self, row: Any) -> KeyCheck:
        """Check a stored key and record the result on it."""
        result = self.check_key(row.provider, row.get_key())
        error = "" if result.ok else f"{result.error}: {result.message}"[:255]
        self.keys.checked(row, ok=result.ok, error=error, at=self.now())
        return result

    def suggested_providers(self) -> list[str]:
        """Providers your touchpoints may call (their defaults and fallbacks), for a key form."""
        from llm_kit.core.touchpoints import all_touchpoints
        from llm_kit.core.touchpoints.env import KEYLESS_PROVIDERS, provider_of

        found = {provider_of(ref) for tp in all_touchpoints() for ref in (tp.default, *tp.fallbacks)}
        return sorted(p for p in found if p and p not in KEYLESS_PROVIDERS)

    # ================================================================== for model calls

    def env(self, base: Any, caller: Any) -> ScopedEnv:
        """``base`` (a ``ResolutionEnv``) for ``caller``: their saved model and parameters, their
        budgets and the keys they brought apply."""
        return ScopedEnv(base, caller, self)


class ScopedEnv:
    """The resolution env for one caller: what their user and tenant saved is applied
    (``Touchpoint.env_for`` uses it through the base env's ``for_caller``)."""

    _tp = None  # set by for_touchpoint: api_keys answers for that touchpoint's key policy

    def __init__(self, base: Any, caller: Any, scoped: Scoped) -> None:
        self.base, self.caller, self.scoped = base, caller, scoped

    def __getattr__(self, name: str) -> Any:  # lookup, override, circuit_open, refs, ...
        return getattr(self.base, name)

    def for_caller(self, caller: Any) -> ScopedEnv:
        return ScopedEnv(self.base, caller, self.scoped)

    def for_touchpoint(self, tp: Any) -> ScopedEnv:
        env = ScopedEnv(self.base, self.caller, self.scoped)
        env._tp = tp
        return env

    def check_budgets(self, tp: Any) -> None:
        """``BudgetExceeded`` when a budget limiting this caller's calls of ``tp`` is used up."""
        self.scoped.check_all(self.caller, tp)

    def key_policy(self, tp: Any) -> str:
        settable = getattr(tp, "settable", None)
        policy = (settable.keys if settable is not None else None) or conf.get("KEY_POLICY") or KeyPolicy.PLATFORM_ONLY
        if policy == KeyPolicy.TENANT_CHOOSES:
            found = self.scoped.lookup("keys.policy", self.caller, scopes=("tenant",))
            chosen = found[0] if found else None
            choices = (KeyPolicy.OWN_ONLY, KeyPolicy.OWN_THEN_PLATFORM)
            policy = chosen if chosen in choices else KeyPolicy.OWN_THEN_PLATFORM
        return policy

    def own_key_sets(self, provider: str) -> list[tuple[str, list[str]]]:
        """The caller's own keys for ``provider``: the user's, then the tenant's."""
        from llm_kit.core.catalogue.fields import normalise_provider

        allowed = conf.get("BYOK_SCOPES") or ()
        ids = self.scoped.scope_ids(self.caller)
        provider = normalise_provider(provider)
        out = []
        for scope in ("user", "tenant"):
            if scope in allowed and ids.get(scope) is not None:
                keys = self.scoped.scoped_keys(scope, ids[scope]).get(provider)
                if keys:
                    out.append((scope, list(keys)))
        return out

    def key_sets(self, provider: str, tp: Any = None) -> list[tuple[str, list[str]]]:
        from llm_kit.core.touchpoints.env import KEYLESS_PROVIDERS

        if provider in KEYLESS_PROVIDERS:  # local models: nobody's key
            return [("platform", self.base.api_keys(provider))]
        policy = self.key_policy(tp) if tp is not None else KeyPolicy.PLATFORM_ONLY
        if policy == KeyPolicy.PLATFORM_ONLY:
            return [("platform", self.base.api_keys(provider))]
        own = self.own_key_sets(provider)
        if policy == KeyPolicy.OWN_ONLY:
            return own
        platform = self.base.api_keys(provider)
        return [*own, ("platform", platform)] if platform or not own else own

    def api_keys(self, provider: str) -> list[str]:
        """Every key a call may use (for "is there a key for this provider?" during resolution)."""
        return [k for _, keys in self.key_sets(provider, self._tp) for k in keys]

    def saved_model(self, tp: Any) -> tuple[str, str] | None:
        settable = tp.settable
        if settable is None or not settable.model:
            return None
        found = self.scoped.lookup("model", self.caller, tp.name, scopes=settable.model)
        if found is None or not isinstance(found[0], str) or not found[0]:
            return None
        return found[0], found[1]

    def saved_params(self, tp: Any) -> dict[str, Any]:
        settable = tp.settable
        if settable is None or not settable.params:
            return {}
        from llm_kit.core.scoped import touchpoint_settings

        out = {}
        for setting in touchpoint_settings(tp):
            if not setting.key.startswith("param."):
                continue
            found = self.scoped.lookup(setting.key, self.caller, tp.name, scopes=setting.scopes)
            if found is None:
                continue
            try:
                out[setting.key[len("param.") :]] = setting.clean(found[0])
            except ValueError:  # saved before the declaration changed: ignore it
                continue
        return out


_default: Scoped | None = None


def set_default_scoped(scoped: Scoped | None) -> None:
    global _default
    _default = scoped


def default_scoped() -> Scoped:
    global _default
    if _default is None:
        _default = Scoped()
    return _default
