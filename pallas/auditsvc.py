"""Audit support (DESIGN 6.2; TOOLS 2.9).

A person in the governance function opens an audit: its period, the sources
it is against, the systems in it, and the auditors given access. Pallas
assembles the package from what it holds, cites Nomos's results beside each
expected control, and says where a result cannot answer for the period.
An auditor raises evidence requests against a control and a system; each is
routed to the control's owner, who answers with a reference to where the
evidence is held. Pallas stores the reference, never the evidence.

An auditor reads one audit, while it is open, and nothing else through
these tools."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .authority import AUDIT, GOVERNANCE, roles
from .model import Op, PallasError, Principal
from .resultsvc import KIND as RESULT
from .resultsvc import UNCHECKED, shown
from .store import new_id

KIND = "audit"
REQUEST = "evidence_request"
MAX_AUDITORS = 20
MAX_TEXT = 4000
# The kinds of record whose changes within the period the package lists.
HISTORY = ("expected_control", "exception", "scoping_decision")


def _day(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise PallasError("invalid_input", "a date, YYYY-MM-DD", field) from None


def _at(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def _stamp(at: datetime | None) -> str | None:
    return at and at.astimezone(UTC).isoformat().replace("+00:00", "Z")


class AuditsMixin:
    # --- opening, closing ---------------------------------------------------------------

    def draft_audit(
        self,
        principal: Principal,
        *,
        name: str,
        period_from: str,
        period_to: str,
        source_ids: list[str],
        system_ids: list[str],
        auditors: list[str],
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """The governance function drafts an audit; a person in it opens it
        with `commit_audit`."""
        name = self._text(name, "name")
        rationale = self._text(rationale, "rationale")
        start, end = _day(period_from, "period_from"), _day(period_to, "period_to")
        if end < start:
            raise PallasError("invalid_input", "the period ends before it starts", "period_to")
        if not source_ids:
            raise PallasError("invalid_input", "at least one source", "source_ids")
        if not system_ids:
            raise PallasError("invalid_input", "at least one system", "system_ids")
        auditors = sorted({self._text(a, "auditors").lower() for a in auditors or []})
        if not auditors or len(auditors) > MAX_AUDITORS:
            raise PallasError("invalid_input", f"from 1 to {MAX_AUDITORS} auditors", "auditors")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            if start > tx.today():
                raise PallasError("invalid_input", "the period has not started", "period_from")
            for sid in source_ids:
                if tx.get("source", sid) is None:
                    raise PallasError("not_found", f"no source {sid}")
            for sid in system_ids:
                if tx.get("system", sid) is None:
                    raise PallasError("not_found", f"no system {sid}")
            aid = new_id("aud")
            audit = {
                "name": name,
                "period_from": start.isoformat(),
                "period_to": end.isoformat(),
                "source_ids": sorted(set(source_ids)),
                "system_ids": sorted(set(system_ids)),
                "auditors": auditors,
                "rationale": rationale,
                "state": "draft",
                "drafted_by": principal.id,
                "opened_by": None,
                "opened_on": None,
                "closed_on": None,
            }
            result = {"audit_id": aid, "state": "draft"}
            entry = tx.append(
                "audit_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=KIND, id=aid, data=audit)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def _move_audit(
        self, principal: Principal, audit_id: str, expect: str, state: str, entry_type: str
    ) -> dict[str, Any]:
        self._human(principal)
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            audit = tx.get(KIND, audit_id)
            if audit is None:
                raise PallasError("not_found", f"no audit {audit_id}")
            if audit["state"] != expect:
                raise PallasError("conflict", f"the audit is {audit['state']}")
            today = tx.today().isoformat()
            after = audit | {"state": state}
            if state == "open":
                after |= {"opened_by": principal.id, "opened_on": today}
            if state == "closed":
                after |= {"closed_on": today}
            result = {"audit_id": audit_id, "state": state}
            entry = tx.append(
                entry_type,
                principal,
                f"{audit['name']}: {state}",
                payload={"result": result},
                ops=[Op(op="put", kind=KIND, id=audit_id, data=after)],
            )
        return result | {"ledger_ref": [entry.id]}

    def commit_audit(self, principal: Principal, audit_id: str) -> dict[str, Any]:
        """A person in the governance function opens a drafted audit: from
        now its auditors can read its package and raise requests. Human-only."""
        return self._move_audit(principal, audit_id, "draft", "open", "audit_opened")

    def decline_audit(self, principal: Principal, audit_id: str) -> dict[str, Any]:
        return self._move_audit(principal, audit_id, "draft", "declined", "audit_declined")

    def close_audit(self, principal: Principal, audit_id: str) -> dict[str, Any]:
        """Close an audit: its auditors can read nothing more of it. Human-only."""
        return self._move_audit(principal, audit_id, "open", "closed", "audit_closed")

    # --- who may see an audit -----------------------------------------------------------

    @staticmethod
    def _audit_staff(r, principal: Principal) -> bool:
        return principal.job_id is None and bool({GOVERNANCE, AUDIT} & roles(r, principal.id))

    def _audit_for(self, r, principal: Principal, audit_id: str) -> dict[str, Any]:
        """The audit, if the caller may read it: the governance function and
        audit see every audit; an auditor, only one naming them, while open.
        Anyone else is told there is no such audit."""
        audit = r.get(KIND, audit_id)
        if audit is not None:
            if self._audit_staff(r, principal):
                return audit
            if audit["state"] == "open" and principal.id.lower() in audit["auditors"]:
                return audit
        raise PallasError("not_found", f"no audit {audit_id}")

    def is_guest(self, principal: Principal) -> bool:
        """An auditor from outside the company: named as an auditor of some
        audit, with no role in Pallas and not in the company's directory.
        A guest reads their audits and nothing else (STACK 10)."""
        if principal.job_id is not None:
            return False
        who = principal.id.lower()
        with self.store.reader() as r:
            if not any(who in a["auditors"] for _, a in r.list(KIND)):
                return False
            return not roles(r, principal.id) and r.get("person", who) is None

    def list_audits(self, principal: Principal) -> list[dict[str, Any]]:
        with self.store.reader() as r:
            staff = self._audit_staff(r, principal)
            who = principal.id.lower()
            return [
                {"audit_id": aid, **a}
                for aid, a in r.list(KIND)
                if staff or (a["state"] == "open" and who in a["auditors"])
            ]

    # --- the package --------------------------------------------------------------------

    def get_audit_package(
        self, principal: Principal, audit_id: str, as_of: str | None = None
    ) -> dict[str, Any]:
        """Everything Pallas holds for an audit: the documents in force in
        the period with their approvals; the scoping decisions and rules
        with their reasoning; each system's expected controls under the
        audit's sources as of a date in the period (its last day by
        default), each with the results read from Nomos across the period;
        exceptions granted; acknowledgements; and what changed in the
        period. What a result cannot answer for is listed to be answered by
        hand."""
        with self.store.reader(consistent=True) as r:
            audit = self._audit_for(r, principal, audit_id)
            first = date.fromisoformat(audit["period_from"])
            last = date.fromisoformat(audit["period_to"])
            today = r.today()
            day = _day(as_of, "as_of") if as_of else min(last, today)
            if not first <= day <= last:
                raise PallasError("invalid_input", "a date within the audit's period", "as_of")
            if day > today:
                raise PallasError("invalid_input", "not after today", "as_of")
            start = _at(first)
            end = min(_at(last + timedelta(days=1)), self.store.clock())
            at = _at(day + timedelta(days=1)) - timedelta(microseconds=1)
            at = min(at, self.store.clock())
            cursor = r.position()
            documents = self._audit_documents(r, first, last)
            package = {
                "audit": {"audit_id": audit_id, **audit},
                "as_of": day.isoformat(),
                "cursor": str(cursor),
                "generated_at": _stamp(self.store.clock()),
                "documents": documents,
                "scoping": self._audit_scoping(r, audit, at),
                "systems": self._audit_systems(r, audit, at, start, end),
                "exceptions": self._audit_exceptions(r, audit, first, last),
                "acknowledgements": self._audit_acknowledgements(
                    r, [d["document_id"] for d in documents], last
                ),
                "changes": self._audit_changes(r, audit, start, end),
                "results": self._freshness(),
            }
        unanswered = [
            {
                "system_id": s["system_id"],
                "sub_control_id": c["sub_control_id"],
                "common_control_id": c["common_control_id"],
                "owner": c["owner"],
                "because": c["answer_by_hand"],
            }
            for s in package["systems"]
            for c in s["expected_controls"]
            if c["answer_by_hand"]
        ]
        package["to_answer_by_hand"] = unanswered
        package["counts"] = {
            "documents": len(package["documents"]),
            "systems": len(package["systems"]),
            "expected_controls": sum(len(s["expected_controls"]) for s in package["systems"]),
            "exceptions": len(package["exceptions"]),
            "to_answer_by_hand": len(unanswered),
        }
        return package

    def get_audit_bundle(
        self, principal: Principal, audit_id: str, as_of: str | None = None
    ) -> dict[str, Any]:
        """The package as one zip file to download, with each document in
        full, its lists as CSV, the evidence requests, and a manifest giving
        the SHA-256 of every file. For whoever may read the package."""
        from . import auditbundle

        package = self.get_audit_package(principal, audit_id, as_of)
        with self.store.reader() as r:
            markdown = {
                key: (r.get("document_version", key) or {}).get("markdown")
                for key in (f"{d['document_id']}@{d['version']}" for d in package["documents"])
            }
        requests = self.list_evidence_requests(principal, audit_id)
        name, content, manifest = auditbundle.build(package, markdown, requests)
        return {"filename": name, "content": content, "manifest": manifest}

    @staticmethod
    def _audit_documents(r, first: date, last: date) -> list[dict[str, Any]]:
        """Each version of a policy or standard in force at some time in the
        period, with who approved it and when."""
        by_doc: dict[str, list[dict[str, Any]]] = {}
        for _, v in r.list("document_version"):
            by_doc.setdefault(v["document_id"], []).append(v)
        out = []
        for did, versions in sorted(by_doc.items()):
            doc = r.get("document", did) or {}
            versions.sort(key=lambda v: v["version"])
            retired = doc.get("retired_from")
            for i, v in enumerate(versions):
                until = versions[i + 1]["effective_from"] if i + 1 < len(versions) else retired
                if v["effective_from"] > last.isoformat():
                    continue
                if until and until <= first.isoformat():
                    continue
                out.append(
                    {
                        "document_id": did,
                        "kind": doc.get("kind"),
                        "title": doc.get("title"),
                        "owner": doc.get("owner"),
                        "version": v["version"],
                        "in_force_from": v["effective_from"],
                        "in_force_until": until,
                        "approved_by": v.get("approved_by"),
                        "approved_at": v.get("approved_at"),
                        "statements": v["statements"],
                    }
                )
        return out

    @staticmethod
    def _audit_scoping(r, audit: dict[str, Any], at: datetime) -> dict[str, Any]:
        # A rule names a source by its key, whichever version is adopted.
        keys = {(r.get("source", sid) or {}).get("key") for sid in audit["source_ids"]}
        systems = set(audit["system_ids"])
        rules = [
            {"rule_id": rid, **x}
            for rid, x in r.list("scoping_rule", as_of=at)
            if x["applies"].get("source_key") in keys or x["applies"].get("document_id")
        ]
        decisions = [
            {"decision_id": did, **x}
            for did, x in r.list("scoping_decision", as_of=at)
            if x["system_id"] in systems
        ]
        return {"rules": rules, "decisions": decisions}

    def _audit_systems(
        self, r, audit: dict[str, Any], at: datetime, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """Each system's expected controls under the audit's sources, as of
        the date asked, with the results held across the period."""
        sources = set(audit["source_ids"])
        out = []
        for system_id in audit["system_ids"]:
            system = r.get("system", system_id, as_of=at) or {}
            rows = self._held(r, [system_id], at)
            held = dict(r.list(RESULT, where={"system_id": system_id}, as_of=at))
            over = {}
            for v in r.during(RESULT, start, end, where={"system_id": system_id}):
                over.setdefault(v.id, []).append(v)
            controls = []
            for key, row in sorted(rows.items(), key=lambda x: x[1]["sub_control"]["id"]):
                paths = [
                    p for p in row["provenance"] if (p.get("source") or {}).get("id") in sources
                ]
                if not paths:
                    continue
                record = held.get(key)
                seen = [
                    {
                        "result": v.data["result"],
                        "from": _stamp(max(v.effective_from, start)),
                        "until": _stamp(min(v.effective_to, end) if v.effective_to else None),
                        "evaluated_at": v.data.get("evaluated_at"),
                        "cursor": v.data.get("cursor"),
                    }
                    for v in over.get(key, [])
                ]
                controls.append(
                    {
                        "sub_control_id": row["sub_control"]["id"],
                        "common_control_id": row["common_control"]["id"],
                        "owner": (row["sub_control"].get("owner") or {}).get("email"),
                        "basis": row["basis"],
                        "effective_from": row["effective_from"],
                        "requirements": [
                            {
                                "source_id": p["source"]["id"],
                                "ref": (p.get("requirement") or {}).get("ref"),
                            }
                            for p in paths
                        ],
                        "exception": row.get("exception"),
                        "result": shown(record, row.get("exception")),
                        "cited": record
                        and {
                            k: record.get(k)
                            for k in ("since", "evaluated_at", "coverage", "evidence", "cursor")
                        },
                        "results_in_period": seen,
                        "answer_by_hand": _by_hand(record, seen, start),
                    }
                )
            out.append(
                {
                    "system_id": system_id,
                    "name": system.get("name"),
                    "expected_controls": controls,
                }
            )
        return out

    @staticmethod
    def _audit_exceptions(r, audit: dict[str, Any], first: date, last: date) -> list[dict]:
        systems = set(audit["system_ids"])
        return [
            {
                "exception_id": eid,
                **{
                    k: x.get(k)
                    for k in (
                        "system_id",
                        "sub_control_id",
                        "common_control_id",
                        "state",
                        "reason",
                        "instead",
                        "requested_by",
                        "requested_on",
                        "granted_by",
                        "granted_on",
                        "until",
                        "decision_rationale",
                    )
                },
            }
            for eid, x in r.list("exception")
            if x["system_id"] in systems
            and x.get("granted_on")
            and x["granted_on"] <= last.isoformat()
            and x["until"] >= first.isoformat()
        ]

    @staticmethod
    def _audit_acknowledgements(r, document_ids: list[str], last: date) -> list[dict]:
        """Each acceptance of a document in the package made by the end of
        the period: who accepted which version, on what day."""
        wanted = set(document_ids)
        out = []
        for aid, _ in r.list("acknowledgement"):
            for v in r.history("acknowledgement", aid):
                if v.recorded_to is not None:  # a belief since corrected
                    continue
                a = v.data
                if a["document_id"] in wanted and a["on"] <= last.isoformat():
                    out.append({k: a[k] for k in ("person", "document_id", "version", "on")})
        return sorted(out, key=lambda a: (a["document_id"], a["person"], a["version"]))

    @staticmethod
    def _audit_changes(
        r, audit: dict[str, Any], start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """What began or ended within the period for the audit's systems,
        with the ledger position that wrote it."""
        systems = set(audit["system_ids"])
        out = []
        for kind in HISTORY:
            for v in r.during(kind, start, end):
                if v.data.get("system_id") not in systems:
                    continue
                began = start <= v.effective_from < end
                ended = v.effective_to is not None and start <= v.effective_to < end
                if not (began or ended):
                    continue
                out.append(
                    {
                        "kind": kind,
                        "id": v.id,
                        "system_id": v.data["system_id"],
                        "from": _stamp(v.effective_from),
                        "until": _stamp(v.effective_to),
                        "seq": v.seq,
                    }
                )
        return sorted(out, key=lambda c: (c["from"], c["kind"], c["id"]))

    # --- evidence requests --------------------------------------------------------------

    def raise_evidence_request(
        self,
        principal: Principal,
        audit_id: str,
        *,
        system_id: str,
        sub_control_id: str | None = None,
        common_control_id: str | None = None,
        request: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """An auditor asks for evidence that a control operated on a system.
        The request goes to the control's owner."""
        request = self._text(request, "request")
        rationale = self._text(rationale, "rationale")
        if len(request) > MAX_TEXT:
            raise PallasError("invalid_input", f"at most {MAX_TEXT} characters", "request")
        if bool(sub_control_id) == bool(common_control_id):
            raise PallasError(
                "invalid_input", "name a sub-control or a common control", "sub_control_id"
            )
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            audit = self._audit_for(tx, principal, audit_id)
            if audit["state"] != "open":
                raise PallasError("conflict", f"the audit is {audit['state']}")
            if system_id not in audit["system_ids"]:
                raise PallasError("invalid_input", "not a system in this audit", "system_id")
            rows = self._held(tx, [system_id])
            if sub_control_id:
                sub = tx.get("sub_control", sub_control_id)
                if sub is None:
                    raise PallasError("not_found", f"no sub-control {sub_control_id}")
                ccid = sub["common_control_id"]
                # A sub-control has no owner of its own: its common control's answers.
                owner = (tx.get("common_control", ccid) or {}).get("owner")
                expected = any(x["sub_control"]["id"] == sub_control_id for x in rows.values())
            else:
                cc = tx.get("common_control", common_control_id)
                if cc is None:
                    raise PallasError("not_found", f"no common control {common_control_id}")
                owner, ccid = cc.get("owner"), common_control_id
                expected = any(x["common_control"]["id"] == ccid for x in rows.values())
            rid = new_id("evr")
            data = {
                "audit_id": audit_id,
                "system_id": system_id,
                "sub_control_id": sub_control_id,
                "common_control_id": ccid,
                "request": request,
                "raised_by": principal.id,
                "raised_on": tx.today().isoformat(),
                # Nobody owns it yet: the governance function answers.
                "assigned_to": (owner or GOVERNANCE).lower(),
                "expected_now": expected,
                "state": "open",
                "answer": None,
            }
            result = {"request_id": rid, "state": "open", "assigned_to": data["assigned_to"]}
            entry = tx.append(
                "evidence_requested",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=REQUEST, id=rid, data=data)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def answer_evidence_request(
        self,
        principal: Principal,
        request_id: str,
        *,
        reference: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """The owner a request was routed to answers it with where the
        evidence is held, and a note. Pallas keeps the reference only."""
        reference = self._text(reference, "reference")
        note = self._text(rationale, "rationale")
        if len(reference) > 1000:
            raise PallasError("invalid_input", "at most 1000 characters", "reference")
        if len(note) > MAX_TEXT:
            raise PallasError("invalid_input", f"at most {MAX_TEXT} characters", "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            req = tx.get(REQUEST, request_id)
            mine = req is not None and (
                principal.id.lower() == req["assigned_to"] or GOVERNANCE in roles(tx, principal.id)
            )
            if not mine:
                raise PallasError("not_found", f"no request {request_id} for you to answer")
            if principal.job_id is not None:
                raise PallasError("not_permitted_for_tier", "a platform agent cannot answer")
            if req["state"] != "open":
                raise PallasError("conflict", f"the request is {req['state']}")
            audit = tx.get(KIND, req["audit_id"])
            if audit["state"] != "open":
                raise PallasError("conflict", f"the audit is {audit['state']}")
            answer = {
                "reference": reference,
                "note": note,
                "answered_by": principal.id,
                "answered_on": tx.today().isoformat(),
            }
            result = {"request_id": request_id, "state": "answered"}
            entry = tx.append(
                "evidence_answered",
                principal,
                note,
                payload={"result": result},
                ops=[
                    Op(
                        op="put",
                        kind=REQUEST,
                        id=request_id,
                        data=req | {"state": "answered", "answer": answer},
                    )
                ],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def list_evidence_requests(
        self,
        principal: Principal,
        audit_id: str | None = None,
        state: str | None = None,
        assigned_to: str | None = None,
    ) -> list[dict[str, Any]]:
        """Requests the caller may see: those of an audit they can read, and
        those routed to them."""
        with self.store.reader() as r:
            if audit_id:
                self._audit_for(r, principal, audit_id)
            staff = self._audit_staff(r, principal)
            who = principal.id.lower()
            readable = (
                {aid for aid, _ in r.list(KIND)}
                if staff
                else {x["audit_id"] for x in self.list_audits(principal)}
            )
            out = []
            for rid, x in r.list(REQUEST):
                if not (x["audit_id"] in readable or x["assigned_to"] == who):
                    continue
                if audit_id and x["audit_id"] != audit_id:
                    continue
                if state and x["state"] != state:
                    continue
                if assigned_to and x["assigned_to"] != assigned_to.lower():
                    continue
                out.append({"request_id": rid, **x})
        return out

    def _audit_actions(self, principal: Principal) -> dict[str, list[dict[str, Any]]]:
        """For list_my_actions: requests to answer, and audits to open."""
        who = principal.id.lower()
        with self.store.reader() as r:
            gov = GOVERNANCE in roles(r, principal.id) and principal.job_id is None
            answer = [
                {
                    k: x[k]
                    for k in (
                        "audit_id",
                        "system_id",
                        "sub_control_id",
                        "common_control_id",
                        "request",
                    )
                }
                | {
                    "request_id": rid,
                    "system_name": (r.get("system", x["system_id"]) or {}).get("name"),
                }
                for rid, x in r.list(REQUEST, where={"state": "open"})
                if x["assigned_to"] == who or (gov and x["assigned_to"] == GOVERNANCE)
            ]
            drafts = (
                [
                    {"audit_id": aid, "name": a["name"], "drafted_by": a["drafted_by"]}
                    for aid, a in r.list(KIND, where={"state": "draft"})
                ]
                if gov
                else []
            )
        return {"evidence_requests_to_answer": answer, "audits_to_open": drafts}


def _by_hand(record: dict[str, Any] | None, seen: list[dict[str, Any]], start: datetime) -> list:
    """Why the results cannot answer for the period on their own (DESIGN
    6.2): the control is unbound or partial now; at some time in the period
    the result was unknown, unbound or partial; or for part of it, or all,
    no result was read."""
    because = []
    if record is None:
        because.append("no result has been read")
    elif record["result"] in UNCHECKED:
        because.append(f"{record['result']} now")
    earlier = {s["result"] for s in seen} & {"unknown", *UNCHECKED}
    if earlier:
        because.append("in the period it was " + ", ".join(sorted(earlier)))
    if seen and seen[0]["from"] != _stamp(start):
        because.append("no result was read for the start of the period")
    return because
