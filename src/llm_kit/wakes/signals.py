"""How the runs a wake started went: failures in a row pause the wake (``WAKE_PAUSE_AFTER``)."""

from __future__ import annotations

import logging

from django.dispatch import receiver

from llm_kit.background.signals import run_finished

logger = logging.getLogger("llm_kit")


@receiver(run_finished, dispatch_uid="llm_kit.wakes.count_failures")
def count_failures(sender, run, status, result=None, error="", **kwargs):
    name = (run.context or {}).get("wake")
    if not name:
        return
    from llm_kit.wakes.fire import failed, succeeded

    if status in ("error", "lost"):
        failed(name, f"run {run.pk} ended {status}" + (f": {error}" if error else ""))
    elif status in ("done", "interrupted"):
        succeeded(name)
