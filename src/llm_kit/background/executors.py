"""Where background runs execute: ``LLM_KIT["RUN_EXECUTOR"]``.

* ``"thread"`` (default): a thread in this process. Nothing to set up; a run is lost if the
  process stops (a deploy, a restart), and is then marked ``lost``.
* ``"celery"``: the ``llm_kit.run_in_background`` task on your Celery workers.
* ``"django_q"``: ``llm_kit.background.tasks.run_in_background`` through Django-Q2, on
  ``LLM_KIT["BACKGROUND_Q_CLUSTER"]`` when set (``q_options={"cluster": ...}``).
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


def django_q_executor(run_id: str, cluster: str | None = None) -> None:
    """Enqueue the run on Django-Q2, on ``cluster`` (default ``LLM_KIT["BACKGROUND_Q_CLUSTER"]``)
    when given. The cluster must be one of ``Q_CLUSTER["ALT_CLUSTERS"]`` with its own worker
    (``Q_CLUSTER_NAME=<cluster> python manage.py qcluster``)."""
    from django_q.tasks import async_task

    from llm_kit.core import config as settings

    cluster = cluster if cluster is not None else settings.get("BACKGROUND_Q_CLUSTER")
    if cluster:
        async_task("llm_kit.background.tasks.run_in_background", run_id, q_options={"cluster": cluster})
    else:
        async_task("llm_kit.background.tasks.run_in_background", run_id)


register("celery", celery_executor)
register("django_q", django_q_executor)
BUILT_IN = _named
