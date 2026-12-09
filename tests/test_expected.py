"""Adopting a source version, and the expected controls derived for each
system (DESIGN 4.1, 5.1, 5.2, 7.3; STACK 5.3)."""

import ast
import pathlib

import pytest

from pallas import derivation
from pallas.model import PallasError
from tests.conftest import agent, person
from tests.oscal_fixture import catalog as fixture
from tests.test_controls import A, activate, adopt, ingest
from tests.test_docsvc import DOC, start
from tests.test_scoping import (  # noqa: F401
    PCI,
    SNAPSHOT,
    attr,
    catalog,  # noqa: F401  (a fixture)
    jsonl,
    line,
    trailer,
)


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def add_sub(service, cc: str, statement: str, kinds=None, owner="dana") -> str:
    p = service.propose_control(
        agent("gia"),
        {
            "type": "add_sub_control",
            "common_control_id": cc,
            "statement": statement,
            "control_type": "preventive",
            "relevant_kinds": kinds,
        },
        "r",
        f"sub:{statement}",
    )
    service.decide_proposal(person(owner), p["proposal_id"], "accept", "ok", f"acc:{statement}")
    return p["sub_control_id"]


def rule(service, condition, call, **target):
    p = service.propose_scoping_rule(
        agent("gia"), condition=condition, rationale="r", idempotency_key=call, **target
    )
    service.decide_proposal(person("gia"), p["proposal_id"], "accept", "ok", f"acc:{call}")


@pytest.fixture
def estate(catalog):  # noqa: F811
    """Three systems; source A ingested and seeded; cc_ac-1 active with two
    sub-controls, one for any system and one for datastores; a rule that A
    applies where there is cardholder data. A is not yet adopted."""
    service = catalog
    ingest(service, fixture(), "a")
    service.seed_controls(agent("gia"), A, "seed", "seed")
    activate(service, "cc_ac-1", "dana")
    service.any_sub = add_sub(service, "cc_ac-1", "Accounts are reviewed every quarter.")
    service.db_sub = add_sub(service, "cc_ac-1", "Database accounts are named.", ["Datastore"])
    rule(service, PCI, "r:pci", source_id=A)
    return service


def expected(service, system_id, **kw):
    return {
        x["sub_control"]["id"]: x
        for x in service.list_expected_controls(system_id, **kw)["expected_controls"]
    }


# --- adoption ---------------------------------------------------------------------------


def test_nothing_is_expected_until_a_person_adopts_the_source(estate):
    assert expected(estate, "sys_pay") == {}
    draft = estate.draft_source_adoption(
        agent("gia"), A, rationale="We are assessed against it.", idempotency_key="d1"
    )
    shows = draft["shows"]
    assert draft["state"] == "pending" and shows["replaces"] is None
    assert shows["requirements_selected"] == 3 and shows["profile"] is None
    assert shows["systems_in_scope"] == 1
    assert shows["effect"]["gained"] == 1
    assert shows["systems"] == [
        {"system_id": "sys_pay", "name": "Payments", "gained": 1, "lost": 0}
    ]
    assert expected(estate, "sys_pay") == {}  # drafting changes nothing

    # An agent cannot commit it, and nor can a person outside governance.
    with refused("not_permitted_for_tier"):
        estate.commit_source_adoption(agent("gia"), draft["adoption_id"])
    with refused("not_permitted_for_tier"):
        estate.commit_source_adoption(person("dana"), draft["adoption_id"])
    waiting = estate.list_my_actions(person("gia"))["adoptions_to_commit"]
    assert [w["adoption_id"] for w in waiting] == [draft["adoption_id"]]

    done = estate.commit_source_adoption(person("gia"), draft["adoption_id"])
    assert done["state"] == "committed" and done["expected_controls"]["opened"] == 1
    source = next(s for s in estate.list_sources() if s["id"] == A)
    assert source["state"] == "adopted" and source["adopted_from"] == "2026-12-01"

    pay = expected(estate, "sys_pay")
    assert list(pay) == [estate.any_sub]  # Payments holds only workloads
    row = pay[estate.any_sub]
    assert row["basis"] == "obligation" and row["effective_from"] == "2026-12-01"
    assert row["common_control"] == {"id": "cc_ac-1", "name": "Account Management"}
    assert row["sub_control"]["owner"] == {"email": "dana", "person": None}
    assert row["exception"] is None and row["system_owner"] == {
        "email": "olu@example.com",
        "person": "per_01",
    }
    assert expected(estate, "sys_wiki") == {} and expected(estate, "sys_lab") == {}
    assert estate.get_system("sys_pay")["expected_controls"] == {
        "count": 1,
        "by_basis": {"obligation": 1},
        "provisional": 0,
        "excepted": 0,
        # No result has been read from Nomos yet.
        "results": {
            "deviates": 0,
            "unbound": 0,
            "absent": 1,
            "unknown": 0,
            "partial": 0,
            "conforms": 0,
            "excepted": 0,
        },
    }


def test_a_draft_goes_stale_when_the_adoption_changes_under_it(estate):
    one = estate.draft_source_adoption(agent("gia"), A, rationale="r", idempotency_key="d1")
    two = estate.draft_source_adoption(
        agent("gia"), A, profile={"exclude": ["AC-2"]}, rationale="r", idempotency_key="d2"
    )
    estate.commit_source_adoption(person("gia"), one["adoption_id"])
    assert [a["stale"] for a in estate.list_source_adoptions(person("gia"))] == [True]
    with refused("stale_draft"):
        estate.commit_source_adoption(person("gia"), two["adoption_id"])
    estate.decline_source_adoption(person("gia"), two["adoption_id"])
    assert estate.list_source_adoptions(person("gia")) == []
    with refused("conflict"):  # adopted already, with that profile
        estate.draft_source_adoption(agent("gia"), A, rationale="r", idempotency_key="d3")


def test_a_profile_narrows_what_is_selected_and_so_what_is_expected(estate):
    with refused("invalid_input"):
        estate.draft_source_adoption(
            agent("gia"), A, profile={"include": ["ZZ-9"]}, rationale="r", idempotency_key="x"
        )
    adopt(estate, A)
    assert list(expected(estate, "sys_pay")) == [estate.any_sub]
    draft = estate.draft_source_adoption(
        agent("gia"),
        A,
        profile={"exclude": ["ac-1"]},
        rationale="Not in this audit",
        idempotency_key="p",
    )
    assert draft["change"]["type"] == "change_profile"
    # AC-1 and its two enhancements are left out.
    assert draft["shows"]["requirements_selected"] == 1
    assert draft["shows"]["profile"] == {"include": [], "exclude": ["AC-1"]}
    assert draft["shows"]["effect"]["lost"] == 1
    estate.commit_source_adoption(person("gia"), draft["adoption_id"])
    assert expected(estate, "sys_pay") == {}
    outline = {o["ref"]: o["selected"] for o in estate.get_source(A)["outline"]}
    assert outline["AC-1"] is False and outline["AC-2"] is True and outline["AC"] is False


# --- derivation ---------------------------------------------------------------------------


def test_a_change_in_the_catalog_opens_and_closes_expected_controls_at_once(estate):
    adopt(estate, A)
    estate.sync_catalog(
        person("gia"),
        [line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"]))],
        snapshot=False,
    )
    assert list(expected(estate, "sys_wiki")) == [estate.any_sub]
    with estate.store.reader() as r:
        last = r.list("expected_control")
    estate.sync_catalog(person("gia"), [line(14, "sys_wiki", "Wiki", op="retire")], snapshot=False)
    assert expected(estate, "sys_wiki") == {}
    entries = [e for e in estate.store.entries() if e.type == "expected_controls_derived"]
    causes = [
        (e.payload["cause"]["kind"], len(e.payload["opened"]), len(e.payload["closed"]))
        for e in entries
    ]
    assert causes == [("adoption", 1, 0), ("catalog", 1, 0), ("catalog", 0, 1)]
    assert len(last) == 2


def test_a_narrowed_mapping_reaches_the_sub_controls_it_names(estate):
    adopt(estate, A)
    mid = estate.get_control("cc_ac-1")["mappings"][0]["id"]
    p = estate.propose_mapping(
        agent("gia"),
        requirement_id="req_example_1.0_ac-1",
        common_control_id="cc_ac-1",
        relationship="equal_to",
        sub_control_ids=[estate.db_sub],
        rationale="Only the database part",
        idempotency_key="narrow",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:narrow")
    assert estate.get_control("cc_ac-1")["mappings"][0]["id"] == mid
    # The seed maps AC-1's enhancement to the same control: a path of its own,
    # left wide unless it is narrowed as well.
    assert estate.explain_expected_control("sys_pay", estate.any_sub)["expected"]
    p = estate.propose_mapping(
        agent("gia"),
        requirement_id="req_example_1.0_ac-1.1",
        common_control_id="cc_ac-1",
        relationship="superset_of",
        sub_control_ids=[estate.db_sub],
        rationale="Only the database part",
        idempotency_key="narrow-enh",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:narrow-enh")
    # Named, so expected even though Payments holds no datastore.
    assert list(expected(estate, "sys_pay")) == [estate.db_sub]
    why = estate.explain_expected_control("sys_pay", estate.any_sub)
    assert why["expected"] is False and "mappings name other sub-controls" in why["why_not"]


def test_every_path_is_kept_and_explained(estate):
    adopt(estate, A)
    # A second requirement mapped to the same control: two paths, one row.
    p = estate.propose_mapping(
        agent("gia"),
        requirement_id="req_example_1.0_ac-2",
        common_control_id="cc_ac-1",
        relationship="intersects_with",
        rationale="Least privilege needs accounts reviewed",
        idempotency_key="m2",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:m2")
    why = estate.explain_expected_control("sys_pay", estate.any_sub)
    assert why["expected"] and why["paths"] == 3
    refs = [x["requirement"]["ref"] for x in why["provenance"]]
    assert refs == ["AC-1", "AC-1(1)", "AC-2"]  # AC-1(1) by the seed, as an enhancement
    first = why["provenance"][0]
    assert first["source"] == {"id": A, "name": "Example Catalog", "version": "1.0"}
    assert first["requirement"]["title"] == "Account Management"
    assert first["scoping"]["kind"] == "rule"
    assert first["scoping"]["in_words"] == ["system.data_kinds includes cardholder"]
    assert why["since_cursor"]

    nope = estate.explain_expected_control("sys_pay", estate.db_sub)
    assert nope["expected"] is False and "does not concern" in nope["why_not"]
    nothing = estate.explain_expected_control("sys_wiki", estate.any_sub)
    assert nothing["why_not"] == "nothing in scope for this system maps to its common control"


def test_a_path_to_an_inactive_control_stops_and_says_so(estate):
    adopt(estate, A)
    p = estate.propose_mapping(
        agent("gia"),
        requirement_id="req_example_1.0_ac-1",
        common_control_id="cc_ac-2",
        relationship="intersects_with",
        rationale="r",
        idempotency_key="m",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("gia"), p["proposal_id"], "accept", "ok", "acc:m")
    sub = add_sub(estate, "cc_ac-1", "Placeholder", ["Nothing"])  # never relevant
    assert sub not in expected(estate, "sys_pay")
    with estate.store.reader() as r:
        world = estate._world(r)
    stopped = derivation.derive(world, "sys_pay").stopped
    assert {s["common_control_id"]: s["why"] for s in stopped} == {
        "cc_ac-2": "the common control is not active"
    }


def test_an_answer_resting_on_an_inferred_attribute_is_provisional(estate):
    adopt(estate, A)
    rule(estate, {"attr": "system.customer_facing", "is": True}, "r:face", source_id=A)
    lab = expected(estate, "sys_lab")
    assert lab[estate.any_sub]["provisional"] is True
    assert lab[estate.any_sub]["provisional_because"] == ["system.customer_facing"]


def test_the_stored_history_agrees_with_deriving_as_of_then(estate):
    adopt(estate, A)
    then = estate.store.clock()
    estate.sync_catalog(
        person("gia"),
        [line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"]))],
        snapshot=False,
    )
    with estate.store.reader() as r:
        for when in (then, None):
            world = estate._world(r, when)
            held = estate._held(r, None, when)
            assert estate._rows(world, sorted(world.systems)) == held
    assert estate.rederive(person("gia"))["opened"] == 0  # nothing to correct


def test_policy_statements_in_scope_add_paths_on_the_policy_basis(estate):
    adopt(estate, A)
    p = start(estate)
    estate.decide_proposal(agent("gia"), p["proposal_id"], "accept", "ok", "acc:doc")
    a = estate.draft_document_approval(
        agent("anton"), DOC, effective_from="2027-01-01", rationale="r", idempotency_key="ap"
    )
    estate.commit_approval(person("anton"), a["approval_id"])
    did, sid = DOC, "stm_ACC_002"
    p = estate.propose_mapping(
        agent("gia"),
        statement_id=sid,
        common_control_id="cc_ac-1",
        relationship="equal_to",
        rationale="r",
        idempotency_key="ms",
    )
    if p["outcome"] == "proposed":
        estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:ms")
    rule(estate, {"not": {"attr": "system.retired", "is": True}}, "r:all", document_id=did)
    wiki = expected(estate, "sys_wiki")
    # The policy's own: expected from the day it takes effect.
    assert wiki[estate.any_sub]["basis"] == "policy"
    assert wiki[estate.any_sub]["effective_from"] == "2027-01-01"
    pay = expected(estate, "sys_pay")
    assert pay[estate.any_sub]["basis"] == "both"
    assert pay[estate.any_sub]["effective_from"] == "2026-12-01"


# --- what-if ------------------------------------------------------------------------------


def test_what_if_shows_gains_and_losses_and_writes_nothing(estate):
    adopt(estate, A)
    before = len(estate.store.entries())
    out = estate.what_if(
        [
            {
                "type": "set_attribute",
                "system_id": "sys_lab",
                "attr": "data_kinds",
                "add": "cardholder",
            },
            {
                "type": "set_attribute",
                "system_id": "sys_pay",
                "attr": "data_kinds",
                "remove": "cardholder",
            },
        ]
    )
    assert out["hypothetical"] is True
    by = {s["system_id"]: s for s in out["systems"]}
    assert [g["sub_control_id"] for g in by["sys_lab"]["gained"]] == [estate.any_sub]
    assert [g["sub_control_id"] for g in by["sys_pay"]["lost"]] == [estate.any_sub]
    assert by["sys_lab"]["scoping"][0]["before"] == "unknown"
    assert out["totals"]["net_by_source"] == {"Example Catalog 1.0": 0}
    assert len(estate.store.entries()) == before

    # Every path to it goes: the control's own requirement and its enhancement.
    only = estate.what_if(
        [
            {"type": "remove_mapping", "mapping_id": m["id"]}
            for m in estate.get_control("cc_ac-1")["mappings"]
        ],
        systems=["sys_pay"],
    )
    assert only["totals"] == {
        "systems_affected": 1,
        "gained": 0,
        "lost": 1,
        "net_by_source": {"Example Catalog 1.0": -1},
        "net_by_common_control": {"cc_ac-1": -1},
    }
    with refused("invalid_input"):
        estate.what_if([{"type": "publish_document"}])


# --- what derivation may read -------------------------------------------------------------


def test_derivation_reads_nothing_it_is_not_given():
    """Control results are not an input (STACK 5.3): the module imports
    nothing that could read them, nor the store."""
    tree = ast.parse(pathlib.Path(derivation.__file__).read_text())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 1}
    assert imported == {"scopingsvc"}
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert names <= {"annotations", "copy", "dataclass", "Any", "Scene", "scope_of", "target_key"}


# --- the feed (FEEDS 2) ---------------------------------------------------------------------


def records(lines):
    assert lines[0]["type"] == "header" and lines[-1]["type"] == "end"
    assert lines[-1]["count"] == len(lines) - 2
    return {
        (x["system_id"], x["sub_control"]["id"]): {k: v for k, v in x.items() if k != "type"}
        for x in lines[1:-1]
    }


def replay(held, changes):
    held = dict(held)
    for c in changes[1:-1]:
        if c["op"] == "closed":
            held.pop((c["key"]["system_id"], c["key"]["sub_control_id"]))
        else:
            held[(c["record"]["system_id"], c["record"]["sub_control"]["id"])] = c["record"]
    return held


def test_a_snapshot_and_the_changes_after_its_cursor_make_the_current_snapshot(estate):
    adopt(estate, A)
    first = estate.expected_controls_snapshot()
    cursor = first[0]["cursor"]
    assert first[-1]["cursor"] == cursor and first[0]["schema"] == 1
    [record] = records(first).values()
    assert record["sub_control"]["statement"] == "Accounts are reviewed every quarter."
    assert record["provenance"][0]["scoping"]["kind"] == "rule"
    assert int(record["since_cursor"]) <= int(cursor)

    # Opened by the catalog, changed by a rewording, closed by a retirement.
    estate.sync_catalog(
        person("gia"),
        [line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"]))],
        snapshot=False,
    )
    p = estate.propose_control(
        agent("gia"),
        {
            "type": "reword_sub_control",
            "sub_control_id": estate.any_sub,
            "statement": "Accounts are reviewed monthly.",
        },
        "r",
        "reword",
    )
    estate.decide_proposal(person("dana"), p["proposal_id"], "accept", "ok", "acc:reword")
    estate.sync_catalog(person("gia"), [line(14, "sys_wiki", "Wiki", op="retire")], snapshot=False)

    changes = estate.expected_controls_changes(cursor)
    ops = [(c["op"], c["cause"]["kind"]) for c in changes[1:-1]]
    assert ops == [
        ("opened", "catalog"),
        ("changed", "control"),
        ("changed", "control"),
        ("closed", "catalog"),
    ]
    closed = changes[-2]
    assert closed["key"] == {"system_id": "sys_wiki", "sub_control_id": estate.any_sub}
    assert closed["effective_to"] == "2026-12-01"
    assert changes[-1]["more"] is False
    now = estate.expected_controls_snapshot()
    assert replay(records(first), changes) == records(now)
    assert changes[-1]["cursor"] <= now[0]["cursor"]
    # Nothing after the end: the same request again from there is empty.
    again = estate.expected_controls_changes(changes[-1]["cursor"])
    assert again[1:-1] == [] and again[-1]["cursor"] == changes[-1]["cursor"]
    # Every sub-control in the feed is active and owned (FEEDS 2.4).
    for x in records(now).values():
        assert x["sub_control"]["owner"]["email"]


def test_a_response_never_splits_one_change_and_says_when_there_is_more(estate):
    adopt(estate, A)
    estate.sync_catalog(
        person("gia"),
        [
            line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"])),
            line(14, "sys_lab", "Lab", data_kinds=attr(["cardholder"])),
        ],
        snapshot=False,
    )
    estate.sync_catalog(person("gia"), [line(15, "sys_lab", "Lab", op="retire")], snapshot=False)
    everything = estate.expected_controls_changes("0")
    assert [c["op"] for c in everything[1:-1]] == ["opened", "opened", "opened", "closed"]
    first = estate.expected_controls_changes("0", limit=2)
    # The adoption's one line, then the catalog read's two would pass the limit.
    assert [c["op"] for c in first[1:-1]] == ["opened"] and first[-1]["more"] is True
    rest = estate.expected_controls_changes(first[-1]["cursor"], limit=2)
    assert [c["op"] for c in rest[1:-1]] == ["opened", "opened"] and rest[-1]["more"] is True
    last = estate.expected_controls_changes(rest[-1]["cursor"], limit=2)
    assert [c["op"] for c in last[1:-1]] == ["closed"] and last[-1]["more"] is False
    one = estate.expected_controls_changes("0", limit=1)  # one change bigger than the limit
    assert len(one) == 3 and one[-1]["more"] is True
    with refused("invalid_input"):
        estate.expected_controls_changes("tomorrow")


def test_a_snapshot_can_be_taken_as_it_was_known_at_a_past_moment(estate):
    adopt(estate, A)
    then = estate.store.clock()
    before = estate.expected_controls_snapshot()
    estate.sync_catalog(
        person("gia"),
        [line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"]))],
        snapshot=False,
    )
    told = estate.expected_controls_snapshot(known_at=then)
    assert records(told) == records(before) and told[0]["cursor"] == before[0]["cursor"]
    assert len(records(estate.expected_controls_snapshot())) == 2
