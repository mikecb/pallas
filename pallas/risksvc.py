"""Aletheia's `risk` feed, read so that an approver sees what a gap costs
(Aletheia DESIGN 10.8; STACK 28).

Aletheia publishes three kinds of record: one per Nomos system (how many
active risks name it, their scopes, its exposure as a band, whether a
breach is open on those scopes, and `tier_evidence` where its outages point
to another criticality tier than the one asserted); one per obligation,
keyed by system and sub-control (whether any control meets it, and the band
the system's exposure would be in if the controls meeting it failed); and
one per third party, keyed by the register's own identifier (how many
active risks reach it, by naming it, through a system that depends on it or
through a third party that belongs to it, and the band of what rides on
it). Money figures come only to a reader Aletheia granted `risk-figures` as
well as `risk`.

Pallas keeps what it read as versioned records, as it keeps Nomos's results,
and shows it beside an exception: to everyone with a part in the exception,
the bands; to the decider, the governance function and audit, the figures
too, where Aletheia sent them. Pallas scores, ranks and prices nothing
(DESIGN 1): the band is Aletheia's, shown as read, and changes no rule here.
Pallas is complete without it: with nothing read, an exception shows that
nothing is known of its risk, never that there is none.

The same holds of the two things shown to the governance function (STACK
39): the systems whose outages point to another tier, on the Tiers page,
and what is at stake at a third party, on the register and where a change
to it waits to be committed. Both are Aletheia's word, shown as read."""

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
KINDS = ("system", "obligation", "third_party")
BANDS = ("low", "medium", "high", "severe")
THIRD_PARTY = "third_party:"  # before the register's identifier, in a stored id
# What is kept of a third party's record for showing, besides its figures.
AT_STAKE = (
    "band",
    "breach_open",
    "active_risks",
    "named",
    "through_systems",
    "through_subsidiaries",
    "subsidiaries",
    "scopes",
)


def _stored_id(key: dict[str, Any]) -> str:
    party = key.get("third_party")
    if party is not None:
        if not isinstance(party, str) or not party or len(key) != 1:
            raise PallasError("invalid_input", "a third party's record is keyed by it", "key")
        return THIRD_PARTY + party
    system = key.get("system_id")
    if not isinstance(system, str) or not system:
        raise PallasError("invalid_input", "a risk record is keyed by system_id", "key")
    sub = key.get("sub_control")
    return f"{system}|{sub}" if sub else system


def _known(line: dict[str, Any]) -> bool:
    """Whether a line is of a kind Pallas reads. A kind it does not know is
    passed over, as the convention asks of a reader, so that a kind Aletheia
    adds later does not stop the feed being read. A retirement carries no
    record: it is known by its key."""
    key = line.get("key") or {}
    if line.get("op") != "upsert":
        return "system_id" in key or "third_party" in key
    return (line.get("record") or {}).get("kind") in KINDS


def _check(line: dict[str, Any], where: str) -> None:
    record, key = line["record"], line.get("key") or {}
    if (record["kind"] == "third_party") != ("third_party" in key):
        raise PallasError("invalid_input", "the record's kind and its key disagree", where)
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
        count = len(body)  # a snapshot's trailer counts every line, known or not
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
            if not line.get("trailer") and line.get("op") == "upsert" and _known(line):
                _check(line, f"lines[{n}]")
        if snapshot and trailer[0].get("count") != count:
            raise PallasError("invalid_input", "the snapshot is not complete", "lines")
        last_line = body[-1] if body else {}
        body = [ln for ln in body if _known(ln)]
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
                    | _subject(line["key"])
                    | {"cursor": line["cursor"], "recorded_at": line["recorded_at"]}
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
            cursor = (trailer[0] if snapshot else last_line).get("cursor")
            last = tx.get("feed_cursor", RISK_FEED)
            if cursor and (last or {}).get("cursor") != cursor:
                ops.append(Op(op="put", kind="feed_cursor", id=RISK_FEED, data={"cursor": cursor}))
            cursor = cursor or (last or {}).get("cursor")
            result = {"read": count, **changed, "cursor": cursor}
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

    # --- shown to the governance function (STACK 30) ---------------------------------------

    def _at_stake(self, r: Reader, entity_id: str) -> dict[str, Any]:
        """What Aletheia says is at stake at a third party: the band of what
        rides on it and on the systems it serves, whether a breach is open,
        and how many active risks reach it and by which way. `known` is
        false where Aletheia has sent no record of it, which is not "no
        risk". The figures are there only where Aletheia sent them, and a
        count it did not send is absent, never nought."""
        held = r.get(KIND, THIRD_PARTY + entity_id)
        out: dict[str, Any] = {"known": held is not None}
        if held is not None:
            out |= {k: held[k] for k in AT_STAKE if k in held}
            out["figures"] = held.get("figures") or None
        return out | self._feed_health(RISK_FEED)

    def list_tier_evidence(self, principal: Principal) -> dict[str, Any]:
        """The systems whose confirmed outages point to another criticality
        tier than the one their owner asserted, as Aletheia's risk feed says
        (its DESIGN 10.10), highest asserted tier first. For the governance
        function, who own what the tiers mean, and audit; to anyone else
        there is nothing. It changes no tier and no wording: several
        systems of one tier that point the same way say something of the
        wording, which is the governance function's to change."""
        with self.store.reader() as r:
            if not {GOVERNANCE, AUDIT} & authority.roles(r, principal.id):
                return {"systems": [], **self._feed_health(RISK_FEED)}
            found = []
            for _, held in r.list(KIND):
                evidence = held.get("tier_evidence")
                if held.get("kind") != "system" or not isinstance(evidence, dict):
                    continue
                found.append(
                    {
                        "system_id": held["system_id"],
                        "name": held.get("name"),
                        **{
                            k: evidence.get(k) for k in ("asserted", "suggests", "outages", "since")
                        },
                    }
                )
        found.sort(key=lambda x: (str(x["asserted"]), str(x["suggests"]), x["system_id"]))
        return {"systems": found, **self._feed_health(RISK_FEED)}

    def risk_freshness(self) -> dict[str, Any]:
        return self._feed_health(RISK_FEED)


def _subject(key: dict[str, Any]) -> dict[str, Any]:
    """What a record is about, kept beside it."""
    if "third_party" in key:
        return {"third_party": key["third_party"]}
    return {"system_id": key["system_id"], "sub_control_id": key.get("sub_control")}


def _same(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Whether a record says nothing new: only its cursor and when it was
    recorded differ."""
    skip = ("cursor", "recorded_at")
    return {k: v for k, v in before.items() if k not in skip} == {
        k: v for k, v in after.items() if k not in skip
    }
