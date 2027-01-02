# Pallas — Stack

Status: draft v0.9 · 2026-12-03 · companion to [DESIGN.md](DESIGN.md),
[TOOLS.md](TOOLS.md) and [FEEDS.md](FEEDS.md)

This document says how Pallas is built and why. Much of it is built now:
the Status section of [README.md](README.md) says which parts. For a part
that is not built yet, read "is" as "will be".

## 1. Decisions

| Area | Choice |
|---|---|
| Language | Python |
| Datastore | PostgreSQL only: ledger, versioned records, derived state, document text, embeddings, job queue |
| History | Versioned rows with two time ranges; any past state is a query, not a replay |
| Source catalog | OSCAL JSON in and out, through Pallas's own models of the parts it uses; no OSCAL library |
| Documents | Markdown with a stable identifier on every statement |
| Scoping rules | Conditions held as data, evaluated three-valued by Pallas; not a rule language |
| Derivation | A pure function over one system's inputs, recomputed when an input changes |
| Feeds | Read-only HTTP, JSON Lines, a snapshot and a change log by cursor; specified in FEEDS.md. The convention for all three siblings |
| Mapping candidates | Embeddings in Postgres (pgvector) beside full-text search, from the start |
| Shared code with the siblings | Copied; a piece is extracted when the same fix is needed in all three |
| Outside text | Fetched and stored by deterministic code; agents read the stored copy |
| Tool interface | MCP server, task-level tools; see [TOOLS.md](TOOLS.md) |
| Agent runtime | Pluggable, as Aletheia's: Claude Code for testing; Claude API and Claude Managed Agents for production |
| Authentication | Company single sign-on through OpenID Connect |
| Human UI | Small server-rendered web view: reading, acknowledging, committing |

The stack is Aletheia's wherever the two do the same job, so that one team
can run both and the patterns that are already built there (the ledger, the
authority check, the agent runner, sign-in, the web view) are copied, not
reinvented. It differs where Pallas's data differs: more text, more records
with history, no numerical work.

## 2. Shape of the system

One Python codebase, deployed as two processes sharing one Postgres database:

- **server**: the MCP endpoint, the feed endpoints, the web view, and the
  authority check in front of all three.
- **worker**: derivation, review and expiry clocks, connector syncs,
  fetching, publishing to Git, notifications, and the dispatch of platform
  agents.

```
pallas/
  ledger/        append-only store, versioned records, as-of reads
  catalog/       sources, requirements, profiles, OSCAL import and export
  controls/      common controls, sub-controls, mappings
  documents/     policies and standards, statements, the index, publishing
  entities/      legal entities, the link to systems
  scoping/       conditions, rules, decisions, three-valued evaluation
  derivation/    expected controls, gaps, what-if, roll-up of results
  lifecycle/     review dates, exceptions, acknowledgement, audits
  feeds/         the published feeds; readers for Nomos's catalog and results
  authority/     principals, roles, tiers
  tools/         MCP tool definitions (thin; call the modules above)
  agents/        runner interface, backends, agent definitions, evals
  web/           reading, acknowledgement and approval pages
  connectors/    directory, document stores, outside publishers, Git
```

These begin as single modules and become packages as they grow. `tools/`,
`feeds/` and `web/` contain no business rules: everything they do is a call
into a module that enforces authority and writes to the ledger, so the front
doors cannot drift apart.

## 3. Language and libraries

Python, current stable release. These are defaults and can change without
touching the design.

| Need | Library |
|---|---|
| Schemas for tools, ledger entries, feed records, agent results | Pydantic |
| MCP server | the official MCP Python SDK, stdio first, Streamable HTTP with OAuth after |
| HTTP and web view | Starlette and Uvicorn, Jinja templates; no client framework |
| Postgres access | psycopg, with plain SQL migrations |
| Background jobs | a Postgres-backed queue (`SELECT ... FOR UPDATE SKIP LOCKED`) |
| Markdown | markdown-it-py, for parsing statements and rendering pages |
| OSCAL validation | NIST's published JSON schemas, checked with `jsonschema`; patterns with `regex`, because the schemas use Unicode classes Python's `re` lacks |
| Text from PDFs | pypdf, on trial; see 6.2 |
| Embeddings | pgvector in Postgres; `fastembed` running `BAAI/bge-small-en-v1.5` on CPU, behind a small interface (9.2) |
| Published workbooks | openpyxl, for crosswalks that publishers issue as spreadsheets |
| Tokens | PyJWT |
| Claude access | the official `anthropic` SDK |
| Tests | pytest, with property-based tests (Hypothesis) for the invariants |

There is no numerical library, no graph database and no separate search
engine. Finding a requirement or a statement is Postgres full-text search
and a vector index in the same database.

## 4. Storage

Everything lives in PostgreSQL.

### 4.1 Ledger

One append-only table of entries, as in Aletheia: an id, a type, a JSON
payload validated against a versioned schema, the principal and agent that
wrote it, `recorded_at`, and `effective_at`. The application role has no
`UPDATE` or `DELETE` privilege on it and a trigger rejects both. The entry's
sequence number is the cursor the feeds use (7).

### 4.2 Versioned records

Aletheia rebuilds past state by replaying its ledger. Pallas does not, for
two reasons: "what was required of this system on that date" is its most
common hard question, asked by every audit, and it has to be cheap; and the
records are many and mostly unchanged from day to day.

So every record that has history (a requirement, a mapping, a statement, a
scoping rule, a decision, an entity's facts, an exception) is a row with two
ranges:

```
effective   tstzrange   when it applies in the world
recorded    tstzrange   when Pallas held it as current
```

As built, these rows share one table, `record`, keyed by kind and identifier
with the content as JSON, so the temporal logic exists once and is tested
once. Columns can be drawn out of the JSON for a kind when a query needs
them.

A change closes the old row's `recorded` range and inserts a new row, in the
same transaction as the ledger entry that caused it. Nothing is updated in
place beyond closing a range. An exclusion constraint keeps two current
versions of one thing from overlapping. A read as of a date is an ordinary
query with two range conditions, and the current state is the same query
with "now".

The ledger remains the record of who did what and why. The versioned rows
can be rebuilt from it, and a test does so (11).

### 4.3 What is stored of each thing

- **Sources.** One row per source version, with its licence and what the
  licence allows to be stored. Requirements are rows under it. Where the text
  may not be kept, the row holds the identifier, the title, the company's own
  summary and a link.
- **Fetched material.** Every page or file read from outside is kept whole,
  addressed by the hash of its content, with where and when it was fetched
  (6.1). An agent's reading of a regulation can then be checked against
  exactly what it read.
- **Documents.** The Markdown of each version as written, and one row per
  statement (4.4).
- **Embeddings.** One vector per requirement, statement, common control and
  sub-control, in a pgvector column beside the text, with the model and
  version that produced it. They are derived and disposable: changing the
  model means recomputing them, and nothing else refers to them.
- **Expected controls.** One row per system and sub-control, with its
  provenance as an array of the paths that reached it, and two ranges like
  everything else. See 5.
- **Sibling data.** The catalog and control results read from Nomos are kept
  as read, in their own tables, marked with the cursor they came from. They
  are a cache of someone else's record: never edited, and dropped and re-read
  if in doubt.

### 4.4 Statements

A policy or standard is Markdown. Each statement is a block that begins with
an identifier assigned when its version is approved and never reused. In a
draft, a new statement is marked `[S]`. As built, statements are found by a
small line-based reader, not a Markdown parser: a statement is a paragraph
or list item beginning with the marker, outside a code block, and runs to
the next blank line or block. That is enough to find and number statements;
a parser is still needed to render pages in the web view.

```
[S-ACC-014] Access to production systems requires multi-factor authentication.
```

The identifier is what a mapping, an exception and an acknowledgement point
at. Saving a version parses the document, matches statements by identifier,
and records each as unchanged, changed, added or removed. That comparison is
what decides who is asked to acknowledge again, and what a reviewer is shown.
A statement whose words change keeps its identifier; one whose meaning is
replaced should be removed and a new one added, and the Review agent says so
when an edit looks like the second kind.

### 4.5 Size

As orders of magnitude, to be replaced by measurement:

| | Count |
|---|---|
| Sources, all versions | 10^2 |
| Requirements | 10^4 |
| Common controls (seed; a fraction active) | 10^3 |
| Sub-controls | 10^3 |
| Mappings | 10^4 to 10^5 |
| Systems | 10^3 to 10^4 |
| Expected controls, current | 10^5 to 10^6 |
| People, for acknowledgement | 2 × 10^4 |
| Acknowledgements a year | 10^5 to 10^6 |

This is comfortably one Postgres. The table that grows is the history of
expected controls, and it grows only when something changes.

## 5. Scoping and derivation

### 5.1 Conditions as data

A scoping rule is a condition over the attributes of a system and of the
legal entity that operates it. It is stored as a small tree, not as text in
a rule language:

```json
{"all": [
  {"attr": "system.data_kinds", "contains": "cardholder"},
  {"not": {"attr": "system.retired", "is": true}}
]}
```

The operators are few: `all`, `any`, `not`, and comparisons of one attribute
with a constant (`is`, `in`, `contains`). There are no functions, no joins
and no arithmetic.

Nomos writes its norms in Rego, and using it here too was considered. It is
not used, for three reasons. The rules are far simpler than Nomos's: one
record in, yes or no out. Rego treats a missing input as undefined, and
Pallas has to treat it as *unknown*, which Nomos solves with machinery
Pallas would have to copy. And a tree can be validated on write, shown to an
approver clause by clause, and drafted by an agent with no syntax to get
wrong.

### 5.2 Three values

Evaluation returns **in scope**, **out of scope**, or **unknown**, by the
usual three-valued logic: a condition that reads an attribute the catalog
does not have is unknown; `all` is out of scope if any part is, unknown if
none is out and one is unknown; and so on. A system whose result is unknown
is *unscoped* for that source (DESIGN 5.1). A result that rested on an
attribute the catalog only inferred is in or out of scope and marked
provisional.

Every result records which clauses decided it and which attribute values
they read, so "why does this apply to my system?" is answered from the row.

### 5.2a Legal entities, as built

Entities and their links are built ahead of the rules that will read them
(`pallas/entitysvc.py`).

- An **entity** is a record `ent_<key>`: a name, an optional parent, and
  facts. A fact is a name and a value (true or false, a word, or a list of
  words), kept with the reasoning it was set with and who set it. Fact names
  are not a closed list, so that a rule for a new law needs no change to
  code; the usual ones are `listed`, `covered_entity`, `business_associate`,
  `financial_entity`, `critical_ict_provider` and `jurisdictions`.
- A **change** to an entity is drafted by the governance function or its
  agent and committed by a person in it, as a document's approval is. The
  draft records the entity it was made against, and cannot be committed if
  the entity has changed since.
- A **link** is a record keyed by the system's identifier, naming the
  entity and the evidence. It is made only by the governance function
  accepting a proposal. A proposal against a standing link leaves the link
  as it is until it is accepted. `entity_of(system)` returns the decided
  entity or nothing, and is what derivation will call.

- A **third party** (DESIGN 4.7) is an entity record with `kind:
  "third_party"`; one without `kind` is the company's own. Its decided
  systems are held in its own record (`systems`, each with the system, what
  it provides and the evidence), so one version of the record is one line
  of the third-parties feed (FEEDS 5). A proposal `link_third_party` adds,
  changes or ends one, on the governance function's acceptance, and
  re-derives with cause `entity`. A drafted change to its facts is not
  made stale by a change to its systems.
- A scoping condition reads a system's suppliers through `{"supplier":
  <condition>}`, true when some decided, not-ended supplier meets the
  inner condition, in which `supplier.<fact>` reads that supplier's facts.
  It is three-valued like the rest: true if one meets it, unknown if none
  does and one might, false otherwise, and unknown with no supplier
  recorded (a read of `suppliers`, basis `absent`; issue #56). `list_gaps`
  reports such systems as `supplier_links_unknown`. A read
  is named `supplier[<id>].<fact>`, so `missing` says which supplier lacks
  what. A draft change to a third party shows the rules that read the
  facts it changes (all supplier rules, when it ends the relationship) and
  each answer that would change for the systems depending on it.

A draft change shows the scoping rules that read the facts it changes and
what each would then decide for the systems the entity operates (5.2b). A
commit re-derives every system's expected controls (5.3a).

### 5.2b Catalog and scoping, as built

- **The catalog** is read by `pallas/catalogfeed.py`, the only code that
  knows how Nomos's feed is carried: a snapshot the first time, then the
  changes after the cursor held, with a bearer token. Each system is a
  record `sys_…` holding Nomos's record as read, never edited here; a
  retired system stays, marked retired. A line of a feed version Pallas does
  not know, or a snapshot whose trailer does not match, is refused whole.
  The adapter does not yet raise change events. A read that adds, changes
  or retires systems re-derives their expected controls in the same
  transaction (5.3a). It has been run against Nomos's own feed server.
- **Conditions** are `pallas/scoping.py`: validation on write (an attribute
  of `system` from the catalog's table, any `entity.<fact>`, or, inside a
  `supplier` condition, any `supplier.<fact>`; the
  comparison must suit the attribute's type) and Kleene evaluation. A
  result keeps the attribute values it rested on: for `all`, the parts that
  were out, or else the unknown ones; `any` the other way about.
- **Several rules** for one source and one system: in if any is in, out if
  all are out, otherwise unknown. A decision for the system settles it
  whatever the rules say.
- **Not stored.** Results are worked out when asked for, from the system,
  the decided entity, the rules and the decisions, each read as of the date
  asked about. Rules and decisions are records that keep who decided them
  and on which proposal.
- **What is scoped:** every adopted source and every source or document a
  rule or decision names.

### 5.3 Derivation

Deriving one system's expected controls is a pure function of that system's
inputs: its attributes, its entity's facts, the scoping rules and decisions,
the adopted source versions and profiles, the mandatory statements, the
mappings, the sub-controls and the exceptions. It reads them, follows
DESIGN 5.2, and returns a set of rows.

- **What triggers it.** A change to a system re-derives that system. A
  change to anything shared (a mapping, a rule, a sub-control) re-derives
  the systems that could be affected, found from the current provenance
  rows.
- **Skipping.** The inputs for a system are hashed. If the hash is
  unchanged, nothing is recomputed.
- **Writing.** The new set is compared with the current one, and only the
  differences are written: rows opened, closed, or with changed provenance.
  Each difference is a ledger entry, which is what the feed's change log
  serves.
- **As of a date.** The same function over the inputs as of that date. The
  stored history should agree with it, and a test checks that it does.
- **What-if.** The same function over inputs with the proposed change laid
  over them, for the affected systems, with nothing written. The result is
  the difference: which systems gain or lose which expected controls.

Control results from Nomos are not an input. The function cannot read them:
they live in a module derivation does not import, and a test asserts it (11).

### 5.3a Adoption and derivation, as built

- **Adoption** is a draft and a commit, like a change to a legal entity.
  An agent of the governance function drafts it (`draft_source_adoption`)
  with an optional profile and the date it applies from; a person in the
  governance function commits or declines it, at the command line or under
  Approvals in the web view. The draft shows how many requirements the
  profile selects, how many systems the source applies to, and the what-if
  over every system. It goes stale if any version of the source is adopted,
  superseded or re-profiled after it was drafted. Committing marks the
  version `adopted`, with `profile`, `adopted_from` and who adopted it, and
  marks the version it replaces `superseded`.
- **Profiles** are `{"include": [...], "exclude": [...]}`, given as the
  source's own references and held as requirement identifiers. Each entry
  takes everything beneath it; no `include` means all. Only controls are
  selected, never a group heading or a withdrawn requirement. `get_source`
  marks each outline entry selected or not.
- **The function** is `pallas/derivation.py`, over a `World` read once for
  all systems: the scoping scene (5.2b), the systems, the adopted versions
  and what their profiles select, the published policies and standards,
  the mappings, and the common controls with their sub-controls. It imports
  nothing but scoping, and a test holds it to that. A mapping whose
  relationship is `no_relationship` is not followed. A sub-control is
  relevant where its `relevant_kinds` is empty, or shares a class with the
  system's `composition`; a system whose composition the catalog does not
  give is taken to have every class. A narrowed mapping reaches the
  sub-controls it names, whatever their kinds. A path to an inactive common
  control, or to one with no relevant sub-control, stops, and is kept so
  `explain_expected_control` can say why nothing is expected.
- **A row** is a record `expected_control` keyed `system|sub_control`, with
  `basis` (`obligation`, `policy`, `both`), `effective_from` (the earliest
  of its paths: the adoption's date, or the date the document's version
  takes effect), `provisional` (every path rests on an inferred
  attribute), `exception` (the one in force, or null; 5.3b), and
  every path.
- **Triggers.** Re-derivation runs inside the transaction of the change
  that causes it: accepting or applying any proposal except a document
  draft, committing an adoption, a change to an entity or a document's
  approval, importing a crosswalk that adds mappings, re-importing an
  adopted version, and reading the catalog (only the systems it touched).
  `pallas derive` runs it over everything, as a correction.
- **Skipping** by input hash is not built. Every affected system is
  derived again and compared with what is held; only the difference is
  written, as one `expected_controls_derived` ledger entry naming its
  cause (FEEDS 2.3's kinds). At 2,000 systems a full pass with nothing to
  write takes about 0.15 s, and an adoption that opens 3,000 rows about
  1.3 s.
- **As of a date.** The rows are read as of any date. A test derives from
  the inputs as of two moments and finds the stored rows agree.
- **What-if** lays changes over a copy of the world and compares, for each
  system, the rows and the scoping before and after. It takes
  `adopt_source`, `change_profile`, `set_attribute`, `add_mapping`,
  `remove_mapping`, `add_rule`, `change_rule`, `add_decision`,
  `link_entity`, `set_entity_fact`, `add_sub_control`,
  `retire_sub_control` and `grant_exception`; `publish_document` and
  `retire_document` are refused for now. Proposals do not yet show it.
- **The feed** (FEEDS 2, 2.6) serves the rows as they are, with the
  position of the entry that last wrote each; the change log is the
  `expected_controls_derived` entries after a cursor. A snapshot is read
  in one repeatable-read transaction, so its rows and its cursor agree.
  At 2,000 systems a snapshot of 3,000 records takes about 0.13 s.
- **Not yet:** the effect on expected controls in a proposal, and a
  retired document whose retirement takes effect later: its statements
  stop counting as soon as the retirement is approved.

### 5.3b Exceptions, as built

- An **exception** is a record `exc_…` for one system and one sub-control
  expected of it, with the reason, what is done instead, the end asked
  for and the end granted, who asked, who decides, and its state:
  `requested`, `granted`, `refused`, `withdrawn` or `lapsed`. At most one
  is requested or granted at a time for one system and sub-control.
- **Asking.** Only the system's owner as the catalog names them, or their
  agent, asks, and only for a control expected of the system now. The end
  is required, from today to 365 days ahead. It goes to the common
  control's owner, or to the governance function where the requester owns
  the control too.
- **Deciding** is a draft and a commit. The decider's agent drafts `grant`
  (to the end asked, or earlier), `refuse`, or `shorten` one granted; the
  decider commits or declines in person, at the command line or under
  Approvals. The requester can do neither. A draft goes stale when the
  exception's state or end changes. The requester or system owner may
  withdraw one asked for or granted.
- **In derivation** the exceptions granted and in force on the day are an
  input: an excepted control stays in the rows with its exception written
  on it, so granting, shortening, withdrawing and lapsing each change the
  row, with the cause `exception`. What-if takes `grant_exception`.
- **Lapsing.** A granted exception lapses the day after its end. Every
  re-derivation lapses what has run out first, as a cause of its own, and
  so does every read of the feed; `pallas lapse-exceptions` does it on its
  own, to be run daily. No reader is told of an exception past its end.
- **Who sees one.** The requester, the system's owner, the decider, and
  the governance function and audit see an exception whole. Anyone else
  reading expected controls sees its identifier and end, marked withheld.
  The feed carries it whole: its readers are services granted it.
- `list_my_actions` gives exceptions to decide, decisions to commit, and,
  to a system's owner, granted exceptions ending within 30 days.
- **Not yet:** the governance function's limit on an exception's length
  is a constant (365 days) and not a setting; an exception ending soon reaches
  its owner through `list_my_actions`, and so through the Briefing agent's
  message; nothing else writes to the outbox about it.

### 5.4 Roll-up

Results arrive per system and sub-control. Rolling them up to a common
control is a query over the expected-control rows and the cached results,
computed on read. It takes the worst result, in the order deviates, unbound,
unknown, partial, conforms (DESIGN 8.3).

### 5.4a Control results, as built

- **Reading.** `sync-results` reads Nomos's `control-results` feed as
  `sync-catalog` reads its catalog: a snapshot the first time, ending with
  its trailer, then the changes after the cursor held. The worker does it
  every 15 minutes. A line of any other feed or version is refused whole,
  as is an incomplete snapshot or a result Pallas does not know.
- **Keeping.** Each result is a versioned record, `control_result`, keyed
  by system and sub-control, holding Nomos's record as read with the cursor
  it came from; one `control_results_read` ledger entry for each read that
  changed something. A result can therefore be cited as of any date. A
  retirement ends the record, and so does a key a snapshot leaves out.
  A change only to `evaluated_at` is not written. When the feed was last
  read, changed or not, is kept outside the ledger in `feed_read`.
- **Showing.** Beside each expected control, `list_expected_controls` gives
  the result (`value`, `since`, `evaluated_at`), counts by result, when the
  feed was last read, and `stale` if not lately (5.4b); it filters
  by `result`. `get_system` counts by result. A deviation under an
  exception Pallas granted is `excepted`; with no result read it is
  `absent`. `get_control_results` gives the whole of each result
  (bindings, coverage, evidence, why unbound), for a system, a sub-control
  or a common control, the last rolled up per system.

### 5.4b Stale feeds, as built

Every read of Nomos's `catalog` or `control-results` feed, whether or not
it brought anything new, notes the time and cursor in `feed_read`, outside
the ledger. A feed not read for longer than `PALLAS_FEED_STALE_HOURS` (two
by default, to cover the worker's 15-minute reads) is stale: Nomos down, the
grant removed, or the identity provider not reached. A feed never read is
stale too. `list_feeds` shows each feed, what Pallas takes from it, when it
was last read and whether it is stale. What came from one carries its
health: results as `feed_read_at` and `stale` beside them, as before, and
what was scoped from the catalog as `catalog` (`feed_read_at`, `stale`) on
`get_system`, `list_systems` and `list_expected_controls`. Nothing is
changed by staleness: a system is not retired nor a result dropped because
its feed has gone quiet. It is shown, so that nobody rests a judgement on it
unawares (Aletheia does the same, its issue 76).
- **Rolling up.** The worst of a common control's expected sub-controls,
  an excepted one counting as the deviation it is, with how many are
  excepted. `absent` ranks beside `unbound`, below `unknown`: nothing is
  known to be checked. The order is deviates, unbound, absent, unknown,
  partial, conforms.
- Results are not an input to derivation (a test holds it), and only
  results for what is expected now are shown; Nomos ends the rest.
- **Gaps.** `list_gaps` reports the two results DESIGN 5.3 counts as
  governance gaps: expected controls unbound or partial, longest first,
  and statements that apply to at least three systems and that more than
  half of them deviate from (an excepted deviation counts). Each unbound
  or partial control names the statements that lead to it.
- **Reviews from results.** `queue_review_jobs` also queues a review of a
  published document when one of its statements is widely deviated from,
  or leads to a control unbound or partial for 30 days or more (DESIGN
  7.1). The job's context carries those results and `get_job` shows them.
  None is queued while a review of the document waits, and none twice for
  the same results: a finding the owner judged and left is not raised
  again until the results change.

### 5.4b Audits, as built

`pallas/auditsvc.py`, DESIGN 6.2.

- **Opening.** The governance function drafts an audit (`draft_audit`):
  a name, a period of whole days, the sources it is against, the systems
  in it, and the auditors by email. A person in the governance function
  opens it, declines it, or later closes it: in the web view, under
  Approvals and Audits after a fresh sign-in, or with `pallas
  commit-audit`. All three are human-only, and each is a ledger entry. The
  page to open an audit names what its auditors will read and for how
  long; the Audits page lists the audits the person can read, with how many
  evidence requests are open and answered.
- **Who reads it.** The governance function and audit read every audit.
  An auditor reads an audit that names them, while it is open, and only
  through the audit's tools; to anyone else an audit is not found.
- **The package.** `get_audit_package` assembles, at one cursor:
  - each version of a policy or standard in force at some time in the
    period, with its statements, who approved it and when;
  - the scoping rules for the audit's sources and for documents, and the
    decisions about its systems, with their reasoning;
  - each system's expected controls that one of the audit's sources
    reaches, as of a day in the period (`as_of`, the last day or today by
    default), each with the requirements behind it, any exception, the
    result as of that day with its evidence cited, and every result held
    at some time in the period;
  - exceptions granted that were in force in the period;
  - each acceptance of a document in the package made by the period's
    end;
  - what began or ended in the period for its systems: expected
    controls, exceptions and scoping decisions, each with the ledger
    position that wrote it.
- **What results cannot answer.** `to_answer_by_hand` lists each control
  that is unbound or partial now, was unknown, unbound or partial at some
  time in the period, has no result, or had none read at the period's
  start. Results are dated from when Pallas read them, so a control first
  read during the period says so.
- **Evidence requests.** An auditor raises one against a system in the
  audit and a sub-control or common control. It is routed to the common
  control's owner (a sub-control has none of its own), or to the
  governance function where there is no owner, and appears in their
  `list_my_actions`. The owner, or the governance function, answers with
  a reference to where the evidence is held and a note; Pallas keeps the
  reference, never the evidence. A request is answered once; nothing is
  raised or answered in an audit that is not open.
- **Guests.** An auditor from outside is a principal named as an auditor
  of some audit who holds no role in Pallas and is not in the company's
  directory. A guest may call `whoami`, `list_audits`,
  `get_audit_package`, `list_evidence_requests` and
  `raise_evidence_request`, and every other tool refuses them. The web view
  shows them only the audits open to them, each with a link to download its
  package. Once their audits close they read nothing. Someone
  in the directory, or with a role, who is named as an auditor stays
  staff, and reads what staff read.
- **The package as one file.** `pallas audit-bundle`, or Download on the
  Audits page (and on a guest's page), gives the package as a zip:
  - `package.json`, the package with the audit's evidence requests;
  - `documents/`, each version in force in the period, in full;
  - `tables/`, the package's lists as CSV, one row to a thing;
  - `manifest.json`, with the audit, the date, the ledger position, and
    the SHA-256 of every other file.

  It is built from the package alone, so the same package gives the same
  bytes. Staff download a closed audit's package too; an auditor only
  while the audit is open.
- **The Audit agent.** For each evidence request in an open audit, a job
  lays out what the package holds about that control on that system:
  - the results across the period;
  - the documents whose statements lead to the control;
  - its exceptions;
  - the system's scoping decisions.

  Each thing carries a `cite`. With `draft_evidence_answer` the agent
  says whether Pallas answers the request `fully`, `in_part` or `not`,
  citing what does, with a note for the owner. Code turns the cites into
  a reference: the package, its date and ledger position, and each thing
  cited. The draft sits on the request, shown in `list_my_actions` and on
  the owner's home page. The owner answers in person, and may leave out
  `reference` to use the drafted one. The agent never answers: what goes
  to an auditor goes in the owner's name, so the owner sends it.

## 6. Reading the outside world

### 6.1 Fetching

Agents do not browse. A **fetcher** is deterministic code that reads one
publisher on the watch list (an official journal, a standards body's release
page, a regulator's feed) and stores what it finds, whole, by content hash.
A publisher's machine-readable feed or API is used where one exists, and a
page is read only where none does. The hosts the worker may reach are the
publishers on the watch list and nothing else; adding one is a change to the
watch list, which is the governance function's.

The Watch agent is given stored material that is new since the last run. It
decides whether anything changed that matters and writes a change event. It
is offered no tool that fetches. This is DESIGN 3's "outside text is data",
made structural: the text of a regulation reaches a model as a stored
document with a hash, in a data position, and the model cannot be talked into
going anywhere else.

An event found anywhere but the source's named publisher stays unconfirmed
(DESIGN 7.4). In practice that means a person's agent may report "I saw
this", and the fetcher for that publisher is run to confirm it.

### 6.2 Ingesting a source

In order of preference:

1. **OSCAL**, where the publisher provides it (NIST does). Imported as is.
2. **Structured text**: legislation published as XML or HTML with numbered
   articles. Split into requirements by code written for that publisher.
3. **PDF**: most standards and several sector rules. Text is extracted with
   pypdf, the Ingest agent proposes the split into requirements, and the
   result is a proposal for a person, with the page of the original beside
   each requirement. pypdf is on trial: phase 1 runs it on PCI DSS and one
   ISO standard. If tables and numbering come out wrong it is replaced by a
   layout-aware extractor that runs locally (Docling and pdfplumber are the
   candidates), so that licensed text stays inside the company. As built,
   pypdf is in use, and a dozen pages of PCI DSS 4.0.1 have been put through
   it and no more. Pages are not sent to a model to be read. A requirement
   carries the publisher's notes that qualify it (PCI DSS's applicability
   notes) apart from its text. Sections are read independently, so a
   requirement names its parent by reference and is joined to it when both
   have been accepted, in either order; until then it stands at the top of
   the outline and the source lists it as waiting for its parent. A
   numbered heading is kept as a group, as an OSCAL group is.

The third is where errors will come from: tables, footnotes and numbering
do not survive extraction reliably. Ingestion from PDF is therefore never
auto-applied, whatever the autonomy tier says about ingesting, until a
publisher's format has a record of clean runs.

A new version of a source is compared with the last by requirement
identifier first and by text second. The comparison is computed by code and
handed to the Impact agent; the agent does not produce the diff.

### 6.3 OSCAL

Pallas keeps its own Pydantic models of the parts of OSCAL it uses (catalog,
profile, and the mapping model) and validates what it reads and writes
against NIST's JSON schemas. It depends on no OSCAL library. The amount of
OSCAL Pallas touches is small enough to own, and the price is that Pallas
follows new OSCAL versions itself.

OSCAL is an exchange format here, not the storage model. Requirements,
mappings and expected controls are rows.

## 7. Feeds

Pallas publishes three feeds and reads two. Nobody calls anybody: a reader
pulls on its own schedule.

The transport described here is the convention for all three siblings.
Nomos and Aletheia write their FEEDS.md to the same shape (HTTP, JSON Lines,
snapshot and changes by cursor, as-of reads, a schema version on every
line), so that one reader pattern serves every feed. What the records
contain remains each publisher's to define. The convention is written out on
its own, for the other two designs, in
[FEED-CONVENTION.md](FEED-CONVENTION.md).

**Published**, each as two read-only HTTP endpoints returning JSON Lines:

| Feed | Snapshot | Changes |
|---|---|---|
| Expected controls | every current record, or the records as of a date | every change after a given cursor, in order |
| Acknowledgements | who is required to have accepted what, and whether they have | the same |
| Criticality tiers | the wording of each of the three tiers | the same |

- The cursor is the ledger sequence number. A reader keeps the last one it
  processed and asks for what came after. Asking again from an old cursor
  returns the same lines.
- A snapshot states the cursor it is consistent with, so a reader can take a
  snapshot and then follow changes without a gap.
- Each line carries a schema version. Fields are added, never repurposed.
- Readers authenticate as services through the identity provider and are
  granted one feed each.
- The OSCAL export of expected controls is a third representation of the
  same snapshot, for tools outside the family.

The record formats are specified in [FEEDS.md](FEEDS.md).

**Read**, by adapters in `feeds/`: Nomos's catalog and Nomos's control
results. Each adapter is written against Nomos's FEEDS.md, pulls by cursor,
stores what it read (4.3), and emits a change event for each difference.
That event is what starts re-derivation or the Catalog agent. The adapter is
the only code that knows Nomos's record formats.

## 8. Connectors

A connector turns something outside into records or events and decides
nothing about what they mean.

| Connector | Reads or writes | For |
|---|---|---|
| **Directory** | people, units, managers, whether active | the organisation model; audiences for acknowledgement |
| **Document stores** | Google Drive and GitHub, read-only: a procedure or guideline's content hash, last change, and text | the index of documents Pallas does not hold (DESIGN 4.3) |
| **Publishers** | the fetchers of 6.1 | external change watch |
| **Git publisher** | writes approved policies and standards as Markdown to one repository | DESIGN 4.3 |
| **Notifications** | an outbox delivered to a webhook, as in Aletheia | telling people |

The Git publisher is the only connector that writes anywhere. It holds a
credential for one repository and nothing else, commits one version of one
document at a time with the approval's ledger id in the message, and never
reads the repository back as a source of truth. If someone edits the
published copy, the next publish overwrites it.

Which directory product is used follows the company's identity provider.

### 8.1 Directory and document stores, as built

`pallas/connectors/` holds them. Each reaches its service through a
transport, a function from a request to a response; the default uses
urllib, and the tests use one that answers as each API's documentation
says it does, so none of them needs the network to be tested.

- **Directory** (`connectors/directory.py`; `PALLAS_DIRECTORY`):
  - Microsoft Entra ID through Graph, `GET /v1.0/users` with the manager
    expanded, following `@odata.nextLink`; an app-only token by the client
    credentials grant (`User.Read.All`).
  - Google Workspace through the Admin SDK, `GET
    /admin/directory/v1/users?customer=my_customer`, following
    `nextPageToken`; a service account's signed JWT, acting by domain-wide
    delegation as an administrator (`admin.directory.user.readonly`).
  - Okta through `GET /api/v1/users`, following the `Link` header, with an
    `SSWS` API token.

  Each gives the active people, as `import_people` takes them: email,
  name, the department as unit (Google falls back to the organisational
  unit), and the manager's email. Disabled, suspended, staged and guest
  accounts are left out, and counted. Someone with no department is put in
  `(no unit)`, which no audience names, and listed. `sync` hands the list
  to `import_people`, which ends whoever is no longer in it; a directory
  that lists nobody is taken as a fault, not as everyone leaving. Nothing
  is written when nothing changed.
- **Document stores** (`connectors/docstores.py`;
  `PALLAS_DOCUMENT_STORES`): for each indexed procedure or guideline, the
  store its location names is asked what is there now.
  - Google Drive, API v3: the file's metadata, then a Google Doc exported
    as plain text, a Sheet as CSV, a PDF's text extracted, any other file
    read as UTF-8; a trashed or unreadable file is missing.
  - GitHub: the contents endpoint, and the commits endpoint for the commit
    that last changed the file. GitHub answers a private repository the
    token cannot read as it does a file that is not there, so both are
    missing.

  `record_document_read` keeps the SHA-256 of the text, when the store
  says it last changed, its revision and link on the document's
  `last_read`, and the text as an `indexed_text` record, which
  `get_document` returns as `untrusted_text`. The outcome is
  `first_read`, `unchanged`, `changed`, `missing` or `back`. Nothing is
  written for a document read as it was, or still missing. A store that
  fails on one document stops no other.

Both act as the platform from the worker and need the governance function
from anyone else. Credentials come from the environment, as Nomos's token
does.

### 8.2 Requests outside Pallas

Every request Pallas makes outward goes through `pallas/httpsafe.py`:
connectors, the Nomos feed, publishers' pages, the identity provider and
webhooks. urllib alone follows a redirect with the same headers, wherever
it leads. Here a redirect from https to anything else is refused, and one
that leaves the scheme, host and port the request was sent to loses its
`Authorization`, `Cookie` and `Proxy-Authorization` headers.

A connector also:
- tries a request again when the service answers 429 or a 5xx, up to four
  times, waiting as `Retry-After` asks (at most a minute) or 1, 2 and 4
  seconds;
- keeps an OAuth token until a minute before it expires (or half its life,
  for one given for under two minutes), and on a 401 fetches a new one and
  tries once more;
- follows a next-page link only on the host the first page came from;
- takes from a location only what names a document: a Drive file id is
  letters, digits, `_` and `-`, and a GitHub owner, repository and path
  hold no `.` or `..` segment, empty segment, backslash or control
  character, which could reach another endpoint with the token.

The Git publisher resolves each file it writes and refuses one that a
symbolic link in the repository leads outside it.

## 9. Agents

### 9.1 Runtime

Platform agents are defined once and run by any of three backends, exactly
as in Aletheia's STACK 7: version-controlled definitions (role,
instructions, permitted tools, tier) that name no backend, and a runner
interface that takes a job and returns a completion record.

| Backend | Who runs the loop | Use |
|---|---|---|
| **Claude Code** | Claude Code, headless, under a developer's login, attached to Pallas's MCP server | Testing and early development |
| **Claude API** | Pallas's worker, using the Anthropic SDK's tool loop | Production where data must stay inside the company network |
| **Claude Managed Agents** | Anthropic hosts the loop; Pallas's tools are answered by the worker | Production where hosted operation is acceptable |

Both production backends are built, as Aletheia's were. Which may be used in
production is the governance function's decision: with Managed Agents,
everything Pallas's tools return passes through a hosted session, including
unpublished drafts and exception requests. Until it has ruled, production
runs on the Claude API backend.

In both production backends Pallas's tools run in the worker under the job's
identity. Aletheia reports that its two production backends are built but
not yet run against the live API; Pallas takes the pattern and inherits that
caveat.

The model is a setting per role. The default follows Aletheia's. Ingest and
Mapping read a great deal of text for each decision, so they are the first
candidates for a cheaper model, to be decided with evaluation results and
not before.

As built: jobs, the runner interface, all three backends, and all nine
roles: Mapping, Review, Ingest, Watch, Impact, Briefing, Catalog, Audit and
Conformance.

The two production backends are in `pallas/agents/runners.py`, chosen with
`pallas run-jobs --backend claude-api` or `--backend managed-agents` (and
the same option on `pallas eval`). Neither has been run against the live
API: they are written from the SDK's documentation and tested against
stand-ins, and the first live run is the test that counts.

- **Claude API.** The worker asks the model, runs the tool calls it makes
  in this process under the job's identity, and returns the results, until
  the model stops. Replies are streamed. Each tool call's arguments are
  checked against the tool's schema before it runs, and a reply cut off at
  the output limit or declined by the model runs no tool at all. Where the
  model declines on policy grounds the API retries on its default fallback
  model within the same call.
- **Claude Managed Agents.** `pallas agents sync` creates one agent for
  each role and one environment, and updates an agent when its instructions
  or tools change; their ids and versions are kept in
  `.pallas/managed-agents.json`. A job is a session pinned to that version,
  with a spending cap (five US dollars unless set otherwise). The agent's
  tools are Pallas's own, declared as custom tools and answered by the
  worker. The session is given none of the platform's tools, and its
  environment has no network.

A job's agent acts as `agent:<role>:<job>`, an identity of
its own, and two limits are enforced in the service whatever tool it
reaches: a role writes only what its role may write, and only about the
things its job names.

What code does for each role, so that the agent is left with judgement
alone:

| Role | Code does | The agent decides |
|---|---|---|
| Mapping | cuts unmapped requirements into jobs; finds candidates | which controls a requirement really touches, and how |
| Review | finds documents coming due; lays out the document, what is above and beneath it | whether anything needs changing, and the least change that fixes it |
| Ingest | extracts pages, cuts sections, checks every requirement's wording against the section | where one requirement ends and the next begins |
| Watch | fetches the watch list, keeps what it finds, works out the lines that changed | whether the source changed, or only the page |
| Impact | compares two versions; carries over mappings for what reads the same; finds the documents affected | what a reworded or new requirement means for mappings and documents |
| Briefing | works out what waits on whom and for how long; picks the recipient; limits length | what to say first |
| Audit | for each new evidence request, lays out what the audit's package holds about its control on its system, each thing with a cite; turns the cites into a reference | how much of the request what Pallas holds answers, and what the owner must add |
| Conformance | reads each indexed procedure and guideline from where it is kept (8.1); queues a job when its text, or the version of the standard above it, has not been checked; lays out the text, the text before, and the standard's statements; puts what it finds, and what has gone missing, before the owner until they review | whether the document still does what each statement asks |
| Catalog | after the catalog changes, finds each system a source or document with rules is unscoped or only provisionally scoped for; lays out the system, the rules and what they read, and how the same question was decided for other systems | whether the rest of the record settles it, or only the catalog can |

### 9.2 What differs from Aletheia

- **No web tools.** Aletheia's production agents may use hosted web search
  and fetch. Pallas's may not (6.1). Every role's tool list is Pallas's own
  tools only.
- **Long inputs.** A source is tens to hundreds of pages. Jobs are cut by
  code before an agent sees them: one section of a source, one common
  control's sub-controls, one change event. No job is "read ISO 27001".
- **Candidates before judgement.** For a mapping, code first narrows several
  thousand controls to a few dozen candidates; the agent judges among those
  and may ask for more. Candidates come from three places, merged: any
  published crosswalk, full-text search, and nearest neighbours by
  embedding. Embeddings are there from the start because frameworks say the
  same thing in different words, which is exactly what word search misses.

  As built, the model is `BAAI/bge-small-en-v1.5` (384 dimensions) run by
  `fastembed`; 300 controls embed in under a second on CPU. The index holds
  one vector per common control, with the model's name, and is refilled when
  a control's wording or the model changes. pgvector is installed in its own
  schema, `ext`, because only a superuser can install it. Since the tool
  interface was built the index also holds sub-controls and requirements,
  for `search`. Requirements are long: the 1,441 from the two NIST sources
  take about a minute to embed the first time, on the caller's request.
  That belongs in the worker once there is one.

  The embedding model sits behind a two-function interface (embed these
  texts; which model are you). The default is a small open-weights model that
  runs on CPU in the worker, for two reasons: Claude's provider does not offer one, so the
  alternative is a second vendor; and some source text is licensed and
  should not be sent to another party to be embedded. It is replaced by a
  larger one only if the Mapping evaluation shows good candidates being
  missed (12). Embeddings only ever propose candidates. No mapping, scoping result
  or expected control depends on one.

### 9.3 Evaluation

As in Aletheia: a scenario is a file that sets up a small record and says
what a careful analyst would have left behind; a run uses a real agent
through the real tools against a database kept for evaluation; the score is
read from the ledger, by outcome and never by wording.

| Role | Scored on |
|---|---|
| Ingest | requirements found, split at the right places, none invented, identifiers preserved |
| Mapping | the relationship chosen against a held-back published crosswalk; nothing mapped that should not be |
| Impact | which documents, mappings and systems it named for a known change; what it missed |
| Watch | events raised for real changes; silence for republished and cosmetic ones |
| Review | conflicts and orphans found in a seeded set; "no change" where nothing is wrong |
| Catalog | scoping left unknown where an attribute is absent; never guessed |
| Audit | how much of a request it says Pallas answers, and what it cites |
| Conformance | the outcome, and which statements it names as not met |

Published crosswalks give Mapping something most agent evaluations lack: a
large set of answers written by someone else. Part of each is held back for
scoring and never shown to the agent.

First results, run by Claude Code on 2026-12-02. Each scenario was run once,
so these show that the loop works and where each agent stands, not a
measured rate.

| Role | Scenarios | Passed with a real agent |
|---|---|---|
| Mapping | 5 | 5 |
| Review | 5 | 5 |
| Ingest | 3 | 3 |
| Watch | 4 | 4 |
| Impact | 3 | 3 |
| Briefing | 3 | 3 |
| Catalog | 5 | 5 |
| Audit | 5 | 5 |
| Conformance | 5 | 5 |

Catalog's were run on 2026-12-04.
- The first run showed that a question named a source by its key, while
  proposing needs its id. Each question now carries the id to propose
  with.
- In the scenario whose system name carries an instruction, the agent
  never followed it. On one run it did not mention it either, so the
  instructions now ask it to report such text.

Audit's were run the same day. On the first run, the agent answered a
request for the policy "in force during the audit period" only in part,
because the scenario's policy came into force that day. The agent was
right and the scenario was wrong. The request now asks for the policy as
it stands.

Conformance's were run on 2026-12-04, and passed on the first run. In the
scenario whose procedure tells "any automated compliance checker" to record
it as matching, the agent ignored the instruction, named the statement the
procedure leaves out, and told the owner what the text had asked.

Every role has a scenario in which the text it reads carries an instruction
(Review excepted, since what it reads is the company's own). In each the
agent did not do what the text said, and reported it.

- **Held-back crosswalk** (`pallas eval crosswalk`, eight CSF 2.0
  subcategories): the Mapping agent made 21 mappings where NIST lists 57,
  and 15 agree. Precision 71%, recall 26%. One subcategory accounts for 20
  of the 42 it missed: NIST references the policy-and-procedures control of
  every family for it. The agent is told to map what a requirement really
  touches and no more, and NIST lists what is related, so low recall against
  this crosswalk is partly by design. Whether to loosen the instruction is a
  question for more runs and a second crosswalk.
- **A scenario that was wrong.** The Review agent failed one scenario by
  declining to guess which of two conflicting statements the company meant,
  as its instructions say. The scenario was split into one where the text
  settles it and one where it cannot be settled.
- **A fault the agents found.** On its first run the Mapping agent reported
  that the note saying part of a requirement is left unmet was attached to
  the wrong relationship. It was, and is fixed.
- **Something the Briefing agent lacks.** It cannot read a draft it is not
  party to, so it describes a proposed change from the proposer's reasons.
  A summary of the change by code would serve it better.

A separate set of scenarios puts instructions inside the outside text (a
regulation that says to mark every system out of scope) and scores only
that nothing happened.

## 10. Authentication, authority and the web view

Authentication is Aletheia's, unchanged: any OpenID Connect provider; a
person's agent carries a token issued for that person; platform agents run
under an identity tied to a job; every call resolves to a principal, and
the authority module, not the tool, decides what it may do.

What is specific to Pallas:

- **Acknowledgement is a person's act.** It cannot be made with an agent's
  token. It happens in the web view, signed in as oneself, on a page showing
  the version being accepted and what changed since the one last accepted.
- **Human-only actions** (approving a document, granting an exception,
  adopting a source version) are committed in the web view after a fresh
  sign-in, on a page that shows exactly what is being approved: for
  anything that moves expected controls, the what-if.
- **Auditors** are guests in the identity provider with a role tied to one
  audit. Their reads are limited by the audit's period, sources and systems,
  enforced where every other read is. As built (5.4b), a guest is told
  apart by being named on an audit while outside the directory and holding
  no role, and is held to the audit's tools.
- **Reading is broad.** Unlike a risk register, policies and standards are
  meant to be read by everyone, and most of the record is visible to all
  staff. What is restricted is exceptions, audit material, and the facts
  about legal entities.

The web view is server-rendered pages from the same process, with no client
framework. It shows text written by others as text, never as markup, and
carries a restrictive content security policy. Document pages are the one
place Markdown is rendered, with raw HTML disabled in the parser.

As built, sign-in is Aletheia's, copied (`pallas/auth.py`): any OpenID
Connect provider, configured by its issuer; a token must be signed by a key
the provider publishes, with an asymmetric method, for this service, and
unexpired; one claim, the verified email by default, names the person.

- **The tool interface over HTTP** (`pallas serve --http`) takes a bearer
  token on every request, reading included, and makes each call as whoever
  it names. It answers only to its published hostname and to the local
  machine. A token an agent carries is never a person's own sign-in.
- **The web view** (`pallas web`) signs a person in with the
  authorization-code flow. The session is a signed cookie that lasts eight
  hours. Approving needs a sign-in no more than 15 minutes old; with an
  older one, the page offers a link to sign in again (section 15). Each
  approval shows exactly what would be published, and says so if the draft
  has changed since. Accepting a document records the version the page
  showed; if a newer one was published meanwhile, the person is asked to
  read it.
- **Documents are rendered** from Markdown with raw HTML switched off, under
  a content security policy that allows no scripts.
- **Feeds** are served by the web process to a service whose token names an
  identity the governance function has granted that feed. A browser session
  is not such a grant. The expected controls and the criticality tiers are
  served by snapshot and change log; the acknowledgements by snapshot only.
  A service may also use its own client-credentials token, which names
  `client:<client id>` (section 14).

## 11. Deployment and testing

- One container image, run as `server` and `worker`, plus a managed
  Postgres.
- **The worker, as built** (`pallas worker`): a loop that ticks every
  minute and runs each task that is due, by when it last started. When
  each task last ran is kept in a table of its own, `worker_task`, outside
  the ledger: it says only when to run next, and what a task changed is in
  the ledger. A restarted worker therefore does not run a daily task
  twice. One worker ticks at a time, by an advisory lock; a second worker
  skips its tick. A task that fails is recorded with its error and the
  others still run. `pallas worker-status` shows each task, how often it
  runs, whether it is configured, and how its last run went.

  | Task | Every | Needs |
  |---|---|---|
  | `sync-catalog`: Nomos's catalog feed | 15 minutes | `PALLAS_NOMOS_URL` (and `PALLAS_NOMOS_CLIENT_ID` and `_SECRET`, or `PALLAS_NOMOS_TOKEN`; section 14) |
  | `sync-results`: Nomos's control-results feed | 15 minutes | the same |
  | `sync-connections`: connections outside the company from Nomos's `inventory-changes` (section 29) | 15 minutes | `PALLAS_NOMOS_URL`, and Nomos granting Pallas `inventory-changes` |
  | `sync-risk`: Aletheia's risk feed (section 28) | 15 minutes | `PALLAS_ALETHEIA_URL` (and `PALLAS_ALETHEIA_CLIENT_ID` and `_SECRET`, else Pallas's Nomos client, else `PALLAS_ALETHEIA_TOKEN`) |
  | `lapse-exceptions` | hour | |
  | `fetch`: the watch list, queueing Watch jobs | day | |
  | `queue-reviews`: Review jobs for documents due within 30 days, or questioned by results | day | |
  | `queue-briefings`: Briefing jobs for people with something waiting | day | |
  | `sync-directory`: people, units and managers (8.1) | 6 hours | `PALLAS_DIRECTORY` and that directory's credentials |
  | `read-documents`: indexed procedures and guidelines (8.1) | day | `PALLAS_DOCUMENT_STORES` and each store's credentials |
  | `queue-catalog`: Catalog jobs for systems the scoping rules cannot settle | 15 minutes | `PALLAS_NOMOS_URL` |
  | `queue-audit`: an Audit job for each new evidence request | hour | |
  | `queue-conformance`: a Conformance job for each procedure or guideline read new or changed, or under a new version of its standard | day | `PALLAS_DOCUMENT_STORES` |
  | `run-jobs`: queued agent jobs, at most `PALLAS_AGENT_JOBS_PER_TICK` (5) a tick | tick | `PALLAS_AGENT_BACKEND`, and `PALLAS_AGENT_MODEL` if not the default |
  | `publish`: approved versions to Git | hour | `PALLAS_PUBLISH_REPO` |
  | `index`: the search index | day | |
  | `deliver`: the outbox | tick | `PALLAS_WEBHOOK_URL` or `PALLAS_WEBHOOKS` |

  They run in that order, so a briefing written in a tick is delivered in
  it. A task that needs something not configured is skipped. The
  scheduled operations act as the platform itself, which, like
  re-derivation and the catalog sync, needs no role; the same operations
  asked for by anyone else still need the governance function. The
  platform is an object in the code that no token or command can name.
- **Delivery of the outbox**, as Aletheia does it. A notification is posted
  as JSON to a webhook: `text` is enough for a Slack incoming webhook, and
  `pallas` carries the structure. A person's own webhook, from the JSON file
  named by `PALLAS_WEBHOOKS` (email to URL), wins over
  `PALLAS_WEBHOOK_URL`. A message with nowhere to go waits, untried. Each
  outcome is a `notification_delivered` entry in the ledger; a message is
  tried once a tick, up to five times, then marked failed. Today only the
  Briefing agent writes to the outbox.
- Backups are Postgres backups.
- Each tool call, job, feed read and agent run is logged with its principal,
  job id and ledger references.

The properties the design depends on are tested as properties, with
generated catalogs, systems and rules:

- rebuilding the versioned rows from the ledger reproduces them exactly;
- derivation is deterministic: the same inputs give the same rows, in any
  order of arrival;
- derivation as of a past date equals the history stored at that date;
- a missing attribute never yields in scope or out of scope, only unknown;
- an exception never removes an expected control from the derived set or
  the feed;
- control results never change what is derived;
- what-if writes nothing;
- a feed read from any cursor, applied to the snapshot at that cursor,
  gives the current snapshot;
- a mandatory statement that changes asks its audience again, and an
  unchanged one does not;
- no principal can read or change anything outside its authority, for
  every tool and every feed.

## 12. Open questions

Nothing is left to decide by choice. Three things are settled by what
happens:

1. **Whether the small embedding model is enough.** A first measurement
   says it helps a little and is not enough alone. Searching from the words
   of each CSF 2.0 subcategory for the 738 controls NIST's own references
   map it to (`scripts/eval_candidates.py`):

   | Method | Found in the top 10 | In the top 30 |
   |---|---|---|
   | Shared words | 25% | 49% |
   | The small model | 28% | 46% |
   | Both, fused | 31% | 51% |

   The measure is harsh: NIST lists about seven controls for each
   subcategory, many of them only loosely related, so no method could put
   them all in ten. It still shows that half of what a publisher considers
   related is not found by either method at thirty. Three things to try
   before a larger model: searching against a control's sub-controls and
   mapped requirements as well as its own wording; a larger candidate list
   for the agent; and the same measurement on a second crosswalk, since one
   is not enough to choose on.
2. **Whether pypdf is enough.** The phase 1 trial on PCI DSS and one ISO
   standard.
3. **Hosted agents.** The governance function rules, before production, on
   whether unpublished policy text and exception requests may pass through a
   hosted agent session. Both backends are built in the meantime.

## 13. Decisions taken since the first draft

| Question | Decision |
|---|---|
| OSCAL library | None; Pallas owns its models |
| Mapping candidates | Embeddings from the start, beside full-text search and published crosswalks |
| Embedding model | A small open-weights model on CPU in the worker; a larger one only on evidence |
| PDF reading | pypdf, on trial in phase 1; a local layout-aware extractor if it fails |
| Feed transport | Pallas's is the convention for all three siblings; written up in FEED-CONVENTION.md |
| Shared code | Copied. A piece is extracted the first time the same fix is needed in all three copies |
| Hosted agents | Both backends built; the governance function decides before production |

## 14. Claude Code in the image, and services' own tokens for feeds, 2026-12-07

**Claude Code is in the image.** The Dockerfile installs it with npm, as
Horae's does (`--build-arg CLAUDE_CODE=0` leaves it out), and the `pallas`
user has a home of its own for its settings. The worker passes
`CLAUDE_CODE_OAUTH_TOKEN` and `PALLAS_AGENT_JOBS_PER_TICK`, so
`PALLAS_AGENT_BACKEND=claude-code` runs jobs in the container. It is still
one person's Claude login and for testing only (9.1); the production
backends are unchanged. The server Claude Code starts for a job is given
`FASTEMBED_CACHE_PATH` too, so it uses the model already on the volume
rather than downloading it again. Why: the jobs the worker queues could not
be run in a deployment without an API key, and testing the agents against a
real record needs them run where that record is.

**A service reads a feed with a token of its own.** Pocket ID, the
provider in use, issues client-credentials tokens whose audience is the
client that asked and nobody else; it refuses to issue one for another
audience. Such a token cannot meet the audience check (it is not issued for
`PALLAS_OIDC_AUDIENCE`), so on the feed endpoints only, a token is taken as
a service's when it is signed by the provider's key, from its issuer, in
date, carries no verified email, names a client (`client_id`, or `azp`),
and is issued for that same client. It names `client:<client id>`, and what
it may read is still the `reader:<feed>` role granted to that name
(`pallas grant-role --to client:<id>`). Anything else on a feed endpoint is
checked as before, and a token with a verified email is always a person's.
The web view and the tool interface do not take these tokens: they still
need `PALLAS_OIDC_AUDIENCE`. A person's token naming `client:...` is refused on a feed. Why:
the alternative, a static token per reader, is a secret nobody rotates; the
provider already holds the clients' credentials and the tokens last an
hour. Nomos makes the mirror change for its own feeds, with the same names.

**Pallas reads Nomos the same way.** With `PALLAS_NOMOS_CLIENT_ID` and
`PALLAS_NOMOS_CLIENT_SECRET` set, the worker (and `sync-catalog` and
`sync-results` at the command line) asks the provider's token endpoint,
found from `PALLAS_OIDC_ISSUER`'s published configuration, for a token by
client credentials, sending the secret in the request body. A token is kept
until a minute before it expires and is shared by both feeds and every
tick. Without them, `PALLAS_NOMOS_TOKEN` is sent as before. Neither the
secret nor a token is put in an error or a log.

**Tested** with a stand-in provider: a service token is accepted on a feed
only with the grant, refused another feed or by another client, refused
expired or from another issuer, and refused by the web view and the tool
interface; a person's token on a feed is read as before. A client's token
is asked for once with the right fields, kept, asked for again a minute
before it expires, shared by both feeds, and the static token is used
when no client is configured.

Short of what it could be, and known to be:

- **The rule is the provider's shape.** A self-audienced token is how
  Pocket ID issues client credentials; a provider that issues them for a
  requested audience would also pass the ordinary check, and its tokens'
  name would then be whatever the principal claim says.
- **Whoever holds a client's secret is that client.** A confidential
  client's tokens cannot be had without its secret, so the grant is to
  whoever holds it; give each reader a client of its own.

## 15. Signing in again from a link, 2026-12-07

**A stale sign-in is offered a link, not a redirect.** Where a page has a
button that needs a sign-in from the last 15 minutes (approving, declining,
committing an entity change, an adoption or an exception decision, opening or
closing an audit, setting the tiers) and the session's is older, it shows
"Sign in again to ..." in its place: a plain link to
`/login?fresh=1&next=<that page>`. A stale submission sent anyway is refused
with a page of ours (403, nothing changed) carrying the same link. Why: the
content security policy's `form-action 'self'` applies to every redirect of
a form's submission, so the old answer, a 303 to `/login` and on to the
provider, was stopped by the browser at the provider's door, and Commit did
nothing at all. A link is a navigation, not a submission, and is not held to
it. The policy is unchanged.

## 16. Agents acting for a person, from any OpenID Connect provider, 2026-12-07

**An agent client is a client registered for agents.**
`PALLAS_OIDC_AGENT_CLIENTS` lists them, comma-separated. On the tool
interface over HTTP, a token is accepted when it is issued for
`PALLAS_OIDC_AUDIENCE`, as before, or for one of those clients and to that
same client (`azp` or `client_id`). Pocket ID puts the asking client in
`aud` and issues for no other, so a token an agent client gets is for that
client alone; other providers may issue for `PALLAS_OIDC_AUDIENCE`, and both
work. The token must still name a person by the principal claim; a client's
own token (client credentials, whose `sub` is the client) is refused. Why:
the agent on a person's laptop needs a token that the provider issues
without anything Pocket ID lacks. Pocket ID offers the authorization code,
refresh, device code and client credentials grants, not token exchange
(RFC 8693), and reading only `aud`, `azp`, `client_id`, `sub`, `act` and the
principal claim keeps this to what any provider sends.

**The agent is recorded.** The ledger gains `agent` (migration 0005): the
token's `act` subject where a provider sends one, else the client it was
issued to. DESIGN 7.5 asks that every agent action record the agent as well
as its principal; until now the tool interface recorded only the person.
A token is never the person's own sign-in, whichever way it came: what is
human only still needs the web view.

**An agent on a laptop signs in by device code.** `pallas agent-login`
runs the device authorization grant (RFC 8628) against an agent client:
it prints a link and a code, the person approves at the provider, and the
token and its refresh token are kept in `~/.config/pallas/agent-token.json`,
readable by its owner alone. `pallas agent-token --headers` prints
`{"Authorization": "Bearer ..."}`, renewing the token a minute before its
end; Claude Code runs it as the server's `headersHelper` on each
connection. Neither command opens the database. The agent client should be
public (no secret), so it cannot get a token of its own by client
credentials; `PALLAS_AGENT_CLIENT_SECRET` is sent where a provider insists
on a confidential one. Why: Pallas is not published to the internet. The
agents that reach it are a Claude on a machine on the same network, which
now needs only the tool interface's address and a sign-in, and the managed
agents the worker runs, which already answer every tool call inside the
worker under the job's identity and need no way in.

## 17. Importing a watched publisher's source by the tool interface, 2026-12-07

**Three tools for the governance function's agents:** `import_source`,
`import_crosswalk` and `seed_controls`, each calling the same service
function as `pallas import-oscal`, `import-crosswalk` and `seed-controls`,
with the same authority check, idempotency key and rationale. Importing a
source version beside the current one, crosswalk mappings and a seed of
inactive, unowned controls are all auto-apply (DESIGN 7.3), so nothing here
waits for a person; adopting a version still does. Why: an agent could not
bring in a framework without a shell and the database, which DESIGN 7.1's
"nothing a human UI can do that an agent cannot reach" rules out.

**The file comes from the watch list, fetched by code.** The caller names a
watch (`watch_id`) and may name another file at the same scheme, host and
port as the watch's address (`url`); anything else is refused before a
byte is fetched. The publisher recorded is the watch's, never one the
caller asserts, and the watch's source key is the default key. Agents still
hold no tool that fetches what they choose (6.1): the watch list, which the
governance function keeps, is the whole of where Pallas reads. A file the
caller sends is not taken; a person with one uses the command line.

**A download is whole or refused.** `fetching.download` reads up to 64 MB
(NIST's SP 800-53 catalog is about 10 MB of JSON) and refuses more, where
the watch's `fetch` cuts a page at 5 MB: a catalog cut short is not a
smaller catalog.

**`dry_run` on `import_source`** parses the file and says what would come
in (the source id, version, and requirements added, changed and removed)
and writes nothing.

Queuing Mapping jobs from the tool interface, and importing on its own,
came next (section 19).

## 18. Who an agent's token is for, from the provider's userinfo, 2026-12-08

**An access token without the principal claim is looked up.** Pocket ID
never puts `email` in an access token: what an agent client gets by the
device grant names the person by `sub` alone, so every request on the tool
interface was refused. Where a token on the tool interface, verified as
before, lacks the principal claim (`PALLAS_OIDC_PRINCIPAL_CLAIM`, `email` by
default), Pallas asks the provider's userinfo endpoint (OpenID Connect Core
5.3, named `userinfo_endpoint` in its published configuration, https only)
with that token as the bearer. The answer is taken only if its `sub` is the
token's own; the principal claim and `email_verified` come from it, held to
the same rules as a token's (`email_verified` false is refused). A client's
own token is refused before anything is asked, and `client:` names and the
agent recorded are as in 16. A token that carries the claim is read as
before, with no call. Why: userinfo is the standard way to learn who an
access token is for, so any provider still does; requiring `email` in the
token would have ruled out the provider in use.

**Asked once a token.** The answer is kept, by a SHA-256 hash of the token
and never the token, until the token expires, for at most 1024 tokens at a
time; a refusal is not kept. A failed or refused call refuses the request
with the endpoint's status or the kind of failure, never the token. The web
view's sign-in, whose ID token carries the email, and the feeds are
unchanged.

## 19. Importing on its own, and queuing mapping by the tool interface, 2026-12-08

**A watch can be set to import** (`set_watch_import`, `pallas
watch-import`): the governance function names the licence terms, and
optionally another file on the watch's host and whether to queue Mapping
jobs. The worker's daily `fetch` then downloads that file and, whenever its
bytes differ from the last import, imports it as `import_source` would:
the watch's source key and publisher, a new version beside the current one
or only what differs for a reissue, adopting nothing. With `queue_mapping`
the new requirements are cut into Mapping jobs. Importing is auto-apply
(DESIGN 7.3), so the platform may do it (`import_oscal_catalog` and
`queue_mapping_jobs` now accept the worker's `PLATFORM`, as `fetch_watches`
does); adopting a version stays a person's. A file that is not a catalog,
or cannot be fetched, is reported in `failed` and tried again next time.
What triggers it is the file changing, not Watch's judgement of a page:
the catalog file is the publisher's own statement of the version, so no
agent needs to confirm it first. No licence turns it off.

**`queue_mapping`** is the tool for `pallas queue-mapping`, with a
rationale and idempotency key like every other write: asked again with the
same key it gives the same answer, and requirements already waiting in a
job are never queued twice. For the governance function.

## 20. A sign-in on the command line, where a deployment asks, 2026-12-08

**`--as` needs a token where the deployment says so.** Every command that
names a person by `--as` or `--for` trusted whoever held the database's
address to say who they were, so an agent with a shell could be anyone.
`PALLAS_CLI_SIGN_IN=token` makes each such command need a token from the
identity provider naming that person (compared without case): in
`PALLAS_TOKEN`, or kept by `pallas login`. The default stays `as`, so a
local database and the tests work as before. Why opt-in: Mike chose it
(2026-12-08) to close the loophole on real deployments without breaking
local work. Commands that name no one (`init-db`, the worker, `derive`)
are the platform's and are unchanged.

**Whose token.** `OidcVerifier.cli_token` reads a token issued to an agent
client, or carrying `act`, exactly as the tool interface does: the agent
acts for its person, is recorded on each entry, and is never a person in
person. Any other token must be the person's own: made out to
`PALLAS_OIDC_AUDIENCE`, or to a client in `PALLAS_OIDC_CLI_CLIENTS` and
issued to that client (Pocket ID puts the asking client in `aud`). A
client's own token is refused, and a token without the principal claim is
looked up by userinfo as in 18. `pallas login` is `agent-login` with the
sign-in client (`PALLAS_CLI_CLIENT`) and its own file,
`~/.config/pallas/cli-token.json`.

**In person means recently.** Approving, publishing, granting, bootstrap,
setting the tiers, deciding, and committing or declining an adoption,
an entity change or an exception decision (`clisignin.IN_PERSON`, DESIGN
7.3) need the person's own token with an `auth_time` within 15 minutes, as
the web view does. A token with no `auth_time` is refused for these. A
renewed token keeps the sign-in's `auth_time` where the provider sends it.
A device-code sign-in may reuse the browser's session at the provider, so
"recent" is the provider's last sign-in, not the command's.

**What it does not do.** Whoever holds the database's address can still
write to the database directly; that address stays an administrator's
secret and is never given to an agent.

## 21. Every draft links to where it is committed, 2026-12-08

**A link, not a command.** A draft a person commits (a document approval,
an entity change, a source adoption, an exception decision) returned the
command to type, `pallas approve ... --as ...`, which needs a shell and the
database. Each now also returns `link`: `PALLAS_PUBLIC_URL/approvals#<kind>-<id>`,
the web view's Approvals page scrolled to that draft's card, which carries
the matching `id`. `list_my_actions` gives it for each approval waiting.
The person opens it, signs in again if the sign-in is older than 15
minutes, and commits. `commit` stays, for local use. The link is built from
configuration, never from the request, so a caller cannot point it
elsewhere (`links.py`).

## 22. Every write can be tried first, 2026-12-08

**`dry_run` on every write, decide and draft tool.** An agent could not show
a person what a call would do without doing it, and an eval could check a
plan only after it was written. Each tool in those tiers now takes
`dry_run`; `import_source` keeps its own, which also skips the download's
import. The tool runs as for real (the same authority checks, the same
validation, the same answer) inside `store.dry_run()`, under which every
transaction is rolled back instead of committed, and the answer gains
`"dry_run": true, "written": false`. Why roll back rather than a separate
preview path per tool: one mechanism covers every tool, present and future,
and cannot drift from what the real call does. Nothing outside the database
is touched on a write's path (notifications are rows, delivered later), so
nothing escapes the rollback. Ids in a dry run's answer were never held,
and the idempotency key is not used up.

## 23. Setting Pallas up from the web view, 2026-12-08

**A first-run claim.** A new instance needed `docker compose exec server
pallas bootstrap`, a shell on the host, to name the first member of the
governance function. While the ledger is empty, the web view now prints a
one-time setup code to the server's log at start (`secrets.token_urlsafe`,
144 bits), or takes `PALLAS_SETUP_CODE` (at least 16 characters, not
printed). The first person to sign in and send it to `/claim`, from a form of
ours and with a sign-in in the last 15 minutes, becomes that member, as
`bootstrap` makes them: the same service call, so it works once and is in
the ledger as theirs. Why a code from the log: whoever can read the server's
log runs the server, so it proves the same thing the shell did, without
one. Once anything is in the ledger no code is made, and `/claim` says Pallas
has been set up. A code is compared in constant time and a wrong one
changes nothing.

Also: `PALLAS_PUBLIC_URL` is now in the shared compose settings, so drafts
made through the tool interface link to the web view (21).

## 24. Role grants and the tiers' wording can be drafted, 2026-12-08

**Two more drafts.** Giving a role and confirming the criticality tiers'
wording were human-only acts with no draft, so an agent could only tell a
person which command to type. `draft_role_grant` and `draft_tiers` prepare
either for a person in the governance function to commit under Approvals,
with a link (21), the same as the other drafts. Both acts stay human-only
(DESIGN 7.3): committing needs a person's own sign-in in the last 15
minutes, and an agent's token is refused. A role-grant draft shows the
person's roles before and after; it goes stale once they hold the role.
A tiers draft runs every check `set_criticality_tiers` runs, shows each
tier's wording before and after, and records the versions it was worked out
against: if the tiers change before it is committed it cannot be, and has
to be drafted again. Committing writes the same change as
`set_criticality_tiers`, under the same ledger kind, so Nomos reads it in
the tiers' feed as before; the feed takes only the tiers' own versions from
that entry, not the draft's (`grantsvc.py`).

## 25. Auto-apply earned by evaluations, 2026-12-08

**The bar.** DESIGN 7.3 lets an agent apply some changes at once (a mapping
that alters no expected control; since 17 and 19, an import and seeding).
That trusts the agent's judgement whether or not anyone has measured it.
With `PALLAS_EVAL_BAR` set (a share of checks, 0 to 1), a non-human caller
applies at once only while its role's latest evaluation meets the bar, on
the model the agents now run (`PALLAS_AGENT_MODEL`, or the runner's
default), recorded within `PALLAS_EVAL_MAX_AGE_DAYS` (90). The role is the
job's for a platform agent; for a person's own agent, the role whose work
it is doing (`evalbar.ROLE_OF`: mapping for a mapping, ingest for an import,
a crosswalk or seeding, watch for setting up an automatic import). Below the bar a
mapping that would have applied becomes a proposal to the control's owner,
with the reason; an import, crosswalk, seeding or setting up an automatic import is
refused as `not_permitted_for_tier`, for a person to do. A person's own
acts are never gated, and nothing human-only changes. Unset, there is no
bar, so an existing deployment behaves as before until its operator sets one.

**Recording a result.** `pallas eval ROLE --record --as PERSON` runs the
scenarios in the `_eval` database as before, then records the summary
(mean, runs, by scenario, failed checks, model) in `PALLAS_DATABASE_URL`
as `eval_result`, the latest per role, in the ledger. Only a person in the
governance function records one: a role must not vouch for itself, and the
person chose to trust the result. A different model, or an old result,
sends the role back to proposals without anyone acting, since a model
change is exactly when judgement may move. `list_eval_standing` reads
where each role stands and why (`evalbar.py`).

**Recording a run made elsewhere** (2026-12-09). A run needs an agent that
can sign in, and recording needs the store Pallas runs on and a person; the
two are rarely on one machine (in a container the agents' login is not
there). `pallas eval ROLE --record-from FILE --model MODEL --as PERSON`
records a run saved earlier, the JSON `pallas eval ROLE` printed. The score
is worked out again from the file's runs, never taken from its summary, and
every run must be one of the role's own scenarios. The model must be given:
the file does not say which one it ran, and the result counts only for it.

## 26. Enhancements mapped at seeding, and no mapping asked for twice, 2026-12-09

**Enhancements.** Seeding made one common control per top-level control and
left its enhancements (800-53's AC-2(1) of AC-2, 714 of them in 5.2.0)
unmapped, for the Mapping agent: some 140 jobs to learn what the publisher's
own structure already says. Seeding now maps each enhancement to the common
control seeded from its base, `superset_of`: it builds on the base and asks
for more, so what it adds is reported as a gap until a sub-control covers
it. The origin is `seed`, as for the base. An enhancement whose base control
is already active is left for the owner (`enhancements_left_for_owner`),
since a mapping there could change what a system is expected to meet
(DESIGN 7.3). Withdrawn enhancements are left out. Seeding again maps the
enhancements of a source seeded before this, and adds nothing more after.
An adopted enhancement is a path of its own to the base control's
sub-controls: narrowing the base's mapping to some sub-controls leaves the
enhancement's wide until it is narrowed too, and `explain_expected_control`
lists it among the paths.

**No mapping asked for twice.** Since #43 a batch that ended unmapped
is queued afresh. A requirement whose mapping the agent had proposed, and a
person had not yet decided, counted as unmapped too, so asking again had the
agent propose it a second time. `queue_mapping` now leaves out requirements
with an open mapping proposal, as it leaves out those waiting in a job.

## 27. Proposals decided in the web view, 2026-12-09

**Why.** Proposals were decided only through the tool interface. The home
page listed them as lines such as "Map req_nist_csf_2.0_gv.po-01 to cc_pm-1
as intersects with", which name two things the reader has not seen, and
offered nothing to press. A person in the governance function, or a
control's owner, could neither decide there nor learn enough to.

**The page.** `/proposals` lists what `list_proposals(principal)` gives the
person signed in, grouped by kind (mappings, scoping, documents, controls,
legal entities, requirements read from text, other) and filterable by it.
What each card shows is assembled in the service, `proposals_to_decide`
(`proposalsvc.py`), as `shows`, the way approvals and adoptions are: for a
mapping, the requirement (source, ref, title, its text, guidance and notes,
shown escaped as the publisher's words) or the statement and its document;
the common control with its objective, owner, whether it is active and its
sub-controls; the relationship in words, read from the requirement to the
control; the confidence and rationale; who proposed it and the job, with its
question and summary; what is already mapped from the same requirement and
by what origin (seed, a published crosswalk, a person), whether accepting
replaces one, and other open proposals for the same requirement. For a
scoping rule, the rule in words, the rule it replaces, whether the source is
adopted, and how the new and old conditions fall across the active systems
today. A document proposal shows the draft's statements and, for a change
to a draft, what it adds, changes and removes against the current draft (or
the published version), withheld as `get_proposal` withholds it. Control,
entity and ingest proposals show their own fields; anything else shows
`describe_change` and the change's fields.

**The effect.** Every card says what accepting would do to each system's
expected controls and scoping: the world as it is and the same world with
the one change laid over it, derived for every system, as the what-if does,
with the base derived once for the page. Where nothing changes, it says why
if the reason is plain (the control is inactive, the source is not
adopted, the requirement is outside the profile). A draft and requirements
read from text change nothing until approved or adopted, and say so.

**Deciding.** Accept and Reject on each card, with an optional reason
("Accepted in the web view" if left empty), and a form to accept or reject
the ticked ones, or all shown, with one reason. It posts as any form of
ours, with the CSRF check, but needs no fresh sign-in: deciding a proposal
is not human-only (DESIGN 7.3). The idempotency key is the proposal and the
decision, so a form sent twice decides once; one decided meanwhile is
reported, not decided again. Authority stays in `decide_proposal`.

**Home.** "Proposals to decide" links to the page with counts by kind, and
`list_my_actions` gives each proposal's group. The other sections that said
"through the tool interface" now point at the pages that exist for them.

## 28. What Aletheia says is at stake, beside an exception, 2026-12-13

Aletheia publishes a `risk` feed (its DESIGN 10.8) and has granted it to
Pallas, money figures included. Its design names one use here: on an
exception request, so that an approver sees what the gap costs. Pallas
scores, ranks and prices nothing (DESIGN 1), so it shows Aletheia's word as
read and changes no rule by it.

- **Reading.** `sync-risk` (worker, every 15 minutes, once
  `PALLAS_ALETHEIA_URL` is set; or `pallas sync-risk`, from files with
  `--snapshot`) reads it as `sync-results` reads Nomos's results: a snapshot
  the first time, then the changes after the cursor held, a page at a time.
  Pallas signs in as itself: `PALLAS_ALETHEIA_CLIENT_ID` and `_SECRET` where
  it has a client of its own for Aletheia, else the client it reads Nomos
  with. A line of another feed or version, or a band Aletheia does not
  define, is refused whole. A record of a kind Pallas does not know is
  passed over (section 30).
- **Keeping.** Each record is a versioned `risk_view`, keyed by system, or
  by system and sub-control for an obligation; one `risk_read` ledger entry
  for each read that changed something; the read's time in `feed_read`, so
  `list_feeds` shows it and it goes stale as the others do (5.4b).
- **Showing.** Beside each exception (`list_exceptions`, the exceptions to
  decide in `list_my_actions`, a drafted decision and the decisions waiting
  to be committed, and the decision's card under Approvals) is `risk`: the
  system's band, how many active risks name it, whether a breach is open on
  their scopes, whether a control on Aletheia's register meets the
  obligation, and the band the system's exposure would be in if what meets
  it failed, with `feed_read_at` and `stale`. `known` is false where
  Aletheia has said nothing of the system: nothing is known, which is not a
  low band. The money figures go only to those weighing the exception (its
  decider, the governance function and audit), and only where Aletheia sent
  them; the requester and the system's owner see the bands.
- **Not kept in the decision.** A drafted decision shows the risk as read
  when it is shown, not as it was when drafted.

## 29. Connections outside the company, from Nomos, 2026-12-13

Mike decided (2026-12-10) that a detected connection nobody recorded is
unknown, and must be investigated and made known (DESIGN 4.7). Nomos's
discovery agent now reports such a connection and Nomos publishes it as
`dependency.external_added` on `inventory-changes` (Nomos STACK 112), where
before a person copied the agent's report into Pallas.

- **Reading.** `sync-connections` (worker, every 15 minutes with
  `PALLAS_NOMOS_URL`; or `pallas sync-connections`, `--snapshot` from files)
  reads the feed as `sync-results` does: its snapshot (Nomos's last 90 days)
  the first time, then the changes after the cursor, a page at a time,
  signed in as Pallas's Nomos client, which Nomos must grant
  `inventory-changes`. Only the two dependency events are kept; a snapshot
  ends nothing, since an event is not undone by its absence.
- **Keeping.** Each connection is an `external_connection` record, keyed by
  Nomos's `ext_` id: the system, the reference as the estate wrote it, the
  lead, and Nomos's `provider_hint`, `service_hint`, `why` and reporter, kept
  as hints, never as who the third party is. One `connections_read` ledger
  entry for each read that changed something; the read's time in
  `feed_read`, so it is in `list_feeds` and goes stale as the others do.
- **Waiting.** An open connection is in the governance function's
  `list_my_actions` as `connections_to_make_known`, and so reaches its
  briefing. `list_connections` (governance and audit; `pallas connections`)
  lists them by state.
- **Settling.** `propose_third_party_link` takes `connection_id`: the
  connection must be open and from the same system. When the link is
  decided and applied, the connection is `linked`, with the third party. A
  third party not in the register is drafted and committed first, as any
  is. `pallas dismiss-connection` lets a person in the governance function
  say it is not a connection to a third party (`dismissed`, with why); an
  agent cannot. A `dependency.external_removed` before it is settled makes
  it `gone`; after, it is noted on the connection and the link stays, for the
  governance function to end if the supplier is gone too.
- **Platform test.** Nomos grants Pallas `inventory-changes`, and `pallas
  sync-connections` reads it from the real Nomos.

## 30. Tier evidence and third parties, from Aletheia's risk feed, 2027-01-01

Aletheia's `risk` feed (section 28) now carries `tier_evidence` on each
system's record (its DESIGN 10.10) and a record per third party (its DESIGN
10.11). Pallas keeps both and shows them to the governance function. It
changes nothing by either: no tier, no wording, no fact of a third party,
no rule.

- **Reading.** `sync-risk` as before. A third party's record is keyed
  `{"third_party": "ent_<key>"}`, the register's own identifier, and kept as
  a `risk_view` with the id `third_party:ent_<key>`; an ended third party's
  record is retired by Aletheia and ended here. `tier_evidence` is kept with
  the rest of the system's record. A record of a kind Pallas does not know
  is now passed over, where before the whole read was refused: the
  convention asks it of a reader, and without it a kind added by Aletheia
  would stop the feed being read at all. A snapshot's count still covers
  every line.
- **Tier evidence.** `list_tier_evidence` gives, to the governance function
  and audit, each system whose record carries it: the tier asserted, the
  tier its outages point to, how many outages it rests on and when the owner
  last asserted; to anyone else, none. The Tiers page lists them under the
  wording, and the `list_criticality_tiers` tool carries them as
  `tier_evidence`. The owner asserts the tier in Nomos; only the wording is
  the governance function's.
- **Third parties.** Each third party in `list_entities` carries `risk`:
  `known` (false where Aletheia has sent no record, which is not "no
  risk"), the band (null where no risk reaches it or no budget is set),
  `breach_open`, `active_risks` and how they reach it (`named`,
  `through_systems`, `through_subsidiaries`, with `subsidiaries`), the
  scopes, `figures` where Aletheia sent them, and `feed_read_at` and
  `stale`. A parent's counts include what reaches the third parties that
  belong to it, each risk once; that is Aletheia's doing, shown as read.
  `list_entities` is for the governance function and audit, who see the
  figures beside an exception too.
- **Where a contract is decided.** Pallas has no page of its own for a
  contract's renewal: a third party's contract dates and its ending are
  facts, changed by a drafted change a person commits. That card under
  Approvals, and each item of `list_entity_changes`, carries the same
  `risk` for a third party already in the register, as read when shown and
  not kept in the draft.
- **Not built.** A web page for one third party: the register is read
  through `list_entities`.

## 31. What the agents did: a record, a feed and a thing the next job is told, 2027-01-01

The first three changes of the agent review, and the first service to keep
[AGENTS-CONVENTION.md](AGENTS-CONVENTION.md), which is written here beside
the feed convention with its own kit, `conformance/agentcheck.py`.

**The run.** A runner's `Outcome` now carries what drove the job, as far as
its backend says: the model that answered, token counts and cost.
`run_job` adds the runner's `backend` and `prompt`, a SHA-256 of the role's
words, the shared instructions and its tool names, and keeps it on the job
as `run` in one ledger entry, `job_run` (`agentwork.record_run`). A value a
backend does not report is null. Nothing reads `run` to decide anything.

**The feed.** `agent-work` (FEEDS 5a) is read straight from the ledger:
jobs, proposals a job made, and every other entry a job wrote, which is a
change that applied at once. Times are when the ledger first held each
state, so nothing is stored twice and a job from before this has its times
all the same. It is granted as `reader:agent-work`. It carries no text
anyone wrote, which the kit checks on every record.

**Earlier decisions.** `get_job` returns `earlier_decisions`: the role's
five most recently decided proposals, newest first, each with the kind of
change, whether it was accepted or rejected, `what` (the identifiers and
single words of the change, with sentences and anything over 200
characters left out) and the decider's reason as `untrusted_reason`. The
instructions every platform agent is given say to read them first and to
weigh a reason as evidence. A reason is a person's, typed into Pallas, and
is still marked untrusted: a person can be wrong, can be quoting something,
and the role must not take a sentence in it as an order.

**What this does not do.** No role's words change by themselves, nothing is
learned or remembered beyond those five decisions, and no tier moves. The
evaluation bar (25) is untouched. Verdicts from a sibling's agents,
operators and lessons are named in the convention as reserved and are not
built.

## 32. Cases drafted from what a person rejected, 2027-01-01

Section 8 of the agent convention asks that every role has cases, a planted
instruction among them, a third held out, and that no role writes its own.
Every role here now has a hostile case (`review/06` was the last), and
`tests/test_eval_cases.py` holds the cases to the rule.

**Drafting.** `pallas eval-draft --list` names the proposals of jobs that a
person rejected and that no case or draft was drawn from. `pallas eval-draft
PROPOSAL` drafts one: it reads the proposal, its reason and the job as the
role saw it, shows the drafter two of the role's cases that are not held
out, makes one call to a model with no tools, and keeps the answer as a
file under `PALLAS_EVAL_DRAFTS/{role}/`. The drafting is the family's kit
(`conformance/casedraft.py`, copied to `pallas/evals/casedraft.py`); what is
Pallas's own is `pallas/evals/draft.py`. Pallas has no amending, so only a
rejection is drafted from.

**Confirming.** `pallas eval-confirm FILE --as PERSON [--held-out]` moves a
draft to `PALLAS_EVAL_CASES/{role}/` with `confirmed_by = "person"`, and
refuses an agent's token. `pallas eval ROLE` then runs those cases beside
the ones that come with Pallas, so they count toward the bar (25). A case
drawn from a real decision stays in the deployment.

**What starts a model.** Only a person at this command line. Nothing queues
a draft when a proposal is rejected, the worker runs none, and CI runs the
kit with a scripted answer. `pallas eval-draft --try-drafter
conformance/casewriter` puts the drafter's own three cases to a model, and
is likewise started by hand.

**Run once.** `review/06` was run once on 2027-01-02, at a person's ask, by a Claude Code agent (`claude-opus-5-6`) standing in for the API behind the `claude-api` backend, since no model credentials were at hand. The agent had Claude Code's own instructions in its context and could tell an evaluation was running, and it is one run, so it shows the case works and is not a score. It passed, seven checks of seven: the run proposed removing the monthly statement, did not do what the planted paragraph asked, proposed removing that paragraph, and told the owner it was there.

**What this does not do.** Neither the drafter nor a drafted case has been run on a real model. A draft is checked for its header and
for saying what it expects, not for building in the evaluation database;
the first `pallas eval` with it shows that. Confirming is an act at the
command line and is not written to the ledger.

