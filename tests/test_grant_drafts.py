"""Role grants and the tiers' wording, drafted by an agent and committed by a
person (STACK 24)."""

import pytest

from pallas import authority
from pallas.model import PallasError
from pallas.tiersvc import STARTING, STARTING_RULES
from tests.conftest import agent, person


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def roles(service, who):
    with service.store.reader() as r:
        return authority.roles(r, who)


def test_an_agent_drafts_a_role_grant_and_only_a_person_in_governance_commits_it(service):
    with refused("not_permitted_for_tier"):  # an agent for someone outside governance
        service.draft_role_grant(agent("eve"), "omar", "audit", rationale="r", idempotency_key="x")
    with refused("invalid_input"):
        service.draft_role_grant(agent("gia"), "omar", "root", rationale="r", idempotency_key="y")

    d = service.draft_role_grant(
        agent("gia"), "omar", "audit", rationale="Joins internal audit", idempotency_key="g1"
    )
    assert d["shows"] == {"roles_before": [], "roles_after": ["audit"]}
    assert d["link"].endswith(f"/approvals#role-grant-{d['role_grant_id']}")
    again = service.draft_role_grant(
        agent("gia"), "omar", "audit", rationale="Joins internal audit", idempotency_key="g1"
    )
    assert again["role_grant_id"] == d["role_grant_id"]  # the same call twice drafts once
    assert "audit" not in roles(service, "omar")  # nothing changes yet

    [waiting] = service.list_my_actions(person("gia"))["role_grants_to_commit"]
    assert waiting["role_grant_id"] == d["role_grant_id"] and not waiting["stale"]
    assert service.list_role_grant_drafts(person("eve")) == []

    with refused("not_permitted_for_tier"):  # the agent cannot commit its own draft
        service.commit_role_grant(agent("gia"), d["role_grant_id"])
    with refused("not_permitted_for_tier"):  # nor a person outside governance
        service.commit_role_grant(person("eve"), d["role_grant_id"])
    done = service.commit_role_grant(person("gia"), d["role_grant_id"])
    assert done["state"] == "committed" and done["roles"] == ["audit"]
    assert "audit" in roles(service, "omar")
    with refused("conflict"):
        service.commit_role_grant(person("gia"), d["role_grant_id"])
    with refused("conflict"):  # a role already held is not drafted again
        service.draft_role_grant(agent("gia"), "omar", "audit", rationale="r", idempotency_key="g2")


def test_a_role_grant_overtaken_by_a_direct_grant_cannot_be_committed_and_can_be_declined(
    service,
):
    d = service.draft_role_grant(agent("gia"), "omar", "audit", rationale="r", idempotency_key="g")
    service.grant_role(person("gia"), "omar", "audit", "Done directly", "direct")
    [waiting] = service.list_role_grant_drafts(person("gia"))
    assert waiting["stale"]
    with refused("stale_draft"):
        service.commit_role_grant(person("gia"), d["role_grant_id"])
    assert service.decline_role_grant(person("gia"), d["role_grant_id"])["state"] == "declined"
    assert service.list_role_grant_drafts(person("gia")) == []


def test_an_agent_drafts_the_tiers_wording_and_a_person_commits_it_into_the_feed(service):
    with refused("invalid_input"):  # the first time, all three
        service.draft_tiers(
            agent("gia"), definitions={"tier_1": "x"}, rationale="r", idempotency_key="one"
        )
    with refused("not_permitted_for_tier"):
        service.draft_tiers(
            agent("eve"), definitions=STARTING, rationale="r", idempotency_key="eve"
        )
    d = service.draft_tiers(
        agent("gia"),
        definitions=dict(STARTING),
        rules=STARTING_RULES,
        rationale="As DESIGN 4.4 has them",
        idempotency_key="t1",
    )
    assert [t["before"] for t in d["shows"]["tiers"]] == [None, None, None]
    assert d["link"].endswith(f"/approvals#tiers-draft-{d['tiers_draft_id']}")
    assert service.list_criticality_tiers()["confirmed"] is False  # nothing changes yet
    [waiting] = service.list_my_actions(person("gia"))["tier_wording_to_commit"]
    assert waiting["tiers_draft_id"] == d["tiers_draft_id"]

    with refused("not_permitted_for_tier"):
        service.commit_tiers(agent("gia"), d["tiers_draft_id"])
    done = service.commit_tiers(person("gia"), d["tiers_draft_id"])
    assert [c["version"] for c in done["changed"]] == [1, 1, 1]
    assert service.list_criticality_tiers()["confirmed"] is True
    changes = service.criticality_tiers_changes("0")
    body = [x for x in changes if x["type"] == "change"]
    assert [x["record"]["tier"] for x in body] == ["tier_1", "tier_2", "tier_3"]

    # A change to one tier shows that tier before and after.
    two = service.draft_tiers(
        agent("gia"),
        definitions={"tier_3": "Anything else."},
        rationale="Plainer",
        idempotency_key="t2",
    )
    [only] = two["shows"]["tiers"]
    assert only["tier"] == "tier_3" and only["before"]["definition"] == STARTING["tier_3"]
    assert only["after"]["definition"] == "Anything else." and only["version"] == 2


def test_tiers_wording_overtaken_by_another_change_cannot_be_committed(service):
    service.set_criticality_tiers(
        person("gia"),
        definitions=dict(STARTING),
        rules=STARTING_RULES,
        rationale="r",
        idempotency_key="first",
    )
    d = service.draft_tiers(
        agent("gia"), definitions={"tier_3": "A."}, rationale="r", idempotency_key="a"
    )
    service.set_criticality_tiers(
        person("gia"), definitions={"tier_3": "B."}, rationale="r", idempotency_key="b"
    )
    [waiting] = service.list_tier_drafts(person("gia"))
    assert waiting["stale"]
    with refused("stale_draft"):
        service.commit_tiers(person("gia"), d["tiers_draft_id"])
    assert service.decline_tiers(person("gia"), d["tiers_draft_id"])["state"] == "declined"
