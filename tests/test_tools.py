"""The tool interface, called the way an agent calls it (TOOLS.md)."""

import asyncio
import json
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from pallas.model import Principal
from pallas.tools import JOB_TOOLS, ROLE_TOOLS, TIERS, build_server, tools_for_role
from tests.conftest import TEST_DSN, agent
from tests.oscal_fixture import catalog as fixture
from tests.oscal_fixture import other
from tests.test_controls import ingest

B1 = "req_outcomes_3_id.am-01"


def tool(server, name, **args):
    async def go():
        return await server.call_tool(name, args)

    result = asyncio.run(go())
    content = result[0] if isinstance(result, tuple) else result
    content = getattr(content, "content", content)
    return json.loads(content[0].text)


def refused(server, name, code, **args):
    with pytest.raises(Exception, match=f"^(Error executing tool {name}: )?{code}: ") as e:
        tool(server, name, **args)
    return str(e.value)


@pytest.fixture
def servers(service):
    """gia is in the governance function; dana will own a control; mapper is
    someone's agent with no role."""
    ingest(service, fixture(), "a")
    ingest(service, other(), "b", key="outcomes", name="Outcomes")
    service.seed_controls(agent("gia"), "src_example_1.0", "Start from A", "seed")
    return {who: build_server(service, Principal(id=who)) for who in ("gia", "dana", "mapper")}


def test_every_tool_is_listed_described_and_has_a_tier(servers):
    tools = asyncio.run(servers["gia"].list_tools())
    assert {t.name for t in tools} == set(TIERS) - JOB_TOOLS - ROLE_TOOLS
    assert all(t.description and len(t.description) > 40 for t in tools)
    for t in tools:
        if TIERS[t.name] != "read":
            assert {"rationale", "idempotency_key"} <= set(t.input_schema["required"]), t.name
        # Who is calling comes from the connection, never from an argument.
        assert not {"principal", "as", "user", "owner_id"} & set(t.input_schema["properties"])


def test_whoami_and_what_is_waiting(servers):
    me = tool(servers["gia"], "whoami")
    assert (me["id"], me["human"], me["roles"]) == ("gia", False, ["governance"])
    assert tool(servers["mapper"], "whoami")["roles"] == []
    waiting = tool(servers["gia"], "list_my_actions")
    assert waiting["count"] == 0 and waiting["proposals_to_decide"] == []


def test_reading_sources_and_requirements(servers):
    s = servers["mapper"]
    sources = tool(s, "list_sources")["items"]
    assert [x["id"] for x in sources] == ["src_example_1.0", "src_outcomes_3"]

    top = tool(s, "get_source", source_id="src_example_1.0")
    assert [(o["ref"], o["children"]) for o in top["outline"]] == [("AC", 2)]
    full = tool(s, "get_source", source_id="src_example_1.0", full_outline=True)
    assert len(full["outline"]) == 5

    q = tool(s, "get_requirement", requirement_id="req_example_1.0_ac-1")
    assert q["untrusted_text"].startswith("a. Require approval")
    assert [c["ref"] for c in q["children"]] == ["AC-1(1)", "AC-1(2)"]
    refused(s, "get_requirement", "not_found", requirement_id="req_missing")


def test_the_past_can_be_asked_for_and_a_bad_date_is_refused(servers):
    s = servers["mapper"]
    assert tool(s, "list_sources", known_at="2020-01-01")["items"] == []
    assert tool(s, "list_sources", known_at="2100-01-01T00:00:00+00:00")["items"] != []
    message = refused(s, "list_sources", "invalid_input", as_of="last tuesday")
    assert "as_of" in message


def test_search_finds_requirements_and_controls(servers):
    found = tool(servers["mapper"], "search", query="approve new accounts")
    kinds = {i["kind"] for i in found["items"]}
    assert {"requirement", "common_control"} <= kinds
    assert any(i["id"] == B1 for i in found["items"])
    only = tool(servers["mapper"], "search", query="accounts", kinds=["common_control"])
    assert {i["kind"] for i in only["items"]} == {"common_control"}


def test_an_agent_maps_a_requirement_from_candidates(servers):
    s = servers["mapper"]
    found = tool(s, "find_mapping_candidates", requirement_id=B1)
    top = found["candidates"][0]["common_control_id"]
    assert top == "cc_ac-1"
    result = tool(
        s,
        "propose_mapping",
        requirement_id=B1,
        common_control_id=top,
        relationship="subset_of",
        confidence=0.8,
        rationale="Approval of new accounts is part of account management.",
        idempotency_key="job:map:1",
    )
    assert result["outcome"] == "applied" and result["ledger_ref"]
    refs = [m["ref"] for m in tool(s, "get_control", control_id="cc_ac-1")["mappings"]]
    assert refs == ["AC-1", "AC-1(1)", "ID.AM-01"]
    again = tool(s, "find_mapping_candidates", requirement_id=B1)
    assert [m["common_control_id"] for m in again["already_mapped"]] == ["cc_ac-1"]
    refused(
        s,
        "propose_mapping",
        "invalid_input",
        requirement_id=B1,
        common_control_id="cc_ac-1",
        rationale="r",
        idempotency_key="k",
    )


def test_a_change_to_a_control_is_proposed_by_one_and_decided_by_another(servers):
    change = {"type": "activate", "common_control_id": "cc_ac-1", "owner": "dana"}
    p = tool(
        servers["mapper"],
        "propose_control",
        change=change,
        rationale="An adopted source will map here.",
        idempotency_key="p1",
    )
    assert p["outcome"] == "proposed" and p["decided_by"] == "role:governance"

    # It waits on governance, not on its proposer or the future owner.
    assert tool(servers["mapper"], "list_my_actions")["count"] == 0
    assert tool(servers["dana"], "list_my_actions")["count"] == 0
    [waiting] = tool(servers["gia"], "list_my_actions")["proposals_to_decide"]
    assert waiting["summary"] == "Activate cc_ac-1 with owner dana"
    assert tool(servers["mapper"], "get_proposal", proposal_id=p["proposal_id"])["state"] == "open"

    args = {"proposal_id": p["proposal_id"], "decision": "accept", "rationale": "Agreed"}
    refused(
        servers["mapper"], "decide_proposal", "not_permitted_for_tier", idempotency_key="d0", **args
    )
    done = tool(servers["gia"], "decide_proposal", idempotency_key="d1", **args)
    assert done["state"] == "accepted"
    assert tool(servers["dana"], "whoami")["owns"] == {"common_controls": ["cc_ac-1"]}

    # From now on changes to that control wait on its owner.
    reword = {"type": "add_sub_control", "common_control_id": "cc_ac-1"}
    reword |= {"statement": "New accounts are approved.", "control_type": "preventive"}
    p2 = tool(
        servers["mapper"], "propose_control", change=reword, rationale="r", idempotency_key="p2"
    )
    assert p2["decided_by"] == "dana"
    assert tool(servers["dana"], "list_my_actions")["count"] == 1
    assert tool(servers["gia"], "list_my_actions")["count"] == 0


def test_a_platform_agent_is_offered_only_its_roles_tools(service, servers):
    p = tool(
        servers["mapper"],
        "propose_control",
        change={"type": "activate", "common_control_id": "cc_ac-2", "owner": "omar"},
        rationale="r",
        idempotency_key="p1",
    )
    job_id = service.create_job(agent("gia"), "mapping", "Map these.", {"item_ids": [B1]}, "j1")[
        "job_id"
    ]
    service.start_job(job_id)
    job = build_server(service, service.principal_for_job(job_id))
    names = {t.name for t in asyncio.run(job.list_tools())}
    assert names == tools_for_role("mapping")
    assert {"get_job", "complete_job", "propose_mapping"} <= names
    # Nothing that decides, drafts, or belongs to a person.
    assert not names & {
        "decide_proposal",
        "draft_document_approval",
        "list_my_actions",
        "record_review",
    }
    with pytest.raises(Exception, match="Unknown tool"):
        tool(
            job,
            "decide_proposal",
            proposal_id=p["proposal_id"],
            decision="accept",
            rationale="r",
            idempotency_key="d",
        )
    assert tool(job, "get_job")["items"][0]["requirement_id"] == B1


def test_an_unexpected_failure_does_not_leak_its_details(service, servers, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("password=hunter2 at 10.0.0.5")

    monkeypatch.setattr(service, "get_control", broken)
    server = build_server(service, Principal(id="mapper"))
    with pytest.raises(Exception) as e:  # noqa: B017 - whatever the SDK raises
        tool(server, "get_control", control_id="cc_ac-1")
    assert "hunter2" not in str(e.value) and "10.0.0.5" not in str(e.value)


def test_the_server_speaks_mcp_over_stdio(servers):
    """A real client, a real subprocess: the way Claude Code connects."""
    env = os.environ | {
        "PALLAS_DATABASE_URL": TEST_DSN,
        "PALLAS_PRINCIPAL": "gia",
        "PALLAS_EMBEDDER": "hashing",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "pallas.cli", "serve"], env=env
    )

    async def go():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                me = await session.call_tool("whoami", {})
                return {t.name for t in listed.tools}, json.loads(me.content[0].text)

    names, me = asyncio.run(asyncio.wait_for(go(), 60))
    assert names == set(TIERS) - JOB_TOOLS - ROLE_TOOLS
    assert me["id"] == "gia" and me["roles"] == ["governance"]


# --- documents ---------------------------------------------------------------------------

POLICY = "# Access Policy\n\n[S] Access to production requires multi-factor authentication.\n"
PDOC = "doc_pol_access_policy"


def test_a_policy_goes_from_proposal_to_published_through_the_tools(service, servers):
    writer, gia = servers["mapper"], servers["gia"]
    olga, anton = (build_server(service, Principal(id=w)) for w in ("olga", "anton"))
    service.import_people(
        agent("gia"), [{"email": "dana", "unit": "Engineering", "manager": "olga"}], "Sync", "ppl"
    )
    new = {"kind": "policy", "key": "ACC", "title": "Access Policy", "owner": "olga"}
    p = tool(
        writer,
        "propose_document_change",
        new=new | {"approver": "anton"},
        markdown=POLICY,
        rationale="We have none.",
        idempotency_key="n1",
    )
    assert p["outcome"] == "proposed" and p["decided_by"] == "role:governance"
    assert (
        "the policy 'Access Policy'"
        in tool(gia, "list_my_actions")["proposals_to_decide"][0]["summary"]
    )
    tool(
        gia,
        "decide_proposal",
        proposal_id=p["proposal_id"],
        decision="accept",
        rationale="Yes",
        idempotency_key="d1",
    )

    # The owner's agent sees the draft; a bystander's does not.
    assert "draft" in tool(olga, "get_document", document_id=PDOC)
    assert "draft" not in tool(servers["dana"], "get_document", document_id=PDOC)
    diff = tool(
        olga, "compare_document_versions", document_id=PDOC, from_version=0, to_version="draft"
    )
    assert len(diff["added"]) == 1 and diff["asks_audience_again"]

    # Only the approver's agent may prepare the approval, and no agent commits it.
    args = {"document_id": PDOC, "rationale": "Ready", "idempotency_key": "a1"}
    refused(olga, "draft_document_approval", "not_permitted_for_tier", **args)
    a = tool(anton, "draft_document_approval", **args)
    assert a["commit"] == f"pallas approve {a['approval_id']} --as anton"
    assert (
        tool(anton, "list_my_actions")["approvals_to_commit"][0]["approval_id"] == a["approval_id"]
    )
    assert tool(olga, "get_document", document_id=PDOC)["state"] == "draft"
    service.commit_approval(Principal(id="anton", human=True), a["approval_id"])

    doc = tool(servers["dana"], "get_document", document_id=PDOC)
    assert doc["state"] == "published"
    assert doc["text"]["statements"][0]["written"] == "[S-ACC-001]"
    assert [d["id"] for d in tool(writer, "list_documents", state="published")["items"]] == [PDOC]

    # dana is asked to accept it, and dana's agent cannot do that for them.
    assert tool(servers["dana"], "list_my_acknowledgements")["count"] == 1
    assert tool(servers["dana"], "list_my_actions")["documents_to_accept"][0]["document_id"] == PDOC
    assert "acknowledge" not in TIERS and "commit_approval" not in TIERS
    status = tool(olga, "get_acknowledgement_status", document_id=PDOC)
    assert (status["asked"], status["accepted"], status["not_yet_accepted"]) == (1, 0, ["dana"])

    # A statement maps to a control, and the gap closes.
    assert tool(writer, "list_gaps")["counts"]["statements_unmapped"] == 1
    found = tool(writer, "find_mapping_candidates", statement_id="stm_ACC_001")
    assert found["statement_id"] == "stm_ACC_001"
    refused(writer, "find_mapping_candidates", "invalid_input")
    m = tool(
        writer,
        "propose_mapping",
        statement_id="stm_ACC_001",
        common_control_id="cc_ac-1",
        relationship="subset_of",
        rationale="MFA is part of account management.",
        idempotency_key="sm1",
    )
    assert m["outcome"] == "proposed"
    tool(
        gia,
        "decide_proposal",
        proposal_id=m["proposal_id"],
        decision="accept",
        rationale="ok",
        idempotency_key="sd1",
    )
    assert tool(writer, "list_gaps", document_id=PDOC)["counts"]["statements_unmapped"] == 0

    refused(
        servers["dana"],
        "record_review",
        "not_permitted_for_tier",
        document_id=PDOC,
        outcome="no_change",
        rationale="r",
        idempotency_key="r0",
    )
    done = tool(
        olga,
        "record_review",
        document_id=PDOC,
        outcome="no_change",
        rationale="Still right",
        idempotency_key="r1",
    )
    assert done["outcome"] == "no_change"


def test_a_procedure_is_indexed_through_the_tools(servers):
    reg = tool(
        servers["dana"],
        "register_document",
        document={
            "kind": "procedure",
            "title": "Access review",
            "location": "https://x.example/1",
            "owner": "dana",
        },
        rationale="We keep this in the wiki.",
        idempotency_key="g1",
    )
    assert reg["outcome"] == "applied" and reg["orphan"]
    items = tool(servers["mapper"], "list_documents", kind="procedure")["items"]
    assert [d["state"] for d in items] == ["indexed"]


def test_every_write_can_be_tried_first_and_a_dry_run_keeps_nothing(service, servers):
    from pallas.tools import DRY_RUN_TIERS

    tools = asyncio.run(servers["gia"].list_tools())
    for t in tools:
        offered = "dry_run" in t.input_schema["properties"]
        assert offered == (TIERS[t.name] in DRY_RUN_TIERS), t.name
        assert "dry_run" not in t.input_schema.get("required", []), t.name
    s = servers["mapper"]
    args = dict(
        requirement_id=B1,
        common_control_id="cc_ac-1",
        relationship="subset_of",
        confidence=0.8,
        rationale="Approval of new accounts is part of account management.",
        idempotency_key="job:map:dry",
    )
    before = len(service.store.entries())
    tried = tool(s, "propose_mapping", dry_run=True, **args)
    assert tried["outcome"] == "applied" and tried["dry_run"] and not tried["written"]
    assert len(service.store.entries()) == before
    refs = [m["ref"] for m in tool(s, "get_control", control_id="cc_ac-1")["mappings"]]
    assert refs == ["AC-1", "AC-1(1)"]
    # The same key afterwards is a first call, not a replay of the dry run.
    done = tool(s, "propose_mapping", **args)
    assert done["outcome"] == "applied" and "dry_run" not in done
    assert len(service.store.entries()) == before + 1
    # A dry run is refused for the same reasons as the real call.
    del args["relationship"]
    refused(
        s, "propose_mapping", "invalid_input", dry_run=True, **(args | {"idempotency_key": "k"})
    )


def test_the_tiers_carry_aletheias_evidence_for_governance_only(service, servers):
    from tests.test_risk import EVIDENCE, evidence_line, read

    read(service, evidence_line(1))
    shown = tool(servers["gia"], "list_criticality_tiers")
    assert shown["tier_evidence"]["systems"] == [
        {"system_id": "sys_pay", "name": "Payments", **EVIDENCE}
    ]
    assert len(shown["tiers"]) == 3 and shown["confirmed"] is False
    assert tool(servers["mapper"], "list_criticality_tiers")["tier_evidence"]["systems"] == []
