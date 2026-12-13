"""Aletheia's `risk` feed, read so that an approver sees what a gap costs
(Aletheia DESIGN 10.8; STACK 28).

Aletheia publishes two kinds of record: one per Nomos system (how many
active risks name it, their scopes, its exposure as a band, and whether a
breach is open on those scopes), and one per obligation, keyed by system and
sub-control (whether any control meets it, and the band the system's
exposure would be in if the controls meeting it failed). Money figures come
only to a reader Aletheia granted `risk-figures` as well as `risk`.

Pallas keeps what it read as versioned records, as it keeps Nomos's results,
and shows it beside an exception: to everyone with a part in the exception,
the bands; to the decider, the governance function and audit, the figures
too, where Aletheia sent them. Pallas scores, ranks and prices nothing
(DESIGN 1): the band is Aletheia's, shown as read, and changes no rule here.
Pallas is complete without it: with nothing read, an exception shows that
nothing is known of its risk, never that there is none."""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import authority
from .authority import AUDIT, GOVERNANCE
from .jobs import PLATFORM
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader

RISK_FEED = "aletheia:risk"  # where the last cursor read is kept
FEED = "risk"
FEED_VERSION = 1
KIND = "risk_view"
KINDS = ("system", "obligation")
BANDS = ("low", "medium", "high", "severe")


def _stored_id(key: dict[str, Any]) -> str:
    system = key.get("system_id")
    if not isinstance(system, str) or not system:
        raise PallasError("invalid_input", "a risk record is keyed by system_id", "key")
    sub = key.get("sub_control")
    return f"{system}|{sub}" if sub else system


def _check(record: dict[str, Any], where: str) -> None:
    if record.get("kind") not in KINDS:
        raise PallasError("invalid_input", "a risk record is a system or an obligation", where)
    for field in ("band", "band_if_failed"):
        if record.get(field) is not None and record[field] not in BANDS:
            raise PallasError("invalid_input", f"an unknown band in {field}", where)


class RiskMixin(Mixin):
    # --- reading the feed -----------------------------------------------------------------

    def risk_cursor(self) -> str | None:
        with self.store.reader() as r:
            held = r.get("feed_cursor", RISK_FEED)
        return held["cursor"] if held else None

    def sync_risk(
        self, principal: Principal, lines: list[dict[str, Any]], *, snapshot: bool
    ) -> dict[str, Any]:
        """Take lines of Aletheia's risk feed: a snapshot (ending with its
        trailer) or the changes after the cursor last read. A snapshot is the
        whole of it: a record held and not in it is ended. Applying a line
        twice changes nothing."""
        trailer = [ln for ln in lines if ln.get("trailer")]
        body = [ln for ln in lines if not ln.get("trailer")]
        if snapshot and len(trailer) != 1:
            raise PallasError("invalid_input", "a snapshot ends with one trailer line", "lines")
        for n, line in enumerate([*body, *trailer]):
            if line.get("feed") != FEED:
                raise PallasError("invalid_input", "not a line of the risk feed", f"lines[{n}]")
            if line.get("v") != FEED_VERSION:
                raise PallasError(
                    "invalid_input",
                    f"risk feed version {line.get('v')} is not one Pallas reads",
                    f"lines[{n}]",
                )
            if not line.get("trailer") and line.get("op") == "upsert":
                _check(line.get("record") or {}, f"lines[{n}]")
        if snapshot and trailer[0].get("count") != len(body):
            raise PallasError("invalid_input", "the snapshot is not complete", "lines")
        with self.store.transaction() as tx:
            if principal is not PLATFORM:
                self._require(tx, principal, GOVERNANCE)
            held = dict(tx.list(KIND))
            latest: dict[str, dict[str, Any] | None] = {}
            for line in body:
                key = _stored_id(line.get("key") or {})
                latest[key] = (
                    None
                    if line["op"] == "retire"
                    else line["record"]
                    | {
                        "system_id": line["key"]["system_id"],
                        "sub_control_id": line["key"].get("sub_control"),
                        "cursor": line["cursor"],
                        "recorded_at": line["recorded_at"],
                    }
                )
            if snapshot:
                latest |= {k: None for k in held if k not in latest}
            ops: list[Op] = []
            changed: Counter[str] = Counter()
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
            last = tx.get("feed_cursor", RISK_FEED)
            if cursor and (last or {}).get("cursor") != cursor:
                ops.append(Op(op="put", kind="feed_cursor", id=RISK_FEED, data={"cursor": cursor}))
            cursor = cursor or (last or {}).get("cursor")
            result = {"read": len(body), **changed, "cursor": cursor}
            if ops:
                tx.append(
                    "risk_read",
                    principal,
                    "Read from Aletheia's risk feed",
                    payload={"result": result},
                    ops=ops,
                )
        self.store.feed_was_read(RISK_FEED, self.store.clock(), cursor)
        return result

    # --- what is shown --------------------------------------------------------------------

    def _sees_figures(self, r: Reader, principal: Principal | None, exc: dict[str, Any]) -> bool:
        """The decider, the governance function and audit: those weighing
        the exception, not those asking for it."""
        if principal is None:
            return False
        return exc["decides"] in authority.decides_as(r, principal) or bool(
            {GOVERNANCE, AUDIT} & authority.roles(r, principal.id)
        )

    def _risk_of(
        self, r: Reader, system_id: str, sub_control_id: str, *, figures: bool
    ) -> dict[str, Any]:
        """What Aletheia says is at stake on one expected control: the
        system's band, whether a breach is open, and the band if the controls
        meeting the obligation failed. `known` is false where Aletheia has
        said nothing of the system: no risk on its register names it yet."""
        system = r.get(KIND, system_id)
        ob = r.get(KIND, f"{system_id}|{sub_control_id}")
        out: dict[str, Any] = {
            "known": system is not None,
            "band": (system or {}).get("band"),
            "active_risks": (system or {}).get("active_risks", 0),
            "breach_open": bool((system or {}).get("breach_open")),
            "met": (ob or {}).get("met"),
            "band_if_failed": (ob or {}).get("band_if_failed"),
            **self._feed_health(RISK_FEED),
        }
        if figures:
            held = {
                **((system or {}).get("figures") or {}),
                **((ob or {}).get("figures") or {}),
            }
            out["figures"] = held or None
        return out

    def _with_risk(
        self, r: Reader, principal: Principal | None, exc: dict[str, Any]
    ) -> dict[str, Any]:
        return exc | {
            "risk": self._risk_of(
                r,
                exc["system_id"],
                exc["sub_control_id"],
                figures=self._sees_figures(r, principal, exc),
            )
        }

    def risk_freshness(self) -> dict[str, Any]:
        return self._feed_health(RISK_FEED)


def _same(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether a record says nothing new: only its cursor and when it was
    recorded differ."""
    skip = ("cursor", "recorded_at")
    return {k: v for k, v in before.items() if k not in skip} == {
        k: v for k, v in after.items() if k not in skip
    }
