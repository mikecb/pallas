"""Legal entities, and which entity operates each system (DESIGN 4.5); and
third parties, a second kind of legal entity, with the systems that depend
on each (DESIGN 4.7).

Whether some laws apply at all turns on what the company is: SOX on being
listed, HIPAA on being a covered entity, DORA on being a financial entity.
Those facts are norms. An agent may draft a change to them; only a person in
the governance function commits it.

The link from a system to its entity follows one rule: whoever knows the
evidence proposes, and the governance function decides. Nothing reads a
proposed link."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from typing import Any, cast

from . import authority, scoping
from .authority import AUDIT, DECIDED_BY_GOVERNANCE, GOVERNANCE
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .scoping import RESULT
from .scopingsvc import suppliers_of
from .store import Reader, new_id

FACT_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
ENTITY_KEY = re.compile(r"[a-z][a-z0-9_-]{0,62}")

# The facts the laws Pallas is first aimed at turn on. Others may be added:
# a fact is a name and a value, and a scoping rule reads it by name.
KNOWN_FACTS = {
    "listed": "its securities are publicly traded (SOX)",
    "covered_entity": "a HIPAA covered entity",
    "business_associate": "a HIPAA business associate",
    "financial_entity": "a financial entity under DORA",
    "critical_ict_provider": "a critical ICT third-party provider under DORA",
    "jurisdictions": "where it is established, as a list of country codes",
}


# The kinds of legal entity. One of the company's own operates systems; a
# third party is a supplier that systems depend on. Neither is the other.
OWN, THIRD_PARTY = "own", "third_party"
KINDS = (OWN, THIRD_PARTY)

# The legal facts held about a third party (DESIGN 4.7). Others may be added,
# as for the company's own entities; these are the ones the feed names.
THIRD_PARTY_FACTS = {
    "jurisdictions": "where it is established, as a list of country codes",
    "data_kinds": "the kinds of data shared with it, in the catalog's words "
    "(personal, cardholder, health, financial_reporting)",
    "contract": "the reference of the contract with it",
    "contract_start": "the day the contract started, YYYY-MM-DD",
    "contract_end": "the day the contract ends or renews, YYYY-MM-DD",
    "services": "what it provides, as a list of words",
}
DATE_FACTS = {"contract_start", "contract_end"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def kind_of(entity: dict[str, Any]) -> str:
    """An entity recorded before third parties existed is one of the company's own."""
    return entity.get("kind") or OWN


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _basis_of(entity: dict[str, Any]) -> str:
    """What a drafted change rests on: the entity's own facts, not which
    systems depend on it, which change by a separate decision."""
    return _digest({k: v for k, v in entity.items() if k != "systems"})


def _fact_value(name: str, value: Any) -> Any:
    if name in DATE_FACTS:
        if not isinstance(value, str) or not DATE.fullmatch(value.strip()):
            raise PallasError("invalid_input", "a date, YYYY-MM-DD", f"set_facts.{name}")
        try:
            date.fromisoformat(value.strip())
        except ValueError:
            raise PallasError("invalid_input", "a date, YYYY-MM-DD", f"set_facts.{name}") from None
    if isinstance(value, bool) or (isinstance(value, str) and value.strip()):
        return value.strip() if isinstance(value, str) else value
    if isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value):
        return sorted({v.strip() for v in value})
    raise PallasError(
        "invalid_input", "a fact is true or false, a word, or a list of words", f"set_facts.{name}"
    )


class EntitiesMixin(Mixin):
    @staticmethod
    def _entity(r: Reader, entity_id: str) -> dict[str, Any]:
        entity = r.get("entity", entity_id)
        if entity is None:
            raise PallasError("not_found", f"no legal entity {entity_id}")
        return entity

    @staticmethod
    def _sees_entities(r: Reader, principal: Principal) -> bool:
        return bool({GOVERNANCE, AUDIT} & authority.roles(r, principal.id))

    def list_entities(self, principal: Principal, kind: str | None = None) -> list[dict[str, Any]]:
        """The legal entities, the facts held about each, the systems each
        operates (or, for a third party, the systems that depend on it), and
        the links still waiting to be decided. `kind` narrows to `own` or
        `third_party`. A third party carries `risk`: what Aletheia's risk
        feed says is at stake at it (STACK 30), shown as read. For the
        governance function and audit; to anyone else there is nothing."""
        if kind is not None and kind not in KINDS:
            raise PallasError("invalid_input", "own or third_party", "kind")
        with self.store.reader() as r:
            if not self._sees_entities(r, principal):
                raise PallasError("not_found", "nothing here that you may see")
            links = r.list("entity_link")
            waiting = [
                (pid, p)
                for pid, p in r.list("proposal", where={"state": "open"})
                if p["change"]["type"] in ("link_entity", "link_third_party")
            ]
            out = []
            for eid, entity in r.list("entity"):
                if kind is not None and kind_of(entity) != kind:
                    continue
                third = kind_of(entity) == THIRD_PARTY
                out.append(
                    {
                        "id": eid,
                        **entity,
                        "kind": kind_of(entity),
                        "systems": entity.get("systems", [])
                        if third
                        else sorted(s for s, link in links if link["entity_id"] == eid),
                        "proposed_systems": [
                            {"system_id": p["change"]["system_id"], "proposal_id": pid}
                            | ({"end": p["change"]["end"]} if third else {})
                            for pid, p in waiting
                            if p["change"]["entity_id"] == eid
                        ],
                    }
                    | ({"risk": self._at_stake(r, eid)} if third else {})
                )
            return out

    def third_parties_of(self, system_id: str) -> list[dict[str, Any]]:
        """The third parties a system is decided to depend on, with what
        each provides it and the facts held about each."""
        with self.store.reader() as r:
            out = []
            for eid, entity in r.list("entity"):
                if kind_of(entity) != THIRD_PARTY or entity.get("ended"):
                    continue
                for link in entity.get("systems", []):
                    if link["system_id"] == system_id:
                        out.append(
                            {
                                "id": eid,
                                "name": entity["name"],
                                "service": link["service"],
                                "facts": {k: v["value"] for k, v in entity["facts"].items()},
                            }
                        )
            return out

    def entity_of(self, system_id: str) -> dict[str, Any] | None:
        """The entity decided to operate a system, with its facts, or None.
        A proposed link is not a link: a system without a decided entity is
        unscoped for every rule that tests one."""
        with self.store.reader() as r:
            link = r.get("entity_link", system_id)
            if link is None:
                return None
            return {"id": link["entity_id"], **self._entity(r, link["entity_id"])}

    # --- facts: drafted by anyone in governance, committed by a person ---------

    def draft_entity_change(
        self,
        principal: Principal,
        *,
        entity_id: str | None = None,
        key: str | None = None,
        name: str | None = None,
        parent_id: str | None = None,
        set_facts: dict[str, Any] | None = None,
        remove_facts: list[str] | None = None,
        kind: str | None = None,
        ended: bool | None = None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare a new legal entity (give `key` and `name`, and `kind`
        `third_party` for a supplier) or a change to one (give `entity_id`),
        for a person in the governance function to commit. `ended` ends or
        resumes the relationship with a third party; an ended one stays in
        the record. Shows each fact before and after and the systems the
        entity operates or that depend on it. Nothing changes until it is
        committed."""
        rationale = self._text(rationale, "rationale")
        set_facts, remove_facts = set_facts or {}, remove_facts or []
        if kind is not None and kind not in KINDS:
            raise PallasError("invalid_input", "own or third_party", "kind")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            if entity_id is None:
                if not key or not ENTITY_KEY.fullmatch(key):
                    raise PallasError("invalid_input", "lower-case letters, digits, - or _", "key")
                entity_id = f"ent_{key}"
                if tx.get("entity", entity_id) is not None:
                    raise PallasError("conflict", f"{entity_id} already exists")
                before: dict[str, Any] = {
                    "name": None,
                    "parent_id": None,
                    "facts": {},
                    "kind": kind or OWN,
                }
                name, basis = self._text(name or "", "name"), None
            else:
                before = self._entity(tx, entity_id)
                basis = _basis_of(before)
                if kind is not None and kind != kind_of(before):
                    raise PallasError("invalid_input", "an entity keeps its kind", "kind")
                if not (name or parent_id or set_facts or remove_facts or ended is not None):
                    raise PallasError("invalid_input", "say what is to change")
            third = kind_of(before) == THIRD_PARTY
            if ended is not None and not third:
                raise PallasError(
                    "invalid_input", "only a third party's relationship ends", "ended"
                )
            if ended is not None and ended == bool(before.get("ended")):
                raise PallasError(
                    "invalid_input", "it is already ended" if ended else "it has not ended", "ended"
                )
            if parent_id is not None:
                if kind_of(self._entity(tx, parent_id)) != kind_of(before):
                    raise PallasError(
                        "invalid_input", "a parent is the same kind of entity", "parent_id"
                    )
                seen, up = {entity_id}, cast(str | None, parent_id)
                while up is not None:  # an entity is not its own ancestor
                    if up in seen:
                        raise PallasError("invalid_input", "that would make a loop", "parent_id")
                    seen.add(up)
                    up = self._entity(tx, up).get("parent_id")
            facts = []
            for fact in sorted(set(set_facts) | set(remove_facts)):
                if not FACT_NAME.fullmatch(fact):
                    raise PallasError("invalid_input", f"not a fact name: {fact}", "set_facts")
                if fact in set_facts and fact in remove_facts:
                    raise PallasError("invalid_input", f"{fact} is both set and removed")
                was = before["facts"].get(fact, {}).get("value")
                if fact in remove_facts and fact not in before["facts"]:
                    raise PallasError("invalid_input", f"{fact} is not held", "remove_facts")
                now = _fact_value(fact, set_facts[fact]) if fact in set_facts else None
                facts.append({"fact": fact, "before": was, "after": now})
            change = {
                "name": name,
                "parent_id": parent_id,
                "ended": ended,
                "set_facts": {f["fact"]: f["after"] for f in facts if f["fact"] in set_facts},
                "remove_facts": sorted(remove_facts),
            }
            systems = (
                sorted(link["system_id"] for link in before.get("systems", []))
                if third
                else sorted(
                    s for s, link in tx.list("entity_link") if link["entity_id"] == entity_id
                )
            )
            cid = new_id("ech")
            draft = {
                "entity_id": entity_id,
                "state": "pending",
                "for": DECIDED_BY_GOVERNANCE,
                "drafted_by": principal.id,
                "basis": basis,
                "change": change,
                "rationale": rationale,
                "shows": {
                    "new": basis is None,
                    "kind": kind_of(before),
                    "ended": {"before": bool(before.get("ended")), "after": ended}
                    if ended is not None
                    else None,
                    "name": {"before": before["name"], "after": name or before["name"]},
                    "parent_id": {
                        "before": before.get("parent_id"),
                        "after": parent_id or before.get("parent_id"),
                    },
                    "facts": facts,
                    "systems_operated" if not third else "systems_depending": systems,
                    **self._entity_effect(tx, entity_id, before, facts, ended),
                },
            }
            result = {
                "entity_change_id": cid,
                "commit": f"pallas commit-entity-change {cid} --as <a person in governance>",
                "link": approval_link("entity_change", cid),
                **draft,
            }
            entry = tx.append(
                "entity_change_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="entity_change", id=cid, data=draft)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def _entity_effect(
        self,
        r: Reader,
        entity_id: str,
        before: dict[str, Any],
        facts: list[dict[str, Any]],
        ended: bool | None = None,
    ) -> dict[str, Any]:
        """Every scoping rule that reads a changed fact, and what it would then
        decide for each system the entity operates or, for a third party,
        each system that depends on it (DESIGN 4.5, 4.7)."""
        third = kind_of(before) == THIRD_PARTY
        prefix = "supplier." if third else "entity."
        changed = {f"{prefix}{f['fact']}" for f in facts}

        def reads(rule) -> bool:
            attrs = set(scoping.validate(rule["condition"]))
            if third and ended is not None:  # ending one changes every supplier rule
                return any(a.startswith("supplier.") for a in attrs)
            return bool(changed & attrs)

        reading = [(rid, rule) for rid, rule in r.list("scoping_rule") if reads(rule)]
        after_facts = {k: v for k, v in before["facts"].items()}
        for f in facts:
            if f["after"] is None:
                after_facts.pop(f["fact"], None)
            else:
                after_facts[f["fact"]] = {"value": f["after"]}
        entities = dict(r.list("entity"))
        now = entities | {entity_id: before}
        then_entity = before | {"facts": after_facts}
        if ended is not None:
            then_entity["ended"] = ended
        then = entities | {entity_id: then_entity}
        links = dict(r.list("entity_link"))
        if third:
            affected = sorted(x["system_id"] for x in before.get("systems", []))
        else:
            affected = sorted(s for s, link in links.items() if link["entity_id"] == entity_id)

        def parties(world: dict[str, dict[str, Any]], sid: str):
            eid = (links.get(sid) or {}).get("entity_id")
            operator = {"id": eid, **world[eid]} if eid in world else None
            return operator, suppliers_of(world, sid)

        effect = []
        for sid in affected if reading else []:
            system = r.get("system", sid)
            if system is None:
                continue
            for rid, rule in reading:
                was = scoping.evaluate(rule["condition"], system, *parties(now, sid)).value
                will = scoping.evaluate(rule["condition"], system, *parties(then, sid)).value
                if was != will:
                    effect.append(
                        {
                            "system_id": sid,
                            "rule_id": rid,
                            "before": RESULT[was],
                            "after": RESULT[will],
                        }
                    )
        return {
            "rules_reading_these_facts": [
                {"rule_id": rid, "applies": x["applies"], "in_words": scoping.words(x["condition"])}
                for rid, x in reading
            ],
            "scoping_that_would_change": effect,
        }

    def list_entity_changes(self, principal: Principal) -> list[dict[str, Any]]:
        """Drafted changes waiting for a person in the governance function.
        A change to a third party already in the register, where its
        contract's dates and its ending are decided, carries `risk`: what
        Aletheia says is at stake at it, as read now and not kept in the
        draft (STACK 30)."""
        with self.store.reader() as r:
            if GOVERNANCE not in authority.roles(r, principal.id):
                return []
            return [
                {
                    "id": cid,
                    **c,
                    "stale": c["basis"] != self._basis(r, c["entity_id"]),
                }
                | (
                    {"risk": self._at_stake(r, c["entity_id"])}
                    if c["shows"].get("kind") == THIRD_PARTY and not c["shows"]["new"]
                    else {}
                )
                for cid, c in r.list("entity_change", where={"state": "pending"})
            ]

    @staticmethod
    def _basis(r: Reader, entity_id: str) -> str | None:
        entity = r.get("entity", entity_id)
        return None if entity is None else _basis_of(entity)

    def _pending_change(self, tx, principal: Principal, change_id: str) -> dict[str, Any]:
        self._human(principal)
        self._require(tx, principal, GOVERNANCE)
        c = tx.get("entity_change", change_id)
        if c is None:
            raise PallasError("not_found", f"no entity change {change_id}")
        if c["state"] != "pending":
            raise PallasError("conflict", f"already {c['state']}")
        return c

    def commit_entity_change(self, principal: Principal, change_id: str) -> dict[str, Any]:
        """A person in the governance function makes a drafted change to a
        legal entity true. Human-only."""
        with self.store.transaction() as tx:
            c = self._pending_change(tx, principal, change_id)
            eid, change = c["entity_id"], c["change"]
            if c["basis"] != self._basis(tx, eid):
                raise PallasError("stale_draft", "the entity changed since this was drafted")
            entity = tx.get("entity", eid) or {
                "name": None,
                "parent_id": None,
                "facts": {},
                "kind": c["shows"].get("kind") or OWN,
            }
            facts = {k: v for k, v in entity["facts"].items() if k not in change["remove_facts"]}
            for fact, value in change["set_facts"].items():
                facts[fact] = {"value": value, "reasoning": c["rationale"], "set_by": principal.id}
            after = {
                **entity,
                "name": change["name"] or entity["name"],
                "parent_id": change["parent_id"] or entity.get("parent_id"),
                "facts": facts,
            }
            if kind_of(entity) == THIRD_PARTY:
                after["kind"] = THIRD_PARTY
                after.setdefault("systems", [])
                ended = change.get("ended")
                after["ended"] = bool(entity.get("ended")) if ended is None else ended
            result = {"entity_change_id": change_id, "entity_id": eid, "state": "committed"}
            entry = tx.append(
                "entity_changed",
                principal,
                c["rationale"],
                payload={"result": result},
                ops=[
                    Op(op="put", kind="entity", id=eid, data=after),
                    Op(op="put", kind="entity_change", id=change_id, data=c | result),
                ],
            )
            self._rederive(tx, {"kind": "entity", "detail": f"Facts of {eid} changed"})
        return result | {"ledger_ref": [entry.id]}

    def decline_entity_change(self, principal: Principal, change_id: str) -> dict[str, Any]:
        """A person in the governance function declines a drafted change.
        The entity stays as it is."""
        with self.store.transaction() as tx:
            c = self._pending_change(tx, principal, change_id)
            result = {"entity_change_id": change_id, "state": "declined"}
            entry = tx.append(
                "entity_change_declined",
                principal,
                f"Declined {change_id}",
                payload={"result": result},
                ops=[Op(op="put", kind="entity_change", id=change_id, data=c | result)],
            )
        return result | {"ledger_ref": [entry.id]}

    # --- the link from a system to the entity that operates it -----------------

    def propose_entity_link(
        self,
        principal: Principal,
        system_id: str,
        entity_id: str,
        *,
        evidence: str,
        rationale: str,
        idempotency_key: str,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Say which legal entity operates a system, citing the evidence in
        the catalog (the cloud organisation, billing account or tenant its
        items sit in). Always a proposal to the governance function, even
        where a link is already decided: the standing decision holds until a
        new one replaces it."""
        rationale = self._text(rationale, "rationale")
        system_id = self._text(system_id, "system_id")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "propose_entity_link", system_id)
            self._system(tx, system_id)  # a system Pallas has read from the catalog
            if (e := tx.get("entity", entity_id)) is not None and kind_of(e) == THIRD_PARTY:
                raise PallasError(
                    "invalid_input",
                    "a third party operates none of the company's systems; "
                    "propose that the system depends on it instead",
                    "entity_id",
                )
            standing = tx.get("entity_link", system_id)
            if standing and standing["entity_id"] == entity_id:
                raise PallasError("conflict", f"{system_id} is already linked to {entity_id}")
            change = {
                "type": "link_entity",
                "system_id": system_id,
                "entity_id": entity_id,
                "evidence": self._text(evidence, "evidence"),
                "replaces": standing["entity_id"] if standing else None,
            }
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="Which entity operates a system is the governance function's decision.",
                decides=DECIDED_BY_GOVERNANCE,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra={"system_id": system_id, "entity_id": entity_id},
            )

    def propose_third_party_link(
        self,
        principal: Principal,
        system_id: str,
        entity_id: str,
        *,
        service: str | None = None,
        evidence: str,
        rationale: str,
        idempotency_key: str,
        end: bool = False,
        confidence: float | None = None,
        connection_id: str | None = None,
    ) -> dict[str, Any]:
        """Say that a system depends on a third party, and what the third
        party provides it (`service`), citing the evidence (a contract, an
        integration seen in the catalog, a purchase order). With `end`, say
        that it no longer does. Always a proposal to the governance function:
        which systems depend on a supplier is a legal fact, like who
        operates them (DESIGN 4.7). `connection_id` names the connection
        Nomos reported that this link makes known; applied, it settles it."""
        rationale = self._text(rationale, "rationale")
        system_id = self._text(system_id, "system_id")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "propose_third_party_link", system_id)
            self._system(tx, system_id)
            entity = self._entity(tx, entity_id)
            if kind_of(entity) != THIRD_PARTY:
                raise PallasError(
                    "invalid_input",
                    "not a third party; the company's own entities operate systems",
                    "entity_id",
                )
            if connection_id is not None:
                if end:
                    raise PallasError(
                        "invalid_input", "a connection is made known, not ended", "connection_id"
                    )
                self._connection_for_link(tx, connection_id, system_id)
            standing = next(
                (x for x in entity.get("systems", []) if x["system_id"] == system_id), None
            )
            if end:
                if standing is None:
                    raise PallasError("conflict", f"{system_id} does not depend on {entity_id}")
                service = standing["service"]
            else:
                if entity.get("ended"):
                    raise PallasError("conflict", f"the relationship with {entity_id} has ended")
                service = self._text(service or "", "service")
                if standing and standing["service"] == service:
                    raise PallasError(
                        "conflict", f"{system_id} already depends on {entity_id} for that"
                    )
            change = {
                "type": "link_third_party",
                "system_id": system_id,
                "entity_id": entity_id,
                "service": service,
                "evidence": self._text(evidence, "evidence"),
                "end": bool(end),
                "replaces": standing["service"] if standing and not end else None,
            }
            if connection_id is not None:
                change["connection_id"] = connection_id
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="Which systems depend on a third party is the governance function's "
                "decision.",
                decides=DECIDED_BY_GOVERNANCE,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=confidence,
                extra={"system_id": system_id, "entity_id": entity_id},
            )

    def _entity_change_ops(self, tx, change: dict[str, Any]) -> list[Op] | None:
        if change["type"] == "link_third_party":
            return self._third_party_link_ops(tx, change)
        if change["type"] != "link_entity":
            return None
        entity = tx.get("entity", change["entity_id"])
        if entity is None:
            raise PallasError("not_found", f"no legal entity {change['entity_id']}")
        if kind_of(entity) == THIRD_PARTY:
            raise PallasError("invalid_input", "a third party operates no system", "entity_id")
        link = {k: change[k] for k in ("system_id", "entity_id", "evidence")}
        return [Op(op="put", kind="entity_link", id=change["system_id"], data=link)]

    def _third_party_link_ops(self, tx, change: dict[str, Any]) -> list[Op]:
        """The third party with the system added, changed or taken off its
        list. The list is part of its record, so one version of the record
        says everything the feed publishes about it."""
        entity = tx.get("entity", change["entity_id"])
        if entity is None:
            raise PallasError("not_found", f"no legal entity {change['entity_id']}")
        if kind_of(entity) != THIRD_PARTY:
            raise PallasError("invalid_input", "not a third party", "entity_id")
        if entity.get("ended") and not change["end"]:
            raise PallasError("conflict", "the relationship has ended")
        systems = [x for x in entity.get("systems", []) if x["system_id"] != change["system_id"]]
        if not change["end"]:
            systems.append({k: change[k] for k in ("system_id", "service", "evidence")})
        elif len(systems) == len(entity.get("systems", [])):
            raise PallasError("conflict", "the system no longer depends on it")
        after = entity | {"systems": sorted(systems, key=lambda x: x["system_id"])}
        return [
            Op(op="put", kind="entity", id=change["entity_id"], data=after),
            *self._connection_linked_ops(tx, change),
        ]

    # --- the third-parties feed (FEEDS 5) ---------------------------------------------

    def third_parties_snapshot(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Every third party in the register, ended ones included, at a cursor."""
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            cursor = str(r.position(known_at))
            rows = [
                v
                for v in r.versions("entity", as_of=as_of, known_at=known_at)
                if kind_of(v.data) == THIRD_PARTY
            ]
        return [
            {
                "type": "header",
                "feed": THIRD_PARTIES_FEED,
                "schema": 1,
                "kind": "snapshot",
                "cursor": cursor,
                "as_of": (as_of or now).date().isoformat(),
                "known_at": _stamp(known_at) if known_at else None,
                "generated_at": _stamp(now),
            },
            *(third_party_record(v.id, v.data, v.seq) for v in rows),
            {"type": "end", "cursor": cursor, "count": len(rows), "more": False},
        ]

    def third_parties_changes(self, after: str, limit: int = 10_000) -> list[dict[str, Any]]:
        """Every change to a third party after a cursor, oldest first: its
        facts, the systems that depend on it, or the end of the relationship.
        Each line carries the whole record."""
        try:
            start = int(after)
        except (TypeError, ValueError):
            raise PallasError("invalid_input", "a cursor this feed gave", "after") from None
        if start < 0:
            raise PallasError("invalid_input", "a cursor this feed gave", "after")
        if not 1 <= limit <= 10_000:
            raise PallasError("invalid_input", "between 1 and 10000", "limit")

        def ours(e) -> list:
            return [
                op
                for op in e.ops
                if op.kind == "entity" and op.data and kind_of(op.data) == THIRD_PARTY
            ]

        body: list[dict[str, Any]] = []
        last, more = start, False
        with self.store.reader(consistent=True) as r:
            # Most entries of these types touch no third party, so read on
            # until the page is full or the ledger ends.
            while not more:
                entries = r.entries_of(THIRD_PARTY_ENTRIES, last, 1000)
                touched = sorted({op.id for e in entries for op in ours(e)})
                first = {
                    eid: min(v.seq for v in versions)
                    for eid, versions in r.histories("entity", touched).items()
                }
                for e in entries:
                    ops = ours(e)
                    if body and len(body) + len(ops) > limit:
                        more = True
                        break
                    for op in ops:
                        body.append(
                            {
                                "type": "change",
                                "cursor": str(e.seq),
                                "recorded_at": _stamp(e.recorded_at),
                                "op": "opened"
                                if first.get(op.id) == e.seq
                                else ("ended" if op.data.get("ended") else "changed"),
                                "record": third_party_record(op.id, op.data, e.seq),
                            }
                        )
                    last = e.seq
                if len(entries) < 1000:
                    break
        header = {
            "type": "header",
            "feed": THIRD_PARTIES_FEED,
            "schema": 1,
            "kind": "changes",
            "after": str(start),
            "generated_at": _stamp(self.store.clock()),
        }
        return [
            header,
            *body,
            {"type": "end", "cursor": str(last), "count": len(body), "more": more},
        ]


THIRD_PARTIES_FEED = "third-parties"
# The ledger entries that can write a third party: a committed change to its
# facts, and an accepted proposal that a system depends on it.
THIRD_PARTY_ENTRIES = ["entity_changed", "proposal_accepted"]


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def third_party_record(entity_id: str, entity: dict[str, Any], seq: int) -> dict[str, Any]:
    """One line of the third-parties feed (FEEDS 5.1). Every named fact is
    present, as null where it is not held."""
    facts = {k: v["value"] for k, v in entity.get("facts", {}).items()}
    named = (
        "jurisdictions",
        "data_kinds",
        "services",
        "contract",
        "contract_start",
        "contract_end",
    )
    return {
        "type": "record",
        "third_party": entity_id,
        "name": entity["name"],
        "parent": entity.get("parent_id"),
        "jurisdictions": facts.get("jurisdictions"),
        "data_kinds": facts.get("data_kinds"),
        "services": facts.get("services"),
        "contract": {
            "reference": facts.get("contract"),
            "start": facts.get("contract_start"),
            "end": facts.get("contract_end"),
        },
        "other_facts": {k: v for k, v in sorted(facts.items()) if k not in named},
        "systems": [
            {"system_id": x["system_id"], "service": x["service"]}
            for x in entity.get("systems", [])
        ],
        "ended": bool(entity.get("ended")),
        "since_cursor": str(seq),
    }
