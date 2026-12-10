"""Expected controls: what each system is expected to meet, and why (DESIGN
5.2, STACK 5.3).

Deriving one system's expected controls is a function of what is read here
and nothing else: the system, its scoping, the adopted source versions and
the requirements their profiles select, the published policies and
standards, the mappings, and the common controls with their sub-controls.
It reads no store and writes nothing. The service gathers a `World`, calls
`derive` for each system, and writes the difference from what it held.

Control results from Nomos are not an input. This module does not import
anything that could read them, and a test holds it to that.

The steps are DESIGN 5.2's:

1. take every source and mandatory document in scope for the system;
2. take their selected requirements and statements;
3. follow the mappings to common controls;
4. take each common control's sub-controls relevant to this kind of system,
   or the named ones where the mapping is narrowed;
5. for each sub-control reached, record every path that reached it.

A path that stops short (the control is not active, or none of its
sub-controls concerns this system) is kept as well, so "why is nothing
expected from this requirement?" has an answer."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .scopingsvc import Scene, scope_of, target_key

# Documents whose statements are mandatory (DESIGN 4.3). A procedure binds
# its own team, and is kept in that team's tool; a guideline binds nobody.
MANDATORY = ("policy", "standard")


@dataclass
class World:
    """Everything derivation reads, for every system, at one moment."""

    scene: Scene
    systems: dict[str, dict[str, Any]]
    # source key -> the adopted version: id, name, version, adopted_from, profile
    adopted: dict[str, dict[str, Any]]
    # source key -> the requirements its profile selects, as (id, ref), in order
    selected: dict[str, list[tuple[str, str]]]
    # document id -> kind, title, version, effective_from, statement ids
    documents: dict[str, dict[str, Any]]
    # requirement or statement id -> its mappings, as (mapping id, mapping)
    mappings: dict[str, list[tuple[str, dict[str, Any]]]]
    controls: dict[str, dict[str, Any]]
    # common control id -> its sub-controls, as (id, sub-control)
    subs: dict[str, list[tuple[str, dict[str, Any]]]]
    # email -> Nomos's identifier for the person, where the catalog has given it
    people: dict[str, str]
    # (system id, sub-control id) -> the exception in force, as the feed gives it
    exceptions: dict[tuple[str, str], dict[str, Any]]

    def copy(self) -> World:
        return copy.deepcopy(self)


@dataclass
class Derived:
    """One system's expected controls, by sub-control id, and the paths that
    stopped before reaching any."""

    rows: dict[str, dict[str, Any]]
    stopped: list[dict[str, Any]]
    scopes: list[dict[str, Any]]


def relevant(sub: dict[str, Any], system: dict[str, Any]) -> bool:
    """Whether a sub-control concerns a system, by the classes of item the
    catalog says the system has. A system whose make-up the catalog does not
    give is taken to have every class: not knowing is never "no"."""
    kinds = sub.get("relevant_kinds")
    classes = {c.get("class") for c in system.get("composition") or []}
    return not kinds or not classes or bool(classes & set(kinds))


def person(world: World, email: str | None) -> dict[str, Any] | None:
    """A person as the feeds give one (FEEDS 1.7)."""
    if not email:
        return None
    return {"email": email, "person": world.people.get(email.lower())}


def _scoping_ref(system_id: str, scope: dict[str, Any]) -> dict[str, Any]:
    if scope["by"] == "decision":
        return {"kind": "decision", "id": f"{system_id}|{target_key(scope['applies'])}"}
    ids = scope["deciding_rules"]
    return {"kind": "rule", "id": ids[0], "ids": ids}


def derive(world: World, system_id: str) -> Derived:
    """The expected controls of one system."""
    system = world.systems[system_id]
    scene = world.scene
    entity = scene.entity(system_id)
    scopes = [
        scope_of(
            system,
            entity,
            applies,
            scene.rules,
            scene.decisions.get((system_id, key)),
            system_id=system_id,
            suppliers=scene.suppliers(system_id),
        )
        | {"title": scene.titles[key]}
        for key, applies in scene.targets.items()
    ]
    if system.get("status") == "retired":
        return Derived({}, [], scopes)

    # Steps 1 and 2: what is in scope, and what of it is selected.
    starts: list[dict[str, Any]] = []
    for scope in scopes:
        if scope["result"] != "in_scope":
            continue
        applies = scope["applies"]
        base = {
            "scoping": _scoping_ref(system_id, scope),
            "provisional": scope["provisional"],
            "provisional_because": scope.get("provisional_because") or [],
        }
        if "source_key" in applies:
            src = world.adopted.get(applies["source_key"])
            if src is None:
                continue  # in scope, but no version of it is adopted
            for rid, ref in world.selected.get(applies["source_key"], []):
                starts.append(
                    base
                    | {
                        "via": "source",
                        "from": rid,
                        "source": {k: src[k] for k in ("id", "name", "version")},
                        "requirement": {"id": rid, "ref": ref},
                        "effective_from": src["adopted_from"],
                    }
                )
        else:
            doc = world.documents.get(applies["document_id"])
            if doc is None or doc["kind"] not in MANDATORY:
                continue
            for sid in doc["statements"]:
                starts.append(
                    base
                    | {
                        "via": "document",
                        "from": sid,
                        "document": {
                            "id": applies["document_id"],
                            "kind": doc["kind"],
                            "version": doc["version"],
                        },
                        "statement": {"id": sid},
                        "effective_from": doc["effective_from"],
                    }
                )

    # Steps 3 to 5: follow each mapping to the sub-controls it reaches.
    rows: dict[str, dict[str, Any]] = {}
    stopped: list[dict[str, Any]] = []
    for start in starts:
        for mid, m in world.mappings.get(start["from"], []):
            if m["relationship"] == "no_relationship":
                continue
            ccid = m["common_control_id"]
            path = {k: v for k, v in start.items() if k != "from"} | {
                "mapping": {"id": mid, "relationship": m["relationship"]},
                "common_control_id": ccid,
            }
            cc = world.controls.get(ccid)
            if cc is None or not cc.get("active"):
                stopped.append(path | {"why": "the common control is not active"})
                continue
            subs = world.subs.get(ccid, [])
            if m.get("sub_control_ids"):
                named = set(m["sub_control_ids"])
                reached = [(sid, s) for sid, s in subs if sid in named]
            else:
                reached = [(sid, s) for sid, s in subs if relevant(s, system)]
            if not reached:
                why = (
                    "the common control has no sub-controls"
                    if not subs
                    else "none of its sub-controls concerns this kind of system"
                )
                stopped.append(path | {"why": why})
                continue
            for sid, sub in reached:
                row = rows.setdefault(
                    sid,
                    {
                        "system_id": system_id,
                        "sub_control": {
                            "id": sid,
                            "statement": sub["statement"],
                            "type": sub["type"],
                            "relevant_kinds": sub.get("relevant_kinds") or None,
                            "owner": person(world, cc.get("owner")),
                        },
                        "common_control": {"id": ccid, "name": cc["name"]},
                        "provenance": [],
                    },
                )
                row["provenance"].append(
                    {k: v for k, v in path.items() if k != "common_control_id"}
                )

    for row in rows.values():
        paths = sorted(row["provenance"], key=_path_key)
        vias = {p["via"] for p in paths}
        row["provenance"] = paths
        row["basis"] = "both" if len(vias) == 2 else "obligation" if "source" in vias else "policy"
        row["effective_from"] = min(p["effective_from"] for p in paths)
        # Provisional only if every path rests on something the catalog inferred.
        row["provisional"] = all(p["provisional"] for p in paths)
        row["provisional_because"] = (
            sorted({a for p in paths for a in p["provisional_because"]})
            if row["provisional"]
            else None
        )
        # An exception marks the control; it never removes it (DESIGN 5.4).
        exc = world.exceptions.get((system_id, row["sub_control"]["id"]))
        row["exception"] = exc and exc | {"granted_by": person(world, exc["granted_by"])}
        row["system_owner"] = person(world, (system.get("owner") or {}).get("email"))
    return Derived(dict(sorted(rows.items())), sorted(stopped, key=_path_key), scopes)


def _path_key(p: dict[str, Any]) -> tuple:
    where = p.get("requirement") or p["statement"]
    return (p["via"], where["id"], p["mapping"]["id"])


def difference(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """Which keys were opened, changed and closed between two sets of rows."""
    return {
        "opened": sorted(k for k in after if k not in before),
        "changed": sorted(k for k in after if k in before and before[k] != after[k]),
        "closed": sorted(k for k in before if k not in after),
    }
