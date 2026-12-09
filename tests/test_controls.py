"""Common controls, sub-controls, mappings, crosswalks and candidates
(DESIGN 4.2, 7.3)."""

import io

import openpyxl
import pytest

from pallas import crosswalks
from pallas.catalog import Licence
from pallas.crosswalks import Crosswalk, Link
from pallas.embedding import HashingEmbedder
from pallas.model import Op, PallasError, Principal
from tests.conftest import agent, person
from tests.oscal_fixture import catalog as fixture
from tests.oscal_fixture import other

A = "src_example_1.0"
B = "src_outcomes_3"
AC1, AC2 = "req_example_1.0_ac-1", "req_example_1.0_ac-2"


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


@pytest.fixture
def seeded(service):
    """Framework A ingested and seeded; framework B ingested beside it."""
    ingest(service, fixture(), "a")
    ingest(service, other(), "b", key="outcomes", name="Outcomes")
    service.seed_controls(agent("gia"), A, "Start from A", "seed")
    return service


def ingest(service, content, call, **kw):
    args = {
        "key": "example",
        "name": "Example Catalog",
        "publisher": "Example Org",
        "licence": Licence(name="Public domain"),
        "origin": "test",
        "rationale": "test",
        "idempotency_key": call,
    } | kw
    return service.import_oscal_catalog(agent("gia"), content, **args)


def activate(service, cc: str, owner: str) -> None:
    p = service.propose_control(
        agent("gia"),
        {"type": "activate", "common_control_id": cc, "owner": owner},
        "r",
        f"act:{cc}",
    )
    service.decide_proposal(agent("gia"), p["proposal_id"], "accept", "r", f"acc:{cc}")


def adopt(service, source_id: str, profile=None, call: str | None = None) -> dict:
    """Adopt a version as the governance function does: drafted, then
    committed by a person."""
    draft = service.draft_source_adoption(
        agent("gia"),
        source_id,
        profile=profile,
        rationale="adopt",
        idempotency_key=call or f"adopt:{source_id}:{profile}",
    )
    return service.commit_source_adoption(person("gia"), draft["adoption_id"])


# --- the seed --------------------------------------------------------------------


def test_the_seed_is_one_inactive_control_per_top_level_control(seeded):
    controls = seeded.list_controls()
    assert [(c["id"], c["active"], c["owner"]) for c in controls] == [
        ("cc_ac-1", False, None),
        ("cc_ac-2", False, None),
    ]
    cc = seeded.get_control("cc_ac-1")
    assert cc["name"] == "Account Management" and cc["family"] == "Access Control"
    assert cc["objective"].startswith("a. Require approval")
    # The control itself, and its enhancement as asking for more; the
    # withdrawn enhancement is left out.
    assert [(m["ref"], m["relationship"], m["origin"]["kind"]) for m in cc["mappings"]] == [
        ("AC-1", "equal_to", "seed"),
        ("AC-1(1)", "superset_of", "seed"),
    ]
    assert seeded.list_controls(active=True) == []


def test_seeding_again_maps_enhancements_a_seed_made_before_them(seeded):
    # A source seeded before enhancements were mapped: take their mappings away.
    with seeded.store.transaction() as tx:
        [(mid, _)] = [
            (i, m)
            for i, m in tx.list("mapping")
            if m["relationship"] == "superset_of" and m["origin"]["kind"] == "seed"
        ]
        tx.append("test", agent("gia"), "as before", ops=[Op(op="end", kind="mapping", id=mid)])
    again = seeded.seed_controls(agent("gia"), A, "Map the enhancements", "seed2")
    assert (again["common_controls_added"], again["enhancements_mapped"]) == (0, 1)
    assert len(seeded.get_control("cc_ac-1")["mappings"]) == 2
    # Nothing more the next time.
    assert seeded.seed_controls(agent("gia"), A, "again", "seed3")["ledger_ref"] == []


def test_an_enhancement_of_an_active_control_is_left_for_its_owner(seeded):
    with seeded.store.transaction() as tx:
        [(mid, _)] = [
            (i, m)
            for i, m in tx.list("mapping")
            if m["relationship"] == "superset_of" and m["origin"]["kind"] == "seed"
        ]
        cc = tx.get("common_control", "cc_ac-1")
        tx.append(
            "test",
            agent("gia"),
            "active, with its enhancement unmapped",
            ops=[
                Op(op="end", kind="mapping", id=mid),
                Op(op="put", kind="common_control", id="cc_ac-1", data=cc | {"active": True}),
            ],
        )
    again = seeded.seed_controls(agent("gia"), A, "Map the enhancements", "seed2")
    assert (again["enhancements_mapped"], again["enhancements_left_for_owner"]) == (0, 1)
    assert len(seeded.get_control("cc_ac-1")["mappings"]) == 1


def test_seeding_again_adds_nothing_and_is_for_governance(seeded):
    again = seeded.seed_controls(agent("gia"), A, "again", "seed2")
    assert again["common_controls_added"] == 0 and again["ledger_ref"] == []
    with refused("not_permitted_for_tier"):
        seeded.seed_controls(agent("sam"), A, "r", "seed3")
    with refused("not_found"):
        seeded.seed_controls(agent("gia"), "src_missing", "r", "seed4")


# --- changes to controls are proposals ---------------------------------------------


def test_a_change_to_a_control_waits_for_a_person(seeded):
    change = {"type": "activate", "common_control_id": "cc_ac-1", "owner": "dana"}
    result = seeded.propose_control(agent("mapper"), change, "PCI maps here", "p1", 0.8)
    assert result["outcome"] == "proposed" and result["decided_by"] == "role:governance"
    assert not seeded.get_control("cc_ac-1")["active"]

    [waiting] = seeded.list_proposals(agent("gia"))
    assert waiting["id"] == result["proposal_id"] and waiting["confidence"] == 0.8
    assert seeded.list_proposals(agent("dana")) == []

    with refused("not_permitted_for_tier"):
        seeded.decide_proposal(agent("dana"), result["proposal_id"], "accept", "r", "d0")
    seeded.decide_proposal(agent("gia"), result["proposal_id"], "accept", "Agreed", "d1")
    cc = seeded.get_control("cc_ac-1")
    assert cc["active"] and cc["owner"] == "dana"
    assert seeded.get_proposal(result["proposal_id"])["state"] == "accepted"
    with refused("conflict"):
        seeded.decide_proposal(agent("gia"), result["proposal_id"], "reject", "r", "d2")


def test_once_a_control_has_an_owner_its_changes_go_to_the_owner(seeded):
    activate(seeded, "cc_ac-1", "dana")
    p = seeded.propose_control(
        agent("gia"),
        {"type": "reword_common_control", "common_control_id": "cc_ac-1", "name": "Accounts"},
        "Shorter",
        "p1",
    )
    assert p["decided_by"] == "dana"
    with refused("not_permitted_for_tier"):
        seeded.decide_proposal(agent("gia"), p["proposal_id"], "accept", "r", "d1")
    seeded.decide_proposal(agent("dana"), p["proposal_id"], "accept", "Fine", "d2")
    assert seeded.get_control("cc_ac-1")["name"] == "Accounts"


def test_a_platform_agent_cannot_decide_and_a_rejection_changes_nothing(seeded):
    p = seeded.propose_control(
        agent("gia"),
        {"type": "activate", "common_control_id": "cc_ac-2", "owner": "omar"},
        "r",
        "p1",
    )
    job = Principal(id="gia", job_id="job_1")
    with refused("not_permitted_for_tier"):
        seeded.decide_proposal(job, p["proposal_id"], "accept", "r", "d1")
    seeded.decide_proposal(agent("gia"), p["proposal_id"], "reject", "Not yet", "d2")
    assert not seeded.get_control("cc_ac-2")["active"]
    assert seeded.list_proposals(agent("gia")) == []


def test_activating_needs_an_owner_and_new_controls_start_inactive(seeded):
    with refused("invalid_input"):
        seeded.propose_control(
            agent("gia"), {"type": "activate", "common_control_id": "cc_ac-2"}, "r", "p1"
        )
    p = seeded.propose_control(
        agent("gia"),
        {
            "type": "add_common_control",
            "name": "Data at rest",
            "objective": "Stored data is protected.",
        },
        "Not in the seed",
        "p2",
    )
    assert p["common_control_id"] == "cc_data_at_rest"
    with refused("not_found"):
        seeded.get_control("cc_data_at_rest")
    seeded.decide_proposal(agent("gia"), p["proposal_id"], "accept", "r", "d1")
    assert not seeded.get_control("cc_data_at_rest")["active"]
    with refused("invalid_input"):
        seeded.propose_control(agent("gia"), {"type": "abolish"}, "r", "p3")


def test_sub_controls_are_added_reworded_split_and_retired(seeded):
    activate(seeded, "cc_ac-1", "dana")

    def decided(change, key):
        p = seeded.propose_control(agent("mapper"), change, "r", f"p:{key}")
        seeded.decide_proposal(agent("dana"), p["proposal_id"], "accept", "r", f"d:{key}")
        return p

    with refused("invalid_input"):
        seeded.propose_control(
            agent("mapper"),
            {
                "type": "add_sub_control",
                "common_control_id": "cc_ac-1",
                "statement": "x",
                "control_type": "x",
            },
            "r",
            "bad",
        )
    sub = decided(
        {
            "type": "add_sub_control",
            "common_control_id": "cc_ac-1",
            "statement": "New accounts are approved and reviewed.",
            "control_type": "preventive",
            "relevant_kinds": ["Account"],
        },
        "add",
    )["sub_control_id"]
    got = seeded.get_control(sub)
    assert got["common_control"]["name"] == "Account Management" and got["type"] == "preventive"

    decided(
        {
            "type": "reword_sub_control",
            "sub_control_id": sub,
            "statement": "Accounts are approved.",
        },
        "rw",
    )
    assert seeded.get_control(sub)["statement"] == "Accounts are approved."
    assert seeded.get_control(sub)["relevant_kinds"] == ["Account"]

    parts = decided(
        {
            "type": "split_sub_control",
            "sub_control_id": sub,
            "into": [
                {"statement": "New accounts are approved.", "control_type": "preventive"},
                {"statement": "Accounts are reviewed quarterly.", "control_type": "detective"},
            ],
        },
        "split",
    )["into"]
    with refused("not_found"):
        seeded.get_control(sub)
    assert [s["type"] for s in seeded.get_control("cc_ac-1")["sub_controls"]] == [
        seeded.get_control(p)["type"] for p in sorted(parts)
    ]
    assert seeded.get_control(parts[0])["split_from"] == sub

    decided({"type": "retire_sub_control", "sub_control_id": parts[0]}, "ret")
    assert [s["id"] for s in seeded.get_control("cc_ac-1")["sub_controls"]] == [parts[1]]
    assert seeded.verify()["consistent"]


# --- mappings: by effect -----------------------------------------------------------

B1 = "req_outcomes_3_id.am-01"
B2 = "req_outcomes_3_id.am-02"
B3 = "req_outcomes_3_id.am-03"


def map_(service, who=None, key="m1", **kw):
    args = {
        "requirement_id": B1,
        "common_control_id": "cc_ac-1",
        "relationship": "subset_of",
        "rationale": "Approval is part of account management.",
        "idempotency_key": key,
    } | kw
    return service.propose_mapping(who or agent("mapper"), **args)


def test_a_mapping_from_a_source_that_binds_nothing_applies_at_once(seeded):
    result = map_(seeded, confidence=0.7)
    assert result["outcome"] == "applied" and "not adopted" in result["reason"]
    # The control covers all the requirement asks, so nothing is left over.
    assert "remainder" not in result and not result["replaces_existing"]
    wider = map_(seeded, key="m1b", requirement_id=B2, relationship="superset_of")
    assert "remainder" in wider
    mapping = next(m for m in seeded.get_control("cc_ac-1")["mappings"] if m["ref"] == "ID.AM-01")
    assert (mapping["relationship"], mapping["origin"]) == ("subset_of", {"kind": "agent"})
    assert map_(seeded, person("gia"), key="m2", relationship="equal_to")["replaces_existing"]


def test_a_mapping_from_an_adopted_source_waits_for_the_controls_owner(seeded):
    activate(seeded, "cc_ac-1", "dana")
    adopt(seeded, B)
    result = map_(seeded)
    assert result["outcome"] == "proposed" and result["decided_by"] == "dana"
    assert [m["ref"] for m in seeded.get_control("cc_ac-1")["mappings"]] == ["AC-1", "AC-1(1)"]
    seeded.decide_proposal(agent("dana"), result["proposal_id"], "accept", "Yes", "d1")
    assert {m["ref"] for m in seeded.get_control("cc_ac-1")["mappings"]} == {
        "AC-1",
        "AC-1(1)",
        "ID.AM-01",
    }

    gone = seeded.propose_mapping(
        agent("mapper"),
        mapping_id_to_remove=result["mapping_id"],
        rationale="r",
        idempotency_key="m3",
    )
    assert gone["outcome"] == "proposed"
    seeded.decide_proposal(agent("dana"), gone["proposal_id"], "accept", "r", "d2")
    assert [m["ref"] for m in seeded.get_control("cc_ac-1")["mappings"]] == ["AC-1", "AC-1(1)"]


def test_what_a_mapping_must_say(seeded):
    with refused("invalid_input"):
        map_(seeded, relationship="sort_of")
    with refused("not_found"):
        map_(seeded, requirement_id="req_missing")
    with refused("not_found"):
        map_(seeded, common_control_id="cc_missing")
    with refused("invalid_input"):
        map_(seeded, sub_control_ids=["sc_elsewhere"])
    with refused("not_found"):
        seeded.propose_mapping(
            agent("m"), mapping_id_to_remove="map_none", rationale="r", idempotency_key="x"
        )
    first = map_(seeded)
    assert map_(seeded) == {k: v for k, v in first.items() if k != "ledger_ref"}


# --- published crosswalks ------------------------------------------------------------

XW = Crosswalk(
    name="Outcomes to Example",
    version="1",
    publisher="Example Org",
    links=[
        Link(from_ref="ID.AM-01", to_ref="AC-01", relationship="subset_of"),  # zero-padded
        Link(from_ref="ID.AM-01", to_ref="AC-1(1)"),  # an enhancement of the same control
        Link(from_ref="ID.AM-02", to_ref="AC-2"),
        Link(from_ref="ID.AM-03", to_ref="AC"),  # a whole family
        Link(from_ref="ID.AM-77", to_ref="AC-2"),
        Link(from_ref="ID.AM-02", to_ref="ZZ-9"),
    ],
)


def crosswalk(service, key="x1", **kw):
    args = {"from_source": B, "to_source": A, "rationale": "Published", "idempotency_key": key} | kw
    return service.import_crosswalk(agent("gia"), XW, **args)


def test_a_published_crosswalk_gives_links_and_the_mappings_that_follow(seeded):
    result = crosswalk(seeded, content=b"the file", origin="https://example.org/x")
    assert (result["links"], result["mappings_added"]) == (4, 2)
    assert result["links_without_a_common_control"] == 1
    assert (result["unresolved_from"], result["unresolved_to"]) == (["ID.AM-77"], ["ZZ-9"])
    assert seeded.store.get_material(result["material"]) == b"the file"

    by_ref = {m["ref"]: m for m in seeded.get_control("cc_ac-1")["mappings"]}
    m = by_ref["ID.AM-01"]
    # The publisher's own relationship, because one link lands on the seed itself.
    assert m["relationship"] == "subset_of" and m["origin"]["kind"] == "published"
    assert m["origin"]["name"] == "Outcomes to Example"
    [m2] = [m for m in seeded.get_control("cc_ac-2")["mappings"] if m["ref"] == "ID.AM-02"]
    assert m2["relationship"] == "intersects_with"  # the publisher said only "related"
    assert seeded.verify()["consistent"]


def test_importing_the_same_crosswalk_again_adds_nothing(seeded):
    crosswalk(seeded)
    again = crosswalk(seeded, key="x2")
    assert (again["mappings_added"], again["mappings_changed"], again["ledger_ref"]) == (0, 0, [])


def test_a_mapping_someone_decided_is_not_overwritten_by_a_crosswalk(seeded):
    map_(seeded, person("gia"), relationship="no_relationship")
    result = crosswalk(seeded)
    assert result["mappings_kept_as_decided"] == 1 and result["mappings_added"] == 1
    m = next(m for m in seeded.get_control("cc_ac-1")["mappings"] if m["ref"] == "ID.AM-01")
    assert m["relationship"] == "no_relationship"


def test_importing_a_crosswalk_is_for_governance_and_needs_both_sources(seeded):
    with refused("not_permitted_for_tier"):
        seeded.import_crosswalk(
            agent("sam"), XW, from_source=B, to_source=A, rationale="r", idempotency_key="x"
        )
    with refused("not_found"):
        crosswalk(seeded, to_source="src_missing")


def test_nists_workbook_of_references_is_read_for_one_target():
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append([None, "The Framework"])
    sheet.append(
        ["Function", "Category", "Subcategory", "Implementation Examples", "Informative References"]
    )
    sheet.append(["IDENTITY (ID): Things are known", None, None, None, "Other: X"])
    sheet.append([None, "Assets (ID.AM): Assets are managed", None, None, "SP 800-53 Rev 9: AC"])
    sheet.append(
        [
            None,
            None,
            "ID.AM-01: Accounts are approved",
            "Ex1: ...",
            "Other: Y\nSP 800-53 Rev 9: AC-01\nSP 800-53 Rev 8: AC-07\nSP 800-53 Rev 9: AC-01(01)",
        ]
    )
    raw = io.BytesIO()
    book.save(raw)
    found = crosswalks.from_nist_csf2_xlsx(raw.getvalue(), "SP 800-53 Rev 9")
    assert [(k.from_ref, k.to_ref, k.relationship) for k in found.links] == [
        ("ID.AM", "AC", None),
        ("ID.AM-01", "AC-01", None),
        ("ID.AM-01", "AC-01(01)", None),
    ]
    with refused("invalid_input"):
        crosswalks.from_nist_csf2_xlsx(raw.getvalue(), "ISO 9000")
    with refused("invalid_input"):
        crosswalks.from_nist_csf2_xlsx(b"not a workbook", "SP 800-53 Rev 9")


def test_references_match_with_or_without_zero_padding():
    assert crosswalks.norm_ref("AC-02(08)") == crosswalks.norm_ref("ac-2(8)") == "ac-2(8)"
    assert crosswalks.norm_ref("GV.OC-01") == "gv.oc-1"
    assert crosswalks.norm_ref("AC-10") == "ac-10" and crosswalks.norm_ref("A.5.20") == "a.5.20"


# --- candidates ------------------------------------------------------------------------


def test_candidates_come_from_words_and_meaning_and_say_where_from(seeded):
    found = seeded.find_mapping_candidates(B1)
    assert found["searched_on"] == "title and text" and found["model"] == "hashing-256"
    top = found["candidates"][0]
    assert (
        top["common_control_id"] == "cc_ac-1"
    )  # "accounts ... approved" against Account Management
    assert "words" in top["from"] and top["detail"]["words"] > 0
    assert found["already_mapped"] == []


def test_a_crosswalk_link_makes_a_candidate_even_without_shared_words(seeded):
    # B's third outcome shares no words with the control A's AC-2 was seeded as.
    seeded.import_crosswalk(
        agent("gia"),
        Crosswalk(
            name="X", version="1", publisher="P", links=[Link(from_ref="AC-2", to_ref="ID.AM-03")]
        ),
        from_source=A,
        to_source=B,
        rationale="r",
        idempotency_key="x",
    )
    found = seeded.find_mapping_candidates(B3)
    by_id = {c["common_control_id"]: c for c in found["candidates"]}
    assert "published" in by_id["cc_ac-2"]["from"]
    assert by_id["cc_ac-2"]["detail"]["published"] == {"crosswalk": "X", "via": "AC-2"}


def test_what_is_already_mapped_is_not_a_candidate(seeded):
    map_(seeded, relationship="no_relationship")
    found = seeded.find_mapping_candidates(B1)
    assert [m["common_control_id"] for m in found["already_mapped"]] == ["cc_ac-1"]
    assert "cc_ac-1" not in [c["common_control_id"] for c in found["candidates"]]
    with refused("not_found"):
        seeded.find_mapping_candidates("req_missing")


def test_the_index_follows_the_controls_and_embeds_only_what_changed(seeded):
    only = ("common_control",)
    assert seeded.refresh_index(only) == {
        "common_controls": 2,
        "written": 2,
        "model": "hashing-256",
    }
    assert seeded.refresh_index(only)["written"] == 0
    # Every kind that can be searched: 2 controls, no sub-controls, 10 requirements.
    everything = seeded.refresh_index()
    assert (everything["requirements"], everything["written"]) == (10, 10)
    p = seeded.propose_control(
        agent("gia"),
        {
            "type": "reword_common_control",
            "common_control_id": "cc_ac-2",
            "objective": "Visitors are escorted.",
        },
        "r",
        "p",
    )
    seeded.decide_proposal(agent("gia"), p["proposal_id"], "accept", "r", "d")
    assert seeded.refresh_index()["written"] == 1
    assert seeded.find_mapping_candidates(B3)["candidates"][0]["common_control_id"] == "cc_ac-2"


def test_the_stand_in_embedder_is_repeatable_and_sees_shared_words():
    e = HashingEmbedder()
    a, b, c = e.embed(["approve new accounts", "new accounts are approved", "escort all visitors"])

    def dot(x, y):
        return sum(i * j for i, j in zip(x, y, strict=True))

    assert e.embed(["approve new accounts"])[0] == a
    assert abs(dot(a, a) - 1) < 1e-9 and dot(a, b) > dot(a, c)
