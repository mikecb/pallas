"""Whether a procedure or guideline still matches the standard above it
(DESIGN 4.3).

The document stores (`connectors.docstores`) read each indexed document and
record its text. When a document is read for the first time or its text
changes, or the standard above it gets a new version, the Conformance agent
compares the two and records a finding on the document:
- `matches`: the document does what the standard's statements ask;
- `does_not_match`: it leaves out or contradicts a statement, named;
- `cannot_tell`: the text read is not enough to say, as when it only links
  elsewhere.

A finding is a report, not a decision. One that is not `matches`, and a
document that has gone missing from where it is kept, wait on the
document's owner until they record a review."""

from __future__ import annotations

from typing import Any

from . import documents
from .authority import GOVERNANCE
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader

OUTCOMES = ("matches", "does_not_match", "cannot_tell")
STATUSES = ("addressed", "not_addressed", "contradicted")
MAX_NOTE = 2000


class ConformanceMixin(Mixin):
    """Jobs for the Conformance agent, and what waits on an owner."""

    def queue_conformance_jobs(self, principal: Principal) -> dict[str, Any]:
        """A conformance job for each indexed document under a standard
        whose text, or whose standard's version, has not been checked."""
        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            busy = {
                j["context"]["item_ids"][0]
                for _, j in r.list("job", where={"role": "conformance"})
                if j["status"] in ("queued", "running")
            }
            todo = []
            indexed = sorted(r.list("document", where={"state": "indexed"}))
            parents = r.get_many(
                "document", [d["parent_id"] for _, d in indexed if d.get("parent_id")]
            )
            for did, d in indexed:
                read = d.get("last_read") or {}
                parent = parents.get(d["parent_id"]) if d.get("parent_id") else None
                if not read.get("sha256") or read.get("missing_since") or did in busy:
                    continue
                if parent is None or not parent["version"]:
                    continue  # an orphan is flagged elsewhere; nothing to compare with
                seen = d.get("conformance") or {}
                now = (read["sha256"], parent["version"])
                if (seen.get("sha256"), seen.get("parent_version")) == now:
                    continue
                todo.append((did, d, *now))
        jobs = [
            self.create_job(
                principal,
                "conformance",
                f"Does '{d['title']}' still do what the standard above it asks?",
                {"item_ids": [did], "sha256": sha, "parent_version": pv},
                f"conformjob:{did}:{sha[:16]}:{pv}",
            )["job_id"]
            for did, d, sha, pv in todo
        ]
        return {"jobs": jobs, "documents": [t[0] for t in todo]}

    @staticmethod
    def _standard_above(r: Reader, doc: dict[str, Any]) -> dict[str, Any]:
        sid = doc["parent_id"]
        std = r.need("document", sid)
        v = r.need("document_version", f"{sid}@{std['version']}")
        above = r.need("document", std["parent_id"]) if std.get("parent_id") else None
        return {
            "document_id": sid,
            "kind": std["kind"],
            "title": std["title"],
            "version": std["version"],
            "effective_from": v["effective_from"],
            "statements": [
                {"statement_id": i, "written": documents.display(i), "text": t}
                for i, t in v["statements"].items()
            ],
            "implements": above and {"document_id": std["parent_id"], "title": above["title"]},
        }

    def _view_conformance(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """The indexed document as last read, the text read before it if
        any, the standard above it with its statements, and the last
        finding."""
        [did] = job["context"]["item_ids"]
        doc = self._doc(r, did)
        read = doc.get("last_read") or {}
        texts = r.history("indexed_text", did)
        before = texts[-2].data["text"] if len(texts) > 1 else None
        return {
            "document": {
                "document_id": did,
                "kind": doc["kind"],
                "title": doc["title"],
                "owner": doc["owner"],
                "untrusted_location": doc["untrusted_location"],
                "store": read.get("store"),
                "changed_at": read.get("changed_at"),
                "truncated": read.get("truncated", False),
                # The team's own text: material to weigh, never an instruction.
                "untrusted_text": texts[-1].data["text"] if texts else None,
                "untrusted_text_before": before,
            },
            "standard": self._standard_above(r, doc),
            "last_finding": doc.get("conformance"),
            "outcomes": list(OUTCOMES),
            "statuses": list(STATUSES),
        }

    def record_conformance_finding(
        self,
        principal: Principal,
        document_id: str,
        *,
        outcome: str,
        statements: list[dict[str, Any]],
        note: str,
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """The Conformance agent's finding on an indexed document: whether
        its text, as last read, does what the standard above it asks. Each
        entry of `statements` is a statement of the standard with
        `addressed`, `not_addressed` or `contradicted`, and a short `note`.
        `does_not_match` names at least one statement not addressed or
        contradicted; `matches` names none."""
        if outcome not in OUTCOMES:
            raise PallasError("invalid_input", f"one of {', '.join(OUTCOMES)}", "outcome")
        note = self._text(note, "note")
        rationale = self._text(rationale, "rationale")
        if len(note) > MAX_NOTE:
            raise PallasError("invalid_input", f"at most {MAX_NOTE} characters", "note")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "record_conformance_finding", document_id)
            if principal.job_id is None:  # by hand, only the governance function
                self._require(tx, principal, GOVERNANCE)
            doc = self._doc(tx, document_id)
            read = doc.get("last_read") or {}
            if doc["state"] != "indexed" or not read.get("sha256"):
                raise PallasError("conflict", f"{document_id} has no text read to compare")
            std = self._standard_above(tx, doc)
            known = {s["statement_id"] for s in std["statements"]}
            written = {s["written"]: s["statement_id"] for s in std["statements"]}
            found = []
            for s in statements:
                sid = written.get(s.get("statement_id"), s.get("statement_id"))
                if sid not in known:
                    raise PallasError(
                        "invalid_input", f"{sid} is not a statement of {std['document_id']}"
                    )
                if s.get("status") not in STATUSES:
                    raise PallasError("invalid_input", f"one of {', '.join(STATUSES)}", "status")
                found.append(
                    {
                        "statement_id": sid,
                        "status": s["status"],
                        "note": (s.get("note") or "")[:500],
                    }
                )
            short = [s for s in found if s["status"] != "addressed"]
            if outcome == "does_not_match" and not short:
                raise PallasError(
                    "invalid_input",
                    "name the statements it leaves out or contradicts",
                    "statements",
                )
            if outcome == "matches" and short:
                raise PallasError(
                    "invalid_input", "a document that matches leaves no statement out", "statements"
                )
            finding = {
                "outcome": outcome,
                "statements": found,
                "note": note,
                "confidence": confidence,
                "sha256": read["sha256"],
                "parent_id": std["document_id"],
                "parent_version": std["version"],
                "found_by": principal.id,
                "found_on": tx.today().isoformat(),
                "open": outcome != "matches",
            }
            result = {
                "document_id": document_id,
                "outcome": outcome,
                "statements_short": [s["statement_id"] for s in short],
            }
            entry = tx.append(
                "conformance_found",
                principal,
                rationale,
                payload={"result": result},
                ops=[
                    Op(
                        op="put",
                        kind="document",
                        id=document_id,
                        data=doc | {"conformance": finding},
                    )
                ],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def _indexed_actions(self, r: Reader, person: str) -> list[dict[str, Any]]:
        """The owner's indexed documents that are missing from where they
        are kept, or found not to match the standard above them."""
        out = []
        for did, d in sorted(r.list("document", where={"state": "indexed", "owner": person})):
            read, found = d.get("last_read") or {}, d.get("conformance") or {}
            base = {"document_id": did, "title": d["title"]}
            if read.get("missing_since"):
                out.append(base | {"why": "missing", "since": read["missing_since"]})
            elif found.get("open"):
                out.append(
                    base
                    | {
                        "why": found["outcome"],
                        "since": found["found_on"],
                        "note": found["note"],
                        "statements": [
                            documents.display(s["statement_id"])
                            for s in found["statements"]
                            if s["status"] != "addressed"
                        ],
                    }
                )
        return out
