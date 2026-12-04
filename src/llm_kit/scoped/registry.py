"""Which settings exist: see ``llm_kit.core.scoped.registry``."""

from llm_kit.core.scoped.registry import (
    _builtin,
    _registered,
    _with_model_options,
    definition,
    definitions,
    register,
    set_model_options,
    unregister,
)

__all__ = [
    "_builtin",
    "_registered",
    "_with_model_options",
    "definition",
    "definitions",
    "register",
    "set_model_options",
    "unregister",
]
