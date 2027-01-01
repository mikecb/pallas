"""Platform agents: what each role is told, and how a job is run (STACK 9).

An agent definition is a file that does not mention a backend. A runner hands
a job to something that drives a model; all of the agent's effects come back
through Pallas's own tools under an identity tied to that job."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from importlib import resources
from typing import Protocol

from ..agentwork import prompt_digest
from ..service import Service
from ..tools import AGENT_INSTRUCTIONS, tools_for_role

KICKOFF = (
    "You have been assigned a job in Pallas. Call get_job to read it, do the "
    "work it asks for, and finish by calling complete_job."
)


@dataclass(frozen=True)
class AgentDefinition:
    role: str
    instructions: str


def load_definition(role: str, instructions: str | None = None) -> AgentDefinition:
    """A role's definition. `instructions` tries other words without editing
    the file, which is how a change to them is evaluated."""
    text = resources.files(__package__).joinpath(f"{role}.md").read_text()
    _, header, body = text.split("---", 2)
    fields = dict(line.split(":", 1) for line in header.strip().splitlines())
    return AgentDefinition(role=fields["role"].strip(), instructions=instructions or body.strip())


@dataclass(frozen=True)
class Outcome:
    ok: bool
    detail: str = ""
    # What drove the job, as far as the backend says: backend, model, usage
    # (token counts) and cost_usd. Kept beside the job (AGENTS-CONVENTION 2).
    run: dict | None = None


class Runner(Protocol):
    def run(self, job_id: str, definition: AgentDefinition) -> Outcome: ...


def server_command(job_id: str) -> dict:
    """How an agent's MCP client starts Pallas's server for one job."""
    env = {"PALLAS_JOB": job_id}
    for name in ("PALLAS_DATABASE_URL", "PALLAS_EMBEDDER", "FASTEMBED_CACHE_PATH", "HOME", "PATH"):
        if name in os.environ:
            env[name] = os.environ[name]
    return {"command": sys.executable, "args": ["-m", "pallas.cli", "serve"], "env": env}


class ClaudeCodeRunner:
    """Runs a job with Claude Code in headless mode, under whatever Claude
    login the machine has. For testing and early development only: it is one
    person's login, not a production identity. The agent is given Pallas's
    tools for its role and nothing else: no files, no shell, no web."""

    backend = "claude-code"

    def __init__(
        self, executable: str = "claude", timeout: float = 1800.0, model: str | None = None
    ):
        self.executable = executable
        self.timeout = timeout
        self.model = model

    def command(self, definition: AgentDefinition, config_path: str) -> list[str]:
        allowed = [f"mcp__pallas__{name}" for name in sorted(tools_for_role(definition.role))]
        argv = [
            self.executable,
            "--print",
            KICKOFF,
            "--append-system-prompt",
            definition.instructions,
            "--mcp-config",
            config_path,
            "--strict-mcp-config",
            # No built-in tools at all: outside text reaches an agent only as
            # stored material, through Pallas (STACK 6.1).
            "--tools",
            "",
            "--allowedTools",
            *allowed,
            "--output-format",
            "json",
            "--no-session-persistence",
        ]
        if self.model:
            argv += ["--model", self.model]
        return argv

    def run(self, job_id: str, definition: AgentDefinition) -> Outcome:
        config = {"mcpServers": {"pallas": server_command(job_id)}}
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(config, f)
            f.flush()
            try:
                done = subprocess.run(
                    self.command(definition, f.name),
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
            except FileNotFoundError:
                return Outcome(False, f"{self.executable} is not installed")
            except subprocess.TimeoutExpired:
                return Outcome(False, f"the agent did not finish within {self.timeout:g}s")
        if done.returncode != 0:
            return Outcome(False, (done.stderr or done.stdout).strip()[-500:])
        return Outcome(True, run=_reported(done.stdout, self.model))


def _reported(stdout: str, model: str | None) -> dict:
    """What Claude Code's JSON result says a run used. Anything it leaves
    out, or a result that is not JSON, is simply not held."""
    try:
        said = json.loads(stdout)
    except ValueError:
        said = None
    if not isinstance(said, dict):
        return {"model": model}
    usage = said.get("usage") if isinstance(said.get("usage"), dict) else None
    named = said.get("modelUsage")
    models: dict = named if isinstance(named, dict) else {}
    return {
        "model": model or (next(iter(models)) if len(models) == 1 else None),
        "usage": usage and {"requests": said.get("num_turns"), **usage},
        "cost_usd": said.get("total_cost_usd"),
    }


def run_job(service: Service, runner: Runner, job_id: str, instructions: str | None = None) -> dict:
    """Run one queued job to its end. A job whose agent stops without calling
    complete_job is recorded as failed, with the reason."""
    job = service.start_job(job_id)
    definition = load_definition(job["role"], instructions)
    outcome = runner.run(job_id, definition)
    run = {"backend": getattr(runner, "backend", None)} | (outcome.run or {})
    told = f"{definition.instructions}\n\n{AGENT_INSTRUCTIONS}"
    prompt = prompt_digest(told, tools_for_role(job["role"]))
    service.record_run(job_id, run | {"prompt": prompt})
    with service.store.reader() as r:
        final = r.need("job", job_id)
    if final["status"] != "completed":
        reason = outcome.detail if not outcome.ok else "the agent stopped without completing"
        final = service.fail_job(job_id, reason or "the agent failed")
    return {"job_id": job_id, "status": final["status"], "failure": final["failure"]}


def make_runner(
    backend: str,
    service: Service,
    *,
    model: str | None = None,
    effort: str = "high",
    max_cost: float = 5.0,
) -> Runner:
    """A runner for a backend: Claude Code under this machine's login (for
    development), the Claude API, or Claude Managed Agents."""
    if backend == "claude-api":
        from .runners import DEFAULT_MODEL, ClaudeApiRunner

        return ClaudeApiRunner(service, model=model or DEFAULT_MODEL, effort=effort)
    if backend == "managed-agents":
        from .runners import ManagedAgentsRunner

        return ManagedAgentsRunner(service, max_cost_usd=max_cost)
    if backend == "claude-code":
        return ClaudeCodeRunner(model=model)
    raise ValueError(f"no backend {backend!r}")


def run_queued(service: Service, runner: Runner, limit: int | None = None) -> list[dict]:
    with service.store.reader() as r:
        queued = [jid for jid, _ in r.list("job", where={"status": "queued"})]
    return [run_job(service, runner, jid) for jid in queued[:limit]]
