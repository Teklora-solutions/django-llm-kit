"""Your own events, sent to a background run's watchers alongside the kit's (see
``llm_kit.core.background.events``)::

    from llm_kit import background

    background.publish(run, {"event": "myapp.outcome", "data": {"kind": "timeout"}})
"""

from llm_kit.core.background.events import apublish, flush, publish, run_id_of

__all__ = ["apublish", "flush", "publish", "run_id_of"]
