from django.db import models

OUTCOMES = [
    ("pending", "pending"),
    ("started", "started"),
    ("queued", "queued behind another run"),
    ("fanned_out", "fanned out (see its runs)"),
    ("skipped_busy", "skipped: busy"),
    ("skipped_task", "skipped: nothing to do"),
    ("paused", "paused"),
    ("limited", "over its limit"),
    ("refused", "refused"),
    ("error", "error"),
]

PAUSED_BY = [("", "-"), ("admin", "admin"), ("failures", "failures in a row")]


class WakeLog(models.Model):
    """One event that reached a wake: what happened, and the run it started or why it didn't.

    A non-empty ``key`` is unique per wake: the same webhook delivered twice, or the same
    schedule slot claimed twice, is dropped the second time. A wake that fans out
    (``for_each``) keeps one row for the event (``fanned_out``) and one per target under it."""

    wake = models.CharField(max_length=150, db_index=True)
    source = models.CharField(max_length=30)
    key = models.CharField(max_length=255, blank=True, default="")
    data = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(help_text="When it happened.")
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)
    depth = models.PositiveSmallIntegerField(default=0, help_text="Woken runs that led here.")
    outcome = models.CharField(max_length=20, choices=OUTCOMES, default="pending", db_index=True)
    error = models.CharField(max_length=500, blank=True)
    run = models.ForeignKey(
        "llm_kit.BackgroundRun", null=True, blank=True, on_delete=models.SET_NULL, related_name="wake_logs"
    )
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="targets")
    tenant = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-received_at"]
        indexes = [models.Index(fields=["wake", "-received_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["wake", "key"], condition=~models.Q(key=""), name="llm_kit_wakelog_key_per_wake"
            )
        ]

    def __str__(self) -> str:
        return f"{self.wake} ({self.source}) {self.outcome}"


class WakeState(models.Model):
    """What the server keeps about a declared wake: switched off or not, its schedule's progress,
    the last outcome and how many times in a row it failed.

    Wakes are declared in code; a row is made for each one the first time the ticker, the admin
    or a failure needs it."""

    wake = models.CharField(max_length=150, unique=True)
    enabled = models.BooleanField(default=True)
    paused_by = models.CharField(max_length=10, choices=PAUSED_BY, blank=True, default="")
    paused_reason = models.CharField(max_length=300, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    schedule_override = models.CharField(
        max_length=100,
        blank=True,
        help_text='Replaces the schedule declared in code: "every 15m", or a cron line like "0 9 * * mon-fri". '
        "Blank: the code's.",
    )
    checked_until = models.DateTimeField(null=True, blank=True, help_text="Schedule slots up to here are handled.")
    next_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    last_fired_at = models.DateTimeField(null=True, blank=True)
    last_outcome = models.CharField(max_length=20, blank=True)
    failures = models.PositiveIntegerField(default=0, help_text="Failures in a row (WAKE_PAUSE_AFTER).")
    ticked_at = models.DateTimeField(null=True, blank=True, help_text="The ticker's last run.")

    class Meta:
        ordering = ["wake"]

    def __str__(self) -> str:
        return self.wake
