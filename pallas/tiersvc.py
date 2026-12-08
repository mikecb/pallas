"""The criticality tiers (DESIGN 4.4; FEEDS 4).

A system's owner asserts its tier in Nomos; what each tier means is held
here. The governance function confirms or replaces the starting wording, in
person, and every change raises the version of each tier it touches. A
change of wording changes no system's tier: Nomos asks owners to assert
again against the new version."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Any

from .authority import GOVERNANCE
from .mixin import Mixin
from .model import Op, PallasError, Principal

TIERS = ("tier_1", "tier_2", "tier_3")
KIND = "criticality_tier"
SET = "criticality_tiers_set"
FEED = "criticality-tiers"
MAX_TEXT = 2000
MAX_RULES = 10

# DESIGN 4.4's starting definitions, for the governance function to confirm
# or replace. Nothing is published until it has.
STARTING = {
    "tier_1": "Its failure or compromise would stop the company serving its customers; "
    "or breach a legal, regulatory or contractual obligation; or make the company's "
    "financial reporting unreliable; or put anyone's safety at risk.",
    "tier_2": "Its failure or compromise would seriously degrade a service or an internal "
    "function for more than a working day, or expose confidential data, without reaching "
    "any of the above.",
    "tier_3": "Its failure or compromise would do none of these.",
}
STARTING_RULES = [
    "A system takes the highest tier any one line puts it in.",
    "A system that another system of a higher tier cannot work without takes that tier.",
]


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _plain(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PallasError("invalid_input", f"{field} is required", field)
    text = " ".join(value.split())
    if len(text) > MAX_TEXT:
        raise PallasError("invalid_input", f"at most {MAX_TEXT} characters", field)
    return text


class TiersMixin(Mixin):
    """Reading, confirming and changing the tiers, and their feed."""

    def list_criticality_tiers(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> dict[str, Any]:
        """The three tiers and the wording of each, as an owner should read
        them before asserting one in Nomos. Until the governance function
        has confirmed them, the starting wording, marked unconfirmed."""
        with self.store.reader() as r:
            held = dict(r.list(KIND, as_of=as_of, known_at=known_at))
            pending = self._pending_tiers(r) if known_at is None else []
        if held:
            tiers = [held[t] for t in TIERS if t in held]
            return {"confirmed": True, "tiers": tiers, "pending": pending}
        return {
            "confirmed": False,
            "tiers": [
                {
                    "tier": t,
                    "rank": i + 1,
                    "definition": STARTING[t],
                    "rules": STARTING_RULES,
                    "version": 0,
                    "effective_from": None,
                }
                for i, t in enumerate(TIERS)
            ],
            "pending": pending,
        }

    def _pending_tiers(self, r) -> list[dict[str, Any]]:
        """Versions confirmed to take effect later."""
        today = self.store.clock()
        out = []
        for t in TIERS:
            for v in r.history(KIND, t):
                if v.data and v.data["effective_from"] > today.date().isoformat():
                    out.append(v.data)
        return out

    def set_criticality_tiers(
        self,
        principal: Principal,
        *,
        definitions: dict[str, str] | None = None,
        rules: list[str] | None = None,
        effective_from: str | None = None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """A person in the governance function confirms or changes the
        wording of the tiers. The first time, all three are confirmed at
        once; after that, only what is given changes. A change to the rules
        changes every tier, since each carries them. Human-only."""
        self._human(principal)
        rationale = self._text(rationale, "rationale")
        new_defs, rules, start = self._tier_inputs(definitions, rules, effective_from)
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"] | {"ledger_ref": [done.id]}
            self._require(tx, principal, GOVERNANCE)
            ops, changed = self._tier_ops(tx, new_defs, rules, start)
            result = {
                "changed": [{"tier": c["tier"], "version": c["version"]} for c in changed],
                "effective_from": start.isoformat(),
            }
            entry = tx.append(
                SET,
                principal,
                rationale,
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def _tier_inputs(
        self,
        definitions: dict[str, str] | None,
        rules: list[str] | None,
        effective_from: str | None,
    ) -> tuple[dict[str, str], list[str] | None, date]:
        """The wording asked for, checked: the definitions by tier, the
        rules (None to keep them) and the day it takes effect."""
        definitions = definitions or {}
        if not isinstance(definitions, dict):
            raise PallasError("invalid_input", "a definition for each tier", "definitions")
        if unknown := set(definitions) - set(TIERS):
            raise PallasError("invalid_input", f"no tier {sorted(unknown)[0]}", "definitions")
        new_defs = {t: _plain(v, f"definitions.{t}") for t, v in definitions.items()}
        if rules is not None:
            if not isinstance(rules, list) or len(rules) > MAX_RULES:
                raise PallasError("invalid_input", f"a list of at most {MAX_RULES}", "rules")
            rules = [_plain(x, "rules") for x in rules]
        today = self.store.clock().date()
        try:
            start = date.fromisoformat(effective_from) if effective_from else today
        except ValueError:
            raise PallasError("invalid_input", "a date, YYYY-MM-DD", "effective_from") from None
        if start < today:
            raise PallasError("invalid_input", "today or later", "effective_from")
        return new_defs, rules, start

    @staticmethod
    def _latest_tiers(r) -> dict[str, dict[str, Any]]:
        """The latest version of each tier confirmed, in force or not yet."""
        latest = {}
        for t in TIERS:
            versions = [v.data for v in r.history(KIND, t) if v.data]
            if versions:
                latest[t] = max(versions, key=lambda d: d["version"])
        return latest

    def _tier_ops(
        self, tx, new_defs: dict[str, str], rules: list[str] | None, start: date
    ) -> tuple[list[Op], list[dict[str, Any]]]:
        """The versions a change of wording writes, and each tier it changes
        with its wording before and after."""
        today = self.store.clock().date()
        latest = self._latest_tiers(tx)
        if not latest and set(new_defs) != set(TIERS):
            raise PallasError(
                "invalid_input",
                "the first time, confirm all three tiers' definitions",
                "definitions",
            )
        if latest and start.isoformat() < max(d["effective_from"] for d in latest.values()):
            raise PallasError(
                "invalid_input",
                "no earlier than the latest version already confirmed",
                "effective_from",
            )
        ops, changed = [], []
        for i, t in enumerate(TIERS):
            before = latest.get(t)
            after = {
                "tier": t,
                "rank": i + 1,
                "definition": new_defs.get(t) or (before or {})["definition"],
                "rules": rules
                if rules is not None
                else (before["rules"] if before else STARTING_RULES),
            }
            if before and all(after[k] == before[k] for k in ("definition", "rules")):
                continue
            after |= {
                "version": (before["version"] if before else 0) + 1,
                "effective_from": start.isoformat(),
            }
            start_at = None if start == today else datetime.combine(start, time(), UTC)
            ops.append(Op(op="put", kind=KIND, id=t, data=after, start=start_at))
            changed.append(
                {
                    "tier": t,
                    "version": after["version"],
                    "before": {k: before[k] for k in ("definition", "rules")} if before else None,
                    "after": {k: after[k] for k in ("definition", "rules")},
                }
            )
        if not ops:
            raise PallasError("invalid_input", "that changes nothing", "definitions")
        return ops, changed

    # --- the feed (FEEDS 4) ---------------------------------------------------------------

    def criticality_tiers_snapshot(
        self, as_of: datetime | None = None, known_at: datetime | None = None
    ) -> list[dict[str, Any]]:
        """The tiers in force, at a cursor. Empty until they are confirmed."""
        now = self.store.clock()
        with self.store.reader(consistent=True) as r:
            cursor = str(r.position(known_at))
            rows = r.versions(KIND, as_of=as_of, known_at=known_at)
        rows = sorted(rows, key=lambda v: v.data["rank"])
        return [
            {
                "type": "header",
                "feed": FEED,
                "schema": 1,
                "kind": "snapshot",
                "cursor": cursor,
                "as_of": (as_of or now).date().isoformat(),
                "known_at": _stamp(known_at) if known_at else None,
                "generated_at": _stamp(now),
            },
            *({"type": "record", **v.data, "since_cursor": str(v.seq)} for v in rows),
            {"type": "end", "cursor": cursor, "count": len(rows), "more": False},
        ]

    def criticality_tiers_changes(self, after: str, limit: int = 10_000) -> list[dict[str, Any]]:
        """Every change of wording after a cursor, oldest first. Tiers are
        never opened or closed, so every change is `changed`."""
        try:
            start = int(after)
        except (TypeError, ValueError):
            raise PallasError("invalid_input", "a cursor this feed gave", "after") from None
        if start < 0:
            raise PallasError("invalid_input", "a cursor this feed gave", "after")
        if not 1 <= limit <= 10_000:
            raise PallasError("invalid_input", "between 1 and 10000", "limit")
        with self.store.reader(consistent=True) as r:
            entries = r.entries_of([SET], start, limit + 1)
        body: list[dict[str, Any]] = []
        last, more = start, False
        for e in entries:
            # A change committed from a draft also closes the draft, in the
            # same entry; only the tiers' own versions are the feed's.
            ops = [op for op in e.ops if op.kind == KIND]
            if body and len(body) + len(ops) > limit:
                more = True
                break
            for op in ops:
                body.append(
                    {
                        "type": "change",
                        "cursor": str(e.seq),
                        "recorded_at": _stamp(e.recorded_at),
                        "op": "changed",
                        "record": (op.data or {}) | {"since_cursor": str(e.seq)},
                    }
                )
            last = e.seq
        header = {
            "type": "header",
            "feed": FEED,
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
