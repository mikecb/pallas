"""Exceptions: an approved, time-limited departure from one expected control
for one system (DESIGN 5.4, TOOLS 2.6, 3.5).

A system's owner, or their agent, asks. The control's owner decides, never
the requester: where one person owns both, the governance function decides.
Their agent drafts the decision (grant, shorten or refuse) and they commit
it in person, since granting is human-only (DESIGN 7.3).

An exception does not remove the expected control. It is written on the
expected-control row, so the feed carries the control marked as excepted,
and it lapses on its own the day after its end date. Nothing about an
exception is shown to anyone without a part in it, beyond its identifier and
end date.

Beside each exception is what Aletheia's risk feed says is at stake on the
control (`risk`, from `RiskMixin`): the bands to all with a part in it, the
money figures only to those deciding or overseeing it."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from . import authority
from .authority import AUDIT, DECIDED_BY_GOVERNANCE, GOVERNANCE
from .jobs import PLATFORM
from .links import approval_link
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, new_id

# The longest an exception may run, from the day it is asked for.
LIMIT_DAYS = 365
# How far ahead an exception's end is announced to the system's owner.
WARN_DAYS = 30
OPEN = ("requested", "granted")


def _date(value: str | None, field: str) -> date:
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        raise PallasError("invalid_input", "a date, YYYY-MM-DD", field) from None


class ExceptionsMixin(Mixin):
    """The part of the service that deals in exceptions."""

    # --- who has a part in one --------------------------------------------------------

    @staticmethod
    def _system_owner(r: Reader, system_id: str) -> str | None:
        system = r.get("system", system_id)
        email = ((system or {}).get("owner") or {}).get("email")
        return email.lower() if email else None

    def _sees_exception(self, r: Reader, principal: Principal, exc: dict[str, Any]) -> bool:
        """The requester, the system's owner, the decider, and the governance
        function and audit."""
        who = principal.id.lower()
        return (
            who in (exc["requested_by"].lower(), (exc["system_owner"] or "").lower())
            or exc["decides"] in authority.decides_as(r, principal)
            or bool({GOVERNANCE, AUDIT} & authority.roles(r, principal.id))
        )

    def _exception(self, r: Reader, principal: Principal, exception_id: str) -> dict[str, Any]:
        exc = r.get("exception", exception_id)
        if exc is None or not self._sees_exception(r, principal, exc):
            raise PallasError("not_found", f"no exception {exception_id}")
        return exc

    def _redact(
        self, r: Reader, principal: Principal | None, row: dict[str, Any]
    ) -> dict[str, Any]:
        """An expected-control row as this caller may see it: an exception's
        identifier and end are open; why, and what is done instead, are not."""
        exc = row.get("exception")
        if exc is None or principal is None:
            return row
        held = r.get("exception", exc["id"])
        if held is not None and self._sees_exception(r, principal, held):
            return row
        return row | {"exception": {"id": exc["id"], "until": exc["until"], "withheld": True}}

    # --- what derivation reads ------------------------------------------------------------

    @staticmethod
    def _granted(r: Reader, as_of: datetime | None = None) -> dict[tuple[str, str], dict]:
        """The exceptions in force on a day, as the feed gives them, by
        (system, sub-control)."""
        day = (as_of.date() if as_of else r.today()).isoformat()
        out = {}
        for eid, x in r.list("exception", where={"state": "granted"}, as_of=as_of):
            if x["granted_on"] <= day <= x["until"]:
                out[(x["system_id"], x["sub_control_id"])] = {
                    "id": eid,
                    "until": x["until"],
                    "instead": x["instead"],
                    "granted_by": x["granted_by"],
                    "granted_on": x["granted_on"],
                }
        return out

    def _lapse(self, tx) -> list[str]:
        """Mark lapsed every granted exception whose end has passed. The
        caller re-derives."""
        today = tx.today().isoformat()
        ops = [
            Op(op="put", kind="exception", id=eid, data=x | {"state": "lapsed"})
            for eid, x in tx.list("exception", where={"state": "granted"})
            if x["until"] < today
        ]
        if ops:
            tx.append(
                "exceptions_lapsed",
                PLATFORM,
                "Past their end date",
                payload={"lapsed": [o.id for o in ops]},
                ops=ops,
            )
        return [o.id for o in ops]

    def lapse_exceptions(self) -> dict[str, Any]:
        """Lapse what has run out, and re-derive. Run daily, and before a
        feed is read, so no reader is told of an exception past its end."""
        with self.store.transaction() as tx:
            lapsed = self._lapse(tx)
            if lapsed:
                self._rederive(
                    tx,
                    {"kind": "exception", "detail": f"{len(lapsed)} exceptions lapsed"},
                    lapse=False,
                )
        return {"lapsed": lapsed}

    # --- asking ---------------------------------------------------------------------------

    def request_exception(
        self,
        principal: Principal,
        system_id: str,
        sub_control_id: str,
        *,
        reason: str,
        instead: str,
        until: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """A system's owner, or their agent, asks to depart from one expected
        control: why, what is done instead, and until when."""
        reason, instead = self._text(reason, "reason"), self._text(instead, "instead")
        rationale = self._text(rationale, "rationale")
        end = _date(until, "until")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            if principal.job_id is not None:
                raise PallasError("not_permitted_for_tier", "a platform agent cannot ask")
            self._system(tx, system_id)
            owner = self._system_owner(tx, system_id)
            if owner is None or principal.id.lower() != owner:
                raise PallasError(
                    "not_permitted_for_tier", f"only the owner of {system_id} may ask"
                )
            row = tx.get("expected_control", f"{system_id}|{sub_control_id}")
            if row is None:
                raise PallasError(
                    "invalid_input",
                    f"{sub_control_id} is not expected of {system_id}",
                    "sub_control_id",
                )
            today = tx.today()
            latest = today + timedelta(days=LIMIT_DAYS)
            if not today <= end <= latest:
                raise PallasError(
                    "invalid_input", f"from today to {latest.isoformat()} at the latest", "until"
                )
            for _, x in tx.list(
                "exception", where={"system_id": system_id, "sub_control_id": sub_control_id}
            ):
                if x["state"] in OPEN:
                    raise PallasError("conflict", f"an exception is already {x['state']}")
            cc_owner = (row["sub_control"].get("owner") or {}).get("email")
            decides = (
                cc_owner
                if cc_owner and cc_owner.lower() != principal.id.lower()
                else DECIDED_BY_GOVERNANCE
            )
            eid = new_id("exc")
            exc = {
                "system_id": system_id,
                "sub_control_id": sub_control_id,
                "common_control_id": row["common_control"]["id"],
                "system_owner": owner,
                "requested_by": principal.id,
                "requested_on": today.isoformat(),
                "reason": reason,
                "instead": instead,
                "asked_until": end.isoformat(),
                "until": end.isoformat(),
                "rationale": rationale,
                "decides": decides,
                "state": "requested",
                "granted_by": None,
                "granted_on": None,
                "decision_rationale": None,
            }
            result = {
                "exception_id": eid,
                "state": "requested",
                "decided_by": decides,
                "latest_until": latest.isoformat(),
            }
            entry = tx.append(
                "exception_requested",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="exception", id=eid, data=exc)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def withdraw_exception(
        self, principal: Principal, exception_id: str, *, rationale: str, idempotency_key: str
    ) -> dict[str, Any]:
        """The requester, or the system's owner, withdraws an exception asked
        for or granted. A granted one ends today."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            exc = self._exception(tx, principal, exception_id)
            who = principal.id.lower()
            if who not in (exc["requested_by"].lower(), (exc["system_owner"] or "").lower()):
                raise PallasError("not_permitted_for_tier", "only who asked may withdraw it")
            if exc["state"] not in OPEN:
                raise PallasError("conflict", f"already {exc['state']}")
            result = {"exception_id": exception_id, "state": "withdrawn"}
            entry = tx.append(
                "exception_withdrawn",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="exception", id=exception_id, data=exc | result)],
                idempotency_key=idempotency_key,
            )
            if exc["state"] == "granted":
                self._rederive(
                    tx,
                    {"kind": "exception", "detail": f"{exception_id} withdrawn"},
                    system_ids=[exc["system_id"]],
                )
        return result | {"ledger_ref": [entry.id]}

    # --- deciding: drafted, then committed in person -------------------------------------

    def draft_exception_decision(
        self,
        principal: Principal,
        exception_id: str,
        *,
        decision: str,
        rationale: str,
        idempotency_key: str,
        until: str | None = None,
    ) -> dict[str, Any]:
        """The control's owner, or their agent, prepares a decision for the
        owner to commit: `grant` (to the date asked, or an earlier `until`)
        or `refuse` an exception asked for, or `shorten` one granted. Never
        the requester."""
        rationale = self._text(rationale, "rationale")
        if decision not in ("grant", "refuse", "shorten"):
            raise PallasError("invalid_input", "grant, refuse or shorten", "decision")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            exc = self._exception(tx, principal, exception_id)
            authority.require_decider(tx, principal, exc["decides"])
            if principal.id.lower() == exc["requested_by"].lower():
                raise PallasError("not_permitted_for_tier", "the requester cannot decide")
            want = {"grant": "requested", "refuse": "requested", "shorten": "granted"}[decision]
            if exc["state"] != want:
                raise PallasError("conflict", f"it is {exc['state']}; {decision} needs {want}")
            end = exc["until"]
            if decision in ("grant", "shorten") and until is not None:
                end = _date(until, "until").isoformat()
                if end > exc["until"]:
                    raise PallasError("invalid_input", f"no later than {exc['until']}", "until")
                if end < tx.today().isoformat():
                    raise PallasError("invalid_input", "not before today", "until")
            if decision == "shorten" and end == exc["until"]:
                raise PallasError("invalid_input", "an earlier date than it has", "until")
            did = new_id("exd")
            draft = {
                "exception_id": exception_id,
                "decision": decision,
                "until": None if decision == "refuse" else end,
                "for": exc["decides"],
                "drafted_by": principal.id,
                "rationale": rationale,
                "state": "pending",
                "basis": {"state": exc["state"], "until": exc["until"]},
                "shows": {
                    "system_id": exc["system_id"],
                    "sub_control_id": exc["sub_control_id"],
                    "requested_by": exc["requested_by"],
                    "reason": exc["reason"],
                    "instead": exc["instead"],
                    "asked_until": exc["asked_until"],
                },
            }
            result = {
                "decision_id": did,
                "commit": f"pallas commit-exception-decision {did} --as <{exc['decides']}>",
                "link": approval_link("exception_decision", did),
                **draft,
            }
            # What Aletheia says is at stake, as read now: shown, not kept in
            # the draft, so that the decider sees what was read last.
            risk = self._with_risk(tx, principal, exc)["risk"]
            entry = tx.append(
                "exception_decision_drafted",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="exception_decision", id=did, data=draft)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id], "risk": risk}

    def list_exception_decisions(self, principal: Principal) -> list[dict[str, Any]]:
        """Drafted decisions waiting for this person to commit."""
        with self.store.reader() as r:
            mine = authority.decides_as(r, principal)
            out = []
            for did, d in r.list("exception_decision", where={"state": "pending"}):
                if d["for"] not in mine:
                    continue
                exc = r.get("exception", d["exception_id"]) or {}
                stale = {"state": exc.get("state"), "until": exc.get("until")} != d["basis"]
                risk = self._with_risk(r, principal, exc)["risk"] if exc else None
                out.append({"id": did, **d, "stale": stale, "risk": risk})
            return out

    def _pending_decision(self, tx, principal: Principal, decision_id: str):
        self._human(principal)
        d = tx.get("exception_decision", decision_id)
        if d is None:
            raise PallasError("not_found", f"no exception decision {decision_id}")
        authority.require_decider(tx, principal, d["for"])
        if d["state"] != "pending":
            raise PallasError("conflict", f"already {d['state']}")
        exc = tx.get("exception", d["exception_id"])
        if principal.id.lower() == exc["requested_by"].lower():
            raise PallasError("not_permitted_for_tier", "the requester cannot decide")
        return d, exc

    def commit_exception_decision(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        """The decider makes a drafted decision true, in person."""
        with self.store.transaction() as tx:
            d, exc = self._pending_decision(tx, principal, decision_id)
            if {"state": exc["state"], "until": exc["until"]} != d["basis"]:
                raise PallasError("stale_draft", "the exception changed since this was drafted")
            eid = d["exception_id"]
            if d["decision"] == "refuse":
                after = exc | {"state": "refused"}
            elif d["decision"] == "grant":
                after = exc | {
                    "state": "granted",
                    "until": d["until"],
                    "granted_by": principal.id,
                    "granted_on": tx.today().isoformat(),
                }
            else:
                after = exc | {"until": d["until"]}
            after["decision_rationale"] = d["rationale"]
            result = {
                "decision_id": decision_id,
                "exception_id": eid,
                "decision": d["decision"],
                "state": after["state"],
                "until": None if after["state"] == "refused" else after["until"],
            }
            entry = tx.append(
                {"grant": "exception_granted", "refuse": "exception_refused"}.get(
                    d["decision"], "exception_shortened"
                ),
                principal,
                d["rationale"],
                payload={"result": result},
                ops=[
                    Op(op="put", kind="exception", id=eid, data=after),
                    Op(
                        op="put",
                        kind="exception_decision",
                        id=decision_id,
                        data=d | {"state": "committed"},
                    ),
                ],
            )
            if after["state"] == "granted":
                verb = "granted" if d["decision"] == "grant" else "shortened"
                self._rederive(
                    tx,
                    {"kind": "exception", "detail": f"{eid} {verb} until {after['until']}"},
                    system_ids=[exc["system_id"]],
                )
        return result | {"ledger_ref": [entry.id]}

    def decline_exception_decision(self, principal: Principal, decision_id: str) -> dict[str, Any]:
        """The decider declines a drafted decision; the exception is as it was."""
        with self.store.transaction() as tx:
            d, _ = self._pending_decision(tx, principal, decision_id)
            result = {"decision_id": decision_id, "state": "declined"}
            entry = tx.append(
                "exception_decision_declined",
                principal,
                f"Declined {decision_id}",
                payload={"result": result},
                ops=[Op(op="put", kind="exception_decision", id=decision_id, data=d | result)],
            )
        return result | {"ledger_ref": [entry.id]}

    # --- reading ----------------------------------------------------------------------------

    def list_exceptions(
        self,
        principal: Principal,
        *,
        system_id: str | None = None,
        sub_control_id: str | None = None,
        state: str | None = None,
        ending_by: str | None = None,
    ) -> list[dict[str, Any]]:
        """The exceptions the caller has a part in, by system, sub-control,
        state, or ending on or before a date."""
        where = {
            k: v
            for k, v in (
                ("system_id", system_id),
                ("sub_control_id", sub_control_id),
                ("state", state),
            )
            if v
        }
        end = _date(ending_by, "ending_by").isoformat() if ending_by else None
        with self.store.reader() as r:
            return [
                {"id": eid, **self._with_risk(r, principal, x)}
                for eid, x in r.list("exception", where=where or None)
                if self._sees_exception(r, principal, x) and (end is None or x["until"] <= end)
            ]

    def _exception_actions(self, principal: Principal) -> dict[str, list[dict[str, Any]]]:
        """For list_my_actions: what to decide, what to commit, and what of
        one's own is ending soon."""
        with self.store.reader() as r:
            mine = authority.decides_as(r, principal)
            soon = (r.today() + timedelta(days=WARN_DAYS)).isoformat()
            who = principal.id.lower()
            to_decide, ending = [], []
            for eid, x in r.list("exception"):
                if (
                    x["state"] == "requested"
                    and x["decides"] in mine
                    and who != x["requested_by"].lower()
                ):
                    to_decide.append(
                        {
                            "exception_id": eid,
                            "system_id": x["system_id"],
                            "sub_control_id": x["sub_control_id"],
                            "requested_by": x["requested_by"],
                            "until": x["until"],
                            "risk": self._with_risk(r, principal, x)["risk"],
                        }
                    )
                if x["state"] == "granted" and x["until"] <= soon and who == x["system_owner"]:
                    ending.append(
                        {
                            "exception_id": eid,
                            "system_id": x["system_id"],
                            "sub_control_id": x["sub_control_id"],
                            "until": x["until"],
                        }
                    )
        commit = [
            {
                "decision_id": d["id"],
                "exception_id": d["exception_id"],
                "decision": d["decision"],
                "stale": d["stale"],
            }
            for d in self.list_exception_decisions(principal)
        ]
        return {
            "exceptions_to_decide": to_decide,
            "exception_decisions_to_commit": commit,
            "exceptions_ending_soon": ending,
        }
