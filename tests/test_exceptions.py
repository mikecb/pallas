"""Exceptions to expected controls (DESIGN 5.4; TOOLS 2.6, 3.5)."""

from datetime import timedelta

import pytest

from pallas.model import PallasError, Principal
from tests.conftest import agent, person
from tests.test_controls import A, activate, adopt
from tests.test_expected import add_sub, estate  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)

OLU = "olu@example.com"  # owns sys_pay in the catalog


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


@pytest.fixture
def held(estate):  # noqa: F811
    adopt(estate, A)
    return estate


def ask(service, sub, until="2027-03-31", who=None, call="ask"):
    return service.request_exception(
        who or agent(OLU),
        "sys_pay",
        sub,
        reason="The old engine cannot use external keys.",
        instead="Access limited to two named operators.",
        until=until,
        rationale="Replacement is due in March.",
        idempotency_key=call,
    )


def decide(service, exception_id, decision="grant", until=None, call="d"):
    d = service.draft_exception_decision(
        agent("dana"),
        exception_id,
        decision=decision,
        until=until,
        rationale="Agreed, with the operators named.",
        idempotency_key=call,
    )
    return service.commit_exception_decision(person("dana"), d["decision_id"])


def row(service, sub, principal=None):
    out = service.list_expected_controls("sys_pay", principal=principal)["expected_controls"]
    return next(x for x in out if x["sub_control"]["id"] == sub)


def test_only_the_systems_owner_asks_and_only_for_what_is_expected(held):
    with refused("not_permitted_for_tier"):
        ask(held, held.any_sub, who=agent("dana"))
    with refused("invalid_input"):  # not expected of Payments
        ask(held, held.db_sub)
    with refused("invalid_input"):  # an exception has an end, within the limit
        ask(held, held.any_sub, until="2028-01-01")
    out = ask(held, held.any_sub)
    assert out["state"] == "requested" and out["decided_by"] == "dana"
    assert out["latest_until"] == "2027-12-01"
    with refused("conflict"):
        ask(held, held.any_sub, call="again")


def test_the_controls_owner_grants_in_person_and_the_control_stays_expected(held):
    eid = ask(held, held.any_sub)["exception_id"]
    assert held.list_my_actions(person("dana"))["exceptions_to_decide"][0]["exception_id"] == eid
    with refused("not_permitted_for_tier"):  # the requester cannot decide
        held.draft_exception_decision(
            agent(OLU), eid, decision="grant", rationale="r", idempotency_key="x"
        )
    with refused("invalid_input"):  # never longer than asked
        held.draft_exception_decision(
            agent("dana"),
            eid,
            decision="grant",
            until="2027-06-30",
            rationale="r",
            idempotency_key="y",
        )
    d = held.draft_exception_decision(
        agent("dana"),
        eid,
        decision="grant",
        until="2027-02-28",
        rationale="Shorter",
        idempotency_key="g",
    )
    assert (
        held.list_my_actions(person("dana"))["exception_decisions_to_commit"][0]["decision_id"]
        == (d["decision_id"])
    )
    with refused("not_permitted_for_tier"):  # an agent drafts; a person commits
        held.commit_exception_decision(agent("dana"), d["decision_id"])
    done = held.commit_exception_decision(person("dana"), d["decision_id"])
    assert done["state"] == "granted" and done["until"] == "2027-02-28"

    excepted = row(held, held.any_sub, person("dana"))
    assert excepted["exception"] == {
        "id": eid,
        "until": "2027-02-28",
        "instead": "Access limited to two named operators.",
        "granted_by": {"email": "dana", "person": None},
        "granted_on": "2026-12-01",
    }
    # To anyone without a part in it, only that it is excepted and until when.
    assert row(held, held.any_sub, person("eve"))["exception"] == {
        "id": eid,
        "until": "2027-02-28",
        "withheld": True,
    }
    assert held.list_exceptions(person("eve")) == []
    assert [x["id"] for x in held.list_exceptions(agent(OLU))] == [eid]
    assert held.get_system("sys_pay")["expected_controls"]["excepted"] == 1

    changes = held.expected_controls_changes("0")
    last = changes[-2]
    assert (last["op"], last["cause"]["kind"]) == ("changed", "exception")
    assert last["record"]["exception"]["id"] == eid


def test_where_one_person_owns_both_the_governance_function_decides(held):
    activate(held, "cc_ac-2", OLU)
    sub = add_sub(held, "cc_ac-2", "Rights are the least needed.", owner=OLU)
    out = ask(held, sub, who=Principal(id=OLU, human=True), call="own")
    assert out["decided_by"] == "role:governance"


def test_an_exception_lapses_on_its_own_after_its_end(held):
    eid = ask(held, held.any_sub, until="2026-12-10")["exception_id"]
    decide(held, eid)
    assert held.list_my_actions(agent(OLU))["exceptions_ending_soon"][0]["exception_id"] == eid
    held.store.clock.now += timedelta(days=10)
    assert row(held, held.any_sub)["exception"] is not None  # still the last day
    held.store.clock.now += timedelta(days=1)
    lines = held.expected_controls_snapshot()  # a reader is never told of a lapsed one
    assert lines[1]["exception"] is None
    assert held.list_exceptions(agent(OLU))[0]["state"] == "lapsed"
    last = held.expected_controls_changes("0")[-2]
    assert last["cause"] == {"kind": "exception", "detail": "1 exceptions lapsed"}
    assert held.lapse_exceptions() == {"lapsed": []}


def test_refused_shortened_withdrawn(held):
    eid = ask(held, held.any_sub)["exception_id"]
    decide(held, eid, "refuse", call="r")
    assert held.list_exceptions(agent(OLU))[0]["state"] == "refused"
    assert row(held, held.any_sub)["exception"] is None

    eid = ask(held, held.any_sub, call="ask2")["exception_id"]
    decide(held, eid, call="g")
    with refused("invalid_input"):  # shortening means an earlier end
        decide(held, eid, "shorten", until="2027-03-31", call="s0")
    decide(held, eid, "shorten", until="2027-01-15", call="s")
    assert row(held, held.any_sub)["exception"]["until"] == "2027-01-15"
    with refused("not_permitted_for_tier"):
        held.withdraw_exception(person("dana"), eid, rationale="r", idempotency_key="w0")
    held.withdraw_exception(agent(OLU), eid, rationale="Replaced early", idempotency_key="w")
    assert row(held, held.any_sub)["exception"] is None


def test_a_draft_overtaken_by_another_decision_cannot_be_committed(held):
    eid = ask(held, held.any_sub)["exception_id"]
    one = held.draft_exception_decision(
        agent("dana"), eid, decision="grant", rationale="r", idempotency_key="1"
    )
    two = held.draft_exception_decision(
        agent("dana"), eid, decision="refuse", rationale="r", idempotency_key="2"
    )
    held.commit_exception_decision(person("dana"), one["decision_id"])
    assert [d["stale"] for d in held.list_exception_decisions(person("dana"))] == [True]
    with refused("stale_draft"):
        held.commit_exception_decision(person("dana"), two["decision_id"])
    held.decline_exception_decision(person("dana"), two["decision_id"])


def test_what_if_an_exception_were_granted(held):
    out = held.what_if(
        [
            {
                "type": "grant_exception",
                "system_id": "sys_pay",
                "sub_control_id": held.any_sub,
                "until": "2027-01-31",
            }
        ]
    )
    [pay] = out["systems"]
    assert pay["changed"] == [held.any_sub] and not pay["gained"] and not pay["lost"]
