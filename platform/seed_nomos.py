"""Seed Nomos for the four-service test: one person, a repository and a
workload in it, and a system over the repository, proposed and confirmed by
its owner signed in at the throwaway issuer, then the feeds published as
the scheduled evaluation would. Run with Nomos's Python.

    NOMOS_DATABASE_URL=... python platform/seed_nomos.py http://localhost:9000
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request

from nomos import auth, decide, feeds, reconcile
from nomos.collect import lit
from nomos.store import Assertion, Store

GRAPH = "observed/e2e"
OWNER = "olu@example.test"


def thing(key: str, class_: str, **facts) -> list[Assertion]:
    out = [Assertion("+", key, class_, "e2e", "e2e", "name", False, lit(key))]
    for pred, value in facts.items():
        is_item = isinstance(value, tuple)
        out.append(
            Assertion(
                "+", key, class_, "e2e", "e2e", pred, is_item, value[0] if is_item else lit(value)
            )
        )
    return out


def person_token(issuer: str, email: str, audience: str) -> str:
    form = urllib.parse.urlencode(
        {"grant_type": "urn:e2e:person", "email": email, "audience": audience}
    ).encode()
    with urllib.request.urlopen(f"{issuer}/token", form, timeout=10) as r:
        return json.load(r)["access_token"]


def main() -> None:
    issuer = sys.argv[1]
    store = Store(os.environ["NOMOS_DATABASE_URL"])
    store.collect(
        GRAPH,
        ["e2e"],
        thing("olu", "Person", verified_email=OWNER)
        + thing("payments-repo", "Repository")
        + thing("payments-api", "Workload", part_of=("payments-repo",)),
    )
    reconcile.reconcile(store)
    owner = store.item_id(GRAPH, "olu")
    decide.bootstrap(store, owner, by="operator")
    verifier = auth.Verifier(issuer, os.environ["NOMOS_AUDIENCE"])
    olu = auth.authenticate(
        store, verifier, f"Bearer {person_token(issuer, OWNER, os.environ['NOMOS_AUDIENCE'])}"
    )
    rule = {"under": {"graph": GRAPH, "key": "payments-repo"}}
    proposed = decide.propose_system(store, olu, "Payments", rule, owner=owner)
    key = decide.confirm_system(
        store,
        olu,
        proposed,
        attributes={"data_kinds": {"value": ["cardholder"], "basis": "asserted"}},
    )
    # What the scheduled evaluation does after it, without needing OPA here.
    feeds.publish(store)
    print(key)


if __name__ == "__main__":
    main()
