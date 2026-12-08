"""Drafts of the two human-only acts that had none: a role grant and the
tiers' wording (STACK 24).

An agent acting for someone in the governance function prepares either,
with what it would change worked out; a person in the governance function
commits it in the web view, signed in within the last few minutes. The
draft carries the state it was worked out against, and cannot be committed
once that has changed."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import authority
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE, ROLES
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import new_id
from .tiersvc import SET as TIERS_SET

GRANT = "role_grant_draft"
TIERS = "tiers_draft"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class GrantDraftsMixin(Mixin):
    """Role grants and tier wording, drafted by anyone in governance and
    committed by a person."""

    # --- role grants --------------------------------------------------------

    def draft_role_grant(
        self,
        principal: Principal,
        person: str,
        role: str,
        *,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare giving `person` a role, for a person in the governance
        function to commit. Shows the roles they hold now and after."""
        rationale = self._text(rationale, "rationale")
        person = self._text(person, "person")
        if role not in ROLES:
            raise PallasError("invalid_input", f"no such role; one of {sorted(ROLES)}", "role")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            held = sorted(authority.roles(tx, person) & ROLES)
            if role in held:
                raise PallasError("conflict", f"{person} already holds {role}", "role")
            gid = new_id("rgd")
            draft = {
                "state": "pending",
                "for": DECIDED_BY_GOVERNANCE,
                "drafted_by": principal.id,
                "person": person,
                "role": role,
                "rationale": rationale,
                "shows": {"roles_before": held, "roles_after": sorted({*held, role})},
            }
            result = {
                "role_grant_id": gid,
                "link": approval_link("role_grant", gid),
                **draft,
            }
            entry = tx.append(
                "role_grant_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=GRANT, id=gid, data=draft)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def list_role_grant_drafts(self, principal: Principal) -> list[dict[str, Any]]:
        """Drafted role grants waiting for a person in the governance function."""
        with self.store.reader() as r:
            if GOVERNANCE not in authority.roles(r, principal.id):
                return []
            return [
                {"id": gid, **g, "stale": g["role"] in authority.roles(r, g["person"])}
                for gid, g in r.list(GRANT, where={"state": "pending"})
            ]

    def _pending(self, tx, principal: Principal, kind: str, item_id: str) -> dict[str, Any]:
        self._human(principal)
        self._require(tx, principal, GOVERNANCE)
        d = tx.get(kind, item_id)
        if d is None:
            raise PallasError("not_found", f"no draft {item_id}")
        if d["state"] != "pending":
            raise PallasError("conflict", f"already {d['state']}")
        return d

    def commit_role_grant(self, principal: Principal, grant_id: str) -> dict[str, Any]:
        """A person in the governance function gives the drafted role.
        Human-only, like `grant_role`."""
        with self.store.transaction() as tx:
            g = self._pending(tx, principal, GRANT, grant_id)
            if g["role"] in authority.roles(tx, g["person"]):
                raise PallasError("stale_draft", f"{g['person']} already holds {g['role']}")
            roles = sorted(authority.roles(tx, g["person"]) & ROLES | {g["role"]})
            result = {
                "role_grant_id": grant_id,
                "person": g["person"],
                "roles": roles,
                "state": "committed",
            }
            entry = tx.append(
                "role_granted",
                principal,
                g["rationale"],
                payload={"result": result},
                ops=[
                    self._grant(g["person"], g["role"]),
                    Op(op="put", kind=GRANT, id=grant_id, data=g | {"state": "committed"}),
                ],
            )
        return result | {"ledger_ref": [entry.id]}

    def decline_role_grant(self, principal: Principal, grant_id: str) -> dict[str, Any]:
        """A person in the governance function declines a drafted grant."""
        with self.store.transaction() as tx:
            g = self._pending(tx, principal, GRANT, grant_id)
            result = {"role_grant_id": grant_id, "state": "declined"}
            entry = tx.append(
                "role_grant_declined",
                principal,
                f"Declined {grant_id}",
                payload={"result": result},
                ops=[Op(op="put", kind=GRANT, id=grant_id, data=g | {"state": "declined"})],
            )
        return result | {"ledger_ref": [entry.id]}

    # --- the tiers' wording -------------------------------------------------

    def draft_tiers(
        self,
        principal: Principal,
        *,
        definitions: dict[str, str] | None = None,
        rules: list[str] | None = None,
        effective_from: str | None = None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Prepare confirming or changing the tiers' wording, for a person in
        the governance function to commit. The same checks as
        `set_criticality_tiers`; shows each tier's wording before and after."""
        rationale = self._text(rationale, "rationale")
        new_defs, rules, start = self._tier_inputs(definitions, rules, effective_from)
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            _, changed = self._tier_ops(tx, new_defs, rules, start)
            tid = new_id("tdr")
            draft = {
                "state": "pending",
                "for": DECIDED_BY_GOVERNANCE,
                "drafted_by": principal.id,
                "basis": _digest(self._latest_tiers(tx)),
                "change": {
                    "definitions": new_defs,
                    "rules": rules,
                    "effective_from": start.isoformat(),
                },
                "rationale": rationale,
                "shows": {"effective_from": start.isoformat(), "tiers": changed},
            }
            result = {"tiers_draft_id": tid, "link": approval_link("tiers", tid), **draft}
            entry = tx.append(
                "tiers_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=TIERS, id=tid, data=draft)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def list_tier_drafts(self, principal: Principal) -> list[dict[str, Any]]:
        """Drafted wording waiting for a person in the governance function."""
        with self.store.reader() as r:
            if GOVERNANCE not in authority.roles(r, principal.id):
                return []
            basis = _digest(self._latest_tiers(r))
            return [
                {"id": tid, **t, "stale": t["basis"] != basis}
                for tid, t in r.list(TIERS, where={"state": "pending"})
            ]

    def commit_tiers(self, principal: Principal, draft_id: str) -> dict[str, Any]:
        """A person in the governance function makes drafted wording true.
        Human-only, like `set_criticality_tiers`, and written as the same
        change, so the tiers' feed carries it."""
        with self.store.transaction() as tx:
            t = self._pending(tx, principal, TIERS, draft_id)
            if t["basis"] != _digest(self._latest_tiers(tx)):
                raise PallasError("stale_draft", "the tiers changed since this was drafted")
            c = t["change"]
            new_defs, rules, start = self._tier_inputs(
                c["definitions"], c["rules"], c["effective_from"]
            )
            ops, changed = self._tier_ops(tx, new_defs, rules, start)
            result = {
                "tiers_draft_id": draft_id,
                "changed": [{"tier": x["tier"], "version": x["version"]} for x in changed],
                "effective_from": start.isoformat(),
                "state": "committed",
            }
            entry = tx.append(
                TIERS_SET,
                principal,
                t["rationale"],
                payload={"result": result},
                ops=[
                    *ops,
                    Op(op="put", kind=TIERS, id=draft_id, data=t | {"state": "committed"}),
                ],
            )
        return result | {"ledger_ref": [entry.id]}

    def decline_tiers(self, principal: Principal, draft_id: str) -> dict[str, Any]:
        """A person in the governance function declines drafted wording."""
        with self.store.transaction() as tx:
            t = self._pending(tx, principal, TIERS, draft_id)
            result = {"tiers_draft_id": draft_id, "state": "declined"}
            entry = tx.append(
                "tiers_draft_declined",
                principal,
                f"Declined {draft_id}",
                payload={"result": result},
                ops=[Op(op="put", kind=TIERS, id=draft_id, data=t | {"state": "declined"})],
            )
        return result | {"ledger_ref": [entry.id]}
