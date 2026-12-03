"""Legal entities and the entity that operates each system (DESIGN 4.5)."""

import asyncio

import pytest

from pallas.model import PallasError
from pallas.tools import build_server, tools_for_role
from tests.conftest import agent, person
from tests.test_scoping import line, trailer
from tests.test_tools import refused as tool_refused
from tests.test_tools import tool

HOLDCO, BANK = "ent_holdco", "ent_bank"


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def draft(service, call="d1", **kw):
    kw.setdefault("rationale", "From the group structure chart.")
    return service.draft_entity_change(agent("gia"), idempotency_key=call, **kw)


def make(service, key, name, call=None, **kw):
    d = draft(service, call or f"new:{key}", key=key, name=name, **kw)
    return service.commit_entity_change(person("gia"), d["entity_change_id"])


@pytest.fixture
def group(service):
    make(service, "holdco", "Example Holdings plc", set_facts={"listed": True})
    make(
        service,
        "bank",
        "Example Bank SA",
        parent_id=HOLDCO,
        set_facts={"financial_entity": True, "jurisdictions": ["FR", "DE", "FR"]},
    )
    service.grant_role(person("gia"), "ana", "audit", "Internal audit", "g-ana")
    held = [line(1, "sys_payments"), line(2, "sys_ledger", "Ledger"), trailer(2, 2)]
    service.sync_catalog(person("gia"), held, snapshot=True)
    return service


# --- facts -------------------------------------------------------------------------------


def test_a_new_entity_is_drafted_by_an_agent_and_made_true_by_a_person(service):
    d = draft(service, key="holdco", name="Example Holdings plc", set_facts={"listed": True})
    assert d["state"] == "pending" and d["entity_id"] == HOLDCO and d["shows"]["new"]
    assert d["shows"]["facts"] == [{"fact": "listed", "before": None, "after": True}]
    again = draft(service, key="holdco", name="Example Holdings plc")  # the same call again
    assert again["entity_change_id"] == d["entity_change_id"]
    with refused("not_found"):  # nothing is true yet
        service.list_entities(agent("sam"))
    assert service.list_entities(agent("gia")) == []

    cid = d["entity_change_id"]
    with refused("not_permitted_for_tier"):  # an agent drafts; it does not commit
        service.commit_entity_change(agent("gia"), cid)
    with refused("not_permitted_for_tier"):  # nor a person outside governance
        service.commit_entity_change(person("sam"), cid)
    done = service.commit_entity_change(person("gia"), cid)
    assert done["state"] == "committed" and done["entity_id"] == HOLDCO
    with refused("conflict"):
        service.commit_entity_change(person("gia"), cid)

    [entity] = service.list_entities(agent("gia"))
    assert entity["name"] == "Example Holdings plc" and entity["systems"] == []
    assert entity["facts"]["listed"] == {
        "value": True,
        "reasoning": "From the group structure chart.",
        "set_by": "gia",
    }
    entry = [e for e in service.store.entries() if e.type == "entity_changed"][-1]
    assert entry.principal == "gia" and service.verify()["consistent"]


def test_only_the_governance_function_drafts_and_only_it_and_audit_read(group):
    with refused("not_permitted_for_tier"):
        group.draft_entity_change(
            agent("sam"),
            entity_id=HOLDCO,
            set_facts={"listed": False},
            rationale="r",
            idempotency_key="x",
        )
    assert {e["id"] for e in group.list_entities(agent("ana"))} == {HOLDCO, BANK}
    with refused("not_found"):  # restricted things are not found, not forbidden
        group.list_entities(agent("sam"))
    assert group.list_entity_changes(agent("sam")) == []


def test_a_change_shows_before_and_after_and_keeps_the_rest(group):
    bank = next(e for e in group.list_entities(agent("gia")) if e["id"] == BANK)
    assert bank["parent_id"] == HOLDCO and bank["facts"]["jurisdictions"]["value"] == ["DE", "FR"]
    d = draft(
        group,
        entity_id=BANK,
        set_facts={"jurisdictions": ["FR"], "critical_ict_provider": False},
        remove_facts=["financial_entity"],
        rationale="The German branch closed and the licence was handed back.",
    )
    assert d["shows"]["facts"] == [
        {"fact": "critical_ict_provider", "before": None, "after": False},
        {"fact": "financial_entity", "before": True, "after": None},
        {"fact": "jurisdictions", "before": ["DE", "FR"], "after": ["FR"]},
    ]
    assert d["shows"]["rules_reading_these_facts"] == []  # no rule reads these facts
    [waiting] = group.list_my_actions(person("gia"))["entity_changes_to_commit"]
    assert waiting["entity_change_id"] == d["entity_change_id"] and not waiting["stale"]
    group.commit_entity_change(person("gia"), d["entity_change_id"])
    bank = next(e for e in group.list_entities(agent("gia")) if e["id"] == BANK)
    assert set(bank["facts"]) == {"jurisdictions", "critical_ict_provider"}
    assert bank["name"] == "Example Bank SA" and bank["parent_id"] == HOLDCO
    assert bank["facts"]["jurisdictions"]["reasoning"].startswith("The German branch")
    assert group.list_my_actions(person("gia"))["entity_changes_to_commit"] == []


def test_a_draft_made_before_another_change_cannot_be_committed(group):
    first = draft(group, "a", entity_id=HOLDCO, set_facts={"listed": False})
    second = draft(group, "b", entity_id=HOLDCO, name="Example Group plc")
    group.commit_entity_change(person("gia"), second["entity_change_id"])
    [left] = group.list_entity_changes(person("gia"))
    assert left["id"] == first["entity_change_id"] and left["stale"]
    with refused("stale_draft"):
        group.commit_entity_change(person("gia"), first["entity_change_id"])
    with refused("not_permitted_for_tier"):
        group.decline_entity_change(agent("gia"), first["entity_change_id"])
    assert group.decline_entity_change(person("gia"), first["entity_change_id"])["state"] == (
        "declined"
    )
    assert group.list_entity_changes(person("gia")) == []
    [holdco] = [e for e in group.list_entities(agent("gia")) if e["id"] == HOLDCO]
    assert holdco["name"] == "Example Group plc" and holdco["facts"]["listed"]["value"] is True


@pytest.mark.parametrize(
    "kw,code",
    [
        ({"key": "Hold Co", "name": "x"}, "invalid_input"),
        ({"key": "other"}, "invalid_input"),  # a new entity needs a name
        ({"key": "holdco", "name": "Again"}, "conflict"),
        ({"entity_id": "ent_none", "name": "x"}, "not_found"),
        ({"entity_id": HOLDCO}, "invalid_input"),  # nothing to change
        ({"entity_id": HOLDCO, "parent_id": BANK}, "invalid_input"),  # its own child
        ({"entity_id": HOLDCO, "parent_id": "ent_none"}, "not_found"),
        ({"entity_id": HOLDCO, "set_facts": {"Listed": True}}, "invalid_input"),
        ({"entity_id": HOLDCO, "set_facts": {"listed": 3}}, "invalid_input"),
        ({"entity_id": HOLDCO, "set_facts": {"jurisdictions": []}}, "invalid_input"),
        ({"entity_id": HOLDCO, "remove_facts": ["covered_entity"]}, "invalid_input"),
        (
            {"entity_id": HOLDCO, "set_facts": {"listed": False}, "remove_facts": ["listed"]},
            "invalid_input",
        ),
        ({"entity_id": HOLDCO, "name": "x", "rationale": " "}, "invalid_input"),
    ],
)
def test_what_a_draft_refuses(group, kw, code):
    with refused(code):
        draft(group, "bad", **kw)


# --- which entity operates a system ------------------------------------------------------

EVIDENCE = "All of its workloads sit in AWS organisation o-bank under billing account 4411."


def link(service, who="sam", system="sys_payments", entity=BANK, call="l1"):
    return service.propose_entity_link(
        agent(who),
        system,
        entity,
        evidence=EVIDENCE,
        rationale="As the catalog shows.",
        idempotency_key=call,
    )


def test_a_link_is_proposed_by_anyone_and_decided_by_governance(group):
    out = link(group)
    assert out["outcome"] == "proposed" and out["decided_by"] == "role:governance"
    # Nothing reads a proposed link.
    assert group.entity_of("sys_payments") is None
    bank = next(e for e in group.list_entities(agent("gia")) if e["id"] == BANK)
    assert bank["systems"] == [] and bank["proposed_systems"] == [
        {"system_id": "sys_payments", "proposal_id": out["proposal_id"]}
    ]
    [waiting] = group.list_my_actions(agent("gia"))["proposals_to_decide"]
    assert waiting["summary"] == "Record that ent_bank operates sys_payments"
    with refused("not_permitted_for_tier"):
        group.decide_proposal(agent("sam"), out["proposal_id"], "accept", "Mine", "d0")
    group.decide_proposal(
        agent("gia"), out["proposal_id"], "accept", "The evidence is clear.", "d1"
    )

    operator = group.entity_of("sys_payments")
    assert operator["id"] == BANK and operator["facts"]["financial_entity"]["value"] is True
    bank = next(e for e in group.list_entities(agent("gia")) if e["id"] == BANK)
    assert bank["systems"] == ["sys_payments"] and bank["proposed_systems"] == []
    assert group.verify()["consistent"]


def test_new_evidence_raises_a_proposal_against_the_standing_decision(group):
    first = link(group)
    group.decide_proposal(agent("gia"), first["proposal_id"], "accept", "Yes", "d1")
    with refused("conflict"):  # already so
        link(group, call="l2")
    moved = link(group, entity=HOLDCO, call="l3")
    assert moved["outcome"] == "proposed"
    assert group.get_proposal(moved["proposal_id"])["summary"] == (
        "Record that ent_holdco operates sys_payments, in place of ent_bank"
    )
    assert group.entity_of("sys_payments")["id"] == BANK  # the decision stands meanwhile
    group.decide_proposal(agent("gia"), moved["proposal_id"], "reject", "A billing error.", "d2")
    assert group.entity_of("sys_payments")["id"] == BANK
    again = link(group, entity=HOLDCO, call="l4")
    group.decide_proposal(agent("gia"), again["proposal_id"], "accept", "It did move.", "d3")
    assert group.entity_of("sys_payments")["id"] == HOLDCO


def test_a_link_needs_an_entity_evidence_and_is_not_a_platform_agents_to_make(group):
    with refused("not_found"):
        link(group, entity="ent_none")
    with refused("invalid_input"):
        group.propose_entity_link(
            agent("sam"), "sys_payments", BANK, evidence=" ", rationale="r", idempotency_key="e"
        )
    with refused("not_found"):  # not a system in the catalog
        group.propose_entity_link(
            agent("sam"), "sys_nope", BANK, evidence="x", rationale="r", idempotency_key="n"
        )
    jid = group.create_job(agent("gia"), "mapping", "Map.", {"item_ids": ["sys_payments"]}, "j")[
        "job_id"
    ]
    group.start_job(jid)
    with refused("not_permitted_for_tier"):
        group.propose_entity_link(
            group.principal_for_job(jid),
            "sys_payments",
            BANK,
            evidence=EVIDENCE,
            rationale="r",
            idempotency_key="j1",
        )


# --- through the tools -------------------------------------------------------------------


def test_entities_through_the_tools(group):
    gia, sam = (build_server(group, agent(w)) for w in ("gia", "sam"))
    assert {e["id"] for e in tool(gia, "list_entities")["items"]} == {HOLDCO, BANK}
    tool_refused(sam, "list_entities", "not_found")
    d = tool(
        gia,
        "draft_entity_change",
        entity_id=HOLDCO,
        set_facts={"listed": False, "jurisdictions": ["GB"]},
        rationale="Delisted on 1 March.",
        idempotency_key="t1",
    )
    assert d["state"] == "pending" and "commit-entity-change" in d["commit"]
    tool_refused(
        sam,
        "draft_entity_change",
        "not_permitted_for_tier",
        entity_id=HOLDCO,
        remove_facts=["listed"],
        rationale="r",
        idempotency_key="t2",
    )
    out = tool(
        sam,
        "propose_entity_link",
        system_id="sys_ledger",
        entity_id=HOLDCO,
        evidence=EVIDENCE,
        rationale="As the catalog shows.",
        idempotency_key="t3",
    )
    assert out["outcome"] == "proposed"
    # No tool commits a change to an entity, and no platform agent is offered any of these.
    names = {t.name for t in asyncio.run(gia.list_tools())}
    assert not {n for n in names if "commit" in n}
    entity_tools = {"list_entities", "propose_entity_link", "draft_entity_change"}
    assert entity_tools <= names
    for role in ("mapping", "review", "ingest", "watch", "impact", "briefing"):
        assert not entity_tools & tools_for_role(role)
