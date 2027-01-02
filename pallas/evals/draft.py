"""Drafting a case from a proposal a person rejected (AGENTS-CONVENTION 8,
rule 5; STACK 32). The drafting itself is the family's kit,
`conformance/casedraft.py`; this is what Pallas knows that the kit does not:
where its decisions are, what a job looked like, and where cases are kept.

A draft is a file under `PALLAS_EVAL_DRAFTS`. A confirmed one is a file under
`PALLAS_EVAL_CASES`, which `load_scenarios` reads beside the cases that come
with Pallas. Both are a deployment's own: a case drawn from a real decision
is about that company, and is not sent anywhere.

A person starts each draft. Nothing in Pallas queues or schedules one.
"""

from __future__ import annotations

import os
import tomllib
from importlib import resources
from pathlib import Path
from typing import Any

from ..model import PallasError
from ..service import Service
from . import casedraft

DRAFTS = "PALLAS_EVAL_DRAFTS"
CASES = "PALLAS_EVAL_CASES"


def folder(variable: str) -> Path | None:
    value = os.environ.get(variable)
    return Path(value) if value else None


def kept(variable: str, role: str | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """The cases or drafts a deployment keeps, as files that parse."""
    root = folder(variable)
    if root is None or not root.is_dir():
        return []
    out = []
    for f in sorted(root.glob(f"{role or '*'}/*.toml")):
        try:
            out.append((f, tomllib.loads(f.read_text())))
        except tomllib.TOMLDecodeError:
            continue
    return out


def decisions(service: Service) -> list[dict[str, Any]]:
    """Every proposal of a job that a person rejected, newest last. Pallas
    has no amending: a person accepts a proposal or rejects it."""
    with service.store.reader() as r:
        roles = {jid: job["role"] for jid, job in r.list("job")}
        return [
            {
                "id": pid,
                "role": roles[p["job_id"]],
                "change": p["change"]["type"],
                "state": "rejected",
            }
            for pid, p in sorted(r.list("proposal"))
            if p.get("job_id") in roles and p["state"] == "rejected"
        ]


def waiting(service: Service) -> list[dict[str, Any]]:
    """Rejected proposals with no case or draft drawn from them yet."""
    have = [c for _, c in kept(CASES) + kept(DRAFTS)]
    return casedraft.undrawn(decisions(service), have)


def bundle(service: Service, proposal_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """The role, the decision and the job as the role was shown it."""
    with service.store.reader() as r:
        p = r.get("proposal", proposal_id)
        job = r.get("job", p["job_id"]) if p and p.get("job_id") else None
        if p is None or job is None:
            raise PallasError("not_found", f"no proposal of a job called {proposal_id}")
        if p["state"] != "rejected":
            raise PallasError("invalid", f"{proposal_id} is {p['state']}, not rejected")
        view = getattr(service, f"_view_{job['role']}")(r, job)
    decision = {
        "id": proposal_id,
        "state": "rejected",
        "what": p["change"] | {"rationale": p.get("rationale")},
        "untrusted_reason": p.get("decision_rationale"),
    }
    return job["role"], decision, {"question": job["question"], **view}


def examples(role: str) -> list[str]:
    found = resources.files(__package__).joinpath("scenarios", role)
    return [
        f.read_text()
        for f in sorted(found.iterdir(), key=lambda f: f.name)
        if f.name.endswith(".toml")
    ]


def fits(text: str) -> list[str]:
    """Pallas's own reading of a draft: it says what it expects."""
    case = tomllib.loads(text)
    return [] if case.get("expect") else ["the case does not say what it expects"]


def draft(service: Service, proposal_id: str, ask) -> Path:
    """Draft one case and keep it as a file for a person to read."""
    root = folder(DRAFTS)
    if root is None:
        raise PallasError("invalid", f"set {DRAFTS} to the folder drafts are kept in")
    role, decision, job = bundle(service, proposal_id)
    text = casedraft.draft(ask, role, decision, job, examples(role), fits)
    out = root / role / f"{proposal_id}.toml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    return out


def confirm(path: Path, held_out: bool = False) -> Path:
    """A person has read a draft: it becomes one of the deployment's cases."""
    root = folder(CASES)
    if root is None:
        raise PallasError("invalid", f"set {CASES} to the folder confirmed cases are kept in")
    text = casedraft.confirm(path.read_text(), held_out)
    role = tomllib.loads(text)["role"]
    out = root / role / path.name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    path.unlink()
    return out
