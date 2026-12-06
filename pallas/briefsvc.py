"""Telling people what needs them (DESIGN 7.1)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from .authority import GOVERNANCE
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, new_id

SUBJECT, BODY = 120, 1500  # characters: a briefing is read in a minute


class BriefingMixin(Mixin):
    """The part of the service that writes to people."""

    def _waiting(self, person: str) -> dict[str, Any]:
        """What is waiting on a person, with how long each has waited."""
        actions = self.list_my_actions(Principal(id=person))
        with self.store.reader() as r:
            today = r.today()
            proposals = actions["proposals_to_decide"]
            history = r.histories("proposal", [p["proposal_id"] for p in proposals])
            for p in proposals:
                first = history[p["proposal_id"]][0]
                p["waiting_days"] = (today - first.recorded_from.date()).days
                # A proposal's reasons were written by an agent or another
                # person, perhaps from outside text.
                p["untrusted_rationale"] = first.data["rationale"]
        return actions

    def queue_briefing_jobs(self, principal: Principal, quiet_days: int = 7) -> dict[str, Any]:
        """A briefing job for each person who has something waiting and has
        not been written to in the last so many days."""
        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            people = {e for e, _ in r.list("person")}
            for _, d in r.list("document"):
                people |= {x for x in (d["owner"], d.get("approver")) if x}
            people |= {c["owner"] for _, c in r.list("common_control")}
            people |= {g["person"] for _, g in r.list("role_grant")}
            since = (r.today() - timedelta(days=quiet_days)).isoformat()
            recent = {n["to"] for _, n in r.list("notification") if n["on"] > since}
            busy = {
                j["context"]["item_ids"][0]
                for _, j in r.list("job", where={"role": "briefing"})
                if j["status"] in ("queued", "running")
            }
        jobs, told = [], []
        for person in sorted(p for p in people if p and p not in recent and p not in busy):
            if not self._waiting(person)["count"]:
                continue
            told.append(person)
            jobs.append(
                self.create_job(
                    principal,
                    "briefing",
                    f"Tell {person} what is waiting on them.",
                    {"item_ids": [person]},
                    f"briefjob:{person}:{since}",
                )["job_id"]
            )
        return {"jobs": jobs, "people": told}

    def _view_briefing(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """The person to write to and everything waiting on them."""
        [person] = job["context"]["item_ids"]
        record = r.get("person", person) or {}
        last = max((n["on"] for _, n in r.list("notification", where={"to": person})), default=None)
        return {
            "person": {"id": person, "name": record.get("name"), "unit": record.get("unit")},
            "last_written_to": last,
            "waiting": self._waiting(person),
            "limits": {"subject_characters": SUBJECT, "body_characters": BODY},
        }

    def post_briefing(
        self,
        principal: Principal,
        *,
        subject: str,
        body: str,
        about: list[str],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """The Briefing agent writes to the one person its job names. The
        message goes to the outbox; who receives it is not the agent's to
        choose."""
        subject, body = self._text(subject, "subject"), self._text(body, "body")
        if len(subject) > SUBJECT:
            raise PallasError("invalid_input", f"at most {SUBJECT} characters", "subject")
        if len(body) > BODY:
            raise PallasError("invalid_input", f"at most {BODY} characters", "body")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            job = self._job(tx, principal)
            self._within_job(tx, principal, "post_briefing", None)
            [person] = job["context"]["item_ids"]
            if any(True for _, n in tx.list("notification", where={"job_id": principal.job_id})):
                raise PallasError("conflict", "this job has already written its one message")
            nid = new_id("ntf")
            note = {
                "to": person,
                "subject": subject,
                "body": body,
                "about": about,
                "on": tx.today().isoformat(),
                "state": "pending",
                "job_id": principal.job_id,
            }
            result = {"outcome": "applied", "notification_id": nid, "to": person}
            entry = tx.append(
                "briefing_posted",
                principal,
                subject,
                payload={"result": result},
                ops=[Op(op="put", kind="notification", id=nid, data=note)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def list_notifications(self, principal: Principal) -> list[dict[str, Any]]:
        """What the caller has been told."""
        with self.store.reader() as r:
            rows = r.list("notification", where={"to": principal.id})
        return sorted(({"id": i, **n} for i, n in rows), key=lambda n: n["on"], reverse=True)
