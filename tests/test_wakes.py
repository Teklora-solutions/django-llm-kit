"""Wakes: agents and graphs that start work on their own, from a model save, a signal, another
run finishing or a direct fire()."""

from decimal import Decimal

import pytest
from django.db import transaction
from django.dispatch import Signal

from llm_kit import background, wakes
from llm_kit.core.errors import ConfigError
from llm_kit.models import BackgroundRun, LLMRun, Thread, WakeLog
from llm_kit.wakes import after, on_delete, on_save, on_signal
from tests.graphs import GATE, SCRIPTS
from tests.test_background import finish
from tests.testapp.models import Invoice

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _clean_scripts():
    SCRIPTS.clear()
    yield
    SCRIPTS.clear()


def manual():
    """A source that only fire() reaches."""
    return wakes.Source()


# --- declaring


def test_a_declaration_is_checked(declare_wake):
    with pytest.raises(ConfigError, match="agent= or graph="):
        wakes.wake("x.y", when=manual(), task="t")
    with pytest.raises(ConfigError, match="lowercase"):
        wakes.wake("Bad Name", graph="chat", when=manual(), task="t")
    with pytest.raises(ConfigError, match="sources"):
        wakes.wake("x.y", graph="chat", when=[], task="t")
    with pytest.raises(ConfigError, match="busy="):
        wakes.wake("x.y", graph="chat", when=manual(), task="t", busy="later")
    with pytest.raises(wakes.UnknownWake):
        wakes.fire("never.declared")


def test_start_up_check_finds_unknown_targets(declare_wake):
    from llm_kit.wakes.spec import check

    declare_wake("x.ghost", agent="tests.nobody", when=manual(), task="t")
    declare_wake("x.ok", graph="chat", when=manual(), task="t")
    assert check() == ["wake x.ghost: agent 'tests.nobody' is not declared"]


# --- firing


def test_fire_starts_the_agent_in_a_standing_thread(world, declare_wake, no_worker):
    declare_wake(
        "billing.chase",
        agent="tests.assistant",
        when=manual(),
        task="Chase invoice {data[number]} today ({date})",
        act_as="alice",
        context={"channel": "email"},
    )
    log = wakes.fire("billing.chase", {"number": "A-1"})
    assert log.outcome == "started" and log.source == "manual"
    run = log.run
    assert run.graph == "tests.assistant" and run.user == world["alice"]
    assert run.payload["message"].startswith("Chase invoice A-1 today (")
    assert run.context == {"channel": "email", "wake": "billing.chase", "wake_event": log.pk, "wake_depth": 0}
    # One standing thread per wake and user: a run never lands in someone else's thread.
    assert run.thread.external_key == f"wake:billing.chase:u{world['alice'].pk}" and run.thread.user == world["alice"]
    assert log.tenant == str(world["acme"].pk)  # the tenant resolver's, for act_as

    # The same thread next time (the agent keeps its history); busy, so it queues.
    second = wakes.fire("billing.chase", {"number": "A-2"})
    assert second.outcome == "queued" and second.run.thread_id == run.thread_id


def test_busy_skip_drops_the_event(world, declare_wake, no_worker):
    declare_wake("billing.poll", agent="tests.assistant", when=manual(), task="Look", act_as="alice", busy="skip")
    assert wakes.fire("billing.poll").outcome == "started"
    skipped = wakes.fire("billing.poll")
    assert skipped.outcome == "skipped_busy" and skipped.run is None


def test_new_threads_and_keyed_threads(world, declare_wake, no_worker):
    declare_wake("x.fresh", graph="chat", when=manual(), task="hi", thread="new")
    a, b = wakes.fire("x.fresh"), wakes.fire("x.fresh")
    assert a.outcome == b.outcome == "started" and a.run.thread_id != b.run.thread_id
    assert a.run.user is None and a.run.thread.owner_label == "nobody (code only)"

    declare_wake("x.per-customer", graph="chat", when=manual(), task="hi", thread=lambda e: f"customer:{e.data['c']}")
    one = wakes.fire("x.per-customer", {"c": 1})
    other = wakes.fire("x.per-customer", {"c": 2})
    again = wakes.fire("x.per-customer", {"c": 1})
    assert one.run.thread.external_key == "customer:1" and other.run.thread_id != one.run.thread_id
    assert again.run.thread_id == one.run.thread_id and again.outcome == "queued"


def test_a_repeated_key_is_dropped(world, declare_wake, no_worker):
    declare_wake("x.hook", graph="chat", when=manual(), task="hi", thread="new")
    first = wakes.fire("x.hook", {"n": 1}, key="evt-1")
    assert first.outcome == "started"
    assert wakes.fire("x.hook", {"n": 1}, key="evt-1") is None
    assert WakeLog.objects.filter(wake="x.hook").count() == 1
    assert wakes.fire("x.hook", key="evt-2").outcome == "started"


def test_what_stops_a_wake_is_recorded(world, declare_wake, no_worker):
    declare_wake("x.off", graph="chat", when=manual(), task="hi", enabled=False)
    assert wakes.fire("x.off").outcome == "paused"

    declare_wake("x.quiet", graph="chat", when=manual(), task=lambda e: None if e.data.get("spam") else "hi")
    assert wakes.fire("x.quiet", {"spam": True}).outcome == "skipped_task"

    declare_wake("x.template", graph="chat", when=manual(), task="Invoice {data[number]}")
    missing = wakes.fire("x.template", {})
    assert missing.outcome == "refused" and "number" in missing.error

    declare_wake("x.nobody", graph="chat", when=manual(), task="hi", act_as="no-such-user")
    assert wakes.fire("x.nobody").outcome == "refused"

    declare_wake("x.crash", graph="chat", when=manual(), task=lambda e: 1 / 0)
    crashed = wakes.fire("x.crash")
    assert crashed.outcome == "error" and "ZeroDivisionError" in crashed.error

    with pytest.raises(ValueError):
        wakes.fire("x.quiet", {"big": "x" * 20_000})
    assert not BackgroundRun.objects.exists()


def test_a_wake_stops_at_its_daily_budget(world, declare_wake, no_worker):
    declare_wake("x.capped", graph="chat", when=manual(), task="hi", thread="new", budget=0.5)
    first = wakes.fire("x.capped")
    assert first.outcome == "started"
    LLMRun.objects.create(run_id=first.run.pk, name="chat", cost=Decimal("0.6"), started_at=first.run.created_at)
    assert wakes.spent_today("x.capped") == Decimal("0.6")
    over = wakes.fire("x.capped")
    assert over.outcome == "refused" and "budget" in over.error


async def test_afire(world, declare_wake, no_worker):
    declare_wake("x.async", graph="chat", when=manual(), task="hi", thread="new")
    log = await wakes.afire("x.async")
    assert log.outcome == "started"


# --- model and signal sources


def test_on_save_fires_after_commit_and_never_on_rollback(world, declare_wake, no_worker):
    declare_wake(
        "billing.new-invoice",
        graph="chat",
        when=on_save(Invoice, created=True),
        task="Check invoice {data[pk]}",
        thread="new",
    )
    with transaction.atomic():
        inv = Invoice.objects.create(organisation=world["acme"], customer=world["road"], number="A-9")
        assert not WakeLog.objects.exists()  # not before the commit
    log = WakeLog.objects.get()
    assert log.source == "save" and log.data == {"model": "testapp.Invoice", "pk": inv.pk, "created": True}
    assert log.run.payload["message"] == f"Check invoice {inv.pk}"

    inv.notes = "changed"
    inv.save()  # not created: ignored
    with pytest.raises(RuntimeError), transaction.atomic():
        Invoice.objects.create(organisation=world["acme"], customer=world["road"], number="A-10")
        raise RuntimeError("rolled back")
    assert WakeLog.objects.count() == 1


def test_on_save_filters_and_a_broken_wake_never_breaks_the_save(world, declare_wake, no_worker):
    declare_wake(
        "billing.sent",
        graph="chat",
        when=on_save(Invoice, when=lambda inv: inv.status == "sent", data=lambda inv: {"number": inv.number}),
        task="Follow up on {data[number]}",
        thread="new",
    )
    declare_wake("billing.broken", graph="chat", when=on_save(Invoice, when=lambda inv: 1 / 0), task="t")
    inv = Invoice.objects.get(number="A-1")
    inv.save()
    assert not WakeLog.objects.exists()
    inv.status = "sent"
    inv.save()
    assert WakeLog.objects.get().data == {"number": "A-1"}


def test_on_delete_and_redeclaring_disconnects(world, declare_wake, no_worker):
    declare_wake(
        "billing.gone", graph="chat", when=on_delete(Invoice), task="Invoice {data[pk]} was deleted", thread="new"
    )
    pk = Invoice.objects.get(number="G-1").pk
    Invoice.objects.get(number="G-1").delete()
    assert WakeLog.objects.get().data == {"model": "testapp.Invoice", "pk": pk}

    declare_wake("billing.gone", graph="chat", when=manual(), task="t")  # replaced: no longer on delete
    Invoice.objects.get(number="A-2").delete()
    assert WakeLog.objects.count() == 1


def test_on_signal_with_a_signal_of_your_own(world, declare_wake, no_worker):
    order_paid = Signal()
    declare_wake(
        "shop.paid",
        graph="chat",
        when=on_signal(order_paid, data=lambda order, **kw: {"order": order}, key=lambda order, **kw: f"o{order}"),
        task="Thank the customer for order {data[order]}",
        thread="new",
    )
    order_paid.send(sender=None, order=7)
    order_paid.send(sender=None, order=7)  # same key: once
    log = WakeLog.objects.get()
    assert log.source == "signal" and log.key == "o7" and log.outcome == "started"


# --- after: chaining runs


def test_after_wakes_the_next_agent_with_a_summary(user, declare_wake):
    declare_wake("x.review", graph="chat", when=after("gated"), task="Review: {data[summary]}", thread="new")
    GATE.set()
    first = finish(background.start(Thread.objects.create(graph="gated", user=user), {"message": "draft"}, user=user))
    log = WakeLog.objects.get(wake="x.review")
    assert log.source == "after" and log.key == f"run:{first.pk}" and log.depth == 0
    assert log.data["summary"] == "echo: draft" and log.data["status"] == "done"
    review = finish(log.run)
    assert review.payload["message"] == "Review: echo: draft" and review.status == "done"


def test_wakes_that_wake_each_other_stop(declare_wake, settings):
    settings.LLM_KIT = {**settings.LLM_KIT, "WAKE_MAX_DEPTH": 2}
    declare_wake("x.loop", graph="chat", when=after(wake="x.loop"), task="again", thread="new")
    run = wakes.fire("x.loop").run
    for _ in range(10):
        finish(run)
        logs = list(WakeLog.objects.filter(wake="x.loop").order_by("pk"))
        if logs[-1].run is None:
            break
        run = logs[-1].run
    assert [log.depth for log in logs] == [0, 1, 2, 3]
    assert [log.outcome for log in logs] == ["started", "started", "started", "refused"]
    assert "WAKE_MAX_DEPTH" in logs[-1].error


def test_after_only_counts_the_statuses_asked_for(user, declare_wake):
    declare_wake("x.on-error", graph="chat", when=after("boom", status=["error"]), task="Look at {data[error]}")
    declare_wake("x.on-done", graph="chat", when=after("boom"), task="never")
    finish(background.start(Thread.objects.create(graph="boom", user=user), {"message": "x"}, user=user))
    assert list(WakeLog.objects.values_list("wake", flat=True)) == ["x.on-error"]
    finish(WakeLog.objects.get().run)


def test_prune_deletes_old_wake_events(declare_wake, no_worker):
    from datetime import timedelta

    from django.core.management import call_command
    from django.utils import timezone

    declare_wake("x.old", graph="chat", when=manual(), task="hi", thread="new")
    wakes.fire("x.old")
    WakeLog.objects.update(received_at=timezone.now() - timedelta(days=400))
    call_command("llm_kit_prune", calls=30, stdout=open("/dev/null", "w"))  # noqa: SIM115
    assert not WakeLog.objects.exists()


def test_wakes_declared_with_their_agent(world, no_worker):
    from llm_kit import agents
    from llm_kit.core.agents import spec as agent_spec

    try:
        agents.agent(
            "tests.clerk",
            description="A clerk for a test",
            touchpoint="tests.helper",
            wakes=[
                wakes.Wake(manual(), "Morning round", name="tests.clerk-morning", act_as="alice"),
                wakes.Wake(manual(), "t"),
            ],
        )
        assert wakes.get_wake("tests.clerk-morning").target == "tests.clerk"
        assert wakes.get_wake("tests.clerk.wake-2").is_agent
        assert wakes.fire("tests.clerk-morning").run.user == world["alice"]
        agents.agent("tests.clerk", description="A clerk for a test", touchpoint="tests.helper", wakes=[])
        with pytest.raises(wakes.UnknownWake):
            wakes.get_wake("tests.clerk-morning")  # dropped from the list: removed
        with pytest.raises(ConfigError, match="leave out agent="):
            wakes.Wake(manual(), "t", agent="tests.helper")
    finally:
        agent_spec._unregister("tests.clerk")
        for name in ("tests.clerk-morning", "tests.clerk.wake-2"):
            wakes.remove(name)
