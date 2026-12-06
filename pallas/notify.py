"""Delivering the outbox (STACK 7: notifications), as Aletheia does it.

A notification is written to the outbox by whatever has something to tell a
person (today, the Briefing agent). The worker posts what is waiting to a
webhook and records each outcome in the ledger. Who a message goes to was
fixed when it was written; delivery only chooses where to post it."""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import httpsafe
from .jobs import PLATFORM
from .mixin import Mixin
from .model import Op

MAX_ATTEMPTS = 5

Sender = Callable[[str, dict], None]


def webhook_for(to: str, environ: Mapping[str, str] = os.environ) -> str | None:
    """Where a person's notifications go: their own webhook if the file
    named by PALLAS_WEBHOOKS lists one for their email, else
    PALLAS_WEBHOOK_URL. None means nowhere yet: the message waits."""
    path = environ.get("PALLAS_WEBHOOKS")
    if path and Path(path).exists():
        url = json.loads(Path(path).read_text()).get(to)
        if url:
            return url
    return environ.get("PALLAS_WEBHOOK_URL") or None


def payload(note_id: str, note: dict[str, Any]) -> dict[str, Any]:
    """The JSON posted. `text` alone is what a Slack incoming webhook needs;
    `pallas` is for anything that wants the structure."""
    lines = [f"*{note['subject']}*", note["body"]]
    if note.get("about"):
        lines.append("About: " + ", ".join(note["about"]))
    return {
        "text": "\n".join(lines),
        "pallas": {
            "notification_id": note_id,
            "to": note["to"],
            "subject": note["subject"],
            "body": note["body"],
            "about": note.get("about") or [],
            "on": note["on"],
        },
    }


def post(url: str, body: dict, timeout: float = 10) -> None:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with httpsafe.urlopen(request, timeout=timeout) as response:
        if response.status >= 300:
            raise OSError(f"the webhook answered {response.status}")


class NotifyMixin(Mixin):
    def deliver(
        self, send: Sender = post, environ: Mapping[str, str] | None = None
    ) -> dict[str, int]:
        """Post what is waiting in the outbox, oldest first. Each message is
        tried up to MAX_ATTEMPTS times, once a run; one with nowhere to go
        waits, untried, until somewhere is configured."""
        environ = os.environ if environ is None else environ
        with self.store.reader() as r:
            waiting = sorted(
                r.list("notification", where={"state": "pending"}), key=lambda x: x[1]["on"]
            )
        sent = failed = held = 0
        for nid, note in waiting:
            url = webhook_for(note["to"], environ)
            if not url:
                held += 1
                continue
            attempts = note.get("attempts", 0) + 1
            try:
                send(url, payload(nid, note))
                after = note | {"state": "sent", "attempts": attempts, "error": None}
            except Exception as e:  # noqa: BLE001 - one failed post must not stop the rest
                state = "failed" if attempts >= MAX_ATTEMPTS else "pending"
                after = note | {"state": state, "attempts": attempts, "error": str(e)[:300]}
            with self.store.transaction() as tx:
                current = tx.get("notification", nid)
                if current is None or current.get("state") != "pending":
                    continue  # delivered or ended by someone else meanwhile
                after["delivered_at"] = tx.today().isoformat() if after["state"] == "sent" else None
                tx.append(
                    "notification_delivered",
                    PLATFORM,
                    f"Delivery to {note['to']}: {after['state']}",
                    payload={"notification_id": nid, "state": after["state"]},
                    ops=[Op(op="put", kind="notification", id=nid, data=after)],
                )
            if after["state"] == "sent":
                sent += 1
            else:
                failed += 1
        return {"sent": sent, "failed": failed, "no_destination": held}
