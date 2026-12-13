# The four services together

`run.sh` starts Pallas, Nomos, Horae and Aletheia side by side, each from its own
checkout, and checks that they can read one another (issue 55). The CI job
`.github/workflows/platform.yml` runs it on every pull request here, on `main`, and
daily, with Nomos, Horae and Aletheia taken from their `main` branches.

What it does:

1. **A throwaway identity provider** (`issuer.py`): OpenID discovery, a signing key
   made at start, and the client-credentials grant, issuing tokens the way Pocket ID
   does (made out to the asking client, `sub` `client-<id>`). One client per service.
2. **Each publisher's own grants**, made the way an operator would: Pallas
   `grant-role --to client:<reader> --role reader:<feed>`, Nomos `NOMOS_FEED_READERS`,
   Horae `HORAE_FEED_READERS`, Aletheia `grant-feed` (its `risk` feed to Pallas and
   Nomos, and `risk-figures` to Pallas only).
3. **Every feed checked as its readers see it** (`check.py`): each granted reader
   signs in with its own client and the feed is run through the conformance kit
   (`conformance/feedcheck.py`); every client not granted it is refused.
4. **Every reader run against the real publisher**: Nomos `collect pallas` and
   `collect horae`, Pallas `sync-catalog` and `sync-results`, the `horae-nomos`
   connector, Pallas `sync-risk` and `sync-connections`, and Aletheia `ingest feed` for each of Nomos's and Horae's feeds and
   for Pallas's expected controls, tiers and third parties. Aletheia must end at the
   cursor Horae holds for its readings, and its `risk` feed (Aletheia DESIGN 10.8),
   served by its web view on :8380, must hold a record for the system and one for
   its expected control.

Locally, with the four checkouts side by side and installed (`uv sync` in Pallas,
Nomos and Aletheia; `pip install -e . -e kit` in Horae's `.venv`) and a Postgres
with pgvector where the user may create databases:

```sh
ROOT=~/src PGURL=postgresql://user:pw@localhost pallas/platform/run.sh
```

It uses ports 8080, 8480, 8750 and 9000, and databases `e2e_pallas`, `e2e_nomos`
and `e2e_aletheia`, which it drops and makes again.

**What is seeded, and how.** Nomos gets one person, a repository and a workload, and a
system over the repository (`seed_nomos.py`): the owner signs in at the issuer
(grant `urn:e2e:person`) and Nomos's own verifier takes the token, then Nomos proposes
and confirms the system and publishes its feeds as the scheduled evaluation would.
Pallas reads the system from Nomos's catalog, then gets a framework, one active
control with one sub-control, a rule applying the framework where a system holds
cardholder data, and the framework adopted (`seed_pallas.py`), so the system has one
expected control. The seeds call each service's own library, as its command line
does; every step between services goes over HTTP with the services' own sign-in.

The run then checks that Nomos ends up with the expected control and the three tiers,
that the `horae-nomos` connector sends Horae the system's change, and that Aletheia
reads the system's confirmation as a signal.
