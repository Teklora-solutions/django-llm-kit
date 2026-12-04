"""The resolution env for one caller: what their user and tenant saved is applied
(``llm_kit.core.scoped.service.ScopedEnv`` on the Django models)."""

from __future__ import annotations

from llm_kit.core.scoped.service import ScopedEnv as _CoreScopedEnv
from llm_kit.scoped import service

__all__ = ["ScopedEnv"]


class ScopedEnv(_CoreScopedEnv):
    """Wraps an env (``DjangoEnv``); used by touchpoints with ``settable`` (``Touchpoint.env_for``)."""

    def __init__(self, base, caller, scoped=None) -> None:
        super().__init__(base, caller, scoped if scoped is not None else service.engine)
