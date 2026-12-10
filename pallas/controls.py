"""Common controls, sub-controls and mappings (DESIGN 4.2), and the proposals
that change them (DESIGN 7.3)."""

from __future__ import annotations

import hashlib
from typing import Any, get_args

from . import authority, documents
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE
from .catalog import slug
from .crosswalks import Crosswalk, Relationship, norm_ref
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .scoping import words
from .store import Reader, Transaction, new_id

RELATIONSHIPS = set(get_args(Relationship))
TYPES = {"preventive", "detective", "responsive"}
# Records of a norm that keep who decided them, and on which proposal.
DECIDED_NORMS = {"scoping_rule", "scoping_decision"}


def _hash(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def mapping_id(from_id: str, common_control_id: str) -> str:
    """One mapping per pair, so a second for the same pair replaces the first."""
    return f"map_{_hash(from_id, common_control_id)}"


def from_id(mapping: dict[str, Any]) -> str:
    """What a mapping is from: a requirement of a source, or a statement of
    one of the company's own documents."""
    f = mapping["from"]
    return f.get("requirement_id") or f["statement_id"]


def control_body(cc: dict[str, Any]) -> str:
    return f"{cc['name']}. {cc['objective'] or ''}".strip()


def requirement_body(q: dict[str, Any]) -> str:
    return " ".join(x for x in (q["ref"], q["title"], q["text"]) if x)


def _target(applies: dict[str, str]) -> str:
    return applies.get("source_key") or applies["document_id"]


def describe_change(change: dict[str, Any]) -> str:
    """One line saying what a proposed change would do."""
    kind = change["type"]
    if kind == "set_mapping":
        m = change["mapping"]
        return (
            f"Map {from_id(m)} to {m['common_control_id']} as {m['relationship'].replace('_', ' ')}"
        )
    if kind == "remove_mapping":
        return f"Remove mapping {change['mapping_id']}"
    if kind == "link_entity":
        was = f", in place of {change['replaces']}" if change["replaces"] else ""
        return f"Record that {change['entity_id']} operates {change['system_id']}{was}"
    if kind == "link_third_party":
        if change["end"]:
            return f"Record that {change['system_id']} no longer depends on {change['entity_id']}"
        return (
            f"Record that {change['system_id']} depends on {change['entity_id']}"
            f" for {change['service']}"
        )
    if kind == "scoping_rule":
        target = _target(change["applies"])
        if change["retire"]:
            return f"Retire scoping rule {change['rule_id']} for {target}"
        verb = "Change" if change["before"] else "Add"
        return f"{verb} scoping rule {change['rule_id']}: {target} applies where {words(change['condition'])}"
    if kind == "scoping_decision":
        target = _target(change["applies"])
        if change["in_scope"] is None:
            return f"Withdraw the decision on {target} for {change['system_id']}"
        does = "applies" if change["in_scope"] else "does not apply"
        return f"Decide that {target} {does} to {change['system_id']}"
    if kind == "create_document":
        d = change["data"]
        return f"Start the {d['kind']} '{d['title']}' ({d['key']}), owner {d['owner']}"
    if kind == "update_draft":
        return f"Change the draft of {change['id']}"
    if kind == "add_requirements":
        first, last = change["pages"]
        return (
            f"Add {len(change['requirements'])} requirements from pages {first} to {last} "
            f"({change['ingest_id']})"
        )
    if kind == "add_common_control":
        return f"Add common control {change['id']}: {change['data']['name']}"
    if kind == "activate":
        return f"Activate {change['id']} with owner {change['set']['owner']}"
    if kind == "reword_common_control":
        return f"Reword {change['id']} ({', '.join(sorted(change['set']))})"
    if kind == "add_sub_control":
        d = change["data"]
        return f"Add a {d['type']} sub-control to {d['common_control_id']}: {d['statement']}"
    if kind == "reword_sub_control":
        return f"Reword sub-control {change['id']}: {change['set']['statement']}"
    if kind == "retire_sub_control":
        return f"Retire sub-control {change['id']}"
    if kind == "split_sub_control":
        return f"Split sub-control {change['id']} into {len(change['into'])}"
    return kind


class ControlsMixin(Mixin):
    """The part of the service that deals in controls and mappings."""

    # --- reading -----------------------------------------------------------------

    @staticmethod
    def _control(r: Reader, common_control_id: str) -> dict[str, Any]:
        cc = r.get("common_control", common_control_id)
        if cc is None:
            raise PallasError("not_found", f"no common control {common_control_id}")
        return cc

    @staticmethod
    def _decider(cc: dict[str, Any] | None) -> str:
        """Who answers for a control: its owner once it has one; until then
        the governance function, which approves the first set (DESIGN 4.2)."""
        return cc["owner"] if cc and cc.get("owner") else DECIDED_BY_GOVERNANCE

    def list_controls(self, active: bool | None = None) -> list[dict[str, Any]]:
        where = None if active is None else {"active": active}
        with self.store.reader() as r:
            rows = r.list("common_control", where=where)
            subs = r.list("sub_control")
        count: dict[str, int] = {}
        for _, s in subs:
            count[s["common_control_id"]] = count.get(s["common_control_id"], 0) + 1
        return [
            {
                "id": cid,
                "name": cc["name"],
                "active": cc["active"],
                "owner": cc["owner"],
                "family": cc.get("family"),
                "sub_controls": count.get(cid, 0),
            }
            for cid, cc in rows
        ]

    def get_control(self, control_id: str) -> dict[str, Any]:
        """A common control with its sub-controls and mappings, or one
        sub-control."""
        with self.store.reader() as r:
            if sub := r.get("sub_control", control_id):
                parent = self._control(r, sub["common_control_id"])
                return {
                    "id": control_id,
                    **sub,
                    "common_control": {"id": sub["common_control_id"], "name": parent["name"]},
                }
            cc = self._control(r, control_id)
            subs = r.list("sub_control", where={"common_control_id": control_id})
            maps = r.list("mapping", where={"common_control_id": control_id})
            mappings = []
            for mid, m in maps:
                if sid := m["from"].get("statement_id"):
                    found = self._statement(r, sid)
                    doc = found["document"] if found else {}
                    where = {
                        "statement_id": sid,
                        "ref": documents.display(sid),
                        "source": doc.get("title"),
                        "source_version": doc.get("version"),
                    }
                else:
                    q = r.get("requirement", m["from"]["requirement_id"]) or {}
                    source = r.get("source", q.get("source_id", "")) or {}
                    where = {
                        "requirement_id": m["from"]["requirement_id"],
                        "ref": q.get("ref"),
                        "source": source.get("name"),
                        "source_version": source.get("version"),
                    }
                mappings.append(
                    where
                    | {
                        "id": mid,
                        "relationship": m["relationship"],
                        "sub_control_ids": m["sub_control_ids"],
                        "origin": m["origin"],
                    }
                )
        return {
            "id": control_id,
            **cc,
            "sub_controls": [{"id": sid, **s} for sid, s in subs],
            "mappings": sorted(mappings, key=lambda m: (m["source"] or "", m["ref"] or "")),
        }

    # --- the seed ----------------------------------------------------------------

    def seed_controls(
        self, principal: Principal, source_id: str, rationale: str, idempotency_key: str
    ) -> dict[str, Any]:
        """Import a source's controls as the starting set of common controls.

        One common control per top-level control of the source that has not
        been withdrawn, with a mapping saying the two are equal. All of them
        start inactive and unowned: they are reference until something that
        binds the company maps to them.

        Each enhancement of a control (800-53's AC-2(1) of AC-2) is mapped to
        the common control seeded from its base, as asking for more than the
        base: the publisher's own structure says where it belongs, so no agent
        is needed to find it. An enhancement whose base control is active is
        left for its owner, since mapping it there could change what a system
        is expected to meet. Seeding again adds only what is new, including
        the enhancements' mappings for a source seeded before they were made."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            self._require_earned(tx, principal, "seed_controls")
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            source = tx.get("source", source_id)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            reqs = dict(tx.list("requirement", where={"source_id": source_id}))
            ops: list[Op] = []
            added = 0
            for rid, q in reqs.items():
                parent = reqs.get(q["parent_id"] or "")
                top = parent is None or parent["level"] == "group"
                if q["level"] != "control" or q["withdrawn"] or not top:
                    continue
                cid = f"cc_{slug(q['ref'])}"
                if tx.get("common_control", cid) is not None:
                    continue
                added += 1
                ops.append(
                    Op(
                        op="put",
                        kind="common_control",
                        id=cid,
                        data={
                            "name": q["title"] or q["ref"],
                            "objective": q["text"],
                            "family": (parent["title"] or parent["ref"]) if parent else None,
                            "owner": None,
                            "active": False,
                            "seeded_from": rid,
                        },
                    )
                )
                ops.append(
                    Op(
                        op="put",
                        kind="mapping",
                        id=mapping_id(rid, cid),
                        data={
                            "from": {"requirement_id": rid},
                            "common_control_id": cid,
                            "relationship": "equal_to",
                            "sub_control_ids": [],
                            "origin": {"kind": "seed", "source_id": source_id},
                            "via": [],
                            "confidence": None,
                            "rationale": "Seeded from this requirement.",
                        },
                    )
                )
            seeded = {
                rid: cid
                for rid, cid in ((rid, f"cc_{slug(q['ref'])}") for rid, q in reqs.items())
                if tx.get("common_control", cid) is not None
                or any(op.kind == "common_control" and op.id == cid for op in ops)
            }
            mapped = {m["from"].get("requirement_id") for _, m in tx.list("mapping")}
            enhancements = 0
            left_for_owner = []
            for rid, q in reqs.items():
                if q["level"] != "control" or q["withdrawn"] or rid in mapped:
                    continue
                base = self._base_control(reqs, rid)
                if base is None or base == rid or base not in seeded:
                    continue
                cid = seeded[base]
                cc = tx.get("common_control", cid)
                if cc is not None and cc["active"]:
                    left_for_owner.append(rid)
                    continue
                enhancements += 1
                ops.append(
                    Op(
                        op="put",
                        kind="mapping",
                        id=mapping_id(rid, cid),
                        data={
                            "from": {"requirement_id": rid},
                            "common_control_id": cid,
                            "relationship": "superset_of",
                            "sub_control_ids": [],
                            "origin": {"kind": "seed", "source_id": source_id},
                            "via": [],
                            "confidence": None,
                            "rationale": f"An enhancement of {reqs[base]['ref']}: it builds on "
                            "that control and asks for more.",
                        },
                    )
                )
            result = {
                "source_id": source_id,
                "common_controls_added": added,
                "enhancements_mapped": enhancements,
                "enhancements_left_for_owner": len(left_for_owner),
            }
            if not ops:
                return result | {"ledger_ref": []}
            entry = tx.append(
                "controls_seeded",
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    @staticmethod
    def _base_control(reqs: dict[str, dict[str, Any]], rid: str) -> str | None:
        """The top-level control a control or its enhancement belongs to:
        the highest ancestor at the control level, below any group."""
        base = None
        at: str | None = rid
        while at and at in reqs and reqs[at]["level"] == "control":
            base, at = at, reqs[at]["parent_id"]
        return base

    # --- changes, applied or proposed ----------------------------------------------

    def _change_ops(self, tx: Transaction, change: dict[str, Any]) -> list[Op]:
        """The record ops a change makes, checked against the record as it is
        now. Used when a change is applied at once and when a proposal is
        accepted, so the two cannot differ."""
        kind = change["type"]
        for special in (
            self._document_change_ops,
            self._ingest_change_ops,
            self._entity_change_ops,
            self._scoping_change_ops,
        ):
            if (ops := special(tx, change)) is not None:
                return ops
        if kind == "set_mapping":
            m = change["mapping"]
            self._control(tx, m["common_control_id"])
            return [Op(op="put", kind="mapping", id=change["mapping_id"], data=m)]
        if kind == "remove_mapping":
            if tx.get("mapping", change["mapping_id"]) is None:
                raise PallasError("conflict", "the mapping is no longer there")
            return [Op(op="end", kind="mapping", id=change["mapping_id"])]
        if kind == "add_common_control":
            if tx.get("common_control", change["id"]) is not None:
                raise PallasError("conflict", f"{change['id']} already exists")
            return [Op(op="put", kind="common_control", id=change["id"], data=change["data"])]
        if kind in ("activate", "reword_common_control"):
            cc = self._control(tx, change["id"])
            return [Op(op="put", kind="common_control", id=change["id"], data=cc | change["set"])]
        if kind == "add_sub_control":
            self._control(tx, change["data"]["common_control_id"])
            return [Op(op="put", kind="sub_control", id=change["id"], data=change["data"])]
        sub = tx.get("sub_control", change["id"])
        if sub is None:
            raise PallasError("conflict", f"sub-control {change['id']} is no longer there")
        if kind == "reword_sub_control":
            return [Op(op="put", kind="sub_control", id=change["id"], data=sub | change["set"])]
        if kind == "retire_sub_control":
            return [Op(op="end", kind="sub_control", id=change["id"])]
        if kind == "split_sub_control":
            return [Op(op="end", kind="sub_control", id=change["id"])] + [
                Op(op="put", kind="sub_control", id=p["id"], data=p["data"]) for p in change["into"]
            ]
        raise PallasError("invalid_input", f"unknown change type {kind}", "type")

    def _settle(
        self,
        tx: Transaction,
        principal: Principal,
        change: dict[str, Any],
        *,
        propose: bool,
        reason: str,
        decides: str,
        rationale: str,
        idempotency_key: str,
        confidence: float | None,
        extra: dict[str, Any],
    ) -> dict[str, Any]:
        """Apply a change now, or record it as a proposal for whoever decides."""
        ops = self._change_ops(tx, change)  # a proposal that could not apply is refused now
        if not propose:
            result = {"outcome": "applied", "reason": reason} | extra
            entry = tx.append(
                change["type"],
                principal,
                rationale,
                payload={"result": result, "change": change},
                ops=ops,
                idempotency_key=idempotency_key,
            )
            self._rederive_after(tx, change)
            return result | {"ledger_ref": [entry.id]}
        pid = new_id("prop")
        result = {
            "outcome": "proposed",
            "reason": reason,
            "proposal_id": pid,
            "decided_by": decides,
        } | extra
        proposal = {
            "change": change,
            "state": "open",
            "proposed_by": principal.id,
            "job_id": principal.job_id,
            "decides": decides,
            "rationale": rationale,
            "confidence": confidence,
            "decided_by": None,
            "decision_rationale": None,
        }
        entry = tx.append(
            "proposed",
            principal,
            rationale,
            payload={"result": result},
            ops=[Op(op="put", kind="proposal", id=pid, data=proposal)],
            idempotency_key=idempotency_key,
        )
        return result | {"ledger_ref": [entry.id]}

    def propose_mapping(
        self,
        principal: Principal,
        *,
        requirement_id: str | None = None,
        statement_id: str | None = None,
        common_control_id: str | None = None,
        relationship: str | None = None,
        sub_control_ids: list[str] | None = None,
        confidence: float | None = None,
        mapping_id_to_remove: str | None = None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Add, change or remove a mapping to a common control, from a
        requirement of a source or from a statement of one of the company's
        own documents. `relationship` reads from that to the control.

        Whether it applies at once is decided by effect (DESIGN 7.3): a
        mapping that could change what any system is expected to meet waits
        for the control's owner. Until scoping exists, that is any mapping
        from a requirement of an adopted source, and any from a statement,
        since a statement exists only in a document that is in force."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]

            change: dict[str, Any]
            extra: dict[str, Any]
            if mapping_id_to_remove:
                old = tx.get("mapping", mapping_id_to_remove)
                if old is None:
                    raise PallasError("not_found", f"no mapping {mapping_id_to_remove}")
                change = {"type": "remove_mapping", "mapping_id": mapping_id_to_remove}
                requirement_id = old["from"].get("requirement_id")
                statement_id = old["from"].get("statement_id")
                common_control_id = old["common_control_id"]
                extra = {"mapping_id": mapping_id_to_remove}
            else:
                if relationship not in RELATIONSHIPS:
                    raise PallasError(
                        "invalid_input", f"one of {sorted(RELATIONSHIPS)}", "relationship"
                    )
                if bool(requirement_id) == bool(statement_id) or not common_control_id:
                    raise PallasError(
                        "invalid_input",
                        "one requirement or one statement, and a common control, are needed",
                        "from",
                    )
                source_id = requirement_id or statement_id
                assert source_id is not None  # exactly one, checked above
                subs = sub_control_ids or []
                for sid in subs:
                    sub = tx.get("sub_control", sid)
                    if sub is None or sub["common_control_id"] != common_control_id:
                        raise PallasError(
                            "invalid_input",
                            f"{sid} is not a sub-control of {common_control_id}",
                            "sub_control_ids",
                        )
                mid = mapping_id(source_id, common_control_id)
                change = {
                    "type": "set_mapping",
                    "mapping_id": mid,
                    "mapping": {
                        "from": {"requirement_id": requirement_id}
                        if requirement_id
                        else {"statement_id": statement_id},
                        "common_control_id": common_control_id,
                        "relationship": relationship,
                        "sub_control_ids": subs,
                        "origin": {"kind": "person" if principal.human else "agent"},
                        "via": [],
                        "confidence": confidence,
                        "rationale": rationale,
                    },
                }
                extra = {"mapping_id": mid, "replaces_existing": tx.get("mapping", mid) is not None}
                # The requirement asks for more than the control covers.
                if relationship in ("superset_of", "intersects_with"):
                    extra["remainder"] = (
                        "The control does not cover all of the requirement; "
                        "what is left over will be reported as a gap."
                    )

            self._within_job(tx, principal, "propose_mapping", requirement_id or statement_id)
            cc = self._control(tx, common_control_id)
            if statement_id:
                found = self._statement(tx, statement_id)
                if found is None:
                    raise PallasError("not_found", f"no statement {statement_id} in force")
                if change["type"] == "set_mapping":
                    # The wording this was judged against, so a later rewording
                    # can be noticed (DESIGN 5.3).
                    change["mapping"]["statement_version"] = found["version"]
                binding = True
                reason = (
                    f"{found['document']['title']} is in force, so this could change "
                    "what systems are expected to meet."
                )
            else:
                q = tx.get("requirement", requirement_id) if requirement_id else None
                if q is None:
                    raise PallasError("not_found", f"no requirement {requirement_id}")
                source = tx.get("source", q["source_id"]) or {}
                binding = source.get("state") == "adopted"
                reason = (
                    f"{source.get('name')} {source.get('version')} is adopted, so this could "
                    "change what systems are expected to meet."
                    if binding
                    else f"{source.get('name')} {source.get('version')} is not adopted, so no "
                    "system's expected controls change."
                )
            if not binding:
                earned, why = self._earned(tx, principal, "propose_mapping")
                if not earned:
                    binding = True
                    reason = f"{reason} {why} So it waits for the control's owner."
            return self._settle(
                tx,
                principal,
                change,
                propose=binding,
                reason=reason,
                decides=self._decider(cc),
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra=extra,
            )

    def propose_control(
        self,
        principal: Principal,
        change: dict[str, Any],
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Activate, add or reword a common control, or add, reword, split or
        retire a sub-control. Always a proposal: these are norms."""
        rationale = self._text(rationale, "rationale")
        kind = change.get("type")

        def sub_data(spec: dict[str, Any], cc_id: str) -> dict[str, Any]:
            # `type` names the change, so the kind of control is `control_type`.
            if spec.get("control_type") not in TYPES:
                raise PallasError("invalid_input", f"one of {sorted(TYPES)}", "control_type")
            return {
                "common_control_id": cc_id,
                "statement": self._text(spec.get("statement", ""), "statement"),
                "type": spec["control_type"],
                "relevant_kinds": spec.get("relevant_kinds"),
            }

        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "propose_control", None)
            cc: dict[str, Any] | None = None
            normal: dict[str, Any]
            extra: dict[str, Any]
            if kind == "add_common_control":
                name = self._text(change.get("name", ""), "name")
                cid = f"cc_{slug(change.get('id') or name)}"
                normal = {
                    "type": kind,
                    "id": cid,
                    "data": {
                        "name": name,
                        "objective": self._text(change.get("objective", ""), "objective"),
                        "family": change.get("family"),
                        "owner": change.get("owner"),
                        "active": False,
                        "seeded_from": None,
                    },
                }
                extra = {"common_control_id": cid}
            elif kind == "activate":
                cc = self._control(tx, change.get("common_control_id", ""))
                owner = self._text(change.get("owner") or cc["owner"] or "", "owner")
                normal = {
                    "type": kind,
                    "id": change["common_control_id"],
                    "set": {"active": True, "owner": owner},
                }
                extra = {"common_control_id": change["common_control_id"]}
            elif kind == "reword_common_control":
                cc = self._control(tx, change.get("common_control_id", ""))
                new = {k: self._text(change[k], k) for k in ("name", "objective") if k in change}
                if not new:
                    raise PallasError("invalid_input", "give a name or an objective", "name")
                normal = {"type": kind, "id": change["common_control_id"], "set": new}
                extra = {"common_control_id": change["common_control_id"]}
            elif kind == "add_sub_control":
                cc = self._control(tx, change.get("common_control_id", ""))
                sid = new_id("sc")
                normal = {
                    "type": kind,
                    "id": sid,
                    "data": sub_data(change, change["common_control_id"]),
                }
                extra = {"sub_control_id": sid}
            elif kind in ("reword_sub_control", "retire_sub_control", "split_sub_control"):
                sid = change.get("sub_control_id", "")
                sub = tx.get("sub_control", sid)
                if sub is None:
                    raise PallasError("not_found", f"no sub-control {sid}")
                cc = self._control(tx, sub["common_control_id"])
                normal = {"type": kind, "id": sid}
                extra = {"sub_control_id": sid}
                if kind == "reword_sub_control":
                    normal["set"] = sub_data(
                        {
                            "statement": change.get("statement", sub["statement"]),
                            "control_type": change.get("control_type", sub["type"]),
                            "relevant_kinds": change.get("relevant_kinds", sub["relevant_kinds"]),
                        },
                        sub["common_control_id"],
                    )
                elif kind == "split_sub_control":
                    parts = change.get("into") or []
                    if len(parts) < 2:
                        raise PallasError("invalid_input", "split into at least two", "into")
                    normal["into"] = [
                        {
                            "id": new_id("sc"),
                            "data": sub_data(p, sub["common_control_id"]) | {"split_from": sid},
                        }
                        for p in parts
                    ]
                    extra["into"] = [p["id"] for p in normal["into"]]
            else:
                raise PallasError("invalid_input", f"unknown change type {kind}", "type")

            return self._settle(
                tx,
                principal,
                normal,
                propose=True,
                reason="A change to the company's own controls waits for a person.",
                decides=self._decider(cc),
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra=extra,
            )

    # --- proposals -----------------------------------------------------------------

    def get_proposal(self, proposal_id: str, principal: Principal | None = None) -> dict[str, Any]:
        """One proposal. The text of a document draft is shown only to those
        with a part in it: whoever proposed it, whoever decides it, and the
        governance function."""
        with self.store.reader() as r:
            p = r.get("proposal", proposal_id)
            if p is None:
                raise PallasError("not_found", f"no proposal {proposal_id}")
            change = p["change"]
            if change["type"] in ("create_document", "update_draft"):
                who = principal.id if principal else None
                entitled = principal is not None and (
                    who == p["proposed_by"]
                    or p["decides"] in authority.decides_as(r, principal)
                    or GOVERNANCE in self._roles(r, who)
                )
                if not entitled:
                    hidden = {"markdown": None, "text_withheld": True}
                    change = dict(change)
                    if "draft" in change:
                        change["draft"] = change["draft"] | hidden
                    else:
                        change["data"] = change["data"] | {
                            "draft": change["data"]["draft"] | hidden
                        }
        return {"id": proposal_id, "summary": describe_change(p["change"]), **p, "change": change}

    def list_proposals(
        self, principal: Principal | None = None, state: str | None = "open"
    ) -> list[dict[str, Any]]:
        """Proposals in a state; given a principal, only those it may decide."""
        with self.store.reader() as r:
            rows = r.list("proposal", where={"state": state} if state else None)
            if principal is not None:
                mine = authority.decides_as(r, principal)
                rows = [(i, p) for i, p in rows if p["decides"] in mine]
        return [{"id": i, "summary": describe_change(p["change"]), **p} for i, p in rows]

    def decide_proposal(
        self,
        principal: Principal,
        proposal_id: str,
        decision: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Accept or reject a proposal within the caller's authority. An
        owner's agent may call this on the owner's instruction; a platform
        agent may not."""
        rationale = self._text(rationale, "rationale")
        if decision not in ("accept", "reject"):
            raise PallasError("invalid_input", "accept or reject", "decision")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            p = tx.get("proposal", proposal_id)
            if p is None:
                raise PallasError("not_found", f"no proposal {proposal_id}")
            if p["state"] != "open":
                raise PallasError("conflict", f"already {p['state']}")
            authority.require_decider(tx, principal, p["decides"])
            state = "accepted" if decision == "accept" else "rejected"
            ops = self._change_ops(tx, p["change"]) if decision == "accept" else []
            # A norm records who decided it and on what proposal.
            ops = [
                op.model_copy(
                    update={
                        "data": (op.data or {})
                        | {"decided_by": principal.id, "proposal_id": proposal_id}
                    }
                )
                if op.op == "put" and op.kind in DECIDED_NORMS
                else op
                for op in ops
            ]
            ops.append(
                Op(
                    op="put",
                    kind="proposal",
                    id=proposal_id,
                    data=p
                    | {"state": state, "decided_by": principal.id, "decision_rationale": rationale},
                )
            )
            result = {"proposal_id": proposal_id, "state": state, "change": p["change"]["type"]}
            entry = tx.append(
                f"proposal_{state}",
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
            if state == "accepted":
                self._rederive_after(tx, p["change"])
        return result | {"ledger_ref": [entry.id]}

    # --- published crosswalks ------------------------------------------------------

    @staticmethod
    def _refs(reqs: dict[str, dict[str, Any]]) -> dict[str, str]:
        """Every way a source's requirements are referred to, to their ids."""
        index: dict[str, str] = {}
        for rid, q in reqs.items():
            for ref in (q["ref"], q["oscal_id"], *q.get("alt_refs", [])):
                index.setdefault(norm_ref(ref), rid)
        return index

    @staticmethod
    def _seed_control(
        tx: Reader, reqs: dict[str, dict[str, Any]], rid: str
    ) -> tuple[str, bool] | None:
        """The common control a requirement stands for: the one seeded from
        it, or from the control it enhances. The flag says it was exact."""
        for candidate, exact in ((rid, True), (reqs[rid]["parent_id"], False)):
            if not candidate:
                continue
            for _, m in tx.list("mapping", where={"from": {"requirement_id": candidate}}):
                if m["relationship"] == "equal_to":
                    return m["common_control_id"], exact
        return None

    def import_crosswalk(
        self,
        principal: Principal,
        crosswalk: Crosswalk,
        *,
        from_source: str,
        to_source: str,
        content: bytes | None = None,
        origin: str = "",
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Record a publisher's crosswalk between two sources, and the
        mappings to common controls that follow from it.

        The links are facts and are kept as given. A mapping follows where
        the far end of a link is a requirement a common control was seeded
        from, or an enhancement of one. Taken from a published crosswalk,
        these apply at once (DESIGN 7.3). A mapping a person or agent has
        already made for the same pair is left as it is."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            for sid in (from_source, to_source):
                if tx.get("source", sid) is None:
                    raise PallasError("not_found", f"no source {sid}")
            froms = dict(tx.list("requirement", where={"source_id": from_source}))
            tos = dict(tx.list("requirement", where={"source_id": to_source}))
            from_refs, to_refs = self._refs(froms), self._refs(tos)
            published = {
                "kind": "published",
                "name": crosswalk.name,
                "version": crosswalk.version,
                "publisher": crosswalk.publisher,
            }
            digest = (
                tx.put_material(content, "application/octet-stream", origin) if content else None
            )

            ops: list[Op] = []
            unresolved_from: set[str] = set()
            unresolved_to: set[str] = set()
            derived: dict[tuple[str, str], dict[str, Any]] = {}
            links = no_control = 0
            for link in crosswalk.links:
                a, b = from_refs.get(norm_ref(link.from_ref)), to_refs.get(norm_ref(link.to_ref))
                if a is None:
                    unresolved_from.add(link.from_ref)
                if b is None:
                    unresolved_to.add(link.to_ref)
                if a is None or b is None:
                    continue
                links += 1
                data = {
                    "from_requirement": a,
                    "to_requirement": b,
                    "relationship": link.relationship,
                    "crosswalk": published,
                }
                lid = f"xw_{_hash(crosswalk.name, a, b)}"
                if tx.get("crosswalk_link", lid) != data:
                    ops.append(Op(op="put", kind="crosswalk_link", id=lid, data=data))
                found = self._seed_control(tx, tos, b)
                if found is None:
                    no_control += 1
                    continue
                cid, exact = found
                m = derived.setdefault(
                    (a, cid),
                    {
                        "from": {"requirement_id": a},
                        "common_control_id": cid,
                        "relationship": "intersects_with",
                        "sub_control_ids": [],
                        "origin": published,
                        "via": [],
                        "confidence": None,
                        "rationale": f"From {crosswalk.name}.",
                    },
                )
                m["via"].append(b)
                # The publisher's own relationship holds only where the link
                # lands on the very requirement the control was seeded from.
                if exact and link.relationship:
                    m["relationship"] = link.relationship

            added = changed = kept = 0
            for (a, cid), m in derived.items():
                m["via"] = sorted(set(m["via"]))
                mid = mapping_id(a, cid)
                old = tx.get("mapping", mid)
                if old == m:
                    continue
                if old is not None and old["origin"]["kind"] in ("person", "agent"):
                    kept += 1
                    continue
                added, changed = added + (old is None), changed + (old is not None)
                ops.append(Op(op="put", kind="mapping", id=mid, data=m))

            result = {
                "crosswalk": crosswalk.name,
                "links": links,
                "links_without_a_common_control": no_control,
                "unresolved_from": sorted(unresolved_from)[:20],
                "unresolved_to": sorted(unresolved_to)[:20],
                "unresolved_count": len(unresolved_from) + len(unresolved_to),
                "mappings_added": added,
                "mappings_changed": changed,
                "mappings_kept_as_decided": kept,
                "material": digest,
            }
            if not ops:
                return result | {"ledger_ref": []}
            entry = tx.append(
                "crosswalk_imported",
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
            if added or changed:
                self._rederive(
                    tx, {"kind": "mapping", "detail": f"Mappings taken from {crosswalk.name}"}
                )
        return result | {"ledger_ref": [entry.id]}

    # --- candidates ----------------------------------------------------------------

    INDEXED = ("common_control", "sub_control", "requirement", "statement")

    def refresh_index(self, kinds: tuple[str, ...] = INDEXED) -> dict[str, Any]:
        """Bring the search index up to date with the records of these kinds.
        Only what is new or reworded is embedded again."""
        body = {
            "common_control": control_body,
            "sub_control": lambda s: s["statement"],
            "requirement": requirement_body,
            "statement": lambda s: s["text"],
        }
        out: dict[str, Any] = {"model": self.embedder.name, "written": 0}
        with self.store.transaction() as tx:
            for kind in kinds:
                bodies = {i: body[kind](d) for i, d in tx.list(kind)}
                out["written"] += tx.index_sync(kind, bodies, self.embedder)
                out[kind + "s"] = len(bodies)
        return out

    def search(self, query: str, kinds: list[str] | None = None, limit: int = 20) -> dict[str, Any]:
        """Find requirements, common controls and sub-controls by words or by
        meaning. Searches what is held now, not the past."""
        query = self._text(query, "query")
        wanted = tuple(kinds or self.INDEXED)
        if set(wanted) - set(self.INDEXED):
            raise PallasError("invalid_input", f"one of {list(self.INDEXED)}", "kinds")
        self.refresh_index(wanted)
        [vector] = self.embedder.embed([query])
        scores: dict[tuple[str, str], float] = {}
        how: dict[tuple[str, str], list[str]] = {}
        with self.store.reader() as r:
            for kind in wanted:
                found = {
                    "words": r.search_words(kind, query, limit),
                    "similarity": r.search_similar(kind, vector, self.embedder.name, limit),
                }
                for method, hits in found.items():
                    for rank, (rid, _) in enumerate(hits):
                        key = (kind, rid)
                        scores[key] = scores.get(key, 0.0) + 1.0 / (60 + rank)
                        how.setdefault(key, []).append(method)
            items = []
            for kind, rid in sorted(scores, key=lambda k: (-scores[k], k))[:limit]:
                d = r.get(kind, rid) or {}
                item = {"kind": kind, "id": rid, "from": how[(kind, rid)]}
                if kind == "requirement":
                    source = r.get("source", d["source_id"]) or {}
                    item |= {
                        "ref": d["ref"],
                        "title": d["title"],
                        "source": f"{source.get('name')} {source.get('version')}",
                        "withdrawn": d["withdrawn"],
                    }
                elif kind == "common_control":
                    item |= {"name": d["name"], "active": d["active"]}
                elif kind == "statement":
                    item |= {
                        "written": documents.display(rid),
                        "text": d["text"],
                        "document_id": d["document_id"],
                    }
                else:
                    item |= {
                        "statement": d["statement"],
                        "common_control_id": d["common_control_id"],
                    }
                items.append(item)
        return {"query": query, "model": self.embedder.name, "items": items}

    def find_mapping_candidates(self, item_id: str, limit: int = 10) -> dict[str, Any]:
        """The common controls most likely to relate to a requirement or a
        statement, from three places: published crosswalks, shared words, and
        nearness in meaning. Each candidate says where it came from. Controls
        already mapped to it are listed apart, and are not candidates."""
        self.refresh_index(("common_control",))
        requirement_id = item_id
        with self.store.reader() as r:
            if item_id.startswith("stm_"):
                found = self._statement(r, item_id)
                if found is None:
                    raise PallasError("not_found", f"no statement {item_id} in force")
                q = {"title": None, "text": found["text"]}
                key = "statement_id"
            else:
                q = r.need("requirement", item_id)
                key = "requirement_id"
            mapped = {
                m["common_control_id"]: {"mapping_id": mid, "relationship": m["relationship"]}
                for mid, m in r.list("mapping", where={"from": {key: item_id}})
            }
            text = " ".join(x for x in (q["title"], q["text"]) if x)

            ranked: dict[str, list[str]] = {"published": [], "words": [], "similarity": []}
            detail: dict[str, dict[str, Any]] = {}
            for field, other in (
                ("from_requirement", "to_requirement"),
                ("to_requirement", "from_requirement"),
            ):
                for _, link in r.list("crosswalk_link", where={field: requirement_id}):
                    far = r.get("requirement", link[other])
                    if far is None:
                        continue
                    far_reqs = {link[other]: far}
                    if far["parent_id"]:
                        far_reqs[far["parent_id"]] = r.get("requirement", far["parent_id"]) or {}
                    found = self._seed_control(r, far_reqs, link[other])
                    for _, m in r.list("mapping", where={"from": {"requirement_id": link[other]}}):
                        if m["relationship"] != "no_relationship":
                            found = found or (m["common_control_id"], True)
                    if found and found[0] not in ranked["published"]:
                        ranked["published"].append(found[0])
                        detail.setdefault(found[0], {})["published"] = {
                            "crosswalk": link["crosswalk"]["name"],
                            "via": far["ref"],
                        }
            wide = max(limit * 3, 30)
            for cid, score in r.search_words("common_control", text, wide):
                ranked["words"].append(cid)
                detail.setdefault(cid, {})["words"] = round(score, 4)
            [vector] = self.embedder.embed([text])
            for cid, score in r.search_similar("common_control", vector, self.embedder.name, wide):
                ranked["similarity"].append(cid)
                detail.setdefault(cid, {})["similarity"] = round(score, 4)

            # Reciprocal rank fusion: a control placed well by several
            # methods beats one placed first by a single method.
            scores: dict[str, float] = {}
            for ids in ranked.values():
                for rank, cid in enumerate(ids):
                    scores[cid] = scores.get(cid, 0.0) + 1.0 / (60 + rank)
            order = sorted((c for c in scores if c not in mapped), key=lambda c: (-scores[c], c))
            candidates = []
            for cid in order[:limit]:
                cc = r.get("common_control", cid) or {}
                candidates.append(
                    {
                        "common_control_id": cid,
                        "name": cc.get("name"),
                        "active": cc.get("active"),
                        "from": [k for k in ranked if cid in ranked[k]],
                        "score": round(scores[cid], 5),
                        "detail": detail[cid],
                    }
                )
        return {
            key: item_id,
            "searched_on": "title and text"
            if q["text"] and q["title"]
            else "text"
            if q["text"]
            else "title only",
            "model": self.embedder.name,
            "already_mapped": [{"common_control_id": c, **m} for c, m in mapped.items()],
            "candidates": candidates,
        }
