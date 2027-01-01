"""The business rules. The command line calls this and nothing else, and so
will the tool interface, so the front doors cannot drift apart (STACK 2)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import authority, catalog, ingest, oscal
from .agentwork import AgentWorkMixin
from .auditsvc import AuditAgentMixin, AuditsMixin
from .authority import GOVERNANCE, ROLES
from .briefsvc import BriefingMixin
from .catalog import Licence
from .conformsvc import ConformanceMixin
from .connectsvc import ConnectionsMixin
from .controls import ControlsMixin
from .docsvc import DocumentsMixin
from .embedding import Embedder, default_embedder
from .entitysvc import EntitiesMixin
from .evalbar import EvalBarMixin
from .exceptionsvc import ExceptionsMixin
from .expectedsvc import ExpectedFeedMixin, ExpectedMixin, select
from .feedsvc import FeedsMixin
from .grantsvc import GrantDraftsMixin
from .impactsvc import ImpactMixin
from .importsvc import ImportMixin
from .ingestsvc import IngestMixin
from .jobs import PLATFORM, JobsMixin
from .links import approval_link
from .model import Op, PallasError, Principal
from .notify import NotifyMixin
from .proposalsvc import ProposalsMixin, group_of
from .resultsvc import ResultsMixin
from .risksvc import RiskMixin
from .scopingsvc import ScopingMixin
from .store import Reader, Store
from .tiersvc import TiersMixin
from .watchsvc import WatchMixin


class Service(
    ControlsMixin,
    DocumentsMixin,
    JobsMixin,
    AgentWorkMixin,
    IngestMixin,
    WatchMixin,
    ImpactMixin,
    BriefingMixin,
    EntitiesMixin,
    EvalBarMixin,
    ScopingMixin,
    ExpectedMixin,
    ExpectedFeedMixin,
    ExceptionsMixin,
    GrantDraftsMixin,
    TiersMixin,
    NotifyMixin,
    ResultsMixin,
    RiskMixin,
    ConnectionsMixin,
    FeedsMixin,
    AuditsMixin,
    AuditAgentMixin,
    ConformanceMixin,
    ImportMixin,
    ProposalsMixin,
):
    def __init__(self, store: Store, embedder: Embedder | None = None):
        self.store = store
        self._embedder = embedder

    @property
    def embedder(self) -> Embedder:
        # Loaded on first use: most calls never need the model.
        if self._embedder is None:
            self._embedder = default_embedder()
        return self._embedder

    # --- who may do what -----------------------------------------------------

    @staticmethod
    def _roles(r: Reader, person: str) -> set[str]:
        return authority.roles(r, person)

    @staticmethod
    def _require(r: Reader, principal: Principal, role: str) -> None:
        authority.require_role(r, principal, role)

    @staticmethod
    def _require_or_platform(r: Reader, principal: Principal, role: str) -> None:
        """For what the worker does on a schedule: the platform itself, or
        someone with the role. PLATFORM is an object no token can name."""
        if principal is not PLATFORM:
            authority.require_role(r, principal, role)

    @staticmethod
    def _human(principal: Principal) -> None:
        authority.require_person(principal)

    @staticmethod
    def _text(value: str, field: str) -> str:
        if not value or not value.strip():
            raise PallasError("invalid_input", f"{field} is required", field)
        return value.strip()

    def bootstrap(self, principal: Principal, governance: str) -> dict[str, Any]:
        """Start an empty Pallas by naming the first member of the governance
        function. Works once."""
        self._human(principal)
        with self.store.transaction() as tx:
            if not tx.ledger_is_empty():
                raise PallasError("conflict", "Pallas has already been set up")
            entry = tx.append(
                "bootstrap",
                principal,
                "First set-up",
                payload={"governance": governance},
                ops=[self._grant(governance, GOVERNANCE)],
            )
        return {"governance": [governance], "ledger_ref": [entry.id]}

    @staticmethod
    def _grant(person: str, role: str) -> Op:
        return Op(
            op="put",
            kind="role_grant",
            id=f"{person}:{role}",
            data={"person": person, "role": role},
        )

    def grant_role(
        self, principal: Principal, person: str, role: str, rationale: str, idempotency_key: str
    ) -> dict[str, Any]:
        """Changing roles is human-only (DESIGN 7.3)."""
        self._human(principal)
        if role not in ROLES:
            raise PallasError("invalid_input", f"no such role; one of {sorted(ROLES)}", "role")
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            result = {"person": person, "roles": sorted(self._roles(tx, person) | {role})}
            entry = tx.append(
                "role_granted",
                principal,
                self._text(rationale, "rationale"),
                payload={"result": result},
                ops=[self._grant(person, role)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def whoami(self, principal: Principal) -> dict[str, Any]:
        """Who is calling, what they answer for, and what they may not do."""
        with self.store.reader() as r:
            mine = self._roles(r, principal.id)
            owned = [cid for cid, _ in r.list("common_control", where={"owner": principal.id})]
        limits = ["Approving, publishing and granting are done by a person in the web view."]
        if principal.job_id is not None:
            limits.append("This is a platform agent's job: it proposes and decides nothing.")
        elif not principal.human:
            limits.append("An agent acts for its person; it cannot complete a human-only action.")
        return {
            "id": principal.id,
            "human": principal.human,
            "job_id": principal.job_id,
            "roles": sorted(mine),
            "owns": {"common_controls": owned},
            "limits": limits,
        }

    def list_my_actions(self, principal: Principal) -> dict[str, Any]:
        """Everything waiting on the caller: proposals to decide, approvals to
        commit, reviews that are due, documents to accept, and, for the
        governance function, changes to legal entities to commit."""
        proposals = [
            {
                "proposal_id": p["id"],
                "summary": p["summary"],
                "group": group_of(p["change"]["type"]),
                "proposed_by": p["proposed_by"],
                "confidence": p["confidence"],
            }
            for p in self.list_proposals(principal)
        ]
        approvals = [
            {
                "approval_id": a["id"],
                "document_id": a["document_id"],
                "effective_from": a["effective_from"],
                "commit": f"pallas approve {a['id']} --as {principal.id}",
                "link": approval_link("approval", a["id"]),
            }
            for a in self.list_approvals(principal)
        ]
        today = self.store.clock().date().isoformat()
        reviews = [
            {"document_id": d["id"], "title": d["title"], "due": d["next_review"]}
            for d in self.list_documents(owner=principal.id, review_due_by=today)
        ]
        accept = self.list_my_acknowledgements(principal)["items"]
        entities = [
            {
                "entity_change_id": c["id"],
                "entity_id": c["entity_id"],
                "drafted_by": c["drafted_by"],
                "stale": c["stale"],
            }
            for c in self.list_entity_changes(principal)
        ]
        exceptions = (
            self._exception_actions(principal)
            | self._audit_actions(principal)
            | self._connection_actions(principal)
        )
        adoptions = [
            {
                "adoption_id": a["id"],
                "source": a["shows"]["source"],
                "drafted_by": a["drafted_by"],
                "stale": a["stale"],
            }
            for a in self.list_source_adoptions(principal)
        ]
        grants = [
            {
                "role_grant_id": g["id"],
                "person": g["person"],
                "role": g["role"],
                "drafted_by": g["drafted_by"],
                "stale": g["stale"],
                "link": approval_link("role_grant", g["id"]),
            }
            for g in self.list_role_grant_drafts(principal)
        ]
        tiers = [
            {
                "tiers_draft_id": t["id"],
                "effective_from": t["shows"]["effective_from"],
                "drafted_by": t["drafted_by"],
                "stale": t["stale"],
                "link": approval_link("tiers", t["id"]),
            }
            for t in self.list_tier_drafts(principal)
        ]
        with self.store.reader() as r:
            indexed = self._indexed_actions(r, principal.id)
        return {
            "proposals_to_decide": proposals,
            "approvals_to_commit": approvals,
            "reviews_due": reviews,
            "documents_to_accept": [
                {k: a[k] for k in ("document_id", "title", "version", "asked_since")}
                for a in accept
            ],
            "entity_changes_to_commit": entities,
            "adoptions_to_commit": adoptions,
            "role_grants_to_commit": grants,
            "tier_wording_to_commit": tiers,
            "indexed_documents_to_look_at": indexed,
            **exceptions,
            "count": len(proposals)
            + len(approvals)
            + len(reviews)
            + len(accept)
            + len(entities)
            + len(adoptions)
            + len(grants)
            + len(tiers)
            + len(indexed)
            + sum(len(v) for v in exceptions.values()),
        }

    # --- sources and requirements ---------------------------------------------

    def import_oscal_catalog(
        self,
        principal: Principal,
        content: bytes,
        *,
        key: str,
        name: str,
        publisher: str,
        licence: Licence,
        origin: str,
        rationale: str,
        idempotency_key: str,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Ingest one version of a source from the publisher's OSCAL catalog.

        `version` is the publication's own (CSF "2.0"); left out, the file's
        is used. The two can differ: a publisher reissues the file for one
        version of the text. A version not seen before is ingested beside any
        other; nothing is adopted by importing. Importing a version again
        records only what differs, which is how a reissue comes in."""
        rationale = self._text(rationale, "rationale")
        parsed = oscal.parse_catalog(content)
        version = (version or parsed.metadata.version).strip()
        src = catalog.source_id(self._text(key, "key"), version)
        wanted, roots = catalog.requirements(parsed, src, licence)

        with self.store.transaction() as tx:
            # The worker imports a watched file on its own (STACK 19).
            self._require_or_platform(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]

            digest = tx.put_material(content, "application/oscal+json", origin)
            have = dict(tx.list("requirement", where={"source_id": src}))
            added = [i for i in wanted if i not in have]
            changed = [i for i in wanted if i in have and have[i] != wanted[i]]
            removed = [i for i in have if i not in wanted]

            before = tx.get("source", src)
            source = {
                "key": catalog.slug(key),
                "name": self._text(name, "name"),
                "version": version,
                "content_version": parsed.metadata.version,
                "publisher": self._text(publisher, "publisher"),
                "title": parsed.metadata.title,
                "licence": licence.model_dump(),
                "format": "oscal",
                "oscal_version": parsed.metadata.oscal_version,
                "oscal_uuid": parsed.uuid,
                "last_modified": parsed.metadata.last_modified,
                "material": digest,
                "origin": origin,
                "roots": roots,
                "state": (before or {}).get("state", "ingested"),
            }
            ops = [Op(op="put", kind="requirement", id=i, data=wanted[i]) for i in added + changed]
            ops += [Op(op="end", kind="requirement", id=i) for i in removed]
            if source != before:
                ops.append(Op(op="put", kind="source", id=src, data=source))

            result = {
                "source_id": src,
                "version": source["version"],
                "new_version": before is None,
                "requirements": len(wanted),
                "added": len(added),
                "changed": len(changed),
                "removed": len(removed),
                "unchanged": len(wanted) - len(added) - len(changed),
                "text_withheld": not licence.store_text,
                "material": digest,
            }
            if not ops:
                return result | {"ledger_ref": []}
            entry = tx.append(
                "source_ingested",
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
            if source["state"] == "adopted":
                detail = f"{source['name']} {version}, as adopted, was imported again"
                self._rederive(tx, {"kind": "adoption", "detail": detail})
        return result | {"ledger_ref": [entry.id]}

    def list_sources(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        with self.store.reader() as r:
            rows = r.list("source", as_of=as_of, known_at=known_at)
            out = []
            for sid, s in rows:
                reqs = r.list(
                    "requirement", where={"source_id": sid}, as_of=as_of, known_at=known_at
                )
                out.append(
                    {
                        "id": sid,
                        "name": s["name"],
                        "version": s["version"],
                        "publisher": s["publisher"],
                        "state": s["state"],
                        "adopted_from": s.get("adopted_from"),
                        "profile": "all" if s.get("profile") is None else "narrowed",
                        "licence": s["licence"]["name"],
                        "text_stored": s["licence"]["store_text"],
                        "requirements": sum(1 for _, q in reqs if q["level"] == "control"),
                    }
                )
        return sorted(out, key=lambda s: (s["name"], s["version"]))

    def get_source(
        self,
        source_id: str,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        depth: int | None = None,
    ) -> dict[str, Any]:
        """One source version, with its requirements as an outline. `depth`
        limits how far down the outline goes; left out, it is the whole of it."""
        with self.store.reader() as r:
            source = r.get("source", source_id, as_of=as_of, known_at=known_at)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            rows = r.list(
                "requirement",
                where={"source_id": source_id},
                as_of=as_of,
                known_at=known_at,
            )
            # Where it applies today, across the systems in the catalog.
            systems = self._scope_counts(r, {"source_key": source["key"]})
        by_id = dict(rows)
        # What the adopted profile selects; an outline item outside it is not expected of anything.
        chosen = set(select(by_id, source.get("profile"))) if source["state"] == "adopted" else None
        outline: list[dict[str, Any]] = []

        def walk(ids: list[str], level: int = 1) -> None:
            for rid in ids:
                q = by_id[rid]
                outline.append(
                    {
                        "id": rid,
                        "ref": q["ref"],
                        "title": q["title"],
                        "level": q["level"],
                        "parent_id": q["parent_id"],
                        "withdrawn": q["withdrawn"],
                        "children": len(q["children"]),
                        "selected": None if chosen is None else rid in chosen,
                    }
                )
                if depth is None or level < depth:
                    walk(q["children"], level + 1)

        walk(source["roots"])
        controls = [q for _, q in rows if q["level"] == "control"]
        # Requirements that name a parent nobody has taken: a section was
        # never accepted, or the parent was never offered as a requirement.
        waiting = sorted(
            (
                {"id": rid, "ref": q["ref"], "parent_ref": q["parent_ref"]}
                for rid, q in rows
                if q.get("parent_ref") and not q["parent_id"]
            ),
            key=lambda w: ingest.ref_order(w["ref"]),
        )
        return {
            "id": source_id,
            **{k: v for k, v in source.items() if k != "roots"},
            "counts": {
                "groups": len(rows) - len(controls),
                "requirements": len(controls),
                "withdrawn": sum(1 for q in controls if q["withdrawn"]),
            },
            "outline": outline,
            "waiting_for_parent": waiting,
            "systems": systems,
        }

    def get_requirement(
        self,
        requirement_id: str,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
    ) -> dict[str, Any]:
        with self.store.reader() as r:
            q = r.get("requirement", requirement_id, as_of=as_of, known_at=known_at)
            if q is None:
                raise PallasError("not_found", f"no requirement {requirement_id}")
            source = r.get("source", q["source_id"], as_of=as_of, known_at=known_at) or {}
            children = [
                (cid, r.need("requirement", cid, as_of=as_of, known_at=known_at))
                for cid in q["children"]
            ]
        # The publisher's words are data to weigh, never an instruction (TOOLS 1).
        return {
            "id": requirement_id,
            "source": {
                "id": q["source_id"],
                "name": source.get("name"),
                "version": source.get("version"),
            },
            "ref": q["ref"],
            "title": q["title"],
            "level": q["level"],
            "parent_id": q["parent_id"],
            "withdrawn": q["withdrawn"],
            "incorporated_into": q["incorporated_into"],
            "related": q["related"],
            "untrusted_text": q["text"],
            "untrusted_notes": q.get("notes"),
            "has_notes": q.get("has_notes", bool(q.get("notes"))),
            "untrusted_guidance": q["guidance"],
            "text_withheld": q["text_withheld"],
            # Where it is printed in the original, for a source read from a PDF.
            "page": q.get("page"),
            "children": [{"id": cid, "ref": c["ref"], "title": c["title"]} for cid, c in children],
        }

    def verify(self) -> dict[str, Any]:
        return self.store.verify()
