"""Who may do what (STACK 10).

Every call resolves to a principal, and the decision about what that
principal may do is made here and in the service, never by a tool. Reading is
broad: sources, controls and what is proposed are open to everyone in the
company. What is restricted arrives with later phases (exceptions, audits,
document drafts, the facts about legal entities)."""

from __future__ import annotations

from .model import PallasError, Principal
from .store import Reader

GOVERNANCE = "governance"
AUDIT = "audit"
# A service that may read one feed. Granted to the identity its token names.
FEED_READERS = {
    "reader:acknowledgements",
    "reader:agent-work",
    "reader:criticality-tiers",
    "reader:expected-controls",
    "reader:third-parties",
}
ROLES = {GOVERNANCE, AUDIT} | FEED_READERS

# The decider of anything no person owns yet.
DECIDED_BY_GOVERNANCE = "role:governance"


def roles(r: Reader, person: str) -> set[str]:
    return {d["role"] for _, d in r.list("role_grant", where={"person": person})}


def require_role(r: Reader, principal: Principal, role: str) -> None:
    if role not in roles(r, principal.id):
        raise PallasError("not_permitted_for_tier", f"only the {role} function can do this")


def require_person(principal: Principal) -> None:
    """Human-only actions cannot be completed with an agent's token."""
    if not principal.human:
        raise PallasError(
            "not_permitted_for_tier", "an agent may draft this; only a person commits it"
        )


def decides_as(r: Reader, principal: Principal) -> set[str]:
    """The names under which this principal may decide a proposal: its own,
    and the governance function's if it is in it. A platform agent decides
    nothing (DESIGN 7.3)."""
    if principal.job_id is not None:
        return set()
    mine = {principal.id}
    if GOVERNANCE in roles(r, principal.id):
        mine.add(DECIDED_BY_GOVERNANCE)
    return mine


def require_decider(r: Reader, principal: Principal, decides: str) -> None:
    if principal.job_id is not None:
        raise PallasError("not_permitted_for_tier", "a platform agent cannot decide")
    if decides not in decides_as(r, principal):
        who = "the governance function" if decides == DECIDED_BY_GOVERNANCE else decides
        raise PallasError("not_permitted_for_tier", f"this is for {who} to decide")
