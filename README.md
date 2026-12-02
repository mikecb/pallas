# Pallas

A governance platform for one company. It records what the company has
committed to do and where each commitment applies: its policies and
standards, the outside frameworks and laws behind them, and the systems each
applies to. From those it derives the controls expected of every system.

- [DESIGN.md](DESIGN.md): what it does and why
- [STACK.md](STACK.md): how it is built
- [TOOLS.md](TOOLS.md): the tool interface agents will use
- [FEEDS.md](FEEDS.md): the feeds it publishes
- [FEED-CONVENTION.md](FEED-CONVENTION.md): the feed shape shared with its siblings

Pallas is one of three sibling systems, with
[Nomos](https://github.com/mikecb/nomos) (inventory and control checking)
and [Aletheia](https://github.com/mikecb/aletheia) (risk).

## Status

The first part of phase 1 is built.

- **The ledger and versioned records.** An append-only ledger, and every
  record kept as versions with two time ranges: when it applies, and when
  Pallas held it. Any past state is a query. The versions can be rebuilt from
  the ledger alone, and `pallas verify` checks that they match.
- **The source catalog.** A source version is ingested from the publisher's
  OSCAL catalog, checked against NIST's schema, and broken into requirements.
  The file is kept whole by its hash. Ingesting a version again records only
  what differs. Text a licence does not allow is not stored.
- **Roles.** A governance function, set up once by a person.

Not built yet: common controls and mappings, the tool interface, scoping and
derivation, documents, agents, feeds.

## Run it

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), and PostgreSQL 16.

```sh
./scripts/dev-db.sh                    # once; prints the two exports below
export PALLAS_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas
uv sync
uv run pallas init-db
uv run pallas bootstrap --as alice --governance alice
```

Load NIST's catalogs, which are public domain:

```sh
base=https://raw.githubusercontent.com/usnistgov/oscal-content/main/nist.gov
curl -LO $base/SP800-53/rev5/json/NIST_SP-800-53_rev5_catalog.json
curl -LO $base/CSF/v2.0/json/NIST_CSF_v2.0_catalog.json

uv run pallas import-oscal NIST_SP-800-53_rev5_catalog.json --as alice \
    --key nist_sp800_53 --name "NIST SP 800-53" --publisher NIST \
    --licence "Public domain" --rationale "Seed for the common controls"
uv run pallas import-oscal NIST_CSF_v2.0_catalog.json --as alice \
    --key nist_csf --name "NIST Cybersecurity Framework" --version 2.0 \
    --publisher NIST --licence "Public domain" --rationale "First security source"
```

Then read what is held:

```sh
uv run pallas sources
uv run pallas source src_nist_csf_2.0
uv run pallas requirement req_nist_sp800_53_5.2.0_ac-2
uv run pallas verify
```

`--version` is the publication's version where the file's differs: NIST's CSF
2.0 file calls itself 1.2.1. For a source whose text may not be stored, add
`--withhold-text`.

## Tests

```sh
export PALLAS_TEST_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_test
uv run pytest -q
```

The tests need the database and empty it. Set `PALLAS_OSCAL_DIR` to a folder
holding the two NIST files above to also run the test that ingests them.
