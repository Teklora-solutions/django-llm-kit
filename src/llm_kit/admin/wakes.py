from django import forms
from django.contrib import admin, messages

from llm_kit.models import WakeLog, WakeState


class WakeStateForm(forms.ModelForm):
    class Meta:
        model = WakeState
        fields = ["schedule_override"]

    def clean_schedule_override(self):
        from llm_kit.core.errors import ConfigError
        from llm_kit.wakes.schedules import parse_schedule

        value = (self.cleaned_data.get("schedule_override") or "").strip()
        if value:
            try:
                parse_schedule(value)
            except ConfigError as e:
                raise forms.ValidationError(str(e)) from e
        return value


@admin.register(WakeState)
class WakeStateAdmin(admin.ModelAdmin):
    """The declared wakes: switched on or off, their schedule and how they have been going."""

    form = WakeStateForm
    list_display = (
        "wake",
        "declared",
        "runs",
        "sources",
        "enabled",
        "next_at",
        "last_fired_at",
        "last_outcome",
        "failures",
    )
    list_filter = ("enabled", "paused_by", "last_outcome")
    search_fields = ("wake",)
    readonly_fields = (
        "wake",
        "declared",
        "runs",
        "sources",
        "enabled",
        "paused_by",
        "paused_reason",
        "paused_at",
        "next_at",
        "checked_until",
        "last_polled_at",
        "last_fired_at",
        "last_outcome",
        "failures",
        "ticked_at",
    )
    fields = ("wake", "declared", "runs", "sources", "schedule_override", *readonly_fields[4:])
    actions = ["fire_now", "pause", "resume"]

    def has_add_permission(self, request):
        return False

    def changelist_view(self, request, extra_context=None):
        from llm_kit.wakes.ticker import ensure_states

        ensure_states()  # a row for every declared wake, so each one is listed
        return super().changelist_view(request, extra_context)

    def _spec(self, obj):
        from llm_kit.wakes.spec import _registry

        return _registry.get(obj.wake)

    @admin.display(description="declared", boolean=True)
    def declared(self, obj):
        return self._spec(obj) is not None

    @admin.display(description="runs")
    def runs(self, obj):
        spec = self._spec(obj)
        return f"{'agent' if spec.is_agent else 'graph'} {spec.target}" if spec else "-"

    @admin.display(description="when")
    def sources(self, obj):
        from llm_kit.wakes.ticker import schedule_of

        spec = self._spec(obj)
        if spec is None:
            return "-"
        timed = schedule_of(spec, obj)
        others = [s for s in spec.sources if s not in timed and not _is_timed(s)]
        return ", ".join(s.describe() for s in [*timed, *others])

    def save_model(self, request, obj, form, change):
        from llm_kit.wakes.ticker import reschedule

        obj.save(update_fields=["schedule_override"])  # only what the form edits: a pause meanwhile stays
        if "schedule_override" in form.changed_data:
            reschedule(obj)

    @admin.action(description="Fire now")
    def fire_now(self, request, queryset):
        from llm_kit.wakes import UnknownWake, fire

        for state in queryset:
            try:
                log = fire(state.wake, {"by": request.user.get_username()}, source="manual")
            except UnknownWake:
                self.message_user(request, f"{state.wake} is no longer declared.", messages.WARNING)
                continue
            note = f": {log.error}" if log.error else ""
            self.message_user(request, f"{state.wake}: {log.outcome}{note}", messages.INFO)

    @admin.action(description="Pause")
    def pause(self, request, queryset):
        from llm_kit.wakes.fire import pause

        for state in queryset:
            pause(state.wake, f"Paused in the admin by {request.user.get_username()}.")
        self.message_user(request, f"Paused {queryset.count()} wake(s).", messages.SUCCESS)

    @admin.action(description="Resume (and reset failures)")
    def resume(self, request, queryset):
        from llm_kit.wakes.fire import resume

        for state in queryset:
            resume(state.wake)
        self.message_user(request, f"Resumed {queryset.count()} wake(s).", messages.SUCCESS)


def _is_timed(source) -> bool:
    from llm_kit.wakes.schedules import Timed

    return isinstance(source, Timed)


@admin.register(WakeLog)
class WakeLogAdmin(admin.ModelAdmin):
    list_display = ("received_at", "wake", "source", "outcome", "run", "depth", "tenant", "error")
    list_filter = ("outcome", "source", "wake")
    search_fields = ("wake", "key", "run__id", "tenant")
    raw_id_fields = ("run", "parent")
    readonly_fields = [f.name for f in WakeLog._meta.fields]
    date_hierarchy = "received_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
