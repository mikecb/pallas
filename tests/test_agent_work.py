"""What the agents did, as a record, a feed and a thing the next job is told
(AGENTS-CONVENTION 2 to 4, STACK 31)."""

from types import SimpleNamespace as NS

import pytest

from conformance import agentcheck, feedcheck
from pallas import agentwork
from pallas.agents import Outcome, _reported, run_job
from pallas.agents.runners import count, session_usage
from tests.conftest import agent, person
from tests.scripted_agent import ScriptedRunner
from tests.test_agents import B, good_agent, ready  # noqa: F401  (a fixture)

USED = {
    "requests": 3,
    "input_tokens": 1200,
    "output_tokens": 340,
    "cache_read_input_tokens": 900,
    "cache_creation_input_tokens": 100,
}


class Metered(ScriptedRunner):
    backend = "claude-api"

    def run(self, job_id, definition):
        done = super().run(job_id, definition)
        return Outcome(done.ok, done.detail, {"model": "claude-opus-5-5", "usage": USED})


def busy_agent(call):
    """Maps each requirement, which applies at once, and proposes two new
    controls, which wait for a person."""
    for n, name in enumerate(("Key rotation", "Asset register")):
        call(
            "propose_control",
            change={"type": "add_common_control", "name": name, "objective": f"Keep {name}."},
            rationale="Nothing held covers this.",
            idempotency_key=f"c{n}",
        )
    good_agent(call)


def lines(feed):
    return [x for x in feed if x["type"] in ("record", "change")]


@pytest.fixture
def worked(ready):  # noqa: F811
    """One mapping job run to its end, with everything it proposed decided:
    the first rejected, the rest accepted."""
    [job_id] = ready.queue_mapping_jobs(agent("gia"), B)["jobs"]
    run_job(ready, Metered(ready, busy_agent), job_id)
    with ready.store.reader() as r:
        waiting = sorted(pid for pid, p in r.list("proposal") if p["state"] == "open")
    for n, pid in enumerate(waiting):
        ready.decide_proposal(
            person("gia"),
            pid,
            "reject" if n == 0 else "accept",
            "Key rotation belongs under another control." if n == 0 else "Agreed.",
            f"d{n}",
        )
    return ready, job_id, waiting


def test_a_job_keeps_what_ran_it(worked):
    service, job_id, _ = worked
    with service.store.reader() as r:
        run = r.need("job", job_id)["run"]
    assert run["backend"] == "claude-api" and run["model"] == "claude-opus-5-5"
    assert run["usage"] == USED and run["cost_usd"] is None
    assert run["prompt"].startswith("sha256:") and len(run["prompt"]) == 71
    # The same words and tools give the same name; other words, another.
    assert agentwork.prompt_digest("a", {"x", "y"}) == agentwork.prompt_digest("a", ["y", "x"])
    assert agentwork.prompt_digest("a", {"x"}) != agentwork.prompt_digest("b", {"x"})


def test_a_runner_that_reports_nothing_leaves_it_null(ready):  # noqa: F811
    [job_id] = ready.queue_mapping_jobs(agent("gia"), B)["jobs"]
    run_job(ready, ScriptedRunner(ready, good_agent), job_id)
    with ready.store.reader() as r:
        run = r.need("job", job_id)["run"]
    assert (run["backend"], run["model"], run["usage"], run["cost_usd"]) == (None,) * 4
    assert run["prompt"].startswith("sha256:")
    [job] = [x for x in lines(ready.agent_work_snapshot()) if x["kind"] == "job"]
    assert agentcheck.check_record({k: v for k, v in job.items() if k != "type"}) == []


def test_what_each_backend_reports_is_read():
    seen = {"model": "asked", "usage": dict.fromkeys(agentwork.USAGE, 0)}
    count(seen, NS(model="answered", usage=NS(input_tokens=5, output_tokens=2)))
    count(seen, NS(usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=7)))
    assert seen["model"] == "answered"
    assert seen["usage"] == {
        "requests": 2,
        "input_tokens": 6,
        "output_tokens": 3,
        "cache_read_input_tokens": 7,
        "cache_creation_input_tokens": 0,
    }
    said = session_usage(
        {
            "input_tokens": 5000,
            "output_tokens": 3200,
            "cache_read_input_tokens": 20000,
            "cache_creation": {"ephemeral_5m_input_tokens": 2000, "ephemeral_1h_input_tokens": 0},
            "list_cost": {"amount": "187", "currency": "USD"},
        }
    )
    assert said["cost_usd"] == 1.87 and said["usage"]["requests"] is None
    assert said["usage"]["cache_creation_input_tokens"] == 2000
    assert session_usage(None) == {}
    code = _reported('{"usage": {"input_tokens": 4}, "num_turns": 2, "total_cost_usd": 0.5}', "m")
    assert code == {"model": "m", "usage": {"requests": 2, "input_tokens": 4}, "cost_usd": 0.5}
    assert _reported("not json", None) == {"model": None}
    kept = agentwork.clean_run(code)
    assert kept["usage"]["output_tokens"] is None and kept["usage"]["input_tokens"] == 4


def test_the_feed_says_what_was_done_and_what_became_of_it(worked):
    service, job_id, waiting = worked
    snap = service.agent_work_snapshot()
    records = lines(snap)
    [job] = [x for x in records if x["kind"] == "job"]
    assert (job["id"], job["role"], job["state"]) == (job_id, "mapping", "completed")
    assert job["usage"] == USED and job["queued_at"] < job["started_at"] < job["ended_at"]
    changes = {x["id"]: x for x in records if x["kind"] == "change"}
    assert len(changes) == 5 and all(c["job"] == job_id for c in changes.values())
    proposed = [changes[p] for p in waiting]
    assert [c["state"] for c in proposed] == ["rejected"] + ["accepted"] * (len(waiting) - 1)
    assert all(c["tier"] == "proposal" and c["decided_by"] == "person" for c in proposed)
    assert all(c["opened_at"] < c["decided_at"] for c in proposed)
    applied = [c for c in changes.values() if c["tier"] == "auto"]
    assert all(c["state"] == "applied" and c["decided_by"] == "service" for c in applied)
    assert (len(applied), len(proposed)) == (3, 2)
    # No reason, rationale, summary or name: nothing in it is free text.
    for x in records:
        assert agentcheck.check_record({k: v for k, v in x.items() if k != "type"}) == []
    assert "Key rotation" not in str(snap) and "top candidate" not in str(snap)

    # The changes from the start end where the snapshot stands.
    every = lines(service.agent_work_changes("0"))
    last = {(x["record"]["kind"], x["record"]["id"]): x["record"] for x in every}
    now = {k: v for x in records for k, v in [((x["kind"], x["id"]), dict(x))]}
    assert all(v.pop("since_cursor") for v in now.values())
    assert last == now
    page = service.agent_work_changes("0", limit=1)
    assert page[-1]["more"] is True and len(lines(page)) >= 1


def test_the_feed_keeps_both_conventions(worked):
    service, _, _ = worked
    from tests.test_web import Browser, Idp

    idp = Idp()
    client = Browser(service, idp).client
    token = {"Authorization": f"Bearer {idp.token(email='svc-ops')}"}

    def get(path, query, headers=token):
        got = client.get(path, params=query, headers=headers)
        return got.status_code, got.text

    assert get("/feeds/v1/agent-work/snapshot", {})[0] == 403  # granted like any feed
    service.grant_role(person("gia"), "svc-ops", "reader:agent-work", "the operator", "gw")
    assert feedcheck.check_publisher(get, "agent-work", anonymous=lambda p, q: get(p, q, {})) == []
    assert agentcheck.check_feed(get) == []


def test_the_next_job_is_told_what_became_of_the_last(worked):
    service, job_id, waiting = worked
    with service.store.reader() as r:
        first = service._earlier_decisions(r, "mapping", None)
        assert service._earlier_decisions(r, "review", None) == []
    assert [d["id"] for d in first] == list(reversed(waiting))  # newest first
    rejected = first[-1]
    assert rejected["state"] == "rejected" and rejected["decided_by"] == "person"
    assert rejected["untrusted_reason"] == "Key rotation belongs under another control."
    # The words of the change it can be told by, without its long text.
    assert rejected["change"] == "add_common_control"
    assert rejected["what"]["id"].startswith("cc_") and "Keep" not in str(rejected["what"])
    assert agentcheck.check_earlier_decisions({"earlier_decisions": first}) == []

    # Through the tool, as the agent reads it.
    told = {}

    def reads(call):
        told.update(call("get_job"))
        call(
            "complete_job",
            summary="Read.",
            examined=[],
            findings=[],
            confidence=0.5,
            idempotency_key="done",
        )

    ingest_more = service.create_job(
        agent("gia"), "mapping", "Map these.", {"item_ids": [], "source": B}, "again"
    )
    run_job(service, ScriptedRunner(service, reads), ingest_more["job_id"])
    assert agentcheck.check_earlier_decisions(told) == []
    assert [d["id"] for d in told["earlier_decisions"]] == list(reversed(waiting))


def test_the_kit_finds_what_breaks_the_convention():
    job = {
        "kind": "job", "id": "job_1", "role": "mapping", "state": "completed",
        "backend": None, "model": None, "prompt": None, "queued_at": None,
        "started_at": None, "ended_at": None, "usage": None, "cost_usd": None,
    }  # fmt: skip
    assert agentcheck.check_record(job) == []
    assert agentcheck.check_record(job | {"state": "done"}) != []
    assert agentcheck.check_record(job | {"note": "the agent was slow today"}) == [
        "job job_1.note: free text is not published in this feed"
    ]
    assert agentcheck.check_record({k: v for k, v in job.items() if k != "usage"}) == [
        "job job_1: usage is left out (a value not held is null)"
    ]
    assert agentcheck.check_record(job | {"usage": {"requests": 1}}) != []
    assert agentcheck.check_record({"kind": "verdict", "id": "v1", "verdict": "used"}) == []
    assert agentcheck.check_earlier_decisions({}) != []
    decision = {
        "id": "prop_1", "change": "set_mapping", "state": "rejected",
        "decided_at": "2027-01-02T10:00:00Z", "decided_by": "person", "what": {},
        "untrusted_reason": "Not this control.",
    }  # fmt: skip
    assert agentcheck.check_earlier_decisions({"earlier_decisions": [decision]}) == []
    assert agentcheck.check_earlier_decisions(
        {"earlier_decisions": [decision | {"reason": "Not this control."}]}
    ) == ["earlier_decisions[0].reason: free text is not published in this feed"]
    assert agentcheck.check_earlier_decisions({"earlier_decisions": [decision | {"state": "open"}]})
