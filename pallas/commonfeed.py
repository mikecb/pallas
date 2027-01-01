"""Pallas's feeds in the family's common line (FEED-CONVENTION v0.3, FEEDS
1.8): served under `/feeds/v1/{feed}` as schema 2.

Each feed's own code builds its schema-1 lines (a header, `type: record` or
`type: change` lines, and an end line). This module rewrites those lines into
the common one: `{feed, v, cursor, op, recorded_at, effective_at, key,
record}`, ending with a trailer. The records are the same records; only the
envelope differs, so the two schemas can never disagree about content.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

SCHEMA = 2

# What identifies a record within each feed (FEEDS 2 to 5).
KEYS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "expected-controls": lambda r: {
        "system_id": r["system_id"],
        "sub_control_id": r["sub_control"]["id"],
    },
    "acknowledgements": lambda r: {
        "email": r["person"]["email"],
        "document_id": r["document_id"],
    },
    "criticality-tiers": lambda r: {"tier": r["tier"]},
    "third-parties": lambda r: {"third_party": r["third_party"]},
    "agent-work": lambda r: {"kind": r["kind"], "id": r["id"]},
}

# Where a feed's records are stored, for the feeds whose schema-1 change log
# ends a record by its key alone: the kind, and the id made from the key.
STORED = {"expected-controls": "expected_control", "acknowledgements": "acknowledgement_row"}


def stored_id(feed: str, key: dict[str, Any]) -> str:
    """The stored id of the record a key names (see STORED)."""
    if feed == "expected-controls":
        return f"{key['system_id']}|{key['sub_control_id']}"
    if feed == "acknowledgements":
        return f"{key['email']}|{key['document_id']}"
    raise KeyError(feed)


# The schema-1 ops that end a record. Everything else replaces it.
ENDING = {"closed", "ended"}


def _stamp(at: datetime | None) -> str | None:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z") if at else None


def _record(line: dict[str, Any]) -> dict[str, Any]:
    """A schema-1 record without the parts the common line carries itself."""
    return {k: v for k, v in line.items() if k not in ("type", "since_cursor")}


def snapshot(
    feed: str,
    lines: list[dict[str, Any]],
    recorded: Callable[[list[int]], dict[int, datetime]],
) -> list[dict[str, Any]]:
    """A schema-1 snapshot as common lines. `recorded` gives, for ledger
    positions, when each was written. A record that states no position of
    its own (a derived one) takes the snapshot's cursor."""
    end = lines[-1]
    cursor = str(end["cursor"])
    records = [x for x in lines if x.get("type") == "record"]
    seqs = sorted({int(x.get("since_cursor") or cursor) for x in records} | {int(cursor)})
    when = recorded(seqs)
    out = []
    for x in records:
        at = str(x.get("since_cursor") or cursor)
        stamp = _stamp(when.get(int(at)))
        out.append(
            {
                "feed": feed,
                "v": SCHEMA,
                "cursor": at,
                "op": "upsert",
                "recorded_at": stamp,
                "effective_at": stamp,
                "key": KEYS[feed](x),
                "record": _record(x),
            }
        )
    trailer = {"feed": feed, "v": SCHEMA, "trailer": True, "cursor": cursor}
    return [*out, trailer | {"count": len(out), "more": False}]


def changes(
    feed: str,
    lines: list[dict[str, Any]],
    last_record: Callable[[dict[str, Any], int], dict[str, Any] | None],
) -> list[dict[str, Any]]:
    """A schema-1 change log as common lines. A line that ends a record and
    carries only its key is given the record as it last stood, from
    `last_record(key, cursor)`, as the convention's `retire` repeats it."""
    end = lines[-1]
    out = []
    for x in lines:
        if x.get("type") != "change":
            continue
        ending = x["op"] in ENDING
        if x.get("record") is not None:
            record = _record(x["record"])
            key = KEYS[feed](record)
        else:
            key = dict(x["key"])
            record = last_record(key, int(x["cursor"])) or {}
            record = _record(record)
        if "effective_to" in x:
            record = record | {"effective_to": x["effective_to"]}
        out.append(
            {
                "feed": feed,
                "v": SCHEMA,
                "cursor": str(x["cursor"]),
                "op": "retire" if ending else "upsert",
                "recorded_at": x["recorded_at"],
                "effective_at": x["recorded_at"],
                "key": key,
                "record": record,
                **({"cause": x["cause"]} if "cause" in x else {}),
            }
        )
    trailer = {"feed": feed, "v": SCHEMA, "trailer": True, "cursor": str(end["cursor"])}
    return [*out, trailer | {"count": len(out), "more": bool(end.get("more"))}]
