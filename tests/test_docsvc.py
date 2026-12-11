"""Documents: proposing, approving, reviewing, indexing, acknowledging and
publishing (DESIGN 4.3, 6)."""

import subprocess
from datetime import timedelta

import pytest

from pallas.model import PallasError, Principal
from tests.conftest import agent, person

DOC = "doc_pol_access_policy"
V1 = """# Access Policy

Why this exists.

[S] Access to production requires multi-factor authentication.

- [S] Access is reviewed every quarter.
- [S] Shared accounts are not used.
"""
PEOPLE = [
    {
        "email": "omar@example.com",
        "name": "Omar",
        "unit": "Engineering",
        "manager": "mia@example.com",
    },
    {
        "email": "eve@example.com",
        "name": "Eve",
        "unit": "Engineering",
        "manager": "mia@example.com",
    },
    {"email": "mia@example.com", "name": "Mia", "unit": "Engineering"},
    {"email": "sal@example.com", "name": "Sal", "unit": "Sales", "manager": "gia"},
]


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def later(service, **delta):
    service.store.clock.now += timedelta(**delta)


def start(service, call="start", **over):
    new = {
        "kind": "policy",
        "key": "ACC",
        "title": "Access Policy",
        "owner": "olga",
        "approver": "anton",
    } | over
    return service.propose_document_change(
        agent("writer"), new=new, markdown=V1, rationale="We need one", idempotency_key=call
    )


def redraft(service, markdown=None, key="d", who="writer", **set_):
    p = service.propose_document_change(
        agent(who),
        document_id=DOC,
        markdown=markdown,
        set=set_ or None,
        rationale="r",
        idempotency_key=f"p:{key}",
    )
    service.decide_proposal(agent("olga"), p["proposal_id"], "accept", "ok", f"a:{key}")
    return p


def publish(service, key="pub", **kw):
    a = service.draft_document_approval(
        agent("anton"), DOC, rationale="Ready", idempotency_key=f"apr:{key}", **kw
    )
    return service.commit_approval(person("anton"), a["approval_id"])


@pytest.fixture
def drafted(service):
    """An access policy proposed and accepted as a draft; people loaded."""
    service.import_people(agent("gia"), PEOPLE, "From the directory", "people")
    p = start(service)
    service.decide_proposal(agent("gia"), p["proposal_id"], "accept", "Yes", "create")
    return service


@pytest.fixture
def published(drafted):
    publish(drafted)
    return drafted


def text_of(service, version=None):
    return service.get_document(DOC, version=version)["text"]


# --- starting and drafting ---------------------------------------------------------


def test_a_new_document_is_proposed_to_governance_and_starts_as_a_draft(service):
    p = start(service)
    assert (p["outcome"], p["decided_by"], p["document_id"]) == ("proposed", "role:governance", DOC)
    assert p["statements"] == 3 and p["against_published"]["added"] == 3
    with refused("not_found"):
        service.get_document(DOC)
    with refused("not_permitted_for_tier"):
        service.decide_proposal(agent("olga"), p["proposal_id"], "accept", "r", "x")
    service.decide_proposal(agent("gia"), p["proposal_id"], "accept", "Yes", "create")
    doc = service.get_document(DOC)
    assert (doc["state"], doc["version"], doc["text"], doc["has_draft"]) == ("draft", 0, None, True)


@pytest.mark.parametrize(
    "over, field",
    [
        ({"kind": "memo"}, "kind"),
        ({"key": "access"}, "key"),
        ({"approver": "olga"}, "approver"),
        ({"audience": {"teams": ["x"]}}, "audience"),
        ({"kind": "standard", "parent_id": "doc_missing"}, "parent_id"),
        ({"title": " "}, "title"),
    ],
)
def test_what_a_new_document_must_say(service, over, field):
    with pytest.raises(PallasError, check=lambda e: e.field == field):
        start(service, **over)


def test_a_draft_is_seen_only_by_those_with_a_role_in_it(drafted):
    assert "draft" not in drafted.get_document(DOC, agent("omar@example.com"))
    assert "draft" not in drafted.get_document(DOC)
    for who in ("olga", "anton", "gia"):
        draft = drafted.get_document(DOC, agent(who))["draft"]
        assert draft["markdown"] == V1 and len(draft["changes"]["added"]) == 3

    p = drafted.propose_document_change(
        agent("writer"),
        document_id=DOC,
        markdown=V1 + "\n[S] One more.\n",
        rationale="r",
        idempotency_key="p2",
    )
    assert p["decided_by"] == "olga" and p["statements"] == 4
    seen = drafted.get_proposal(p["proposal_id"], agent("omar@example.com"))
    assert seen["change"]["draft"]["markdown"] is None and seen["change"]["draft"]["text_withheld"]
    assert seen["summary"] == f"Change the draft of {DOC}"
    for who in ("writer", "olga", "gia"):
        assert (
            "One more"
            in drafted.get_proposal(p["proposal_id"], agent(who))["change"]["draft"]["markdown"]
        )


def test_a_draft_cannot_change_who_owns_or_approves(drafted):
    with refused("invalid_input"):
        drafted.propose_document_change(
            agent("writer"),
            document_id=DOC,
            set={"owner": "writer"},
            rationale="r",
            idempotency_key="x",
        )


# --- approving -------------------------------------------------------------------------


def test_approval_is_drafted_by_the_approvers_agent_and_committed_by_the_approver(drafted):
    with refused("not_permitted_for_tier"):
        drafted.draft_document_approval(agent("olga"), DOC, rationale="r", idempotency_key="x")
    a = drafted.draft_document_approval(
        agent("anton"), DOC, rationale="Ready", idempotency_key="a1"
    )
    assert a["shows"]["version"] == 1 and len(a["shows"]["changes"]["added"]) == 3
    assert a["shows"]["asks_audience_again"] and a["shows"]["people_asked"] == 4
    assert (
        drafted.list_my_actions(agent("anton"))["approvals_to_commit"][0]["approval_id"]
        == a["approval_id"]
    )

    with refused("not_permitted_for_tier"):  # an agent's token is not a person's sign-in
        drafted.commit_approval(agent("anton"), a["approval_id"])
    with refused("not_permitted_for_tier"):
        drafted.commit_approval(person("olga"), a["approval_id"])
    done = drafted.commit_approval(person("anton"), a["approval_id"])
    assert (done["state"], done["version"], done["statements"]["added"]) == ("published", 1, 3)
    with refused("conflict"):
        drafted.commit_approval(person("anton"), a["approval_id"])


def test_publishing_numbers_the_statements_and_sets_the_review_date(published):
    doc = published.get_document(DOC)
    assert (doc["state"], doc["version"], doc["has_draft"]) == ("published", 1, False)
    assert doc["next_review"] == "2027-12-01" and doc["published"]["approved_by"] == "anton"
    assert [s["written"] for s in doc["text"]["statements"]] == [
        "[S-ACC-001]",
        "[S-ACC-002]",
        "[S-ACC-003]",
    ]
    assert "- [S-ACC-002] Access is reviewed every quarter." in doc["text"]["markdown"]
    with published.store.reader() as r:
        assert r.get("statement", "stm_ACC_002")["text"] == "Access is reviewed every quarter."
    assert published.verify()["consistent"]


def test_an_approval_does_not_cover_a_draft_that_changed_after_it_was_drafted(drafted):
    a = drafted.draft_document_approval(agent("anton"), DOC, rationale="r", idempotency_key="a1")
    redraft(drafted, V1 + "\n[S] Slipped in afterwards.\n")
    with refused("stale_draft"):
        drafted.commit_approval(person("anton"), a["approval_id"])
    assert drafted.get_document(DOC)["version"] == 0


def test_a_later_version_keeps_identifiers_through_rewording_and_never_reuses_one(published):
    v1 = text_of(published)["markdown"]
    v2 = v1.replace("every quarter", "every month").replace(
        "- [S-ACC-003] Shared accounts are not used.\n", "- [S] Leavers lose access in a day.\n"
    )
    redraft(published, v2)
    diff = published.compare_document_versions(DOC, 1, "draft", agent("olga"))
    assert [c["id"] for c in diff["changed"]] == ["stm_ACC_002"]
    assert [r["id"] for r in diff["removed"]] == ["stm_ACC_003"]
    assert diff["asks_audience_again"] and diff["audience"] == 4
    with refused("not_found"):  # the draft is not for everyone
        published.compare_document_versions(DOC, 1, "draft", agent("sal@example.com"))

    publish(published, "v2")
    now = text_of(published)
    assert [s["id"] for s in now["statements"]] == ["stm_ACC_001", "stm_ACC_002", "stm_ACC_004"]
    assert now["statements"][1]["text"] == "Access is reviewed every month."
    assert [s["id"] for s in text_of(published, 1)["statements"]][-1] == "stm_ACC_003"
    with published.store.reader() as r:
        assert r.get("statement", "stm_ACC_003") is None
    with refused("invalid_input"):
        redraft(published, now["markdown"] + "\n[S-ACC-003] Back again.\n", "back")
    assert published.verify()["consistent"]


def test_a_version_can_be_published_now_and_take_effect_later(drafted):
    with refused("invalid_input"):
        publish(drafted, "past", effective_from="2020-01-01")
    publish(drafted, effective_from="2027-01-01")
    with drafted.store.reader() as r:
        assert r.get("statement", "stm_ACC_001") is None
        assert r.get("statement", "stm_ACC_001", as_of=drafted.store.clock.now + timedelta(days=60))
    assert drafted.get_document(DOC)["next_review"] == "2028-01-01"


def test_a_draft_can_change_the_audience_and_it_takes_effect_on_approval(published):
    redraft(published, audience={"units": ["Engineering"]}, review_interval_days=90)
    assert published.get_document(DOC)["audience"] == {"everyone": True}
    publish(published, "v2")
    doc = published.get_document(DOC)
    assert doc["audience"] == {"units": ["Engineering"]} and doc["review_interval_days"] == 90


def test_retiring_ends_the_statements(published):
    a = published.draft_document_approval(
        agent("anton"), DOC, retire=True, rationale="Replaced", idempotency_key="ret"
    )
    assert a["shows"] == {"retire": True, "statements_ending": 3}
    published.commit_approval(person("anton"), a["approval_id"])
    assert published.get_document(DOC)["state"] == "retired"
    with published.store.reader() as r:
        assert r.list("statement", as_of=published.store.clock.now + timedelta(days=1)) == []
    with refused("conflict"):
        redraft(published, V1, "after")


# --- acknowledgement ---------------------------------------------------------------------

OMAR, EVE, MIA, SAL = (p["email"] for p in PEOPLE)


def test_everyone_in_the_audience_is_asked_and_only_they_can_accept(published):
    mine = published.list_my_acknowledgements(agent(OMAR))
    [item] = mine["items"]
    assert (item["document_id"], item["version"], item["last_accepted_version"]) == (DOC, 1, None)
    assert len(item["changed_since_then"]["added"]) == 3
    assert published.list_my_actions(agent(OMAR))["documents_to_accept"][0]["document_id"] == DOC

    with refused("not_permitted_for_tier"):
        published.acknowledge(agent(OMAR), DOC)
    assert published.acknowledge(person(OMAR), DOC)["version"] == 1
    assert published.list_my_acknowledgements(agent(OMAR)) == {"items": [], "count": 0}
    assert published.acknowledge(person(OMAR), DOC)["ledger_ref"] == []  # once is enough


def test_a_version_that_changes_a_statement_asks_again_and_one_that_does_not_does_not(published):
    published.acknowledge(person(OMAR), DOC)
    v1 = text_of(published)["markdown"]

    redraft(published, v1.replace("Why this exists.", "Why this exists, at more length."), "words")
    publish(published, "v2")
    assert published.list_my_acknowledgements(agent(OMAR))["count"] == 0

    redraft(published, v1.replace("every quarter", "every month"), "meaning")
    publish(published, "v3")
    [item] = published.list_my_acknowledgements(agent(OMAR))["items"]
    assert item["last_accepted_version"] == 1 and item["version"] == 3
    assert [c["id"] for c in item["changed_since_then"]["changed"]] == ["stm_ACC_002"]


def test_status_counts_everyone_and_names_only_to_those_entitled(published):
    published.acknowledge(person(OMAR), DOC)
    status = published.get_acknowledgement_status(agent("olga"), DOC)
    assert (status["asked"], status["accepted"]) == (4, 1)
    assert status["by_unit"] == {
        "Engineering": {"asked": 3, "accepted": 1},
        "Sales": {"asked": 1, "accepted": 0},
    }
    assert status["not_yet_accepted"] == [EVE, MIA, SAL]
    # A manager sees their own people; anyone else sees the counts alone.
    assert published.get_acknowledgement_status(agent(MIA), DOC)["not_yet_accepted"] == [EVE]
    other = published.get_acknowledgement_status(agent(SAL), DOC)
    assert other["not_yet_accepted"] == [] and other["asked"] == 4


def test_joiners_are_asked_from_the_day_they_join_and_leavers_are_not_asked(published):
    later(published, days=30)
    people = [p for p in PEOPLE if p["email"] != SAL] + [
        {"email": "new@example.com", "unit": "Sales"}
    ]
    result = published.import_people(agent("gia"), people, "Sync", "people2")
    assert (result["changed"], result["left"]) == (1, 1)
    feed = {
        (x["person"]["email"]): x for x in published.acknowledgement_feed() if x["type"] == "record"
    }
    assert SAL not in feed
    assert feed["new@example.com"]["required_since"] == "2026-12-31"
    assert feed[OMAR]["required_since"] == "2026-12-01"


def test_the_acknowledgement_feed_is_framed_and_says_only_what_it_must(published):
    published.acknowledge(person(OMAR), DOC)
    lines = published.acknowledgement_feed()
    head, *records, end = lines
    assert (head["type"], head["feed"], head["schema"], head["kind"]) == (
        "header",
        "acknowledgements",
        1,
        "snapshot",
    )
    assert end == {"type": "end", "cursor": head["cursor"], "count": 4, "more": False}
    omar = next(x for x in records if x["person"]["email"] == OMAR)
    assert omar == {
        "type": "record",
        "person": {"email": OMAR, "person": None},
        "document_id": DOC,
        "required_version": 1,
        "required_since": "2026-12-01",
        "met": True,
        "met_since": "2026-12-01",
        "since_cursor": omar["since_cursor"],
    }
    assert {x["met"] for x in records if x is not omar} == {False}


def test_the_acknowledgement_feed_has_a_change_log(published):
    """Issue #53: every change to who must accept what, and whether they
    have, is a line after a cursor, with its cause; the snapshot at a cursor
    and the changes after it make the current snapshot."""
    first = published.acknowledgement_feed()
    cursor = first[0]["cursor"]
    published.acknowledge(person(OMAR), DOC)
    later(published, days=30)
    people = [p for p in PEOPLE if p["email"] != SAL] + [
        {"email": "new@example.com", "unit": "Sales"}
    ]
    published.import_people(agent("gia"), people, "Sync", "people2")
    changes = published.acknowledgements_changes(cursor)
    body = changes[1:-1]
    assert [(c["op"], c["cause"]["kind"]) for c in body] == [
        ("changed", "accepted"),
        ("opened", "audience"),
        ("closed", "audience"),
    ]
    assert body[0]["record"]["met"] is True
    assert body[2]["key"] == {"email": SAL, "document_id": DOC}
    held = {x["person"]["email"]: x for x in first[1:-1]}
    for c in body:
        if c["op"] == "closed":
            held.pop(c["key"]["email"])
        else:
            held[c["record"]["person"]["email"]] = c["record"]
    now = published.acknowledgement_feed()
    strip = lambda x: {k: v for k, v in x.items() if k not in ("type", "since_cursor")}  # noqa: E731
    assert {k: strip(v) for k, v in held.items()} == {
        x["person"]["email"]: strip(x) for x in now[1:-1]
    }
    # Asking again from the end gives nothing new: nothing is derived twice.
    again = published.acknowledgements_changes(changes[-1]["cursor"])
    assert again[1:-1] == []
    # Pages hold whole ledger entries and say when there is more.
    assert published.acknowledgements_changes("0", limit=1)[-1]["more"] is True


def test_loading_people_is_for_governance(service):
    with refused("not_permitted_for_tier"):
        service.import_people(agent("sam"), PEOPLE, "r", "k")


# --- review and the index ---------------------------------------------------------------


def test_a_review_falls_due_and_the_owner_records_its_outcome(published):
    assert published.list_my_actions(agent("olga"))["reviews_due"] == []
    later(published, days=366)
    [due] = published.list_my_actions(agent("olga"))["reviews_due"]
    assert due == {"document_id": DOC, "title": "Access Policy", "due": "2027-12-01"}
    with refused("not_permitted_for_tier"):
        published.record_review(agent("anton"), DOC, "no_change", "r", "x")
    with refused("invalid_input"):
        published.record_review(agent("olga"), DOC, "fine", "r", "x")
    kept = published.record_review(agent("olga"), DOC, "revision", "Needs work", "r1")
    assert kept["next_review"] == "2027-12-01"
    done = published.record_review(agent("olga"), DOC, "no_change", "Still right", "r2")
    assert done["next_review"] == "2028-12-01"
    assert published.list_my_actions(agent("olga"))["reviews_due"] == []


def test_a_procedure_kept_elsewhere_is_indexed_under_the_standard_it_implements(published):
    spec = {
        "kind": "procedure",
        "title": "Quarterly access review",
        "location": "https://docs.example.com/d/123",
        "owner": "mia@example.com",
    }
    with refused("invalid_input"):  # a policy is not a standard
        published.register_document(agent("mia@example.com"), spec | {"implements": DOC}, "r", "k0")
    orphan = published.register_document(agent("mia@example.com"), spec, "We have one", "k1")
    assert orphan["orphan"] and orphan["document_id"] == "doc_pro_quarterly_access_review"
    doc = published.get_document(orphan["document_id"])
    assert doc["state"] == "indexed" and doc["untrusted_location"].startswith("https://")
    assert "text" not in doc
    with refused("invalid_input"):
        published.propose_document_change(
            agent("w"),
            document_id=orphan["document_id"],
            markdown="x",
            rationale="r",
            idempotency_key="z",
        )
    kinds = {d["kind"] for d in published.list_documents()}
    assert kinds == {"policy", "procedure"}
    assert [d["id"] for d in published.list_documents(kind="policy")] == [DOC]


# --- publishing to Git --------------------------------------------------------------------


def test_each_approved_version_is_committed_to_git_once(published, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with refused("not_permitted_for_tier"):
        published.publish_to_git(agent("olga"), tmp_path)
    out = published.publish_to_git(agent("gia"), tmp_path)
    [one] = out["published"]
    assert one["path"] == "policies/ACC-access_policy.md"
    body = (tmp_path / one["path"]).read_text()
    assert "[S-ACC-001] Access to production" in body and "holds the master" in body
    log = subprocess.run(
        ["git", "-C", str(tmp_path), "log", "--format=%s%n%b"], capture_output=True, text=True
    ).stdout
    assert log.startswith("Access Policy: version 1") and f"Pallas: {DOC}@1" in log
    assert published.publish_to_git(agent("gia"), tmp_path)["count"] == 0

    # Someone edits the published copy; the next version overwrites it.
    (tmp_path / one["path"]).write_text("vandalised")
    redraft(published, text_of(published)["markdown"].replace("quarter", "month"))
    publish(published, "v2")
    assert published.publish_to_git(agent("gia"), tmp_path)["count"] == 1
    assert "every month" in (tmp_path / one["path"]).read_text()


def test_publishing_does_not_write_through_a_link_out_of_the_repository(published, tmp_path):
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    outside.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "policies").symlink_to(outside, target_is_directory=True)
    with refused("conflict"):
        published.publish_to_git(agent("gia"), repo)
    assert list(outside.iterdir()) == []
    with refused("invalid_input"):
        published.publish_to_git(agent("gia"), tmp_path / "nowhere")


def test_a_platform_agent_cannot_decide_a_draft_or_draft_an_approval(drafted):
    job_id = drafted.create_job(agent("gia"), "mapping", "Map.", {"item_ids": []}, "j")["job_id"]
    drafted.start_job(job_id)
    job = drafted.principal_for_job(job_id)
    with refused("not_permitted_for_tier"):  # not a mapping agent's business
        drafted.propose_document_change(
            job, document_id=DOC, markdown=V1, rationale="r", idempotency_key="p"
        )
    p = drafted.propose_document_change(
        agent("writer"), document_id=DOC, markdown=V1, rationale="r", idempotency_key="p2"
    )
    # Even a job that somehow carried the owner's or approver's name decides nothing.
    with refused("not_permitted_for_tier"):
        drafted.decide_proposal(
            Principal(id="olga", job_id=job_id), p["proposal_id"], "accept", "r", "d"
        )
    with refused("not_permitted_for_tier"):
        drafted.draft_document_approval(
            Principal(id="anton", job_id=job_id), DOC, rationale="r", idempotency_key="a"
        )


# --- statements map to controls ---------------------------------------------------------

S1, S2, S3 = "stm_ACC_001", "stm_ACC_002", "stm_ACC_003"


@pytest.fixture
def mapped(published):
    """The policy in force beside a seeded set of common controls."""
    from tests.oscal_fixture import catalog
    from tests.test_controls import ingest

    ingest(published, catalog(), "a")
    published.seed_controls(agent("gia"), "src_example_1.0", "Start from A", "seed")
    return published


def map_statement(service, sid=S1, cc="cc_ac-1", key="m", **kw):
    args = {
        "relationship": "subset_of",
        "rationale": "MFA is part of access.",
        "idempotency_key": key,
    }
    p = service.propose_mapping(
        agent("mapper"), statement_id=sid, common_control_id=cc, **(args | kw)
    )
    if p["outcome"] == "proposed":
        service.decide_proposal(agent("gia"), p["proposal_id"], "accept", "ok", f"d:{key}")
    return p


def test_a_mapping_from_a_statement_always_waits_for_a_person(mapped):
    p = mapped.propose_mapping(
        agent("mapper"),
        statement_id=S1,
        common_control_id="cc_ac-1",
        relationship="subset_of",
        rationale="r",
        idempotency_key="m",
    )
    assert p["outcome"] == "proposed" and "Access Policy is in force" in p["reason"]
    assert mapped.get_proposal(p["proposal_id"])["summary"] == f"Map {S1} to cc_ac-1 as subset of"
    assert len(mapped.get_control("cc_ac-1")["mappings"]) == 2  # AC-1 and its enhancement
    mapped.decide_proposal(agent("gia"), p["proposal_id"], "accept", "ok", "d")
    m = next(m for m in mapped.get_control("cc_ac-1")["mappings"] if "statement_id" in m)
    assert (m["ref"], m["source"], m["source_version"]) == ("[S-ACC-001]", "Access Policy", 1)


def test_what_a_statement_mapping_must_say(mapped):
    with refused("not_found"):
        map_statement(mapped, "stm_ACC_099")
    with refused("not_found"):
        map_statement(mapped, "stm_ZZZ_001")
    with refused("invalid_input"):  # not both at once
        mapped.propose_mapping(
            agent("m"),
            statement_id=S1,
            requirement_id="req_example_1.0_ac-1",
            common_control_id="cc_ac-1",
            relationship="equal_to",
            rationale="r",
            idempotency_key="x",
        )


def test_candidates_and_search_work_from_statements(mapped):
    found = mapped.find_mapping_candidates(S2)
    assert found["statement_id"] == S2 and found["searched_on"] == "text"
    assert found["candidates"] and found["already_mapped"] == []
    map_statement(mapped, S2, "cc_ac-2")
    assert [
        m["common_control_id"] for m in mapped.find_mapping_candidates(S2)["already_mapped"]
    ] == ["cc_ac-2"]
    hits = mapped.search("shared accounts", kinds=["statement"])["items"]
    assert hits[0]["id"] == S3 and hits[0]["written"] == "[S-ACC-003]"
    with refused("not_found"):
        mapped.find_mapping_candidates("stm_ACC_099")


def test_a_mapping_ends_with_its_statement(mapped):
    map_statement(mapped, S3, "cc_ac-2")
    text = text_of(mapped)["markdown"].replace("- [S-ACC-003] Shared accounts are not used.\n", "")
    redraft(mapped, text)
    publish(mapped, "v2")
    assert [m for m in mapped.get_control("cc_ac-2")["mappings"] if "statement_id" in m] == []
    assert mapped.verify()["consistent"]


# --- gaps ---------------------------------------------------------------------------------


def test_gaps_in_what_the_company_says_about_itself(mapped):
    gaps = mapped.list_gaps()
    assert [g["statement_id"] for g in gaps["statements_unmapped"]] == [S1, S2, S3]
    assert gaps["counts"]["requirements_unmapped"] == 0  # no source is adopted
    assert gaps["reviews_overdue"] == [] and gaps["systems_unscoped"] == []

    map_statement(mapped, S1)
    assert [g["statement_id"] for g in mapped.list_gaps()["statements_unmapped"]] == [S2, S3]

    # Reworded after it was mapped: the mapping was judged against other words.
    redraft(mapped, text_of(mapped)["markdown"].replace("multi-factor", "two-factor"))
    publish(mapped, "v2")
    [old] = mapped.list_gaps()["mappings_older_than_the_wording"]
    assert (old["statement_id"], old["mapped_at_version"], old["reworded_in_version"]) == (S1, 1, 2)
    map_statement(mapped, S1, key="again", relationship="equal_to")
    assert mapped.list_gaps()["mappings_older_than_the_wording"] == []

    later(mapped, days=400)
    [due] = mapped.list_gaps()["reviews_overdue"]
    assert due["document_id"] == DOC and due["owner"] == "olga"


def test_gaps_in_how_documents_hang_together(mapped):
    std = {"kind": "standard", "key": "CRY", "title": "Crypto Standard", "owner": "olga"}
    p = mapped.propose_document_change(
        agent("w"),
        new=std | {"approver": "anton"},
        markdown="[S] Keys are rotated yearly.\n",
        rationale="r",
        idempotency_key="s",
    )
    mapped.decide_proposal(agent("gia"), p["proposal_id"], "accept", "ok", "sd")
    sid = "doc_sta_crypto_standard"
    a = mapped.draft_document_approval(agent("anton"), sid, rationale="r", idempotency_key="sa")
    mapped.commit_approval(person("anton"), a["approval_id"])
    mapped.register_document(
        agent("mia"),
        {"kind": "guideline", "title": "Key tips", "location": "https://x/1", "owner": "mia"},
        "r",
        "g",
    )
    gaps = mapped.list_gaps()
    assert [g["document_id"] for g in gaps["standards_with_no_policy"]] == [sid]
    assert [g["document_id"] for g in gaps["standards_with_no_procedure"]] == [sid]
    assert [g["title"] for g in gaps["procedures_and_guidelines_with_no_standard"]] == ["Key tips"]

    mapped.register_document(
        agent("mia"),
        {
            "kind": "procedure",
            "title": "Rotate keys",
            "location": "https://x/2",
            "owner": "mia",
            "implements": sid,
        },
        "r",
        "p",
    )
    assert mapped.list_gaps()["standards_with_no_procedure"] == []
    only = mapped.list_gaps(document_id=sid)
    assert [g["statement_id"] for g in only["statements_unmapped"]] == ["stm_CRY_001"]
    with refused("not_found"):
        mapped.list_gaps(document_id="doc_missing")


def test_gaps_against_an_outside_source(mapped):
    from tests.oscal_fixture import other
    from tests.test_controls import adopt, ingest

    ingest(mapped, other(), "b", key="outcomes", name="Outcomes")
    b = "src_outcomes_3"
    assert mapped.list_gaps()["counts"]["requirements_unmapped"] == 0
    named = mapped.list_gaps(source_id=b)
    assert [g["ref"] for g in named["requirements_unmapped"]] == [
        "ID.AM-01",
        "ID.AM-02",
        "ID.AM-03",
    ]
    assert named["statements_unmapped"] == []  # narrowed to the source

    adopt(mapped, b)
    mapped.propose_mapping(
        agent("m"),
        requirement_id="req_outcomes_3_id.am-01",
        common_control_id="cc_ac-1",
        relationship="superset_of",
        rationale="r",
        idempotency_key="m1",
    )
    [p] = mapped.list_proposals(agent("gia"))
    mapped.decide_proposal(agent("gia"), p["id"], "accept", "ok", "d1")
    gaps = mapped.list_gaps()
    assert [g["ref"] for g in gaps["requirements_unmapped"]] == ["ID.AM-02", "ID.AM-03"]
    assert [g["ref"] for g in gaps["requirements_partly_mapped"]] == ["ID.AM-01"]
    # The source requires this control, and nothing the company has written answers it.
    assert [g["common_control_id"] for g in gaps["controls_required_with_no_standard"]] == [
        "cc_ac-1"
    ]
    map_statement(mapped, S1)
    assert mapped.list_gaps()["controls_required_with_no_standard"] == []

    act = mapped.propose_control(
        agent("gia"),
        {"type": "activate", "common_control_id": "cc_ac-1", "owner": "dana"},
        "r",
        "act",
    )
    mapped.decide_proposal(agent("gia"), act["proposal_id"], "accept", "ok", "actd")
    assert [
        g["common_control_id"] for g in mapped.list_gaps()["active_controls_with_no_sub_controls"]
    ] == ["cc_ac-1"]
    with refused("not_found"):
        mapped.list_gaps(source_id="src_missing")
