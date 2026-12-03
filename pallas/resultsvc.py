"""Control results read back from Nomos (DESIGN 8.3; STACK 4.3, 5.4).

Nomos checks each expected sub-control on each system and publishes the
result. Pallas reads the feed and keeps what it read, as versioned records,
so that a result can be cited as of any date. Results are read and cited,
never owned: derivation takes nothing from them, and Pallas is complete
without them, every result then being `absent`.

A deviation under an exception Pallas granted is shown as `excepted`. A
common control's result for a system is the worst of its expected
sub-controls' results, computed on read."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from .authority import GOVERNANCE
from .jobs import PLATFORM
from .model import Op, PallasError, Principal

RESULTS_FEED = "nomos:control-results"  # where the last cursor read is kept
FEED = "control-results"
FEED_VERSION = 1
KIND = "control_result"
# From worst to best (DESIGN 8.3). `absent`, no result read at all, sits with
# `unbound`: nothing is known to be checked.
ORDER = ("deviates", "unbound", "absent", "unknown", "partial", "conforms")
RESULTS = set(ORDER) | {"excepted"}
# Results read longer ago than this are marked stale (TOOLS 1).
STALE_AFTER = timedelta(hours=2)


def worst(values: list[str]) -> str:
    """The roll-up of several results: the worst, an excepted deviation
    counting as the deviation it is."""
    ranks = [ORDER.index("deviates" if v == "excepted" else v) for v in values]
    return ORDER[min(ranks)] if ranks else "absent"


def shown(record: dict[str, Any] | None, exception: dict[str, Any] | None) -> str:
    """What a person is shown for one expected control."""
    if record is None:
        return "absent"
    if record["result"] == "deviates" and exception:
        return "excepted"
    return record["result"]


class ResultsMixin:
    # --- reading the feed -----------------------------------------------------------------

    def results_cursor(self) -> str | None:
        with self.store.reader() as r:
            held = r.get("feed_cursor", RESULTS_FEED)
        return held["cursor"] if held else None

    def sync_control_results(
        self, principal: Principal, lines: list[dict[str, Any]], *, snapshot: bool
    ) -> dict[str, Any]:
        """Take lines of Nomos's control-results feed: a snapshot (ending
        with its trailer) or the changes after the cursor last read. A
        snapshot is the whole of it: a result held and not in it is ended.
        Applying a line twice changes nothing."""
        trailer = [ln for ln in lines if ln.get("trailer")]
        body = [ln for ln in lines if not ln.get("trailer")]
        if snapshot and len(trailer) != 1:
            raise PallasError("invalid_input", "a snapshot ends with one trailer line", "lines")
        for n, line in enumerate([*body, *trailer]):
            if line.get("feed") != FEED:
                raise PallasError(
                    "invalid_input", "not a line of the control-results feed", f"lines[{n}]"
                )
            if line.get("v") != FEED_VERSION:
                raise PallasError(
                    "invalid_input",
                    f"control-results feed version {line.get('v')} is not one Pallas reads",
                    f"lines[{n}]",
                )
            if not line.get("trailer") and line["record"].get("result") not in ORDER:
                raise PallasError("invalid_input", "an unknown result", f"lines[{n}]")
        if snapshot and trailer[0].get("count") != len(body):
            raise PallasError("invalid_input", "the snapshot is not complete", "lines")
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            held = dict(tx.list(KIND))
            latest: dict[str, dict[str, Any] | None] = {}
            for line in body:
                key = f"{line['key']['system']}|{line['key']['sub_control']}"
                latest[key] = (
                    None
                    if line["op"] == "retire"
                    else line["record"]
                    | {
                        "system_id": line["key"]["system"],
                        "sub_control_id": line["key"]["sub_control"],
                        "cursor": line["cursor"],
                        "recorded_at": line["recorded_at"],
                    }
                )
            if snapshot:
                latest |= {k: None for k in held if k not in latest}
            ops: list[Op] = []
            changed = Counter()
            for key, record in latest.items():
                before = held.get(key)
                if record is None:
                    if before is not None:
                        ops.append(Op(op="end", kind=KIND, id=key))
                        changed["ended"] += 1
                    continue
                if before and _same(before, record):
                    continue
                ops.append(Op(op="put", kind=KIND, id=key, data=record))
                changed["new" if before is None else "changed"] += 1
            cursor = (trailer[0] if snapshot else (body[-1] if body else {})).get("cursor")
            last = tx.get("feed_cursor", RESULTS_FEED)
            if cursor and (last or {}).get("cursor") != cursor:
                ops.append(
                    Op(op="put", kind="feed_cursor", id=RESULTS_FEED, data={"cursor": cursor})
                )
            cursor = cursor or (last or {}).get("cursor")
            result = {"read": len(body), **changed, "cursor": cursor}
            if ops:
                tx.append(
                    "control_results_read",
                    principal,
                    "Read from Nomos's control-results feed",
                    payload={"result": result},
                    ops=ops,
                )
        self.store.feed_was_read(RESULTS_FEED, self.store.clock(), cursor)
        return result

    # --- what is shown --------------------------------------------------------------------

    def _results(self, r, system_ids: list[str] | None, as_of=None) -> dict[str, dict[str, Any]]:
        if system_ids is not None and len(system_ids) == 1:
            rows = r.list(KIND, where={"system_id": system_ids[0]}, as_of=as_of)
        else:
            rows = r.list(KIND, as_of=as_of)
        return dict(rows)

    def _freshness(self) -> dict[str, Any]:
        read_at = self.store.feed_read_at(RESULTS_FEED)
        return {
            "feed_read_at": read_at and read_at.isoformat(),
            "stale": read_at is None or self.store.clock() - read_at > STALE_AFTER,
        }

    @staticmethod
    def _result_of(record: dict[str, Any] | None, row: dict[str, Any]) -> dict[str, Any]:
        """The short form shown beside an expected control (TOOLS 3.1)."""
        value = shown(record, row.get("exception"))
        if record is None:
            return {"value": value}
        return {
            "value": value,
            "since": record.get("since"),
            "evaluated_at": record.get("evaluated_at"),
        }

    def get_control_results(
        self,
        *,
        system_id: str | None = None,
        sub_control_id: str | None = None,
        common_control_id: str | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, Any]:
        """Results read from Nomos for what is expected: for a system, a
        sub-control, or a common control rolled up per system. Each with
        what was observed, when, by which source, and how recently the feed
        was read."""
        if not (system_id or sub_control_id or common_control_id):
            raise PallasError(
                "invalid_input", "give a system, a sub-control or a common control", "system_id"
            )
        with self.store.reader() as r:
            rows = self._held(r, [system_id] if system_id else None, as_of)
            results = self._results(r, [system_id] if system_id else None, as_of)
        items = []
        for key, row in sorted(rows.items()):
            if sub_control_id and row["sub_control"]["id"] != sub_control_id:
                continue
            if common_control_id and row["common_control"]["id"] != common_control_id:
                continue
            record = results.get(key)
            item = {
                "system_id": row["system_id"],
                "sub_control_id": row["sub_control"]["id"],
                "common_control_id": row["common_control"]["id"],
                "result": shown(record, row.get("exception")),
                "exception_id": (row.get("exception") or {}).get("id"),
            }
            if record is not None:
                item |= {
                    k: record.get(k)
                    for k in (
                        "since",
                        "evaluated_at",
                        "bindings",
                        "coverage",
                        "evidence",
                        "unbound_reason",
                        "unbound_classes",
                    )
                } | {"nomos_exception": record.get("exception"), "cursor": record["cursor"]}
            items.append(item)
        out: dict[str, Any] = {
            "items": items,
            "counts": _counts(i["result"] for i in items),
            **self._freshness(),
        }
        if common_control_id:
            out["rolled_up"] = _roll_up(items)
        return out

    def _results_summary(self, r, system_id: str, as_of=None) -> dict[str, Any]:
        """Counts by result for one system, and each common control rolled up."""
        rows = self._held(r, [system_id], as_of)
        results = self._results(r, [system_id], as_of)
        items = [
            {
                "system_id": system_id,
                "common_control_id": row["common_control"]["id"],
                "result": shown(results.get(key), row.get("exception")),
            }
            for key, row in rows.items()
        ]
        return {
            "counts": _counts(i["result"] for i in items),
            "by_common_control": {x["common_control_id"]: x["result"] for x in _roll_up(items)},
        }


def _same(before: dict[str, Any], after: dict[str, Any]) -> bool:
    skip = ("cursor", "recorded_at", "evaluated_at")
    return {k: v for k, v in before.items() if k not in skip} == {
        k: v for k, v in after.items() if k not in skip
    }


def _counts(values) -> dict[str, int]:
    seen = Counter(values)
    return {v: seen.get(v, 0) for v in (*ORDER, "excepted")}


def _roll_up(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each common control on each system: the worst of its sub-controls,
    and how many of its deviations are excepted (DESIGN 8.3)."""
    groups: dict[tuple[str, str], list[str]] = {}
    for i in items:
        groups.setdefault((i["system_id"], i["common_control_id"]), []).append(i["result"])
    return [
        {
            "system_id": s,
            "common_control_id": c,
            "result": worst(values),
            "sub_controls": len(values),
            "excepted": values.count("excepted"),
        }
        for (s, c), values in sorted(groups.items())
    ]
