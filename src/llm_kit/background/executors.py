"""Where background runs execute: ``LLM_KIT["RUN_EXECUTOR"]``.

* ``"thread"`` (default): a thread in this process. Nothing to set up; a run is lost if the
  process stops (a deploy, a restart), and is then marked ``lost``.
* ``"celery"``: the ``llm_kit.run_in_background`` task on your Celery workers.
* ``"django_q"``: ``llm_kit.background.tasks.run_in_background`` through Django-Q2.
* ``"pkg.module:function"``: your own; it is called with the run id (a string) once the run is
  saved, and must arrange for ``llm_kit.background.execute(run_id)`` to be called somewhere.

With a worker executor, set ``CHANNEL_LAYERS`` (e.g. Redis) so watchers in the web processes
see the worker's events (``RUN_EVENTS``).
"""

from __future__ import annotations

from llm_kit.core.background.executors import (
    _named,
    cancel_local,
    get_executor,
    join,
    register,
    register_local,
    thread_executor,
    unregister_local,
)

__all__ = [
    "BUILT_IN",
    "cancel_local",
    "celery_executor",
    "django_q_executor",
    "get_executor",
    "join",
    "register_local",
    "thread_executor",
    "unregister_local",
]


def celery_executor(run_id: str) -> None:
    from llm_kit.background.tasks import run_in_background_task

    if run_in_background_task is None:
        from llm_kit.core.errors import ConfigError

        raise ConfigError('RUN_EXECUTOR="celery" needs Celery installed.')
    run_in_background_task.delay(run_id)


def django_q_executor(run_id: str) -> None:
    from django_q.tasks import async_task

    async_task("llm_kit.background.tasks.run_in_background", run_id)


register("celery", celery_executor)
register("django_q", django_q_executor)
BUILT_IN = _named
