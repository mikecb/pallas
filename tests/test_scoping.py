"""Systems read from Nomos's catalog, and whether a source applies to each
(DESIGN 4.4, 5.1; STACK 5)."""

import json
from datetime import timedelta

import pytest

from pallas import scoping
from pallas.catalogfeed import FileFeed, pull
from pallas.model import PallasError
from pallas.tools import build_server
from tests.conftest import agent, person
from tests.oscal_fixture import catalog as fixture
from tests.test_controls import adopt, ingest
from tests.test_tools import refused as tool_refused
from tests.test_tools import tool

A = "src_example_1.0"
PCI = {"attr": "system.data_kinds", "contains": "cardholder"}


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def attr(value, basis="asserted"):
    return {"value": value, "basis": basis if value is not None else "absent"}


def system(**attrs) -> dict:
    base = {
        "data_kinds": attr(None),
        "hosted_in": attr(None),
        "serves": attr(None),
        "customer_facing": attr(None),
        "criticality": attr(None),
        "contains_ai": attr(None),
    }
    return {"status": "active", "attributes": base | attrs}


# --- the condition language --------------------------------------------------------------


def test_an_attribute_the_catalog_does_not_have_is_unknown_never_no():
    assert scoping.evaluate(PCI, system(data_kinds=attr(["cardholder"])), None).value is True
    assert scoping.evaluate(PCI, system(data_kinds=attr(["personal"])), None).value is False
    # The owner says there is none: that is a "no".
    assert scoping.evaluate(PCI, system(data_kinds=attr([])), None).value is False
    v = scoping.evaluate(PCI, system(), None)
    assert v.value is None and v.missing == ["system.data_kinds"]
    # Not knowing stays not knowing.
    assert scoping.evaluate({"not": PCI}, system(), None).value is None


def test_kleene_logic_keeps_only_what_the_answer_rests_on():
    s = system(data_kinds=attr(["personal"]), customer_facing=attr(True, "inferred"))
    face = {"attr": "system.customer_facing", "is": True}
    # One part out decides an `all`, whatever the other does not know.
    v = scoping.evaluate({"all": [PCI, {"attr": "system.serves", "contains": "DE"}]}, s, None)
    assert v.value is False and [r.attr for r in v.reads] == ["system.data_kinds"]
    # Unknown, where nothing is out and something is not known.
    v = scoping.evaluate({"all": [face, {"attr": "system.serves", "contains": "DE"}]}, s, None)
    assert v.value is None and v.missing == ["system.serves"]
    # One part in decides an `any`, and rests on an inference: in, provisionally.
    v = scoping.evaluate({"any": [PCI, face]}, s, None)
    assert v.value is True and v.provisional
    assert not scoping.evaluate(PCI, system(data_kinds=attr(["cardholder"])), None).provisional


def test_an_entity_is_read_only_once_decided():
    rule = {"attr": "entity.financial_entity", "is": True}
    assert scoping.evaluate(rule, system(), None).value is None  # no decided entity
    bank = {"facts": {"financial_entity": {"value": True}}}
    assert scoping.evaluate(rule, system(), bank).value is True
    assert scoping.evaluate({"attr": "entity.listed", "is": True}, system(), bank).value is None
    jurisdictions = {"facts": {"jurisdictions": {"value": ["DE", "FR"]}}}
    rule = {"attr": "entity.jurisdictions", "contains": "FR"}
    assert scoping.evaluate(rule, system(), jurisdictions).value is True
    # A list is not compared as one value: unknown rather than a wrong "no".
    rule = {"attr": "entity.jurisdictions", "is": "FR"}
    assert scoping.evaluate(rule, system(), jurisdictions).value is None


@pytest.mark.parametrize(
    "condition",
    [
        {},
        {"all": []},
        {"all": [PCI], "any": [PCI]},
        {"attr": "system.colour", "is": "red"},
        {"attr": "system.data_kinds", "is": "cardholder"},  # a set is tested with contains
        {"attr": "system.criticality", "contains": "tier_1"},
        {"attr": "system.criticality", "in": "tier_1"},
        {"attr": "people.count", "is": "3"},
        {"attr": "system.customer_facing", "is": True, "in": ["x"]},
        {"not": PCI, "attr": "system.retired"},
    ],
)
def test_anything_outside_the_language_is_refused(condition):
    with refused("invalid_input"):
        scoping.validate(condition)


def test_a_condition_reads_as_a_line():
    tier = {"attr": "system.criticality", "in": ["tier_1", "tier_2"]}
    condition = {"all": [PCI, {"not": {"attr": "system.retired", "is": True}}, tier]}
    assert scoping.validate(condition) == [
        "system.data_kinds",
        "system.retired",
        "system.criticality",
    ]
    assert scoping.words(condition) == (
        "(system.data_kinds includes cardholder and not system.retired is true and "
        "system.criticality is one of tier_1, tier_2)"
    )


# --- reading the catalog -------------------------------------------------------------------


def line(n, sid, name="Payments", op="upsert", **attrs):
    record = system(**attrs) | {
        "name": name,
        "confirmed_at": "2026-11-20T15:02:11Z",
        "retired_at": None,
        "owner": {"person": "per_01", "email": "olu@example.com", "basis": "asserted"},
        "composition": [{"class": "Workload", "count": 3}],
        "operator_evidence": [{"kind": "aws_organization", "id": "o-abc123", "items": 3}],
    }
    return {
        "feed": "catalog",
        "v": 1,
        "cursor": str(n),
        "op": op,
        "recorded_at": "2026-12-02T09:14:07Z",
        "effective_at": "2026-12-02T09:14:07Z",
        "key": {"system": sid},
        "record": record,
    }


def trailer(n, count):
    return {"feed": "catalog", "v": 1, "trailer": True, "cursor": str(n), "count": count}


SNAPSHOT = [
    line(10, "sys_pay", data_kinds=attr(["personal", "cardholder"]), criticality=attr("tier_1")),
    line(11, "sys_wiki", "Wiki", data_kinds=attr([]), customer_facing=attr(False)),
    line(12, "sys_lab", "Lab", customer_facing=attr(True, "inferred")),
    trailer(12, 3),
]


def jsonl(path, lines):
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return path


@pytest.fixture
def catalog(service, tmp_path):
    snap = jsonl(tmp_path / "snapshot.jsonl", SNAPSHOT)
    out = pull(service, person("gia"), FileFeed(snap))
    assert out["snapshot"]["added"] == ["sys_lab", "sys_pay", "sys_wiki"]
    return service


def test_the_catalog_is_read_from_a_snapshot_then_by_cursor(catalog, tmp_path):
    service = catalog
    assert service.catalog_cursor() == "12"
    changes = jsonl(
        tmp_path / "changes.jsonl",
        [
            line(
                13, "sys_wiki", "Wiki", data_kinds=attr(["personal"]), customer_facing=attr(False)
            ),
            line(14, "sys_lab", "Lab", op="retire", customer_facing=attr(True, "inferred")),
        ],
    )
    feed = FileFeed(tmp_path / "snapshot.jsonl", changes)
    out = pull(service, person("gia"), feed)
    assert "snapshot" not in out
    assert out["changes"] | {"cursor": None} == {
        "read": 2,
        "added": [],
        "changed": {"sys_wiki": ["data_kinds"]},
        "retired": ["sys_lab"],
        "cursor": None,
    }
    assert service.catalog_cursor() == "14"
    # Reading again finds nothing after the cursor, and applying a line twice changes nothing.
    assert pull(service, person("gia"), feed)["changes"]["read"] == 0
    wiki = line(13, "sys_wiki", "Wiki", data_kinds=attr(["personal"]), customer_facing=attr(False))
    assert service.sync_catalog(person("gia"), [wiki], snapshot=False)["changed"] == {}
    # Retired, not deleted.
    assert [s["id"] for s in service.list_systems()] == ["sys_pay", "sys_wiki"]
    lab = service.get_system("sys_lab")
    assert lab["status"] == "retired" and lab["owner"]["email"] == "olu@example.com"
    assert service.verify()["consistent"]


def test_a_feed_pallas_cannot_read_is_not_read_at_all(service):
    with refused("invalid_input"):  # a new version may change a meaning
        service.sync_catalog(
            person("gia"), [line(1, "sys_a") | {"v": 2}, trailer(1, 1)], snapshot=True
        )
    with refused("invalid_input"):  # cut short
        service.sync_catalog(person("gia"), [line(1, "sys_a"), trailer(2, 2)], snapshot=True)
    with refused("invalid_input"):
        service.sync_catalog(
            person("gia"), [line(1, "sys_a") | {"feed": "findings"}], snapshot=False
        )
    with refused("not_permitted_for_tier"):
        service.sync_catalog(person("sam"), [line(1, "sys_a")], snapshot=False)
    assert service.list_systems() == []


# --- rules and decisions ---------------------------------------------------------------------


@pytest.fixture
def scoped(catalog):
    service = catalog
    ingest(service, fixture(), "a")
    adopt(service, A)
    return service


def accept(service, proposal, call):
    return service.decide_proposal(person("gia"), proposal["proposal_id"], "accept", "ok", call)


def test_with_no_rule_every_system_is_unscoped_for_an_adopted_source(scoped):
    pay = scoped.get_system("sys_pay")
    assert pay["unscoped_for"] == [
        {
            "title": "Example Catalog",
            "applies": {"source_key": "example"},
            "because": "no rule or decision covers it",
        }
    ]
    gaps = scoped.list_gaps()
    assert gaps["counts"]["systems_unscoped"] == 3
    assert "unscoped systems" not in gaps["not_yet_reported"]
    assert scoped.get_source(A)["systems"] == {"in_scope": 0, "out_of_scope": 0, "unscoped": 3}


def test_a_rule_is_proposed_with_how_it_would_evaluate_and_applies_once_accepted(scoped):
    p = scoped.propose_scoping_rule(
        agent("gia-agent"),
        source_id=A,
        condition=PCI,
        rationale="It applies where cardholder data is stored, processed or transmitted.",
        idempotency_key="r1",
    )
    assert p["outcome"] == "proposed" and p["decided_by"] == "role:governance"
    assert p["would_evaluate_today"] == {
        "in_scope": 1,
        "out_of_scope": 1,
        "unknown": 1,
        "provisional": 0,
        "unknown_for_want_of": {"system.data_kinds": 1},
    }
    # Nothing applies on a proposal.
    assert scoped.get_source(A)["systems"]["in_scope"] == 0
    [summary] = [x["summary"] for x in scoped.list_proposals(person("gia"))]
    assert (
        summary.startswith("Add scoping rule rule_") and "data_kinds includes cardholder" in summary
    )
    with refused("not_permitted_for_tier"):  # an agent proposes; it does not decide
        scoped.decide_proposal(agent("gia-agent"), p["proposal_id"], "accept", "ok", "x")
    accept(scoped, p, "a1")

    why = scoped.get_scoping("sys_pay", source_id=A)
    assert (why["result"], why["by"], why["deciding_rules"]) == ("in_scope", "rule", [p["rule_id"]])
    assert why["rules"][0]["read"] == [
        {"attr": "system.data_kinds", "value": ["personal", "cardholder"], "basis": "asserted"}
    ]
    assert scoped.get_scoping("sys_wiki", source_id=A)["result"] == "out_of_scope"
    lab = scoped.get_scoping("sys_lab", source_id=A)
    assert (
        lab["unscoped"]
        and lab["unscoped_because"] == "the catalog or the entity does not say system.data_kinds"
    )
    assert scoped.get_source(A)["systems"] == {"in_scope": 1, "out_of_scope": 1, "unscoped": 1}
    assert [s["id"] for s in scoped.list_systems(source_id=A)] == ["sys_pay"]
    [rule] = scoped.list_scoping_rules(source_id=A)
    assert rule["decided_by"] == "gia" and rule["proposal_id"] == p["proposal_id"]
    assert [g["system_id"] for g in scoped.list_gaps(source_id=A)["systems_unscoped"]] == [
        "sys_lab"
    ]


def test_a_decision_settles_one_system_and_can_be_withdrawn(scoped):
    accept(
        scoped,
        scoped.propose_scoping_rule(
            agent("gia"), source_id=A, condition=PCI, rationale="r", idempotency_key="r1"
        ),
        "a1",
    )
    with refused("not_found"):
        scoped.propose_scoping_decision(
            agent("olu"), "sys_nope", source_id=A, in_scope=True, rationale="r", idempotency_key="x"
        )
    p = scoped.propose_scoping_decision(
        agent("olu"),
        "sys_lab",
        source_id=A,
        in_scope=False,
        rationale="A lab holds synthetic data only.",
        idempotency_key="d1",
    )
    assert p["outcome"] == "proposed"
    assert scoped.get_scoping("sys_lab", source_id=A)["unscoped"]  # not until decided
    accept(scoped, p, "a2")
    lab = scoped.get_scoping("sys_lab", source_id=A)
    assert (lab["result"], lab["by"], lab["unscoped"]) == ("out_of_scope", "decision", False)
    assert lab["decision"] == {"reasoning": "A lab holds synthetic data only.", "decided_by": "gia"}
    with refused("conflict"):
        scoped.propose_scoping_decision(
            agent("olu"),
            "sys_lab",
            source_id=A,
            in_scope=False,
            rationale="r",
            idempotency_key="d2",
        )
    accept(
        scoped,
        scoped.propose_scoping_decision(
            agent("olu"),
            "sys_lab",
            source_id=A,
            in_scope=None,
            rationale="Gone.",
            idempotency_key="d3",
        ),
        "a3",
    )
    assert scoped.get_scoping("sys_lab", source_id=A)["unscoped"]
    assert scoped.verify()["consistent"]


def test_a_rule_reads_the_decided_entity_and_answers_as_of_a_date(scoped):
    before = scoped.store.clock()
    d = scoped.draft_entity_change(
        agent("gia"),
        key="bank",
        name="Example Bank SA",
        set_facts={"financial_entity": True},
        rationale="r",
        idempotency_key="e1",
    )
    scoped.commit_entity_change(person("gia"), d["entity_change_id"])
    rule = {"all": [{"attr": "entity.financial_entity", "is": True}, PCI]}
    accept(
        scoped,
        scoped.propose_scoping_rule(
            agent("gia"), source_id=A, condition=rule, rationale="r", idempotency_key="r1"
        ),
        "a1",
    )
    # No decided entity yet: unknown, even though a link is proposed.
    link = scoped.propose_entity_link(
        agent("gia"),
        "sys_pay",
        "ent_bank",
        evidence="o-abc123",
        rationale="r",
        idempotency_key="l1",
    )
    pay = scoped.get_scoping("sys_pay", source_id=A)
    assert pay["unscoped"] and pay["missing"] == ["entity.financial_entity"]
    assert scoped.get_system("sys_pay")["entity_proposed"][0]["entity_id"] == "ent_bank"
    accept(scoped, link, "a2")
    assert scoped.get_scoping("sys_pay", source_id=A)["result"] == "in_scope"
    # As it stood before any of it.
    then = scoped.get_scoping("sys_pay", source_id=A, as_of=before + timedelta(microseconds=1))
    assert then["result"] == "unknown" and then["rules"] == []


def test_a_rule_is_changed_or_retired_only_as_it_was_proposed_against(scoped):
    first = scoped.propose_scoping_rule(
        agent("gia"), source_id=A, condition=PCI, rationale="r", idempotency_key="r1"
    )
    accept(scoped, first, "a1")
    rid = first["rule_id"]
    wider = {"any": [PCI, {"attr": "system.criticality", "is": "tier_1"}]}
    change = scoped.propose_scoping_rule(
        agent("gia"), rule_id=rid, condition=wider, rationale="r", idempotency_key="r2"
    )
    retire = scoped.propose_scoping_rule(
        agent("gia"), rule_id=rid, retire=True, rationale="r", idempotency_key="r3"
    )
    accept(scoped, change, "a2")
    with refused("conflict"):  # the rule changed after the retirement was proposed
        accept(scoped, retire, "a3")
    with refused("invalid_input"):
        scoped.propose_scoping_rule(
            agent("gia"), source_id=A, condition={"attr": "x"}, rationale="r", idempotency_key="r4"
        )
    accept(
        scoped,
        scoped.propose_scoping_rule(
            agent("gia"), rule_id=rid, retire=True, rationale="r", idempotency_key="r5"
        ),
        "a4",
    )
    assert scoped.list_scoping_rules() == []
    assert scoped.get_scoping("sys_pay", source_id=A)["unscoped"]


def test_the_tools_offer_scoping_to_anyone_and_deciding_to_no_agent(scoped):
    server = build_server(scoped, agent("olu"))
    found = tool(server, "list_systems")["items"]
    assert [s["id"] for s in found] == ["sys_lab", "sys_pay", "sys_wiki"]
    assert (
        tool(server, "get_system", system_id="sys_pay")["attributes"]["criticality"]["value"]
        == "tier_1"
    )
    tool_refused(
        server,
        "propose_scoping_rule",
        "invalid_input",
        source_id=A,
        condition={"attr": "system.data_kinds", "is": "cardholder"},
        rationale="r",
        idempotency_key="t1",
    )
    p = tool(
        server,
        "propose_scoping_rule",
        source_id=A,
        condition=PCI,
        rationale="r",
        idempotency_key="t2",
    )
    assert p["outcome"] == "proposed"
    tool_refused(
        server,
        "decide_proposal",
        "not_permitted_for_tier",
        proposal_id=p["proposal_id"],
        decision="accept",
        rationale="r",
        idempotency_key="t3",
    )


def test_a_draft_change_to_an_entity_shows_the_scoping_it_would_change(scoped):
    d = scoped.draft_entity_change(
        agent("gia"), key="bank", name="Example Bank SA", rationale="r", idempotency_key="e1"
    )
    scoped.commit_entity_change(person("gia"), d["entity_change_id"])
    link = scoped.propose_entity_link(
        agent("gia"),
        "sys_pay",
        "ent_bank",
        evidence="o-abc123",
        rationale="r",
        idempotency_key="l1",
    )
    accept(scoped, link, "a1")
    rule = {"all": [{"attr": "entity.financial_entity", "is": True}, PCI]}
    p = scoped.propose_scoping_rule(
        agent("gia"), source_id=A, condition=rule, rationale="r", idempotency_key="r1"
    )
    accept(scoped, p, "a2")
    d = scoped.draft_entity_change(
        agent("gia"),
        entity_id="ent_bank",
        set_facts={"financial_entity": True},
        rationale="It is authorised as a credit institution.",
        idempotency_key="e2",
    )
    shows = d["shows"]
    assert [r["rule_id"] for r in shows["rules_reading_these_facts"]] == [p["rule_id"]]
    assert shows["scoping_that_would_change"] == [
        {"system_id": "sys_pay", "rule_id": p["rule_id"], "before": "unknown", "after": "in_scope"}
    ]
    # A fact no rule reads changes nothing.
    other = scoped.draft_entity_change(
        agent("gia"),
        entity_id="ent_bank",
        set_facts={"listed": False},
        rationale="r",
        idempotency_key="e3",
    )
    assert other["shows"]["rules_reading_these_facts"] == []


def test_the_catalog_is_followed_page_by_page(catalog):
    """FEED-CONVENTION v0.3: a page of changes whose trailer says `more` is
    followed from its cursor, and the cursor is stored after every page."""

    class Paged:
        def __init__(self):
            self.asked = []
            self.pages = {
                "12": [
                    line(13, "sys_wiki", "Wiki", data_kinds=attr(["personal"])),
                    trailer(13, 1) | {"more": True},
                ],
                "13": [
                    line(14, "sys_lab", "Lab", op="retire"),
                    trailer(14, 1) | {"more": False},
                ],
            }

        def changes(self, after):
            self.asked.append(after)
            return self.pages[after]

    feed = Paged()
    out = pull(catalog, person("gia"), feed)
    assert feed.asked == ["12", "13"]
    assert out["changes"]["read"] == 2 and out["changes"]["pages"] == 2
    assert out["changes"]["retired"] == ["sys_lab"]
    assert catalog.catalog_cursor() == "14"
