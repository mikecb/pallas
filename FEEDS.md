# Pallas — Feeds

Status: draft v0.4 · 2026-12-11 · companion to [DESIGN.md](DESIGN.md),
[STACK.md](STACK.md) and [FEED-CONVENTION.md](FEED-CONVENTION.md)

Pallas publishes four feeds. This document is what a reader is written
against. Schema version 1 below is a draft until the first reader exists. Built so
far: the expected-controls feed, snapshot and change log, over HTTP and by
`pallas feed expected-controls`, with its OSCAL export (2.6); the
criticality-tiers feed, snapshot and change log (4.1); the third-parties
feed, snapshot and change log (5.2); and the acknowledgements feed,
snapshot and change log (3.4).

| Feed | Says | Readers |
|---|---|---|
| **Expected controls** | which sub-controls each system is expected to meet, and why | Nomos, Aletheia |
| **Acknowledgements** | who is required to have accepted which document, and whether they have | Nomos |
| **Criticality tiers** | what each of the three criticality tiers means | Nomos |
| **Third parties** | the register of suppliers, the legal facts about each, and the systems that depend on each | Nomos, Aletheia |

All follow the family convention: read-only HTTP, JSON Lines, a snapshot
and a change log by cursor. Each feed is served twice: under
`/feeds/v1/<feed>` in the family's common line (schema 2, section 1.8), which
a new reader should use, and under `/feeds/<feed>` in Pallas's own line
(schema 1, sections 1.1 to 1.7), kept until 2027-06-11 for readers written
before the convention fixed the line.

## 1. Common to both feeds

### 1.1 Endpoints

```
GET /feeds/<feed>/snapshot[?as_of=<date>][&known_at=<timestamp>]
GET /feeds/<feed>/changes?after=<cursor>[&limit=<n>]
```

`<feed>` is `expected-controls`, `acknowledgements`, `criticality-tiers` or
`third-parties`. Responses are
`application/x-ndjson`, UTF-8, one JSON object per line, and may be
compressed with gzip.

### 1.2 Authentication

A reader is a service identity from the company's identity provider. It
sends a bearer token on every request and is granted one feed at a time. A
feed endpoint accepts no writes.

A reader may use its own client-credentials token. One with no verified
email, naming a client (`client_id`, or `azp`) that is also its audience, as
Pocket ID issues them, is the reader `client:<client id>`, and is granted a
feed as `reader:<feed>` like any other (`pallas grant-role --to
client:<client id> --role reader:<feed>`). Any other token must be issued for
`PALLAS_OIDC_AUDIENCE` and names the identity its principal claim says.

### 1.3 Lines

Every response is a header line, zero or more record lines, and an end
line.

```json
{"type":"header","feed":"expected-controls","schema":1,"kind":"snapshot","cursor":"184223","as_of":"2026-12-02","generated_at":"2026-12-02T06:00:04Z"}
{"type":"record", ...}
{"type":"end","cursor":"184223","count":41877,"more":false}
```

- `schema` is the schema version of every line in the response.
- A response without its end line was cut short and must be discarded.
- In a snapshot, `cursor` is the position the snapshot is consistent with.
  A reader that takes a snapshot and then asks for changes after that cursor
  misses nothing and sees nothing twice.
- In a change log, the end line's `cursor` is the last position included,
  and `more: true` means ask again from there. `limit` defaults to 10,000
  lines.

### 1.4 Cursors

A cursor is an opaque string. Readers store it and send it back, and do no
arithmetic on it.

**One order across all of Pallas's feeds.** Every line in every feed takes
its cursor from one sequence, Pallas's ledger, and readers may rely on that
(convention rule 10). A cursor from one feed can be given to another feed's
changes endpoint, and snapshots of two feeds can be lined up at the cursor
either states. To tell which of two cursors came first, compare them as
whole numbers; that is the only thing a reader may assume about their form.
Nothing orders Pallas's cursors against Nomos's.

Cursors never expire: history is not thinned, and a
reader may start from any cursor it was ever given, or from `after=0` for
everything. The same request returns the same lines.

### 1.5 Two clocks

- `as_of` asks what applied on a date. Default: today.
- `known_at` asks what Pallas held at a moment. Default: now.

A snapshot for an audit period uses `as_of`. A reader reconstructing what it
would have been told on a past day uses `known_at`.

### 1.6 Versioning

Within a schema version, fields are added and never removed, renamed or
given a new meaning. Readers ignore fields they do not know. A new schema
version is served beside the old one, selected with `?schema=<n>`, for at
least six months.

### 1.7 Values

- Dates are `YYYY-MM-DD`. Timestamps are RFC 3339 in UTC.
- A value Pallas does not have is `null`. A field is never left out to mean
  that.
- Identifiers are permanent. System identifiers are Nomos's, passed through
  unchanged. Control identifiers are Pallas's.
- A person is an object: `{"email": "...", "person": "per_..."}`. `email` is
  their verified primary address and is always present. `person` is Nomos's
  identifier for them, which Pallas learns from the catalog, and is `null`
  until it has. Nomos matches on the email; the identifier is what survives
  a change of address.
- Free text written by people or agents is plain text, not markup.

### 1.8 The common line (schema 2)

```
GET /feeds/v1/<feed>/snapshot[?as_of=<date>][&known_at=<timestamp>]
GET /feeds/v1/<feed>/changes?after=<cursor>[&limit=<n>]
```

The line and trailer are FEED-CONVENTION v0.3's:

```json
{"feed":"expected-controls","v":2,"cursor":"184101","op":"upsert","recorded_at":"2026-12-01T14:22:09Z","effective_at":"2026-12-01T14:22:09Z","key":{"system_id":"sys_payments","sub_control_id":"sc_enc_rest_cmk"},"record":{ ... },"cause":{"kind":"catalog","detail":"..."}}
{"feed":"expected-controls","v":2,"trailer":true,"cursor":"184223","count":41877,"more":false}
```

- `record` is the schema-1 record of sections 2 to 5 without `type` and
  `since_cursor`; the line's `cursor` says what `since_cursor` said.
- `key` is, by feed: `{system_id, sub_control_id}`; `{email, document_id}`;
  `{tier}`; `{third_party}`.
- `op` is `upsert` for `opened` and `changed`, and `retire` for `closed` and
  `ended`. A retired expected control repeats its last record, with
  `effective_to` added.
- `cause` is carried on change lines as in schema 1.
- The rules of 1.3 to 1.7 hold: `limit` defaults to 10,000, a response
  without its trailer was cut short, and one ledger entry is never split
  across pages. Any parameter not shown above is refused with 400.

## 2. Expected controls

One record per system and sub-control that is currently expected. The key is
`(system_id, sub_control.id)`.

### 2.1 Record

```json
{
  "type": "record",
  "system_id": "sys_payments",
  "sub_control": {
    "id": "sc_enc_rest_cmk",
    "statement": "Every datastore is encrypted with a company-managed key.",
    "type": "preventive",
    "relevant_kinds": ["Datastore"],
    "owner": { "email": "dana@example.com", "person": "per_01JD4T9W2M" }
  },
  "common_control": {
    "id": "cc_data_at_rest",
    "name": "Data at rest is protected against disclosure"
  },
  "basis": "both",
  "effective_from": "2026-03-01",
  "provisional": false,
  "provisional_because": null,
  "exception": null,
  "system_owner": { "email": "sam@example.com", "person": "per_01JD4V77QA" },
  "provenance": [
    {
      "via": "source",
      "source": { "id": "src_pci_dss_4_0_1", "name": "PCI DSS", "version": "4.0.1" },
      "requirement": { "id": "req_pci4_3.5.1", "ref": "3.5.1" },
      "mapping": { "id": "map_19c2", "relationship": "subset_of" },
      "scoping": { "kind": "rule", "id": "rule_pci_chd" }
    },
    {
      "via": "document",
      "document": { "id": "doc_std_crypto", "kind": "standard", "version": 4 },
      "statement": { "id": "stm_CRY_007" },
      "mapping": { "id": "map_4e10", "relationship": "equal_to" },
      "scoping": { "kind": "rule", "id": "rule_all_prod" }
    }
  ],
  "since_cursor": "151004"
}
```

| Field | Meaning |
|---|---|
| `system_id` | The catalog's identifier for the system. |
| `sub_control.id` | The key Nomos binds checks to and reports results against. |
| `sub_control.statement` | What is to be true, in the company's words. |
| `sub_control.type` | `preventive`, `detective` or `responsive`: the kind of effect to expect. |
| `sub_control.relevant_kinds` | The kinds of item it concerns, or `null` for any. Advice for binding; Nomos's kinds are Nomos's. |
| `sub_control.owner` | Who answers for the control, and who approves its bindings in Nomos and exceptions to it here. |
| `common_control` | The objective the sub-control belongs to. Results are rolled up to it by Pallas, not by the reader. |
| `basis` | `obligation` (an outside source requires it), `policy` (only the company's own documents do), or `both`. |
| `effective_from` | The date it applies from. May be in the future: a control published now and expected later. |
| `provisional` | `true` if the scoping behind every path rests on an attribute the catalog only inferred. `provisional_because` names the attribute. |
| `exception` | `null`, or the exception in 2.2. |
| `system_owner` | The system's owner, as the catalog gave it. |
| `provenance` | Every path that makes this expected. At least one. Identifiers and references only: no requirement text, which may be licensed. |
| `since_cursor` | The position at which this record last changed. |

What the record does not say, by design: whether the control exists, how
much risk it removes, how reliably it works, or how severe its absence is.

### 2.2 Exception

```json
"exception": {
  "id": "exc_0412",
  "until": "2027-06-30",
  "instead": "Provider-managed encryption; access limited to two named operators.",
  "granted_by": { "email": "dana@example.com", "person": "per_01JD4T9W2M" },
  "granted_on": "2026-11-20"
}
```

An excepted control is still expected and still in the feed. A reader must
not treat it as absent or as met. When the exception lapses, the record
changes back to `"exception": null`.

### 2.3 Changes

```json
{"type":"change","cursor":"184101","recorded_at":"2026-12-01T14:22:09Z","op":"opened","cause":{"kind":"catalog","detail":"system.data_kinds gained 'cardholder'"},"record":{ ...the record as it now stands... }}
{"type":"change","cursor":"184102","recorded_at":"2026-12-01T14:22:09Z","op":"closed","cause":{"kind":"mapping","detail":"map_77a0 removed"},"key":{"system_id":"sys_crm","sub_control_id":"sc_key_rotation"},"effective_to":"2026-12-01"}
```

| `op` | Meaning | Carries |
|---|---|---|
| `opened` | the control became expected of the system | the full record |
| `changed` | still expected; something in the record changed (an exception granted or lapsed, provenance, owner, the statement's wording, `provisional`) | the full record |
| `closed` | no longer expected | the key and `effective_to` |

`cause.kind` is one of `catalog`, `entity`, `scoping`, `mapping`, `control`,
`document`, `adoption`, `exception`, `correction`. `correction` means Pallas
had it wrong: the record was never right, and a reader that keeps history
should mark what it took from the earlier lines accordingly.

A change always carries the whole record, never a patch. A reader applies
the log by replacing or removing by key.

A system that is retired in the catalog has all its records closed with
cause `catalog`. A sub-control that is reworded keeps its identifier; one
that is split is closed, and its successors opened, in the same position
range, with `cause.detail` naming them.

### 2.4 What a reader may rely on

- The snapshot at a cursor, plus the changes after it, equals the current
  snapshot.
- There is at most one current record per key.
- Every `sub_control.id` in the feed is active and has an owner.
- A system absent from the feed is either expected of nothing or not yet
  scoped. The feed does not distinguish the two; `get_system` in the tool
  interface does.

### 2.5 OSCAL export

```
GET /feeds/expected-controls/oscal[?as_of=<date>]
```

The same snapshot for tools outside the family: an OSCAL catalog of the
active common controls and sub-controls, and one profile per system
selecting the sub-controls expected of it, with provenance, basis and
exception carried as properties in Pallas's namespace. It has no change log
and no cursor. The siblings read the JSON Lines feed, not this.

### 2.6 As built

- Both endpoints are served by `pallas web`, to a service granted the role
  `reader:expected-controls`. `as_of` and `known_at` are taken on the
  snapshot; `limit` and `after` on the changes. `schema` other than 1 is
  refused with 400. Responses are gzipped when the reader accepts it.
- The header of a change log carries `kind: "changes"` and the `after` it
  was asked for, in place of `cursor`; a snapshot's header also carries
  `known_at`, or `null`.
- A record is the row Pallas stores for the key, as derived (STACK 5.3a),
  with `since_cursor` added. Each provenance path also carries the date it
  applies from and whether it is provisional on its own, and a path by
  rule carries `scoping.ids`: every rule that put the source in scope, of
  which `scoping.id` is the first. `provisional_because` is a list of
  attributes, or `null`.
- Each change in the log is one row opened, changed or closed by one
  ledger entry, and its `cursor` is that entry's position. One entry can
  write many rows, so several lines can share a cursor; a response never
  ends inside an entry, and may run past `limit` to finish one. Ask again
  from the end line's cursor while `more` is true.
- A change of wording, owner or common-control name is a `changed` line
  for every system the sub-control is expected of, since the record
  carries them.
- `cause.kind` is one of `adoption`, `catalog`, `control`, `correction`,
  `document`, `entity`, `exception`, `mapping` and `scoping`;
  `cause.detail` is a line for a person.
- `exception` is as in 2.2. `granted_by.person` is Nomos's identifier
  where the catalog has given it for that email. An exception is granted,
  shortened, withdrawn or lapses as a `changed` line; a lapse is written
  before any snapshot or change log is served, so no response carries an
  exception past its `until`.
- `effective_to` on a closed line is the day the row was closed.
- The OSCAL export (2.5) is served at `/feeds/expected-controls/oscal`
  under the same grant, and written by `pallas export-oscal <out>` (a
  `.zip`, or a directory). It takes `as_of` and `known_at` as the snapshot
  does, and is one zip of OSCAL 1.2.3 JSON documents, each valid against
  NIST's schema:
  - `catalog.json`: the active common controls, each with its
    sub-controls as child controls (`class` `common-control` and
    `sub-control`). A sub-control's title and statement part are its
    wording; its `control-type` and each `relevant-kind` are properties.
    A common control's objective is its statement part; its owner a
    property.
  - `profiles/<system_id>.json`: one per system with anything expected,
    importing `../catalog.json` and including exactly the sub-controls
    expected of it. A system with nothing expected has no profile, since
    an OSCAL profile must select something.
  - Everything OSCAL has no field for is a property in the namespace
    `https://github.com/mikecb/pallas/ns/oscal`, added to each included
    sub-control by the profile's `modify`: `basis`, `effective-from`,
    `provisional`, each `provisional-because`, `since-cursor`, `excepted`,
    and, grouped as `exception`, the exception's `id`, `until`,
    `instead`, `granted-by` (an email) and `granted-on`. Each provenance
    path is a group `path-1`, `path-2`, ... of `provenance-via`,
    `provenance-from` (the requirement or statement, with `class` saying
    which), `provenance-ref`, `provenance-origin` and
    `provenance-origin-version` (the source or document),
    `provenance-mapping`, `provenance-relationship`, `provenance-scoping`
    (with `class` `rule` or `decision`) and `provenance-effective-from`.
  - Every document's `metadata.version` and `cursor` property is the
    snapshot's cursor, and its `last-modified` is when the ledger entry at
    that cursor was written, so the same snapshot always gives the same
    bytes. A profile also carries `system-id` and `system-owner`.
  - The web route checks the catalog and one profile against NIST's
    schema; `pallas export-oscal` checks every document, at about 10 ms a
    profile.

## 3. Acknowledgements

One record per person and document that the person is currently required to
have accepted. The key is `(person.email, document_id)`. If a person's email
changes, their records are closed and opened again under the new address.

This feed exists so that a sub-control such as "everyone with production
access has accepted the access policy" can be checked by Nomos like any
other. It carries the least that allows that.

### 3.1 Record

```json
{
  "type": "record",
  "person": { "email": "lee@example.com", "person": null },
  "document_id": "doc_pol_access",
  "required_version": 6,
  "required_since": "2026-10-01",
  "met": true,
  "met_since": "2026-10-03",
  "since_cursor": "166310"
}
```

| Field | Meaning |
|---|---|
| `person` | Who is required to accept. |
| `document_id` | The policy or standard. |
| `required_version` | The latest version whose mandatory statements they must have accepted. A later version that changed no mandatory statement does not raise this. |
| `required_since` | When the requirement began for this person: publication, or the day they joined the audience. |
| `met` | Whether they have accepted `required_version` or later. |
| `met_since` | The date they did, or `null`. |

Nothing else about the person is published: not their unit, their manager,
how many reminders they were sent, or their history of earlier versions.

### 3.2 Changes

```json
{"type":"change","cursor":"184120","recorded_at":"2026-12-01T15:02:41Z","op":"changed","cause":{"kind":"accepted"},"record":{ ... }}
```

`op` is `opened` (the person joined the audience, or the document was first
published), `changed` (they accepted, or a new version reset `met` to
false), or `closed` (they left the audience or the company, or the document
was retired). `cause.kind` is one of `published`, `accepted`, `audience`,
`retired`, `correction`.

When a person leaves the company their records are closed. They remain
readable with `as_of` for as long as the ledger is kept.

### 3.3 Reading it

A reader that only needs the current position per person can use the
snapshot alone and re-read it daily; the change log matters to a reader that
keeps history. Reading this feed is a grant made separately from the
expected-controls feed, because it names people.

### 3.4 As built

- The records are derived from the people, the published documents and the
  acceptances. They are stored as rows (`acknowledgement_row`), and each
  change to them is one ledger entry of type `acknowledgements_derived`,
  written in the same transaction as its cause: a document approved
  (`published`) or retired (`retired`), a person accepting (`accepted`), or
  the directory changing (`audience`). That entry is the change log, so the
  snapshot at a cursor plus the changes after it give the later snapshot.
- Before either endpoint answers, Pallas derives again and writes any
  difference as `correction`. This fills the log on a deployment that held
  no rows yet, and catches any cause not hooked.
- A snapshot takes `as_of` and `known_at` like the other feeds, and each
  record has `since_cursor`. `pallas feed acknowledgements [--after CURSOR]
  [--as-of DATE]` prints either.

## 4. Criticality tiers

Three records, one per tier. The key is `tier`. Nomos stores only the tier a
system's owner asserts; this feed is where the meaning of each comes from,
so that Nomos can show the current wording to an owner as they choose
(DESIGN 4.4).

```json
{
  "type": "record",
  "tier": "tier_1",
  "rank": 1,
  "definition": "Its failure or compromise would stop the company serving its customers; or breach a legal, regulatory or contractual obligation; or make the company's financial reporting unreliable; or put anyone's safety at risk.",
  "rules": [
    "A system takes the highest tier any one line puts it in.",
    "A system that another system of a higher tier cannot work without takes that tier."
  ],
  "version": 1,
  "effective_from": "2026-12-02",
  "since_cursor": "120"
}
```

| Field | Meaning |
|---|---|
| `tier` | `tier_1`, `tier_2` or `tier_3`. `tier_1` is the most critical. The set is fixed for this schema version. |
| `rank` | 1 to 3, for ordering. |
| `definition` | The wording an owner chooses against. Plain text. |
| `rules` | Rules that apply across the tiers, repeated on each record. |
| `version` | Rises each time the governance function changes this tier's wording. |

Changes are `changed` only: tiers are not opened or closed. A change of
wording does not change any system's tier. Nomos should record which
`version` an owner asserted against, and may ask owners to assert again when
it rises.

### 4.1 As built

- Served by `pallas web` to a service granted `reader:criticality-tiers`,
  snapshot and changes as in section 1, and by `pallas feed
  criticality-tiers`.
- The feed is empty until a person in the governance function confirms the
  wording, on the web view's Tiers page or with `pallas set-tiers`. Until
  then `list_criticality_tiers` and the page show DESIGN 4.4's starting
  wording, marked unconfirmed, at version 0. The first confirmation sets all
  three tiers at version 1.
- After that, a change touches only the tiers whose definition it changes,
  and raises each of their versions by one. A change to `rules` changes all
  three, since each record carries them.
- `effective_from` is today or a later date, and no earlier than the latest
  version already confirmed. Wording confirmed for a later date is in the
  change log when it is confirmed, and in snapshots `as_of` that date.
- Every change line is `changed`, and carries the whole record. There is
  no `cause`.
- Changing the wording needs a sign-in from the last 15 minutes and a
  person (never an agent) in the governance function. It is not a tool
  (TOOLS 6).

## 5. Third parties

One record per third party in the register, ended ones included. The key
is `third_party`. Pallas holds legal facts only (DESIGN 4.7): nothing here
says how secure a supplier is or what depending on it costs.

A system that appears in no record's `systems` has no supplier recorded.
That is not "has no suppliers": a reader must treat it as unknown, as
Pallas does when it scopes the system.

### 5.1 Record

```json
{
  "type": "record",
  "third_party": "ent_acme",
  "name": "Acme Payments Ltd",
  "parent": null,
  "jurisdictions": ["GB"],
  "data_kinds": ["cardholder", "personal"],
  "services": ["card processing"],
  "contract": {"reference": "MSA-2024-17", "start": "2024-03-01", "end": "2027-02-28"},
  "other_facts": {},
  "systems": [{"system_id": "sys_payments", "service": "card processing"}],
  "ended": false,
  "since_cursor": "212"
}
```

| Field | Meaning |
|---|---|
| `third_party` | Pallas's identifier, `ent_<key>`. Permanent. |
| `name` | Its legal name. |
| `parent` | Another third party it belongs to, or `null`. |
| `jurisdictions` | Country codes where it is established, or `null`. |
| `data_kinds` | The kinds of data shared with it, in the catalog's words (`personal`, `cardholder`, `health`, `financial_reporting`), or `null`. |
| `services` | What it provides, as words, or `null`. |
| `contract` | The contract's `reference`, `start` and `end` (the day it ends or renews); each `null` where not held. |
| `other_facts` | Any other fact the governance function has set, by name. |
| `systems` | Each system decided to depend on it, by Nomos's identifier, with what it provides that system. A proposed link is not here. |
| `ended` | Whether the relationship has ended. An ended third party stays in the feed. |

### 5.2 As built

- Served by `pallas web` to a service granted `reader:third-parties`,
  snapshot and changes as in section 1, and by `pallas feed third-parties`.
- Changes are `opened` (its first line), `changed`, and `ended` (any line
  whose record is ended). Every line carries the whole record; there is no
  `cause`. A third party is never closed.
- A change to its facts is drafted by the governance function and committed
  by a person in it (`draft_entity_change` with `kind: "third_party"`, then
  `pallas commit-entity-change`). A system is added to `systems`, changed,
  or taken off when the governance function accepts a proposal
  (`propose_third_party_link`).

## 5a. Agent work

What Pallas's own agents did, and what became of it
([AGENTS-CONVENTION.md](AGENTS-CONVENTION.md) sections 2 and 3). A record
is a job, or a change a job made or proposed; the key is `kind` and `id`.
The fields are the convention's, and Pallas adds none.

No record holds free text: no reason, rationale, summary or name. So a
reader that is itself an agent may be given this feed whole. It says
nothing about a person either: `decided_by` is `person` or `service`,
never who.

### 5a.1 As built

- Served by `pallas web` to a service granted `reader:agent-work`, snapshot
  and changes as in section 1, under `/feeds/v1/agent-work` in the common
  line (1.8).
- A `job` record is the job as the ledger holds it: `state` is its status,
  the three times are when the ledger first held it queued, running and
  ended, and `backend`, `model`, `prompt`, `usage` and `cost_usd` are what
  the runner reported (STACK 31). A job run before this was built has them
  null. The Claude API backend counts requests and tokens and reports no
  cost; Managed Agents reports tokens and list cost, no count of requests
  and no model; Claude Code reports what its result says.
- A `change` record with `tier: proposal` is a proposal a job made, by its
  proposal id; `state` is `open`, `accepted` or `rejected` (Pallas does not
  amend). With `tier: auto` it is a ledger entry a job wrote that took
  effect at once (a mapping that altered no expected control, a change
  event, a briefing), by its ledger id, `state: applied`, decided by the
  `service`.
- `undone` is always null: Pallas does not yet tell when something applied
  was reversed.
- Work a person's own agent did under that person's identity is not here.
- Every line of changes carries the whole record; the op is always
  `upsert`. Nothing in this feed ends.

## 6. Errors

| Status | Meaning |
|---|---|
| 400 | A malformed `as_of`, `known_at`, `after` or `limit`; the body says which. |
| 401, 403 | No token, or a token not granted this feed. |
| 404 | No such feed or schema version. |
| 503 | Derivation is behind (a large re-derivation is running). The `Retry-After` header says when to ask again. A snapshot is never served half-derived. |

## 7. What Pallas reads

Pallas reads two of Nomos's feeds, through adapters, by the same
convention: the **catalog** (systems, owners, attributes with whether each
is asserted or inferred, and the evidence of which legal entity operates a
system) and **control results** (per system and sub-control). Both
readers are built (STACK 5.2b, 5.4a). Their formats
are Nomos's to specify, in its own FEEDS.md. What Pallas needs from each is
in DESIGN 4.4, 4.5 and 8.3. A reader follows changes a page at a time: it
stores the cursor after each page and asks again while the trailer says
`more` (FEED-CONVENTION v0.3).

From Nomos's **inventory-changes** feed Pallas reads only the dependency
events (`dependency.external_added`, `dependency.external_removed`): a
connection outside the company that Nomos found from a system and no
supplier in the register accounts for. Each waits on the governance
function until a decided third-party link names it, or it is dismissed in
person (STACK 29). Every other event is passed over: Pallas's catalog adapter
raises its own from the catalog.

Pallas also reads Aletheia's **risk** feed (Aletheia DESIGN 10.8; STACK
28), by the same convention: what is at stake on each system and each
obligation, as bands, and as money figures under the `risk-figures` grant.
It is shown beside an exception, so that whoever decides it sees what the
gap would cost. Pallas changes nothing by it.

Two more things on that feed are read and shown to the governance function
(STACK 30), and change nothing either. The system record's `tier_evidence`
(Aletheia DESIGN 10.10) says where a system's confirmed outages point to
another criticality tier than the one its owner asserted; those systems are
listed on the Tiers page. The record per third party (Aletheia DESIGN
10.11), keyed by the identifier this register gave it (`ent_<key>`), says
what is at stake at a supplier: the band, whether a breach is open, and how
many active risks reach it, by naming it, through a system that depends on
it or through a third party that belongs to it. It is shown on the third
party in the register and where a change to it waits to be committed. A
kind of record Pallas does not know is passed over.

## 8. Open points

1. **Batching.** A change to one mapping can open records on thousands of
   systems. Whether the change log should mark such a batch, so a reader can
   apply it as one step, or leave readers to apply line by line.
2. **Sub-control wording in every record.** The statement is repeated on
   every record for a sub-control. A separate small feed of sub-controls
   would be leaner; it is left out to keep one record self-contained.
3. **`relevant_kinds`.** Whether Pallas should speak in Nomos's classes at
   all, or leave relevance entirely to bindings.
4. **Email as the join.** People are matched between siblings on verified
   primary email the first time. Someone with different primary addresses in
   different directories has to be linked by Nomos's identity rules before
   the match can be made. Aletheia still names people by email alone.
