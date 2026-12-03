"""Control results read back from Nomos (DESIGN 8.3; TOOLS 2.9)."""

import json
from datetime import timedelta

import pytest

from pallas.catalogfeed import FileFeed, pull_results
from pallas.jobs import PLATFORM
from pallas.model import PallasError, Principal
from pallas.resultsvc import worst
from tests.conftest import agent, person
from tests.test_controls import A, adopt
from tests.test_docsvc import DOC, start
from tests.test_exceptions import ask, decide, held  # noqa: F401  (a fixture)
from tests.test_expected import add_sub, estate, expected, rule  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)


def line(cursor, sub, result, op="upsert", system="sys_pay", exception=None):
    return {
        "feed": "control-results",
        "v": 1,
        "cursor": str(cursor),
        "op": op,
        "recorded_at": "2026-12-02T10:05:00Z",
        "effective_at": "2026-12-02T09:58:31Z",
        "key": {"system": system, "sub_control": sub},
        "record": {
            "result": result,
            "since": "2026-12-02T09:58:31Z",
            "evaluated_at": "2026-12-02T10:05:00Z",
            "exception": exception,
            "bindings": [
                {"binding": "bnd_7Q2", "version": 3, "class": "Datastore", "result": result}
            ],
            "coverage": {"in_scope": 4, "evaluated": 4, "deviating": 1, "unknown": 0},
            "evidence": [
                {
                    "norm": "nrm_4KD",
                    "norm_version": 5,
                    "sources": ["aws"],
                    "observed_at": "2026-12-02T09:58:31Z",
                    "findings": ["fnd_9M1X"],
                }
            ],
            "unbound_reason": None,
            "unbound_classes": [],
        },
    }


def trailer(cursor, count):
    return {
        "feed": "control-results",
        "v": 1,
        "trailer": True,
        "cursor": str(cursor),
        "count": count,
    }


def write(path, lines):
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


def results(service, **kw):
    return {
        i["sub_control_id"]: i
        for i in service.get_control_results(system_id="sys_pay", **kw)["items"]
    }


def test_before_anything_is_read_every_result_is_absent_and_never_a_pass(held):  # noqa: F811
    out = held.list_expected_controls("sys_pay")
    assert {x["result"]["value"] for x in out["expected_controls"]} == {"absent"}
    assert out["stale"] is True and out["feed_read_at"] is None
    assert held.get_system("sys_pay")["expected_controls"]["results"]["absent"] == out["count"]


def test_results_are_read_by_snapshot_then_by_cursor_and_shown_beside_each_control(held, tmp_path):  # noqa: F811
    snap = write(tmp_path / "snap.jsonl", [line(10, held.any_sub, "conforms"), trailer(10, 1)])
    out = pull_results(held, PLATFORM, FileFeed(snap))
    assert out["snapshot"]["new"] == 1 and held.results_cursor() == "10"
    got = held.list_expected_controls("sys_pay")
    row = next(x for x in got["expected_controls"] if x["sub_control"]["id"] == held.any_sub)
    assert row["result"] == {
        "value": "conforms",
        "since": "2026-12-02T09:58:31Z",
        "evaluated_at": "2026-12-02T10:05:00Z",
    }
    assert got["stale"] is False

    # The changes after the cursor: a deviation, then read again (nothing new).
    changes = write(tmp_path / "changes.jsonl", [line(11, held.any_sub, "deviates")])
    feed = FileFeed(snap, changes)
    assert pull_results(held, PLATFORM, feed)["changes"]["changed"] == 1
    assert pull_results(held, PLATFORM, feed)["changes"].get("changed") is None
    detail = results(held)[held.any_sub]
    assert detail["result"] == "deviates" and detail["evidence"][0]["sources"] == ["aws"]
    assert detail["coverage"]["deviating"] == 1
    assert [
        x["sub_control"]["id"]
        for x in held.list_expected_controls("sys_pay", result=["deviates"])["expected_controls"]
    ] == [held.any_sub]

    # A result Nomos stops publishing is ended; read as of before, it is still there.
    before = held.store.clock()
    retire = write(tmp_path / "retire.jsonl", [line(12, held.any_sub, "deviates", op="retire")])
    held.sync_control_results(PLATFORM, FileFeed(retire).snapshot(), snapshot=False)
    assert results(held)[held.any_sub]["result"] == "absent"
    assert results(held, as_of=before)[held.any_sub]["result"] == "deviates"


def test_a_deviation_under_a_granted_exception_is_shown_as_excepted(held):  # noqa: F811
    eid = ask(held, held.any_sub)["exception_id"]
    decide(held, eid)
    held.sync_control_results(
        PLATFORM,
        [line(20, held.any_sub, "deviates", exception=eid), trailer(20, 1)],
        snapshot=True,
    )
    item = results(held)[held.any_sub]
    assert item["result"] == "excepted" and item["exception_id"] == eid
    assert held.get_system("sys_pay")["expected_controls"]["results"]["excepted"] == 1


def test_a_common_control_takes_the_worst_of_its_sub_controls(held):  # noqa: F811
    second = add_sub(held, "cc_ac-1", "Shared accounts are not used.")
    lines = [line(30, held.any_sub, "conforms"), line(31, second, "partial"), trailer(31, 2)]
    held.sync_control_results(PLATFORM, lines, snapshot=True)
    out = held.get_control_results(common_control_id="cc_ac-1")
    [pay] = [x for x in out["rolled_up"] if x["system_id"] == "sys_pay"]
    assert pay["result"] == "partial" and pay["sub_controls"] == 2
    assert worst(["conforms", "excepted", "unknown"]) == "deviates"
    assert worst(["conforms", "partial", "unknown"]) == "unknown"
    assert worst(["conforms", "unknown", "unbound"]) == "unbound"
    assert worst(["conforms", "absent"]) == "absent"
    assert worst(["conforms"]) == "conforms"
    # A snapshot is the whole of it: what it leaves out is no longer held.
    held.sync_control_results(
        PLATFORM, [line(40, second, "conforms"), trailer(40, 1)], snapshot=True
    )
    assert results(held)[held.any_sub]["result"] == "absent"


def test_results_never_change_what_is_expected(held):  # noqa: F811
    before = held.list_expected_controls("sys_pay")["count"]
    held.sync_control_results(
        PLATFORM, [line(50, held.any_sub, "deviates"), trailer(50, 1)], snapshot=True
    )
    assert held.list_expected_controls("sys_pay")["count"] == before
    assert held.rederive(person("gia"))["opened"] == held.rederive(person("gia"))["opened"]


def test_lines_pallas_cannot_read_are_not_read_at_all(held):  # noqa: F811
    with pytest.raises(PallasError, match="version 2"):
        held.sync_control_results(
            PLATFORM, [line(60, held.any_sub, "conforms") | {"v": 2}, trailer(60, 1)], snapshot=True
        )
    with pytest.raises(PallasError, match="not complete"):
        held.sync_control_results(PLATFORM, [trailer(60, 1)], snapshot=True)
    with pytest.raises(PallasError, match="unknown result"):
        bad = line(60, held.any_sub, "fine")
        held.sync_control_results(PLATFORM, [bad, trailer(60, 1)], snapshot=True)
    with pytest.raises(PallasError, match="governance"):
        held.sync_control_results(Principal(id="platform"), [trailer(60, 0)], snapshot=True)
    assert held.results_cursor() is None


def test_results_go_stale_when_the_feed_is_not_read(held):  # noqa: F811
    held.sync_control_results(PLATFORM, [trailer(70, 0)], snapshot=True)
    assert held.get_control_results(system_id="sys_pay")["stale"] is False
    held.store.clock.now += timedelta(hours=3)
    assert held.get_control_results(system_id="sys_pay")["stale"] is True


# --- the governance gaps that read results (DESIGN 5.3) ---------------------------------


def unbound(cursor, sub, system="sys_pay", result="unbound", since="2026-10-01T00:00:00Z"):
    out = line(cursor, sub, result, system=system)
    out["record"] |= {
        "since": since,
        "bindings": [],
        "unbound_reason": "no binding reaches this class",
        "unbound_classes": ["Workload"],
    }
    return out


def test_an_expected_control_no_machine_checks_is_a_governance_gap(held):  # noqa: F811
    gaps = held.list_gaps()
    assert gaps["controls_unbound_or_partial"] == []  # absent is not unbound
    assert gaps["results"]["feed_read_at"] is None
    assert "controls unbound or partial" not in gaps["not_yet_reported"]

    held.sync_control_results(PLATFORM, [unbound(30, held.any_sub), trailer(30, 1)], snapshot=True)
    gaps = held.list_gaps()
    [gap] = gaps["controls_unbound_or_partial"]
    assert gap["system_id"] == "sys_pay" and gap["sub_control_id"] == held.any_sub
    assert gap["result"] == "unbound" and gap["since"] == "2026-10-01T00:00:00Z"
    assert gap["days"] >= 60 and gap["unbound_classes"] == ["Workload"]
    assert gaps["counts"]["controls_unbound_or_partial"] == 1

    # Narrowed: to the source that brings it in, to a system, to a document.
    assert len(held.list_gaps(source_id=A)["controls_unbound_or_partial"]) == 1
    mine = held.list_gaps(system_id="sys_pay")
    assert len(mine["controls_unbound_or_partial"]) == 1
    assert mine["requirements_unmapped"] == [] and mine["reviews_overdue"] == []
    assert held.list_gaps(system_id="sys_wiki")["controls_unbound_or_partial"] == []
    with pytest.raises(PallasError):
        held.list_gaps(system_id="sys_nope")
    with pytest.raises(PallasError):
        held.list_gaps(source_id=A, system_id="sys_pay")

    # Partial is a gap too; once checked in full it is not.
    held.sync_control_results(
        PLATFORM, [unbound(31, held.any_sub, result="partial")], snapshot=False
    )
    assert held.list_gaps()["controls_unbound_or_partial"][0]["result"] == "partial"
    held.sync_control_results(PLATFORM, [line(32, held.any_sub, "conforms")], snapshot=False)
    assert held.list_gaps()["controls_unbound_or_partial"] == []


@pytest.fixture
def stated(estate):  # noqa: F811
    """A policy statement mapped to cc_ac-1, applying to all three systems."""
    adopt(estate, A)
    p = start(estate)
    estate.decide_proposal(agent("gia"), p["proposal_id"], "accept", "ok", "acc:doc")
    a = estate.draft_document_approval(
        agent("anton"), DOC, effective_from="2027-01-01", rationale="r", idempotency_key="ap"
    )
    estate.commit_approval(person("anton"), a["approval_id"])
    p = estate.propose_mapping(
        agent("gia"),
        statement_id=STM,
        common_control_id="cc_ac-1",
        relationship="equal_to",
        rationale="r",
        idempotency_key="ms",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:ms")
    rule(estate, {"not": {"attr": "system.retired", "is": True}}, "r:all", document_id=DOC)
    return estate


STM = "stm_ACC_002"


def test_a_statement_most_systems_deviate_from_is_a_question_for_its_owner(stated):
    sub = stated.any_sub
    systems = ("sys_pay", "sys_wiki", "sys_lab")
    for s in systems:
        assert sub in {x["sub_control"]["id"] for x in expected(stated, s).values()}

    def read(cursor, *values):
        lines = [line(cursor, sub, v, system=s) for s, v in zip(systems, values, strict=True)]
        stated.sync_control_results(PLATFORM, [*lines, trailer(cursor, 3)], snapshot=True)
        return stated.list_gaps()["statements_widely_deviated_from"]

    # One of three is a finding about that system, not about the statement.
    assert read(40, "deviates", "conforms", "conforms") == []
    [gap] = read(41, "deviates", "deviates", "conforms")
    assert gap["statement_id"] == STM and gap["document_id"] == DOC
    assert gap["systems"] == 3 and gap["deviating"] == 2
    assert gap["systems_deviating"] == ["sys_pay", "sys_wiki"] and gap["excepted"] == 0

    # Narrowed to the document it is in, or to a system that deviates; not
    # to a source, nor to a system that meets it.
    assert len(stated.list_gaps(document_id=DOC)["statements_widely_deviated_from"]) == 1
    assert len(stated.list_gaps(system_id="sys_wiki")["statements_widely_deviated_from"]) == 1
    assert stated.list_gaps(system_id="sys_lab")["statements_widely_deviated_from"] == []
    assert stated.list_gaps(source_id=A)["statements_widely_deviated_from"] == []


def test_results_that_question_a_statement_ask_for_a_review_once(stated):
    sub, systems = stated.any_sub, ("sys_pay", "sys_wiki", "sys_lab")
    assert stated.queue_review_jobs(PLATFORM)["jobs"] == []  # nothing due, nothing read

    # Two of three deviate: the policy holding the statement is to be reviewed.
    lines = [
        line(50, sub, v, system=s)
        for s, v in zip(systems, ("deviates", "deviates", "conforms"), strict=True)
    ]
    stated.sync_control_results(PLATFORM, [*lines, trailer(50, 3)], snapshot=True)
    queued = stated.queue_review_jobs(PLATFORM)
    assert queued["documents_for_results"] == [DOC] and len(queued["jobs"]) == 1
    view = stated.get_job(stated.principal_for_job(queued["jobs"][0]))
    assert view["document"]["document_id"] == DOC
    [deviated] = view["results"]["statements_widely_deviated_from"]
    assert deviated == {"statement_id": STM, "systems": 3, "deviating": 2, "excepted": 0}
    assert view["results"]["controls_long_unchecked"] == []
    assert "deviate" in view["question"]

    # Asked about once: not again while it waits, nor after, for the same results.
    assert stated.queue_review_jobs(PLATFORM)["jobs"] == []
    stated.start_job(queued["jobs"][0])
    stated.complete_job(
        stated.principal_for_job(queued["jobs"][0]), "Right as written.", [DOC], [], 0.8, "c"
    )
    assert stated.queue_review_jobs(PLATFORM)["jobs"] == []

    # A control the statement leads to, unchecked for months, is a new question;
    # one unchecked for days is not yet.
    lines = [
        unbound(51, sub, system="sys_pay", since="2026-12-01T00:00:00Z"),
        line(51, sub, "conforms", system="sys_wiki"),
        line(51, sub, "conforms", system="sys_lab"),
    ]
    stated.sync_control_results(PLATFORM, [*lines, trailer(51, 3)], snapshot=True)
    assert stated.queue_review_jobs(PLATFORM)["jobs"] == []
    lines[0] = unbound(52, sub, system="sys_pay")
    stated.sync_control_results(PLATFORM, [*lines, trailer(52, 3)], snapshot=True)
    queued = stated.queue_review_jobs(PLATFORM)
    view = stated.get_job(stated.principal_for_job(queued["jobs"][0]))
    [unchecked] = view["results"]["controls_long_unchecked"]
    assert unchecked["statement_id"] == STM and unchecked["system_id"] == "sys_pay"
    assert unchecked["result"] == "unbound" and unchecked["days"] >= 60
    assert view["results"]["statements_widely_deviated_from"] == []
