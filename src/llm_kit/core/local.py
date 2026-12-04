"""Running llm-kit without a framework: one call wires what the Django app wires at start-up.

::

    import llm_kit.core

    env = llm_kit.core.setup({"RATE_LIMITS": {"openai/*": {"rpm": 60}}, "DAILY_BUDGETS": {...}})

``setup`` configures the settings, installs a ``LocalEnv`` for touchpoints (catalogue, overrides,
keys, rate limits, the circuit breaker), and starts recording with catalogue prices, the breaker
and spend budgets fed from every call. Each piece keeps its state in memory unless you give it a
shared store: ``rate_limit_store`` (``ratelimit_stores.RedisStore``), ``breaker_store`` (``get``,
``set(key, value, ttl)``, ``delete``), ``catalogue`` (a ``CatalogueStore``), ``spend_counter``
(``observability.spend.Counter``) and ``spend_seed`` (spend you recorded, for budgets that
outlive a process).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

from llm_kit.core import config
from llm_kit.core.catalogue.fields import Key, normalise_provider
from llm_kit.core.catalogue.lookup import find
from llm_kit.core.catalogue.store import CatalogueStore, Entry, MemoryStore
from llm_kit.core.observability.breaker import CircuitBreaker, Policy
from llm_kit.core.touchpoints.env import ModelInfo, Override, env_api_keys, set_default_env, source_api_keys
from llm_kit.core.touchpoints.ratelimit import Limiter, limits_from, limits_matching

__all__ = ["LocalEnv", "setup"]


class LocalEnv:
    """A ``ResolutionEnv`` without a framework.

    * ``catalogue``: a ``CatalogueStore``; None (default) loads the bundled snapshot into memory at
      the first lookup, and ``False`` means no catalogue. ``sync_catalogue()`` refreshes it.
    * ``overrides``: ``{touchpoint name: Override or dict}``, the admin's changes elsewhere.
    * Keys: ``CREDENTIALS``, then environment variables (including the ones the catalogue names).
    * Rate limits from ``RATE_LIMITS`` (off with ``RATE_LIMIT_BACKEND="off"``), counted in
      ``rate_limit_store`` (default: this process only).
    * ``breaker``: skips providers whose circuit is open.
    * ``scoped``: a ``Scoped`` (``llm_kit.core.scoped.service``): what callers' tenants and users
      saved (a model, parameters), their budgets and the keys they brought apply to their calls,
      and the platform keys it stores come after ``CREDENTIALS``. None: only ``CREDENTIALS`` and
      environment variables, and callers change nothing.
    """

    def __init__(
        self,
        *,
        catalogue: CatalogueStore | bool | None = None,
        overrides: Mapping[str, Override | Mapping[str, Any]] | None = None,
        rate_limit_store: Any = None,
        breaker: CircuitBreaker | None = None,
        scoped: Any = None,
    ) -> None:
        self.scoped = scoped
        self.catalogue: CatalogueStore | None = (
            None if catalogue is False else (catalogue if catalogue not in (None, True) else MemoryStore())
        )
        self._load_snapshot = catalogue in (None, True)
        self.overrides = {
            name: o if isinstance(o, Override) else Override(**o) for name, o in (overrides or {}).items()
        }
        self.breaker = breaker or CircuitBreaker()
        self._rate_limit_store = rate_limit_store
        self._limiter: Limiter | None = None
        self._lock = threading.Lock()
        self._entries: dict[Key, Entry] | None = None
        self._by_id: dict[str, list[Key]] = {}
        self._env_names: dict[str, list[str]] = {}

    # -------------------------------------------------------------- catalogue

    def _index(self) -> dict[Key, Entry]:
        if self._entries is not None:
            return self._entries
        with self._lock:
            if self._entries is None:
                if self.catalogue is None:
                    self._set_index({}, {})
                else:
                    if self._load_snapshot and not self.catalogue.load().entries:
                        from llm_kit.core.catalogue.refresh import sync

                        sync(self.catalogue, snapshot="only")
                    self._set_index(self.catalogue.load().entries, getattr(self.catalogue, "providers", {}))
        return self._entries  # type: ignore[return-value]

    def _set_index(self, entries: dict[Key, Entry], providers: Mapping[str, Mapping[str, Any]]) -> None:
        by_id: dict[str, list[Key]] = {}
        for key in entries:
            by_id.setdefault(key[1], []).append(key)
        self._by_id = by_id
        self._env_names = {p: list(v.get("env") or []) for p, v in providers.items()}
        self._entries = entries

    def entry(self, ref: str, *, include_removed: bool = False) -> tuple[Key, Entry] | None:
        """The catalogue entry ``ref`` names (``provider/model``, ``provider:model`` or a bare id)."""
        entries = self._index()

        def usable(key: Key) -> tuple[Key, Entry] | None:
            e = entries.get(key)
            return (key, e) if e is not None and (include_removed or not e.removed) else None

        return find(
            ref,
            lambda provider, model_id: usable((provider, model_id)),
            lambda model_id: [hit for key in self._by_id.get(model_id, []) if (hit := usable(key))],
            lambda hit: hit[0][0],
        )

    def sync_catalogue(self, **kwargs: Any) -> Any:
        """Refresh the catalogue from its sources (``CATALOGUE_SOURCES``); a ``SyncReport``.
        Takes a few seconds and the network: run it at start-up or on a schedule."""
        from llm_kit.core.catalogue.refresh import sync
        from llm_kit.core.catalogue.sources import configured_sources

        if self.catalogue is None:
            raise ValueError("This env has no catalogue (catalogue=False).")
        kwargs.setdefault("sources", configured_sources())
        report = sync(self.catalogue, **kwargs)
        with self._lock:
            self._entries = None
        return report

    def refs(self) -> list[str]:
        """Every model the catalogue lists (``provider/model_id``), removed ones left out."""
        return sorted(f"{p}/{m}" for (p, m), e in self._index().items() if not e.removed)

    def prices(self, ref: str) -> dict[str, Any] | None:
        """Catalogue prices for the recorder (``price_*`` values), removed models included."""
        hit = self.entry(ref, include_removed=True) if ref else None
        return {k: v for k, v in hit[1].values.items() if k.startswith("price_")} if hit else None

    # ------------------------------------------------------- ResolutionEnv

    def lookup(self, ref: str) -> ModelInfo | None:
        hit = self.entry(ref)
        if hit is None:
            return None
        (provider, model_id), entry = hit
        return ModelInfo(ref=f"{provider}/{model_id}", values=entry.values or {}, hidden=entry.hidden)

    def override(self, touchpoint: str) -> Override | None:
        return self.overrides.get(touchpoint)

    def api_keys(self, provider: str) -> list[str]:
        provider = normalise_provider(provider)
        keys = source_api_keys(provider)
        if self.scoped is not None:  # the platform's stored keys
            for key in self.scoped.scoped_keys("", "").get(provider, []):
                if key not in keys:
                    keys.append(key)
        self._index()
        for key in env_api_keys(provider, self._env_names.get(provider, [])):
            if key not in keys:
                keys.append(key)
        return keys

    def rate_limiter(self) -> Limiter | None:
        """The rate limiter, or None when ``RATE_LIMITS`` is empty or ``RATE_LIMIT_BACKEND`` is off."""
        if config.get("RATE_LIMIT_BACKEND") == "off" or not config.get("RATE_LIMITS"):
            return None
        if self._limiter is None:
            from llm_kit.core.touchpoints.ratelimit import MemoryStore as Counts

            store = self._rate_limit_store if self._rate_limit_store is not None else Counts()
            self._limiter = Limiter(store, lambda model: limits_matching(limits_from(config.get("RATE_LIMITS")), model))
        return self._limiter

    def circuit_open(self, provider: str) -> bool:
        return self.breaker.is_open(provider)

    def for_caller(self, caller: Any) -> Any:
        """This env for one caller (``Touchpoint.env_for``): see ``scoped``."""
        return self if self.scoped is None else self.scoped.env(self, caller)


def setup(
    settings: Mapping[str, Any] | Callable[[], Mapping[str, Any]] | None = None,
    *,
    catalogue: CatalogueStore | bool | None = None,
    overrides: Mapping[str, Override | Mapping[str, Any]] | None = None,
    rate_limit_store: Any = None,
    breaker_store: Any = None,
    sinks: Any = None,
    observers: list[Callable[[Any], None]] | None = None,
    spend_seed: Callable[..., Any] | None = None,
    spend_counter: Any = None,
    scoped: Any = None,
) -> LocalEnv:
    """Wire llm-kit for a project without a framework; returns the ``LocalEnv`` it installed.

    ``settings``: the ``LLM_KIT`` keys (a dict, or a function returning one each time); None keeps
    what ``config.configure`` was given. ``sinks``: as ``observability.setup`` (default
    ``RECORD_SINKS``, else ``["log"]``). ``observers``: more ``fn(call)`` fed every recorded call.
    ``scoped``: a ``Scoped`` with your stores for saved settings, budgets and provider keys; None
    keeps them in memory (``llm_kit.core.scoped.service.default_scoped()``).
    """
    from llm_kit.core import observability
    from llm_kit.core.observability.breaker import observer
    from llm_kit.core.observability.spend import configured_period_start, spend

    if settings is not None:
        config.configure(settings)
    breaker = CircuitBreaker(breaker_store, Policy(**(config.get("CIRCUIT_BREAKER") or {})))
    from llm_kit.core.scoped.service import default_scoped, set_default_scoped

    if scoped is not None:
        set_default_scoped(scoped)
    scoped = default_scoped()
    env = LocalEnv(
        catalogue=catalogue, overrides=overrides, rate_limit_store=rate_limit_store, breaker=breaker, scoped=scoped
    )
    set_default_env(env)
    observability.setup(
        sinks,
        price_lookup=env.prices,
        observers=[observer(breaker), spend.observe, *(observers or [])],
    )
    spend.configure(spend_seed, configured_period_start, spend_counter)
    return env
