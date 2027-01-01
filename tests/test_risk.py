"""Aletheia's risk feed, read and shown beside exceptions (STACK 28)."""

import json

import pytest

from pallas.catalogfeed import FileFeed, aletheia_token, pull_risk
from pallas.jobs import PLATFORM
from pallas.model import PallasError
from tests.conftest import agent, person
from tests.test_exceptions import OLU, ask, held  # noqa: F401  (a fixture)
from tests.test_expected import add_sub, estate  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)

FIGURES = {"currency": "USD", "expected_loss": 120000.0, "expected_shortfall_95": 900000.0}


def system_line(cursor, band="medium", op="upsert", figures=True, breach=False):
    record = {
        "kind": "system",
        "name": "Payments",
        "active_risks": 2,
        "scopes": ["scp_pay"],
        "band": band,
        "breach_open": breach,
    }
    if figures:
        record["figures"] = FIGURES
    return line(cursor, {"system_id": "sys_pay"}, record, op)


def obligation_line(cursor, sub, band="high", met=True, figures=True):
    record = {"kind": "obligation", "met": met, "controls": 1 if met else 0, "band_if_failed": band}
    if figures:
        record["figures"] = {
            "currency": "USD",
            "expected_loss_if_failed": 310000.0,
            "change_if_failed": 190000.0,
        }
    return line(cursor, {"system_id": "sys_pay", "sub_control": sub}, record)


def line(cursor, key, record, op="upsert"):
    return {
        "feed": "risk",
        "v": 1,
        "cursor": str(cursor),
        "op": op,
        "recorded_at": "2026-12-12T10:00:00Z",
        "effective_at": "2026-12-12T10:00:00Z",
        "key": key,
        "record": record,
    }


def trailer(cursor, count, more=False):
    return {"feed": "risk", "v": 1, "trailer": True, "cursor": str(cursor), "count": count,
            "more": more}  # fmt: skip


def write(path, lines):
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


@pytest.fixture
def snapshot(tmp_path, held):  # noqa: F811
    lines = [system_line(1), obligation_line(2, held.any_sub)]
    return write(tmp_path / "snap.jsonl", [*lines, trailer(2, 2)])


def test_before_anything_is_read_nothing_is_known_and_never_low(held):  # noqa: F811
    ask(held, held.any_sub)
    exc = held.list_exceptions(person(OLU))[0]
    assert exc["risk"]["known"] is False and exc["risk"]["band"] is None
    assert exc["risk"]["stale"] is True and exc["risk"]["feed_read_at"] is None


def test_the_band_is_shown_to_all_with_a_part_and_figures_only_to_the_decider(held, snapshot):  # noqa: F811
    out = pull_risk(held, PLATFORM, FileFeed(snapshot))
    assert out["snapshot"]["new"] == 2 and held.risk_cursor() == "2"
    ask(held, held.any_sub)
    owner = held.list_exceptions(person(OLU))[0]["risk"]
    assert owner["known"] and owner["band"] == "medium" and owner["band_if_failed"] == "high"
    assert owner["met"] is True and owner["stale"] is False
    assert "figures" not in owner  # the requester weighs nothing
    decider = held.list_my_actions(person("dana"))["exceptions_to_decide"][0]["risk"]
    assert decider["band_if_failed"] == "high"
    assert decider["figures"]["expected_loss_if_failed"] == 310000.0
    assert decider["figures"]["expected_loss"] == 120000.0
    eid = held.list_exceptions(person("dana"))[0]["id"]
    d = held.draft_exception_decision(
        agent("dana"), eid, decision="grant", rationale="r", idempotency_key="k"
    )
    assert d["risk"]["band_if_failed"] == "high"
    waiting = held.list_exception_decisions(person("dana"))[0]
    assert waiting["risk"]["figures"]["change_if_failed"] == 190000.0


def test_without_the_figures_grant_there_are_no_figures_to_show(held, tmp_path):  # noqa: F811
    lines = [system_line(1, figures=False), obligation_line(2, held.any_sub, figures=False)]
    pull_risk(held, PLATFORM, FileFeed(write(tmp_path / "s.jsonl", [*lines, trailer(2, 2)])))
    ask(held, held.any_sub)
    risk = held.list_my_actions(person("dana"))["exceptions_to_decide"][0]["risk"]
    assert risk["band"] == "medium" and risk["figures"] is None


def test_changes_follow_the_snapshot_and_a_retirement_ends_the_record(held, snapshot, tmp_path):  # noqa: F811
    changes = write(
        tmp_path / "changes.jsonl",
        [
            system_line(1),
            obligation_line(2, held.any_sub),
            system_line(3, band="severe", breach=True),
            line(4, {"system_id": "sys_pay", "sub_control": held.any_sub}, {}, op="retire"),
            trailer(4, 2),
        ],
    )
    feed = FileFeed(snapshot, changes)
    pull_risk(held, PLATFORM, feed)
    assert held.risk_cursor() == "4"
    ask(held, held.any_sub)
    risk = held.list_exceptions(person(OLU))[0]["risk"]
    assert risk["band"] == "severe" and risk["breach_open"] is True
    assert risk["band_if_failed"] is None and risk["met"] is None
    # Read again, nothing new: nothing is written.
    assert pull_risk(held, PLATFORM, feed)["changes"].get("changed") is None


def test_a_snapshot_that_leaves_a_system_out_ends_it(held, snapshot, tmp_path):  # noqa: F811
    pull_risk(held, PLATFORM, FileFeed(snapshot))
    empty = write(tmp_path / "empty.jsonl", [trailer(9, 0)])
    assert held.sync_risk(PLATFORM, FileFeed(empty).snapshot(), snapshot=True)["ended"] == 2


def test_lines_of_another_feed_version_or_band_are_refused_whole(held):  # noqa: F811
    bad = system_line(1)
    for wrong in (
        bad | {"feed": "findings"},
        bad | {"v": 2},
        bad | {"record": bad["record"] | {"band": "catastrophic"}},
        bad | {"key": {"third_party": "ent_acme"}},  # a system's record under a third party
        bad | {"key": {"system_id": ""}},
    ):
        with pytest.raises(PallasError):
            held.sync_risk(PLATFORM, [wrong, trailer(1, 1)], snapshot=True)
    with pytest.raises(PallasError):  # incomplete
        held.sync_risk(PLATFORM, [bad, trailer(1, 2)], snapshot=True)
    assert held.risk_cursor() is None


def test_the_feed_is_listed_with_its_health(held, snapshot):  # noqa: F811
    feeds = {f["feed"]: f for f in held.list_feeds()["feeds"]}
    assert feeds["risk"]["publisher"] == "aletheia" and feeds["risk"]["stale"] is True
    pull_risk(held, PLATFORM, FileFeed(snapshot))
    feeds = {f["feed"]: f for f in held.list_feeds()["feeds"]}
    assert feeds["risk"]["stale"] is False and feeds["risk"]["cursor"] == "2"


def test_pallas_signs_in_to_aletheia_as_itself():
    assert aletheia_token({"PALLAS_ALETHEIA_TOKEN": "t"}) == "t"
    env = {
        "PALLAS_OIDC_ISSUER": "https://id.example.test",
        "PALLAS_NOMOS_CLIENT_ID": "pallas",
        "PALLAS_NOMOS_CLIENT_SECRET": "s",
    }
    assert callable(aletheia_token(env))  # the client it reads Nomos with
    with pytest.raises(PallasError):
        aletheia_token({"PALLAS_ALETHEIA_CLIENT_ID": "pallas"})


# --- tier evidence and third parties (STACK 30) ------------------------------------------

EVIDENCE = {
    "asserted": "tier_3",
    "suggests": "tier_1",
    "outages": 3,
    "since": "2026-11-20T15:02:11Z",
}
PARTY_FIGURES = {"currency": "GBP", "expected_loss": 182000.0, "expected_shortfall_95": 1240000.0}


def evidence_line(cursor, system="sys_pay", name="Payments", evidence=EVIDENCE):
    record = system_line(cursor)["record"] | {"name": name, "tier_evidence": evidence}
    return line(cursor, {"system_id": system}, record)


def party_line(cursor, party="ent_acme", figures=True, op="upsert", **over):
    record = {
        "kind": "third_party",
        "name": "Acme Payments Ltd",
        "active_risks": 5,
        "named": 1,
        "through_systems": 3,
        "through_subsidiaries": 1,
        "subsidiaries": ["ent_acme_eu"],
        "scopes": ["scp_finance", "scp_payments"],
        "band": "high",
        "breach_open": False,
    } | over
    if figures:
        record["figures"] = PARTY_FIGURES
    return line(cursor, {"third_party": party}, record if op == "upsert" else {}, op)


def supplier(service, key="acme", name="Acme Payments Ltd", call="tp"):
    d = service.draft_entity_change(
        agent("gia"),
        key=key,
        name=name,
        kind="third_party",
        set_facts={"contract_end": "2027-06-30"},
        rationale="On the contract.",
        idempotency_key=call,
    )
    service.commit_entity_change(person("gia"), d["entity_change_id"])
    return d["entity_id"]


def read(service, *lines):
    return service.sync_risk(PLATFORM, [*lines, trailer(len(lines), len(lines))], snapshot=True)


def test_tier_evidence_is_kept_and_shown_to_governance_and_changes_nothing(held):  # noqa: F811
    assert held.list_tier_evidence(person("gia"))["systems"] == []
    tiers = held.list_criticality_tiers()
    read(
        held,
        evidence_line(1),
        evidence_line(
            2, "sys_hr", "People", EVIDENCE | {"asserted": "tier_1", "suggests": "tier_3"}
        ),
        evidence_line(3, "sys_wiki", "Wiki", None),  # nothing to say of it
    )
    shown = held.list_tier_evidence(person("gia"))
    assert shown["stale"] is False
    assert [x["system_id"] for x in shown["systems"]] == ["sys_hr", "sys_pay"]
    assert shown["systems"][1] == {"system_id": "sys_pay", "name": "Payments", **EVIDENCE}
    assert held.list_tier_evidence(person(OLU))["systems"] == []  # an owner is not shown it here
    assert held.list_criticality_tiers() == tiers
    # Asserting again clears it in Aletheia, and so here.
    held.sync_risk(PLATFORM, [evidence_line(4, evidence=None)], snapshot=False)
    assert [x["system_id"] for x in held.list_tier_evidence(person("gia"))["systems"]] == ["sys_hr"]


def test_a_system_record_without_tier_evidence_says_nothing_of_its_tier(held, snapshot):  # noqa: F811
    pull_risk(held, PLATFORM, FileFeed(snapshot))  # a publisher that does not send the field
    assert held.list_tier_evidence(person("gia"))["systems"] == []


def test_what_is_at_stake_at_a_third_party_is_kept_against_the_register(held):  # noqa: F811
    acme = supplier(held)
    other = supplier(held, "globex", "Globex GmbH", "tp2")
    [before] = [e for e in held.list_entities(person("gia"), "third_party") if e["id"] == acme]
    assert before["risk"]["known"] is False and "band" not in before["risk"]
    assert before["risk"]["stale"] is True and "active_risks" not in before["risk"]

    out = read(held, system_line(1), party_line(2, acme))
    assert out["new"] == 2
    parties = {e["id"]: e for e in held.list_entities(person("gia"), "third_party")}
    risk = parties[acme]["risk"]
    assert risk["known"] and risk["band"] == "high" and risk["breach_open"] is False
    assert (risk["active_risks"], risk["named"], risk["through_systems"]) == (5, 1, 3)
    assert risk["through_subsidiaries"] == 1 and risk["subsidiaries"] == ["ent_acme_eu"]
    assert risk["figures"] == PARTY_FIGURES and risk["stale"] is False
    assert parties[other]["risk"]["known"] is False  # nothing sent is not "no risk"
    # Nothing held about the third party changed, and the system's record is as it was.
    assert {k: v for k, v in parties[acme].items() if k != "risk"} == {
        k: v for k, v in before.items() if k != "risk"
    }
    ask(held, held.any_sub)
    assert held.list_exceptions(person(OLU))[0]["risk"]["band"] == "medium"


def test_a_third_partys_figures_are_shown_only_where_aletheia_sent_them(held):  # noqa: F811
    acme = supplier(held)
    read(held, party_line(1, acme, figures=False, band=None, active_risks=0, named=0,
                          through_systems=0, through_subsidiaries=0, subsidiaries=[], scopes=[]))  # fmt: skip
    [party] = held.list_entities(person("gia"), "third_party")
    assert party["risk"]["known"] and party["risk"]["figures"] is None
    assert party["risk"]["band"] is None and party["risk"]["active_risks"] == 0


def test_a_change_to_a_third_party_shows_what_is_at_stake_where_it_is_committed(held):  # noqa: F811
    acme = supplier(held)
    read(held, party_line(1, acme, breach_open=True))
    new = held.draft_entity_change(
        agent("gia"), key="initech", name="Initech", kind="third_party",
        rationale="New.", idempotency_key="n",
    )  # fmt: skip
    renew = held.draft_entity_change(
        agent("gia"), entity_id=acme, set_facts={"contract_end": "2028-06-30"},
        rationale="Renewed for a year.", idempotency_key="r",
    )  # fmt: skip
    waiting = {c["id"]: c for c in held.list_entity_changes(person("gia"))}
    assert "risk" not in waiting[new["entity_change_id"]]  # not in the register yet
    risk = waiting[renew["entity_change_id"]]["risk"]
    assert risk["band"] == "high" and risk["breach_open"] is True and risk["active_risks"] == 5
    assert risk["figures"]["expected_loss"] == 182000.0
    # As read when shown, not as drafted.
    held.sync_risk(PLATFORM, [party_line(2, acme, band="severe")], snapshot=False)
    [again] = [c for c in held.list_entity_changes(person("gia")) if c["id"] == renew["entity_change_id"]]  # fmt: skip
    assert again["risk"]["band"] == "severe"
    held.commit_entity_change(person("gia"), renew["entity_change_id"])
    [party] = held.list_entities(person("gia"), "third_party")
    assert party["facts"]["contract_end"]["value"] == "2028-06-30"
    assert party["risk"]["band"] == "severe"


def test_an_ended_third_partys_record_is_retired(held):  # noqa: F811
    acme = supplier(held)
    read(held, system_line(1), party_line(2, acme))
    out = held.sync_risk(PLATFORM, [party_line(3, acme, op="retire")], snapshot=False)
    assert out["ended"] == 1 and held.risk_cursor() == "3"
    [party] = held.list_entities(person("gia"), "third_party")
    assert party["risk"]["known"] is False
    ask(held, held.any_sub)
    assert held.list_exceptions(person(OLU))[0]["risk"]["known"] is True  # the system's stays


def test_a_kind_pallas_does_not_know_is_passed_over_and_the_rest_is_read(held):  # noqa: F811
    scope = line(2, {"scope_id": "scp_pay"}, {"kind": "scope", "band": "catastrophic"})
    gone = line(3, {"scope_id": "scp_old"}, {}, op="retire")
    out = held.sync_risk(PLATFORM, [system_line(1), scope, gone, trailer(3, 3)], snapshot=True)
    assert out["read"] == 3 and out["new"] == 1 and held.risk_cursor() == "3"
    # In the changes too, and the cursor still moves past it.
    out = held.sync_risk(PLATFORM, [scope | {"cursor": "4"}], snapshot=False)
    assert out["cursor"] == "4" and out.get("new") is None
    with pytest.raises(PallasError):  # a third party's record under a system's key
        read(held, line(1, {"system_id": "sys_pay"}, party_line(1)["record"]))
    with pytest.raises(PallasError):  # a band Aletheia does not define
        read(held, party_line(1, band="elevated"))
