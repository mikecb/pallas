"""Jobs: how the platform hands work to an agent (DESIGN 7.1, 7.2).

A job names a role, a question and a bounded context. The agent that runs it
acts under an identity tied to that job: it reads what any agent reads, and
it writes only what its role may write, about the things its job names. Both
limits are enforced here, outside the model."""

from __future__ import annotations

from typing import Any

from .authority import AUDIT, GOVERNANCE
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, new_id

PLATFORM = Principal(id="platform")

# What each role may write (TOOLS 4). Everything else it is offered is a read.
ROLE_WRITES: dict[str, set[str]] = {
    "mapping": {"propose_mapping", "propose_control"},
    "review": {"propose_document_change", "propose_control"},
    "ingest": {"submit_requirements"},
    "watch": {"record_change_event"},
    "impact": {"propose_mapping", "propose_document_change"},
    "briefing": {"post_briefing"},
    "catalog": {"propose_scoping_decision"},
    "audit": {"draft_evidence_answer"},
    "conformance": {"record_conformance_finding"},
}
# What a role reads beyond what every agent reads.
ROLE_READS: dict[str, set[str]] = {
    "review": {"list_gaps"},
    "impact": {"list_gaps", "compare_source_versions"},
    "briefing": {"get_proposal"},
    "catalog": {"get_system", "get_scoping", "list_scoping_rules"},
}
BATCH = 8  # requirements to a mapping job: one sitting's work


class JobsMixin(Mixin):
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
        things it is about, laid out for that role."""
        with self.store.reader() as r:
            job = self._job(r, principal)
            view = getattr(self, f"_view_{job['role']}")(r, job)
            earlier = self._earlier_decisions(r, job["role"], principal.job_id)
        return {
            "job_id": principal.job_id,
            "role": job["role"],
            "status": job["status"],
            "question": job["question"],
            **view,
            # What became of this role's recent proposals (AGENTS-CONVENTION 4).
            "earlier_decisions": earlier,
        }

    def _view_mapping(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """Each requirement or statement to map, with what is already mapped."""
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
                    "untrusted_notes": q.get("notes"),
                    "has_notes": q.get("has_notes", bool(q.get("notes"))),
                    "text_withheld": q.get("text_withheld"),
                }
                key = "requirement_id"
            item["already_mapped"] = [
                {"common_control_id": m["common_control_id"], "relationship": m["relationship"]}
                for _, m in r.list("mapping", where={"from": {key: item_id}})
            ]
            items.append(item)
        return {"source": job["context"].get("source"), "items": items}

    def _view_review(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """The document under review as it is published: its text, each
        statement with what it maps to, the document above it, and the
        procedures and guidelines indexed beneath it."""
        [did] = job["context"]["item_ids"]
        doc = self._doc(r, did)
        v = r.need("document_version", f"{did}@{doc['version']}")

        def brief(other_id: str | None) -> dict[str, Any] | None:
            other = r.get("document", other_id) if other_id else None
            if other is None:
                return None
            out = {"document_id": other_id, "kind": other["kind"], "title": other["title"]}
            if other["version"]:
                ov = r.need("document_version", f"{other_id}@{other['version']}")
                out["statements"] = [{"id": i, "text": t} for i, t in ov["statements"].items()]
            return out

        return {
            "document": {
                "document_id": did,
                "kind": doc["kind"],
                "title": doc["title"],
                "owner": doc["owner"],
                "version": doc["version"],
                "review_due": doc["next_review"],
                "markdown": v["markdown"],
                "statements": [
                    {
                        "id": i,
                        "text": t,
                        "maps_to": [
                            m["common_control_id"]
                            for _, m in r.list("mapping", where={"from": {"statement_id": i}})
                            if m["relationship"] != "no_relationship"
                        ],
                    }
                    for i, t in v["statements"].items()
                ],
            },
            "above": brief(doc["parent_id"]),
            "beneath": [brief(i) for i, d in r.list("document", where={"parent_id": did})],
            # Why this review was asked for, when it was Nomos's results.
            "results": _results_for_review(job["context"].get("results")),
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
            job_id = principal.job_id
            assert job_id is not None  # _job refuses a principal without one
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
                ops=[Op(op="put", kind="job", id=job_id, data=job)],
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
            self._require_or_platform(r, principal, GOVERNANCE)
            source = r.get("source", source_id)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            reqs = dict(r.list("requirement", where={"source_id": source_id}))
            mapped = {m["from"].get("requirement_id") for _, m in r.list("mapping")}
            # A mapping already proposed waits for a person; asking the agent
            # again would only propose it twice.
            mapped |= {
                p["change"]["mapping"]["from"].get("requirement_id")
                for _, p in r.list("proposal", where={"state": "open"})
                if p["change"]["type"] == "set_mapping"
            }
            jobs = [j for _, j in r.list("job") if j["role"] == "mapping"]
            waiting = {
                i
                for j in jobs
                if j["status"] in ("queued", "running")
                for i in j["context"].get("item_ids", [])
            }
            # How often each requirement has been put to the agent before. A
            # batch that ended without a mapping (it failed, or found nothing
            # to map to) is queued afresh, not answered with the old job.
            tried: dict[str, int] = {}
            for j in jobs:
                for i in j["context"].get("item_ids", []):
                    tried[i] = tried.get(i, 0) + 1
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
                f"mapjob:{_digest(' '.join(batch))}:{max(tried.get(i, 0) for i in batch)}",
            )["job_id"]
            for batch in batches
        ]
        return {"source_id": source_id, "jobs": jobs, "requirements": sum(map(len, batches))}

    def queue_mapping(
        self,
        principal: Principal,
        source_id: str,
        rationale: str,
        idempotency_key: str,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """`queue_mapping_jobs` for the tool interface, with the rationale
        and key every write there carries: asked again with the same key, the
        same answer, and nothing queued twice."""
        rationale = self._text(rationale, "rationale")
        with self.store.reader() as r:
            self._require(r, principal, GOVERNANCE)
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
        result = self.queue_mapping_jobs(principal, source_id, limit)
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            tx.append(
                "mapping_queued",
                principal,
                rationale,
                payload={"result": result},
                idempotency_key=idempotency_key,
            )
        return result

    def queue_review_jobs(self, principal: Principal, within_days: int = 30) -> dict[str, Any]:
        """A review job for each published policy or standard whose review
        falls due within so many days, and for each whose statements most
        of their systems deviate from or lead to a control unchecked for
        LONG_UNCHECKED_DAYS (DESIGN 7.1). None for a document with a review
        waiting, and none twice for the same results."""
        from datetime import timedelta

        from .resultsvc import LONG_UNCHECKED_DAYS

        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            horizon = (r.today() + timedelta(days=within_days)).isoformat()
            reviews = [j for _, j in r.list("job", where={"role": "review"})]
            waiting = {
                i
                for j in reviews
                if j["status"] in ("queued", "running")
                for i in j["context"]["item_ids"]
            }
            # What results earlier reviews were asked about, so that a
            # finding nobody acted on is not asked about again and again.
            asked = {
                (j["context"]["item_ids"][0], j["context"]["results"]["key"])
                for j in reviews
                if j["context"].get("results")
            }
            docs = dict(r.list("document", where={"state": "published"}))
            gaps = self._result_gaps(r)
        due = [
            (did, d)
            for did, d in docs.items()
            if d["next_review"] and d["next_review"] <= horizon and did not in waiting
        ]
        jobs = [
            self.create_job(
                principal,
                "review",
                f"Review '{d['title']}', due {d['next_review']}: is it still right, "
                "and does it hold together?",
                {"item_ids": [did]},
                f"reviewjob:{did}:{d['next_review']}",
            )["job_id"]
            for did, d in due
        ]
        waiting |= {did for did, _ in due}

        # The results that ask a question of a document's statements.
        found: dict[str, dict[str, list]] = {}
        for g in gaps["statements_widely_deviated_from"]:
            found.setdefault(g["document_id"], {"deviated": [], "unchecked": []})[
                "deviated"
            ].append(g)
        for g in gaps["controls_unbound_or_partial"]:
            if g["days"] is None or g["days"] < LONG_UNCHECKED_DAYS:
                continue
            for s in g["statements"]:
                item = {k: v for k, v in g.items() if k != "statements"} | {
                    "statement_id": s["statement_id"]
                }
                found.setdefault(s["document_id"], {"deviated": [], "unchecked": []})[
                    "unchecked"
                ].append(item)
        prompted = []
        for did, because in sorted(found.items()):
            if did not in docs or did in waiting:
                continue
            key = "|".join(
                sorted(
                    [f"d:{g['statement_id']}" for g in because["deviated"]]
                    + [
                        f"u:{g['statement_id']}:{g['system_id']}:{g['sub_control_id']}"
                        for g in because["unchecked"]
                    ]
                )
            )
            if (did, key) in asked:
                continue
            reasons = []
            if because["deviated"]:
                reasons.append(
                    "most of the systems they apply to deviate from some of its statements"
                )
            if because["unchecked"]:
                reasons.append(
                    "some of its statements lead to controls no machine has checked "
                    f"for {LONG_UNCHECKED_DAYS} days or more"
                )
            jobs.append(
                self.create_job(
                    principal,
                    "review",
                    f"Review '{docs[did]['title']}': {' and '.join(reasons)}. "
                    "Is the norm right, and can it be checked as written?",
                    {"item_ids": [did], "results": {"key": key, **because}},
                    f"reviewjob:{did}:results:{_digest(key)}",
                )["job_id"]
            )
            prompted.append(did)
        return {
            "jobs": jobs,
            "documents": [did for did, _ in due],
            "documents_for_results": prompted,
        }


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _results_for_review(results: dict[str, Any] | None) -> dict[str, Any] | None:
    """The results that prompted a review, as the Review agent reads them."""
    if not results:
        return None
    return {
        "statements_widely_deviated_from": [
            {k: g[k] for k in ("statement_id", "systems", "deviating", "excepted")}
            for g in results["deviated"]
        ],
        "controls_long_unchecked": [
            {
                k: g.get(k)
                for k in (
                    "statement_id",
                    "system_id",
                    "sub_control_id",
                    "common_control_id",
                    "result",
                    "days",
                    "unbound_reason",
                    "unbound_classes",
                )
            }
            for g in results["unchecked"]
        ],
    }
