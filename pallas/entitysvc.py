"""Legal entities, and which entity operates each system (DESIGN 4.5).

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
from typing import Any, cast

from . import authority, scoping
from .authority import AUDIT, DECIDED_BY_GOVERNANCE, GOVERNANCE
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .scoping import RESULT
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


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _fact_value(name: str, value: Any) -> Any:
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

    def list_entities(self, principal: Principal) -> list[dict[str, Any]]:
        """The legal entities, the facts held about each, the systems each
        operates, and the links still waiting to be decided. For the
        governance function and audit; to anyone else there is nothing."""
        with self.store.reader() as r:
            if not self._sees_entities(r, principal):
                raise PallasError("not_found", "nothing here that you may see")
            links = r.list("entity_link")
            waiting = [
                (pid, p)
                for pid, p in r.list("proposal", where={"state": "open"})
                if p["change"]["type"] == "link_entity"
            ]
            return [
                {
                    "id": eid,
                    **entity,
                    "systems": sorted(s for s, link in links if link["entity_id"] == eid),
                    "proposed_systems": [
                        {"system_id": p["change"]["system_id"], "proposal_id": pid}
                        for pid, p in waiting
                        if p["change"]["entity_id"] == eid
                    ],
                }
                for eid, entity in r.list("entity")
            ]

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
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare a new legal entity (give `key` and `name`) or a change to
        one (give `entity_id`), for a person in the governance function to
        commit. Shows each fact before and after and the systems the entity
        operates. Nothing changes until it is committed."""
        rationale = self._text(rationale, "rationale")
        set_facts, remove_facts = set_facts or {}, remove_facts or []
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
                before: dict[str, Any] = {"name": None, "parent_id": None, "facts": {}}
                name, basis = self._text(name or "", "name"), None
            else:
                before = self._entity(tx, entity_id)
                basis = _digest(before)
                if not (name or parent_id or set_facts or remove_facts):
                    raise PallasError("invalid_input", "say what is to change")
            if parent_id is not None:
                self._entity(tx, parent_id)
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
                "set_facts": {f["fact"]: f["after"] for f in facts if f["fact"] in set_facts},
                "remove_facts": sorted(remove_facts),
            }
            systems = sorted(
                s for s, link in tx.list("entity_link") if link["entity_id"] == entity_id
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
                    "name": {"before": before["name"], "after": name or before["name"]},
                    "parent_id": {
                        "before": before.get("parent_id"),
                        "after": parent_id or before.get("parent_id"),
                    },
                    "facts": facts,
                    "systems_operated": systems,
                    **self._entity_effect(tx, entity_id, before, facts),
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
        self, r: Reader, entity_id: str, before: dict[str, Any], facts: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Every scoping rule that reads a changed fact, and what it would then
        decide for each system the entity operates (DESIGN 4.5)."""
        changed = {f"entity.{f['fact']}" for f in facts}
        reading = [
            (rid, rule)
            for rid, rule in r.list("scoping_rule")
            if changed & set(scoping.validate(rule["condition"]))
        ]
        after_facts = {k: v for k, v in before["facts"].items()}
        for f in facts:
            if f["after"] is None:
                after_facts.pop(f["fact"], None)
            else:
                after_facts[f["fact"]] = {"value": f["after"]}
        now = {"id": entity_id, **before}
        then = {"id": entity_id, **before, "facts": after_facts}
        effect = []
        for sid, link in r.list("entity_link"):
            system = r.get("system", sid)
            if link["entity_id"] != entity_id or system is None:
                continue
            for rid, rule in reading:
                was = scoping.evaluate(rule["condition"], system, now).value
                will = scoping.evaluate(rule["condition"], system, then).value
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
        """Drafted changes waiting for a person in the governance function."""
        with self.store.reader() as r:
            if GOVERNANCE not in authority.roles(r, principal.id):
                return []
            return [
                {
                    "id": cid,
                    **c,
                    "stale": c["basis"] != self._basis(r, c["entity_id"]),
                }
                for cid, c in r.list("entity_change", where={"state": "pending"})
            ]

    @staticmethod
    def _basis(r: Reader, entity_id: str) -> str | None:
        entity = r.get("entity", entity_id)
        return None if entity is None else _digest(entity)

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
            entity = tx.get("entity", eid) or {"name": None, "parent_id": None, "facts": {}}
            facts = {k: v for k, v in entity["facts"].items() if k not in change["remove_facts"]}
            for fact, value in change["set_facts"].items():
                facts[fact] = {"value": value, "reasoning": c["rationale"], "set_by": principal.id}
            after = {
                "name": change["name"] or entity["name"],
                "parent_id": change["parent_id"] or entity.get("parent_id"),
                "facts": facts,
            }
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

    def _entity_change_ops(self, tx, change: dict[str, Any]) -> list[Op] | None:
        if change["type"] != "link_entity":
            return None
        if tx.get("entity", change["entity_id"]) is None:
            raise PallasError("not_found", f"no legal entity {change['entity_id']}")
        link = {k: change[k] for k in ("system_id", "entity_id", "evidence")}
        return [Op(op="put", kind="entity_link", id=change["system_id"], data=link)]
