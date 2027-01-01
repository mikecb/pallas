"""What Pallas's agents did, as a record and a feed (AGENTS-CONVENTION 2 to
4, STACK 31).

A job keeps what drove it (`run`: the backend, the model, a digest of the
words and tools it was given, the tokens it used). The `agent-work` feed
publishes every job and every change a job made or proposed, with what
became of it. And a job is told what became of its role's recent work.

The feed holds no free text: identifiers, fixed words, times and digests
only, so that a reader which is itself an agent can be handed it whole.
Everything in it is read from the ledger; nothing is kept twice.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from .mixin import Mixin
from .model import Op, PallasError
from .store import Reader, Version

AGENT_WORK_FEED = "agent-work"
# Ledger entries that move a job or decide a proposal without being written
# by the job itself.
MOVES = ["job_queued", "job_started", "job_failed", "job_run", "proposal_accepted"]
MOVES.append("proposal_rejected")
# A job's own entries that are not a change to anything.
NOT_WORK = {"job_completed", "proposed"}
USAGE = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
EARLIER = 5  # decisions a job is told of
BRIEF = 200  # the longest string kept in `what`


def prompt_digest(instructions: str, tools: list[str] | set[str]) -> str:
    """One name for what a run was told: its words and the tools it held."""
    body = instructions + "\n\x00" + "\n".join(sorted(tools))
    return "sha256:" + hashlib.sha256(body.encode()).hexdigest()


def clean_run(run: dict[str, Any]) -> dict[str, Any]:
    """A run as it is kept: every field present, null where not held."""
    usage = run.get("usage")
    if usage is not None:
        usage = {
            k: usage[k] if isinstance(usage.get(k), int) and usage[k] >= 0 else None for k in USAGE
        }
    cost = run.get("cost_usd")
    return {
        "backend": run.get("backend"),
        "model": run.get("model"),
        "prompt": run.get("prompt"),
        "usage": usage,
        "cost_usd": float(cost) if isinstance(cost, int | float) else None,
    }


def _stamp(at: datetime | None) -> str | None:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z") if at else None


def _first(history: list[Version], upto: int, wanted) -> datetime | None:
    """When a thing first stood as `wanted` says, no later than a position."""
    held = [v for v in history if v.seq <= upto and wanted(v.data)]
    return min(held, key=lambda v: v.seq).recorded_from if held else None


def job_record(jid: str, job: dict[str, Any], history: list[Version], upto: int) -> dict[str, Any]:
    run = job.get("run") or {}
    return {
        "type": "record",
        "kind": "job",
        "id": jid,
        "role": job["role"],
        "state": job["status"],
        "backend": run.get("backend"),
        "model": run.get("model"),
        "prompt": run.get("prompt"),
        "queued_at": _stamp(_first(history, upto, lambda d: True)),
        "started_at": _stamp(_first(history, upto, lambda d: d["status"] != "queued")),
        "ended_at": _stamp(_first(history, upto, lambda d: d["status"] in ("completed", "failed"))),
        "usage": run.get("usage"),
        "cost_usd": run.get("cost_usd"),
    }


def proposal_record(
    pid: str, p: dict[str, Any], role: str, history: list[Version], upto: int
) -> dict[str, Any]:
    decided = p["state"] != "open"
    return {
        "type": "record",
        "kind": "change",
        "id": pid,
        "role": role,
        "job": p["job_id"],
        "change": p["change"]["type"],
        "tier": "proposal",
        "state": p["state"],
        "opened_at": _stamp(_first(history, upto, lambda d: True)),
        "decided_at": _stamp(_first(history, upto, lambda d: d["state"] != "open"))
        if decided
        else None,
        # Only a person with the authority decides a proposal in Pallas
        # (DESIGN 7.3), themselves or through their own agent.
        "decided_by": "person" if decided else None,
        "undone": None,
    }


def applied_record(entry, role: str) -> dict[str, Any]:
    """Something a job wrote that took effect at once."""
    at = _stamp(entry.recorded_at)
    return {
        "type": "record",
        "kind": "change",
        "id": entry.id,
        "role": role,
        "job": entry.job_id,
        "change": entry.type,
        "tier": "auto",
        "state": "applied",
        "opened_at": at,
        "decided_at": at,
        "decided_by": "service",
        "undone": None,
    }


def brief(change: dict[str, Any]) -> dict[str, Any]:
    """The identifiers and fixed words of a change, without its long text:
    enough to see what was proposed."""

    def short(value: Any) -> Any:
        if isinstance(value, dict):
            kept = {k: short(v) for k, v in value.items()}
            return {k: v for k, v in kept.items() if v is not None}
        if isinstance(value, list):
            return [short(v) for v in value[:20]] if len(value) <= 20 else None
        if isinstance(value, str):
            # A word, not a sentence: an id, a relationship, a reference.
            return value if len(value) <= BRIEF and " " not in value.strip() else None
        return value

    return short({k: v for k, v in change.items() if k != "type"})


class AgentWorkMixin(Mixin):
    def record_run(self, job_id: str, run: dict[str, Any]) -> None:
        """Keep what drove a job beside it. The job may have ended already."""
        from .jobs import PLATFORM

        with self.store.transaction() as tx:
            job = tx.get("job", job_id)
            if job is None:
                raise PallasError("not_found", f"no job {job_id}")
            tx.append(
                "job_run",
                PLATFORM,
                "what ran the job",
                ops=[Op(op="put", kind="job", id=job_id, data=job | {"run": clean_run(run)})],
            )

    def _earlier_decisions(self, r: Reader, role: str, but: str | None) -> list[dict[str, Any]]:
        """The role's most recent decided proposals, newest first, for the
        job to weigh (AGENTS-CONVENTION 4)."""
        jobs = [jid for jid, _ in r.list("job", where={"role": role}) if jid != but]
        if not jobs:
            return []
        decided = [
            (pid, p)
            for pid, p in r.list("proposal", any_of={"job_id": jobs})
            if p["state"] != "open"
        ]
        histories = r.histories("proposal", [pid for pid, _ in decided])
        rows = []
        for pid, p in decided:
            at = _first(histories.get(pid, []), 2**62, lambda d: d["state"] != "open")
            rows.append((at, pid, p))
        rows.sort(key=lambda row: (row[0] is not None, row[0], row[1]), reverse=True)
        return [
            {
                "id": pid,
                "change": p["change"]["type"],
                "state": p["state"],
                "decided_at": _stamp(at),
                "decided_by": "person",
                "what": brief(p["change"]),
                "untrusted_reason": p.get("decision_rationale"),
            }
            for at, pid, p in rows[:EARLIER]
        ]

    # --- the agent-work feed ---------------------------------------------------------

    def agent_work_snapshot(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Every job, and every change a job made or proposed, at a cursor."""
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            upto = r.position(known_at)
            jobs = r.versions("job", as_of=as_of, known_at=known_at)
            roles = {v.id: v.data["role"] for v in jobs}
            proposals = [
                v
                for v in r.versions("proposal", as_of=as_of, known_at=known_at)
                if v.data.get("job_id") in roles
            ]
            jh = r.histories("job", list(roles))
            ph = r.histories("proposal", [v.id for v in proposals])
            records = [
                job_record(v.id, v.data, jh.get(v.id, []), upto) | {"since_cursor": str(v.seq)}
                for v in jobs
            ]
            records += [
                proposal_record(v.id, v.data, roles[v.data["job_id"]], ph.get(v.id, []), upto)
                | {"since_cursor": str(v.seq)}
                for v in proposals
            ]
            after = 0
            while True:
                entries = r.agent_entries([], after, 1000, upto)
                for e in entries:
                    if as_of is not None and e.recorded_at > as_of:
                        continue
                    if e.job_id in roles and e.type not in NOT_WORK:
                        records.append(
                            applied_record(e, roles[e.job_id]) | {"since_cursor": str(e.seq)}
                        )
                if len(entries) < 1000:
                    break
                after = entries[-1].seq
        return [
            {
                "type": "header",
                "feed": AGENT_WORK_FEED,
                "schema": 1,
                "kind": "snapshot",
                "cursor": str(upto),
                "as_of": (as_of or now).date().isoformat(),
                "known_at": _stamp(known_at) if known_at else None,
                "generated_at": _stamp(now),
            },
            *records,
            {"type": "end", "cursor": str(upto), "count": len(records), "more": False},
        ]

    def agent_work_changes(self, after: str, limit: int = 10_000) -> list[dict[str, Any]]:
        """Every change to a job, and everything a job made or proposed and
        what became of it, after a cursor, oldest first. Each line carries
        the whole record as that entry left it."""
        try:
            start = int(after)
        except (TypeError, ValueError):
            raise PallasError("invalid_input", "a cursor this feed gave", "after") from None
        if start < 0:
            raise PallasError("invalid_input", "a cursor this feed gave", "after")
        if not 1 <= limit <= 10_000:
            raise PallasError("invalid_input", "between 1 and 10000", "limit")
        body: list[dict[str, Any]] = []
        last, more = start, False
        with self.store.reader(consistent=True) as r:
            while not more:
                entries = r.agent_entries(MOVES, last, 1000)
                job_ids = sorted(
                    {e.job_id for e in entries if e.job_id}
                    | {op.id for e in entries for op in e.ops if op.kind == "job"}
                    | {
                        op.data["job_id"]
                        for e in entries
                        for op in e.ops
                        if op.kind == "proposal" and op.data and op.data.get("job_id")
                    }
                )
                jh = r.histories("job", job_ids)
                roles = {jid: versions[0].data["role"] for jid, versions in jh.items()}
                ph = r.histories(
                    "proposal",
                    sorted({op.id for e in entries for op in e.ops if op.kind == "proposal"}),
                )
                for e in entries:
                    lines = []
                    for op in e.ops:
                        if op.kind == "job" and op.data:
                            lines.append(job_record(op.id, op.data, jh.get(op.id, []), e.seq))
                        elif op.kind == "proposal" and op.data and op.data.get("job_id") in roles:
                            role = roles[op.data["job_id"]]
                            lines.append(
                                proposal_record(op.id, op.data, role, ph.get(op.id, []), e.seq)
                            )
                    if e.job_id in roles and e.type not in NOT_WORK:
                        lines.append(applied_record(e, roles[e.job_id]))
                    if body and len(body) + len(lines) > limit:
                        more = True
                        break
                    body += [
                        {
                            "type": "change",
                            "cursor": str(e.seq),
                            "recorded_at": _stamp(e.recorded_at),
                            "op": "changed",
                            "record": line,
                        }
                        for line in lines
                    ]
                    last = e.seq
                if len(entries) < 1000:
                    break
        header = {
            "type": "header",
            "feed": AGENT_WORK_FEED,
            "schema": 1,
            "kind": "changes",
            "after": str(start),
            "generated_at": _stamp(self.store.clock()),
        }
        return [
            header,
            *body,
            {"type": "end", "cursor": str(last), "count": len(body), "more": more},
        ]
