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
   `grant-role --to client:nomos --role reader:<feed>`, Nomos `NOMOS_FEED_READERS`,
   Horae `HORAE_FEED_READERS`.
3. **Every feed checked as its readers see it** (`check.py`): each granted reader
   signs in with its own client and the feed is run through the conformance kit
   (`conformance/feedcheck.py`); every client not granted it is refused.
4. **Every reader run against the real publisher**: Nomos `collect pallas` and
   `collect horae`, Pallas `sync-catalog` and `sync-results`, the `horae-nomos`
   connector, and Aletheia `ingest feed` for each of Nomos's and Horae's feeds.
   Pallas's criticality tiers are confirmed first, and Nomos must end up with all
   three; Aletheia must end at the cursor Horae holds for its readings.

Locally, with the four checkouts side by side and installed (`uv sync` in Pallas,
Nomos and Aletheia; `pip install -e . -e kit` in Horae's `.venv`) and a Postgres
with pgvector where the user may create databases:

```sh
ROOT=~/src PGURL=postgresql://user:pw@localhost pallas/platform/run.sh
```

It uses ports 8080, 8480, 8750 and 9000, and databases `e2e_pallas`, `e2e_nomos`
and `e2e_aletheia`, which it drops and makes again.

*Not yet:* a system and an expected control seeded end to end (Nomos's system needs a
person to confirm it, and the issuer signs in no people yet), so Pallas's
expected-controls and Nomos's findings, control results and inventory changes are
checked empty.
