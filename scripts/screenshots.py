"""Make the README's screenshots of the web view.

Fills an empty record with a small example, serves the web view with a
stand-in identity provider, signs two people in, and photographs three pages
with Playwright (run by Node). Empties PALLAS_EVAL_DATABASE_URL.

    PALLAS_EVAL_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_eval \\
        uv run python scripts/screenshots.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pallas import evals, web  # noqa: E402
from pallas.embedding import HashingEmbedder  # noqa: E402
from pallas.model import Principal  # noqa: E402
from pallas.service import Service  # noqa: E402
from tests.idp import Idp, settings, verifier  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"

PEOPLE = [
    {"email": f"{n}@example.com", "name": n.title(), "unit": unit, "manager": "mia@example.com"}
    for n, unit in [("omar", "Engineering"), ("eve", "Engineering"), ("mia", "Engineering")]
] + [
    {"email": "anton@example.com", "name": "Anton", "unit": "Security", "manager": None},
    {
        "email": "olga@example.com",
        "name": "Olga",
        "unit": "Security",
        "manager": "anton@example.com",
    },
]
ANTON, OLGA, OMAR = "anton@example.com", "olga@example.com", "omar@example.com"
V1 = """# Access Policy

Access to production systems is given to people who need it for their work,
and to nobody else.

[S] Access to production requires multi-factor authentication.

- [S] Access is reviewed every quarter.
- [S] Shared accounts are not used.
"""


def agent(who: str) -> Principal:
    return Principal(id=who, human=False)


def person(who: str) -> Principal:
    return Principal(id=who, human=True)


def example(s: Service) -> str:
    """One published policy with a second version waiting, a new legal entity
    waiting, and a link to decide."""
    s.bootstrap(person(ANTON), ANTON)
    s.import_people(agent(ANTON), PEOPLE, "From the directory", "people")
    new = {
        "kind": "policy",
        "key": "ACC",
        "title": "Access Policy",
        "owner": OLGA,
        "approver": ANTON,
    }
    p = s.propose_document_change(
        agent(OLGA), new=new, markdown=V1, rationale="We need one.", idempotency_key="new"
    )
    doc = p["document_id"]
    s.decide_proposal(agent(ANTON), p["proposal_id"], "accept", "Yes.", "new:ok")
    a = s.draft_document_approval(agent(ANTON), doc, rationale="Ready.", idempotency_key="a1")
    s.commit_approval(person(ANTON), a["approval_id"])

    v2 = s.get_document(doc, person(OLGA))["text"]["markdown"]
    v2 = v2.replace("reviewed every quarter", "reviewed every month")
    v2 += "- [S] Access is removed on the day a person leaves.\n"
    p = s.propose_document_change(
        agent("writer"),
        document_id=doc,
        markdown=v2,
        rationale="The audit asked for monthly reviews.",
        idempotency_key="v2",
    )
    s.decide_proposal(agent(OLGA), p["proposal_id"], "accept", "Agreed.", "v2:ok")
    s.draft_document_approval(agent(ANTON), doc, rationale="Ready.", idempotency_key="a2")

    made = s.draft_entity_change(
        agent(ANTON),
        key="holdings",
        name="Example Holdings plc",
        set_facts={"listed": True, "jurisdictions": ["GB"]},
        rationale="Listed on the London Stock Exchange.",
        idempotency_key="e1",
    )
    s.commit_entity_change(person(ANTON), made["entity_change_id"])
    s.draft_entity_change(
        agent(ANTON),
        key="bank",
        name="Example Bank SA",
        parent_id="ent_holdings",
        set_facts={"financial_entity": True, "jurisdictions": ["FR", "DE"]},
        rationale="Licensed as a credit institution by the ACPR.",
        idempotency_key="e2",
    )
    held = [
        {
            "feed": "catalog",
            "v": 1,
            "cursor": "1",
            "op": "upsert",
            "recorded_at": "2026-12-01T09:00:00Z",
            "effective_at": "2026-12-01T09:00:00Z",
            "key": {"system": "sys_payments"},
            "record": {"name": "Payments platform", "status": "active", "attributes": {}},
        },
        {"feed": "catalog", "v": 1, "trailer": True, "cursor": "1", "count": 1},
    ]
    s.sync_catalog(person(ANTON), held, snapshot=True)
    s.propose_entity_link(
        agent(OMAR),
        "sys_payments",
        "ent_holdings",
        evidence="Its workloads sit in AWS organisation o-holdings.",
        rationale="From the catalog.",
        idempotency_key="l1",
    )
    return doc


def sign_in(idp: Idp, issued: dict, who: str) -> dict:
    """Go to the provider and back, as a browser would, and keep the cookies."""
    with httpx.Client(base_url=BASE, follow_redirects=False) as client:
        asked = parse_qs(urlparse(client.get("/login").headers["location"]).query)
        issued["claims"] = {"email": who, "nonce": asked["nonce"][0]}
        client.get(f"/callback?code=abc&state={asked['state'][0]}")
        return dict(client.cookies)


SHOOT = """
const { chromium } = require('playwright');
(async () => {
  const shots = JSON.parse(process.argv[1]);
  const browser = await chromium.launch();
  for (const s of shots) {
    const context = await browser.newContext({
      viewport: { width: 960, height: 600 }, deviceScaleFactor: 2,
    });
    await context.addCookies(Object.entries(s.cookies).map(
      ([name, value]) => ({ name, value, url: s.base })));
    const page = await context.newPage();
    await page.goto(s.base + s.path);
    await page.screenshot({ path: s.file, fullPage: true });
    await context.close();
  }
  await browser.close();
})();
"""


def main() -> None:
    dsn = os.environ.get("PALLAS_EVAL_DATABASE_URL")
    if not dsn:
        sys.exit("Set PALLAS_EVAL_DATABASE_URL to a database whose name ends in _eval.")
    service = Service(evals.empty_store(dsn), embedder=HashingEmbedder())
    doc = example(service)

    idp, issued = Idp(), {}
    held = settings(public_url=BASE, mcp_url=f"{BASE}/mcp")
    app = web.create_app(
        service,
        held,
        verifier(idp, public_url=BASE, mcp_url=f"{BASE}/mcp"),
        lambda endpoint, fields: {"id_token": idp.token(aud="web", **issued["claims"])},
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)

    anton, omar = sign_in(idp, issued, ANTON), sign_in(idp, issued, OMAR)
    OUT.mkdir(parents=True, exist_ok=True)
    shots = [
        {"file": "home.png", "path": "/", "cookies": anton},
        {"file": "approvals.png", "path": "/approvals", "cookies": anton},
        {"file": "document.png", "path": f"/documents/{doc}", "cookies": omar},
    ]
    for shot in shots:
        shot |= {"base": BASE, "file": str(OUT / shot["file"])}
    subprocess.run(["node", "-e", SHOOT, json.dumps(shots)], check=True)
    server.should_exit = True
    print("\n".join(s["file"] for s in shots))


if __name__ == "__main__":
    main()
