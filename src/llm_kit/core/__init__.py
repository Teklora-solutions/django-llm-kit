"""Framework-independent core of llm-kit.

Nothing under ``llm_kit.core`` may import Django (enforced by
``tests/test_core_boundary.py``). Framework adapters, such as the Django app in
``llm_kit``, supply configuration through ``llm_kit.core.config.configure`` and
their own storage.
"""


def setup(*args, **kwargs):
    """Wire llm-kit for a project without a framework. See ``llm_kit.core.local.setup``."""
    from llm_kit.core.local import setup as local_setup

    return local_setup(*args, **kwargs)
