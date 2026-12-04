"""How the runs a wake started went: failures in a row pause the wake (``WAKE_PAUSE_AFTER``), and
``after()`` sources hear about every run that finished."""

from __future__ import annotations

import logging

from django.dispatch import receiver

from llm_kit.background.signals import run_finished

logger = logging.getLogger("llm_kit")


@receiver(run_finished, dispatch_uid="llm_kit.wakes.count_failures")
def count_failures(sender, run, status, result=None, error="", **kwargs):
    from llm_kit.wakes.fire import engine

    engine.run_finished(run=run, status=status, result=result, error=error)
