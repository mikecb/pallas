"""Where a person commits what an agent drafted: a link to it in the web
view's Approvals page (STACK 21). An agent hands the person the link, not a
command to type."""

from __future__ import annotations

import os

ANCHORS = {
    "approval": "approval",
    "adoption": "adoption",
    "entity_change": "entity-change",
    "exception_decision": "exception-decision",
    "audit": "audit",
    "role_grant": "role-grant",
    "tiers": "tiers-draft",
}


def public_url() -> str:
    return os.environ.get("PALLAS_PUBLIC_URL", "http://localhost:8080").rstrip("/")


def approval_link(kind: str, item_id: str) -> str:
    """The Approvals page, at the card for this draft."""
    return f"{public_url()}/approvals#{ANCHORS[kind]}-{item_id}"
