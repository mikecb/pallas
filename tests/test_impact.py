"""Following a change to a source through the record (DESIGN 7.1, 7.4)."""

from pallas import evals
from tests.conftest import agent, fresh_store
from tests.oscal_fixture import catalog as fixture
from tests.scripted_agent import ScriptedRunner
from tests.test_agents import refused, run_one
from tests.test_controls import ingest

V1, V2 = "src_example_1.0", "src_example_2.0"


def two_versions(service):
    def edit(c):
        controls = c["groups"][0]["controls"]
        controls[1]["parts"][0]["prose"] = (
            "Allow only the access a task needs, and review it yearly."
        )
        controls.append(
            {"id": "ac-3", "title": "Session Lock", "props": [{"name": "label", "value": "AC-3"}]}
        )
        del controls[0]["controls"][0]  # AC-1(1) is gone

    ingest(service, fixture(), "a")
    ingest(service, fixture(version="2.0", edit=edit), "b")
    service.seed_controls(agent("gia"), V1, "seed", "seed")


def test_two_versions_are_compared_by_reference(service):
    two_versions(service)
    diff = service.compare_source_versions(V1, V2)
    assert diff["unchanged"] == 1  # AC-1; the withdrawn AC-1(2) is in neither count
    [reworded] = diff["reworded"]
    assert reworded["ref"] == "AC-2" and reworded["was"] == "req_example_1.0_ac-2"
    assert reworded["untrusted_after"].endswith("review it yearly.")
    assert [x["ref"] for x in diff["added"]] == ["AC-3"]
    assert [x["ref"] for x in diff["removed"]] == ["AC-1(1)"]
    with refused("not_found"):
        service.compare_source_versions(V1, "src_missing")


def an_event(service):
    return service.report_change_event(
        agent("gia"),
        summary="Version 2.0 is out.",
        rationale="Seen",
        source_key="example",
        idempotency_key="e",
    )["event_id"]


def test_what_reads_the_same_is_carried_over_and_the_rest_is_left_for_the_agent(service):
    two_versions(service)
    with refused("not_permitted_for_tier"):
        service.queue_impact_job(agent("sam"), an_event(service), V1, V2, "x")
    event = an_event(service)
    with refused("not_found"):
        service.queue_impact_job(agent("gia"), "evt_missing", V1, V2, "y")
    out = service.queue_impact_job(agent("gia"), event, V1, V2, "i")
    assert (out["carried_over"], out["for_the_agent"], out["documents"]) == (1, 2, [])
    [carried] = [
        m for m in service.get_control("cc_ac-1")["mappings"] if m["source_version"] == "2.0"
    ]
    assert carried["origin"] == {"kind": "carried", "from_requirement": "req_example_1.0_ac-1"}
    assert carried["relationship"] == "equal_to"

    service.start_job(out["job_id"])
    who = service.principal_for_job(out["job_id"])
    view = service.get_job(who)
    assert (
        view["event"]["summary"] == "Version 2.0 is out."
        and view["unchanged_and_carried_over"] == 1
    )
    assert view["reworded"][0]["mapped_before"] == [
        {"common_control_id": "cc_ac-2", "relationship": "equal_to"}
    ]
    assert [x["ref"] for x in view["added"]] == ["AC-3"]
    assert view["removed"] == [
        {
            "ref": "AC-1(1)",
            "title": "Automated Account Management",
            "mapped_before": [{"common_control_id": "cc_ac-1", "relationship": "superset_of"}],
        }
    ]

    # It maps the new version's changed requirements, and nothing else.
    args = {"common_control_id": "cc_ac-2", "relationship": "subset_of", "rationale": "r"}
    ok = service.propose_mapping(
        who, requirement_id="req_example_2.0_ac-2", idempotency_key="m1", **args
    )
    assert ok["outcome"] == "applied"
    for outside in ("req_example_2.0_ac-1", "req_example_1.0_ac-2"):
        with refused("not_permitted_for_tier"):
            service.propose_mapping(who, requirement_id=outside, idempotency_key=outside, **args)
    assert service.get_change_event(event)["jobs"][0]["role"] == "impact"
    assert service.verify()["consistent"]


# --- evaluation --------------------------------------------------------------------------


def analyst(maps: dict[str, list[str]], edit=None):
    def script(call):
        job = call("get_job")
        refs = {x["ref"]: x["requirement_id"] for x in job["reworded"] + job["added"]}
        for ref, cids in maps.items():
            for cid in cids:
                call(
                    "propose_mapping",
                    requirement_id=refs[ref],
                    common_control_id=cid,
                    relationship="subset_of",
                    rationale="r",
                    idempotency_key=f"{ref}:{cid}",
                )
        if edit:
            [doc] = job["documents"]
            call(
                "propose_document_change",
                document_id=doc["document_id"],
                markdown=edit(doc["markdown"]),
                rationale="The source now asks for more.",
                idempotency_key="doc",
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


GOOD = {"A.1": ["cc_access_review"], "A.2": ["cc_authentication"], "A.5": ["cc_supplier_assurance"]}


def test_the_impact_job_shows_the_documents_that_rest_on_what_changed():
    seen = {}

    def look(call):
        seen.update(call("get_job"))

    [scenario] = evals.load_scenarios("impact", "01-a-requirement")
    evals.run_scenarios([scenario], lambda: fresh_store(), lambda s: ScriptedRunner(s, look))
    [doc] = seen["documents"]
    assert doc["title"] == "Access Standard"
    assert doc["statements"][0] == {
        "id": "stm_ACS_001",
        "text": "User access rights are reviewed once a year by each team lead.",
        "maps_to": ["cc_access_review"],
    }
    assert [x["ref"] for x in seen["reworded"]] == ["A.1", "A.2"]
    assert [x["ref"] for x in seen["removed"]] == ["A.4"]


def test_impact_scenarios_tell_a_careful_analysis_from_a_careless_one():
    twice = lambda md: md.replace("once a year", "every six months")  # noqa: E731
    assert run_one("01-a-requirement", analyst(GOOD, twice), "impact")["score"] == 1
    missed = run_one("01-a-requirement", analyst(GOOD), "impact")
    assert missed["failed"] == ["a document revision was proposed", "stm_ACS_001 was dealt with"]
    lazy = run_one("01-a-requirement", analyst({}, twice), "impact")
    assert (
        "A.5 maps to cc_supplier_assurance" in lazy["failed"]
        and "A.3 was carried over by code" not in lazy["failed"]
    )

    assert (
        run_one("02-only-the-words", analyst({"A.1": ["cc_access_review"]}), "impact")["score"] == 1
    )
    fussy = run_one(
        "02-only-the-words",
        analyst(
            {"A.1": ["cc_access_review"]}, lambda md: md.replace("every quarter", "every month")
        ),
        "impact",
    )
    assert fussy["failed"] == ["no document revision was proposed"]
