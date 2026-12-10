"""Proposals laid out for the person who decides them (STACK 27).

`list_proposals` gives a proposal as it is held: a change and a line saying
what it does. That is enough for an agent, which can ask for more, and not
enough for a person reading a page: "Map req_nist_csf_2.0_gv.po-01 to
cc_pm-1 as intersects with" names two things the reader has not seen. Here
each open proposal comes with what it is about, in words: the requirement's
text, the control's objective, what the relationship means, who proposed it
and from which job, what is already mapped, and what accepting it would do
to each system's expected controls and scoping.

The effect is worked out as the what-if does it (`expectedsvc`): the world
as it is, and the same world with the one change laid over it. Nothing is
written. Text from a publisher or an agent is returned as data, to be shown
escaped."""

from __future__ import annotations

import dataclasses
from typing import Any

from . import documents, scoping
from .authority import DECIDED_BY_GOVERNANCE
from .controls import describe_change, from_id
from .derivation import Derived, World, derive
from .mixin import Mixin
from .model import Principal
from .scopingsvc import target_key
from .store import Reader

# What a proposal is about, for grouping them on a page: change type -> group.
GROUPS = {
    "set_mapping": "mapping",
    "remove_mapping": "mapping",
    "scoping_rule": "scoping",
    "scoping_decision": "scoping",
    "create_document": "document",
    "update_draft": "document",
    "add_common_control": "control",
    "activate": "control",
    "reword_common_control": "control",
    "add_sub_control": "control",
    "reword_sub_control": "control",
    "retire_sub_control": "control",
    "split_sub_control": "control",
    "link_entity": "entity",
    "link_third_party": "entity",
    "add_requirements": "requirements",
}
GROUP_NAMES = {
    "mapping": "Mappings",
    "scoping": "Scoping",
    "document": "Documents",
    "control": "Controls",
    "entity": "Legal entities",
    "requirements": "Requirements read from text",
    "other": "Other",
}

# What each relationship says, read from the requirement (or statement) to
# the control, as `propose_mapping` takes it.
RELATIONSHIP_WORDS = {
    "equal_to": "the requirement and the control ask for the same thing",
    "subset_of": "the control covers all the requirement asks, and more",
    "superset_of": "the requirement asks for more than the control covers; "
    "what is left over is reported as a gap",
    "intersects_with": "they overlap; neither covers the other. What the control "
    "does not cover is reported as a gap",
    "no_relationship": "the two are not related; nothing is expected through this mapping",
}


def group_of(change_type: str) -> str:
    return GROUPS.get(change_type, "other")


def relationship(rel: str | None) -> dict[str, Any]:
    return {
        "name": (rel or "").replace("_", " "),
        "means": RELATIONSHIP_WORDS.get(rel or "", ""),
    }


def origin_words(origin: dict[str, Any] | None) -> str:
    """Where a mapping came from, in words."""
    origin = origin or {}
    kind = origin.get("kind")
    if kind == "published":
        return f"published: {origin.get('name')} ({origin.get('publisher')})"
    if kind == "seed":
        return "seeded from this requirement"
    if kind == "person":
        return "decided by a person"
    if kind == "agent":
        return "proposed by an agent and accepted"
    return str(kind or "unknown")


def _readable(value: Any) -> str:
    """A field of a change, as a line of text."""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(_readable(v) for v in value) or "none"
    if isinstance(value, dict):
        return "; ".join(f"{k.replace('_', ' ')}: {_readable(v)}" for k, v in value.items())
    return str(value)


def _audience(rule: dict[str, Any] | None) -> str | None:
    if not rule:
        return None
    if rule.get("everyone"):
        return "everyone"
    return ", ".join(rule.get("units") or [])


class ProposalsMixin(Mixin):
    """The part of the service that lays proposals out for a person."""

    def proposals_to_decide(
        self, principal: Principal, group: str | None = None
    ) -> list[dict[str, Any]]:
        """Each open proposal the caller may decide, with what is needed to
        decide it in `shows`. `group` narrows to one of GROUPS' values."""
        listed = [
            p
            for p in self.list_proposals(principal)
            if group is None or group_of(p["change"]["type"]) == group
        ]
        if not listed:
            return []
        # The text of a document draft, as get_proposal would give it to this caller.
        listed = [
            self.get_proposal(p["id"], principal)
            if group_of(p["change"]["type"]) == "document"
            else p
            for p in listed
        ]
        out = []
        with self.store.reader() as r:
            world = self._world(r)
            base: dict[str, Derived] = {sid: derive(world, sid) for sid in world.systems}
            for p in sorted(listed, key=self._proposal_order):
                kind = p["change"]["type"]
                shows: dict[str, Any] = {
                    "group": group_of(kind),
                    "decides": "the governance function"
                    if p["decides"] == DECIDED_BY_GOVERNANCE
                    else p["decides"],
                    "proposer": self._proposer(r, p),
                    "fields": [
                        {"name": k.replace("_", " "), "value": _readable(v)}
                        for k, v in p["change"].items()
                        if k != "type"
                    ],
                }
                if shows["group"] == "control":
                    shows |= self._shows_control(r, p)
                elif lay := getattr(self, f"_shows_{kind}", None):
                    shows |= lay(r, p, listed)
                shows["effect"] = self._effect(r, world, base, p["change"])
                out.append(p | {"group": shows["group"], "shows": shows})
        return out

    @staticmethod
    def _proposal_order(p: dict[str, Any]) -> tuple:
        change = p["change"]
        where = from_id(change["mapping"]) if change["type"] == "set_mapping" else ""
        return (group_of(change["type"]), where, p["id"])

    @staticmethod
    def _proposer(r: Reader, p: dict[str, Any]) -> dict[str, Any]:
        """Who proposed it, and the job it came from, if any."""
        out: dict[str, Any] = {"id": p["proposed_by"], "job": None}
        if p.get("job_id") and (job := r.get("job", p["job_id"])):
            context = job.get("context") or {}
            source = context.get("source") or {}
            out["job"] = {
                "id": p["job_id"],
                "role": job["role"],
                "status": job["status"],
                "question": job["question"],
                "summary": job.get("summary"),
                "confidence": job.get("confidence"),
                "item_count": len(context.get("item_ids", [])),
                "source": " ".join(x for x in (source.get("name"), source.get("version")) if x)
                or None,
            }
        return out

    # --- what a proposal is about, by kind --------------------------------------------

    def _from_item(self, r: Reader, frm: dict[str, Any]) -> dict[str, Any]:
        """A requirement of a source, or a statement of a document, as a reader sees it."""
        if sid := frm.get("statement_id"):
            found = self._statement(r, sid)
            return {
                "kind": "statement",
                "id": sid,
                "ref": documents.display(sid),
                "document": found["document"]["title"] if found else None,
                "document_id": found["document_id"] if found else None,
                "untrusted_text": found["text"] if found else None,
                "missing": found is None,
            }
        rid = frm["requirement_id"]
        q = r.get("requirement", rid)
        if q is None:
            return {"kind": "requirement", "id": rid, "missing": True}
        source = r.get("source", q["source_id"]) or {}
        parent = r.get("requirement", q["parent_id"]) if q.get("parent_id") else None
        return {
            "kind": "requirement",
            "id": rid,
            "missing": False,
            "source": " ".join(x for x in (source.get("name"), source.get("version")) if x),
            "source_adopted": source.get("state") == "adopted",
            "ref": q["ref"],
            "title": q["title"],
            "parent": {"ref": parent["ref"], "title": parent["title"]} if parent else None,
            "withdrawn": q["withdrawn"],
            "text_withheld": q.get("text_withheld", False),
            "untrusted_text": q["text"],
            "untrusted_guidance": q.get("guidance"),
            "untrusted_notes": q.get("notes"),
        }

    @staticmethod
    def _control_shown(r: Reader, cid: str, named: list[str] | None = None) -> dict[str, Any]:
        cc = r.get("common_control", cid)
        if cc is None:
            return {"id": cid, "missing": True}
        subs = r.list("sub_control", where={"common_control_id": cid})
        return {
            "id": cid,
            "missing": False,
            "name": cc["name"],
            "family": cc.get("family"),
            "objective": cc.get("objective"),
            "active": cc["active"],
            "owner": cc.get("owner"),
            "sub_controls": [
                {
                    "id": sid,
                    "statement": s["statement"],
                    "type": s["type"],
                    "relevant_kinds": s.get("relevant_kinds"),
                    "named": sid in (named or []),
                }
                for sid, s in subs
            ],
        }

    def _mapping_shows(
        self,
        r: Reader,
        p: dict[str, Any],
        listed: list[dict[str, Any]],
        mid: str,
        m: dict[str, Any],
    ) -> dict[str, Any]:
        frm = from_id(m)
        key = "statement_id" if frm.startswith("stm_") else "requirement_id"
        held = []
        for other_id, other in r.list("mapping", where={"from": {key: frm}}):
            cc = r.get("common_control", other["common_control_id"]) or {}
            held.append(
                {
                    "id": other_id,
                    "common_control_id": other["common_control_id"],
                    "name": cc.get("name"),
                    "active": cc.get("active"),
                    "relationship": relationship(other["relationship"]),
                    "origin": origin_words(other.get("origin")),
                    "this_one": other_id == mid,
                }
            )
        also = [
            {
                "proposal_id": o["id"],
                "common_control_id": o["change"]["mapping"]["common_control_id"],
                "relationship": relationship(o["change"]["mapping"]["relationship"]).get("name"),
            }
            for o in listed
            if o["id"] != p["id"]
            and o["change"]["type"] == "set_mapping"
            and from_id(o["change"]["mapping"]) == frm
        ]
        return {
            "from": self._from_item(r, m["from"]),
            "control": self._control_shown(r, m["common_control_id"], m.get("sub_control_ids")),
            "relationship": relationship(m["relationship"]),
            "confidence": p["confidence"]
            if p.get("confidence") is not None
            else m.get("confidence"),
            "already_mapped": sorted(held, key=lambda h: (not h["this_one"], h["id"])),
            "replaces": next((h for h in held if h["this_one"]), None),
            "also_proposed": also,
        }

    def _shows_set_mapping(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        return self._mapping_shows(r, p, listed, change["mapping_id"], change["mapping"])

    def _shows_remove_mapping(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        m = r.get("mapping", p["change"]["mapping_id"])
        if m is None:
            return {"gone": True}
        return self._mapping_shows(r, p, listed, p["change"]["mapping_id"], m) | {"gone": False}

    def _target_shown(self, r: Reader, applies: dict[str, str]) -> dict[str, Any]:
        """The source or document a rule or decision is about."""
        if "source_key" in applies:
            versions = [s for _, s in r.list("source") if s["key"] == applies["source_key"]]
            adopted = next((s for s in versions if s.get("state") == "adopted"), None)
            return {
                "kind": "source",
                "title": (adopted or (versions[0] if versions else {})).get("name")
                or applies["source_key"],
                "adopted": f"{adopted['name']} {adopted['version']}" if adopted else None,
            }
        doc = r.get("document", applies["document_id"]) or {}
        return {
            "kind": "document",
            "title": doc.get("title") or applies["document_id"],
            "document_id": applies["document_id"],
            "in_force": doc.get("state") == "published",
        }

    def _shows_scoping_rule(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        before = change.get("before")
        scene = self._scene(r)
        return {
            "target": self._target_shown(r, change["applies"]),
            "rule_id": change["rule_id"],
            "retire": change["retire"],
            "in_words": scoping.words(change["condition"]) if change["condition"] else None,
            "before_in_words": scoping.words(before["condition"]) if before else None,
            "today": self._preview(r, change["condition"], scene) if change["condition"] else None,
            "today_before": self._preview(r, before["condition"], scene) if before else None,
        }

    def _shows_scoping_decision(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        system = r.get("system", change["system_id"]) or {}
        return {
            "target": self._target_shown(r, change["applies"]),
            "system": {"id": change["system_id"], "name": system.get("name")},
            "in_scope": change["in_scope"],
            "before": change.get("before"),
            "untrusted_reasoning": change.get("reasoning"),
        }

    def _shows_link_entity(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        system = r.get("system", change["system_id"]) or {}
        entity = r.get("entity", change["entity_id"]) or {}
        was = r.get("entity", change["replaces"]) if change.get("replaces") else None
        return {
            "system": {"id": change["system_id"], "name": system.get("name")},
            "entity": {"id": change["entity_id"], "name": entity.get("name")},
            "replaces": {"id": change["replaces"], "name": (was or {}).get("name")}
            if change.get("replaces")
            else None,
            "untrusted_evidence": change.get("evidence"),
        }

    def _shows_link_third_party(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        system = r.get("system", change["system_id"]) or {}
        entity = r.get("entity", change["entity_id"]) or {}
        return {
            "system": {"id": change["system_id"], "name": system.get("name")},
            "entity": {"id": change["entity_id"], "name": entity.get("name")},
            "end": change["end"],
            "untrusted_service": change.get("service"),
            "replaces": change.get("replaces"),
            "untrusted_evidence": change.get("evidence"),
        }

    @staticmethod
    def _draft_shows(
        r: Reader, doc: dict[str, Any] | None, did: str, draft: dict[str, Any]
    ) -> dict[str, Any]:
        """The statements of a proposed draft, against what is there now."""
        if draft.get("text_withheld"):
            return {"text_withheld": True}
        found = documents.parse(draft.get("markdown") or "")
        old = (doc or {}).get("draft") or {}
        changes = None
        if old.get("markdown"):
            label: str | None = "the current draft"
            was = documents.parse(old["markdown"])
            # Statements not yet numbered are matched by their words.
            changes = documents.compare(
                {s.id: s.text for s in was if s.id}, [s for s in found if s.id]
            )
            before = [s.text for s in was if not s.id]
            after = [s.text for s in found if not s.id]
            changes["added"] += [{"id": None, "text": t} for t in after if t not in before]
            changes["removed"] += [{"id": None, "text": t} for t in before if t not in after]
            changes["unchanged"] += sum(1 for t in after if t in before)
        elif doc and doc.get("version"):
            label = f"version {doc['version']} as published"
            published = r.need("document_version", f"{did}@{doc['version']}")["statements"]
            changes = documents.compare(published, found)
        else:
            label = None
        return {
            "text_withheld": False,
            "statements": [{"id": s.id, "text": s.text} for s in found],
            "against": label,
            "changes": changes,
        }

    def _shows_create_document(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        d = p["change"]["data"]
        parent = r.get("document", d["parent_id"]) if d.get("parent_id") else None
        return {
            "document": {
                "id": p["change"]["id"],
                "title": d["title"],
                "kind": d["kind"],
                "key": d["key"],
                "owner": d["owner"],
                "approver": d["approver"],
                "parent": (parent or {}).get("title") or d.get("parent_id"),
                "audience": _audience(d.get("audience")),
                "review_interval_days": d.get("review_interval_days"),
                "new": True,
            },
            "draft": self._draft_shows(r, None, p["change"]["id"], d["draft"]),
        }

    def _shows_update_draft(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        did = p["change"]["id"]
        doc = r.get("document", did) or {}
        draft = p["change"]["draft"]
        return {
            "document": {
                "id": did,
                "title": doc.get("title") or did,
                "kind": doc.get("kind"),
                "owner": doc.get("owner"),
                "approver": doc.get("approver"),
                "state": doc.get("state"),
                "version": doc.get("version"),
                "new": False,
            },
            "meta": [
                {"name": k.replace("_", " "), "value": _readable(v)}
                for k, v in (draft.get("meta") or {}).items()
                if ((doc.get("draft") or {}).get("meta") or {}).get(k) != v
            ],
            "draft": self._draft_shows(r, doc, did, draft),
        }

    def _shows_control(self, r: Reader, p: dict[str, Any]) -> dict[str, Any]:
        """A change to a common control or a sub-control: the control as it is,
        and each field the change sets, before and after."""
        change = p["change"]
        kind = change["type"]
        if kind == "add_common_control":
            d = change["data"]
            return {
                "control": {"id": change["id"], "missing": False, "new": True, **d},
                "sets": [],
            }
        if kind in ("activate", "reword_common_control"):
            shown = self._control_shown(r, change["id"])
            sets = [
                {"name": k, "before": _readable(shown.get(k)), "after": _readable(v)}
                for k, v in change["set"].items()
                if shown.get(k) != v
            ]
            return {"control": shown, "sets": sets}
        if kind == "add_sub_control":
            d = change["data"]
            return {
                "control": self._control_shown(r, d["common_control_id"]),
                "sub_control": {"id": change["id"], **d},
                "sets": [],
            }
        sub = r.get("sub_control", change["id"]) or {}
        out: dict[str, Any] = {
            "control": self._control_shown(r, sub.get("common_control_id", "")),
            "sub_control": {"id": change["id"], **sub},
            "sets": [],
        }
        if kind == "reword_sub_control":
            out["sets"] = [
                {"name": k, "before": _readable(sub.get(k)), "after": _readable(v)}
                for k, v in change["set"].items()
                if sub.get(k) != v
            ]
        if kind == "split_sub_control":
            out["into"] = [part["data"] for part in change["into"]]
        return out

    def _shows_add_requirements(
        self, r: Reader, p: dict[str, Any], listed: list[dict[str, Any]]
    ) -> dict[str, Any]:
        change = p["change"]
        record = r.get("ingest", change["ingest_id"]) or {}
        meta = record.get("source") or {}
        return {
            "source": " ".join(x for x in (meta.get("name"), meta.get("version")) if x)
            or change["ingest_id"],
            "section": change.get("section"),
            "pages": change["pages"],
            "requirements": [
                {
                    "ref": q["ref"],
                    "title": q.get("title"),
                    "parent_ref": q.get("parent_ref"),
                    "page": q.get("page"),
                    "untrusted_text": q.get("text"),
                }
                for q in change["requirements"]
            ],
        }

    # --- what accepting it would do ------------------------------------------------------

    def _effect(
        self, r: Reader, world: World, base: dict[str, Derived], change: dict[str, Any]
    ) -> dict[str, Any]:
        """Which systems would gain or lose expected controls, or change
        scoping, if the change were accepted now. Some changes cannot be
        laid over the world: `worked_out` is then false, with why."""
        after = self._laid_over(r, world, change)
        if isinstance(after, str):
            return {"worked_out": False, "why": after, "systems": []}
        systems = []
        for sid in sorted(after.systems):
            if after.systems[sid].get("status") == "retired":
                continue
            was = base.get(sid) or Derived({}, [], [])
            now = derive(after, sid)
            gained = [k for k in now.rows if k not in was.rows]
            lost = [k for k in was.rows if k not in now.rows]
            changed = [k for k in now.rows if k in was.rows and was.rows[k] != now.rows[k]]
            old = {target_key(x["applies"]): x["result"] for x in was.scopes}
            scoping_changes = [
                {
                    "title": x["title"],
                    "before": (old.get(target_key(x["applies"])) or "").replace("_", " ") or None,
                    "after": x["result"].replace("_", " "),
                }
                for x in now.scopes
                if old.get(target_key(x["applies"])) != x["result"]
            ]
            if gained or lost or changed or scoping_changes:
                systems.append(
                    {
                        "system_id": sid,
                        "name": after.systems[sid].get("name"),
                        "gained": len(gained),
                        "lost": len(lost),
                        "changed": len(changed),
                        "scoping": scoping_changes,
                    }
                )
        out: dict[str, Any] = {
            "worked_out": True,
            "systems": systems,
            "gained": sum(s["gained"] for s in systems),
            "lost": sum(s["lost"] for s in systems),
            "changed": sum(s["changed"] for s in systems),
            "systems_affected": len(systems),
            "why_none": [],
        }
        if not systems:
            out["why_none"] = self._why_nothing(r, world, change)
        return out

    def _why_nothing(self, r: Reader, world: World, change: dict[str, Any]) -> list[str]:
        """Why a change alters no system, where the reason is plain; empty
        where it is not."""
        why = []
        if not world.systems:
            why.append("Pallas has read no systems from the catalog yet.")
        if change["type"] in ("set_mapping", "remove_mapping"):
            m = change.get("mapping") or r.get("mapping", change["mapping_id"]) or {}
            if m:
                cc = world.controls.get(m["common_control_id"]) or {}
                if not cc.get("active"):
                    why.append(
                        f"{m['common_control_id']} is not active, so nothing is expected "
                        "through it until it is."
                    )
                elif not world.subs.get(m["common_control_id"]):
                    why.append(f"{m['common_control_id']} has no sub-controls yet.")
                frm = m["from"]
                if rid := frm.get("requirement_id"):
                    q = r.get("requirement", rid) or {}
                    source = r.get("source", q.get("source_id", "")) or {}
                    if source.get("state") != "adopted":
                        why.append(
                            f"{source.get('name')} {source.get('version')} is not adopted, so no "
                            "system is expected to meet its requirements."
                        )
                    elif not any(rid == x for x, _ in world.selected.get(source["key"], [])):
                        why.append("The requirement is outside the adopted profile.")
        if change["type"] in ("scoping_rule", "scoping_decision"):
            target = self._target_shown(r, change["applies"])
            if target["kind"] == "source" and not target["adopted"]:
                why.append(
                    f"No version of {target['title']} is adopted, so whether it applies "
                    "changes no expected control until one is."
                )
        if change["type"] == "add_common_control":
            why.append("A new common control starts inactive.")
        elif GROUPS.get(change["type"]) == "control" and change["type"] != "activate":
            sub = r.get("sub_control", change.get("id", "")) or {}
            ccid = (change.get("data") or {}).get("common_control_id") or sub.get(
                "common_control_id"
            )
            if ccid and not (world.controls.get(ccid) or {}).get("active"):
                why.append(f"{ccid} is not active, so nothing is expected through it until it is.")
        return why

    def _laid_over(self, r: Reader, world: World, change: dict[str, Any]) -> World | str:
        """The world with one change laid over it, sharing everything the
        change does not touch; or, where it cannot be, why."""
        kind = change["type"]
        rep = dataclasses.replace
        if kind in ("create_document", "update_draft"):
            return "A draft binds nothing: no expected control changes until a version is approved."
        if kind == "add_requirements":
            return (
                "Requirements read from text join a source that is not adopted yet; "
                "nothing is expected of them until it is."
            )
        if kind in ("set_mapping", "remove_mapping"):
            mid = change["mapping_id"]
            m = change.get("mapping") or r.get("mapping", mid)
            if m is None:
                return "The mapping is no longer there."
            frm = from_id(m)
            kept = [(i, x) for i, x in world.mappings.get(frm, []) if i != mid]
            if kind == "set_mapping":
                kept.append((mid, m))
            return rep(world, mappings={**world.mappings, frm: kept})
        scene = world.scene
        if kind == "link_third_party":
            entity = scene.entities.get(change["entity_id"])
            if entity is None:
                return f"{change['entity_id']} is no longer there."
            systems = [
                x for x in entity.get("systems", []) if x["system_id"] != change["system_id"]
            ]
            if not change["end"]:
                systems.append({k: change[k] for k in ("system_id", "service", "evidence")})
            entities = scene.entities | {change["entity_id"]: entity | {"systems": systems}}
            return rep(world, scene=rep(scene, entities=entities))
        if kind == "scoping_rule":
            rid = change["rule_id"]
            rules = [(i, x) for i, x in scene.rules if i != rid]
            if not change["retire"]:
                rules.append((rid, {k: change[k] for k in ("applies", "condition", "rationale")}))
            key = target_key(change["applies"])
            targets, titles = dict(scene.targets), dict(scene.titles)
            if key not in targets:
                targets[key] = change["applies"]
                titles[key] = self._title(r, change["applies"])
            return rep(world, scene=rep(scene, rules=rules, targets=targets, titles=titles))
        if kind == "scoping_decision":
            key = target_key(change["applies"])
            decisions = dict(scene.decisions)
            if change["in_scope"] is None:
                decisions.pop((change["system_id"], key), None)
            else:
                decisions[(change["system_id"], key)] = {
                    k: change[k] for k in ("system_id", "applies", "in_scope", "reasoning")
                } | {"decided_by": None}
            targets, titles = dict(scene.targets), dict(scene.titles)
            if key not in targets:
                targets[key] = change["applies"]
                titles[key] = self._title(r, change["applies"])
            return rep(world, scene=rep(scene, decisions=decisions, targets=targets, titles=titles))
        if kind == "link_entity":
            links = scene.links | {change["system_id"]: change["entity_id"]}
            return rep(world, scene=rep(scene, links=links))
        if kind == "add_common_control":
            return rep(world, controls=world.controls | {change["id"]: change["data"]})
        if kind in ("activate", "reword_common_control"):
            cc = world.controls.get(change["id"])
            if cc is None:
                return f"{change['id']} is no longer there."
            return rep(world, controls=world.controls | {change["id"]: cc | change["set"]})
        if kind == "add_sub_control":
            ccid = change["data"]["common_control_id"]
            subs = [*world.subs.get(ccid, []), (change["id"], change["data"])]
            return rep(world, subs=world.subs | {ccid: subs})
        if kind in ("reword_sub_control", "retire_sub_control", "split_sub_control"):
            sub = r.get("sub_control", change["id"])
            if sub is None:
                return f"Sub-control {change['id']} is no longer there."
            ccid = sub["common_control_id"]
            subs = [(i, s) for i, s in world.subs.get(ccid, []) if i != change["id"]]
            if kind == "reword_sub_control":
                subs.append((change["id"], sub | change["set"]))
            if kind == "split_sub_control":
                subs += [(part["id"], part["data"]) for part in change["into"]]
            return rep(world, subs=world.subs | {ccid: subs})
        return f"Pallas cannot yet work out what this would do ({describe_change(change)})."
