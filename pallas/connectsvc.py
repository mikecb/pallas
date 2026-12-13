"""Connections outside the company that Nomos found and no recorded supplier
accounts for (DESIGN 4.7; STACK 29).

Mike's rule (2026-12-10): a system with no recorded supplier is unknown, not
out of scope, and any unknown connection found must be investigated and made
known. Nomos's discovery agent, or a person, reports such a connection, and
Nomos publishes it on its `inventory-changes` feed as
`dependency.external_added` (Nomos FEEDS 6, STACK 112). Pallas reads those
events, and only those, and keeps each as a connection for the governance
function to settle:

- **linked**: a link from the system to a third party in the register,
  proposed with `propose_third_party_link` naming the connection, is decided
  and applied;
- **dismissed**: the governance function says, in person, that it is not a
  connection to a third party;
- **gone**: Nomos says the system no longer names it, before it was settled.

An open connection is waiting on the governance function (`list_my_actions`,
`connections_to_make_known`) until it is settled. Who the third party is,
is never taken from Nomos: the provider and service it sends are a
reporter's reading of what the estate wrote, kept as hints."""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import authority
from .authority import AUDIT, GOVERNANCE
from .jobs import PLATFORM
from .mixin import Mixin
from .model import Op, PallasError, Principal

CHANGES_FEED = "nomos:inventory-changes"  # where the last cursor read is kept
FEED = "inventory-changes"
FEED_VERSION = 1
KIND = "external_connection"
ADDED, REMOVED = "dependency.external_added", "dependency.external_removed"
STATES = ("open", "linked", "dismissed", "gone")
HINT = 512  # characters kept of each hint


def _hint(value: Any) -> str | None:
    return value[:HINT] if isinstance(value, str) and value.strip() else None


class ConnectionsMixin(Mixin):
    # --- reading the feed -----------------------------------------------------------------

    def connections_cursor(self) -> str | None:
        with self.store.reader() as r:
            held = r.get("feed_cursor", CHANGES_FEED)
        return held["cursor"] if held else None

    def sync_connections(
        self, principal: Principal, lines: list[dict[str, Any]], *, snapshot: bool
    ) -> dict[str, Any]:
        """Take lines of Nomos's inventory-changes feed: its snapshot (the
        events of the last 90 days) or the changes after the cursor last
        read. Only dependency events are kept; every other event is passed
        over. An event is never undone by its absence, so a snapshot ends
        nothing. Applying a line twice changes nothing."""
        trailer = [ln for ln in lines if ln.get("trailer")]
        body = [ln for ln in lines if not ln.get("trailer")]
        if snapshot and len(trailer) != 1:
            raise PallasError("invalid_input", "a snapshot ends with one trailer line", "lines")
        for n, line in enumerate([*body, *trailer]):
            if line.get("feed") != FEED:
                raise PallasError(
                    "invalid_input", "not a line of the inventory-changes feed", f"lines[{n}]"
                )
            if line.get("v") != FEED_VERSION:
                raise PallasError(
                    "invalid_input",
                    f"inventory-changes feed version {line.get('v')} is not one Pallas reads",
                    f"lines[{n}]",
                )
        if snapshot and trailer[0].get("count") != len(body):
            raise PallasError("invalid_input", "the snapshot is not complete", "lines")
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            held: dict[str, dict[str, Any]] = dict(tx.list(KIND))
            changed: Counter[str] = Counter()
            touched: dict[str, dict[str, Any]] = {}
            for line in sorted(body, key=lambda ln: int(ln.get("cursor") or 0)):
                record = line.get("record") or {}
                kind = record.get("type")
                if line.get("op") != "upsert" or kind not in (ADDED, REMOVED):
                    continue
                subject = record.get("subject") or {}
                cid = subject.get("connection")
                system_id = record.get("system")
                if not (isinstance(cid, str) and cid and isinstance(system_id, str)):
                    changed["unreadable"] += 1
                    continue
                before = touched.get(cid) or held.get(cid)
                if kind == ADDED:
                    if before is not None:
                        continue
                    touched[cid] = {
                        "system_id": system_id,
                        "reference": _hint(subject.get("label")) or "",
                        "lead": _hint(subject.get("item")),
                        "provider_hint": _hint(record.get("provider_hint")),
                        "service_hint": _hint(record.get("service_hint")),
                        "why": _hint(record.get("why")),
                        "reported_by": _hint(record.get("reported_by")),
                        "event": (line.get("key") or {}).get("event"),
                        "reported_at": line.get("effective_at"),
                        "state": "open",
                    }
                    changed["new"] += 1
                elif before is not None and not before.get("gone_at"):
                    after = before | {"gone_at": line.get("effective_at"),
                                      "gone_why": _hint(record.get("why"))}  # fmt: skip
                    if before["state"] == "open":
                        after["state"] = "gone"
                        changed["gone"] += 1
                    touched[cid] = after
            ops = [Op(op="put", kind=KIND, id=cid, data=data) for cid, data in touched.items()]
            cursor = (trailer[0] if snapshot else (body[-1] if body else {})).get("cursor")
            last = tx.get("feed_cursor", CHANGES_FEED)
            if cursor and (last or {}).get("cursor") != cursor:
                ops.append(
                    Op(op="put", kind="feed_cursor", id=CHANGES_FEED, data={"cursor": cursor})
                )
            cursor = cursor or (last or {}).get("cursor")
            result = {"read": len(body), **changed, "cursor": cursor}
            if ops:
                tx.append(
                    "connections_read",
                    principal,
                    "Read connections outside the company from Nomos's inventory-changes feed",
                    payload={"result": result},
                    ops=ops,
                )
        self.store.feed_was_read(CHANGES_FEED, self.store.clock(), cursor)
        return result

    # --- what is shown and settled ---------------------------------------------------------

    @staticmethod
    def _sees_connections(r, principal: Principal) -> bool:
        return bool({GOVERNANCE, AUDIT} & authority.roles(r, principal.id))

    def list_connections(
        self, principal: Principal, *, state: str | None = "open", system_id: str | None = None
    ) -> list[dict[str, Any]]:
        """The connections outside the company Nomos reported, by state and
        system, open ones by default. For the governance function and audit."""
        if state is not None and state not in STATES:
            raise PallasError("invalid_input", ", ".join(STATES), "state")
        with self.store.reader() as r:
            if not self._sees_connections(r, principal):
                raise PallasError("not_found", "nothing here that you may see")
            where = {k: v for k, v in (("state", state), ("system_id", system_id)) if v}
            out = []
            for cid, c in r.list(KIND, where=where or None):
                system = r.get("system", c["system_id"]) or {}
                out.append(
                    {
                        "id": cid,
                        **c,
                        "system_name": system.get("name"),
                        "known_system": bool(system),
                    }  # fmt: skip
                )
            return sorted(out, key=lambda x: (x.get("reported_at") or "", x["id"]))

    def dismiss_connection(
        self, principal: Principal, connection_id: str, *, rationale: str, idempotency_key: str
    ) -> dict[str, Any]:
        """As the governance function, in person: this is not a connection to
        a third party. It stays recorded, dismissed, with why."""
        rationale = self._text(rationale, "rationale")
        authority.require_person(principal)
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            held = tx.get(KIND, connection_id)
            if held is None:
                raise PallasError("not_found", f"no connection {connection_id}")
            if held["state"] != "open":
                raise PallasError("conflict", f"it is {held['state']}")
            after = held | {"state": "dismissed", "settled_by": principal.id,
                            "settled_why": rationale}  # fmt: skip
            result = {"id": connection_id, **after}
            entry = tx.append(
                "connection_dismissed",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=KIND, id=connection_id, data=after)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def _connection_for_link(self, tx, connection_id: str, system_id: str) -> dict[str, Any]:
        held = tx.get(KIND, connection_id)
        if held is None:
            raise PallasError("not_found", f"no connection {connection_id}", "connection_id")
        if held["system_id"] != system_id:
            raise PallasError(
                "invalid_input", f"{connection_id} is from {held['system_id']}", "connection_id"
            )
        if held["state"] != "open":
            raise PallasError("conflict", f"{connection_id} is {held['state']}")
        return held

    def _connection_linked_ops(self, tx, change: dict[str, Any]) -> list[Op]:
        """When a link naming a connection is applied, the connection is
        settled by it. One settled meanwhile is left as it is."""
        cid = change.get("connection_id")
        if not isinstance(cid, str):
            return []
        held = tx.get(KIND, cid)
        if held is None or held["state"] != "open" or change["end"]:
            return []
        after = held | {"state": "linked", "entity_id": change["entity_id"],
                        "settled_why": change["evidence"]}  # fmt: skip
        return [Op(op="put", kind=KIND, id=cid, data=after)]

    def _connection_actions(self, principal: Principal) -> dict[str, list[dict[str, Any]]]:
        """For list_my_actions: to the governance function, every connection
        still to be made known."""
        with self.store.reader() as r:
            if GOVERNANCE not in authority.roles(r, principal.id):
                return {}
        return {
            "connections_to_make_known": [
                {
                    k: c.get(k)
                    for k in (
                        "id",
                        "system_id",
                        "system_name",
                        "reference",
                        "provider_hint",
                        "service_hint",
                        "reported_at",
                    )
                }
                for c in self.list_connections(principal)
            ]  # fmt: skip
        }
