"""Reading, saving and clearing scoped values, and who may change them.

The logic is ``llm_kit.core.scoped.service.Scoped``; this module's ``DjangoScoped`` keeps values,
budgets and keys in the ``ScopedSetting``, ``ScopedBudget`` and ``ProviderKey`` models, caches
them across processes, and answers "is this a platform admin?" with Django permissions.
"""

from __future__ import annotations

import threading
from decimal import Decimal
from typing import Any

from llm_kit.core.scoped import SCOPES
from llm_kit.core.scoped.service import NotPermitted, Scoped, Target, UnknownSetting
from llm_kit.runtime.versioned_cache import VersionedCache

__all__ = [
    "DjangoBudgetStore",
    "DjangoKeyStore",
    "DjangoScoped",
    "DjangoValuesStore",
    "NotPermitted",
    "Target",
    "UnknownSetting",
    "can_edit",
    "clear",
    "engine",
    "inherited",
    "invalidate",
    "lookup",
    "members",
    "save",
    "scope_ids",
    "stored",
    "target",
    "value",
]


def _by(by: Any) -> Any:
    return by if getattr(by, "pk", None) else None


class DjangoValuesStore:
    def load(self, scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
        from llm_kit.models import ScopedSetting

        return {(r.touchpoint, r.key): r.value for r in ScopedSetting.objects.filter(scope=scope, scope_id=scope_id)}

    def save(self, scope: str, scope_id: str, touchpoint: str, key: str, value: Any, by: Any = None) -> None:
        from llm_kit.models import ScopedSetting

        ScopedSetting.objects.update_or_create(
            scope=scope,
            scope_id=scope_id,
            touchpoint=touchpoint,
            key=key,
            defaults={"value": value, "updated_by": _by(by)},
        )

    def delete(self, scope: str, scope_id: str, touchpoint: str, key: str) -> bool:
        from llm_kit.models import ScopedSetting

        deleted, _ = ScopedSetting.objects.filter(
            scope=scope, scope_id=scope_id, touchpoint=touchpoint, key=key
        ).delete()
        return bool(deleted)


class DjangoBudgetStore:
    def load(self, scope: str, scope_id: str) -> list[dict[str, Any]]:
        from llm_kit.models import ScopedBudget

        return [
            {"touchpoint": b.touchpoint, "period": b.period, "amount": b.amount, "counts": b.counts}
            for b in ScopedBudget.objects.filter(scope=scope, scope_id=scope_id)
        ]

    def save(
        self, scope: str, scope_id: str, touchpoint: str, period: str, amount: Decimal, counts: str, by: Any = None
    ) -> None:
        from llm_kit.models import ScopedBudget

        ScopedBudget.objects.update_or_create(
            scope=scope,
            scope_id=scope_id,
            touchpoint=touchpoint,
            period=period,
            defaults={"amount": amount, "counts": counts, "updated_by": _by(by)},
        )

    def delete(self, scope: str, scope_id: str, touchpoint: str, period: str) -> bool:
        from llm_kit.models import ScopedBudget

        deleted, _ = ScopedBudget.objects.filter(
            scope=scope, scope_id=scope_id, touchpoint=touchpoint, period=period
        ).delete()
        return bool(deleted)

    def scope_ids(self, scope: str, prefix: str) -> list[str]:
        from llm_kit.models import ScopedBudget

        found = ScopedBudget.objects.filter(scope=scope, scope_id__startswith=prefix)
        return list(found.values_list("scope_id", flat=True).distinct())


class DjangoKeyStore:
    def new(self, **fields: Any) -> Any:
        from llm_kit.models import ProviderKey

        return ProviderKey(**fields)

    def add(self, record: Any) -> Any:
        record.save()
        return record

    def list(self, scope: str, scope_id: str, *, active_only: bool = False) -> list[Any]:
        from llm_kit.models import ProviderKey

        rows = ProviderKey.objects.filter(scope=scope, scope_id=scope_id)
        return list(rows.filter(active=True) if active_only else rows)

    def get(self, scope: str, scope_id: str, key_id: Any) -> Any | None:
        from llm_kit.models import ProviderKey

        return ProviderKey.objects.filter(pk=key_id, scope=scope, scope_id=scope_id).first()

    def checked(self, record: Any, *, ok: bool, error: str, at: Any) -> None:
        record.last_checked_at, record.last_check_ok, record.last_check_error = at, ok, error
        record.save(update_fields=["last_checked_at", "last_check_ok", "last_check_error", "updated_at"])

    def delete(self, record: Any) -> None:
        record.delete()


class DjangoScoped(Scoped):
    """``Scoped`` on the Django models; reads are cached and dropped in every process on change."""

    def __init__(self) -> None:
        super().__init__(DjangoValuesStore(), DjangoBudgetStore(), DjangoKeyStore())
        self._caches: dict[tuple[str, str, str], VersionedCache] = {}
        self._lock = threading.Lock()

    def _cache(self, kind: str, scope: str, scope_id: str) -> VersionedCache:
        key = (kind, scope, scope_id)
        with self._lock:
            if key not in self._caches:
                if len(self._caches) > 10_000:
                    self._caches.clear()
                self._caches[key] = VersionedCache(f"{kind}:{scope}:{scope_id}")
            return self._caches[key]

    # -------------------------------------------------------------- hooks

    def now(self):
        from django.utils import timezone

        return timezone.now()

    def is_platform_admin(self, who: Any) -> bool:
        user = self.user_of(who)
        has_perm = getattr(user, "has_perm", None)
        return bool(has_perm("llm_kit.change_scopedsetting")) if has_perm is not None else False

    def updated_by(self, who: Any) -> Any:
        return _by(self.user_of(who))

    def period_start(self, period: str):
        from llm_kit.observability.budgets import period_start

        return period_start(period)

    def stored(self, scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
        """``{(touchpoint, key): value}`` saved by one scope (cached; reloaded when it changes)."""
        return self._cache("scoped", scope, scope_id).get(lambda: self.values.load(scope, scope_id))

    def values_changed(self, scope: str, scope_id: str) -> None:
        self._cache("scoped", scope, scope_id).bump()

    def stored_budgets(self, scope: str, scope_id: str) -> list[dict[str, Any]]:
        return self._cache("budgets", scope, scope_id).get(lambda: self.budgets.load(scope, scope_id))

    def budgets_changed(self, scope: str, scope_id: str) -> None:
        self._cache("budgets", scope, scope_id).bump()

    def scoped_keys(self, scope: str, scope_id: str) -> dict[str, list[str]]:
        from llm_kit.credentials.keys import scoped_keys

        return scoped_keys(scope, scope_id)

    def keys_changed(self, scope: str, scope_id: str) -> None:
        pass  # ProviderKey's post_save/post_delete signals drop the caches

    def model_for(self, provider: str) -> str | None:
        from llm_kit.credentials.check import model_for

        return model_for(provider)

    def check_key(self, provider: str, secret: str):
        from llm_kit.credentials.check import check_key

        return check_key(provider, secret)


engine = DjangoScoped()


# ------------------------------------------------------------------ who


def target(who, scope: str, scope_id: Any = None):
    """``who`` itself, or, with ``scope_id``, the tenant or user with that id. Only someone who may
    edit the platform scope may act on another tenant or user (``NotPermitted`` otherwise)."""
    return engine.target(who, scope, scope_id)


def scope_ids(who) -> dict[str, str | None]:
    """The id each scope has for ``who`` (a ``Caller``, an ``Owner`` or a user): None when it has none."""
    return engine.scope_ids(who)


def can_edit(who, scope: str) -> bool:
    """Whether ``who`` may change ``scope``'s values: ``SCOPE_PERMISSIONS[scope]`` decides
    (``fn(user, tenant) -> bool``). Without one: the platform needs the
    ``llm_kit.change_scopedsetting`` permission, a tenant nobody (configure it), a user themselves."""
    return engine.can_edit(who, scope)


def _platform_editor(user) -> bool:
    return engine.platform_editor(user)


def members(tenant_id: Any) -> list[str] | None:
    """The user ids of a tenant's members, from ``LLM_KIT["TENANT_MEMBERS"]`` (``fn(tenant_id) ->
    users or ids``), or None when it isn't set."""
    return engine.members(tenant_id)


# ------------------------------------------------------------------ values


def stored(scope: str, scope_id: str) -> dict[tuple[str, str], Any]:
    """``{(touchpoint, key): value}`` saved by one scope (cached; reloaded when it changes)."""
    return engine.stored(scope, scope_id)


def lookup(key: str, who, touchpoint: str = "", scopes=SCOPES) -> tuple[Any, str] | None:
    """The narrowest saved value for ``who`` among ``scopes``, with the scope that saved it."""
    return engine.lookup(key, who, touchpoint, scopes)


def inherited(key: str, who, scope: str, touchpoint: str = "", scopes=SCOPES) -> tuple[Any, str] | None:
    """What ``scope`` would get if it saved nothing: the value of a broader scope."""
    return engine.inherited(key, who, scope, touchpoint, scopes)


def value(key: str, who=None, *, touchpoint: str = "", default: Any = None) -> Any:
    """The value ``who`` gets for a setting: their own, else their tenant's, else the platform's,
    else the setting's default (or ``default``)."""
    return engine.value(key, who, touchpoint=touchpoint, default=default)


def save(who, scope: str, key: str, new_value: Any, *, touchpoint: str = "") -> Any:
    """Save ``new_value`` for ``who``'s ``scope``. Raises ``UnknownSetting``, ``NotPermitted`` or
    ``ValueError`` (the value isn't allowed). Returns the stored value."""
    return engine.save(who, scope, key, new_value, touchpoint=touchpoint)


def clear(who, scope: str, key: str, *, touchpoint: str = "") -> bool:
    """Remove ``scope``'s value so it inherits again. True if there was one."""
    return engine.clear(who, scope, key, touchpoint=touchpoint)


def invalidate(scope: str, scope_id: str) -> None:
    engine.values_changed(scope, scope_id)
