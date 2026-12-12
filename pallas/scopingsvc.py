"""Systems read from the catalog, and whether each source or document
applies to each of them (DESIGN 4.4, 5.1; STACK 5).

The catalog is Nomos's, read through its `catalog` feed. Pallas keeps what
it read as a copy of someone else's record and never edits it: a wrong
attribute is corrected in Nomos.

A source or document applies to a system by a rule or by a decision. Both
are norms: an agent or a person proposes, the governance function decides.
Results are worked out when they are asked for, from the inputs as of the
date asked about, so they cannot fall out of step with what they rest on."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import scoping
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE
from .jobs import PLATFORM, _digest
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .scoping import RESULT
from .store import Reader, new_id

CATALOG_FEED = "nomos:catalog"  # the id under which the last cursor read is kept
FEED_VERSION = 1


def target_key(applies: dict[str, str]) -> str:
    if "source_key" in applies:
        return f"source:{applies['source_key']}"
    return f"document:{applies['document_id']}"


@dataclass
class Scene:
    """What scoping reads, as of one moment."""

    rules: list[tuple[str, dict[str, Any]]]
    targets: dict[str, dict[str, str]]
    titles: dict[str, str]
    decisions: dict[tuple[str, str], dict[str, Any]]
    links: dict[str, str]
    entities: dict[str, dict[str, Any]]

    def entity(self, system_id: str) -> dict[str, Any] | None:
        """The decided entity with its facts, or None. A proposed link is not read."""
        eid = self.links.get(system_id)
        entity = self.entities.get(eid) if eid else None
        return entity and {"id": eid, **entity}

    def suppliers(self, system_id: str) -> list[dict[str, Any]]:
        """The third parties the system is decided to depend on, with their
        facts, in a stable order. An ended relationship is not read."""
        return suppliers_of(self.entities, system_id)


def suppliers_of(entities: dict[str, dict[str, Any]], system_id: str) -> list[dict[str, Any]]:
    return [
        {"id": eid, **e}
        for eid, e in sorted(entities.items())
        if e.get("kind") == "third_party"
        and not e.get("ended")
        and any(x["system_id"] == system_id for x in e.get("systems", []))
    ]


def scope_of(
    system: dict[str, Any],
    entity: dict[str, Any] | None,
    applies: dict[str, str],
    rules: list[tuple[str, dict[str, Any]]],
    decision: dict[str, Any] | None,
    *,
    system_id: str,
    suppliers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Whether one source or document applies to one system, and why."""
    key = target_key(applies)
    mine = [(rid, x) for rid, x in rules if target_key(x["applies"]) == key]
    out: dict[str, Any] = {"applies": applies}
    if decision is not None:
        return out | {
            "result": RESULT[decision["in_scope"]],
            "by": "decision",
            "decision": {
                "reasoning": decision["reasoning"],
                "decided_by": decision["decided_by"],
            },
            "provisional": False,
            "unscoped": False,
        }
    verdicts = [
        (rid, scoping.evaluate(x["condition"], system, entity, suppliers)) for rid, x in mine
    ]
    value, deciding = scoping.combine(verdicts)
    rules_out = [
        {
            "rule_id": rid,
            "condition": scoping.words(x["condition"]),
            "result": RESULT[v.value],
            "read": [rd.as_dict() for rd in v.reads],
        }
        for (rid, x), (_, v) in zip(mine, verdicts, strict=True)
    ]
    resting = [v for rid, v in verdicts if rid in deciding]
    missing = sorted({a for v in resting for a in v.missing})
    if not mine:
        why = "no rule or decision covers it"
    elif value is None and SUPPLIERS in missing:
        why = "no supplier is recorded for it, so whether one meets the rule is unknown"
        if rest := [m for m in missing if m != SUPPLIERS]:
            why += "; nor does the catalog or the entity say " + ", ".join(rest)
    elif value is None:
        why = "the catalog or the entity does not say " + ", ".join(missing)
    else:
        why = None
    return out | {
        "result": RESULT[value],
        "by": "rule" if mine else None,
        "rules": rules_out,
        "deciding_rules": deciding if mine else [],
        "provisional": any(v.provisional for v in resting),
        "provisional_because": sorted(
            {rd.attr for v in resting for rd in v.reads if rd.basis == "inferred"}
        ),
        "unscoped": value is None,
        "unscoped_because": why,
        "missing": missing,
    }


# What a supplier rule reads when a system has no recorded supplier.
SUPPLIERS = "suppliers"


class ScopingMixin(Mixin):
    """The part of the service that deals in systems and their scope."""

    # --- reading the catalog ---------------------------------------------------------

    def catalog_cursor(self) -> str | None:
        """The cursor of the last catalog line read, or None before the first."""
        with self.store.reader() as r:
            held = r.get("feed_cursor", CATALOG_FEED)
        return held["cursor"] if held else None

    def sync_catalog(
        self, principal: Principal, lines: list[dict[str, Any]], *, snapshot: bool
    ) -> dict[str, Any]:
        """Take lines of Nomos's catalog feed: a snapshot (which ends with its
        trailer) or the changes after the cursor last read. A fact read from
        the catalog is applied at once (DESIGN 7.2): it is the catalog's to
        correct. Applying a line twice changes nothing."""
        trailer = [ln for ln in lines if ln.get("trailer")]
        body = [ln for ln in lines if not ln.get("trailer")]
        if snapshot and len(trailer) != 1:
            raise PallasError("invalid_input", "a snapshot ends with one trailer line", "lines")
        for n, line in enumerate([*body, *trailer]):
            if line.get("feed") != "catalog":
                raise PallasError("invalid_input", "not a line of the catalog feed", f"lines[{n}]")
            if line.get("v") != FEED_VERSION:
                # A new version may change a meaning: read none of it rather than misread it.
                raise PallasError(
                    "invalid_input",
                    f"catalog feed version {line.get('v')} is not one Pallas reads",
                    f"lines[{n}]",
                )
        if snapshot and trailer[0].get("count") != len(body):
            raise PallasError("invalid_input", "the snapshot is not complete", "lines")
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            held = dict(tx.list("system"))
            latest: dict[str, dict[str, Any]] = {}
            for line in body:
                system_id = line["key"]["system"]
                record = dict(line["record"])
                if line["op"] == "retire":
                    record["status"] = "retired"
                latest[system_id] = record | {
                    "cursor": line["cursor"],
                    "recorded_at": line["recorded_at"],
                }
            added, changed, retired = [], {}, []
            owners_changed = False
            ops: list[Op] = []
            for system_id, record in latest.items():
                before = held.get(system_id)
                same = before and {
                    k: v for k, v in before.items() if k not in ("cursor", "recorded_at")
                } == {k: v for k, v in record.items() if k not in ("cursor", "recorded_at")}
                if same:
                    continue
                ops.append(Op(op="put", kind="system", id=system_id, data=record))
                if (before or {}).get("owner") != record.get("owner"):
                    # Who a person is in Nomos is learnt from any system's owner,
                    # and every expected control names its owners.
                    owners_changed = True
                if before is None:
                    added.append(system_id)
                elif record.get("status") == "retired" and before.get("status") != "retired":
                    retired.append(system_id)
                else:
                    was, now = before.get("attributes") or {}, record.get("attributes") or {}
                    changed[system_id] = sorted(
                        k for k in set(was) | set(now) if was.get(k) != now.get(k)
                    ) or ["other"]
            cursor = (trailer[0] if snapshot else (body[-1] if body else {})).get("cursor")
            last = tx.get("feed_cursor", CATALOG_FEED)
            if cursor and (last or {}).get("cursor") != cursor:
                ops.append(
                    Op(op="put", kind="feed_cursor", id=CATALOG_FEED, data={"cursor": cursor})
                )
            cursor = cursor or (last or {}).get("cursor")
            result = {
                "read": len(body),
                "added": sorted(added),
                "changed": changed,
                "retired": sorted(retired),
                "cursor": cursor,
            }
            if ops:
                tx.append(
                    "catalog_read",
                    principal,
                    "Read from Nomos's catalog feed",
                    payload={"result": result},
                    ops=ops,
                )
                touched = sorted({*added, *changed, *retired})
                if touched:
                    self._rederive(
                        tx,
                        {
                            "kind": "catalog",
                            "detail": f"The catalog changed {len(touched)} systems",
                        },
                        system_ids=None if owners_changed else touched,
                    )
        # Read, whether or not anything changed: the catalog is fresh (feedsvc).
        self.store.feed_was_read(CATALOG_FEED, self.store.clock(), cursor)
        return result

    # --- the Catalog agent -------------------------------------------------------------

    def queue_catalog_jobs(self, principal: Principal, limit: int = 20) -> dict[str, Any]:
        """A catalog job for each system in the catalog that a source or
        document with rules is unscoped or only provisionally scoped for
        (DESIGN 7.1). None for a system with a job waiting, none for what a
        proposal already waits on, and none twice for the same system as the
        catalog describes it. A source or document with no rule at all wants
        a rule, which is governance's to write, not a decision per system."""
        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            scene = self._scene(r)
            held = [j for _, j in r.list("job", where={"role": "catalog"})]
            waiting = {
                j["context"]["item_ids"][0] for j in held if j["status"] in ("queued", "running")
            }
            asked = {(j["context"]["item_ids"][0], j["context"]["catalog"]["key"]) for j in held}
            proposed = {
                (p["change"]["system_id"], target_key(p["change"]["applies"]))
                for _, p in r.list("proposal", where={"state": "open"})
                if p["change"]["type"] == "scoping_decision"
            }
            ruled = {target_key(x["applies"]) for _, x in scene.rules}
            without_rules = sorted(scene.titles[k] for k in scene.targets if k not in ruled)
            todo = []
            for sid, s in r.list("system"):
                if s.get("status") == "retired" or sid in waiting:
                    continue
                open_ = {}
                for x in self._scopes_for(scene, sid, s):
                    k = target_key(x["applies"])
                    if k not in ruled or (sid, k) in proposed:
                        continue
                    if x["unscoped"]:
                        open_[k] = "unscoped"
                    elif x["provisional"]:
                        open_[k] = "provisional"
                if not open_:
                    continue
                described = {k: v for k, v in s.items() if k not in ("cursor", "recorded_at")}
                key = "|".join(f"{v}:{k}" for k, v in sorted(open_.items()))
                key += "|" + _digest(json.dumps(described, sort_keys=True, default=str))
                if (sid, key) not in asked:
                    todo.append((sid, s.get("name") or sid, open_, key))
        jobs = []
        for sid, name, open_, key in todo[:limit]:
            jobs.append(
                self.create_job(
                    principal,
                    "catalog",
                    f"Does each source or document below apply to {name}? "
                    "Its rules cannot say, or say only from what the catalog inferred.",
                    {
                        "item_ids": [sid],
                        "catalog": {
                            "key": key,
                            "targets": {k: scene.targets[k] | {"why": v} for k, v in open_.items()},
                        },
                    },
                    f"catalogjob:{sid}:{_digest(key)}",
                )["job_id"]
            )
        return {
            "jobs": jobs,
            "systems": [sid for sid, *_ in todo[:limit]],
            "left_for_later": len(todo) - len(jobs),
            "without_rules": without_rules,
        }

    def _view_catalog(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """The system as the catalog describes it, and for each source or
        document asked about: why its rules cannot settle it, and how the
        same question was decided for other systems."""
        [sid] = job["context"]["item_ids"]
        asked = job["context"]["catalog"]["targets"]
        s = self._system(r, sid)
        scene = self._scene(r)
        names = {i: x.get("name") for i, x in r.list("system")}
        sources = r.list("source")

        def named(applies: dict[str, str]) -> dict[str, str]:
            """What `propose_scoping_decision` takes for it: a document's id,
            or the id of the adopted version of a source (else its latest)."""
            if "document_id" in applies:
                return {"document_id": applies["document_id"]}
            versions = [(i, s) for i, s in sources if s["key"] == applies["source_key"]]
            adopted = [i for i, s in versions if s.get("state") == "adopted"]
            return {"source_id": (adopted or [i for i, _ in versions])[-1]}

        questions = []
        for x in self._scopes_for(scene, sid, s):
            k = target_key(x["applies"])
            if k not in asked:
                continue
            questions.append(
                {
                    "title": x["title"],
                    "applies": x["applies"],
                    "propose_with": named(x["applies"]),
                    "asked_because": asked[k]["why"],
                    "result_now": x["result"],
                    "unscoped_because": x["unscoped_because"],
                    "missing": x["missing"],
                    "provisional_because": x["provisional_because"],
                    "rules": x["rules"],
                    "decided_for_other_systems": [
                        {
                            "system_id": osid,
                            "name": names.get(osid),
                            "result": RESULT[d["in_scope"]],
                            "reasoning": d["reasoning"],
                        }
                        for (osid, ok), d in sorted(scene.decisions.items())
                        if ok == k and osid != sid
                    ][:10],
                }
            )
        return {
            "system": {
                "system_id": sid,
                "name": s.get("name"),
                "status": s.get("status"),
                "owner": (s.get("owner") or {}).get("email"),
                "attributes": s.get("attributes") or {},
                "composition": s.get("composition") or [],
                "entity": scene.entity(sid),
            },
            "questions": questions,
        }

    # --- what is held ----------------------------------------------------------------

    @staticmethod
    def _system(r: Reader, system_id: str, as_of: datetime | None = None) -> dict[str, Any]:
        system = r.get("system", system_id, as_of=as_of)
        if system is None:
            raise PallasError("not_found", f"no system {system_id} in the catalog")
        return system

    @staticmethod
    def _title(r: Reader, applies: dict[str, str]) -> str:
        """The name of a source or document no rule or decision names yet."""
        if "source_key" in applies:
            named = [s for _, s in r.list("source") if s["key"] == applies["source_key"]]
            return named[0]["name"] if named else applies["source_key"]
        doc = r.get("document", applies["document_id"])
        return doc["title"] if doc else applies["document_id"]

    def _applies(self, r: Reader, source_id: str | None, document_id: str | None) -> dict[str, str]:
        """What a rule or decision is about: a source, whichever version of it
        is adopted, or a document."""
        if bool(source_id) == bool(document_id):
            raise PallasError("invalid_input", "name a source or a document", "source_id")
        if source_id:
            source = r.get("source", source_id)
            if source is None:
                raise PallasError("not_found", f"no source {source_id}")
            return {"source_key": source["key"]}
        assert document_id  # one or the other, checked above
        self._doc(r, document_id)
        return {"document_id": document_id}

    def _scene(self, r: Reader, as_of: datetime | None = None) -> Scene:
        """Everything scoping reads, read once for a call however many
        systems it covers."""
        sources = [s for _, s in r.list("source", as_of=as_of)]
        rules = r.list("scoping_rule", as_of=as_of)
        decisions = r.list("scoping_decision", as_of=as_of)
        # Every adopted source, and every source or document a rule or decision names.
        targets = {
            f"source:{s['key']}": {"source_key": s["key"]}
            for s in sources
            if s.get("state") == "adopted"
        }
        for _, x in [*rules, *decisions]:
            targets[target_key(x["applies"])] = x["applies"]
        titles = {}
        for key, applies in targets.items():
            if "source_key" in applies:
                versions = [s for s in sources if s["key"] == applies["source_key"]]
                named = next((s for s in versions if s.get("state") == "adopted"), None)
                named = named or (versions[0] if versions else None)
                titles[key] = named["name"] if named else applies["source_key"]
            else:
                doc = r.get("document", applies["document_id"], as_of=as_of)
                titles[key] = doc["title"] if doc else applies["document_id"]
        entities = dict(r.list("entity", as_of=as_of))
        return Scene(
            rules=rules,
            targets=dict(sorted(targets.items())),
            titles=titles,
            decisions={(d["system_id"], target_key(d["applies"])): d for _, d in decisions},
            links={s: link["entity_id"] for s, link in r.list("entity_link", as_of=as_of)},
            entities=entities,
        )

    @staticmethod
    def _scope(
        system_id: str,
        system: dict[str, Any],
        entity: dict[str, Any] | None,
        applies: dict[str, str],
        rules: list[tuple[str, dict[str, Any]]],
        decision: dict[str, Any] | None,
        suppliers: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return scope_of(
            system, entity, applies, rules, decision, system_id=system_id, suppliers=suppliers
        )

    def _scopes_for(
        self, scene: Scene, system_id: str, system: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Whether each source and document applies to one system."""
        entity = scene.entity(system_id)
        return [
            self._scope(
                system_id,
                system,
                entity,
                applies,
                scene.rules,
                scene.decisions.get((system_id, key)),
                scene.suppliers(system_id),
            )
            | {"title": scene.titles[key]}
            for key, applies in scene.targets.items()
        ]

    def list_systems(
        self,
        *,
        owner: str | None = None,
        entity_id: str | None = None,
        source_id: str | None = None,
        include_retired: bool = False,
        as_of: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Systems from the catalog, with the entity decided to operate each
        and how many sources and documents each is unscoped for. Filtered by
        owner's email, by entity, or to those a source applies to."""
        with self.store.reader() as r:
            scene = self._scene(r, as_of)
            links = scene.links
            want = target_key(self._applies(r, source_id, None)) if source_id else None
            out = []
            for sid, s in r.list("system", as_of=as_of):
                if s.get("status") == "retired" and not include_retired:
                    continue
                email = (s.get("owner") or {}).get("email")
                if owner and email != owner.lower():
                    continue
                if entity_id and links.get(sid) != entity_id:
                    continue
                scopes = self._scopes_for(scene, sid, s)
                if want and not any(
                    target_key(x["applies"]) == want and x["result"] == "in_scope" for x in scopes
                ):
                    continue
                out.append(
                    {
                        "id": sid,
                        "name": s.get("name"),
                        "status": s.get("status"),
                        "owner": email,
                        "entity_id": links.get(sid),
                        "in_scope": [x["title"] for x in scopes if x["result"] == "in_scope"],
                        "unscoped": [x["title"] for x in scopes if x["unscoped"]],
                    }
                )
        return sorted(out, key=lambda x: (x["name"] or "", x["id"]))

    def get_system(self, system_id: str, as_of: datetime | None = None) -> dict[str, Any]:
        """One system: its attributes with the basis of each, the entity that
        operates it and whether that link is decided or only proposed, and
        whether each source and document applies to it, with why."""
        with self.store.reader() as r:
            s = self._system(r, system_id, as_of)
            link = r.get("entity_link", system_id, as_of=as_of)
            waiting = [
                {"proposal_id": pid, "entity_id": p["change"]["entity_id"]}
                for pid, p in r.list("proposal", where={"state": "open"})
                if p["change"]["type"] == "link_entity" and p["change"]["system_id"] == system_id
            ]
            owner = s.get("owner") or {}
            email = owner.get("email")
            scopes = self._scopes_for(self._scene(r, as_of), system_id, s)
            return {
                "id": system_id,
                "name": s.get("name"),
                "status": s.get("status"),
                "retired_at": s.get("retired_at"),
                "owner": owner
                | {
                    "person": email if email and r.get("person", email) else None,
                    "catalog_person": owner.get("person"),
                },
                "attributes": s.get("attributes") or {},
                "composition": s.get("composition") or [],
                "entity": {"entity_id": link["entity_id"], "decided": True} if link else None,
                "entity_proposed": waiting,
                "scoping": scopes,
                "unscoped_for": [
                    {"title": x["title"], "applies": x["applies"], "because": x["unscoped_because"]}
                    for x in scopes
                    if x["unscoped"]
                ],
                "read_at_cursor": s.get("cursor"),
                **self.catalog_freshness(),
                "expected_controls": self._expected_summary(r, system_id, as_of),
            }

    def get_scoping(
        self,
        system_id: str,
        *,
        source_id: str | None = None,
        document_id: str | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        """Why a source or document does or does not apply to one system: the
        decision, or each rule with the clauses that decided it and the
        attribute values they read."""
        with self.store.reader() as r:
            applies = self._applies(r, source_id, document_id)
            system = self._system(r, system_id, as_of)
            scene = self._scene(r, as_of)
            key = target_key(applies)
            return {
                "system_id": system_id,
                "title": scene.titles.get(key) or self._title(r, applies),
                **self._scope(
                    system_id,
                    system,
                    scene.entity(system_id),
                    applies,
                    scene.rules,
                    scene.decisions.get((system_id, key)),
                    scene.suppliers(system_id),
                ),
            }

    def list_scoping_rules(
        self, source_id: str | None = None, document_id: str | None = None
    ) -> list[dict[str, Any]]:
        """The rules in force, each in words and as data, with how it
        evaluates over the systems in the catalog today."""
        with self.store.reader() as r:
            want = (
                target_key(self._applies(r, source_id, document_id))
                if (source_id or document_id)
                else None
            )
            scene = self._scene(r)
            return [
                {
                    "rule_id": rid,
                    "applies": x["applies"],
                    "title": scene.titles[target_key(x["applies"])],
                    "condition": x["condition"],
                    "in_words": scoping.words(x["condition"]),
                    "rationale": x["rationale"],
                    "decided_by": x.get("decided_by"),
                    "proposal_id": x.get("proposal_id"),
                    "today": self._preview(r, x["condition"], scene),
                }
                for rid, x in r.list("scoping_rule")
                if want is None or target_key(x["applies"]) == want
            ]

    def _preview(
        self, r: Reader, condition: dict[str, Any], scene: Scene | None = None
    ) -> dict[str, Any]:
        """How a condition evaluates over every active system today."""
        scene = scene or self._scene(r)
        counts: Counter[str] = Counter()
        missing: Counter[str] = Counter()
        provisional = 0
        for sid, s in r.list("system"):
            if s.get("status") == "retired":
                continue
            v = scoping.evaluate(condition, s, scene.entity(sid), scene.suppliers(sid))
            counts[RESULT[v.value]] += 1
            missing.update(v.missing)
            provisional += v.provisional
        return {
            "in_scope": counts["in_scope"],
            "out_of_scope": counts["out_of_scope"],
            "unknown": counts["unknown"],
            "provisional": provisional,
            "unknown_for_want_of": dict(missing.most_common()),
        }

    def _scope_counts(self, r: Reader, applies: dict[str, str]) -> dict[str, int]:
        """How many active systems a source or document applies to, does not
        apply to, and is unscoped for."""
        counts: Counter[str] = Counter()
        scene = self._scene(r)
        key = target_key(applies)
        for sid, s in r.list("system"):
            if s.get("status") == "retired":
                continue
            decision = scene.decisions.get((sid, key))
            x = self._scope(
                sid, s, scene.entity(sid), applies, scene.rules, decision, scene.suppliers(sid)
            )
            counts["unscoped" if x["unscoped"] else x["result"]] += 1
        return {k: counts[k] for k in ("in_scope", "out_of_scope", "unscoped")}

    def _unscoped(
        self, r: Reader, source_id: str | None = None, document_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Each active system and each source or document it is unscoped for."""
        want = (
            target_key(self._applies(r, source_id, document_id))
            if (source_id or document_id)
            else None
        )
        out = []
        scene = self._scene(r)
        for sid, s in r.list("system"):
            if s.get("status") == "retired":
                continue
            for x in self._scopes_for(scene, sid, s):
                if x["unscoped"] and (want is None or target_key(x["applies"]) == want):
                    out.append(
                        {
                            "system_id": sid,
                            "name": s.get("name"),
                            "title": x["title"],
                            "because": x["unscoped_because"],
                            "missing": x.get("missing", []),
                        }
                    )
        return out

    # --- rules and decisions: proposed by anyone, decided by governance ------------

    def propose_scoping_rule(
        self,
        principal: Principal,
        *,
        source_id: str | None = None,
        document_id: str | None = None,
        condition: dict[str, Any] | None = None,
        rule_id: str | None = None,
        retire: bool = False,
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Add a rule saying when a source or document applies, change one
        (give `rule_id`), or retire one. Always a proposal to the governance
        function, with how the rule would evaluate over the catalog today."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "propose_scoping_rule", None)
            standing = None
            if rule_id is not None:
                standing = tx.get("scoping_rule", rule_id)
                if standing is None:
                    raise PallasError("not_found", f"no scoping rule {rule_id} in force")
            elif retire:
                raise PallasError("invalid_input", "name the rule to retire", "rule_id")
            if source_id or document_id:
                applies = self._applies(tx, source_id, document_id)
            elif standing:
                applies = standing["applies"]
            else:
                raise PallasError("invalid_input", "name a source or a document", "source_id")
            if retire:
                condition = None
            else:
                if condition is None:
                    raise PallasError("invalid_input", "give the condition", "condition")
                scoping.validate(condition)
            change = {
                "type": "scoping_rule",
                "rule_id": rule_id or new_id("rule"),
                "applies": applies,
                "condition": condition,
                "retire": retire,
                "rationale": rationale,
                "before": standing,
            }
            preview = self._preview(tx, condition) if condition else None
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="Whether a source or document applies is the governance function's decision.",
                decides=DECIDED_BY_GOVERNANCE,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra={
                    "rule_id": change["rule_id"],
                    "in_words": scoping.words(condition) if condition else None,
                    "would_evaluate_today": preview,
                    "effect_on_expected_controls": None,  # derivation is not built yet
                },
            )

    def propose_scoping_decision(
        self,
        principal: Principal,
        system_id: str,
        *,
        source_id: str | None = None,
        document_id: str | None = None,
        in_scope: bool | None,
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Say that a source or document does (`in_scope` true) or does not
        (false) apply to one system where no rule fits, or withdraw a
        standing decision (null). The rationale is the reasoning a reader
        will see. Always a proposal to the governance function."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "propose_scoping_decision", system_id)
            self._system(tx, system_id)
            applies = self._applies(tx, source_id, document_id)
            standing = tx.get("scoping_decision", f"{system_id}|{target_key(applies)}")
            if in_scope is None and standing is None:
                raise PallasError("conflict", "there is no decision to withdraw")
            if standing and in_scope is not None and standing["in_scope"] == in_scope:
                raise PallasError("conflict", "that is already the decision")
            change = {
                "type": "scoping_decision",
                "system_id": system_id,
                "applies": applies,
                "in_scope": in_scope,
                "reasoning": rationale,
                "before": standing["in_scope"] if standing else None,
            }
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="Whether a source or document applies is the governance function's decision.",
                decides=DECIDED_BY_GOVERNANCE,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra={"system_id": system_id, "applies": applies},
            )

    def _scoping_change_ops(self, tx, change: dict[str, Any]) -> list[Op] | None:
        if change["type"] == "scoping_rule":
            rid = change["rule_id"]
            standing = tx.get("scoping_rule", rid)
            if change["before"] is not None and standing != change["before"]:
                raise PallasError("conflict", f"{rid} has changed since this was proposed")
            if change["retire"]:
                return [Op(op="end", kind="scoping_rule", id=rid)]
            data = {k: change[k] for k in ("applies", "condition", "rationale")}
            return [Op(op="put", kind="scoping_rule", id=rid, data=data)]
        if change["type"] == "scoping_decision":
            did = f"{change['system_id']}|{target_key(change['applies'])}"
            if change["in_scope"] is None:
                return [Op(op="end", kind="scoping_decision", id=did)]
            data = {k: change[k] for k in ("system_id", "applies", "in_scope", "reasoning")}
            return [Op(op="put", kind="scoping_decision", id=did, data=data)]
        return None
