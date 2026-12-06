"""The Claude API and Managed Agents runners, against stand-ins for the API.

These check that each runner sends what the SDK documentation says to send
and handles what it says can come back. They do not prove the live API
accepts it."""

import json
from contextlib import contextmanager
from types import SimpleNamespace as NS

import anthropic
import httpx2 as httpx
import pytest

from pallas.agents import KICKOFF, load_definition, run_job
from pallas.agents.runners import (
    ROLES,
    ClaudeApiRunner,
    ManagedAgentsRunner,
    ToolBox,
    agent_config,
    sync_managed_agents,
)
from pallas.tools import tools_for_role
from tests.conftest import agent
from tests.test_agents import B1, ready  # noqa: F401

DONE = {
    "summary": "Mapped one.",
    "examined": [B1],
    "findings": [],
    "confidence": 0.6,
    "idempotency_key": "done",
}


@pytest.fixture
def job(ready):
    return ready.create_job(agent("gia"), "mapping", "Map.", {"item_ids": [B1]}, "j1")["job_id"]


def mapping(ready, relationship="subset_of"):
    top = ready.find_mapping_candidates(B1)["candidates"][0]["common_control_id"]
    return {
        "requirement_id": B1,
        "common_control_id": top,
        "relationship": relationship,
        "confidence": 0.7,
        "rationale": "The top candidate.",
        "idempotency_key": "m1",
    }


# --- tools in process -------------------------------------------------------


def test_the_toolbox_offers_a_roles_tools_and_reports_errors_as_data(ready, job):
    ready.start_job(job)
    box = ToolBox(ready, ready.principal_for_job(job))
    tools = box.definitions()
    assert {t["name"] for t in tools} == tools_for_role("mapping")
    assert [t["name"] for t in tools] == sorted(t["name"] for t in tools)
    assert all(set(t) == {"name", "description", "input_schema"} for t in tools)
    text, failed = box.call("get_job", {})
    assert not failed and json.loads(text)["role"] == "mapping"
    text, failed = box.call("get_requirement", {"requirement_id": "req_none"})
    assert failed and "not_found" in text
    text, failed = box.call("decide_proposal", {})  # not one of its tools at all
    assert failed and "decide_proposal" in text
    assert box.invalid("get_job", {}) is None
    assert "requirement_id" in box.invalid("get_requirement", {})
    assert box.invalid("decide_proposal", {}) is None  # the call itself refuses it


# --- Claude API -------------------------------------------------------------


def use(name, id_, **input_):
    return NS(type="tool_use", name=name, id=id_, input=input_)


def reply(stop_reason, *blocks, **extra):
    return NS(stop_reason=stop_reason, content=list(blocks), stop_details=None, **extra)


class FakeMessages:
    def __init__(self, script):
        self.script, self.requests = list(script), []

    @contextmanager
    def stream(self, **params):
        self.requests.append(json.loads(json.dumps(params, default=lambda o: vars(o))))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        yield NS(get_final_message=lambda: step)


def api_client(script):
    beta, plain = FakeMessages(script), FakeMessages(script)
    return NS(beta=NS(messages=beta), messages=plain), beta, plain


def test_the_api_runner_drives_a_job_to_completion(ready, job):
    client, sent, plain = api_client(
        [
            reply("tool_use", NS(type="text", text="Reading the job."), use("get_job", "t1")),
            reply(
                "tool_use",
                use("propose_mapping", "t2", **mapping(ready)),
                use("propose_mapping", "t3", requirement_id=B1),  # arguments missing
                use("decide_proposal", "t4", proposal_id="x", decision="accept"),
            ),
            reply("tool_use", use("complete_job", "t5", **DONE)),
            reply("end_turn", NS(type="text", text="Finished.")),
        ]
    )
    out = run_job(ready, ClaudeApiRunner(ready, client=client), job)
    assert out == {"job_id": job, "status": "completed", "failure": None}
    assert plain.requests == []

    first = sent.requests[0]
    assert first["model"] == "claude-opus-5-5" and first["max_tokens"] == 64000
    assert first["output_config"] == {"effort": "high"} and "thinking" not in first
    assert first["cache_control"] == {"type": "ephemeral"}
    assert first["betas"] == ["server-side-fallback-2026-07-01"] and first["fallbacks"] == "default"
    assert first["system"].startswith(load_definition("mapping").instructions[:40])
    assert "weigh it as data" in first["system"]
    assert first["messages"] == [{"role": "user", "content": KICKOFF}]
    # Pallas's tools for the role and nothing else: no web, no shell.
    assert {t["name"] for t in first["tools"]} == tools_for_role("mapping")
    assert all(t["eager_input_streaming"] is True and "type" not in t for t in first["tools"])

    # Tool results all go back in one message, errors marked.
    results = sent.requests[2]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t2", "t3", "t4"]
    assert "is_error" not in results[0] and json.loads(results[0]["content"])["outcome"]
    assert results[1]["is_error"] and results[1]["content"].startswith("invalid_arguments:")
    assert results[2]["is_error"]  # not one of a mapping agent's tools
    # The prefix never changes between turns, so the cache holds.
    assert all(
        r["tools"] == first["tools"] and r["system"] == first["system"] for r in sent.requests
    )

    (shown,) = ready.list_jobs(agent("gia"), status="completed")
    assert [c["type"] for c in shown["calls"]] == ["set_mapping"]
    assert ready.verify()["consistent"]


def test_the_api_runner_without_fallbacks_uses_the_plain_endpoint(ready, job):
    client, beta, sent = api_client([reply("end_turn")])
    ready.start_job(job)
    ClaudeApiRunner(
        ready, client=client, fallbacks=False, model="claude-sonnet-5-5", effort="low"
    ).run(job, load_definition("mapping"))
    (request,) = sent.requests
    assert beta.requests == []
    assert "betas" not in request and "fallbacks" not in request
    assert request["model"] == "claude-sonnet-5-5" and request["output_config"] == {"effort": "low"}


def api_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("nope", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    "script,failure",
    [
        ([reply("end_turn")], "the agent stopped without completing"),
        (
            [NS(stop_reason="refusal", content=[], stop_details=NS(category="cyber"))],
            "the model declined the request (cyber)",
        ),
        # A cut-off reply's tool call is never run.
        (
            [reply("max_tokens", use("complete_job", "t1", **DONE))],
            "the model's reply was cut off at the output limit",
        ),
        ([api_error(anthropic.RateLimitError, 429)], "rate limited by the Claude API"),
        ([api_error(anthropic.InternalServerError, 500)], "the Claude API answered 500"),
        (
            [anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))],
            "could not reach the Claude API",
        ),
        ([ValueError("bad json")], "the model wrote a tool call that could not be read"),
        ([reply("pause_turn")], "the model stopped for an unexpected reason: pause_turn"),
        (
            [reply("tool_use", use("get_job", f"t{i}")) for i in range(3)],
            "the agent did not finish within 3 turns",
        ),
    ],
)
def test_how_an_api_run_can_end_badly(ready, job, script, failure):
    client, _, _ = api_client(script)
    out = run_job(ready, ClaudeApiRunner(ready, client=client, max_turns=3), job)
    assert out["status"] == "failed" and out["failure"] == failure


# --- Managed Agents ---------------------------------------------------------


class FakePlatform:
    """Records what is created and plays back a scripted event stream."""

    def __init__(self, events=()):
        self.created, self.updated, self.sessions, self.sent = [], [], [], []
        self._events = list(events)
        outer = self

        class Agents:
            def create(self, **config):
                outer.created.append(config)
                return NS(id=f"agent_{len(outer.created)}", version=1)

            def update(self, agent_id, **config):
                outer.updated.append((agent_id, config))
                return NS(id=agent_id, version=2)

        class Environments:
            def create(self, **config):
                outer.environment = config
                return NS(id="env_1")

        class Events:
            def send(self, session_id, events):
                outer.sent.extend(events)

            @contextmanager
            def stream(self, session_id):
                yield iter(outer._events)

        class Sessions:
            events = Events()

            def create(self, **params):
                outer.sessions.append(params)
                return NS(id="sesn_1", status="idle")

        self.beta = NS(agents=Agents(), environments=Environments(), sessions=Sessions())


def test_agents_are_created_once_and_updated_only_when_they_change(ready, tmp_path):
    lock = str(tmp_path / "managed.json")
    platform = FakePlatform()
    first = sync_managed_agents(ready, platform, lock)
    assert first["changed"] == ["environment", *ROLES]
    assert set(ROLES) == {
        "mapping",
        "review",
        "ingest",
        "watch",
        "impact",
        "briefing",
        "catalog",
        "audit",
        "conformance",
    }
    # The sandbox runs none of Pallas's tools and reaches nothing.
    assert platform.environment == {
        "name": "pallas",
        "config": {"type": "cloud", "networking": {"type": "limited"}},
    }
    for role in ROLES:
        config = next(c for c in platform.created if c["name"] == f"pallas-{role}")
        assert config == agent_config(ready, role) and config["model"] == "claude-opus-5-5"
        # Pallas's own tools for the role, and none of the platform's.
        assert {t["name"] for t in config["tools"]} == tools_for_role(role)
        assert all(
            t["type"] == "custom" and t["input_schema"]["type"] == "object" for t in config["tools"]
        )

    assert sync_managed_agents(ready, platform, lock)["changed"] == []
    assert len(platform.created) == len(ROLES) and platform.updated == []
    again = sync_managed_agents(ready, platform, lock, model="claude-sonnet-5-5")
    assert again["changed"] == list(ROLES)
    assert len(platform.created) == len(ROLES) and len(platform.updated) == len(ROLES)
    assert platform.updated[0][1]["model"] == "claude-sonnet-5-5"
    saved = json.loads((tmp_path / "managed.json").read_text())
    assert saved["environment_id"] == "env_1" and saved["agents"]["mapping"]["version"] == 2


def custom(name, id_, **input_):
    return NS(type="agent.custom_tool_use", name=name, id=id_, input=input_)


def idle(reason):
    return NS(type="session.status_idle", stop_reason=NS(type=reason))


def test_a_managed_session_runs_a_job_and_this_process_answers_its_tools(ready, job, tmp_path):
    lock = str(tmp_path / "managed.json")
    sync_managed_agents(ready, FakePlatform(), lock)
    platform = FakePlatform(
        [
            NS(type="agent.message", content=[NS(type="text", text="Reading the job.")]),
            custom("get_job", "sevt_1"),
            idle("requires_action"),
            NS(type="agent.tool_use", id="sevt_2", name="bash", evaluated_permission="ask"),
            custom("propose_mapping", "sevt_3", **mapping(ready)),
            custom("complete_job", "sevt_4", **DONE),
            idle("end_turn"),
            custom("get_job", "sevt_never"),
        ]
    )
    out = run_job(ready, ManagedAgentsRunner(ready, client=platform, lock_path=lock), job)
    assert out == {"job_id": job, "status": "completed", "failure": None}

    (session,) = platform.sessions
    held = json.loads((tmp_path / "managed.json").read_text())
    assert session["agent"] == {
        "type": "agent",
        "id": held["agents"]["mapping"]["id"],
        "version": 1,
    }
    assert session["environment_id"] == "env_1" and job in session["title"]
    assert session["budget"] == {
        "type": "limit",
        "max_list_cost": {"amount": "500", "currency": "USD"},
    }
    kinds = [e["type"] for e in platform.sent]
    assert kinds == [
        "user.message",
        "user.custom_tool_result",
        "user.tool_confirmation",
        "user.custom_tool_result",
        "user.custom_tool_result",
    ]
    assert platform.sent[0]["content"] == [{"type": "text", "text": KICKOFF}]
    assert platform.sent[1]["custom_tool_use_id"] == "sevt_1"
    assert json.loads(platform.sent[1]["content"][0]["text"])["role"] == "mapping"
    assert platform.sent[2] == {
        "type": "user.tool_confirmation",
        "tool_use_id": "sevt_2",
        "result": "deny",
    }  # nobody is watching, so it is refused
    (shown,) = ready.list_jobs(agent("gia"), status="completed")
    assert [c["type"] for c in shown["calls"]] == ["set_mapping"]


@pytest.mark.parametrize(
    "events,failure",
    [
        ([idle("end_turn")], "the agent stopped without completing"),
        ([idle("budget_reached")], "the session reached its spending cap"),
        ([idle("retries_exhausted")], "the session failed after its retries"),
        ([NS(type="session.status_terminated")], "the session was terminated"),
        (
            [NS(type="agent.message", content=[])],
            "the event stream ended before the session finished",
        ),
    ],
)
def test_how_a_managed_session_can_end_badly(ready, job, tmp_path, events, failure):
    lock = str(tmp_path / "managed.json")
    sync_managed_agents(ready, FakePlatform(), lock)
    out = run_job(
        ready, ManagedAgentsRunner(ready, client=FakePlatform(events), lock_path=lock), job
    )
    assert out["status"] == "failed" and out["failure"] == failure


def test_a_managed_run_needs_the_agents_to_exist_and_can_run_uncapped(ready, job, tmp_path):
    lock = str(tmp_path / "managed.json")
    sync_managed_agents(ready, FakePlatform(), lock)
    runner = ManagedAgentsRunner(ready, lock_path=lock, max_cost_usd=None)
    held = json.loads((tmp_path / "managed.json").read_text())
    assert "budget" not in runner.session_params("job_x", "mapping", held)

    class Broken(FakePlatform):
        def __init__(self):
            super().__init__()
            self.beta.sessions.create = lambda **k: (_ for _ in ()).throw(
                RuntimeError("401 no key")
            )

    out = run_job(ready, ManagedAgentsRunner(ready, client=Broken(), lock_path=lock), job)
    assert out["failure"] == "Managed Agents: RuntimeError: 401 no key"
    missing = ManagedAgentsRunner(
        ready, client=FakePlatform(), lock_path=str(tmp_path / "none.json")
    ).run(job, load_definition("mapping"))
    assert "pallas agents sync" in missing.detail


def test_the_tools_run_from_inside_an_event_loop_too(ready, job):
    """Issue #33: asyncio.run refuses to start inside a running loop, so a
    runner driven from async code failed on its first tool."""
    import asyncio

    ready.start_job(job)
    box = ToolBox(ready, ready.principal_for_job(job))

    async def from_async_code():
        plain = box.definitions()  # the synchronous form, called inside a loop
        text, failed = box.call("get_job", {})
        native = await box.adefinitions()
        return plain, native, text, failed

    plain, native, text, failed = asyncio.run(from_async_code())
    assert plain == native and not failed and json.loads(text)["role"] == "mapping"
