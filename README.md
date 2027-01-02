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
- [AGENTS-CONVENTION.md](AGENTS-CONVENTION.md): how agents run and what they record, shared with its siblings

Pallas is one of three sibling systems, with
[Nomos](https://github.com/mikecb/nomos) (inventory and control checking)
and [Aletheia](https://github.com/mikecb/aletheia) (risk).

## Status

Phases 1 and 2 are built; most of phase 3 (documents); the nine
platform agents of phase 4; and, of phase 6, exceptions and the reader for
Nomos's control results. Of phase 2, the
catalog is read from Nomos, and scoping, derivation, the expected-controls
feed and its OSCAL export, and the feed of criticality tiers are built.

- **The ledger and versioned records.** An append-only ledger, and every
  record kept as versions with two time ranges: when it applies, and when
  Pallas held it. Any past state is a query. The versions can be rebuilt from
  the ledger alone, and `pallas verify` checks that they match.
- **The source catalog.** A source version is ingested from the publisher's
  OSCAL catalog, checked against NIST's schema, and broken into requirements.
  The file is kept whole by its hash. Ingesting a version again records only
  what differs. Text a licence does not allow is not stored.
- **Common controls and sub-controls.** Seeded from a source, inactive and
  unowned until something maps to them. Every change to them is a proposal
  that a person decides: the governance function until a control has an
  owner, the owner after that.
- **Mappings.** From a requirement to a common control, with one of five
  relationships. A mapping applies at once only where it cannot change what
  any system is expected to meet; otherwise it waits for the control's owner.
- **Published crosswalks.** A publisher's crosswalk is recorded as links, and
  the mappings that follow from it are made. NIST's own references from CSF
  2.0 to SP 800-53 load as 746 links and 738 mappings.
- **Mapping candidates.** For a requirement, the common controls it most
  likely relates to, from crosswalks, shared words, and nearness in meaning
  by a small embedding model run locally.
- **Policies and standards.** Written in Markdown, where every requirement is
  a statement with a permanent identifier (`[S-ACC-014]`) that survives
  rewording and is never reused. A draft is proposed and its owner decides
  it; a version is in force only once the approver, who is never the owner,
  publishes it in person. A version can be published now and take effect
  later.
- **The index.** Procedures and guidelines stay where their teams keep them;
  Pallas records where, who owns each, and the standard it implements,
  reads each one from there, and has the Conformance agent check it
  against that standard whenever either changes.
- **Reviews.** Every document has a review date; the owner records the
  outcome. A document is also put to the Review agent when most systems
  deviate from one of its statements, or a control it leads to has gone
  unchecked for a month.
- **Acknowledgement.** Everyone in a document's audience is asked to accept
  it, and asked again only when a statement is added or changed. Accepting
  is a person's own act. The acknowledgements feed is produced as a snapshot.
- **Publishing.** Each approved version is committed to a Git repository as
  Markdown, for reading; Pallas holds the master.
- **Statements map to controls.** A statement of a policy or standard maps
  to a common control like an outside requirement does, and that mapping
  always waits for the control's owner. It ends when the statement does.
- **Gaps.** A report of where the record does not hold together: outside
  requirements nothing answers, statements that lead nowhere, mappings made
  before a statement was reworded, standards with no policy or procedure,
  overdue reviews.
- **Jobs.** The platform hands work to agents as jobs: a role, a question
  and a bounded context, cut by code. An agent acts under an identity tied
  to its job. It is offered only its role's tools, and the service refuses
  any write its role does not have or that reaches outside what its job
  names. Agents are run by Claude Code, the Claude API, or Claude
  Managed Agents.
- **Nine agents.** *Mapping* maps a source's requirements to the common
  controls. *Review* reads a policy or standard that is due and proposes a
  revision or none. *Ingest* splits the text of a standard into
  requirements, each checked by code to be the publisher's wording.
  *Watch* is shown what changed on a publisher's page, fetched and compared
  by code, and records a change event or nothing. *Impact* follows a new
  version of a source through the mappings and the company's documents.
  *Briefing* tells a person what is waiting on them. *Catalog* looks at a
  system the scoping rules cannot settle, and proposes a decision where
  the rest of its record makes the answer plain. *Audit* works out how much
  of an auditor's evidence request what Pallas holds answers, and drafts
  that for the control's owner, who answers. *Conformance* checks a
  procedure or guideline, as read from where its team keeps it, against
  each statement of the standard above it, and tells the owner what no
  longer matches.
- **Change events.** What changed outside: confirmed when found at the
  source's own publisher, unconfirmed when someone reports it, and always
  ended with an outcome.
- **Evaluation.** Scenarios with a known right answer, run by a real agent
  through the real tools and scored from the record; and a larger test that
  holds back part of NIST's own mapping and compares.
- **Sign-in.** Through any OpenID Connect provider, as Aletheia does it.
  The tool interface over HTTP takes a bearer token and makes each call as
  whoever it names. A web view lets a person read a document, accept it,
  decide the proposals waiting on them with what each is about in front of
  them, and approve a version in person, which needs a sign-in from the
  last 15 minutes. The feeds of expected controls (snapshot and changes) and of
  acknowledgements (snapshot) are served to a service granted each.
- **The tool interface.** Over the Model Context Protocol, on stdio or
  HTTP, each call made as the person the agent acts for. An agent can
  read and search the record, map requirements, propose changes to controls
  and to document drafts, prepare an approval, and decide proposals on its
  person's instruction.
- **Legal entities.** The company's legal entities, each with the facts
  that decide whether a law applies to it: listed, a covered entity, a
  financial entity. An agent of the governance function drafts a change;
  only a person in it commits. Which entity operates a system is proposed
  by whoever has the evidence and decided by the governance function, and
  a proposed link counts for nothing until then.
- **Third parties.** Suppliers, held as a second kind of legal entity with
  legal facts only: the contract, jurisdictions, the kinds of data shared,
  what they provide, and the systems that depend on each (decided like an
  operating entity's link). Published as the `third-parties` feed for Nomos
  and Aletheia.
- **Systems and scoping.** Systems are read from Nomos's catalog feed, by
  snapshot and then by cursor, and kept as a copy that is never edited
  here. A source or document applies to a system by a rule (a condition
  over the system's attributes and its legal entity's facts, held as data)
  or by a decision for one system. Both are proposed by anyone and decided
  by the governance function. The answer is in scope, out of scope, or
  unknown where the catalog or the entity does not say; never "no" for want
  of a fact. Each answer says which values it read, and an answer that rests
  on an attribute the catalog only inferred is marked provisional.
- **Adoption and expected controls.** A source version binds the company
  once a person in the governance function adopts it, with a profile
  selecting the requirements that apply; an agent drafts the adoption and
  shows what it would do to every system first. Each system's expected
  controls are derived from what applies to it, through the mappings to
  the sub-controls relevant to that kind of system, with every path that
  reached each one. They are kept in step in the same transaction as any
  change that could alter them, and can be read as of any date. A what-if
  shows what a hypothetical change would do, writing nothing.
- **Exceptions.** A system's owner asks to depart from one expected
  control, saying why, what is done instead, and until when; the
  control's owner grants or refuses it in person, never the requester. An
  excepted control stays expected, marked excepted in the feed, and the
  exception lapses on its own after its end.
- **Criticality tiers.** What each of the three tiers means, which owners
  choose against when they assert a system's tier in Nomos. A person in the
  governance function confirms DESIGN 4.4's starting wording or replaces
  it, in person; each change raises the version of the tiers it touches,
  and the wording is published as a feed.
- **Roles.** A governance function, set up once by a person.

- **Control results.** Read from Nomos's feed, by snapshot and then by
  cursor, and kept as read so a result can be cited as of any date. Each
  expected control shows its latest result: conforms, partial, unknown,
  unbound, deviates, excepted (a deviation under an exception Pallas
  granted) or absent; only conforms is a pass. A common control takes the
  worst of its sub-controls. Results never change what is expected. Two
  are governance gaps: a control no machine checks, or checks only in
  part, and a statement most of its systems deviate from.
- **Audits.** The governance function opens an audit for a period, its
  sources and systems, and its auditors. The package holds the documents
  in force, scoping, each system's expected controls with Nomos's results
  cited across the period, exceptions, acknowledgements and what changed,
  and lists what the results cannot answer for. An auditor's evidence
  requests go to the control's owner, who answers with where the evidence
  is held. The package downloads as one zip of JSON, Markdown and CSV, with
  the SHA-256 of every file. An auditor from outside the company reads their
  audit and nothing else.
- **The worker.** What Pallas does on a clock: reading Nomos's catalog,
  lapsing exceptions, reading the watch list, queueing reviews, catalog jobs and
  briefings, running agents' jobs, publishing to Git, refreshing the
  search index, and delivering the outbox to a webhook. Each task runs
  when due, one worker at a time, and a failed task stops no other.

- **Connectors.** The directory (Microsoft Entra ID, Google Workspace or
  Okta) gives the organisation: who works here, in which unit, under whom.
  The document stores (Google Drive and GitHub) give the text of the
  procedures and guidelines Pallas indexes, and say when one has changed or
  gone missing. Both only read.

## Run it

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), and PostgreSQL 16 with
[pgvector](https://github.com/pgvector/pgvector) (`apt-get install
postgresql-16-pgvector`).

```sh
./scripts/dev-db.sh                    # once; prints the two exports below
export PALLAS_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas
uv sync --extra embeddings            # leave the extra out to do without the model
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

Start the common controls from 800-53, one per base control, with each
enhancement (AC-2(1) of AC-2) mapped to its base; then load NIST's own
references from CSF 2.0 to it (a workbook from NIST's reference tool):

```sh
uv run pallas seed-controls src_nist_sp800_53_5.2.0 --as alice \
    --rationale "Seed the common controls"
curl -L -o csf2.xlsx "https://csrc.nist.gov/extensions/nudp/services/json/csf/download?olirids=all"
uv run pallas import-crosswalk csf2.xlsx --as alice --format nist-csf2-xlsx \
    --target "SP 800-53 Rev 5.2.0" --from-source src_nist_csf_2.0 \
    --to-source src_nist_sp800_53_5.2.0 --rationale "NIST's own references"

uv run pallas control cc_ac-2
uv run pallas candidates req_nist_sp800_53_5.2.0_ac-2.1
```

An agent can do the loading instead, through the tool interface (see
[Connect an agent](#connect-an-agent)), once the governance function has put
the publishers' files on the watch list. Pallas fetches only from there, and
records the watch's publisher:

```sh
uv run pallas watch "$base/SP800-53/rev5/json/NIST_SP-800-53_rev5_catalog.json" --as alice \
    --name "NIST SP 800-53" --publisher NIST --source-key nist_sp800_53 --rationale "Its catalog"
uv run pallas watch "https://csrc.nist.gov/extensions/nudp/services/json/csf/download?olirids=all" \
    --as alice --name "NIST CSF 2.0 references" --publisher NIST --rationale "Its crosswalk"
```

Then ask the agent to import 800-53 and CSF 2.0 (`import_source`; CSF's
catalog sits on the same host as 800-53's, so it is named by `url` on the
first watch), seed the controls (`seed_controls`) and load the references
(`import_crosswalk`, `format` `nist-csf2-xlsx`). Adopting a version stays
yours.

To keep a framework current without asking, set its watch to import: the
worker then imports the catalog whenever the publisher's file changes, and
with `--queue-mapping` queues the new requirements for the Mapping agent.
An agent can do the same with `set_watch_import`, and queue mapping at any
time with `queue_mapping`:

```sh
uv run pallas watch-import wat_nist_sp_800_53 --as alice --licence "Public domain" \
    --queue-mapping --rationale "Keep 800-53 current"
```

Propose a change to a control, and decide it:

```sh
uv run pallas propose-control --as alice --rationale "CSF maps here" \
    '{"type": "activate", "common_control_id": "cc_ac-2", "owner": "dana"}'
uv run pallas proposals --for alice
uv run pallas decide <proposal_id> accept --as alice --rationale "Agreed"
```

## Documents

People first, from the company's directory: Microsoft Entra ID, Google
Workspace or Okta. Each person's unit is their department; someone with no
department is put in `(no unit)` and listed, so it can be fixed in the
directory. Disabled, suspended and guest accounts are left out, and someone
no longer listed has left.

```sh
export PALLAS_DIRECTORY=entra   # or google, or okta
export PALLAS_ENTRA_TENANT=acme.onmicrosoft.com PALLAS_ENTRA_CLIENT_ID=... PALLAS_ENTRA_CLIENT_SECRET=...
# google: PALLAS_GOOGLE_CREDENTIALS=key.json PALLAS_GOOGLE_ADMIN=admin@acme.com
# okta:   PALLAS_OKTA_URL=https://acme.okta.com PALLAS_OKTA_TOKEN=...
uv run pallas sync-directory --dry-run              # who would be read; writes nothing
uv run pallas sync-directory --as alice
```

Entra needs an app registration with the `User.Read.All` application
permission. Google needs a service account with domain-wide delegation for
`admin.directory.user.readonly`, acting as an administrator. Okta needs an
API token, or an OAuth token with `okta.users.read`. Without a directory, a
JSON list does the same:

```sh
echo '[{"email": "dana", "unit": "Engineering", "manager": "olga"}]' > people.json
uv run pallas import-people people.json --as alice
```

Write a policy as Markdown, marking each requirement with `[S]`:

```markdown
# Access Policy

[S] Access to production requires multi-factor authentication.
```

Propose it, have the governance function accept it as a draft, then approve
and publish it as the approver:

```sh
uv run pallas new-document --as olga --rationale "We have none" --file access.md \
    '{"kind": "policy", "key": "ACC", "title": "Access Policy", "owner": "olga", "approver": "anton"}'
uv run pallas decide <proposal_id> accept --as alice --rationale "Agreed"
uv run pallas draft-approval doc_pol_access_policy --as anton --rationale "Ready"
uv run pallas approve <approval_id> --as anton
```

The statement is now `[S-ACC-001]`. To change the policy, edit the published
text, keep the identifiers, and `pallas redraft doc_pol_access_policy
access.md --as olga --rationale "..."`.

```sh
uv run pallas acknowledge doc_pol_access_policy --as dana
uv run pallas acknowledgement-status doc_pol_access_policy --as olga
uv run pallas feed acknowledgements
git init published && uv run pallas publish --repo published --as alice
```

Map a statement to a control, and see what does not yet hold together:

```sh
uv run pallas candidates stm_ACC_001
uv run pallas map stm_ACC_001 cc_ac-2 --relationship subset_of --as olga \
    --rationale "MFA is part of account management"
uv run pallas gaps
uv run pallas gaps --source src_nist_csf_2.0 --full
```

Procedures and guidelines stay where their teams keep them. Pallas indexes
each one under the standard it implements, then reads it from Google Drive
or GitHub, and records the SHA-256 of its text, when the store says it last
changed, and the text, saying whether it is new, unchanged, changed, missing,
or back:

```sh
uv run pallas register-document --as dana --rationale "Ours" \
    '{"kind": "procedure", "title": "Access review", "owner": "dana",
      "implements": "doc_std_access", "location": "https://github.com/acme/ops/blob/main/access.md"}'
export PALLAS_DOCUMENT_STORES=drive,github PALLAS_GITHUB_TOKEN=...
export PALLAS_GOOGLE_CREDENTIALS=key.json   # a service account the documents are shared with
uv run pallas read-documents --as alice
```

A location is a `docs.google.com` or `drive.google.com` link or
`gdrive:<file id>`, or a `github.com/<owner>/<repo>/blob/<ref>/<path>` link
or `github:<owner>/<repo>/<path>[@<ref>]`. A Google Doc is read as plain
text, a Sheet as CSV, a PDF by its text. For GitHub Enterprise, set
`PALLAS_GITHUB_API`; for Drive files only a user can read, set
`PALLAS_GOOGLE_DRIVE_AS` to that user, with domain-wide delegation.

`approve` and `acknowledge` are the two things only a person does. In a
shared deployment they are done in the web view, signed in; on the command
line they are typed by the person named in `--as`.

## Legal entities

```sh
uv run pallas draft-entity-change --as alice --key bank --name "Example Bank SA" \
    --fact financial_entity=true --fact jurisdictions=FR,DE \
    --rationale "Licensed as a credit institution by the ACPR."
uv run pallas entity-changes --as alice
uv run pallas commit-entity-change ech_... --as alice     # in person
uv run pallas link-entity sys_payments ent_bank --as sam \
    --evidence "Its workloads sit in AWS organisation o-bank." --rationale "From the catalog."
uv run pallas decide prop_... accept --as alice --rationale "The evidence is clear."
uv run pallas entities --as alice
```

A fact is a name and a value: true or false, a word, or a list of words.
The usual names are `listed`, `covered_entity`, `business_associate`,
`financial_entity`, `critical_ict_provider` and `jurisdictions`. Entities
are shown only to the governance function and audit. With the web view
running, a change waiting to be committed is under Approvals.

A third party is drafted the same way, with `--third-party`, and the
systems that depend on it are proposed and decided:

```sh
uv run pallas draft-entity-change --as alice --key acme --name "Acme Payments Ltd" \
    --third-party --fact jurisdictions=GB --fact data_kinds=personal,cardholder \
    --fact contract=MSA-2024-17 --fact contract_end=2027-02-28 --rationale "New supplier."
uv run pallas link-third-party sys_payments ent_acme --as sam --service "card processing" \
    --evidence "Contract MSA-2024-17." --rationale "From the contract."
uv run pallas entities --as alice --kind third_party
```

A system is linked only once it has been read from the catalog. Scoping
rules read the facts of the entity decided to operate a system; a draft
change to an entity shows the rules that read the facts it changes and
what they would then decide for the systems it operates.

## Systems and scoping

Read the catalog from Nomos, either with a token of Pallas's own from the
identity provider, by client credentials (register a confidential client for
Pallas, and grant it Nomos's feeds there), or with a static token
(`NOMOS_FEED_TOKENS` there grants it):

```sh
export PALLAS_NOMOS_URL=https://nomos.example.com
export PALLAS_OIDC_ISSUER=https://id.example.com          # where the token comes from
export PALLAS_NOMOS_CLIENT_ID=... PALLAS_NOMOS_CLIENT_SECRET=...
# or: export PALLAS_NOMOS_TOKEN=...
uv run pallas sync-catalog --as alice      # a snapshot the first time, then the changes
uv run pallas systems
```

`--snapshot FILE [--changes FILE]` reads the same lines from files instead.
Then say where a source applies:

```sh
uv run pallas propose-scoping-rule --as sam --source src_pci-dss_4.0.1 \
    --condition '{"all": [{"attr": "system.data_kinds", "contains": "cardholder"},
                          {"not": {"attr": "system.retired", "is": true}}]}' \
    --rationale "It applies where cardholder data is stored, processed or transmitted."
uv run pallas decide prop_... accept --as alice --rationale "Agreed."
uv run pallas scoping sys_... --source src_pci-dss_4.0.1    # why, with the values read
uv run pallas propose-scoping-decision sys_... out --as sam --source src_pci-dss_4.0.1 \
    --rationale "A lab system holding synthetic data only."
uv run pallas gaps                                          # includes unscoped systems
```

A condition is a tree of `all`, `any` and `not` over comparisons of one
attribute with a constant: `contains` for the sets `data_kinds`,
`hosted_in` and `serves`; `is` for `customer_facing`, `contains_ai` and
`retired`; `is` or `in` for `criticality`; and any of them for
`entity.<fact>`. `{"supplier": <condition>}` holds where some third party
the system depends on meets the inner condition, in which `supplier.<fact>`
reads that supplier's facts:

```json
{"supplier": {"all": [{"attr": "supplier.data_kinds", "contains": "personal"},
                      {"not": {"attr": "supplier.jurisdictions", "contains": "DE"}}]}}
```

A rule names a source, not a version: it holds for
whichever version is adopted. A system is unscoped for every adopted source
and every source or document a rule names, until a rule or a decision says
in or out.

## Adoption and expected controls

An agent of the governance function drafts the adoption of a version, with
a profile if only part of it applies; a person in the governance function
commits it:

```sh
uv run pallas adopt src_nist_sp800_53_5.2.0 --as alice-agent --exclude PE --exclude PS \
    --rationale "Our baseline; physical and personnel security are the landlord's"
uv run pallas adoptions --as alice                 # with what each would do to every system
uv run pallas commit-adoption adp_... --as alice
```

Each system's expected controls are then derived and kept in step:

```sh
uv run pallas expected sys_...                     # --as-of 2026-12-01 for a past date
uv run pallas explain-expected sys_... sc_...      # every path, or why it is not expected
uv run pallas what-if '[{"type": "set_attribute", "system_id": "sys_...",
                         "attr": "data_kinds", "add": "health"}]'
```

A system's owner asks for an exception; the control's owner decides it in
person:

```sh
uv run pallas request-exception sys_... sc_... --as sam@example.com --until 2027-06-30 \
    --reason "The engine cannot use external keys" --instead "Two named operators only" \
    --rationale "Replacement is due in June"
uv run pallas draft-exception-decision exc_... grant --as dana --rationale "Agreed"
uv run pallas commit-exception-decision exd_... --as dana
uv run pallas lapse-exceptions                 # daily: exceptions past their end lapse
```

The governance function opens an audit; its auditors read the package and
ask for evidence, which the control's owner answers:

```sh
uv run pallas draft-audit --as alice --name "PCI DSS 2026" --from 2026-01-01 --to 2026-12-31 \
    --source src_... --system sys_... --auditor ann@audit.example --rationale "Annual"
uv run pallas commit-audit aud_... --as alice        # or under Approvals in the web view
uv run pallas audit-package aud_... --as ann@audit.example --out package.json
uv run pallas audit-bundle aud_... --as ann@audit.example   # the same, as a zip to hand over
uv run pallas raise-evidence-request aud_... sys_... --sub-control sc_... \
    --as ann@audit.example --request "The Q4 access review" --rationale "Sampled"
uv run pallas answer-evidence-request evr_... --as dana \
    --reference https://... --rationale "Signed off on 2026-12-15"
```

## Platform agents

Queue mapping jobs for a source and run them. This uses Claude Code in
headless mode under this machine's Claude login, with Pallas's tools for the
role and nothing else. The image has Claude Code too: in Docker, set
`PALLAS_AGENT_BACKEND=claude-code` and `CLAUDE_CODE_OAUTH_TOKEN` (from
`claude setup-token`) for the worker. That is one person's login, for testing
only.

```sh
uv run pallas queue-mapping src_nist_csf_2.0 --as alice --limit 2
uv run pallas run-jobs
uv run pallas jobs --as alice
```

For production there are two more backends. Both run Pallas's tools in the
worker, under the job's identity; neither has yet been run against the live
API.

```sh
uv run pallas run-jobs --backend claude-api          # the worker drives the model
uv run pallas agents sync                            # once, and after a change to a role
uv run pallas run-jobs --backend managed-agents      # Anthropic hosts the session
```

Both need credentials for the Claude API: `ant auth login`, or
`ANTHROPIC_API_KEY`. With Managed Agents, everything an agent reads passes
through a session Anthropic keeps until it is deleted, so the governance
function decides whether it may be used before it is.

The other roles are queued the same way:

```sh
uv run pallas queue-reviews --as alice    # documents coming due, or questioned by results
uv run pallas queue-catalog --as alice    # systems the scoping rules cannot settle
uv run pallas queue-audit --as alice      # evidence requests, for the Audit agent to draft
uv run pallas queue-conformance --as alice  # procedures read new or changed, against their standard
uv run pallas import-text standard.pdf --as alice --key iso27001 --version 2022 \
    --name "ISO/IEC 27001" --publisher ISO --licence "ISO licence" --withhold-text \
    --rationale "We are certified against it"               # one ingest job per section
uv run pallas watch https://csrc.nist.gov/projects/cybersecurity-framework --as alice \
    --name "NIST CSF" --publisher NIST --source-key nist_csf --rationale "Adopted"
uv run pallas fetch --as alice                              # a watch job where words changed
uv run pallas events --open
uv run pallas queue-impact <event_id> <old_source_id> <new_source_id> --as alice
uv run pallas queue-briefings --as alice
uv run pallas notifications --as olga
```

`fetch` reads only the addresses on the watch list, and only over https.
The machine it runs on must be allowed to reach them.

Evaluate an agent. This empties its database, which must be named
`..._eval`:

```sh
export PALLAS_EVAL_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_eval
uv run pallas eval mapping                      # or review, ingest, watch, impact, briefing
uv run pallas eval mapping --repeat 3 --instructions draft.md
uv run pallas eval crosswalk --oscal-dir . --workbook csf2.xlsx --sample 8
```

With `PALLAS_EVAL_BAR` set (a share of checks, such as 0.9), an agent
applies at once what needs no person (a mapping that changes no expected
control, an import, seeding) only while its role's latest evaluation, on
the model the agents run (`PALLAS_AGENT_MODEL`), meets the bar and is no
older than `PALLAS_EVAL_MAX_AGE_DAYS`. Below it, mappings become proposals
and imports are left for a person. Record a run where it counts, as a
person in the governance function:

```sh
PALLAS_DATABASE_URL=... uv run pallas eval mapping --repeat 3 --backend claude-api \
    --model claude-opus-5-5 --record --as alice
```

A run made on another machine is recorded from the JSON it printed, without
running it again:

```sh
PALLAS_DATABASE_URL=... uv run pallas eval mapping --record-from mapping.json \
    --model claude-opus-5-5 --as alice
```

`list_eval_standing` says where each role stands, and why. Results so far are in
`docs/agent-evals.md`.

A proposal a person rejected is where a role was wrong, so a new case can be
drafted from one (STACK 32). A person starts each draft, reads it, and
confirms it; nothing in Pallas calls a model for this by itself:

```sh
export PALLAS_EVAL_DRAFTS=./eval-drafts PALLAS_EVAL_CASES=./eval-cases
uv run pallas eval-draft --list                 # rejected proposals with no case yet
uv run pallas eval-draft prp_0042               # one call to a model; keeps a draft
uv run pallas eval-confirm eval-drafts/mapping/prp_0042.toml --as alice --held-out
```

## Sign-in, the tools over HTTP, and the web view

The commands above use a local connection where you say who is acting. For
a shared deployment, people sign in through your identity provider:

```sh
export PALLAS_OIDC_ISSUER=https://your-idp.example.com     # any OpenID Connect provider
export PALLAS_OIDC_AUDIENCE=pallas                         # what agents' tokens are issued for
export PALLAS_MCP_URL=https://governance.example.com/mcp   # where the tool interface is published
uv run pallas serve --http --host 0.0.0.0 --port 8000

export PALLAS_OIDC_CLIENT_ID=... PALLAS_OIDC_CLIENT_SECRET=...   # the web view's registration
export PALLAS_PUBLIC_URL=https://governance.example.com    # redirect URI is <this>/callback
export PALLAS_SESSION_SECRET=$(openssl rand -hex 32)
uv run pallas web --host 0.0.0.0 --port 8080
```

A person is identified by the token's `email` claim (set
`PALLAS_OIDC_PRINCIPAL_CLAIM` to use another), which must match the names
used for owners, approvers and people. Put both behind TLS.

The web view is where a person reads a document, accepts it, and approves a
version. `pallas approve` and `pallas acknowledge` remain for local use.

Its Proposals page lists every open proposal the person signed in may
decide, grouped by kind, each with what is needed to decide it: for a
mapping, the requirement in the publisher's words, the common control, what
the relationship means, the agent's confidence and reasons, the job it came
from, what is already mapped and what accepting would do to each system's
expected controls; for a scoping rule, the rule in words and how it would
fall across the systems. Each is accepted or rejected there, with a reason,
or several at once. Deciding a proposal is not human-only, so it needs no
fresh sign-in; an agent can still decide one on its person's instruction.

A service reads a feed with a token from the same provider, once the
governance function has granted it:

```sh
uv run pallas grant-role --as alice --to svc-nomos --role reader:acknowledgements \
    --rationale "Nomos checks acceptance"
curl -H "Authorization: Bearer $TOKEN" https://governance.example.com/feeds/acknowledgements/snapshot
```

A service can use a token of its own instead, from a confidential client
registered for it with the provider and the client-credentials grant. Pocket
ID issues such a token for the client itself; on the feeds, and only there,
Pallas takes it as `client:<client id>`, so grant the feed to that:

```sh
uv run pallas grant-role --as alice --to client:2f1c...e9 --role reader:expected-controls \
    --rationale "Nomos reads the expected controls"
TOKEN=$(curl -s -d grant_type=client_credentials -d client_id=$ID -d client_secret=$SECRET \
    https://id.example.com/api/oidc/token | jq -r .access_token)
```

The expected controls are read the same way, with `reader:expected-controls`:
a snapshot first, then the changes after the cursor it gave.

```sh
curl -H "Authorization: Bearer $TOKEN" https://governance.example.com/feeds/expected-controls/snapshot
curl -H "Authorization: Bearer $TOKEN" "https://governance.example.com/feeds/expected-controls/changes?after=184223"
uv run pallas feed expected-controls --after 184223      # the same, at the command line
```

For tools outside the family, the same snapshot as OSCAL: a catalog of the
common controls and a profile per system of what is expected of it.

```sh
curl -H "Authorization: Bearer $TOKEN" -o expected.zip https://governance.example.com/feeds/expected-controls/oscal
uv run pallas export-oscal expected/                     # or expected.zip
```

The criticality tiers are published once a person in the governance
function confirms their wording, on the web view's Tiers page or here;
Nomos reads them with `reader:criticality-tiers`. An agent can prepare
the wording (`draft_tiers`) or a role grant (`draft_role_grant`) for a
person to commit under Approvals.

```sh
uv run pallas tiers                                       # the wording, confirmed or not
uv run pallas set-tiers --as alice --starting --rationale "As DESIGN 4.4 has them"
uv run pallas set-tiers --as alice --tier-3 "Anything else." --effective-from 2027-01-01 \
    --rationale "Plainer"
curl -H "Authorization: Bearer $TOKEN" https://governance.example.com/feeds/criticality-tiers/snapshot
```

What Pallas's own agents did is published too, as the `agent-work` feed:
every job with the model, a digest of what it was told and the tokens it
used, and every change a job made or proposed with what became of it. It
holds no text anyone wrote, and is read with `reader:agent-work`. A job is
also told what people decided on its role's recent proposals. Both follow
[AGENTS-CONVENTION.md](AGENTS-CONVENTION.md), which all five services are
to keep.

In production the worker does on a clock what the commands above do by
hand. It skips what is not configured, and says so:

```sh
export PALLAS_NOMOS_URL=https://inventory.example.com    # catalog and results, every 15 minutes
export PALLAS_NOMOS_CLIENT_ID=... PALLAS_NOMOS_CLIENT_SECRET=...  # read with a token of Pallas's own
export PALLAS_ALETHEIA_URL=https://risk.example.com       # what is at stake, beside exceptions
export PALLAS_AGENT_BACKEND=claude-api                   # run agents' jobs
export PALLAS_PUBLISH_REPO=/srv/policies                 # publish approved versions
export PALLAS_WEBHOOK_URL=https://hooks.slack.com/...    # deliver notifications
export PALLAS_DIRECTORY=okta                             # people, every 6 hours
export PALLAS_DOCUMENT_STORES=drive,github              # indexed documents, daily
uv run pallas worker                                     # ticks every minute
uv run pallas worker-status                              # what runs, how often, how it went
uv run pallas worker --once --only deliver               # one task, now
```

What it looks like, with a small made-up example (`scripts/screenshots.py`
makes these):

**What is waiting on you**

![What is waiting on the person signed in](docs/screenshots/home.png)

**Approving in person**: a change to a legal entity, and a new version of a
policy shown exactly as it will be published.

![A change to a legal entity and a new version of a policy, each to be approved in person](docs/screenshots/approvals.png)

**Reading and accepting a policy**

![A published policy, with the button to accept it](docs/screenshots/document.png)

## Running with Docker

`compose.yaml` runs the web view, the worker and PostgreSQL with pgvector,
from the image published to `ghcr.io/mikecb/pallas` (see
[Which image runs](#which-image-runs)).
The database is brought up to date before the web view and the worker start.
Put the settings in an `.env` file beside it:

```sh
POSTGRES_PASSWORD=...                       # letters and digits
PALLAS_OIDC_ISSUER=https://id.example.com
PALLAS_OIDC_AUDIENCE=pallas
PALLAS_OIDC_CLIENT_ID=... PALLAS_OIDC_CLIENT_SECRET=...
PALLAS_PUBLIC_URL=https://governance.example.com   # redirect URI is <this>/callback
PALLAS_SESSION_SECRET=...                   # openssl rand -hex 32
```

```sh
docker compose up -d                        # the web view on port 8080
docker compose logs server | grep "setup code"   # then sign in at /claim with it
docker compose exec server pallas worker-status
docker compose --profile mcp up -d          # the tools over HTTP too, on port 8000
```

Until Pallas is set up, the server prints a one-time setup code to its log
(or takes `PALLAS_SETUP_CODE`, at least 16 characters). The first person to
sign in at `/claim` with it, signed in within 15 minutes, becomes the first
member of the governance function (STACK 23); `pallas bootstrap` still does
the same from a shell. Any command above runs the same way, with `docker compose exec server pallas`.
The worker's settings (`PALLAS_NOMOS_URL`, `PALLAS_AGENT_BACKEND`, and the
rest) are passed through from `.env` when set. The embedding model is kept
on a volume, so it is downloaded once.

### Which image runs

Every image is built from `main` by `.github/workflows/image.yml`, and carries
signed build provenance and a signed bill of materials.

| Tag | What it is |
| --- | --- |
| `edge` | The newest build of `main` |
| `sha-<commit>` | The build of one commit |
| `latest`, `0.2.0` | A release: the image already built for the tagged commit, not a rebuild |

`compose.yaml` runs `latest` unless `PALLAS_IMAGE` is set in `.env`.
`scripts/verified-pull.sh` sets it. It pulls a tag, checks that the image's
provenance says it was built in this repository, by that workflow, from
`main`, and only then pins the image's digest in `.env`:

```sh
scripts/verified-pull.sh --up        # the latest release
scripts/verified-pull.sh edge --up   # follow main
```

It needs `docker` and [`gh`](https://cli.github.com). To check an image by
hand:

```sh
gh attestation verify oci://ghcr.io/mikecb/pallas@sha256:<digest> \
  --repo mikecb/pallas \
  --signer-workflow mikecb/pallas/.github/workflows/image.yml \
  --source-ref refs/heads/main
```

To release, raise `version` in `pyproject.toml` in a pull request, then tag
the merged commit `v<version>` and push the tag. The tag must match the
version and be on `main`, and the image for that commit must verify.

## Connect an agent

An agent on your own machine reaches Pallas's tool interface over HTTP,
signed in as acting for you. It needs no database and no shell on the
server. Register a public client for agents at your identity provider, with
the device code grant allowed (in Pocket ID, an OIDC client that is public),
and list it on the server:

```sh
export PALLAS_OIDC_AGENT_CLIENTS=claude-laptop     # comma-separated; on `pallas serve --http`
```

Then on your machine, once (`uv tool install .` puts `pallas` on your `PATH`, where
Claude Code will look for it):

```sh
pallas agent-login --issuer https://your-idp.example.com --client claude-laptop
# Open https://your-idp.example.com/device?code=ABCD-EFGH and confirm the code ABCD-EFGH.
claude mcp add-json pallas --scope user \
  '{"type":"http","url":"https://governance.example.com/mcp","headersHelper":"pallas agent-token --headers"}'
```

`pallas agent-token --headers` renews the token when it is near its end, so
the sign-in lasts as long as the provider's refresh token. Each entry the
agent writes records you as its principal and the agent client as the
agent. What only a person may do (approving, adopting, committing) still
waits for you in the web view. A provider whose access tokens do not carry
your email, as Pocket ID's do not, is asked for it at its userinfo endpoint.

For development, the repository's `.mcp.json` starts the server on stdio
against a local database instead. Say who the agent acts for:

```sh
PALLAS_PRINCIPAL=alice claude
```

Ask it what sources are held, to find the controls a requirement relates
to, to map one, or to propose a sub-control. A change to a control waits as a
proposal; whoever it is for will find it under `list_my_actions`.

Searching is also there from the command line:

```sh
uv run pallas search "incident response plan"
```

The first search embeds every requirement, which takes about a minute for
the two NIST sources; after that only what has changed is embedded.

The embedding model (`BAAI/bge-small-en-v1.5`, about 70 MB) is downloaded
from Hugging Face the first time it is needed and runs on CPU; no text leaves
the machine. Set `PALLAS_EMBEDDER=hashing` to do without it.

`--version` is the publication's version where the file's differs: NIST's CSF
2.0 file calls itself 1.2.1. For a source whose text may not be stored, add
`--withhold-text`.

## Signing in on the command line

Locally, `--as` names who is acting, and whoever holds the database's
address is trusted to say so. A deployment can ask for more (STACK 20).
Register a public OIDC client at the provider with the device code grant
for people's own sign-in (not one listed for agents), and set:

```sh
export PALLAS_CLI_SIGN_IN=token            # default `as`: trust --as as before
export PALLAS_OIDC_CLI_CLIENTS=pallas-cli  # sign-in clients whose tokens are a person's own
export PALLAS_CLI_CLIENT=pallas-cli        # the one `pallas login` uses
```

Then every command that takes `--as` or `--for` needs a token naming that
person: `pallas login` gets one by device code and keeps it, renewed, in
`~/.config/pallas/cli-token.json`, or set `PALLAS_TOKEN`. A token from
`pallas agent-token` acts as that agent: it can draft and propose, and
never approve, publish, grant, adopt or decide. Those need your own token,
from a sign-in at the provider in the last 15 minutes (the token's
`auth_time`), as in the web view. The database's address stays an
administrator's secret: this closes the command line, not the database.

## Tests

```sh
export PALLAS_TEST_DATABASE_URL=postgresql://pallas:pallas@localhost/pallas_test
uv run pytest -q
```

The tests need the database and empty it. Set `PALLAS_OSCAL_DIR` to a folder
holding the two NIST files above to also run the test that ingests them.

CI also checks formatting, lint and types:

```sh
uv run ruff format --check . && uv run ruff check . && uv run mypy
```
