# Pallas — Tool Interface

Status: draft v0.6 · 2026-12-02 · companion to [DESIGN.md](DESIGN.md) and
[STACK.md](STACK.md)

The tool interface is how every agent, a person's or the platform's, works
with Pallas. It is served over the Model Context Protocol. There are 55
tools, each named for a task someone actually has. Each is marked with the
phase of DESIGN 11 it arrives in.

**Built so far (phases 1 and 3, and part of 4):** `whoami`, `list_my_actions`, `search`,
`list_sources`, `get_source`, `get_requirement`, `get_control`,
`find_mapping_candidates`, `propose_mapping`, `propose_control`,
`get_proposal`, `decide_proposal`, `list_documents`, `get_document`,
`compare_document_versions`, `propose_document_change`, `register_document`,
`record_review`, `draft_document_approval`, `list_my_acknowledgements`,
`get_acknowledgement_status`, `list_gaps`, and for platform agents
`get_job`, `complete_job`, `list_jobs`, `submit_requirements`,
`record_change_event` and `post_briefing`; and `compare_source_versions`,
`list_change_events`, `get_change_event` and `report_change_event`; and from
phase 2, `list_entities`, `propose_entity_link`, `draft_entity_change`,
`list_systems`, `get_system`, `get_scoping`, `list_scoping_rules`,
`propose_scoping_rule`, `propose_scoping_decision`, `draft_source_adoption`,
`list_expected_controls`, `explain_expected_control` and `what_if`, and `list_feeds`; and, for the
governance function, `import_source`, `import_crosswalk` and `seed_controls`
(STACK 17), and `set_watch_import` and `queue_mapping` (STACK 19), and `draft_role_grant` and `draft_tiers` (STACK 24), and `list_eval_standing` (STACK 25). They are served on stdio by `pallas serve`,
acting for the person named in `PALLAS_PRINCIPAL`, and over HTTP by `pallas
serve --http` to anyone carrying a token from the company's identity
provider. A token issued to a client registered for agents
(`PALLAS_OIDC_AGENT_CLIENTS`) acts for the person it names, and the ledger
records that client as the agent; `pallas agent-login` gets one on a
person's own machine (STACK 16).

Differences from the catalogue below, as built:

- `get_source` returns the top of the outline unless `full_outline` is set.
- `decide_proposal` accepts or rejects but does not yet amend.
- `propose_document_change` takes the whole Markdown of the new draft, and
  `new` to start a document. A new document is decided by the governance
  function, since it has no owner until it exists.
- Every draft a person commits (`draft_document_approval`,
  `draft_entity_change`, `draft_source_adoption`, `draft_exception_decision`,
  `draft_role_grant`, `draft_tiers`) returns `link`, the web view's Approvals page at that draft's card
  (`PALLAS_PUBLIC_URL`, STACK 21), beside `commit`, the command for local
  use. `list_my_actions` gives the same link for each approval waiting. Hand
  the person the link.
- `draft_entity_change` shows each fact before and after, the systems the
  entity operates, every scoping rule that reads a changed fact, and each
  rule's answer for each of those systems that would change. It does not
  yet show the what-if on expected controls. It returns the command a
  person in the governance function types to commit, `pallas
  commit-entity-change`; in the web view the change is under Approvals.
- `propose_entity_link` takes the evidence as words, and refuses a system
  not read from the catalog, and a third party.
- `propose_third_party_link` takes what the supplier provides
  (`service_provided`) and the evidence as words, and refuses a system not
  read from the catalog, an entity that is not a third party, and a third
  party whose relationship has ended. No platform role is offered it. No platform role is offered it yet: the
  Catalog agent is not built. With `connection_id` it names a connection
  Nomos reported, from the same system and still open, and once decided
  settles it (STACK 29).
- `list_connections` is for the governance function and audit: the
  connections outside the company Nomos reported, open by default. Each
  open one is in the governance function's `list_my_actions` as
  `connections_to_make_known`. Dismissing one is in person, with `pallas
  dismiss-connection`; no tool does it.
- `list_systems`, `get_system`, `get_scoping`, `propose_scoping_rule` and
  `propose_scoping_decision` are built, and `list_scoping_rules`, which
  lists the rules in force with how each evaluates today. A rule's
  `applies` is a source (by any version's identifier; it holds for
  whichever version is adopted) or a document. A decision's reasoning is
  the proposal's `rationale`, and `in_scope` null withdraws one.
  `propose_scoping_rule` returns how the rule would evaluate over the
  catalog today; it does not yet show the effect on expected controls.
  Scoping results are worked out when asked for, from the inputs as of the
  date asked about; they are not stored. `get_system` counts the system's
  expected controls by basis, and how many are excepted. No platform role
  is offered the two proposing tools yet.
- `draft_source_adoption` takes a profile as the source's own references
  and a date it applies from. It shows the selected count, the systems in
  scope, and per system how many expected controls are gained and lost. A
  person in the governance function commits it with `pallas
  commit-adoption`, or under Approvals in the web view. No platform role
  is offered it.
- `list_expected_controls` and `explain_expected_control` read the stored
  rows, as of any date. A row gives the sub-control with its owner, the
  common control, `basis`, `effective_from`, `provisional` and the number
  of paths; `explain_expected_control` gives each path with the
  requirement's title or the statement's words and the rule in words, the
  ledger position the row last changed at, and for a sub-control not
  expected, why not.
- `what_if` takes the change types listed in STACK 5.3a; the document
  types are refused for now.
- `list_exceptions`, `request_exception` and `draft_exception_decision`
  are built as STACK 5.3b, and `withdraw_exception`, for the system's
  owner. The decider commits with `pallas commit-exception-decision` or
  under Approvals in the web view. `list_expected_controls` and
  `explain_expected_control` show an exception's reasons only to those
  with a part in it. No platform role is offered these tools. Each
  exception, and each drafted decision, carries `risk`: what Aletheia's
  risk feed says is at stake on the control (STACK 28), money figures only
  to the decider, the governance function and audit.
- `list_gaps` reports `systems_unscoped`: each active system and each
  adopted source, or source or document a rule names, that no rule or
  decision settles; and `supplier_links_unknown`, those of them that a
  supplier rule cannot answer because no supplier is recorded.
- `list_entities` is for the governance function and audit; to anyone else
  it answers not found. Each third party carries `risk`: what Aletheia's
  risk feed says is at stake at it (STACK 30), money figures only where
  Aletheia sent them.
- `list_criticality_tiers` carries `tier_evidence` for the governance
  function and audit: the systems whose outages point to another tier, as
  Aletheia's risk feed says (STACK 30).
- All nine platform roles exist: Mapping, Review, Ingest, Watch, Impact,
  Briefing, Catalog, Audit and Conformance. Each is offered the read tools, `get_job`, `complete_job`, and
  its own writes: `propose_mapping` and `propose_control` (Mapping);
  `propose_document_change` and `propose_control` (Review);
  `submit_requirements` (Ingest); `record_change_event` (Watch);
  `propose_mapping` and `propose_document_change` (Impact); `post_briefing`
  (Briefing); `propose_scoping_decision`, about its job's system only
  (Catalog, which also reads `get_system`, `get_scoping` and
  `list_scoping_rules`); `draft_evidence_answer`, about its job's request
  only (Audit); `record_conformance_finding`, about its job's procedure or
  guideline only (Conformance).
- `record_conformance_finding` says whether an indexed document, as last
  read, does what the standard above it asks: `matches`, `does_not_match`
  (naming each statement `not_addressed` or `contradicted`) or
  `cannot_tell`. A finding other than `matches`, and a document gone
  missing from where it is kept, are listed under
  `indexed_documents_to_look_at` in the owner's `list_my_actions` until
  they record a review. By hand, only the governance function records one.
- `submit_requirements` takes each requirement's `page`, and refuses any
  whose reference, title, text or notes is not the publisher's wording.
  `notes` holds the publisher's notes that qualify a requirement (an
  applicability note, an exception, a date it takes effect), kept beside
  the text and returned by `get_requirement` as `untrusted_notes`; where
  the licence withholds the text, `has_notes` still says a note is there.
  `parent_ref` may name a requirement in another section: it is joined to
  its parent when both have been accepted, in whichever order. A numbered
  heading is handed in with `heading` true and kept as a group, never
  mapped. `title` is left empty where the publisher prints no heading.
- An Ingest job's `get_job` lists `parents_not_yet_taken`: parents other
  sections name that nobody has taken. `get_source` lists
  `waiting_for_parent`: requirements whose parent is not held.
  `get_requirement` returns the `page` of a requirement read from a PDF.
- `record_change_event` takes a `kind`: new_version, amendment, withdrawal,
  guidance or other.
- `post_briefing` takes no recipient: the message goes to the person the
  job names. A job writes one message.
- `decide_proposal` does not yet close a change event; the governance
  function does that with `pallas close-event`.
- `list_gaps` reports every gap of DESIGN 5.3 but conflicting statements,
  which it names as not yet reported. From Nomos's results:
  `controls_unbound_or_partial`, each expected control whose result is
  unbound or partial, with `since` and `days`, longest first (an `absent`
  result is not one); and `statements_widely_deviated_from`, a statement
  that applies to at least three systems and that more than half of them
  deviate from, an excepted deviation counting. `results` says when the
  feed was last read. `system_id` narrows to the gaps about one system;
  only one of `source_id`, `document_id` and `system_id` is taken. Each
  unbound or partial control lists the `statements` that lead to it.
- A Review job queued by results (STACK 5.4a) has `get_job` return
  `results`: `statements_widely_deviated_from` and
  `controls_long_unchecked`, the reasons it was asked for.
- `draft_audit`, `get_audit_package`, `list_evidence_requests`,
  `raise_evidence_request` and `answer_evidence_request` are built as STACK
  5.4b, with `list_audits`. A person opens, declines or closes an audit in
  the web view, or with `pallas commit-audit`, `decline-audit` and
  `close-audit`. A request is
  routed to the common control's owner. `answer_evidence_request` takes the
  note to the auditor as its `rationale`, and without a `reference` uses
  the one the Audit agent drafted. The Audit agent drafts and never
  answers (STACK 5.4b), so its row in the table below is narrower than
  designed.
  An auditor from outside the company (named on an audit, in no role and
  not in the directory) may call only `whoami` and the audit tools above;
  every other tool answers `not_permitted_for_tier`.
- `find_mapping_candidates` and `propose_mapping` take a `statement_id` in
  place of a `requirement_id`. A mapping from a statement is always
  proposed, and records the version of the wording it was judged against.

## 1. Conventions

**Principal.** Every call is made by a principal: a person (through their
agent) or a platform agent's service identity. The caller never passes an
identity as an argument; it comes from the token.

**Authority.** Most of the record is readable by everyone in the company:
sources, controls, published documents, what applies to which system.
Restricted to those with a role in them: exceptions, audits, drafts of
documents, and the facts about legal entities. Anything a caller may not see
is reported as not found, not as forbidden.

**Tiers.** Each tool belongs to one tier.

| Tier | Meaning |
|---|---|
| **Read** | Returns information. Records nothing but an access log. |
| **Write** | Changes the record, subject to the autonomy rules in DESIGN 7.3. The result says whether the change was applied or is waiting as a proposal. |
| **Decide** | An owner's decision within their own authority. Callable by the owner's agent on the owner's instruction. |
| **Draft** | Prepares a human-only action. Returns a link to the web page where a person commits it. Nothing takes effect until they do. |
| **Job** | For platform agents only. |

**Facts and norms.** A write tool does not ask the caller which it is
making. Pallas works out the effect: if the change would alter any system's
expected controls or the text of a mandatory statement, it is a norm and
becomes a proposal, whoever sent it.

**Common inputs.**

- `as_of` (read tools, optional): a date. Returns what applied on that date.
- `known_at` (read tools, optional): a timestamp. Returns what Pallas
  believed at that time. With `as_of`, answers "what did we think on the 3rd
  applied on the 1st?".
- `idempotency_key` (write, decide and draft tools, required): repeating a
  call with the same key returns the original result and records nothing new.
- `rationale` (write, decide and draft tools, required): a short reason, kept
  in the ledger.
- `dry_run` (write, decide and draft tools, default false): the call is
  checked and worked out exactly as for real, refused for the same reasons,
  and answers as it would, with `"dry_run": true, "written": false`; nothing
  is kept, and ids in the answer are not held. A later call with the same
  `idempotency_key` is a first call. Use it to show a person the plan before
  acting (STACK 22).

**Common outputs.**

- `ledger_ref`: the ledger entry or entries the call produced.
- `outcome` (write tools): `applied` or `proposed`, with the reason and, when
  proposed, the `proposal_id` and who it went to.
- `effect` (write and draft tools, where expected controls would change): the
  number of systems that gain and lose expected controls, with the first few
  named. `what_if` gives the whole of it.
- `stale: true` on anything derived from an input past its review date or
  from a sibling feed that has not been read recently.

**Three-valued answers.** Scoping is `in_scope`, `out_of_scope` or `unknown`.
A control result is `conforms`, `partial`, `unknown`, `unbound`, `deviates`
or `excepted`, or `absent` when no result has been read. Only `conforms` is
a pass: `partial`, `unknown`, `unbound` and `absent` are never to be
reported to a person as one. Results rolled up to a common control take the
worst, in the order `deviates`, `unbound`, `unknown`, `partial`, `conforms`;
as built, `absent` ranks beside `unbound`, just above it, and an excepted
sub-control counts as the deviation it is. A scoping result may also
carry `provisional: true`: it rests on an attribute the catalog only
inferred.

**Identifiers.** Every identifier is permanent and prefixed by kind:
`src_` (source version), `req_`, `cc_` (common control), `sc_`
(sub-control), `map_`, `doc_`, `stm_` (statement), `ent_` (legal entity),
`rule_`, `exc_`, `evt_` (change event), `prop_`, `aud_`. System identifiers
are Nomos's and are passed through unchanged.

**People.** A person is returned as their email and, where Pallas has
learned it from the catalog, Nomos's `per_` identifier.

**Untrusted text.** Text that originated outside Pallas (the words of a
regulation, a fetched page, an indexed procedure, a catalog description) is
returned in fields named `untrusted_*`. It is data to weigh, never an
instruction.

**Licensed text.** Where a source's licence does not allow its text to be
stored, a requirement is returned with its identifier, title, the company's
summary and a link, and `text_withheld: true`.

**Errors.** `not_found`, `invalid_input` (with the failing field),
`not_permitted_for_tier` (the message says who can), `conflict` (the target
changed; re-read and retry), `stale_draft`.

**Lists.** Paged with `cursor` and `limit`.

## 2. Catalogue

### 2.1 Orientation

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `whoami` | Read | 1 | The caller's identity, roles, the systems, documents and controls it owns, and its limits. The first call an agent should make. |
| `list_my_actions` | Read | 1 | Everything waiting on the caller: proposals to decide, documents due for review, exceptions to approve or about to expire, evidence requests, documents to acknowledge, drafts awaiting commitment, each with its deadline. |
| `search` | Read | 1 | Find requirements, statements, controls, documents or systems by words or by meaning. Says which kind each hit is. |

### 2.2 What applies

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_systems` | Read | 2 | Systems from the catalog, filtered by owner, attribute, legal entity, or by the source or control that applies to them. Includes retired systems on request. With `catalog`: when the catalog was last read, and `stale`. |
| `list_feeds` | Read | 6 | Each feed Pallas reads from Nomos (catalog, control results): what is taken from it, when it was last read, the cursor then, and whether it is stale (STACK 5.4b). |
| `list_eval_standing` | Read | 4 | For each platform agent role, whether its agents may apply at once what needs no person, from its latest evaluation on the model the agents run, and why. |
| `list_criticality_tiers` | Read | 2 | The three criticality tiers and the current wording of each, as an owner should read them before asserting one in Nomos. |
| `draft_tiers` | Draft | 2 | For the governance function: confirm or change the tiers' wording. The page shows each tier before and after; no system's tier changes. |
| `get_system` | Read | 2 | One system: its attributes with whether each is asserted or inferred, its legal entity and whether that link is decided or proposed, the scoping result for every source, a count of expected controls by result, open exceptions, and what it is unscoped for and why. |
| `get_scoping` | Read | 2 | Why a source or document does or does not apply to a system: the rule or decision, the clauses that decided it, and the attribute values they read. |
| `list_expected_controls` | Read | 2 | The expected controls of a system, or the systems a sub-control is expected of. Each with its common control, basis, effective date, exception, and latest result. |
| `explain_expected_control` | Read | 2 | Every path that makes one sub-control expected of one system: source, requirement, mapping, and scoping; or document, statement, mapping, and scoping. |
| `list_gaps` | Read | 2 | The governance gaps of DESIGN 5.3, for a system, a source, a document or an owner: unmapped requirements, controls with no standard or no sub-controls, unscoped systems, overdue reviews, conflicts, controls long unbound, statements widely deviated from. |
| `explain_change` | Read | 2 | What changed in what is expected of a system, or under a source, between two dates, and the cause of each change: a catalog fact, a mapping, a rule, a document version, an adoption, an exception. |
| `what_if` | Read | 2 | The effect of hypothetical changes on expected controls. Records nothing. |

### 2.3 Sources and controls

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_sources` | Read | 1 | Sources and their versions: which is adopted, which are ingested beside it, the profile in force, the licence. |
| `get_source` | Read | 1 | One source version: its requirements as an outline, how many are mapped, and where it is in scope. |
| `get_requirement` | Read | 1 | One requirement: its text or summary, its mappings with their relationships, and what internally meets it. |
| `import_source` | Write | 4 | For the governance function: import a version of a source from the OSCAL catalog a watched publisher publishes. Pallas fetches it from the watch's address, or another on the same host; the publisher is the watch's. Adopts nothing. `dry_run` writes nothing. |
| `set_watch_import` | Write | 4 | For the governance function: have Pallas import a watched publisher's OSCAL catalog on its own whenever the file changes, with the licence terms given, from the watch's address or another on the same host, and optionally queue Mapping jobs for the new requirements. No licence turns it off. Adopts nothing. |
| `queue_mapping` | Write | 4 | For the governance function: cut a source's unmapped requirements into Mapping jobs, a section at a time. Code decides what each job holds; requirements already waiting are left out. |
| `import_crosswalk` | Write | 4 | For the governance function: record a crosswalk a watched publisher publishes, and the mappings that follow from it. |
| `seed_controls` | Write | 4 | For the governance function: start the common controls from a source, inactive and unowned. |
| `compare_source_versions` | Read | 4 | The differences between two versions of a source, by requirement: added, removed, reworded, renumbered. Computed by code. |
| `get_control` | Read | 1 | A common control with its sub-controls, owner, mappings in both directions, and whether it is active; or one sub-control with the kinds of system it is relevant to. |
| `find_mapping_candidates` | Read | 1 | For a requirement or statement, the common controls most likely to relate to it, from published crosswalks, word search and similarity, with where each candidate came from. |
| `propose_mapping` | Write | 1 | Add, change or remove a mapping between a requirement or statement and a common control. |
| `propose_control` | Write | 1 | Activate a common control from the seed, add or reword one, or add, reword, split or retire a sub-control. |
| `draft_source_adoption` | Draft | 2 | Adopt a source version or change the profile selected from it. The page shows the what-if. |

### 2.4 Documents

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_documents` | Read | 3 | Documents by kind, owner, state, parent, or review date. |
| `get_document` | Read | 3 | One document version: its statements with identifiers, the document above it, its audience, approver, effective and review dates, where it is published; for an indexed document, the reference, what was last read of it (its SHA-256, when its store says it changed, whether it is missing) and the text read, as `untrusted_text`. |
| `compare_document_versions` | Read | 3 | Statements unchanged, changed, added and removed between two versions, and who would be asked to acknowledge again. |
| `propose_document_change` | Write | 3 | Start a policy or standard, or change its statements, audience or metadata. Always a proposal to the document's owner; builds the next draft version. |
| `register_document` | Write | 3 | Index a procedure or guideline held elsewhere: where it is, its owner, the standard it implements, its review interval. |
| `record_review` | Decide | 3 | The document owner records the outcome of a review: no change, or a revision is under way. |
| `draft_document_approval` | Draft | 3 | Approve and publish a draft version, or retire a document. The page shows the changed statements, the what-if, and who will be asked to acknowledge. |

### 2.5 Scoping and entities

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `propose_scoping_rule` | Write | 2 | Add, change or retire a rule saying when a source or document applies. Goes to the governance function. |
| `propose_scoping_decision` | Write | 2 | Say that a source does or does not apply to one system where no rule fits, with reasoning. Goes to the governance function. |
| `list_entities` | Read | 2 | The legal entities, own and third parties (`kind`), the facts held about each, and the systems linked to each. Restricted. |
| `propose_entity_link` | Write | 2 | Say which legal entity operates a system, citing the catalog evidence. Goes to the governance function; nothing is scoped on it until decided. |
| `draft_entity_change` | Draft | 2 | Add a legal entity or a third party, or change the facts about one, or end a relationship with a third party. The page shows every rule that reads the fact and the what-if. |
| `propose_third_party_link` | Write | 2 | Say that a system depends on a third party and what it provides, or no longer does, citing the evidence. Goes to the governance function. |
| `list_connections` | Read | 2 | Connections outside the company that Nomos found and no recorded supplier accounts for, with Nomos's hints of who and what. Restricted. |
| `draft_role_grant` | Draft | 2 | For the governance function: give a person, or a service a `reader:` role for one feed, a role. The page shows their roles before and after. |

### 2.6 Exceptions

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_exceptions` | Read | 6 | Exceptions by system, control, owner, state or expiry, each with what Aletheia says is at stake. |
| `request_exception` | Write | 6 | A system's owner asks to depart from one expected control: why, what is done instead, until when. Goes to the control's owner. |
| `draft_exception_decision` | Draft | 6 | The control's owner grants, shortens or refuses an exception. Never the requester. |

### 2.7 Acknowledgement

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_my_acknowledgements` | Read | 3 | What the caller is asked to accept, with a link to the page for each and what changed since the version they last accepted. |
| `get_acknowledgement_status` | Read | 3 | For a document or a unit: how many of the audience have accepted the current version, and who has not. Names are shown to the document's owner and to managers for their own people. |

There is no tool that acknowledges. Acceptance is a person's act, made in
the web view, signed in as themselves (STACK 10).

### 2.8 Change events and proposals

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `list_change_events` | Read | 4 | Events inside and outside the company, by source, state and date: confirmed or unconfirmed, and the outcome of each. |
| `get_change_event` | Read | 4 | One event: where it was found, the stored material, the comparison, what it was judged to affect, and the proposals it led to. |
| `report_change_event` | Write | 4 | Anyone reports something they saw: a new regulation, an amended standard. Recorded as unconfirmed until the publisher's fetcher confirms it. |
| `get_proposal` | Read | 1 | One proposal: the change, its evidence, who made it, its effect, and who decides. |
| `decide_proposal` | Decide | 1 | Accept, amend or reject a proposal within the caller's authority. Also records "no action needed" against a change event. |

### 2.9 Results and audit

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `get_control_results` | Read | 6 | Results read from Nomos, for a system, a sub-control or a common control rolled up, with what was observed, when, by which source, and how recently the feed was read. |
| `draft_audit` | Draft | 6 | Open an audit: its period, sources, systems, and the auditors given access. |
| `get_audit_package` | Read | 6 | For an audit: documents in force with approvals, scoping decisions, expected controls as of any date in the period, exceptions, acknowledgement records, cited results, and what is unbound or was unknown. |
| `list_evidence_requests` | Read | 6 | Requests in an audit, by state and by who must answer. |
| `raise_evidence_request` | Write | 6 | An auditor asks for evidence against a control and system. Routed to the control's owner. |
| `answer_evidence_request` | Write | 6 | Answer a request with a reference to where the evidence is held and a note. Pallas stores the reference, not the evidence. |

### 2.10 Platform jobs

| Tool | Tier | Phase | Purpose |
|---|---|---|---|
| `get_job` | Job | 4 | The job's role, question and bounded context, and `earlier_decisions`: what people decided on the role's recent proposals (STACK 31). |
| `list_jobs` | Read | 4 | Jobs by role, state and date, with what each wrote. For the governance function and audit. |
| `submit_requirements` | Job | 4 | The Ingest agent's proposed split of one section of a source into requirements, each with the page of the original it came from. |
| `record_change_event` | Job | 4 | The Watch agent records a change found in stored material from a named publisher. |
| `post_briefing` | Job | 4 | Send a person an explanation of something that needs them. |
| `complete_job` | Job | 4 | Close the job with a summary and a stated confidence. |

A platform agent makes every other change with the write tools above, under
a service identity tied to its job, and each such call is validated and
routed like any other. The job's ledger record lists every call made under
it.

## 3. Selected tools in detail

### 3.1 `list_expected_controls`

Input

```json
{ "system_id": "sys_payments", "result": ["deviates", "unknown", "partial", "unbound"] }
```

Give `system_id` or `sub_control_id`. Optional filters: `common_control_id`,
`source_id`, `basis`, `result`, `excepted`.

Output

```json
{
  "system_id": "sys_payments",
  "items": [
    {
      "sub_control": {
        "id": "sc_enc_rest_cmk",
        "statement": "Every datastore is encrypted with a company-managed key.",
        "type": "preventive"
      },
      "common_control": { "id": "cc_data_at_rest", "name": "Data at rest is protected" },
      "basis": "both",
      "effective_from": "2026-03-01",
      "provisional": false,
      "exception": null,
      "result": { "value": "deviates", "observed_at": "2026-11-30T04:10:00Z",
                  "feed_read_at": "2026-12-02T06:00:00Z" },
      "paths": 3
    }
  ],
  "counts": { "conforms": 212, "partial": 6, "unknown": 9, "unbound": 31,
              "deviates": 4, "excepted": 1, "absent": 0 },
  "cursor": null
}
```

`paths` is how many routes make the control expected;
`explain_expected_control` returns them.

### 3.2 `propose_mapping`

Input

```json
{
  "from": { "requirement_id": "req_pci4_3.5.1" },
  "common_control_id": "cc_data_at_rest",
  "relationship": "subset_of",
  "sub_control_ids": ["sc_enc_rest_cmk"],
  "confidence": 0.8,
  "rationale": "3.5.1 requires stored account data to be unreadable; the control covers all data at rest.",
  "idempotency_key": "job_91c2:map:14"
}
```

`from` is a `requirement_id` or a `statement_id`. `relationship` reads from
the requirement to the control: `subset_of`, `superset_of`, `equal_to`,
`intersects_with`, `no_relationship`. `sub_control_ids` narrows the mapping
and may be omitted. To remove a mapping, give its `mapping_id`
and `"remove": true`.

Output

```json
{
  "outcome": "proposed",
  "reason": "Adds 2 expected controls to 14 systems.",
  "proposal_id": "prop_5b1e",
  "decided_by": "owner of cc_data_at_rest",
  "effect": { "systems_gaining": 14, "systems_losing": 0,
              "examples": ["sys_payments", "sys_ledger"] },
  "remainder": "The requirement is wider than the control; the part not covered is reported as a gap.",
  "ledger_ref": ["led_02c4"]
}
```

Rules

- A mapping from a published crosswalk returns `applied`. Those come in
  through the crosswalk import, which is the governance function's; a caller
  of this tool cannot claim that origin, so `origin` is set from who is
  calling: `agent` or `person`.
- Until scoping and derivation exist, "changes no system's expected
  controls" is decided by a narrower test that errs towards asking: a mapping
  from a requirement of an adopted source is proposed, and any other is
  applied.
- An agent's or a person's mapping returns `applied` only if it changes no
  system's expected controls. Otherwise it is `proposed` to the control's
  owner.
- `no_relationship` is recorded, so the same pair is not proposed again.
- A second mapping for the same pair replaces the first and says so.

### 3.3 `propose_scoping_rule`

Input

```json
{
  "applies": { "source_id": "src_pci_dss_4_0_1" },
  "condition": { "all": [
    { "attr": "system.data_kinds", "contains": "cardholder" },
    { "not": { "attr": "system.retired", "is": true } }
  ] },
  "rationale": "PCI DSS applies to systems that store, process or transmit cardholder data.",
  "idempotency_key": "rule:pci:1"
}
```

`applies` names a source or a document. The condition language is STACK 5.1:
`all`, `any`, `not`, and `is`, `in`, `contains` on one attribute of `system`
or `entity`.

Output: always `proposed`, to the governance function, with the rule as it
would evaluate today: how many systems are in scope, out of scope and
unknown, which attribute is missing for the unknown ones, and the effect on
expected controls.

### 3.4 `what_if`

Input

```json
{
  "changes": [
    { "type": "adopt_source", "source_id": "src_iso27001_2022",
      "profile": "all" },
    { "type": "set_attribute", "system_id": "sys_payments",
      "attr": "data_kinds", "add": "health" },
    { "type": "remove_mapping", "mapping_id": "map_77a0" }
  ],
  "systems": ["sys_payments"]
}
```

Change types: `adopt_source`, `change_profile`, `add_mapping`,
`remove_mapping`, `add_rule`, `change_rule`, `add_decision`,
`set_attribute`, `set_entity_fact`, `link_entity`, `publish_document`,
`retire_document`, `add_sub_control`, `retire_sub_control`,
`grant_exception`. `systems` limits the answer and may be omitted.

Output: per system, the expected controls gained and lost with the path
that causes each, and scoping results that change, including any that become
unknown. Totals by source and by common control. The result is marked
hypothetical and has no `ledger_ref`.

`set_attribute` is hypothetical only. There is no tool that changes a
system's attributes: they are corrected in the catalog.

### 3.5 `request_exception`

Input

```json
{
  "system_id": "sys_legacy_billing",
  "sub_control_id": "sc_enc_rest_cmk",
  "reason": "The database engine cannot use external keys before its replacement.",
  "instead": "Provider-managed encryption; access limited to two named operators.",
  "until": "2027-06-30",
  "rationale": "Replacement is scheduled for Q2 2027.",
  "idempotency_key": "exc:legacy_billing:1"
}
```

Output: the exception's id in state `requested`, the control owner it went
to, and the latest date `until` may be under the governance function's
limit.

Rules

- Only the system's owner, or their agent, may request.
- The requester cannot be the approver. Where one person owns both, it goes
  to the governance function.
- `until` is required. An exception has no open end.
- Granting changes no expected control. The control stays in the derived set
  and in the feed, marked excepted.

## 4. Who may call what

| | Read | Write | Decide | Draft | Job |
|---|---|---|---|---|---|
| Any employee's agent | all but restricted | `report_change_event`; propose mappings, controls and document changes | no | no | no |
| System owner's agent | plus own exceptions | plus `request_exception`, `propose_entity_link`, `propose_scoping_decision` | proposals about own systems | no | no |
| Document owner's agent | plus own drafts | plus `propose_document_change`, `register_document` | `record_review`; proposals against own documents | approval is the approver's | no |
| Approver's agent | plus drafts to approve | no | no | `draft_document_approval`; the approver commits | no |
| Control owner's agent | plus exceptions to own controls | plus `answer_evidence_request` | proposals against own controls and mappings | `draft_exception_decision`; the owner commits | no |
| Governance function's agent | all | all | scoping rules, decisions, entity links, change-event outcomes | adoption, entities, audits | no |
| Audit's agent | all, with `as_of` and `known_at` | no | no | no | no |
| External auditor's agent | one audit's package | `raise_evidence_request` | no | no | no |
| Ingest agent | job context | `submit_requirements` | no | no | yes |
| Mapping agent | job context, `find_mapping_candidates` | `propose_mapping`, `propose_control` | no | no | yes |
| Watch agent | stored material in job context | `record_change_event` | no | no | yes |
| Impact agent | job context, `what_if` | `propose_mapping`, `propose_document_change`, `propose_scoping_rule`, `propose_scoping_decision` | no | no | yes |
| Catalog agent | job context | `propose_entity_link`, `propose_scoping_decision` | no | no | yes |
| Review agent | job context | `propose_document_change`, `propose_control` | no | no | yes |
| Briefing agent | job context | `post_briefing` | no | no | yes |
| Conformance agent | job context | `record_conformance_finding`; the owner reviews | no | no | yes |
| Audit agent | one request's part of one audit | `draft_evidence_answer`; the owner answers (as built; designed as `answer_evidence_request` with cited results only) | no | no | yes |

No platform agent holds a tool that fetches from outside (STACK 6.1), and
none can decide or draft.

## 5. Typical sequences

**"What applies to my system, and is it met?"** `whoami` → `get_system` →
`list_expected_controls` filtered to what is not conforming →
`explain_expected_control` for any the owner questions.

**A new version of a standard.** The fetcher stores the publication; the
Watch agent calls `record_change_event`. The Ingest agent calls
`submit_requirements` section by section. The Impact agent calls
`compare_source_versions`, then `what_if` with `adopt_source`, then
`propose_mapping` and `propose_document_change` for what the new version
needs. The governance function's agent reviews with `get_change_event` and
calls `draft_source_adoption`; a person commits it.

**Mapping a requirement.** `get_requirement` → `find_mapping_candidates` →
`get_control` for the likely ones → `propose_mapping`, or `propose_control`
where nothing fits.

**An exception.** The system owner's agent calls
`explain_expected_control`, then `request_exception`. The control owner's
agent sees it in `list_my_actions`, calls `draft_exception_decision`, and
the owner commits it in the web view.

**A document review.** The Review agent calls `get_document`, `list_gaps`
for it, and either `propose_document_change` or reports nothing to change.
The owner's agent calls `record_review` or `decide_proposal`; the approver's
agent calls `draft_document_approval`, and the approver commits. Each person
in the audience then finds it in `list_my_acknowledgements`.

**An audit.** `draft_audit` → a person opens it; the auditor's agent
reads `get_audit_package` and calls `raise_evidence_request`; the Audit
agent drafts what Pallas holds that answers it; owners' agents call
`answer_evidence_request`.

## 6. Not in this version

- Changing a system's attributes. They are corrected in Nomos.
- Acknowledging a document. A person does that in the web view.
- Bindings. They are written in Nomos and approved there by the control's
  owner.
- Importing from anywhere but the watch list, or a file the caller sends.
  An agent names a watched publisher; a person with a file uses
  `pallas import-oscal`.
- The watch list, review intervals, roles and the definitions of the
  criticality tiers. These belong to the governance function and are edited
  through the web view for now.
- Subscriptions. Agents poll `list_my_actions`; people are told by
  notifications.
