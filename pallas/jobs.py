"""Jobs: how the platform hands work to an agent (DESIGN 7.1, 7.2).

A job names a role, a question and a bounded context. The agent that runs it
acts under an identity tied to that job: it reads what any agent reads, and
it writes only what its role may write, about the things its job names. Both
limits are enforced here, outside the model."""

from __future__ import annotations

from typing import Any

from .authority import AUDIT, GOVERNANCE
from .model import Op, PallasError, Principal
from .store import Reader, new_id

PLATFORM = Principal(id="platform")

# What each role may write (TOOLS 4). Everything else it is offered is a read.
ROLE_WRITES: dict[str, set[str]] = {
    "mapping": {"propose_mapping", "propose_control"},
}
BATCH = 8  # requirements to a mapping job: one sitting's work


class JobsMixin:
    """The part of the service that deals in jobs."""

    def principal_for_job(self, job_id: str) -> Principal:
        with self.store.reader() as r:
            job = r.get("job", job_id)
        if job is None:
            raise PallasError("not_found", f"no job {job_id}")
        # The identity is the job's own, so that two jobs of one role never
        # share anything: not their writes, not their idempotency keys.
        return Principal(id=f"agent:{job['role']}:{job_id}", job_id=job_id)

    @staticmethod
    def _job(r: Reader, principal: Principal) -> dict[str, Any]:
        job = r.get("job", principal.job_id) if principal.job_id else None
        if job is None:
            raise PallasError("not_found", "no job; this is for platform agents")
        return job

    def _within_job(self, r: Reader, principal: Principal, write: str, item_id: str | None) -> None:
        """Refuse a platform agent's write that its role does not have, or
        that reaches outside what its job names. Anyone else passes."""
        if principal.job_id is None:
            return
        job = self._job(r, principal)
        if job["status"] != "running":
            raise PallasError("not_permitted_for_tier", f"this job is {job['status']}")
        if write not in ROLE_WRITES.get(job["role"], set()):
            raise PallasError("not_permitted_for_tier", f"a {job['role']} agent does not do this")
        if item_id is not None and item_id not in job["context"].get("item_ids", []):
            raise PallasError("not_permitted_for_tier", f"{item_id} is outside this job's context")

    def create_job(
        self,
        principal: Principal,
        role: str,
        question: str,
        context: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        if role not in ROLE_WRITES:
            raise PallasError("invalid_input", f"one of {sorted(ROLE_WRITES)}", "role")
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            jid = new_id("job")
            job = {
                "role": role,
                "question": self._text(question, "question"),
                "context": context,
                "status": "queued",
                "created_by": principal.id,
                "summary": None,
                "examined": [],
                "findings": [],
                "confidence": None,
                "failure": None,
            }
            result = {"job_id": jid, "role": role, "status": "queued"}
            tx.append(
                "job_queued",
                principal,
                "Queued",
                payload={"result": result},
                ops=[Op(op="put", kind="job", id=jid, data=job)],
                idempotency_key=idempotency_key,
            )
        return result

    def _set_job(self, job_id: str, entry_type: str, expect: str, **changes: Any) -> dict[str, Any]:
        with self.store.transaction() as tx:
            job = tx.get("job", job_id)
            if job is None:
                raise PallasError("not_found", f"no job {job_id}")
            if job["status"] != expect:
                raise PallasError("conflict", f"the job is {job['status']}, not {expect}")
            job = job | changes
            tx.append(
                entry_type,
                PLATFORM,
                entry_type.replace("_", " "),
                ops=[Op(op="put", kind="job", id=job_id, data=job)],
            )
        return {"job_id": job_id, **job}

    def start_job(self, job_id: str) -> dict[str, Any]:
        return self._set_job(job_id, "job_started", "queued", status="running")

    def fail_job(self, job_id: str, reason: str) -> dict[str, Any]:
        return self._set_job(job_id, "job_failed", "running", status="failed", failure=reason)

    def get_job(self, principal: Principal) -> dict[str, Any]:
        """The job this agent is running: its role, its question, and the
        things it is about. For a mapping job, each requirement or statement
        to map, with what is already mapped."""
        with self.store.reader() as r:
            job = self._job(r, principal)
            items = []
            for item_id in job["context"].get("item_ids", []):
                if item_id.startswith("stm_"):
                    found = self._statement(r, item_id)
                    item = {
                        "statement_id": item_id,
                        "document": found["document"]["title"] if found else None,
                        "text": found["text"] if found else None,
                    }
                    key = "statement_id"
                else:
                    q = r.get("requirement", item_id) or {}
                    item = {
                        "requirement_id": item_id,
                        "ref": q.get("ref"),
                        "title": q.get("title"),
                        "untrusted_text": q.get("text"),
                        "text_withheld": q.get("text_withheld"),
                    }
                    key = "requirement_id"
                item["already_mapped"] = [
                    {"common_control_id": m["common_control_id"], "relationship": m["relationship"]}
                    for _, m in r.list("mapping", where={"from": {key: item_id}})
                ]
                items.append(item)
        return {
            "job_id": principal.job_id,
            "role": job["role"],
            "status": job["status"],
            "question": job["question"],
            "source": job["context"].get("source"),
            "items": items,
        }

    def complete_job(
        self,
        principal: Principal,
        summary: str,
        examined: list[str],
        findings: list[str],
        confidence: float,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Close the job: what was examined, what was found, and how sure the
        agent is that it missed nothing important."""
        if not 0 <= confidence <= 1:
            raise PallasError("invalid_input", "between 0 and 1", "confidence")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            job = self._job(tx, principal)
            if job["status"] != "running":
                raise PallasError("conflict", f"the job is {job['status']}")
            job = job | {
                "status": "completed",
                "summary": self._text(summary, "summary"),
                "examined": examined,
                "findings": findings,
                "confidence": confidence,
            }
            result = {"job_id": principal.job_id, "status": "completed"}
            tx.append(
                "job_completed",
                principal,
                "Completed",
                payload={"result": result},
                ops=[Op(op="put", kind="job", id=principal.job_id, data=job)],
                idempotency_key=idempotency_key,
            )
        return result

    def list_jobs(
        self, principal: Principal, role: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Jobs and what each wrote. For the governance function and audit."""
        where = {k: v for k, v in (("role", role), ("status", status)) if v}
        with self.store.reader() as r:
            if not self._roles(r, principal.id) & {GOVERNANCE, AUDIT}:
                raise PallasError("not_permitted_for_tier", "for the governance function and audit")
            rows = r.list("job", where=where or None)
        calls: dict[str, list[dict[str, Any]]] = {}
        for e in self.store.entries():
            if e.job_id and e.type not in ("job_queued", "job_completed"):
                calls.setdefault(e.job_id, []).append(
                    {"ledger_ref": e.id, "type": e.type, "result": e.payload.get("result")}
                )
        return [
            {
                "job_id": jid,
                **{
                    k: j[k]
                    for k in ("role", "status", "question", "summary", "confidence", "failure")
                },
                "items": len(j["context"].get("item_ids", [])),
                "calls": calls.get(jid, []),
            }
            for jid, j in rows
        ]

    def queue_mapping_jobs(
        self, principal: Principal, source_id: str, limit: int | None = None
    ) -> dict[str, Any]:
        """Cut a source's unmapped requirements into mapping jobs, a section
        at a time, a few requirements to a job. Code decides what a job
        holds; the agent never chooses its own scope (STACK 9.2)."""
        with self.store.reader() as r:
            self._require(r, principal, GOVERNANCE)
            source = r.get("source", source_id)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            reqs = dict(r.list("requirement", where={"source_id": source_id}))
            mapped = {m["from"].get("requirement_id") for _, m in r.list("mapping")}
            waiting = {
                i
                for _, j in r.list("job")
                if j["status"] in ("queued", "running")
                for i in j["context"].get("item_ids", [])
            }
        sections: dict[str | None, list[str]] = {}

        def walk(ids: list[str]) -> None:
            for rid in ids:
                q = reqs[rid]
                todo = q["level"] == "control" and not q["withdrawn"] and q["text"]
                if todo and rid not in mapped and rid not in waiting:
                    sections.setdefault(q["parent_id"], []).append(rid)
                walk(q["children"])

        walk(source["roots"])
        batches = [
            ids[i : i + BATCH] for ids in sections.values() for i in range(0, len(ids), BATCH)
        ][:limit]
        jobs = [
            self.create_job(
                principal,
                "mapping",
                "Map each of these requirements to the company's common controls.",
                {
                    "source": {
                        "id": source_id,
                        "name": source["name"],
                        "version": source["version"],
                    },
                    "item_ids": batch,
                },
                f"mapjob:{batch[0]}:{len(batch)}",
            )["job_id"]
            for batch in batches
        ]
        return {"source_id": source_id, "jobs": jobs, "requirements": sum(map(len, batches))}
