"""The criticality tiers and their feed (DESIGN 4.4; FEEDS 4)."""

from datetime import timedelta

import pytest

from pallas.model import PallasError
from pallas.tiersvc import STARTING, STARTING_RULES
from tests.conftest import agent, person


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def confirm(service, call="c", **kw):
    args = {"definitions": dict(STARTING), "rules": STARTING_RULES} | kw
    return service.set_criticality_tiers(
        person("gia"), rationale="As DESIGN 4.4 has them", idempotency_key=call, **args
    )


def records(lines):
    return [{k: v for k, v in x.items() if k != "type"} for x in lines[1:-1]]


def test_nothing_is_published_until_a_person_in_governance_confirms_the_wording(service):
    shown = service.list_criticality_tiers()
    assert shown["confirmed"] is False
    assert [t["definition"] for t in shown["tiers"]] == list(STARTING.values())
    assert records(service.criticality_tiers_snapshot()) == []

    with refused("not_permitted_for_tier"):  # an agent never changes them
        service.set_criticality_tiers(
            agent("gia"), definitions=STARTING, rationale="r", idempotency_key="a"
        )
    with refused("not_permitted_for_tier"):  # nor a person outside governance
        service.set_criticality_tiers(
            person("eve"), definitions=STARTING, rationale="r", idempotency_key="e"
        )
    with refused("invalid_input"):  # the first time, all three
        service.set_criticality_tiers(
            person("gia"),
            definitions={"tier_1": "x"},
            rationale="r",
            idempotency_key="one",
        )

    out = confirm(service)
    assert [c["version"] for c in out["changed"]] == [1, 1, 1]
    assert confirm(service) == out  # the same call twice does it once
    lines = service.criticality_tiers_snapshot()
    assert lines[0]["feed"] == "criticality-tiers" and lines[0]["kind"] == "snapshot"
    [one, two, three] = records(lines)
    assert one == {
        "tier": "tier_1",
        "rank": 1,
        "definition": STARTING["tier_1"],
        "rules": STARTING_RULES,
        "version": 1,
        "effective_from": "2026-12-01",
        "since_cursor": lines[0]["cursor"],
    }
    assert (two["rank"], three["rank"]) == (2, 3)
    assert lines[-1] == {"type": "end", "cursor": lines[0]["cursor"], "count": 3, "more": False}


def test_a_change_raises_the_version_of_each_tier_it_touches(service):
    confirm(service)
    before = service.criticality_tiers_snapshot()
    service.set_criticality_tiers(
        person("gia"),
        definitions={"tier_2": "Its failure would hurt for more than a day."},
        rationale="Plainer",
        idempotency_key="t2",
    )
    now = {r["tier"]: r for r in records(service.criticality_tiers_snapshot())}
    assert [now[t]["version"] for t in ("tier_1", "tier_2", "tier_3")] == [1, 2, 1]
    with refused("invalid_input"):
        service.set_criticality_tiers(
            person("gia"),
            definitions={"tier_2": "Its failure  would hurt for more than a day."},
            rationale="Same words",
            idempotency_key="same",
        )
    # The rules are on every tier, so changing them changes all three.
    service.set_criticality_tiers(
        person("gia"), rules=["The highest tier wins."], rationale="Shorter", idempotency_key="r"
    )
    now = {r["tier"]: r for r in records(service.criticality_tiers_snapshot())}
    assert [now[t]["version"] for t in ("tier_1", "tier_2", "tier_3")] == [2, 3, 2]
    assert now["tier_3"]["rules"] == ["The highest tier wins."]

    changes = service.criticality_tiers_changes(before[0]["cursor"])
    body = changes[1:-1]
    assert {x["op"] for x in body} == {"changed"}
    assert [(x["record"]["tier"], x["record"]["version"]) for x in body] == [
        ("tier_2", 2),
        ("tier_1", 2),
        ("tier_2", 3),
        ("tier_3", 2),
    ]
    assert changes[-1] == {
        "type": "end",
        "cursor": body[-1]["cursor"],
        "count": 4,
        "more": False,
    }
    # The snapshot before and the changes after it make the snapshot now.
    replay = {r["tier"]: r for r in records(before)}
    for x in body:
        replay[x["record"]["tier"]] = x["record"]
    assert replay == now
    paged = service.criticality_tiers_changes(before[0]["cursor"], limit=1)
    assert len(paged) == 3 and paged[-1]["more"] is True


def test_wording_can_be_confirmed_now_to_take_effect_later(service):
    confirm(service)
    service.set_criticality_tiers(
        person("gia"),
        definitions={"tier_3": "Anything else."},
        effective_from="2027-01-01",
        rationale="From the new year",
        idempotency_key="later",
    )
    shown = service.list_criticality_tiers()
    assert shown["tiers"][2]["definition"] == STARTING["tier_3"]
    assert [(p["tier"], p["version"]) for p in shown["pending"]] == [("tier_3", 2)]
    with refused("invalid_input"):  # never before what is already confirmed
        service.set_criticality_tiers(
            person("gia"),
            definitions={"tier_1": "Sooner."},
            rationale="r",
            idempotency_key="sooner",
        )
    with refused("invalid_input"):
        confirm(service, call="past", effective_from="2020-01-01")
    service.store.clock.now += timedelta(days=40)
    assert service.list_criticality_tiers()["tiers"][2]["definition"] == "Anything else."
    assert service.list_criticality_tiers()["pending"] == []
