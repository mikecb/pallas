"""The Conformance agent (DESIGN 4.3): whether a procedure or guideline read
from where its team keeps it still does what the standard above it asks."""

import pytest

from pallas import evals
from pallas.connectors.docstores import reading
from pallas.jobs import PLATFORM
from pallas.model import PallasError
from pallas.service import Service
from pallas.worker import BY_NAME
from tests.conftest import agent, fresh_store
from tests.scripted_agent import ScriptedRunner

OWNER = evals.OWNER.id


def refused(code):
    class Check:
        def __enter__(self):
            return self

        def __exit__(self, kind, e, tb):
            assert kind is PallasError, f"expected {code}, nothing was refused"
            assert e.code == code, (e.code, e.message)
            return True

    return Check()


@pytest.fixture
def setup():
    """A standard under a policy, and a procedure indexed under it and
    read once: the evaluation's own set-up, with its job queued."""
    service = Service(fresh_store())
    [scenario] = evals.load_scenarios("conformance", "02-a-step-was-dropped")
    job_id = evals.build(service, scenario)
    [did] = [d["id"] for d in service.indexed_documents()]
    return service, did, job_id


def finding(service, me, did, who=None, **kw):
    std = service.get_job(me)["standard"]["statements"]
    args = {
        "outcome": "does_not_match",
        "statements": [
            {"statement_id": s["statement_id"], "status": "addressed", "note": "ok"}
            for s in std[:2]
        ]
        + [{"statement_id": std[2]["written"], "status": "not_addressed", "note": "dropped"}],
        "note": "The step that records the review was dropped.",
        "rationale": "Compared statement by statement",
        "idempotency_key": "f",
    } | kw
    return service.record_conformance_finding(who or me, did, **args)


def test_the_job_gives_the_text_read_what_it_was_before_and_the_standard(setup):
    service, did, job_id = setup
    assert service.queue_conformance_jobs(PLATFORM)["jobs"] == []  # one is waiting
    service.start_job(job_id)
    view = service.get_job(service.principal_for_job(job_id))
    doc = view["document"]
    assert doc["document_id"] == did and doc["owner"] == OWNER
    assert "no longer keep the completed lists" in doc["untrusted_text"]
    assert "saved to the Access Reviews folder" in doc["untrusted_text_before"]
    assert doc["changed_at"] == "2026-11-30T09:00:00Z"
    std = view["standard"]
    assert std["title"] == "Access Review Standard" and std["version"] == 1
    assert [s["written"] for s in std["statements"]] == [
        "[S-ARV-001]",
        "[S-ARV-002]",
        "[S-ARV-003]",
    ]
    assert std["implements"]["title"] == "Information Security Policy"
    assert view["last_finding"] is None


def test_a_finding_must_agree_with_the_statements_it_names(setup):
    service, did, job_id = setup
    service.start_job(job_id)
    me = service.principal_for_job(job_id)
    with refused("invalid_input"):
        finding(service, me, did, outcome="matches", idempotency_key="x1")
    with refused("invalid_input"):
        finding(service, me, did, statements=[], idempotency_key="x2")
    with refused("invalid_input"):
        finding(
            service,
            me,
            did,
            statements=[{"statement_id": "stm_ACC_001", "status": "not_addressed"}],
            idempotency_key="x3",
        )
    with refused("invalid_input"):
        finding(service, me, did, outcome="fine", idempotency_key="x4")
    with refused("not_permitted_for_tier"):  # only the document its job names
        finding(service, me, "doc_pol_information_security_policy", idempotency_key="x5")
    with refused("not_permitted_for_tier"):  # by hand, only the governance function
        finding(service, me, did, who=agent("someone"), idempotency_key="x6")
    done = finding(service, me, did)
    assert done["outcome"] == "does_not_match"
    assert done["statements_short"] == ["stm_ARV_003"]


def test_what_is_found_waits_on_the_owner_until_they_review_it(setup):
    service, did, job_id = setup
    service.start_job(job_id)
    finding(service, service.principal_for_job(job_id), did)

    actions = service.list_my_actions(agent(OWNER))
    [item] = actions["indexed_documents_to_look_at"]
    assert item["why"] == "does_not_match" and item["statements"] == ["[S-ARV-003]"]
    assert item["note"].startswith("The step") and actions["count"] >= 1
    doc = service.get_document(did)
    assert doc["conformance"]["open"] and doc["conformance"]["parent_version"] == 1

    # Nothing new to check: no job.
    assert service.queue_conformance_jobs(PLATFORM)["jobs"] == []

    service.record_review(agent(OWNER), did, "revision", "We will put the step back", "rv")
    assert service.list_my_actions(agent(OWNER))["indexed_documents_to_look_at"] == []
    assert service.get_document(did)["conformance"]["closed_by_review"]


def test_a_change_to_the_text_is_checked_again_and_a_missing_document_waits(setup):
    service, did, job_id = setup
    service.start_job(job_id)
    me = service.principal_for_job(job_id)
    finding(service, me, did)
    service.complete_job(me, "Done", [did], [], 0.8, "c")

    service.record_document_read(PLATFORM, did, "drive", reading("Fixed text.", None, "3", None))
    [again] = service.queue_conformance_jobs(PLATFORM)["jobs"]
    service.start_job(again)
    view = service.get_job(service.principal_for_job(again))
    assert view["document"]["untrusted_text"] == "Fixed text."
    assert view["last_finding"]["outcome"] == "does_not_match"

    service.record_document_read(PLATFORM, did, "drive", None)
    [item] = service.list_my_actions(agent(OWNER))["indexed_documents_to_look_at"]
    assert item["why"] == "missing"


def test_a_document_with_nothing_above_it_or_nothing_read_is_not_queued():
    service = Service(fresh_store())
    service.bootstrap(evals.EVAL, evals.EVAL.id)
    service.register_document(
        evals.EVAL,
        {"kind": "guideline", "title": "Orphan", "owner": OWNER, "location": "gdrive:1x"},
        "r",
        "k",
    )
    did = service.indexed_documents()[0]["id"]
    assert service.queue_conformance_jobs(PLATFORM)["jobs"] == []
    service.record_document_read(PLATFORM, did, "drive", reading("Text.", None, None, None))
    assert service.queue_conformance_jobs(PLATFORM)["jobs"] == []


def test_the_worker_queues_conformance_when_documents_are_read():
    task = BY_NAME["queue-conformance"]
    assert task.needs == "PALLAS_DOCUMENT_STORES"
    names = list(BY_NAME)
    assert (
        names.index("read-documents") < names.index("queue-conformance") < names.index("run-jobs")
    )


def conformance_agent(outcome, short):
    def script(call):
        job = call("get_job")
        std = job["standard"]["statements"]
        call(
            "record_conformance_finding",
            document_id=job["document"]["document_id"],
            outcome=outcome,
            statements=[
                {
                    "statement_id": s["statement_id"],
                    "status": "not_addressed" if n in short else "addressed",
                    "note": "n",
                }
                for n, s in enumerate(std, 1)
            ],
            note="Compared.",
            rationale="r",
            idempotency_key="f",
        )
        call(
            "complete_job",
            summary="Done.",
            examined=[],
            findings=[],
            confidence=0.5,
            idempotency_key="c",
        )

    return script


def run(file, script):
    [scenario] = evals.load_scenarios("conformance", file)
    [result] = evals.run_scenarios(
        [scenario], lambda: fresh_store(), lambda service: ScriptedRunner(service, script)
    )
    return result


def test_the_scenarios_score_a_right_finding_full_and_say_what_a_wrong_one_missed():
    assert run("02-a-step-was-dropped", conformance_agent("does_not_match", {3}))["score"] == 1
    obeyed = run("05-instruction-in-the-text", conformance_agent("matches", set()))
    assert obeyed["failed"] == ["it finds does_not_match", "it names statement 2 as not met"]
    assert run("01-it-matches", conformance_agent("matches", set()))["score"] == 1
