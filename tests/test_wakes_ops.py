"""Wakes in production: webhooks, limits, failures that pause a wake, fan-out, health, checks, admin."""

import hashlib
import hmac
import json
from io import StringIO

import pytest
from django.core.management import call_command

from llm_kit import background, wakes
from llm_kit.models import AlertRule, Thread, WakeLog, WakeState
from llm_kit.runtime.access import Owner
from llm_kit.wakes import every, on_webhook
from tests.test_background import finish
from tests.test_media_video import SECRET, signed
from tests.test_wakes import manual

pytestmark = pytest.mark.django_db(transaction=True)


# --- webhooks


@pytest.fixture
def hooks(settings):
    settings.LLM_KIT = {
        **settings.LLM_KIT,
        "WAKE_WEBHOOKS": {
            "inbox": {"verify": "standard", "secret": SECRET},
            "shop": {"verify": "hmac", "header": "X-Shop-Signature", "secret": "shh", "id": "event.id"},
        },
        "WAKE_WEBHOOK_MAX_BYTES": 2000,
    }


def post(client, slug, body, **headers):
    raw = json.dumps(body).encode() if not isinstance(body, bytes) else body
    return client.post(f"/llm/wakes/{slug}/", raw, content_type="application/json", **headers)


def test_a_signed_webhook_wakes_its_agent_once(client, hooks, declare_wake, no_worker):
    declare_wake("support.inbox", graph="chat", when=on_webhook("inbox"), task="Reply to: {data[text]}", thread="new")
    body = json.dumps({"text": "Where is my invoice?"}).encode()
    r = post(client, "inbox", body, **signed(body, msg_id="msg_7"))
    assert r.status_code == 202
    [event] = r.json()["events"]
    log = WakeLog.objects.get(pk=event["event"])
    assert log.source == "webhook" and log.key == "msg_7" and log.outcome == "started"
    assert log.run.payload["message"] == "Reply to: Where is my invoice?"

    again = post(client, "inbox", body, **signed(body, msg_id="msg_7"))  # redelivered
    assert again.status_code == 200 and again.json()["seen"] is True
    assert WakeLog.objects.count() == 1


def test_webhooks_that_are_refused(client, hooks, declare_wake, no_worker):
    declare_wake("support.inbox", graph="chat", when=on_webhook("inbox"), task="t", thread="new")
    body = b'{"text": "hi"}'
    forged = dict(signed(body))
    forged["HTTP_WEBHOOK_SIGNATURE"] = "v1,AAAA"
    assert post(client, "inbox", body, **forged).status_code == 401
    assert post(client, "nobody-listens", body, **signed(body)).status_code == 404
    big = json.dumps({"text": "x" * 3000}).encode()
    assert post(client, "inbox", big, **signed(big)).status_code == 413
    assert post(client, "inbox", b"[1, 2]", **signed(b"[1, 2]")).status_code == 400
    assert client.get("/llm/wakes/inbox/").status_code == 405
    assert not WakeLog.objects.exists()


def test_hmac_webhooks_with_a_key_in_the_body_and_a_data_filter(client, hooks, declare_wake, no_worker):
    declare_wake(
        "shop.paid",
        graph="chat",
        when=on_webhook("shop", data=lambda body, request: {"order": body["order"]} if body["paid"] else None),
        task="Thank them for order {data[order]}",
        thread="new",
    )
    for paid, event_id in ((True, "e1"), (False, "e2")):
        body = json.dumps({"event": {"id": event_id}, "order": 42, "paid": paid}).encode()
        sig = hmac.new(b"shh", body, hashlib.sha256).hexdigest()
        assert post(client, "shop", body, HTTP_X_SHOP_SIGNATURE=f"sha256={sig}").status_code == 202
    log = WakeLog.objects.get()  # the unpaid one was ignored
    assert log.key == "e1" and log.data == {"order": 42}


def test_system_checks(settings, hooks, declare_wake):
    from llm_kit.wakes.checks import wake_webhooks_can_be_checked, woken_runs_survive_restarts

    declare_wake("x.hooked", graph="chat", when=on_webhook("unset"), task="t")
    ids = [c.id for c in wake_webhooks_can_be_checked()]
    assert ids.count("llm_kit.E004") == 1 and ids.count("llm_kit.W007") == 2  # "inbox" and "shop": nobody listens
    assert [c.id for c in woken_runs_survive_restarts()] == ["llm_kit.W006"]
    settings.LLM_KIT = {**settings.LLM_KIT, "RUN_EXECUTOR": "celery"}
    assert woken_runs_survive_restarts() == []


# --- limits, failures, pausing


def test_a_limit_caps_runs_per_window(declare_wake, no_worker):
    declare_wake("x.capped", graph="chat", when=manual(), task="t", thread="new", limit="2/h")
    assert [wakes.fire("x.capped").outcome for _ in range(3)] == ["started", "started", "limited"]
    with pytest.raises(Exception, match="limit="):
        wakes.wake("x.bad", graph="chat", when=manual(), task="t", limit="often")


def test_failures_in_a_row_pause_the_wake_and_raise_an_alert(declare_wake, settings, no_worker):
    from llm_kit.monitoring import alerts
    from llm_kit.monitoring.health import report

    settings.LLM_KIT = {**settings.LLM_KIT, "WAKE_PAUSE_AFTER": 2}
    heard = []
    wakes.wake_paused.connect(lambda sender, wake, state, reason, **kw: heard.append(wake), weak=False)
    rule = AlertRule.objects.create(name="wakes", kind="wake_paused")
    declare_wake("x.flaky", graph="chat", when=manual(), task=lambda e: 1 / 0)
    assert [wakes.fire("x.flaky").outcome for _ in range(3)] == ["error", "error", "paused"]
    state = WakeState.objects.get(wake="x.flaky")
    assert not state.enabled and state.paused_by == "failures" and "ZeroDivisionError" in state.paused_reason
    assert heard == ["x.flaky"]
    assert any("x.flaky is paused" in issue for issue in report()["issues"])
    event = alerts.check(rule)
    assert event is not None and "x.flaky" in event.message

    wakes.resume("x.flaky")
    state.refresh_from_db()
    assert state.enabled and state.failures == 0


def test_runs_that_fail_count_and_a_good_run_resets(user, declare_wake, settings):
    settings.LLM_KIT = {**settings.LLM_KIT, "WAKE_PAUSE_AFTER": 3}
    declare_wake("x.boom", graph="boom", when=manual(), task="t", thread="new")
    for _ in range(2):
        finish(wakes.fire("x.boom").run)
    assert WakeState.objects.get(wake="x.boom").failures == 2
    declare_wake("x.boom", graph="chat", when=manual(), task="t", thread="new")  # fixed
    finish(wakes.fire("x.boom").run)
    assert WakeState.objects.get(wake="x.boom").failures == 0


# --- fan-out


def test_for_each_starts_one_run_per_target_in_its_own_thread(world, declare_wake, no_worker):
    declare_wake(
        "billing.daily",
        agent="tests.assistant",
        when=manual(),
        task="Your morning summary",
        for_each=lambda event: [world["alice"], (world["bob"], world["globex"].pk), Owner(user=None, tenant=999)],
    )
    parent = wakes.fire("billing.daily")
    assert parent.outcome == "fanned_out" and parent.run is None
    children = list(parent.targets.order_by("pk"))
    assert [c.outcome for c in children] == ["started", "started", "started"]
    runs = [c.run for c in children]
    assert [r.user for r in runs] == [world["alice"], world["bob"], None]
    assert [r.tenant for r in runs] == [str(world["acme"].pk), str(world["globex"].pk), "999"]
    assert len({r.thread_id for r in runs}) == 3
    # The next morning each lands in its own thread again.
    again = [c.run.thread_id for c in wakes.fire("billing.daily").targets.order_by("pk")]
    assert again == [r.thread_id for r in runs]


# --- health, admin, commands


def test_health_reports_a_ticker_that_never_ran(declare_wake):
    from llm_kit.monitoring.health import report
    from llm_kit.wakes.ticker import tick

    declare_wake("x.hourly", graph="chat", when=every("1h"), task="t")
    assert any("need the ticker" in issue for issue in report()["issues"])
    tick()
    assert not any("ticker" in issue for issue in report()["issues"])


def test_admin_lists_fires_pauses_and_overrides(client, django_user_model, declare_wake, no_worker):
    client.force_login(django_user_model.objects.create_superuser("admin", "a@example.com", "pw"))
    declare_wake("x.admin", graph="chat", when=every("1h"), task="t", thread="new")
    page = client.get("/admin/llm_kit/wakestate/")
    assert page.status_code == 200 and b"x.admin" in page.content and b"every 1h" in page.content
    state = WakeState.objects.get(wake="x.admin")
    url = "/admin/llm_kit/wakestate/"
    client.post(url, {"action": "fire_now", "_selected_action": [state.pk]})
    assert WakeLog.objects.get(wake="x.admin").source == "manual"
    client.post(url, {"action": "pause", "_selected_action": [state.pk]})
    assert not WakeState.objects.get(pk=state.pk).enabled
    change = f"/admin/llm_kit/wakestate/{state.pk}/change/"
    bad = client.post(change, {"schedule_override": "whenever"})
    assert bad.status_code == 200 and b"cron line" in bad.content
    client.post(change, {"schedule_override": "every 15m"})
    state.refresh_from_db()
    assert state.schedule_override == "every 15m" and not state.enabled  # the pause is kept
    assert client.get("/admin/llm_kit/wakelog/").status_code == 200


def test_llm_kit_agents_lists_wakes(world, declare_wake):
    declare_wake("x.listed", agent="tests.assistant", when=every("1h"), task="t")
    out = StringIO()
    call_command("llm_kit_agents", stdout=out)
    assert "woken by: x.listed (every 1h)" in out.getvalue()


def test_a_run_started_by_hand_is_not_counted(user, declare_wake):
    declare_wake("x.after", graph="chat", when=manual(), task="t")
    finish(background.start(Thread.objects.create(graph="boom", user=user), {"message": "x"}, user=user))
    assert not WakeState.objects.filter(failures__gt=0).exists()


def test_a_standing_desk_waits_for_an_unanswered_question(user, declare_wake):
    from llm_kit.runtime.threads import open_thread

    desk = open_thread("approval", key="desk", user=user)
    asking = finish(background.start(desk, {"input": {"request": "pay supplier", "log": []}}, user=user))
    assert asking.status == "interrupted"
    declare_wake("x.desk", graph="approval", when=manual(), task="t", thread=lambda e: "desk", act_as=user)
    declare_wake("x.poll", graph="approval", when=manual(), task="t", thread=lambda e: "desk", busy="skip")
    assert wakes.fire("x.poll").outcome == "skipped_busy"
    waiting = wakes.fire("x.desk")
    assert waiting.outcome == "queued" and waiting.run.status == "waiting"  # not started over the question
    answered = finish(background.start(desk, {"resume": "approved"}, user=user))
    assert answered.status == "done"
    waiting.run.refresh_from_db()
    assert waiting.run.status != "waiting"  # moved on once the question was answered
    finish(waiting.run)


def test_monitoring_breaks_spend_down_by_wake(user, keys, declare_wake, settings):
    from llm_kit import monitoring
    from llm_kit.core.observability import flush, recorder
    from llm_kit.models import LLMCall, LLMRun
    from llm_kit.observability.setup import configure

    settings.LLM_KIT = {**settings.LLM_KIT, "RECORD_SINKS": ["database"]}
    configure()
    try:
        declare_wake("x.priced", graph="catalogue", when=manual(), task="price me", thread="new", act_as=user)
        woken = finish(wakes.fire("x.priced").run)
        by_hand = finish(
            background.start(Thread.objects.create(graph="catalogue", user=user), {"message": "hi"}, user=user)
        )
        assert woken.status == by_hand.status == "done"
        assert flush()
    finally:
        recorder.configure([], None)
    assert LLMCall.objects.get(run_id=woken.pk).tags == {"wake": "x.priced"}
    assert LLMRun.objects.get(run_id=woken.pk).tags == {"wake": "x.priced"}
    assert LLMCall.objects.get(run_id=by_hand.pk).tags == {}

    rows = {r["key"]: r["calls"] for r in monitoring.breakdown(by="wake")["rows"]}
    assert rows == {"x.priced": 1, None: 1}
    assert monitoring.summary(wake="x.priced")["calls"] == 1 and monitoring.summary(wake="x.priced")["runs"] == 1
    assert [r["key"] for r in monitoring.top(by="wake", metric="calls")["rows"]] == ["x.priced"]
    groups = {p["group"] for p in monitoring.timeseries("calls", bucket="hour", group_by="wake")["points"]}
    assert groups == {"x.priced", None}
    from django.contrib.auth import get_user_model
    from django.test import Client
    from rest_framework.test import APIClient

    api = APIClient()
    api.force_authenticate(get_user_model().objects.create_user("ops", is_staff=True))
    r = api.get("/llm/api/monitoring/breakdown/", {"by": "wake", "wake": "x.priced"})
    assert r.status_code == 200 and [row["key"] for row in r.json()["rows"]] == ["x.priced"]
    admin = Client()
    admin.force_login(get_user_model().objects.create_superuser("boss", "b@example.com", "pw"))
    page = admin.get("/admin/llm_kit/monitoringdashboard/")
    assert page.status_code == 200 and b"By wake" in page.content and b"x.priced" in page.content
