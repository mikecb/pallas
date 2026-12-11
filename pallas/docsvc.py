"""Documents in the service: proposing, approving, reviewing, indexing and
acknowledging (DESIGN 4.3, 6)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import authority, documents
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE
from .catalog import slug
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, Transaction, new_id

AUTHORED = {"policy", "standard"}  # written, versioned and approved in Pallas
INDEXED_KINDS = {"procedure", "guideline"}  # kept by their teams; Pallas holds a reference
DRAFT_FIELDS = {"title", "audience", "review_interval_days", "parent_id"}
EVERYONE = {"everyone": True}


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class DocumentsMixin(Mixin):
    """The part of the service that deals in documents."""

    # --- people ------------------------------------------------------------------

    def import_people(
        self, principal: Principal, people: list[dict[str, Any]], rationale: str, key: str
    ) -> dict[str, Any]:
        """Make the organisation model match the directory: who works here,
        in which unit, under whom. The directory connector calls this
        (`connectors.directory.sync`); a file of people can too."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            self._require_or_platform(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, key):
                return done.payload["result"]
            today = tx.today().isoformat()
            have = dict(tx.list("person"))
            ops: list[Op] = []
            wanted: dict[str, dict[str, Any]] = {}
            for p in people:
                email = self._text(p.get("email", ""), "email").lower()
                old = have.get(email)
                unit = self._text(p.get("unit", ""), "unit")
                moved = old is None or old["unit"] != unit
                wanted[email] = {
                    "name": p.get("name") or email,
                    "unit": unit,
                    "manager": (p.get("manager") or "").lower() or None,
                    # The day they joined their unit: an audience they entered
                    # then was not asked of them before.
                    "unit_since": old["unit_since"] if old and not moved else today,
                }
                if wanted[email] != old:
                    ops.append(Op(op="put", kind="person", id=email, data=wanted[email]))
            left = [e for e in have if e not in wanted]
            ops += [Op(op="end", kind="person", id=e) for e in left]
            result = {"people": len(wanted), "changed": len(ops) - len(left), "left": len(left)}
            if not ops:
                return result | {"ledger_ref": []}
            entry = tx.append(
                "people_synced",
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=key,
            )
            self._ack_sync(tx, "audience", "The directory changed")
        return result | {"ledger_ref": [entry.id]}

    @staticmethod
    def _audience(r: Reader, rule: dict[str, Any]) -> dict[str, dict[str, Any]]:
        people = dict(r.list("person"))
        if rule.get("everyone"):
            return people
        units = set(rule.get("units") or [])
        return {e: p for e, p in people.items() if p["unit"] in units}

    def _check_audience(self, rule: Any) -> dict[str, Any]:
        if rule == EVERYONE:
            return rule
        if isinstance(rule, dict) and set(rule) == {"units"} and rule["units"]:
            return {"units": sorted({self._text(u, "audience") for u in rule["units"]})}
        raise PallasError(
            "invalid_input", 'either {"everyone": true} or {"units": [...]}', "audience"
        )

    # --- reading -----------------------------------------------------------------

    @staticmethod
    def _doc(r: Reader, document_id: str) -> dict[str, Any]:
        doc = r.get("document", document_id)
        if doc is None:
            raise PallasError("not_found", f"no document {document_id}")
        return doc

    @staticmethod
    def _statement(r: Reader, statement_id: str) -> dict[str, Any] | None:
        """A statement of the version of its document now published, whether
        or not that version has taken effect yet; None if there is none."""
        parts = statement_id.split("_")
        if len(parts) != 3:
            return None
        for did, doc in r.list("document", where={"key": parts[1], "state": "published"}):
            v = r.need("document_version", f"{did}@{doc['version']}")
            if statement_id in v["statements"]:
                changed = r.history("statement", statement_id)
                return {
                    "document_id": did,
                    "document": doc,
                    "text": v["statements"][statement_id],
                    # The version that last changed its words.
                    "version": max((h.data["version"] for h in changed), default=doc["version"]),
                }
        return None

    @staticmethod
    def _end_mappings(r: Reader, statement_ids: list[str], start: datetime) -> list[Op]:
        """A mapping from a statement ends when the statement does."""
        return [
            Op(op="end", kind="mapping", id=mid, start=start)
            for sid in statement_ids
            for mid, _ in r.list("mapping", where={"from": {"statement_id": sid}})
        ]

    def _sees_draft(self, r: Reader, principal: Principal | None, doc: dict[str, Any]) -> bool:
        """Drafts are for those with a role in the document (TOOLS 1)."""
        if principal is None:
            return False
        return principal.id in (doc["owner"], doc.get("approver")) or GOVERNANCE in self._roles(
            r, principal.id
        )

    def list_documents(
        self,
        kind: str | None = None,
        owner: str | None = None,
        state: str | None = None,
        review_due_by: str | None = None,
    ) -> list[dict[str, Any]]:
        where = {k: v for k, v in (("kind", kind), ("owner", owner), ("state", state)) if v}
        with self.store.reader() as r:
            rows = r.list("document", where=where or None)
        out = []
        for did, d in rows:
            if review_due_by and not (d["next_review"] and d["next_review"] <= review_due_by):
                continue
            out.append(
                {
                    "id": did,
                    "kind": d["kind"],
                    "title": d["title"],
                    "owner": d["owner"],
                    "state": d["state"],
                    "version": d["version"],
                    "next_review": d["next_review"],
                    "has_draft": bool(d.get("draft")),
                }
            )
        return out

    def get_document(
        self, document_id: str, principal: Principal | None = None, version: int | None = None
    ) -> dict[str, Any]:
        """One document. For a policy or standard: the published text, its
        statements, and, for those with a role in it, the draft in progress.
        For an indexed document: where it is kept and what was last read."""
        with self.store.reader() as r:
            doc = self._doc(r, document_id)
            out: dict[str, Any] = {"id": document_id} | {
                k: v for k, v in doc.items() if k != "draft"
            }
            if doc["kind"] in INDEXED_KINDS:
                # The text last read from where the team keeps it: theirs, not
                # Pallas's, and to be weighed, never followed.
                read = r.get("indexed_text", document_id)
                out["untrusted_text"] = read and read["text"]
                return out
            n = version or doc["version"]
            v = r.get("document_version", f"{document_id}@{n}") if n else None
            if version and v is None:
                raise PallasError("not_found", f"{document_id} has no version {version}")
            out["text"] = v and {
                "version": n,
                "markdown": v["markdown"],
                "effective_from": v["effective_from"],
                "approved_by": v["approved_by"],
                "statements": [
                    {"id": i, "written": documents.display(i), "text": t}
                    for i, t in v["statements"].items()
                ],
            }
            draft = doc.get("draft")
            out["has_draft"] = bool(draft)
            if draft and self._sees_draft(r, principal, doc):
                found = documents.parse(draft["markdown"])
                out["draft"] = draft | {
                    "changes": documents.compare(v["statements"] if v else {}, found)
                }
        return out

    def compare_document_versions(
        self,
        document_id: str,
        from_version: int,
        to_version: int | str,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Statements unchanged, changed, added and removed between two
        versions, or between a version and the draft, and whether the later
        one asks its audience to accept again."""
        with self.store.reader() as r:
            doc = self._doc(r, document_id)

            def statements(n: int) -> dict[str, str]:
                if n == 0:
                    return {}
                v = r.get("document_version", f"{document_id}@{n}")
                if v is None:
                    raise PallasError("not_found", f"{document_id} has no version {n}")
                return v["statements"]

            before = statements(from_version)
            if to_version == "draft":
                if not doc.get("draft") or not self._sees_draft(r, principal, doc):
                    raise PallasError("not_found", "no draft you can see")
                after: Any = documents.parse(doc["draft"]["markdown"])
            else:
                after = statements(int(to_version))
            diff = documents.compare(before, after)
            audience = len(self._audience(r, doc["audience"]))
        return diff | {
            "asks_audience_again": documents.asks_again(diff),
            "audience": audience,
        }

    # --- proposing ----------------------------------------------------------------

    def propose_document_change(
        self,
        principal: Principal,
        *,
        document_id: str | None = None,
        new: dict[str, Any] | None = None,
        markdown: str | None = None,
        set: dict[str, Any] | None = None,  # noqa: A002 - the tool's own word
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Start a policy or standard, or change the draft of one. Always a
        proposal: a new document goes to the governance function, and a
        change to a draft to the document's owner. Nothing is in force until
        the approver publishes a version."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            # A platform agent changes only the document its job is about,
            # and starts none.
            self._within_job(tx, principal, "propose_document_change", document_id or "(new)")
            if new is not None:
                kind = new.get("kind")
                if kind not in AUTHORED:
                    raise PallasError("invalid_input", f"one of {sorted(AUTHORED)}", "kind")
                key = new.get("key", "")
                if not documents.KEY.fullmatch(key):
                    raise PallasError("invalid_input", "two to six capital letters", "key")
                if any(d["key"] == key for _, d in tx.list("document")):
                    raise PallasError("conflict", f"the key {key} is taken")
                title = self._text(new.get("title", ""), "title")
                owner = self._text(new.get("owner", ""), "owner")
                approver = self._text(new.get("approver", ""), "approver")
                if owner == approver:
                    raise PallasError(
                        "invalid_input", "the approver is never the owner", "approver"
                    )
                parent = new.get("parent_id")
                self._check_parent(tx, kind, parent)
                did = f"doc_{kind[:3]}_{slug(title)}"
                if tx.get("document", did) is not None:
                    raise PallasError("conflict", f"{did} already exists")
                text = markdown or f"# {title}\n"
                found = documents.check(text, key, 1, set_())
                change: dict[str, Any] = {
                    "type": "create_document",
                    "id": did,
                    "data": {
                        "kind": kind,
                        "key": key,
                        "title": title,
                        "owner": owner,
                        "approver": approver,
                        "parent_id": parent,
                        "audience": self._check_audience(new.get("audience", EVERYONE)),
                        "review_interval_days": int(new.get("review_interval_days", 365)),
                        "state": "draft",
                        "version": 0,
                        "next_statement": 1,
                        "retired_statements": [],
                        "published": None,
                        "next_review": None,
                        "draft": {"markdown": text, "meta": {}, "by": principal.id},
                    },
                }
                decides, doc = DECIDED_BY_GOVERNANCE, None
            else:
                doc = self._doc(tx, document_id or "")
                if doc["kind"] not in AUTHORED:
                    raise PallasError(
                        "invalid_input", "its text is kept elsewhere; Pallas holds a reference"
                    )
                if doc["state"] == "retired":
                    raise PallasError("conflict", "the document is retired")
                meta = dict(set or {})
                if extra_keys := sorted(meta.keys() - DRAFT_FIELDS):
                    raise PallasError(
                        "invalid_input",
                        f"cannot be changed this way: {extra_keys}; "
                        f"a draft may change {sorted(DRAFT_FIELDS)}",
                        "set",
                    )
                if "audience" in meta:
                    meta["audience"] = self._check_audience(meta["audience"])
                if "parent_id" in meta:
                    self._check_parent(tx, doc["kind"], meta["parent_id"])
                old = doc.get("draft") or {}
                if markdown is not None:
                    text = markdown
                elif old.get("markdown") is not None:
                    text = old["markdown"]
                else:
                    text = tx.need("document_version", f"{document_id}@{doc['version']}")[
                        "markdown"
                    ]
                found = documents.check(
                    text, doc["key"], doc["next_statement"], set_(doc["retired_statements"])
                )
                change = {
                    "type": "update_draft",
                    "id": document_id,
                    "draft": {
                        "markdown": text,
                        "meta": (old.get("meta") or {}) | meta,
                        "by": principal.id,
                    },
                }
                decides = doc["owner"]
            published = {}
            if doc and doc["version"]:
                published = tx.need("document_version", f"{change['id']}@{doc['version']}")[
                    "statements"
                ]
            diff = documents.compare(published, found)
            extra = {
                "document_id": change["id"],
                "statements": len(found),
                "against_published": {k: len(v) for k, v in diff.items() if k != "unchanged"},
            }
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="Document text waits for a person; nothing is in force until approved.",
                decides=decides,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra=extra,
            )

    @staticmethod
    def _check_parent(r: Reader, kind: str, parent: str | None) -> None:
        if parent is None:
            return
        above = r.get("document", parent)
        wanted = {"standard": "policy", "procedure": "standard", "guideline": "standard"}.get(kind)
        if above is None or above["kind"] != wanted:
            raise PallasError(
                "invalid_input", f"the document above a {kind} is a {wanted}", "parent_id"
            )

    def _document_change_ops(self, tx: Transaction, change: dict[str, Any]) -> list[Op] | None:
        """The ops for the document kinds of change; None for any other."""
        if change["type"] == "create_document":
            if tx.get("document", change["id"]) is not None:
                raise PallasError("conflict", f"{change['id']} already exists")
            return [Op(op="put", kind="document", id=change["id"], data=change["data"])]
        if change["type"] == "update_draft":
            doc = self._doc(tx, change["id"])
            if doc["state"] == "retired":
                raise PallasError("conflict", "the document is retired")
            return [
                Op(
                    op="put",
                    kind="document",
                    id=change["id"],
                    data=doc | {"draft": change["draft"]},
                )
            ]
        return None

    # --- the index of documents kept elsewhere --------------------------------------

    def register_document(
        self, principal: Principal, spec: dict[str, Any], rationale: str, idempotency_key: str
    ) -> dict[str, Any]:
        """Index a procedure or guideline that its team keeps elsewhere: where
        it is, who owns it, the standard it implements, how often it is
        reviewed. That such a document exists is a fact, and is recorded."""
        rationale = self._text(rationale, "rationale")
        kind = spec.get("kind")
        if kind not in INDEXED_KINDS:
            raise PallasError("invalid_input", f"one of {sorted(INDEXED_KINDS)}", "kind")
        title = self._text(spec.get("title", ""), "title")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "register_document", None)
            self._check_parent(tx, kind, spec.get("implements"))
            did = f"doc_{kind[:3]}_{slug(title)}"
            if tx.get("document", did) is not None:
                raise PallasError("conflict", f"{did} already exists")
            interval = int(spec.get("review_interval_days", 365))
            today = tx.today()
            data = {
                "kind": kind,
                "title": title,
                "owner": self._text(spec.get("owner", ""), "owner"),
                "untrusted_location": self._text(spec.get("location", ""), "location"),
                "parent_id": spec.get("implements"),
                "audience": self._check_audience(spec.get("audience", EVERYONE)),
                "review_interval_days": interval,
                "state": "indexed",
                "version": 0,
                "next_review": (today + timedelta(days=interval)).isoformat(),
                "last_read": None,
            }
            result = {
                "outcome": "applied",
                "document_id": did,
                "implements": data["parent_id"],
                "orphan": data["parent_id"] is None,
            }
            entry = tx.append(
                "document_registered",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="document", id=did, data=data)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def indexed_documents(self) -> list[dict[str, Any]]:
        """Every indexed document, with where it is kept and what was last
        read of it, for the document-store connectors."""
        with self.store.reader() as r:
            rows = r.list("document", where={"state": "indexed"})
        return [
            {"id": i, "untrusted_location": d["untrusted_location"], "last_read": d["last_read"]}
            for i, d in sorted(rows)
        ]

    def record_document_read(
        self, principal: Principal, document_id: str, store: str, got: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Record what a document store gave for an indexed document: its
        text, the text's SHA-256, when the store says it last changed, or
        `None` for nothing there. The outcome is `first_read`, `unchanged`,
        `changed`, `missing`, or `back` after being missing. Nothing is
        written for a document read as it was last time."""
        with self.store.transaction() as tx:
            self._require_or_platform(tx, principal, GOVERNANCE)
            doc = self._doc(tx, document_id)
            if doc["state"] != "indexed":
                raise PallasError("conflict", f"{document_id} is not an indexed document")
            today = tx.today().isoformat()
            last = doc.get("last_read") or {}
            was, gone = last.get("sha256"), last.get("missing_since")
            result: dict[str, Any] = {"document_id": document_id, "store": store}
            ops: list[Op] = []
            if got is None:
                if gone:
                    return result | {"outcome": "missing", "since": gone, "ledger_ref": []}
                new = last | {"store": store, "missing_since": today}
                result |= {"outcome": "missing", "since": today}
            else:
                outcome = (
                    "first_read"
                    if not was
                    else "back"
                    if gone
                    else "unchanged"
                    if got["sha256"] == was
                    else "changed"
                )
                if outcome == "unchanged":
                    return result | {"outcome": outcome, "ledger_ref": []}
                new = {
                    "store": store,
                    "sha256": got["sha256"],
                    "changed_at": got.get("changed_at"),
                    "revision": got.get("revision"),
                    "url": got.get("url"),
                    "characters": len(got["text"]),
                    "truncated": bool(got.get("truncated")),
                    "recorded_on": today,
                    "previous_sha256": was if got["sha256"] != was else last.get("previous_sha256"),
                    "missing_since": None,
                }
                result |= {"outcome": outcome, "changed": got["sha256"] != was}
                if got["sha256"] != was:
                    ops.append(
                        Op(
                            op="put",
                            kind="indexed_text",
                            id=document_id,
                            data={"sha256": got["sha256"], "text": got["text"]},
                        )
                    )
            ops.append(Op(op="put", kind="document", id=document_id, data=doc | {"last_read": new}))
            key = f"docread:{document_id}:{was}:{gone}:{got and got['sha256']}"
            if done := tx.entry_for_key(principal.id, key):
                return done.payload["result"]
            entry = tx.append(
                "document_read",
                principal,
                f"Read {doc['title']} from {store}: {result['outcome']}",
                payload={"result": result},
                ops=ops,
                idempotency_key=key,
            )
        return result | {"ledger_ref": [entry.id]}

    # --- review -------------------------------------------------------------------

    def record_review(
        self,
        principal: Principal,
        document_id: str,
        outcome: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """The owner records a review: `no_change`, which moves the next
        review on, or `revision`, which says a new version is being written."""
        rationale = self._text(rationale, "rationale")
        if outcome not in ("no_change", "revision"):
            raise PallasError("invalid_input", "no_change or revision", "outcome")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            doc = self._doc(tx, document_id)
            authority.require_decider(tx, principal, doc["owner"])
            if doc["state"] not in ("published", "indexed"):
                raise PallasError("conflict", f"a {doc['state']} document is not reviewed")
            today = tx.today()
            nxt = doc["next_review"]
            if outcome == "no_change":
                nxt = (today + timedelta(days=doc["review_interval_days"])).isoformat()
            reviewed = doc | {"next_review": nxt}
            if (doc.get("conformance") or {}).get("open"):
                # The owner has looked at what the Conformance agent found.
                reviewed["conformance"] = doc["conformance"] | {
                    "open": False,
                    "closed_by_review": today.isoformat(),
                }
            result = {
                "document_id": document_id,
                "outcome": outcome,
                "reviewed_on": today.isoformat(),
                "next_review": nxt,
            }
            entry = tx.append(
                "document_reviewed",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="document", id=document_id, data=reviewed)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    # --- approval: drafted by an agent, committed by a person ------------------------

    def draft_document_approval(
        self,
        principal: Principal,
        document_id: str,
        *,
        effective_from: str | None = None,
        retire: bool = False,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare the approval of a draft, or the retirement of a document,
        for the approver to commit in person. Shows exactly what would be
        published and who would be asked to accept it."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            doc = self._doc(tx, document_id)
            if doc["kind"] not in AUTHORED:
                raise PallasError("invalid_input", "only policies and standards are approved here")
            authority.require_decider(tx, principal, doc["approver"])
            today = tx.today()
            try:
                when = date.fromisoformat(effective_from) if effective_from else today
            except ValueError:
                raise PallasError("invalid_input", "a date, YYYY-MM-DD", "effective_from") from None
            if when < today:
                raise PallasError("invalid_input", "not in the past", "effective_from")
            published = {}
            if doc["version"]:
                published = tx.need("document_version", f"{document_id}@{doc['version']}")[
                    "statements"
                ]
            if retire:
                if doc["state"] != "published":
                    raise PallasError("conflict", "only a published document is retired")
                shows: dict[str, Any] = {"retire": True, "statements_ending": len(published)}
                basis = _digest({"retire": doc["version"]})
            else:
                if not doc.get("draft"):
                    raise PallasError("conflict", "there is no draft to approve")
                diff = documents.compare(published, documents.parse(doc["draft"]["markdown"]))
                rule = doc["draft"]["meta"].get("audience", doc["audience"])
                again = documents.asks_again(diff)
                shows = {
                    "retire": False,
                    "version": doc["version"] + 1,
                    "changes": diff,
                    "meta": doc["draft"]["meta"],
                    "asks_audience_again": again,
                    "people_asked": len(self._audience(tx, rule)) if again else 0,
                }
                basis = _digest(doc["draft"])
            aid = new_id("apr")
            approval = {
                "document_id": document_id,
                "effective_from": when.isoformat(),
                "state": "pending",
                "for": doc["approver"],
                "drafted_by": principal.id,
                "basis": basis,
                "shows": shows,
            }
            result = {
                "approval_id": aid,
                "commit": f"pallas approve {aid} --as {doc['approver']}",
                "link": approval_link("approval", aid),
                **approval,
            }
            entry = tx.append(
                "approval_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="approval", id=aid, data=approval)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def approval_is_stale(self, approval: dict[str, Any]) -> bool:
        """Whether the draft changed after an approval was prepared for it."""
        with self.store.reader() as r:
            doc = self._doc(r, approval["document_id"])
        return not doc.get("draft") or approval["basis"] != _digest(doc["draft"])

    def list_approvals(self, principal: Principal | None = None) -> list[dict[str, Any]]:
        with self.store.reader() as r:
            rows = r.list("approval", where={"state": "pending"})
        return [{"id": i, **a} for i, a in rows if principal is None or a["for"] == principal.id]

    def decline_approval(self, principal: Principal, approval_id: str) -> dict[str, Any]:
        """The approver, in person, declines what was prepared. The draft
        stays as it is."""
        self._human(principal)
        with self.store.transaction() as tx:
            a = tx.get("approval", approval_id)
            if a is None:
                raise PallasError("not_found", f"no approval {approval_id}")
            if a["state"] != "pending":
                raise PallasError("conflict", f"already {a['state']}")
            if principal.id != a["for"]:
                raise PallasError("not_permitted_for_tier", f"this is for {a['for']} to decide")
            result = {"approval_id": approval_id, "state": "declined"}
            entry = tx.append(
                "approval_declined",
                principal,
                f"Declined {approval_id}",
                payload={"result": result},
                ops=[Op(op="put", kind="approval", id=approval_id, data=a | {"state": "declined"})],
            )
        return result | {"ledger_ref": [entry.id]}

    def commit_approval(self, principal: Principal, approval_id: str) -> dict[str, Any]:
        """A person, the approver, approves and publishes. Human-only."""
        self._human(principal)
        with self.store.transaction() as tx:
            a = tx.get("approval", approval_id)
            if a is None:
                raise PallasError("not_found", f"no approval {approval_id}")
            if a["state"] != "pending":
                raise PallasError("conflict", f"already {a['state']}")
            if principal.id != a["for"]:
                raise PallasError("not_permitted_for_tier", f"this is for {a['for']} to commit")
            did = a["document_id"]
            doc = self._doc(tx, did)
            start = _midnight(date.fromisoformat(a["effective_from"]))
            now = self.store.clock()
            done = Op(op="put", kind="approval", id=approval_id, data=a | {"state": "committed"})
            old = {}
            if doc["version"]:
                old = tx.need("document_version", f"{did}@{doc['version']}")["statements"]

            if a["shows"]["retire"]:
                if a["basis"] != _digest({"retire": doc["version"]}):
                    raise PallasError("stale_draft", "the document changed since this was drafted")
                ops = [Op(op="end", kind="statement", id=i, start=start) for i in old]
                ops += self._end_mappings(tx, list(old), start)
                ops.append(
                    Op(
                        op="put",
                        kind="document",
                        id=did,
                        data=doc
                        | {
                            "state": "retired",
                            "draft": None,
                            "next_review": None,
                            "retired_from": a["effective_from"],
                        },
                    )
                )
                result = {"document_id": did, "state": "retired", "from": a["effective_from"]}
            else:
                if not doc.get("draft") or a["basis"] != _digest(doc["draft"]):
                    raise PallasError("stale_draft", "the draft changed since this was drafted")
                text, statements, nxt = documents.number(
                    doc["draft"]["markdown"], doc["key"], doc["next_statement"]
                )
                diff = documents.compare(old, statements)
                n = doc["version"] + 1
                again = documents.asks_again(diff) or not doc["published"]
                meta = doc["draft"]["meta"]
                version = {
                    "document_id": did,
                    "version": n,
                    "markdown": text,
                    "statements": statements,
                    "effective_from": a["effective_from"],
                    "approved_by": principal.id,
                    "approved_at": now.isoformat(),
                    "changes": {k: len(v) for k, v in diff.items() if k != "unchanged"},
                }
                interval = meta.get("review_interval_days", doc["review_interval_days"])
                ops = [Op(op="put", kind="document_version", id=f"{did}@{n}", data=version)]
                ops += [
                    Op(
                        op="put",
                        kind="statement",
                        id=i,
                        data={"document_id": did, "text": t, "version": n},
                        start=start,
                    )
                    for i, t in statements.items()
                    if old.get(i) != t
                ]
                removed = [i for i in old if i not in statements]
                ops += [Op(op="end", kind="statement", id=i, start=start) for i in removed]
                ops += self._end_mappings(tx, removed, start)
                ops.append(
                    Op(
                        op="put",
                        kind="document",
                        id=did,
                        data=doc
                        | meta
                        | {
                            "state": "published",
                            "version": n,
                            "draft": None,
                            "next_statement": nxt,
                            "retired_statements": doc["retired_statements"] + removed,
                            "published": {
                                "version": n,
                                "effective_from": a["effective_from"],
                                "approved_by": principal.id,
                                # The latest version people must have accepted,
                                # and when it was put to them.
                                "ack_version": n if again else doc["published"]["ack_version"],
                                "ack_since": now.date().isoformat()
                                if again
                                else doc["published"]["ack_since"],
                            },
                            "next_review": (
                                date.fromisoformat(a["effective_from"]) + timedelta(days=interval)
                            ).isoformat(),
                        },
                    )
                )
                ops.append(
                    Op(
                        op="put",
                        kind="publication",
                        id=f"{did}@{n}",
                        data={"document_id": did, "version": n, "state": "pending", "commit": None},
                    )
                )
                result = {
                    "document_id": did,
                    "state": "published",
                    "version": n,
                    "effective_from": a["effective_from"],
                    "statements": {k: len(v) for k, v in diff.items() if k != "unchanged"},
                    "asks_audience_again": again,
                }
            entry = tx.append(
                "document_approved",
                principal,
                f"Approved {approval_id}",
                payload={"result": result},
                ops=[*ops, done],
            )
            self._rederive(
                tx, {"kind": "document", "detail": f"{doc['title']} is {result['state']}"}
            )
            self._ack_sync(tx, result["state"], f"{doc['title']} is {result['state']}")
        return result | {"ledger_ref": [entry.id]}

    # --- acknowledgement ------------------------------------------------------------

    def _ack_rows(
        self, r: Reader, person: str | None = None, document_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Who is required to have accepted what, and whether they have: one
        row per person and document, derived from the people, the published
        documents and the acceptances recorded (FEEDS 3)."""
        rows = []
        for did, doc in r.list("document", where={"state": "published"}):
            if document_id and did != document_id:
                continue
            pub = doc["published"]
            for email, p in self._audience(r, doc["audience"]).items():
                if person and email != person:
                    continue
                ack = r.get("acknowledgement", f"{email}|{did}")
                met = bool(ack and ack["version"] >= pub["ack_version"])
                rows.append(
                    {
                        "person": email,
                        "document_id": did,
                        "required_version": pub["ack_version"],
                        "required_since": max(pub["ack_since"], p["unit_since"]),
                        "met": met,
                        "met_since": ack["on"] if ack and met else None,
                        "accepted_version": ack["version"] if ack else None,
                    }
                )
        return sorted(rows, key=lambda x: (x["document_id"], x["person"]))

    def acknowledge(self, principal: Principal, document_id: str) -> dict[str, Any]:
        """A person accepts the current version of a document. It is their
        own act: an agent cannot do it for them (STACK 10)."""
        self._human(principal)
        with self.store.transaction() as tx:
            doc = self._doc(tx, document_id)
            if doc["state"] != "published":
                raise PallasError("conflict", "only a published document is accepted")
            ack_id = f"{principal.id}|{document_id}"
            old = tx.get("acknowledgement", ack_id)
            if old and old["version"] == doc["version"]:
                return {"document_id": document_id, "version": doc["version"], "ledger_ref": []}
            data = {
                "person": principal.id,
                "document_id": document_id,
                "version": doc["version"],
                "on": tx.today().isoformat(),
            }
            result = {"document_id": document_id, "version": doc["version"]}
            entry = tx.append(
                "acknowledged",
                principal,
                f"Accepted version {doc['version']}",
                payload={"result": result},
                ops=[Op(op="put", kind="acknowledgement", id=ack_id, data=data)],
            )
            self._ack_sync(tx, "accepted", f"{principal.id} accepted {document_id}")
        return result | {"ledger_ref": [entry.id]}

    def list_my_acknowledgements(self, principal: Principal) -> dict[str, Any]:
        """What the caller is asked to accept and has not, with what changed
        since the version they last accepted."""
        with self.store.reader() as r:
            items = []
            for row in self._ack_rows(r, person=principal.id):
                if row["met"]:
                    continue
                did = row["document_id"]
                doc = self._doc(r, did)
                last = row["accepted_version"] or 0
                before = r.need("document_version", f"{did}@{last}")["statements"] if last else {}
                now = r.need("document_version", f"{did}@{doc['version']}")["statements"]
                diff = documents.compare(before, now)
                items.append(
                    {
                        "document_id": did,
                        "title": doc["title"],
                        "version": doc["version"],
                        "asked_since": row["required_since"],
                        "last_accepted_version": row["accepted_version"],
                        "changed_since_then": {k: v for k, v in diff.items() if k != "unchanged"},
                        "accept_with": f"pallas acknowledge {did} --as {principal.id}",
                    }
                )
        return {"items": items, "count": len(items)}

    def get_acknowledgement_status(self, principal: Principal, document_id: str) -> dict[str, Any]:
        """How many of a document's audience have accepted the version asked
        of them. Names are shown to the document's owner and the governance
        function in full, and to a manager for their own people."""
        with self.store.reader() as r:
            doc = self._doc(r, document_id)
            rows = self._ack_rows(r, document_id=document_id)
            people = dict(r.list("person"))
            full = principal.id == doc["owner"] or GOVERNANCE in self._roles(r, principal.id)
        waiting = [x for x in rows if not x["met"]]
        mine = [
            x["person"]
            for x in waiting
            if full or people.get(x["person"], {}).get("manager") == principal.id
        ]
        by_unit: dict[str, dict[str, int]] = {}
        for x in rows:
            unit = by_unit.setdefault(people[x["person"]]["unit"], {"asked": 0, "accepted": 0})
            unit["asked"] += 1
            unit["accepted"] += x["met"]
        return {
            "document_id": document_id,
            "required_version": doc["published"]["ack_version"] if doc["published"] else None,
            "asked": len(rows),
            "accepted": len(rows) - len(waiting),
            "by_unit": by_unit,
            "not_yet_accepted": mine,
            "names_shown": "all" if full else "your own people",
        }

    # --- the acknowledgements feed (FEEDS 3) -------------------------------------------

    @staticmethod
    def _ack_record(x: dict[str, Any]) -> dict[str, Any]:
        """One record of the feed. Nomos's identifier for the person is not
        known until its catalog is read; the email is what it matches on."""
        return {
            "person": {"email": x["person"], "person": None},
            "document_id": x["document_id"],
            "required_version": x["required_version"],
            "required_since": x["required_since"],
            "met": x["met"],
            "met_since": x["met_since"],
        }

    def _ack_sync(self, tx: Transaction, kind: str, detail: str) -> dict[str, list[str]]:
        """Bring the stored rows of the acknowledgements feed into step with
        what they are derived from, and write what differs as one ledger
        entry naming the cause (`published`, `accepted`, `audience`,
        `retired` or `correction`). Called inside the transaction of the
        change that caused it; the entry is the feed's change log."""
        from .jobs import PLATFORM

        after = {
            f"{x['person']}|{x['document_id']}": self._ack_record(x) for x in self._ack_rows(tx)
        }
        before = dict(tx.list(ACK_ROW))
        diff = {
            "opened": sorted(k for k in after if k not in before),
            "changed": sorted(k for k in after if k in before and before[k] != after[k]),
            "closed": sorted(k for k in before if k not in after),
        }
        ops = [Op(op="put", kind=ACK_ROW, id=k, data=after[k]) for k in diff["opened"]]
        ops += [Op(op="put", kind=ACK_ROW, id=k, data=after[k]) for k in diff["changed"]]
        ops += [Op(op="end", kind=ACK_ROW, id=k) for k in diff["closed"]]
        if ops:
            tx.append(
                ACK_DERIVED,
                PLATFORM,
                detail,
                payload={"cause": {"kind": kind, "detail": detail}, **diff},
                ops=ops,
            )
        return diff

    def acknowledgements_catch_up(self) -> dict[str, list[str]]:
        """Write any difference the stored rows have from what they are
        derived from, as a correction. Run before the feed is read, so a
        deployment that held no rows yet, or a cause not yet hooked, is
        still published."""
        with self.store.transaction() as tx:
            return self._ack_sync(tx, "correction", "Derived again from the record as held")

    def acknowledgement_feed(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        """The snapshot of the acknowledgements feed, as its lines (FEEDS 3),
        consistent with the cursor in its header and end lines."""
        if known_at is None:
            self.acknowledgements_catch_up()
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            cursor = str(r.position(known_at))
            rows = r.versions(ACK_ROW, as_of=as_of, known_at=known_at)
        rows = sorted(rows, key=lambda v: (v.data["document_id"], v.data["person"]["email"]))
        lines: list[dict[str, Any]] = [
            {
                "type": "header",
                "feed": ACK_FEED,
                "schema": 1,
                "kind": "snapshot",
                "cursor": cursor,
                "as_of": (as_of or now).date().isoformat(),
                "known_at": _stamp(known_at) if known_at else None,
                "generated_at": _stamp(now),
            }
        ]
        lines += [{"type": "record", **v.data, "since_cursor": str(v.seq)} for v in rows]
        lines.append({"type": "end", "cursor": cursor, "count": len(rows), "more": False})
        return lines

    def acknowledgements_changes(self, after: str, limit: int = 10_000) -> list[dict[str, Any]]:
        """The changes after a cursor, oldest first (FEEDS 3.2). A ledger
        entry is never split across responses; `more` says whether to ask
        again from the end line's cursor."""
        try:
            start = int(after)
        except (TypeError, ValueError):
            raise PallasError("invalid_input", "a cursor this feed gave", "after") from None
        if start < 0:
            raise PallasError("invalid_input", "a cursor this feed gave", "after")
        if not 1 <= limit <= 10_000:
            raise PallasError("invalid_input", "between 1 and 10000", "limit")
        self.acknowledgements_catch_up()
        with self.store.reader(consistent=True) as r:
            entries = r.entries_of([ACK_DERIVED], start, limit + 1)
        body: list[dict[str, Any]] = []
        last, more = start, False
        for e in entries:
            if body and len(body) + len(e.ops) > limit:
                more = True
                break
            opened = set(e.payload.get("opened", []))
            for op in e.ops:
                line: dict[str, Any] = {
                    "type": "change",
                    "cursor": str(e.seq),
                    "recorded_at": _stamp(e.recorded_at),
                    "cause": e.payload["cause"],
                }
                if op.op == "put":
                    kind = "opened" if op.id in opened else "changed"
                    line |= {"op": kind, "record": (op.data or {}) | {"since_cursor": str(e.seq)}}
                else:
                    email, _, document_id = op.id.partition("|")
                    line |= {
                        "op": "closed",
                        "key": {"email": email, "document_id": document_id},
                        "effective_to": e.recorded_at.date().isoformat(),
                    }
                body.append(line)
            last = e.seq
        header = {
            "type": "header",
            "feed": ACK_FEED,
            "schema": 1,
            "kind": "changes",
            "after": str(start),
            "generated_at": _stamp(self.store.clock()),
        }
        end = {"type": "end", "cursor": str(last), "count": len(body), "more": more}
        return [header, *body, end]

    # --- gaps in the governance record (DESIGN 5.3) --------------------------------------

    def list_gaps(
        self,
        source_id: str | None = None,
        document_id: str | None = None,
        system_id: str | None = None,
    ) -> dict[str, Any]:
        """Where the governance record does not hold together. Narrow to one
        source, one document or one system. Sources are checked if they are
        adopted, or if asked for by name. Narrowed to a system, only the gaps
        about systems are reported."""
        if sum(x is not None for x in (source_id, document_id, system_id)) > 1:
            raise PallasError("invalid_input", "narrow to one of them", "system_id")
        today = self.store.clock().date().isoformat()
        # Relationships under which the control leaves part of the requirement unmet.
        partial = ("superset_of", "intersects_with")
        with self.store.reader() as r:
            maps = [m for _, m in r.list("mapping") if m["relationship"] != "no_relationship"]
            docs = dict(r.list("document"))
            if document_id:
                self._doc(r, document_id)
            if source_id and r.get("source", source_id) is None:
                raise PallasError("not_found", f"no source {source_id}")
            if system_id and r.get("system", system_id) is None:
                raise PallasError("not_found", f"no system {system_id}")
            controls = dict(r.list("common_control"))
            with_subs = {s["common_control_id"] for _, s in r.list("sub_control")}

            by_requirement: dict[str, list[dict[str, Any]]] = {}
            by_statement: dict[str, list[dict[str, Any]]] = {}
            for m in maps:
                f = m["from"]
                side = by_requirement if "requirement_id" in f else by_statement
                side.setdefault(f.get("requirement_id") or f["statement_id"], []).append(m)

            # Outside requirements nothing internal answers, or only in part.
            unmapped: list[dict[str, Any]] = []
            partly: list[dict[str, Any]] = []
            required: set[str] = set()
            for sid, source in r.list("source"):
                if document_id or (source_id and sid != source_id):
                    continue
                if not source_id and source["state"] != "adopted":
                    continue
                for rid, q in r.list("requirement", where={"source_id": sid}):
                    if q["level"] != "control" or q["withdrawn"]:
                        continue
                    found = by_requirement.get(rid, [])
                    required.update(m["common_control_id"] for m in found)
                    item = {"requirement_id": rid, "ref": q["ref"], "title": q["title"]}
                    if not found:
                        unmapped.append(item)
                    elif all(m["relationship"] in partial for m in found):
                        partly.append(
                            item | {"common_controls": [m["common_control_id"] for m in found]}
                        )

            # The company's own statements, and what they lead to.
            stated = {m["common_control_id"] for ms in by_statement.values() for m in ms}
            statements_unmapped, reworded = [], []
            for did, doc in docs.items():
                if doc["state"] != "published" or (document_id and did != document_id):
                    continue
                if source_id:
                    continue
                v = r.need("document_version", f"{did}@{doc['version']}")
                for stm, text in v["statements"].items():
                    found = by_statement.get(stm, [])
                    here = {
                        "statement_id": stm,
                        "written": documents.display(stm),
                        "document_id": did,
                    }
                    if not found:
                        statements_unmapped.append(here | {"text": text})
                    current = (self._statement(r, stm) or {}).get("version", 0)
                    for m in found:
                        if m.get("statement_version", current) < current:
                            reworded.append(
                                here
                                | {
                                    "common_control_id": m["common_control_id"],
                                    "mapped_at_version": m["statement_version"],
                                    "reworded_in_version": current,
                                }
                            )

            def about(did: str) -> bool:
                return not source_id and (not document_id or did == document_id)

            def brief(did: str) -> dict[str, Any]:
                d = docs[did]
                return {
                    "document_id": did,
                    "kind": d["kind"],
                    "title": d["title"],
                    "owner": d["owner"],
                }

            live = {
                i: d for i, d in docs.items() if d["state"] in ("published", "indexed") and about(i)
            }
            implemented = {d["parent_id"] for d in docs.values() if d["kind"] == "procedure"}
            gaps = {
                "requirements_unmapped": unmapped,
                "requirements_partly_mapped": partly,
                "controls_required_with_no_standard": [
                    {"common_control_id": c, "name": controls[c]["name"]}
                    for c in sorted(required - stated)
                    if not document_id
                ],
                "active_controls_with_no_sub_controls": [
                    {"common_control_id": c, "name": cc["name"], "owner": cc["owner"]}
                    for c, cc in controls.items()
                    if cc["active"] and c not in with_subs and not (source_id or document_id)
                ],
                "statements_unmapped": statements_unmapped,
                "mappings_older_than_the_wording": reworded,
                "standards_with_no_policy": [
                    brief(i)
                    for i, d in live.items()
                    if d["kind"] == "standard" and not d["parent_id"]
                ],
                "procedures_and_guidelines_with_no_standard": [
                    brief(i)
                    for i, d in live.items()
                    if d["state"] == "indexed" and not d["parent_id"]
                ],
                "standards_with_no_procedure": [
                    brief(i)
                    for i, d in live.items()
                    if d["kind"] == "standard" and i not in implemented
                ],
                "systems_unscoped": (unscoped := self._unscoped(r, source_id, document_id)),
                # No supplier recorded, so a supplier rule cannot be answered:
                # for discovery to find the link, and governance to settle it.
                "supplier_links_unknown": [
                    {k: x[k] for k in ("system_id", "name", "title")}
                    for x in unscoped
                    if "suppliers" in x["missing"]
                ],
                "reviews_overdue": [
                    brief(i) | {"due": d["next_review"]}
                    for i, d in live.items()
                    if d["next_review"] and d["next_review"] < today
                ],
            }
            gaps |= self._result_gaps(
                r, system_id=system_id, source_id=source_id, document_id=document_id
            )
            if system_id:
                about_systems = (
                    "systems_unscoped",
                    "supplier_links_unknown",
                    *self._result_gaps_names,
                )
                gaps = {k: v if k in about_systems else [] for k, v in gaps.items()}
                for k in ("systems_unscoped", "supplier_links_unknown"):
                    gaps[k] = [x for x in gaps[k] if x["system_id"] == system_id]
        return {
            "counts": {k: len(v) for k, v in gaps.items()},
            **gaps,
            # The two gaps above that read Nomos's results are as fresh as
            # the feed was when last read.
            "results": self._freshness(),
            # Gaps that need what is not built yet.
            "not_yet_reported": ["statements that conflict"],
        }

    _result_gaps_names = ("controls_unbound_or_partial", "statements_widely_deviated_from")

    # --- publishing to Git ----------------------------------------------------------

    def publish_to_git(self, principal: Principal, repo: Path) -> dict[str, Any]:
        """Write every approved version not yet published as Markdown into a
        Git repository and commit it, one version to a commit. The copy is
        for reading: Pallas never reads it back, and overwrites what it
        finds (STACK 8)."""
        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            pending = r.list("publication", where={"state": "pending"})
        if not (repo / ".git").exists():
            raise PallasError("invalid_input", f"{repo} is not a Git repository", "repo")

        def git(*args: str) -> str:
            ident = ["-c", "user.name=Pallas", "-c", "user.email=pallas@localhost"]
            return subprocess.run(
                ["git", "-C", str(repo), *ident, *args], check=True, capture_output=True, text=True
            ).stdout.strip()

        done = []
        for pid, pub in sorted(pending, key=lambda x: (x[1]["document_id"], x[1]["version"])):
            with self.store.reader() as r:
                doc = self._doc(r, pub["document_id"])
                v = r.need("document_version", pid)
            folder = {"policy": "policies", "standard": "standards"}[doc["kind"]]
            path = Path(folder) / f"{doc['key']}-{slug(doc['title'])}.md"
            header = (
                f"<!-- {doc['title']} · version {v['version']} · in force from "
                f"{v['effective_from']} · approved by {v['approved_by']}.\n"
                "     Published from Pallas, which holds the master. Changes made here are\n"
                "     overwritten; propose them in Pallas. -->\n\n"
            )
            (repo / folder).mkdir(exist_ok=True)
            # A folder or file in the repository may be a symbolic link,
            # committed by anyone who can push to it: never written through
            # to somewhere outside it.
            target = (repo / path).resolve()
            if not target.is_relative_to(repo.resolve()):
                raise PallasError("conflict", f"{path} in {repo} leads outside the repository")
            target.write_text(header + v["markdown"])
            git("add", str(path))
            git(
                "commit",
                "--allow-empty",
                "-m",
                f"{doc['title']}: version {v['version']}\n\n"
                f"In force from {v['effective_from']}. Approved by {v['approved_by']}.\n"
                f"Pallas: {pid}",
            )
            commit = git("rev-parse", "HEAD")
            with self.store.transaction() as tx:
                tx.append(
                    "document_published",
                    principal,
                    f"Published {pid} to Git",
                    payload={"result": {"publication": pid, "commit": commit}},
                    ops=[
                        Op(
                            op="put",
                            kind="publication",
                            id=pid,
                            data=pub | {"state": "published", "commit": commit, "path": str(path)},
                        )
                    ],
                )
            done.append({"publication": pid, "path": str(path), "commit": commit})
        return {"published": done, "count": len(done)}


def set_(items: Any = ()) -> set:
    """`set`, which a parameter above is also named."""
    return set(items)


ACK_FEED = "acknowledgements"
ACK_DERIVED = "acknowledgements_derived"
# The stored rows of the acknowledgements feed, kept apart from the
# acknowledgements people make (kind `acknowledgement`).
ACK_ROW = "acknowledgement_row"


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")
