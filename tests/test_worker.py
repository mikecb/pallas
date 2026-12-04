"""The worker and delivery of the outbox (STACK 2, 7)."""

import json
from datetime import timedelta

import pytest

from pallas import notify, worker
from pallas.jobs import PLATFORM
from pallas.model import Op, PallasError, Principal
from tests.conftest import person


def note(service, to="dana", subject="Two things wait on you", nid="ntf_1"):
    with service.store.transaction() as tx:
        tx.append(
            "briefing_posted",
            PLATFORM,
            "test",
            ops=[
                Op(
                    op="put",
                    kind="notification",
                    id=nid,
                    data={
                        "to": to,
                        "subject": subject,
                        "body": "A review is due.",
                        "about": ["doc_1"],
                        "on": tx.today().isoformat(),
                        "state": "pending",
                        "job_id": None,
                    },
                )
            ],
        )
    return nid


class Webhook:
    def __init__(self, fail=False):
        self.posts, self.fail = [], fail

    def __call__(self, url, body):
        if self.fail:
            raise OSError("connection refused")
        self.posts.append((url, body))


def test_the_outbox_is_posted_to_a_webhook_and_each_outcome_recorded(service, tmp_path):
    nid = note(service)
    hook = Webhook()
    # Nowhere to send it: it waits, untried.
    assert service.deliver(hook, environ={}) == {"sent": 0, "failed": 0, "no_destination": 1}
    assert hook.posts == []

    # A person's own webhook wins over the default.
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps({"dana": "https://hooks.example.com/dana"}))
    env = {"PALLAS_WEBHOOKS": str(hooks), "PALLAS_WEBHOOK_URL": "https://hooks.example.com/all"}
    assert service.deliver(hook, environ=env)["sent"] == 1
    [(url, body)] = hook.posts
    assert url == "https://hooks.example.com/dana"
    assert body["text"].startswith("*Two things wait on you*\nA review is due.")
    assert body["pallas"]["notification_id"] == nid and body["pallas"]["to"] == "dana"
    [told] = service.list_notifications(person("dana"))
    assert told["state"] == "sent" and told["attempts"] == 1 and told["delivered_at"]
    # Sent once only.
    assert service.deliver(hook, environ=env)["sent"] == 0
    assert any(e.type == "notification_delivered" for e in service.store.entries())


def test_a_failed_post_is_tried_again_and_given_up_after_five(service):
    note(service)
    env = {"PALLAS_WEBHOOK_URL": "https://hooks.example.com/all"}
    for _ in range(notify.MAX_ATTEMPTS - 1):
        assert service.deliver(Webhook(fail=True), environ=env)["failed"] == 1
        assert service.list_notifications(person("dana"))[0]["state"] == "pending"
    service.deliver(Webhook(fail=True), environ=env)
    [told] = service.list_notifications(person("dana"))
    assert told["state"] == "failed" and told["attempts"] == 5
    assert told["error"] == "connection refused"
    assert service.deliver(Webhook(), environ=env)["sent"] == 0  # not tried again


class SecondClock:
    """Moves a second each time it is read: a tick takes seconds, not the
    hour a clock moving a minute a read would make of it."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now


def test_a_tick_runs_what_is_due_and_skips_what_is_not_configured(service):
    service.store.clock = SecondClock(service.store.clock.now)
    first = worker.tick(service, env={})
    assert set(first) == {
        "queue-audit",
        "lapse-exceptions",
        "fetch",
        "queue-reviews",
        "queue-briefings",
        "index",
        "deliver",
    }
    # Straight after, only what runs every tick is due.
    assert set(worker.tick(service, env={})) == {"deliver"}
    service.store.clock.now += timedelta(hours=2)
    assert set(worker.tick(service, env={})) == {"queue-audit", "lapse-exceptions", "deliver"}
    service.store.clock.now += timedelta(days=1)
    assert "queue-reviews" in worker.tick(service, env={})
    # Forced, a task runs whether due or not.
    assert set(worker.tick(service, env={}, only=["fetch"], force=True)) == {"fetch"}
    shown = {t["task"]: t for t in worker.status(service, env={})}
    assert shown["fetch"]["ok"] is True and shown["fetch"]["due"] is False
    assert shown["sync-catalog"]["configured"] is False
    assert shown["sync-catalog"]["last_started"] is None
    with pytest.raises(ValueError, match="no task"):
        worker.tick(service, env={}, only=["nothing"])


def test_a_failed_task_is_recorded_and_the_rest_still_run(service, monkeypatch):
    def broken(principal):
        raise RuntimeError("the publisher is down")

    monkeypatch.setattr(service, "fetch_watches", broken)
    done = worker.tick(service, env={})
    assert done["fetch"] == {"error": "RuntimeError: the publisher is down"}
    assert "deliver" in done and "index" in done
    shown = {t["task"]: t for t in worker.status(service, env={})}
    assert shown["fetch"]["ok"] is False and shown["deliver"]["ok"] is True


def test_one_worker_ticks_at_a_time(service):
    with service.store.worker_lock() as mine:
        assert mine
        assert worker.tick(service, env={}) == {"skipped": "another worker is ticking"}
    assert "deliver" in worker.tick(service, env={})


def test_only_the_platform_itself_may_act_without_the_governance_role(service):
    assert service.queue_review_jobs(PLATFORM) is not None
    with pytest.raises(PallasError, match="governance"):
        service.queue_review_jobs(Principal(id="platform"))  # a name is not the platform
