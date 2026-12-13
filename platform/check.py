"""Check every feed the four services publish, as its real readers see it
(issue 55): each reader signs in at the throwaway issuer with its own client,
reads the feeds it is granted under the convention (conformance/feedcheck.py),
and is refused what it is not granted.

    python platform/check.py   # the services and issuer from platform/run.sh
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from conformance import feedcheck  # noqa: E402

ISSUER = "http://localhost:9000"
SECRETS = {"pallas": "s-pallas", "nomos": "s-nomos", "aletheia": "s-aletheia", "horae": "s-horae"}
PUBLISHERS = {
    "pallas": "http://localhost:8080",
    "nomos": "http://localhost:8480",
    "horae": "http://localhost:8750",
    "aletheia": "http://localhost:8380",
}
# Who reads what, as each publisher was told in platform/run.sh.
GRANTS = {
    ("pallas", "criticality-tiers"): ["nomos", "aletheia"],
    ("pallas", "expected-controls"): ["nomos", "aletheia"],
    ("pallas", "acknowledgements"): ["nomos"],
    ("pallas", "third-parties"): ["nomos", "aletheia"],
    ("nomos", "catalog"): ["pallas", "aletheia"],
    ("nomos", "control-results"): ["aletheia", "pallas"],
    ("nomos", "findings"): ["aletheia"],
    ("nomos", "inventory-changes"): ["horae", "aletheia", "pallas"],
    ("horae", "readings"): ["aletheia"],
    ("horae", "anomalies"): ["nomos", "aletheia"],
    ("aletheia", "risk"): ["pallas", "nomos"],
}
# A publisher that thins its change log does not promise that the changes
# after 0 rebuild the snapshot.
THINS = {"horae"}


def token(client: str) -> str:
    form = urllib.parse.urlencode(
        {"grant_type": "client_credentials", "client_id": client, "client_secret": SECRETS[client]}
    ).encode()
    with urllib.request.urlopen(f"{ISSUER}/token", form, timeout=10) as r:
        return json.load(r)["access_token"]


def getter(base: str, bearer: str | None) -> feedcheck.Get:
    def get(path: str, query: dict[str, str]) -> tuple[int, str]:
        url = base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        request = urllib.request.Request(url)
        if bearer:
            request.add_header("Authorization", f"Bearer {bearer}")
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")

    return get


def main() -> int:
    tokens = {c: token(c) for c in SECRETS}
    failures = 0
    for (publisher, feed), readers in GRANTS.items():
        base = PUBLISHERS[publisher]
        problems = []
        for reader in readers:
            problems += feedcheck.check_publisher(
                getter(base, tokens[reader]),
                feed,
                anonymous=getter(base, None),
                replays_from_zero=publisher not in THINS,
            )
        # A client the publisher has not granted this feed is refused.
        for outsider in (c for c in SECRETS if c not in readers and c != publisher):
            status, _ = getter(base, tokens[outsider])(f"/feeds/v1/{feed}/snapshot", {})
            if status not in (401, 403):
                problems.append(f"{outsider}, not granted it, got status {status}")
        who = ", ".join(readers)
        print(f"{publisher} {feed} (read by {who}): {'ok' if not problems else 'FAILED'}")
        for p in problems:
            print(f"  {p}")
        failures += bool(problems)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
