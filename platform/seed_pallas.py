"""Seed Pallas for the four-service test, after it has read Nomos's catalog:
one framework (the test fixture), its controls seeded, one common control
active with one sub-control for any system, a scoping rule that the framework
applies where a system holds cardholder data, and the framework adopted. The
Payments system seeded in Nomos then has one expected control. Run with
Pallas's Python, from the Pallas checkout.

    PALLAS_DATABASE_URL=... python platform/seed_pallas.py governance@example.test
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pallas.catalog import Licence  # noqa: E402
from pallas.model import Principal  # noqa: E402
from pallas.service import Service  # noqa: E402
from pallas.store import Store  # noqa: E402
from tests.oscal_fixture import catalog  # noqa: E402

SOURCE = "src_example_1.0"
CONTROL = "cc_ac-1"


def main() -> None:
    gov = sys.argv[1]
    person, agent = Principal(id=gov, human=True), Principal(id=gov)
    s = Service(Store(os.environ["PALLAS_DATABASE_URL"]))
    s.import_oscal_catalog(
        agent,
        catalog(),
        key="example",
        name="Example Catalog",
        publisher="Example Org",
        licence=Licence(name="Public domain"),
        origin="e2e",
        rationale="e2e",
        idempotency_key="e2e:import",
    )
    s.seed_controls(agent, SOURCE, "e2e", "e2e:seed")
    p = s.propose_control(
        agent, {"type": "activate", "common_control_id": CONTROL, "owner": gov}, "e2e", "e2e:act"
    )
    s.decide_proposal(agent, p["proposal_id"], "accept", "e2e", "e2e:act:ok")
    p = s.propose_control(
        agent,
        {
            "type": "add_sub_control",
            "common_control_id": CONTROL,
            "statement": "Accounts are reviewed every quarter.",
            "control_type": "preventive",
            "relevant_kinds": None,
        },
        "e2e",
        "e2e:sub",
    )
    s.decide_proposal(person, p["proposal_id"], "accept", "e2e", "e2e:sub:ok")
    sub = p["sub_control_id"]
    p = s.propose_scoping_rule(
        agent,
        condition={"attr": "system.data_kinds", "contains": "cardholder"},
        source_id=SOURCE,
        rationale="e2e",
        idempotency_key="e2e:rule",
    )
    s.decide_proposal(person, p["proposal_id"], "accept", "e2e", "e2e:rule:ok")
    draft = s.draft_source_adoption(agent, SOURCE, rationale="e2e", idempotency_key="e2e:adopt")
    s.commit_source_adoption(person, draft["adoption_id"])
    print(json.dumps({"sub_control": sub}))


if __name__ == "__main__":
    main()
