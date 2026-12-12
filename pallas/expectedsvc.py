"""Adopting a source version, and the expected controls derived for each
system (DESIGN 4.1, 5.1, 5.2, 7.3; STACK 5.3).

Adopting a version, or changing the profile selected from it, is human
only: an agent of the governance function drafts it, with what it would do
to every system's expected controls, and a person commits it.

Expected controls are stored, one row per system and sub-control, and kept
in step by re-deriving in the same transaction as any change that could
alter them. Only differences are written, each run as one ledger entry
naming its cause, which is what the feed's change log will serve."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any, cast

from . import oscalexport, scoping
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE
from .controls import describe_change
from .derivation import MANDATORY, World, derive, difference
from .ingest import ref_order
from .jobs import PLATFORM
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .scopingsvc import target_key
from .store import Reader, new_id

# What kind of change a proposal is, for the cause a re-derivation names (FEEDS 2.3).
CAUSES = {
    "set_mapping": "mapping",
    "remove_mapping": "mapping",
    "scoping_rule": "scoping",
    "scoping_decision": "scoping",
    "link_entity": "entity",
    "link_third_party": "entity",
    "add_requirements": "adoption",
}
# Changes that cannot alter an expected control: nothing is re-derived.
INERT = {"create_document", "update_draft"}

WHAT_IF_TYPES = (
    "adopt_source",
    "change_profile",
    "set_attribute",
    "add_mapping",
    "remove_mapping",
    "add_rule",
    "change_rule",
    "add_decision",
    "link_entity",
    "set_entity_fact",
    "add_sub_control",
    "retire_sub_control",
    "grant_exception",
)
NOT_YET = ("publish_document", "retire_document")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def row_key(system_id: str, sub_control_id: str) -> str:
    return f"{system_id}|{sub_control_id}"


def select(reqs: dict[str, dict[str, Any]], profile: dict[str, Any] | None) -> list[str]:
    """The requirements a profile selects from one source version: those it
    includes (all, if it names none), less those it excludes, each with
    everything beneath it. Only controls are selected: a group is a heading."""

    def under(ids: list[str]) -> set[str]:
        out, todo = set(), list(ids)
        while todo:
            rid = todo.pop()
            if rid in reqs and rid not in out:
                out.add(rid)
                todo += reqs[rid]["children"]
        return out

    profile = profile or {}
    chosen = under(profile["include"]) if profile.get("include") else set(reqs)
    chosen -= under(profile.get("exclude") or [])
    keep = [
        rid for rid in chosen if reqs[rid]["level"] == "control" and not reqs[rid].get("withdrawn")
    ]
    return sorted(keep, key=lambda rid: ref_order(reqs[rid]["ref"]))


def resolve_profile(
    reqs: dict[str, dict[str, Any]], profile: dict[str, Any] | str | None
) -> dict[str, Any] | None:
    """A profile as given (references as the publisher writes them) as held
    (requirement identifiers). None selects the whole source."""
    if profile in (None, "all", {}):
        return None
    if not isinstance(profile, dict) or set(profile) - {"include", "exclude"}:
        raise PallasError(
            "invalid_input", 'a profile is "all" or {"include": [...], "exclude": [...]}', "profile"
        )
    index: dict[str, str] = {}
    for rid, q in reqs.items():
        for name in (rid, q.get("oscal_id"), q.get("ref"), *(q.get("alt_refs") or [])):
            if name:
                index.setdefault(str(name).lower(), rid)
    out: dict[str, Any] = {}
    for part in ("include", "exclude"):
        refs = profile.get(part) or []
        if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
            raise PallasError("invalid_input", "a list of references", f"profile.{part}")
        unknown = [x for x in refs if x.lower() not in index]
        if unknown:
            raise PallasError(
                "invalid_input", f"not in this source: {', '.join(unknown)}", f"profile.{part}"
            )
        out[part] = sorted({index[x.lower()] for x in refs})
    if not out["include"] and not out["exclude"]:
        return None
    return out


def _effective(value: str | None, today: date) -> str:
    if value is None:
        return today.isoformat()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise PallasError("invalid_input", "a date, YYYY-MM-DD", "effective_from") from None


class ExpectedMixin(Mixin):
    """The part of the service that adopts sources and derives what each
    system is expected to meet."""

    # --- what derivation reads -------------------------------------------------------

    def _world(self, r: Reader, as_of: datetime | None = None) -> World:
        sources = r.list("source", as_of=as_of)
        adopted, selected = {}, {}
        for sid, s in sources:
            if s.get("state") != "adopted":
                continue
            reqs = dict(r.list("requirement", where={"source_id": sid}, as_of=as_of))
            adopted[s["key"]] = {
                "id": sid,
                "name": s["name"],
                "version": s["version"],
                "adopted_from": s.get("adopted_from") or "",
                "profile": s.get("profile"),
            }
            selected[s["key"]] = [(rid, reqs[rid]["ref"]) for rid in select(reqs, s.get("profile"))]
        documents = {}
        for did, doc in r.list("document", where={"state": "published"}, as_of=as_of):
            if doc["kind"] not in MANDATORY:
                continue
            v = r.get("document_version", f"{did}@{doc['version']}", as_of=as_of)
            if v is None:
                continue
            documents[did] = {
                "kind": doc["kind"],
                "title": doc["title"],
                "version": doc["version"],
                "effective_from": v["effective_from"],
                "statements": sorted(v["statements"]),
            }
        mappings: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for mid, m in r.list("mapping", as_of=as_of):
            f = m["from"]
            mappings.setdefault(f.get("requirement_id") or f["statement_id"], []).append((mid, m))
        subs: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for scid, s in r.list("sub_control", as_of=as_of):
            subs.setdefault(s["common_control_id"], []).append((scid, s))
        systems = dict(r.list("system", as_of=as_of))
        people = {
            o["email"].lower(): o["person"]
            for s in systems.values()
            if (o := s.get("owner") or {}).get("email") and o.get("person")
        }
        return World(
            scene=self._scene(r, as_of),
            systems=systems,
            people=people,
            exceptions=self._granted(r, as_of),
            adopted=adopted,
            selected=selected,
            documents=documents,
            mappings=mappings,
            controls=dict(r.list("common_control", as_of=as_of)),
            subs=subs,
        )

    @staticmethod
    def _held(
        r: Reader, system_ids: list[str] | None = None, as_of: datetime | None = None
    ) -> dict[str, dict[str, Any]]:
        if system_ids is not None and len(system_ids) == 1:
            rows = r.list("expected_control", where={"system_id": system_ids[0]}, as_of=as_of)
        else:
            rows = r.list("expected_control", as_of=as_of)
            if system_ids is not None:
                rows = [(k, v) for k, v in rows if v["system_id"] in system_ids]
        return dict(rows)

    @staticmethod
    def _rows(world: World, system_ids: list[str]) -> dict[str, dict[str, Any]]:
        out = {}
        for sid in system_ids:
            for scid, row in derive(world, sid).rows.items():
                out[row_key(sid, scid)] = row
        return out

    # --- keeping the stored rows in step ---------------------------------------------

    def _rederive(
        self,
        tx,
        cause: dict[str, str],
        system_ids: list[str] | None = None,
        lapse: bool = True,
    ) -> dict[str, Any]:
        """Derive again and write what differs, as one ledger entry naming
        the cause. Called inside the transaction of the change that caused
        it, so the rows are never out of step with what they rest on.
        Exceptions past their end lapse first, as a cause of their own."""
        if lapse and (lapsed := self._lapse(tx)):
            detail = f"{len(lapsed)} exceptions lapsed"
            self._rederive(tx, {"kind": "exception", "detail": detail}, lapse=False)
        if system_ids is None and not tx.list("system"):
            return {"opened": [], "changed": [], "closed": []}
        world = self._world(tx)
        ids = sorted(world.systems) if system_ids is None else sorted(system_ids)
        ids = [i for i in ids if i in world.systems]
        before = self._held(tx, ids)
        after = self._rows(world, ids)
        diff = difference(before, after)
        ops = [Op(op="put", kind="expected_control", id=k, data=after[k]) for k in diff["opened"]]
        ops += [Op(op="put", kind="expected_control", id=k, data=after[k]) for k in diff["changed"]]
        ops += [Op(op="end", kind="expected_control", id=k) for k in diff["closed"]]
        if ops:
            tx.append(
                "expected_controls_derived",
                PLATFORM,
                cause["detail"],
                payload={"cause": cause, **diff},
                ops=ops,
            )
        return diff

    def _rederive_after(self, tx, change: dict[str, Any]) -> None:
        """Re-derive after an accepted or applied change, unless it is one
        that cannot alter an expected control."""
        if change["type"] in INERT:
            return
        kind = CAUSES.get(change["type"], "control")
        self._rederive(tx, {"kind": kind, "detail": describe_change(change)})

    def rederive(self, principal: Principal) -> dict[str, Any]:
        """Derive every system's expected controls again and write what
        differs. Anything written is a correction: the rows should already
        have been right."""
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            diff = self._rederive(
                tx, {"kind": "correction", "detail": "Derived again from the inputs as held"}
            )
        return {k: len(v) for k, v in diff.items()} | {"keys": diff}

    # --- reading -----------------------------------------------------------------------

    @staticmethod
    def _describe_row(row: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in row.items() if k not in ("system_id", "provenance")} | {
            "paths": len(row["provenance"])
        }

    def list_expected_controls(
        self,
        system_id: str,
        *,
        common_control_id: str | None = None,
        basis: str | None = None,
        result: Sequence[str] | None = None,
        as_of: datetime | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """The sub-controls one system is expected to meet, as held on a
        date, with the common control each belongs to, on what basis, and
        the latest result read from Nomos. Given the caller, an exception's
        reasons are shown only to those with a part in it."""
        from .resultsvc import RESULTS

        if result and (unknown := set(result) - RESULTS):
            raise PallasError("invalid_input", f"no result {sorted(unknown)[0]}", "result")
        with self.store.reader() as r:
            self._system(r, system_id, as_of)
            rows = self._held(r, [system_id], as_of)
            results = self._results(r, [system_id], as_of)
            out = []
            for key, row in sorted(rows.items()):
                if common_control_id and row["common_control"]["id"] != common_control_id:
                    continue
                if basis and row["basis"] != basis:
                    continue
                item = self._describe_row(self._redact(r, principal, row))
                item["result"] = self._result_of(results.get(key), row)
                if result and item["result"]["value"] not in result:
                    continue
                out.append(item)
        return {
            "system_id": system_id,
            "count": len(out),
            "by_basis": dict(Counter(x["basis"] for x in out)),
            "by_result": dict(Counter(x["result"]["value"] for x in out)),
            "excepted": sum(1 for x in out if x["exception"]),
            **self._freshness(),
            # What is expected is scoped from the catalog's attributes.
            **self.catalog_freshness(),
            "expected_controls": out,
        }

    def _expected_summary(self, r: Reader, system_id: str, as_of=None) -> dict[str, Any]:
        rows = self._held(r, [system_id], as_of).values()
        return {
            "count": len(rows),
            "by_basis": dict(Counter(x["basis"] for x in rows)),
            "provisional": sum(1 for x in rows if x["provisional"]),
            "excepted": sum(1 for x in rows if x["exception"]),
            "results": self._results_summary(r, system_id, as_of)["counts"],
        }

    def _path_words(self, r: Reader, world: World, path: dict[str, Any], as_of=None):
        """A path with the names and words a person reads it by."""
        out = dict(path)
        if path["via"] == "source":
            q = r.get("requirement", path["requirement"]["id"], as_of=as_of) or {}
            out["requirement"] = path["requirement"] | {"title": q.get("title")}
        else:
            stm = r.get("statement", path["statement"]["id"], as_of=as_of)
            doc = world.documents.get(path["document"]["id"]) or {}
            out["document"] = path["document"] | {"title": doc.get("title")}
            out["statement"] = path["statement"] | {"text": (stm or {}).get("text")}
        sc = path["scoping"]
        if sc["kind"] == "rule":
            rules = dict(world.scene.rules)
            out["scoping"] = sc | {
                "in_words": [
                    scoping.words(rules[i]["condition"]) for i in sc.get("ids", []) if i in rules
                ]
            }
        else:
            sid, _, key = sc["id"].partition("|")
            d = next((d for (s, k), d in world.scene.decisions.items() if (s, k) == (sid, key)), {})
            out["scoping"] = sc | {"reasoning": d.get("reasoning")}
        return out

    def explain_expected_control(
        self,
        system_id: str,
        sub_control_id: str,
        as_of: datetime | None = None,
        principal: Principal | None = None,
    ) -> dict[str, Any]:
        """Why one sub-control is expected of one system: every path, from the
        scoping through the requirement or statement and the mapping. If it
        is not expected, why not: which paths reach its common control and
        stop short, or that none does."""
        with self.store.reader() as r:
            self._system(r, system_id, as_of)
            sub = r.get("sub_control", sub_control_id, as_of=as_of)
            if sub is None:
                raise PallasError("not_found", f"no sub-control {sub_control_id}")
            world = self._world(r, as_of)
            row = r.get("expected_control", row_key(system_id, sub_control_id), as_of=as_of)
            if row is not None:
                current = [
                    v
                    for v in r.history("expected_control", row_key(system_id, sub_control_id))
                    if v.recorded_to is None
                ]
                return {
                    "system_id": system_id,
                    "expected": True,
                    **self._describe_row(self._redact(r, principal, row)),
                    "provenance": [self._path_words(r, world, p, as_of) for p in row["provenance"]],
                    # The ledger position at which this row last changed (FEEDS 2.1).
                    "since_cursor": str(max(v.seq for v in current)) if current else None,
                }
            derived = derive(world, system_id) if system_id in world.systems else None
            stopped = [
                self._path_words(r, world, p, as_of)
                for p in (derived.stopped if derived else [])
                if p["common_control_id"] == sub["common_control_id"]
            ]
            narrowed = sum(
                1
                for _, ms in world.mappings.items()
                for _, m in ms
                if m["common_control_id"] == sub["common_control_id"] and m.get("sub_control_ids")
            )
            if stopped:
                why = "paths reach its common control and stop: " + "; ".join(
                    sorted({p["why"] for p in stopped})
                )
            elif derived and any(
                row["common_control"]["id"] == sub["common_control_id"]
                for row in derived.rows.values()
            ):
                why = (
                    "its common control is reached, but this sub-control does not concern "
                    "this kind of system"
                    + (", or the mappings name other sub-controls" if narrowed else "")
                )
            else:
                why = "nothing in scope for this system maps to its common control"
            return {
                "system_id": system_id,
                "sub_control_id": sub_control_id,
                "expected": False,
                "why_not": why,
                "stopped_paths": stopped,
            }

    # --- what-if -------------------------------------------------------------------------

    def _overlay(self, r: Reader, world: World, change: dict[str, Any], n: int) -> None:
        """Lay one hypothetical change over a world."""
        kind = change.get("type")
        where = f"changes[{n}]"
        scene = world.scene

        def target(c: dict[str, Any]) -> dict[str, str]:
            applies = self._applies(r, c.get("source_id"), c.get("document_id"))
            key = target_key(applies)
            scene.targets.setdefault(key, applies)
            scene.titles.setdefault(key, self._title(r, applies))
            return applies

        if kind in NOT_YET:
            raise PallasError("invalid_input", f"{kind} is not built into the what-if yet", where)
        if kind in ("adopt_source", "change_profile"):
            source = r.get("source", change.get("source_id", ""))
            if source is None:
                raise PallasError("not_found", f"no source {change.get('source_id')}")
            if kind == "change_profile" and source.get("state") != "adopted":
                raise PallasError("invalid_input", "that version is not adopted", where)
            reqs = dict(r.list("requirement", where={"source_id": change["source_id"]}))
            profile = resolve_profile(reqs, change.get("profile"))
            world.adopted[source["key"]] = {
                "id": change["source_id"],
                "name": source["name"],
                "version": source["version"],
                "adopted_from": _effective(change.get("effective_from"), r.today()),
                "profile": profile,
            }
            world.selected[source["key"]] = [
                (rid, reqs[rid]["ref"]) for rid in select(reqs, profile)
            ]
            key = f"source:{source['key']}"
            scene.targets.setdefault(key, {"source_key": source["key"]})
            scene.titles.setdefault(key, source["name"])
            scene.targets = dict(sorted(scene.targets.items()))
        elif kind == "set_attribute":
            system = world.systems.get(change.get("system_id", ""))
            name = change.get("attr", "")
            if system is None:
                raise PallasError("not_found", f"no system {change.get('system_id')}")
            if name not in scoping.SYSTEM_ATTRIBUTES or name == "retired":
                raise PallasError(
                    "invalid_input", "an attribute the catalog gives", f"{where}.attr"
                )
            attrs = system.setdefault("attributes", {})
            held = (attrs.get(name) or {}).get("value")
            if "value" in change:
                value = change["value"]
            elif "add" in change or "remove" in change:
                value = set(held or [])
                value |= {change["add"]} if "add" in change else set()
                value -= {change["remove"]} if "remove" in change else set()
                value = sorted(value)
            else:
                raise PallasError("invalid_input", "give value, add or remove", where)
            attrs[name] = {"value": value, "basis": "asserted"}
        elif kind == "add_mapping":
            frm = change.get("requirement_id") or change.get("statement_id")
            if not frm or change.get("common_control_id") not in world.controls:
                raise PallasError(
                    "invalid_input", "a requirement or statement, and a common control", where
                )
            world.mappings.setdefault(frm, []).append(
                (
                    f"hypothetical_{n}",
                    {
                        "common_control_id": change["common_control_id"],
                        "relationship": change.get("relationship", "equal_to"),
                        "sub_control_ids": change.get("sub_control_ids") or [],
                    },
                )
            )
        elif kind == "remove_mapping":
            mid = change.get("mapping_id")
            found = False
            for frm, ms in world.mappings.items():
                kept = [(i, m) for i, m in ms if i != mid]
                found = found or len(kept) != len(ms)
                world.mappings[frm] = kept
            if not found:
                raise PallasError("not_found", f"no mapping {mid}")
        elif kind in ("add_rule", "change_rule"):
            scoping.validate(change.get("condition"))
            if kind == "add_rule":
                rule = {"applies": target(change), "condition": change["condition"]}
                scene.rules.append((f"hypothetical_{n}", rule))
            else:
                rules = dict(scene.rules)
                if change.get("rule_id") not in rules:
                    raise PallasError("not_found", f"no scoping rule {change.get('rule_id')}")
                scene.rules = [
                    (i, x | {"condition": change["condition"]} if i == change["rule_id"] else x)
                    for i, x in scene.rules
                ]
        elif kind == "add_decision":
            if change.get("system_id") not in world.systems:
                raise PallasError("not_found", f"no system {change.get('system_id')}")
            applies = target(change)
            scene.decisions[(change["system_id"], target_key(applies))] = {
                "applies": applies,
                "system_id": change["system_id"],
                "in_scope": bool(change.get("in_scope")),
                "reasoning": "hypothetical",
                "decided_by": None,
            }
        elif kind == "link_entity":
            if change.get("entity_id") not in scene.entities:
                raise PallasError("not_found", f"no legal entity {change.get('entity_id')}")
            scene.links[change["system_id"]] = change["entity_id"]
        elif kind == "set_entity_fact":
            entity = scene.entities.get(change.get("entity_id", ""))
            if entity is None:
                raise PallasError("not_found", f"no legal entity {change.get('entity_id')}")
            entity.setdefault("facts", {})[change["fact"]] = {"value": change.get("value")}
        elif kind == "add_sub_control":
            ccid = change.get("common_control_id")
            if ccid not in world.controls:
                raise PallasError("not_found", f"no common control {ccid}")
            world.subs.setdefault(ccid, []).append(
                (
                    f"hypothetical_{n}",
                    {
                        "common_control_id": ccid,
                        "statement": change.get("statement", "(hypothetical)"),
                        "type": change.get("control_type", "preventive"),
                        "relevant_kinds": change.get("relevant_kinds"),
                    },
                )
            )
        elif kind == "grant_exception":
            excepted = cast(
                tuple[str, str], (change.get("system_id"), change.get("sub_control_id"))
            )
            if excepted[0] not in world.systems:
                raise PallasError("not_found", f"no system {excepted[0]}")
            end = _effective(change.get("until"), r.today())
            world.exceptions[excepted] = {
                "id": f"hypothetical_{n}",
                "until": end,
                "instead": change.get("instead", "(hypothetical)"),
                "granted_by": None,
                "granted_on": r.today().isoformat(),
            }
        elif kind == "retire_sub_control":
            sid = change.get("sub_control_id")
            for ccid, subs in world.subs.items():
                world.subs[ccid] = [(i, s) for i, s in subs if i != sid]
        else:
            raise PallasError(
                "invalid_input", f"one of {', '.join(WHAT_IF_TYPES)}", f"{where}.type"
            )

    @staticmethod
    def _compare(before: World, after: World, systems: list[str] | None) -> dict[str, Any]:
        """Which systems gain and lose which expected controls, and whose
        scoping changes, between two worlds."""
        ids = sorted(set(before.systems) | set(after.systems))
        if systems is not None:
            ids = [i for i in ids if i in systems]
        out: list[dict[str, Any]] = []
        by_source: Counter = Counter()
        by_control: Counter = Counter()
        for sid in ids:
            if sid not in after.systems:
                continue
            was = derive(before, sid) if sid in before.systems else None
            now = derive(after, sid)
            old_rows = was.rows if was else {}
            gained = [
                {
                    "sub_control_id": k,
                    "common_control_id": v["common_control"]["id"],
                    "provenance": v["provenance"],
                }
                for k, v in now.rows.items()
                if k not in old_rows
            ]
            lost = [
                {
                    "sub_control_id": k,
                    "common_control_id": v["common_control"]["id"],
                    "provenance": v["provenance"],
                }
                for k, v in old_rows.items()
                if k not in now.rows
            ]
            changed = [k for k, v in now.rows.items() if k in old_rows and old_rows[k] != v]
            old_scopes = {target_key(x["applies"]): x for x in (was.scopes if was else [])}
            scoping_changes = [
                {
                    "title": x["title"],
                    "applies": x["applies"],
                    "before": old_scopes[k]["result"] if k in old_scopes else None,
                    "after": x["result"],
                }
                for x in now.scopes
                if (k := target_key(x["applies"])) not in old_scopes
                or old_scopes[k]["result"] != x["result"]
            ]
            if not (gained or lost or changed or scoping_changes):
                continue
            for sign, rows in ((1, gained), (-1, lost)):
                for row in rows:
                    by_control[row["common_control_id"]] += sign
                    names = {
                        f"{p['source']['name']} {p['source']['version']}"
                        if p["via"] == "source"
                        else p["document"]["id"]
                        for p in row["provenance"]
                    }
                    for name in names:
                        by_source[name] += sign
            out.append(
                {
                    "system_id": sid,
                    "name": after.systems[sid].get("name"),
                    "gained": gained,
                    "lost": lost,
                    "changed": changed,
                    "scoping": scoping_changes,
                    "became_unknown": [
                        s["title"] for s in scoping_changes if s["after"] == "unknown"
                    ],
                }
            )
        return {
            "systems": out,
            "totals": {
                "systems_affected": len(out),
                "gained": sum(len(s["gained"]) for s in out),
                "lost": sum(len(s["lost"]) for s in out),
                "net_by_source": dict(sorted(by_source.items())),
                "net_by_common_control": {k: v for k, v in sorted(by_control.items()) if v},
            },
        }

    def what_if(
        self, changes: list[dict[str, Any]], systems: list[str] | None = None
    ) -> dict[str, Any]:
        """What would change in every system's expected controls, and in its
        scoping, if the changes were made. Nothing is written."""
        if not isinstance(changes, list) or not changes:
            raise PallasError("invalid_input", "a list of changes", "changes")
        with self.store.reader() as r:
            before = self._world(r)
            after = before.copy()
            for n, change in enumerate(changes):
                self._overlay(r, after, change, n)
            result = self._compare(before, after, systems)
        return {"hypothetical": True, "changes": changes, **result}

    # --- adopting a source version: drafted, then committed by a person -----------------

    @staticmethod
    def _adoption_basis(r: Reader, key: str) -> str:
        """What a drafted adoption rests on: every version of the source and
        whether, and how, it is adopted."""
        return _digest(
            sorted(
                (sid, s.get("state"), s.get("profile"), s.get("adopted_from"))
                for sid, s in r.list("source")
                if s["key"] == key
            )
        )

    def draft_source_adoption(
        self,
        principal: Principal,
        source_id: str,
        *,
        profile: dict[str, Any] | str | None = None,
        effective_from: str | None = None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare the adoption of a source version, or a change to the
        profile selected from the version adopted, for a person in the
        governance function to commit. Shows what it would do to every
        system's expected controls. Nothing changes until it is committed."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            source = tx.get("source", source_id)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            reqs = dict(tx.list("requirement", where={"source_id": source_id}))
            held = resolve_profile(reqs, profile)
            start = _effective(effective_from, tx.today())
            same = [
                (i, s)
                for i, s in tx.list("source")
                if s["key"] == source["key"] and s.get("state") == "adopted"
            ]
            replaces = same[0][0] if same and same[0][0] != source_id else None
            if same and same[0][0] == source_id and source.get("profile") == held:
                raise PallasError("conflict", f"{source_id} is already adopted with that profile")
            change = {
                "type": "change_profile" if same and not replaces else "adopt_source",
                "source_id": source_id,
                "profile": held,
                "effective_from": start,
            }
            world = self._world(tx)
            after = world.copy()
            self._overlay(tx, after, change | {"profile": profile}, 0)
            effect = self._compare(world, after, None)
            selected = select(reqs, held)
            refs = {rid: q["ref"] for rid, q in reqs.items()}
            aid = new_id("adp")
            draft = {
                "source_id": source_id,
                "key": source["key"],
                "state": "pending",
                "for": DECIDED_BY_GOVERNANCE,
                "drafted_by": principal.id,
                "basis": self._adoption_basis(tx, source["key"]),
                "change": change,
                "rationale": rationale,
                "shows": {
                    "source": f"{source['name']} {source['version']}",
                    "replaces": replaces,
                    "profile": None
                    if held is None
                    else {k: [refs[i] for i in v] for k, v in held.items()},
                    "requirements_selected": len(selected),
                    "requirements_in_source": sum(
                        1 for q in reqs.values() if q["level"] == "control"
                    ),
                    "effective_from": start,
                    "systems_in_scope": sum(
                        1
                        for sid in world.systems
                        for x in derive(after, sid).scopes
                        if x["applies"] == {"source_key": source["key"]}
                        and x["result"] == "in_scope"
                    ),
                    "effect": effect["totals"],
                    "systems": [
                        {
                            "system_id": s["system_id"],
                            "name": s["name"],
                            "gained": len(s["gained"]),
                            "lost": len(s["lost"]),
                        }
                        for s in effect["systems"]
                    ],
                },
            }
            result = {
                "adoption_id": aid,
                "commit": f"pallas commit-adoption {aid} --as <a person in governance>",
                "link": approval_link("adoption", aid),
                **draft,
            }
            entry = tx.append(
                "source_adoption_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="source_adoption", id=aid, data=draft)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def list_source_adoptions(self, principal: Principal) -> list[dict[str, Any]]:
        """Drafted adoptions waiting for a person in the governance function."""
        with self.store.reader() as r:
            if GOVERNANCE not in self._roles(r, principal.id):
                return []
            return [
                {"id": aid, **a, "stale": a["basis"] != self._adoption_basis(r, a["key"])}
                for aid, a in r.list("source_adoption", where={"state": "pending"})
            ]

    def _pending_adoption(self, tx, principal: Principal, adoption_id: str) -> dict[str, Any]:
        self._human(principal)
        self._require(tx, principal, GOVERNANCE)
        a = tx.get("source_adoption", adoption_id)
        if a is None:
            raise PallasError("not_found", f"no adoption {adoption_id}")
        if a["state"] != "pending":
            raise PallasError("conflict", f"already {a['state']}")
        return a

    def commit_source_adoption(self, principal: Principal, adoption_id: str) -> dict[str, Any]:
        """A person in the governance function adopts the version, or changes
        its profile, as drafted. The version it replaces is superseded, and
        every system's expected controls are derived again. Human-only."""
        with self.store.transaction() as tx:
            a = self._pending_adoption(tx, principal, adoption_id)
            if a["basis"] != self._adoption_basis(tx, a["key"]):
                raise PallasError(
                    "stale_draft", "the source's adoption changed since this was drafted"
                )
            change, sid = a["change"], a["source_id"]
            source = tx.need("source", sid)
            ops = []
            for other, s in tx.list("source"):
                if s["key"] == a["key"] and other != sid and s.get("state") == "adopted":
                    ops.append(
                        Op(
                            op="put",
                            kind="source",
                            id=other,
                            data=s | {"state": "superseded", "superseded_by": sid},
                        )
                    )
            ops.append(
                Op(
                    op="put",
                    kind="source",
                    id=sid,
                    data=source
                    | {
                        "state": "adopted",
                        "profile": change["profile"],
                        "adopted_from": change["effective_from"],
                        "adopted_by": principal.id,
                        "adoption_id": adoption_id,
                    },
                )
            )
            result = {"adoption_id": adoption_id, "source_id": sid, "state": "committed"}
            ops.append(Op(op="put", kind="source_adoption", id=adoption_id, data=a | result))
            entry = tx.append(
                "source_adopted",
                principal,
                a["rationale"],
                payload={"result": result},
                ops=ops,
            )
            verb = "Adopted" if change["type"] == "adopt_source" else "Changed the profile of"
            diff = self._rederive(
                tx, {"kind": "adoption", "detail": f"{verb} {a['shows']['source']}"}
            )
        return result | {
            "expected_controls": {k: len(v) for k, v in diff.items()},
            "ledger_ref": [entry.id],
        }

    def decline_source_adoption(self, principal: Principal, adoption_id: str) -> dict[str, Any]:
        """A person in the governance function declines a drafted adoption."""
        with self.store.transaction() as tx:
            a = self._pending_adoption(tx, principal, adoption_id)
            result = {"adoption_id": adoption_id, "state": "declined"}
            entry = tx.append(
                "source_adoption_declined",
                principal,
                f"Declined {adoption_id}",
                payload={"result": result},
                ops=[Op(op="put", kind="source_adoption", id=adoption_id, data=a | result)],
            )
        return result | {"ledger_ref": [entry.id]}


FEED = "expected-controls"
FEED_SCHEMA = 1
DERIVED = "expected_controls_derived"
MAX_LINES = 10_000


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


class ExpectedFeedMixin(Mixin):
    """The expected-controls feed (FEEDS 2): a snapshot at a cursor, and the
    changes after one. The records are the stored rows as they are; the
    change log is the ledger entries that wrote them."""

    def expected_controls_snapshot(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Every current record, consistent with the cursor in the header and
        end lines: the changes after that cursor bring it up to date."""
        if known_at is None:
            self.lapse_exceptions()  # no reader is told of an exception past its end
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            cursor = str(r.position(known_at))
            rows = r.versions("expected_control", as_of=as_of, known_at=known_at)
        lines: list[dict[str, Any]] = [
            {
                "type": "header",
                "feed": FEED,
                "schema": FEED_SCHEMA,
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

    def expected_controls_oscal(
        self,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        *,
        check_all: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """The snapshot as OSCAL (FEEDS 2.5): a catalog of the common controls
        and a profile per system, by their paths in the bundle."""
        if known_at is None:
            self.lapse_exceptions()
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            seq = r.position(known_at)
            cursor, written = str(seq), r.recorded_at(seq) or now
            rows = r.versions("expected_control", as_of=as_of, known_at=known_at)
            controls = dict(r.list("common_control", as_of=as_of, known_at=known_at))
            subs: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            for sid, s in r.list("sub_control", as_of=as_of, known_at=known_at):
                subs.setdefault(s["common_control_id"], []).append((sid, s))
            systems = dict(r.list("system", as_of=as_of, known_at=known_at))
        return oscalexport.export(
            controls,
            subs,
            systems,
            [v.data | {"since_cursor": str(v.seq)} for v in rows],
            cursor=cursor,
            as_of=(as_of or now).date().isoformat(),
            # When the state it shows was written, so that the same snapshot
            # always gives the same documents.
            modified=_stamp(written),
            check_all=check_all,
        )

    def expected_controls_changes(self, after: str, limit: int = MAX_LINES) -> list[dict[str, Any]]:
        """The changes after a cursor, oldest first. A ledger entry is never
        split across responses, so a response may run past `limit` to finish
        one; `more` says whether to ask again from the end line's cursor."""
        try:
            start = int(after)
        except (TypeError, ValueError):
            raise PallasError("invalid_input", "a cursor this feed gave", "after") from None
        if start < 0:
            raise PallasError("invalid_input", "a cursor this feed gave", "after")
        if not 1 <= limit <= MAX_LINES:
            raise PallasError("invalid_input", f"between 1 and {MAX_LINES}", "limit")
        self.lapse_exceptions()
        with self.store.reader(consistent=True) as r:
            entries = r.entries_of([DERIVED], start, limit + 1)
        body: list[dict[str, Any]] = []
        last, more = start, False
        for e in entries:
            if body and len(body) + len(e.ops) > limit:
                more = True
                break
            opened = set(e.payload.get("opened", []))
            for op in e.ops:
                line = {
                    "type": "change",
                    "cursor": str(e.seq),
                    "recorded_at": _stamp(e.recorded_at),
                    "cause": e.payload["cause"],
                }
                if op.op == "put":
                    kind = "opened" if op.id in opened else "changed"
                    line |= {"op": kind, "record": (op.data or {}) | {"since_cursor": str(e.seq)}}
                else:
                    system_id, _, sub_control_id = op.id.partition("|")
                    line |= {
                        "op": "closed",
                        "key": {"system_id": system_id, "sub_control_id": sub_control_id},
                        "effective_to": e.recorded_at.date().isoformat(),
                    }
                body.append(line)
            last = e.seq
        header = {
            "type": "header",
            "feed": FEED,
            "schema": FEED_SCHEMA,
            "kind": "changes",
            "after": str(start),
            "generated_at": _stamp(self.store.clock()),
        }
        end = {"type": "end", "cursor": str(last), "count": len(body), "more": more}
        return [header, *body, end]
