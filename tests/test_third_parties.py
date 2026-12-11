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
    accept(register, out, "d1")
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


# --- scoping by a system's suppliers (DESIGN 4.7, 5.1) ----------------------------------

from pallas import scoping  # noqa: E402
from tests.test_scoping import PCI, A, catalog, scoped, system  # noqa: E402, F401

OUTSIDE_EEA_WITH_PERSONAL_DATA = {
    "supplier": {
        "all": [
            {"attr": "supplier.data_kinds", "contains": "personal"},
            {"not": {"attr": "supplier.jurisdictions", "contains": "DE"}},
        ]
    }
}


def supplier(eid, **facts):
    return {"id": eid, "facts": {k: {"value": v} for k, v in facts.items()}}


def test_one_supplier_must_meet_the_whole_condition():
    rule = OUTSIDE_EEA_WITH_PERSONAL_DATA
    pay = system()
    # No supplier recorded is unknown, never out of scope (issue #56).
    none = scoping.evaluate(rule, pay, None, [])
    assert none.value is None and none.missing == ["suppliers"]
    de = supplier("ent_de", data_kinds=["personal"], jurisdictions=["DE"])
    us = supplier("ent_us", data_kinds=["telemetry"], jurisdictions=["US"])
    # Personal data goes to one, a non-EEA supplier is the other: neither meets it.
    assert scoping.evaluate(rule, pay, None, [de, us]).value is False
    both = supplier("ent_both", data_kinds=["personal"], jurisdictions=["US"])
    v = scoping.evaluate(rule, pay, None, [de, both])
    assert v.value is True
    assert {r.attr for r in v.reads} == {
        "supplier[ent_both].data_kinds",
        "supplier[ent_both].jurisdictions",
    }
    # A fact not held is unknown, never no.
    vague = supplier("ent_vague", data_kinds=["personal"])
    v = scoping.evaluate(rule, pay, None, [de, vague])
    assert v.value is None and v.missing == ["supplier[ent_vague].jurisdictions"]
    assert scoping.words(rule).startswith("some supplier has (supplier.data_kinds includes")


@pytest.mark.parametrize(
    "condition",
    [
        {"attr": "supplier.jurisdictions", "contains": "US"},  # outside a `supplier`
        {"supplier": {"supplier": {"attr": "supplier.listed", "is": True}}},
        {"supplier": {"attr": "supplier.listed", "is": True}, "not": PCI},
        {"supplier": {"attr": "supplier.Bad", "is": True}},
    ],
)
def test_what_a_supplier_condition_refuses(condition):
    with refused("invalid_input"):
        scoping.validate(condition)


def test_a_rule_scopes_a_system_by_its_decided_suppliers(scoped):  # noqa: F811
    d = scoped.draft_entity_change(
        agent("gia"),
        key="cloudco",
        name="CloudCo Inc",
        kind="third_party",
        set_facts={"data_kinds": ["personal"]},
        rationale="New supplier.",
        idempotency_key="tp",
    )
    scoped.commit_entity_change(person("gia"), d["entity_change_id"])
    rule = scoped.propose_scoping_rule(
        agent("gia"),
        source_id=A,
        condition=OUTSIDE_EEA_WITH_PERSONAL_DATA,
        rationale="Transfers outside the EEA.",
        idempotency_key="r1",
    )
    scoped.decide_proposal(person("gia"), rule["proposal_id"], "accept", "ok", "a1")
    # With no supplier recorded the answer is unknown, and a gap for discovery.
    pay = scoped.get_scoping("sys_pay", source_id=A)
    assert (pay["result"], pay["missing"]) == ("unknown", ["suppliers"])
    assert pay["unscoped_because"].startswith("no supplier is recorded")
    gaps = scoped.list_gaps(system_id="sys_pay")
    assert [x["system_id"] for x in gaps["supplier_links_unknown"]] == ["sys_pay"]

    link = scoped.propose_third_party_link(
        agent("sam"),
        "sys_pay",
        "ent_cloudco",
        service="hosting",
        evidence="Contract C-1.",
        rationale="r",
        idempotency_key="l1",
    )
    # The proposal shows what it would do; nothing is read from it until decided.
    [shown] = [
        p for p in scoped.proposals_to_decide(person("gia")) if p["id"] == link["proposal_id"]
    ]
    assert scoped.get_scoping("sys_pay", source_id=A)["result"] == "unknown"
    scoped.decide_proposal(person("gia"), link["proposal_id"], "accept", "ok", "a2")
    pay = scoped.get_scoping("sys_pay", source_id=A)
    assert pay["unscoped"] and pay["missing"] == ["supplier[ent_cloudco].jurisdictions"]
    assert "cannot yet work out" not in json.dumps(shown["shows"]["effect"])

    # Its jurisdiction, once committed, settles it; the draft shows that first.
    d = scoped.draft_entity_change(
        agent("gia"),
        entity_id="ent_cloudco",
        set_facts={"jurisdictions": ["US"]},
        rationale="Incorporated in Delaware.",
        idempotency_key="j1",
    )
    assert d["shows"]["scoping_that_would_change"] == [
        {
            "system_id": "sys_pay",
            "rule_id": rule["rule_id"],
            "before": "unknown",
            "after": "in_scope",
        }
    ]
    scoped.commit_entity_change(person("gia"), d["entity_change_id"])
    assert scoped.get_scoping("sys_pay", source_id=A)["result"] == "in_scope"

    # Ending the relationship leaves no supplier recorded: unknown again.
    end = scoped.draft_entity_change(
        agent("gia"), entity_id="ent_cloudco", ended=True, rationale="Exited.", idempotency_key="x"
    )
    assert end["shows"]["scoping_that_would_change"][0]["after"] == "unknown"
    scoped.commit_entity_change(person("gia"), end["entity_change_id"])
    assert scoped.get_scoping("sys_pay", source_id=A)["result"] == "unknown"
