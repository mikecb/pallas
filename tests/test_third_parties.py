"""Third parties: suppliers held as legal entities, with the systems that
depend on each, and their feed (DESIGN 4.7; FEEDS 5)."""

import asyncio
import json

import pytest

from pallas.model import PallasError
from pallas.tools import build_server
from tests.conftest import agent, person
from tests.test_entities import BANK, group, make  # noqa: F401  (the fixture)
from tests.test_tools import tool

ACME = "ent_acme"
EVIDENCE = "Contract MSA-2024-17; the payments service calls api.acme.example."


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


@pytest.fixture
def register(group):  # noqa: F811
    make(
        group,
        "acme",
        "Acme Payments Ltd",
        call="new:acme",
        kind="third_party",
        set_facts={
            "jurisdictions": ["GB"],
            "data_kinds": ["personal", "cardholder"],
            "contract": "MSA-2024-17",
            "contract_start": "2024-03-01",
            "contract_end": "2027-02-28",
        },
    )
    return group


def depend(svc, system="sys_payments", entity=ACME, call="tp1", **kw):
    kw.setdefault("service", "card processing")
    return svc.propose_third_party_link(
        agent("sam"),
        system,
        entity,
        evidence=EVIDENCE,
        rationale="As the contract says.",
        idempotency_key=call,
        **kw,
    )


def accept(service, proposal, call):
    return service.decide_proposal(agent("gia"), proposal["proposal_id"], "accept", "Yes", call)


def lines(feed):
    return [x for x in feed if x["type"] in ("record", "change")]


# --- the register ------------------------------------------------------------------------


def test_a_third_party_is_a_legal_entity_of_its_own_kind(register):
    [acme] = register.list_entities(agent("gia"), "third_party")
    assert acme["id"] == ACME and acme["kind"] == "third_party" and not acme["ended"]
    assert acme["facts"]["data_kinds"]["value"] == ["cardholder", "personal"]
    assert acme["systems"] == []
    own = register.list_entities(agent("gia"), "own")
    assert {e["id"] for e in own} == {"ent_holdco", BANK}
    assert all(e["kind"] == "own" for e in own)  # recorded before kinds existed
    with refused("invalid_input"):
        register.list_entities(agent("gia"), "supplier")
    with refused("not_found"):  # only governance and audit read the register
        register.list_entities(agent("sam"), "third_party")


def test_what_a_third_party_refuses(register):
    def draft(**kw):
        kw.setdefault("rationale", "r")
        return register.draft_entity_change(agent("gia"), idempotency_key=str(kw), **kw)

    with refused("invalid_input"):  # a contract date is a date
        draft(entity_id=ACME, set_facts={"contract_end": "next year"})
    with refused("invalid_input"):
        draft(entity_id=ACME, set_facts={"contract_end": "2027-02-30"})
    with refused("invalid_input"):  # an entity keeps its kind
        draft(entity_id=ACME, kind="own", name="Acme")
    with refused("invalid_input"):  # only a third party's relationship ends
        draft(entity_id=BANK, ended=True)
    with refused("invalid_input"):  # it has not ended
        draft(entity_id=ACME, ended=False)
    with refused("invalid_input"):  # a parent is the same kind of entity
        draft(key="acme_de", name="Acme GmbH", kind="third_party", parent_id=BANK)
    with refused("invalid_input"):
        draft(key="x", name="X", kind="vendor")


def test_a_third_party_operates_nothing_and_our_own_entities_are_depended_on_by_nothing(register):
    with refused("invalid_input"):
        register.propose_entity_link(
            agent("sam"), "sys_payments", ACME, evidence="x", rationale="r", idempotency_key="e1"
        )
    with refused("invalid_input"):
        depend(register, entity=BANK)


def test_a_dependency_is_proposed_by_anyone_and_decided_by_governance(register):
    out = depend(register)
    assert out["outcome"] == "proposed" and out["decided_by"] == "role:governance"
    assert register.third_parties_of("sys_payments") == []  # nothing reads a proposal
    [acme] = register.list_entities(agent("gia"), "third_party")
    assert acme["proposed_systems"] == [
        {"system_id": "sys_payments", "proposal_id": out["proposal_id"], "end": False}
    ]
    [waiting] = register.list_my_actions(agent("gia"))["proposals_to_decide"]
    assert waiting["summary"] == "Record that sys_payments depends on ent_acme for card processing"
    shown = register.get_proposal(out["proposal_id"])
    with refused("not_permitted_for_tier"):
        register.decide_proposal(agent("sam"), out["proposal_id"], "accept", "Mine", "d0")
    seq = len(register.store.entries())
    accept(register, out, "d1")
    # It changes no expected control, so nothing is re-derived.
    assert not [e for e in register.store.entries()[seq:] if e.type == "rederived"]
    assert shown["summary"].startswith("Record that sys_payments depends")

    [tp] = register.third_parties_of("sys_payments")
    assert tp["id"] == ACME and tp["service"] == "card processing"
    assert tp["facts"]["jurisdictions"] == ["GB"]
    with refused("conflict"):  # already so
        depend(register, call="tp2")
    # A change of what it provides replaces the standing link once decided.
    accept(register, depend(register, call="tp3", service="card processing and payouts"), "d2")
    [tp] = register.third_parties_of("sys_payments")
    assert tp["service"] == "card processing and payouts"
    # And the dependency can end.
    accept(register, depend(register, call="tp4", end=True), "d3")
    assert register.third_parties_of("sys_payments") == []
    with refused("conflict"):
        depend(register, call="tp5", end=True)
    assert register.verify()["consistent"]


def test_a_change_of_facts_is_not_made_stale_by_a_new_dependency(register):
    d = register.draft_entity_change(
        agent("gia"),
        entity_id=ACME,
        set_facts={"contract_end": "2028-02-29"},
        rationale="Renewed.",
        idempotency_key="renew",
    )
    accept(register, depend(register), "d1")
    done = register.commit_entity_change(person("gia"), d["entity_change_id"])
    assert done["state"] == "committed"
    [acme] = register.list_entities(agent("gia"), "third_party")
    assert acme["facts"]["contract_end"]["value"] == "2028-02-29"
    assert [s["system_id"] for s in acme["systems"]] == ["sys_payments"]  # kept


def test_an_ended_relationship_stays_in_the_record_and_takes_no_new_dependency(register):
    accept(register, depend(register), "d1")
    d = register.draft_entity_change(
        agent("gia"), entity_id=ACME, ended=True, rationale="Terminated.", idempotency_key="end"
    )
    assert d["shows"]["ended"] == {"before": False, "after": True}
    assert d["shows"]["systems_depending"] == ["sys_payments"]
    register.commit_entity_change(person("gia"), d["entity_change_id"])
    [acme] = register.list_entities(agent("gia"), "third_party")
    assert acme["ended"] is True
    assert register.third_parties_of("sys_payments") == []
    with refused("conflict"):
        depend(register, system="sys_ledger", call="tp9")


# --- the feed ----------------------------------------------------------------------------


def test_the_feed_carries_each_third_party_whole_and_in_order(register):
    snap = register.third_parties_snapshot()
    assert snap[0]["feed"] == "third-parties" and snap[0]["kind"] == "snapshot"
    [rec] = lines(snap)
    assert rec == {
        "type": "record",
        "third_party": ACME,
        "name": "Acme Payments Ltd",
        "parent": None,
        "jurisdictions": ["GB"],
        "data_kinds": ["cardholder", "personal"],
        "services": None,  # absent is said
        "contract": {"reference": "MSA-2024-17", "start": "2024-03-01", "end": "2027-02-28"},
        "other_facts": {},
        "systems": [],
        "ended": False,
        "since_cursor": rec["since_cursor"],
    }
    cursor = snap[-1]["cursor"]
    # The company's own entities are not in it.
    assert all(x["third_party"] == ACME for x in lines(snap))

    accept(register, depend(register), "d1")
    d = register.draft_entity_change(
        agent("gia"), entity_id=ACME, ended=True, rationale="Terminated.", idempotency_key="end"
    )
    register.commit_entity_change(person("gia"), d["entity_change_id"])

    changes = register.third_parties_changes(cursor)
    assert [c["op"] for c in lines(changes)] == ["changed", "ended"]
    linked, ended = lines(changes)
    assert linked["record"]["systems"] == [
        {"system_id": "sys_payments", "service": "card processing"}
    ]
    assert ended["record"]["ended"] is True and ended["record"]["systems"]
    assert changes[-1]["cursor"] == ended["cursor"]

    every = lines(register.third_parties_changes("0"))
    assert every[0]["op"] == "opened" and len(every) == 3
    # The snapshot now equals the last line.
    [now] = lines(register.third_parties_snapshot())
    assert now == every[-1]["record"]
    with refused("invalid_input"):
        register.third_parties_changes("soon")
    one = register.third_parties_changes("0", limit=1)
    assert len(lines(one)) == 1 and one[-1]["more"] is True


def test_the_feed_is_served_to_a_granted_reader(register):
    from tests.test_web import Browser, Idp

    idp = Idp()
    client = Browser(register, idp).client
    token = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    snap = "/feeds/third-parties/snapshot"
    assert client.get(snap, headers=token).status_code == 403
    register.grant_role(person("gia"), "svc-nomos", "reader:third-parties", "Nomos", "g9")
    got = [json.loads(x) for x in client.get(snap, headers=token).text.splitlines()]
    assert [x["third_party"] for x in got[1:-1]] == [ACME]
    changes = client.get("/feeds/third-parties/changes?after=0", headers=token)
    assert [json.loads(x)["op"] for x in changes.text.splitlines()[1:-1]] == ["opened"]


# --- through the tools -------------------------------------------------------------------


def test_third_parties_through_the_tools(register):
    gia, sam = (build_server(register, agent(w)) for w in ("gia", "sam"))
    items = tool(gia, "list_entities", kind="third_party")["items"]
    assert [e["id"] for e in items] == [ACME]
    d = tool(
        gia,
        "draft_entity_change",
        entity_id=ACME,
        set_facts={"services": ["card processing", "payouts"]},
        rationale="As the contract says.",
        idempotency_key="t1",
    )
    assert d["shows"]["kind"] == "third_party" and d["state"] == "pending"
    out = tool(
        sam,
        "propose_third_party_link",
        system_id="sys_ledger",
        entity_id=ACME,
        service_provided="settlement files",
        evidence=EVIDENCE,
        rationale="As the contract says.",
        idempotency_key="t2",
    )
    assert out["outcome"] == "proposed"
    names = {t.name for t in asyncio.run(gia.list_tools())}
    assert "propose_third_party_link" in names
