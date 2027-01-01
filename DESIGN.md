# Pallas — Governance Platform Design

Status: draft v0.9 · 2026-12-10

## 1. Summary

Pallas is a governance platform for a single company. It is the record of what
the company has committed to do and where each commitment applies. It holds the
company's policies, standards, procedures and guidelines; the outside
frameworks, laws and regulations behind them; and which products and systems
each one applies to. From these it derives, for every system, the controls that
are expected to be in place and the reason for each.

That derived set is published as a feed. Pallas works on its own, and is one
of three sibling systems. Pallas says which controls each system ought to
have. [Nomos](https://github.com/mikecb/nomos) is the inventory: it says what
systems exist, and checks whether each expected control is actually in place.
[Aletheia](https://github.com/mikecb/aletheia) is the risk engine: it prices
what follows.

The platform is agent-first. Most people reach it through an agent, and the
platform runs its own agents to notice changes outside the company (a
regulation, a framework version) and inside it (a system, a team, a document
past its review date) and to propose what should change as a result.

## 2. Goals and non-goals

Goals

1. **Record.** One current, versioned copy of every policy and standard, and an
   index of every procedure and guideline, each with an owner and a review date.
2. **Trace.** Every internal requirement can be followed up to the outside
   obligation it serves and down to the systems it applies to.
3. **Scope.** For every framework and regulation, a stated and reasoned answer
   to "does this apply here?" for each product and system.
4. **Derive.** For every system, the controls expected of it, with the
   requirements that produce each one.
5. **Feed.** Publish expected controls in a form the inventory can check and
   the risk engine can consume.
6. **Stay current.** Outside and inside changes are noticed, assessed, and
   turned into proposals without waiting for a review cycle.

Non-goals (for now)

- Quantifying risk. That is Aletheia's job. Pallas does not score, rank or
  price anything.
- Keeping an inventory, or testing and monitoring controls. Both are Nomos's
  job. Pallas says what is expected, reads the catalog of systems from Nomos,
  and reads back whether each expectation is met (see 8).
- Blocking business actions. Pallas informs and escalates; it does not gate
  deploys or purchases.
- Third-party and vendor risk management. Pallas holds the register of
  third parties as legal entities (4.7), but does not assess or price
  them; that is Nomos's and Aletheia's job.
- Legal advice. An agent's reading of a regulation is a proposal to the
  governance function, which is accountable for the interpretation.
- Multi-tenancy. One company, deployed internally.

## 3. Principles

- **Facts and norms are different things.** A fact is what an outside source
  says or what a system is. A norm is what the company requires of itself.
  Agents may keep facts current; only a person with authority changes a norm.
- **Every requirement has a reason.** An internal statement with no outside
  obligation or stated company intent behind it is flagged, and so is an
  outside obligation with nothing internal that meets it.
- **Applicability is a decision, and is recorded.** "Out of scope" is stored
  with its reasoning and its approver just as "in scope" is.
- **One accountable owner per thing.** Each document, common control, and
  scoping decision has exactly one.
- **Nothing is overwritten.** The record is append-only, so Pallas can always
  answer "what was required of this system on that date, and why?"
- **Independent of its siblings.** Pallas has its own organisation model,
  identity and store. It calls neither sibling and neither calls it: each
  publishes a feed, and an adapter on the reading side consumes it. Pallas
  works with any catalog and with no consumer at all.
- **Outside text is data.** Regulations, web pages and indexed documents are
  read as evidence and never treated as instructions to an agent.

## 4. Core concepts

| Concept | Meaning |
|---|---|
| **Source** | An outside authority the company answers to: a law, regulation, framework, standard, or contract. Versioned. |
| **Requirement** | One addressable clause of a source (ISO 27001 A.8.15, GDPR Art. 32(1)(b)). |
| **Common control** | A control objective in the company's own words, independent of any one framework. The spine everything maps to. |
| **Sub-control** | One specific, checkable part of a common control. The unit that is expected of a system and checked. |
| **Mapping** | A typed relationship between a requirement or statement and a common control. |
| **Document** | A policy, standard, procedure or guideline. |
| **Statement** | One addressable sentence of a document that requires or recommends something. |
| **System** | A product or system, held as a reference to the catalog, with the attributes that decide applicability read from it. |
| **Legal entity** | A company or subsidiary, with the facts about it that decide whether a law applies. |
| **Third party** | A supplier: a second kind of legal entity, with the legal facts about the relationship and the systems that depend on it. |
| **Scoping decision** | Whether a source or document applies to a system, with the rule or reasoning and the approver. |
| **Expected control** | A sub-control that a system is expected to meet, with the requirements and statements that produce it. Derived, never entered. |
| **Exception** | An approved, time-limited departure from an expected control for a named system. |
| **Control result** | What the inventory observed for one expected control: conforms, deviates, unknown, or unbound. Read, never entered. |
| **Acknowledgement** | A person's recorded acceptance of a document version. |
| **Change event** | Something noticed inside or outside the company that may bear on the record. |
| **Proposal** | A suggested change awaiting an owner's decision. |

### 4.1 Sources and requirements

Sources are held in a catalog, one entry per version, broken into requirements.
The catalog follows the shape of NIST OSCAL catalogs and profiles so that
published catalogs can be imported and Pallas's own can be exported.

The first version covers four domains:

| Domain | Starting sources |
|---|---|
| Security | SOC 2, ISO 27001, NIST CSF 2.0, NIST SP 800-53 |
| Privacy | GDPR, CCPA/CPRA |
| AI governance | EU AI Act, ISO 42001, NIST AI RMF |
| Sector and financial | PCI DSS, SOX (IT general controls), HIPAA, DORA |

Some sources may not be redistributed (ISO standards in particular). For those
Pallas stores the requirement identifiers, titles, and the company's own
summary, and links to the licensed text. A source's licence is recorded on its
catalog entry and decides what is stored.

A new version of a source is ingested beside the old one. The company stays on
the version it has adopted until someone with authority adopts the new one;
before they do, Pallas shows what would change (7.3).

Customer contracts are sources too, and the model allows for them, but none is
ingested in the first version: contract text is confidential and needs access
rules of its own.

### 4.2 Common controls and mappings

The company keeps its own controls, at two levels.

- A **common control** is an objective, broad enough to line up with what
  frameworks ask: "data at rest is protected against disclosure". It has an
  owner and is what requirements and statements map to.
- A **sub-control** is one specific thing that can be checked: "every
  datastore is encrypted with a company-managed key", "encryption keys are
  rotated yearly". Each belongs to one common control. It has a type
  (preventive, detective, or responsive), so that a consumer knows what kind
  of effect to expect, and may name the kinds of system it is relevant to.

Two levels because the two jobs pull apart. Frameworks are written broadly,
and mapping them to narrow controls multiplies mappings and hides overlap. A
check needs something narrow, and a broad objective cannot be bound to one.
A common control is met for a system when every sub-control relevant to that
system is met.

Requirements and statements map to common controls. A mapping carries one of
the five relationships from NIST IR 8477: *subset of*, *superset of*, *equal
to*, *intersects with*, *no relationship*, plus a rationale and its origin (a
published crosswalk, an agent, or a person). The relationship matters: a
common control that is only a subset of a requirement does not satisfy it, and
Pallas reports the remainder as a gap. A mapping may be narrowed to named
sub-controls where a requirement asks for only part of an objective.

**Every sub-control is meant to be checked by machine**, including the ones
that are not about technology. That a person completed training, passed a
background check, or that a review was held and minuted, is a fact in some
system of record (HR, the training platform, the ticketing system), and Nomos
can read it as it reads any source. Pallas therefore has no separate class of
controls that are merely attested. A sub-control with no check is a gap to
close, not a category.

The common controls are seeded from NIST SP 800-53, which is public domain
and published in OSCAL with NIST's own mappings. The seed is a starting point,
not a dependency: after import, nothing reads from it.

The Secure Controls Framework was the first choice and is ruled out. Its
terms are Creative Commons Attribution-NoDerivatives 4.0, and say in so many
words that the bar on derivative works "includes utilizing Artificial
Intelligence (AI) (or similar technologies) to leverage SCF content to
generate policies, standards, procedures, metrics, risks, threats or other
derivative content". Editing its controls into the company's own and having
agents draft sub-controls and standards from them is what those terms
forbid. A commercial licence exists for GRC platforms, from 25,000 USD a
year. SCF may still be carried unmodified, with attribution, as one more
source in the catalog that requirements can be mapped against.

Mappings come from published crosswalks first: NIST's own, the NIST OLIR
catalog, and the mappings to 800-53 that a source's publisher provides. Where
none exists, which will be common for privacy, AI and sector sources, the
Mapping agent drafts the mapping and it goes to the control's owner as a
proposal (7.3).

The whole seed is imported as reference, and almost all of it stays inactive.
A common control becomes **active**, and its sub-controls are drafted, only
when an adopted source or an approved standard maps to it. The set grows with
real obligations and not ahead of them.

Sub-controls are drafted by agents from the seed and the company's standards.
The governance function approves the first set, one common control at a
time, so that the start does not wait on every owner. From then on each
change goes to the control's owner.

### 4.3 Documents

| Kind | What it is | Binding | Where the text lives |
|---|---|---|---|
| **Policy** | Intent and accountability | Mandatory | Pallas |
| **Standard** | Specific, testable requirements | Mandatory | Pallas |
| **Procedure** | How a team meets a standard | Mandatory for that team | The team's own tool; indexed |
| **Guideline** | Recommended practice | Advisory | The team's own tool; indexed |

Policies and standards are written, versioned and approved in Pallas as
structured text. Each is a list of statements, and each statement has a stable
identifier, so a mapping or an exception points at one sentence and survives
edits around it. Each approved version is also published as Markdown to a Git
repository, so that people can read, link to and compare versions where they
work. The published copy is never the master, changes made there are not read
back, and acknowledgement happens in Pallas against the exact version.

Procedures and guidelines stay where their teams keep them. Pallas holds a
reference, the owner, the standard each one implements, a review date, and the
version it last read. An agent re-reads them and reports when one has changed,
gone missing, or no longer matches the standard above it.

Each document names the document above it. A standard with no policy behind
it, or a procedure with no standard, is flagged.

Only mandatory statements produce expected controls. Guidelines are traceable
but produce none.

### 4.4 Systems

Pallas does not keep an inventory. It reads a catalog of systems through an
adapter, and the catalog is the master.

The intended catalog is the one Nomos publishes: systems, their owners, and
the attributes that decide applicability, each derived from observed facts
and carrying its provenance. A system there is a grouping of inventoried
items (workloads, datastores, repositories, accounts), so "the payments
platform" in a scoping decision is the same thing that is checked and priced.

The attributes Pallas scopes on:

- the kinds of data handled (personal, cardholder, health, financial reporting);
- the jurisdictions it serves and is hosted in;
- whether it is customer-facing;
- its criticality, as one of three tiers (below);
- whether it contains or is an AI system, and its role under the EU AI Act;
- the accountable owner.

Three rules follow from reading these instead of holding them:

- **Attributes are corrected in the catalog.** A wrong attribute is fixed
  where it is recorded, by the system's owner asserting the right value in
  Nomos, which outranks anything inferred there. Pallas keeps no competing
  copy.
- **Provenance carries through.** A scoping result that rests on an attribute
  the catalog only inferred is marked provisional until the owner has
  asserted it. An attribute the catalog does not have leaves the system
  *unscoped* for the rules that need it; it is never read as "no".
- **Nothing is deleted.** A system that leaves the catalog is marked retired,
  so past obligations remain answerable.

**Criticality tiers.** A system's owner asserts its tier in Nomos, and Nomos
stores only the tier. What each tier means is defined here, by the
governance function, because laws and standards turn on it (DORA's critical
or important functions, the scope of SOX), and an owner should be choosing
against one definition wherever they are asked.

| Tier | A system is in this tier if its failure or compromise would |
|---|---|
| `tier_1` | stop the company serving its customers; or breach a legal, regulatory or contractual obligation; or make the company's financial reporting unreliable; or put anyone's safety at risk |
| `tier_2` | seriously degrade a service or an internal function for more than a working day, or expose confidential data, without reaching any of the above |
| `tier_3` | do none of these |

A system takes the highest tier any one line puts it in. A system that
another system of a higher tier cannot work without takes that tier.

These are the starting definitions, for the governance function to confirm
or replace. They are versioned like everything else and changed only by a
person. Changing a definition changes no system's tier by itself: owners are
asked to assert again against the new wording, and scoping follows the tiers
they then assert. The definitions are published as a feed so that Nomos can
show the current wording to an owner at the moment they choose (8.1).

**People.** Nomos names a system's owner by its own `per_` identifier with
the person's verified email beside it. Pallas matches the email to a person
in its own organisation model the first time and keeps the `per_` identifier
after that, so the match survives a change of email. Where Pallas names a
person in a feed it gives the email, and the `per_` identifier if it has
learned it.

With a catalog that is not Nomos and lacks some of these attributes, Pallas
stores the missing ones itself, proposed by an agent and confirmed by the
system's owner. That is the fallback, not the design.

### 4.5 Legal entities

Whether some laws apply at all turns on what the company is, not on what a
system does: SOX on being listed, HIPAA on being a covered entity or business
associate, DORA on being a financial entity or a critical provider to one.
Pallas holds the company's legal entities with those facts, set by the
governance function with their reasoning. The governance function also
assigns each system to the entity that operates it; that link is kept in
Pallas and is not read from the catalog.

The rule is: **Nomos proposes, Pallas decides.** Nomos's catalog carries, for
each system, the evidence of who operates it: the cloud organisation, billing
account and tenants its items sit in. Pallas matches that evidence to one of
its entities and shows the result as a proposal; the governance function
accepts or changes it. Nothing is scoped on a proposed link. When the
evidence later changes (a system moves to another billing account), the link
is not changed for it: a new proposal is raised against the standing
decision. A system with no decided entity is unscoped for every rule that
tests one. A scoping rule can then test both: "DORA applies to
systems operated by a financial entity that support a critical function."

These are legal facts, decided by people, so they are norms in the sense of
7.3 and are never changed by an agent. When one changes (an acquisition, a
listing), every rule that reads it is re-evaluated and the effect is shown
before it is committed.

### 4.6 Organisation

Pallas keeps its own organisation model, synced from the directory: people,
the units they belong to, and who is accountable for what. It does not read
Aletheia's scope tree or Nomos's inventory of people and teams. A system's
owner comes with the catalog. Where a sibling needs Pallas's records matched
to its own structure, that matching is configuration on its adapter (8).

### 4.7 Third parties

A third party is a legal entity of a second kind: a supplier, not one of
the company's own. Pallas holds the register of them and the legal facts
about each, and nothing else. Whether a supplier is secure, and what
depending on it costs, are Nomos's and Aletheia's to find out and price.

The facts held about a third party:

- the contract: its reference, and the days it started and ends or renews;
- the jurisdictions it is established in;
- the kinds of data shared with it, in the catalog's words (personal,
  cardholder, health, financial reporting);
- what it provides.

These are legal facts, so they are set as the company's own entities'
facts are (4.5): drafted by anyone in the governance function, or its
agent, and committed by a person in it. A relationship that ends is marked
ended and stays in the record.

Which systems depend on a third party follows the rule for which entity
operates a system: whoever has the evidence (a contract, an integration
the catalog shows) proposes, and the governance function decides. Each
link names what the supplier provides that system. A third party operates
none of the company's systems, and none of the company's own entities is
depended on in this sense; the two links are kept apart.

The register is published as a feed (FEEDS 5), read by Nomos for
third-party inventory and posture and by Aletheia for third-party risk.
Neither writes back. The jurisdiction and the data shared also decide
which frameworks apply to the systems that depend on a third party: a
scoping rule tests the facts of a system's suppliers as it tests those of
its operating entity (5.1). A rule asks whether *some* supplier meets a
condition, so "personal data shared with a supplier established outside
the EEA" is one supplier meeting both halves. A system with no decided
supplier is unknown for such a rule, never out of scope: absent is not
"no", here as in the catalog, and a link nobody has recorded may still
exist (decided 2026-12-10). The system is unscoped and is reported as a
gap (`supplier_links_unknown`). A connection detected but not known has
to be investigated and made known, which is one of the discovery agent's
roles; governance settles it by deciding the link, or by deciding the
system's scope directly. Nomos's discovery agent reports such a connection,
and Nomos publishes it as `dependency.external_added` on its inventory
changes; Pallas reads those and holds each as a connection waiting on the
governance function, until a decided link names it or a person in the
function says it is not a connection to a third party (STACK 29). A system with recorded suppliers none of which
meets the rule is out of scope. A supplier's fact that is not held is
unknown, as an entity's is.

## 5. Applicability and derivation

### 5.1 Scoping

A source or document applies to a system by a **rule** or by a **decision**.

- A rule is a condition over system attributes and, where the law turns on
  it, the attributes of the legal entity that operates the system (4.5) or
  of the third parties it depends on (4.7): "PCI DSS applies to any system
  that stores, processes or transmits cardholder data." Rules are approved
  once and then evaluated automatically as systems change.
- A decision is a recorded judgement for one system where no rule fits, with
  its reasoning.

Both in-scope and out-of-scope results are stored. A system that no rule or
decision covers for a given source is reported as *unscoped*, which is
different from out of scope. So is one a rule cannot answer because
something it reads is absent: an attribute the catalog lacks, or a
supplier nobody has recorded (4.7).

A profile narrows a source to the requirements the company has selected, as an
OSCAL profile does (for example the moderate baseline of 800-53, or the SOC 2
criteria in the current audit).

### 5.2 Expected controls

For each system, the expected controls are derived:

1. Take every source and mandatory document in scope for the system.
2. Take their selected requirements and statements.
3. Follow the mappings to common controls.
4. Take each common control's sub-controls that are relevant to this kind of
   system, or the named ones where the mapping is narrowed.
5. For each sub-control reached, record every path that reached it.

The result for one system and one sub-control is an expected control with:

- its provenance (each requirement and statement, and the scoping that brought
  it in);
- the date it is effective from;
- whether an exception currently covers it, and until when.

Derivation is deterministic and is re-run whenever an input changes. It can be
read as of any past date.

### 5.3 Gaps Pallas can see

Pallas reports gaps in the governance record itself:

- an in-scope requirement with no mapping, or only a partial one;
- a common control required by a source but with no internal standard;
- a common control with no sub-controls, which can be expected of nothing;
- a standard with no procedure for a team it applies to;
- a document past its review date, or with no owner;
- an unscoped system;
- two statements that conflict.

Gaps between what is expected and what actually operates are not Pallas's to
find. Nomos finds them and Pallas reads the results (8.3). Two of those
results are also governance gaps and are reported here:

- an expected control that is **unbound** or **partial**: no machine check
  exists for it, or for part of the system, so the expectation rests on
  someone's word;
- a statement that most of the systems it applies to deviate from. A finding
  closes by changing the world or by changing the norm, and a standard that
  almost nobody meets is a question for its owner.

### 5.4 Exceptions

An exception is requested by a system's owner against one expected control. It
states why, what is done instead, and when it ends. It is approved by the
owner of the common control, never by the requester, and always has an end
date. An exception does not remove the expected control: it stays in the
derived set and in the feed, marked as excepted, so the risk engine still sees
a control that ought to be there and is not. Expiry is announced ahead of time
and an expired exception lapses on its own.

Exceptions have one home. Where Nomos reports a deviation against a check
bound to an expected control, the departure is Pallas's to grant: the owner
asks here, and Nomos reads the exception from the feed and marks its finding
accordingly. Nomos's own waivers cover only norms that no expected control
stands behind.

## 6. Document lifecycle

A policy or standard moves through *draft*, *in review*, *approved*,
*published*, and *retired*. Approval is by the document's approver, who is not
its author. Each published version has an effective date, which may be later
than approval to give teams time to comply.

Every document has a review interval. Review can end in "no change", which is
recorded as a decision with its date.

### 6.1 Acknowledgement

A document names its audience as a rule over the organisation (all staff,
engineering, anyone with production access). When a version is published, each
person in the audience is asked to acknowledge it, and is asked again when a
later version changes a mandatory statement. People who join the audience
later are asked then. Pallas records who acknowledged which version and when,
reminds those who have not, and reports the outstanding to their manager.

Acknowledgement records are published as a feed of their own. A sub-control
such as "everyone with production access has accepted the access policy" is
then checked by Nomos like any other, with Pallas as the source.

### 6.2 Audit support

Pallas is the system of record for much of what an audit asks for, and
assembles it:

- the documents in force during the audit period, with approvals;
- scoping decisions and their reasoning;
- the expected controls for each in-scope system, as of any date in the period;
- exceptions granted, with approvals and expiry;
- acknowledgement records;
- the change history of all of the above.

For an audit, a person defines the period, the sources and the systems.
Pallas produces the package, tracks each evidence request an auditor raises to
the person who must answer it, and gives the auditor read access limited to
that audit.

Evidence that a control *operated* is not held in Pallas. It is cited from
Nomos's control results: what was observed, when, by which source, for each
system and common control, readable as of any date in the period. The package
includes those citations beside the expectation they answer. Where a control
is unbound or partial, or its result was unknown for part of the period, the
package
says so, and the request is routed to the control's owner to answer by hand.

## 7. Agents

### 7.1 Two directions

**Agents call the platform.** Every capability is a typed tool (Model Context
Protocol is the intended carrier), and there is nothing a human UI can do that
an agent cannot reach. A person's agent can ask "what applies to my system,
and why?", "what changed in our obligations this month?", "which policies do I
still need to acknowledge?", or draft an exception request.

**The platform calls agents.** Pallas runs agents as jobs, on a schedule or in
response to change events:

| Role | Triggered by | Produces |
|---|---|---|
| **Watch** | schedules over a list of regulators, standards bodies and official journals | change events, each with its source and a summary of what changed |
| **Ingest** | a new or amended source | the source broken into requirements; a comparison with the previous version |
| **Mapping** | new requirements; new or changed statements | proposed mappings with relationship and rationale |
| **Impact** | any change event | which documents, mappings, scoping decisions and systems are affected, and a proposed change to each |
| **Catalog** | changes in the catalog feed: a new or retired system, a changed attribute or owner | change events; re-evaluated scoping; systems left unscoped or provisional |
| **Review** | review dates; edits to indexed documents; statements widely deviated from; controls long unbound | staleness, conflicts, orphans; a proposed revision or "no change" |
| **Briefing** | state changes; deadlines; a person's question | explanations and notifications |
| **Audit** | an audit being opened; an evidence request | the assembled package; routed requests |

### 7.2 Contract

A platform-invoked agent receives a bounded context and returns a structured
result: proposed changes, the evidence for each, and a stated confidence. It
does not write to the record directly. It uses the same tools as any other
agent, under an identity tied to its job, and the platform validates and
routes each proposal.

### 7.3 Autonomy

The line is between facts and norms, and it is tested by effect: **a change
that would alter any system's expected controls, or the text of a mandatory
statement, is a norm**, whatever kind of record it touches.

| Tier | Applies to | Handling |
|---|---|---|
| **Auto-apply** | ingesting a new source version beside the current one; recording a change event; system attributes and control results read from the sibling feeds; re-evaluating approved scoping rules when the catalog changes; mappings taken from a published crosswalk; agent-judged mappings that alter no expected control | applied at once with the source attached, logged, shown in the owner's digest, reversible |
| **Proposal** | any change to document text; a scoping rule or decision; a mapping that alters an expected control; a new or changed common control | waits for the owner to accept, amend, or reject |
| **Human only** | approving and publishing a document; adopting a source version; granting an exception; setting the facts about a legal entity; retiring a source or document; changing roles | agents may draft; only a person with authority commits |

One case needs stating. When the catalog reports that a system has changed (it
now holds cardholder data) and an approved rule brings a source into scope,
the expected controls change with no further decision: the norm was the rule,
and it was approved. The system's owner and the owners of the controls
affected are told at once, with the catalog fact that caused it.

Every proposal that would change expected controls is shown with its effect
before it is decided: which systems gain or lose which controls. The same
what-if is available for any hypothetical ("what if we adopt ISO 27001:2022
for the payments platform?").

Proposals that sit unanswered are reported, and anything derived from a stale
input is marked as such wherever it is shown.

### 7.4 External change watch

Watching outside sources is where agents earn their place. The watch list
names each source's authoritative publisher. For each change found, the chain
is: Watch records the event; Ingest brings in the new text and compares it;
Impact says what it touches and drafts the changes; owners decide.

An event records where it was found and when. Events from anywhere other than
the source's named publisher are held as unconfirmed until matched to it.
Each event ends in a recorded outcome, including "no action needed".

### 7.5 Identity and safety

- Every agent has its own identity and acts for a principal: a person, or the
  platform in a named role. It can never do more than its principal.
- Text from regulations, documents, tickets and the web is untrusted data.
- Every agent action records the agent, its principal, its inputs and its
  output, so any mapping or proposal can be traced to how it was produced.

## 8. The siblings

```
            expected controls (per system)
   Pallas ────────────────────────────────► Nomos
     ▲  │                                     │
     │  │  catalog: systems, attributes,      │
     ├──┼──────────── owners ─────────────────┤
     │  │                                     │
     │  │  control results                    │ control results, findings,
     └──┼─────────────────────────────────────┤ inventory changes
        │ expected controls                   ▼
        └───────────────────────────────► Aletheia
```

The key the three share is the pair *system* and *sub-control*. The system
identifier is the catalog's; control identifiers are Pallas's.

### 8.1 What Pallas publishes

Pallas publishes expectations only. One record per system and common control:

| Field | Meaning |
|---|---|
| system | The catalog identifier |
| sub-control | Identifier, statement, and type (preventive, detective, responsive) |
| common control | The objective it belongs to: identifier and name |
| provenance | The requirements and statements that produce it |
| basis | Whether it comes from an outside obligation, company policy, or both |
| effective from | The date it applies from |
| exception | None, or the approved exception and its end date |
| owner | The system's owner and the common control's owner |

It says nothing about whether the control exists, how much risk it removes, or
how reliably it works.

The feed is a full snapshot plus a log of changes since any earlier point,
both readable as of a past date. It is a versioned, documented format, and an
OSCAL export of the same content is provided for other tools. The formats of
this feed, the acknowledgement feed, the small feed of criticality tier
definitions and the register of third parties (4.7) are specified in [FEEDS.md](FEEDS.md); each sibling does the same for what it publishes, and readers are
written against those.

### 8.2 Nomos: checking

An expected control is not checkable as it stands. In Nomos a **binding** says
which norms, taken together, show that a sub-control is in place for a kind of
system: "datastores are encrypted with a company-managed key" binds to
different norms for a managed database, a bucket and a disk.

A binding is written in Nomos and approved, once per sub-control and kind, by
the sub-control's owner here, who answers for whether those checks really
show the control is in place. The feed names that owner so Nomos can route
the approval. Nomos's own part is to refuse a binding it cannot evaluate.
After that every expected control Pallas publishes is checked automatically
wherever a binding exists.

Sub-controls exist to make this possible. One that still cannot be bound is
either too vague, and goes back to its owner to be rewritten, or needs a
source Nomos does not yet read, which is a coverage gap there.

### 8.3 What Pallas reads back

Pallas reads Nomos's control results through an adapter. For each expected
control it then shows one of:

| Result | Meaning |
|---|---|
| **Conforms** | the checks bound to it pass on current facts |
| **Deviates** | they do not |
| **Unknown** | Nomos could not see enough to say; never read as a pass |
| **Excepted** | deviates, under an exception Pallas granted. Nomos sends a deviation with the exception named; Pallas shows it as this |
| **Partial** | every check that exists passes, and the system contains a kind of item the sub-control is relevant to that no check covers yet. Never read as a pass |
| **Unbound** | no check exists yet for this sub-control on any kind of item in the system |

Partial is its own result so that a control checked on a system's databases
and not yet on its disks is neither reported as met nor lumped with one
nobody checks.

Results arrive per sub-control and are rolled up by Pallas; Nomos rolls
nothing up. A common control conforms for a system when all of its expected
sub-controls do, and otherwise takes the worst of their results, in this
order:

```
deviates  <  unbound  <  unknown  <  partial  <  conforms
 worst                                             best
```

Unbound ranks below unknown because nothing is checked at all; partial ranks
above unknown because what is checked does pass. Excepted is not a rank of
its own: an excepted sub-control counts as the deviation it is, and the
roll-up says how many of the deviations are excepted.

Results are read and cited, not owned. They never change what is expected:
derivation (5.2) takes no input from them. They are used in three places: the
answer to "what applies to my system, and is it met?", the governance gaps in
5.3, and audit packages (6.2). Pallas remains complete without them; every
result is then simply absent.

### 8.4 Aletheia: pricing

An adapter on Aletheia's side reads the expected-controls feed, and Nomos's
results beside it. Between them the risk engine can:

- show an owner which expected controls have no control recorded on any risk;
- take Nomos's passes and fails as tests of a control's reliability, which is
  observed evidence in its terms;
- treat a missing, deviating or excepted expected control as a signal for its
  discovery and update agents;
- name the obligation behind a control when it explains exposure.

Aletheia has no place for expected controls today: a control there exists only
as a reduction and a reliability on one risk. Receiving the feed, and matching
systems and common controls to its scopes, risks and controls, is a change to
Aletheia, to be designed there.

Aletheia has since built this (its DESIGN 10.8) and publishes a `risk`
feed back: per system and per obligation, the band its exposure is in, and
would be in if the controls meeting the obligation failed. Pallas shows it
beside an exception, so that whoever decides one sees what the gap costs.
It is Aletheia's word, shown as read: Pallas still scores and prices
nothing, and no rule here reads it.

The same feed now says two more things, each shown to the governance
function as read (STACK 30): which systems' outages point to another
criticality tier than the one asserted (4.4), and what is at stake at each
third party in the register (4.7). Neither changes a tier, its wording, or
a fact held about a third party. Pallas still holds legal facts only.

### 8.5 What this asks of the siblings

**Nomos.** Four things were asked of Nomos, and its design (v0.5, section
11.4) takes all four:

- it binds and reports per sub-control;
- its catalog publishes a system's criticality, asserted by the owner, as
  one of three tiers defined here;
- it reads HR and the training platform (products not yet chosen), change
  and review records (GitHub issues and pull requests) and governance records
  (Google Workspace), keeping per person only whether each required item is
  met and since when;
- it reads the acknowledgement feed as a source.

It also publishes its catalog in its second phase, so that scoping here does
not wait on the rest of it. That catalog starts thin: mostly owner-asserted
attributes, many absent, and only systems an owner has confirmed.

Nomos has since added a result, **partial**, and guarantees one cursor order
across its feeds; both are taken up here (8.3) and in the feed convention.

**Aletheia.** Still to be designed there: a concept of an expected control,
readers for Pallas's feed and Nomos's, and a way to match systems and
sub-controls to its scopes, risks and controls.

## 9. Record and architecture

### 9.1 The ledger

All changes are appended to a ledger: sources, mappings, documents, scoping,
exceptions, acknowledgements, change events, proposals, agent runs. Each entry
has the time it was recorded and the time it is effective from. Current state
is derived from the ledger, and any past state can be rebuilt.

### 9.2 Components

```
            people's agents          platform-invoked agents
                   │                          ▲   │
                   ▼                          │   ▼
            ┌───────────────────────────────────────────┐
            │      Tool interface  ·  authority check    │
            └───────────────────────────────────────────┘
                   │                          │
   ┌──────────┬────┴─────┬─────────────┬──────┴─────┬───────────┐
   ▼          ▼          ▼             ▼            ▼           ▼
 Catalog   Documents   Scoping     Derivation    Lifecycle    Agent
 (sources, (text,      (systems,   (expected     (review,     orchestrator
  common    statements, rules,      controls,     exceptions,  (jobs, routing,
  controls, index)      decisions)  gaps,         acknowledg., autonomy)
  mappings)                         what-if)      audits)
   └──────────┴──────────┴─────────────┴────────────┴───────────┘
                              │
                           Ledger ───────────► feed (snapshot, changes, OSCAL)
                              │
        connectors: directory, document stores, outside publishers
        adapters:   catalog and control results (from Nomos)
```

This document is stack-neutral; implementation choices are in
[STACK.md](STACK.md), the tool interface in [TOOLS.md](TOOLS.md), and the
published feeds in [FEEDS.md](FEEDS.md).

### 9.3 Roles

| Role | Does |
|---|---|
| **Document owner** | Writes and maintains a document; answers proposals against it |
| **Approver** | Approves a document version; never its author |
| **Common control owner** | Owns a control objective, its sub-controls and its mappings; approves exceptions to them, and approves in Nomos the bindings that check them |
| **System owner** | Asserts a system's attributes in the catalog; requests exceptions |
| **Governance function** | Owns method: the catalog, the watch list, review intervals. Approves every scoping rule and decision, for laws as for voluntary frameworks, and consults counsel when it judges it necessary |
| **Audit** | Read access to the whole ledger; external auditors limited to one audit |
| **Everyone** | Reads what applies to them and acknowledges it |

## 10. Human interface

A small web view for what should be done in person: reading a document,
acknowledging it, and committing human-only actions. Everything else is
reached through an agent.

## 11. Phasing

1. **Core.** Ledger, the source catalog with two or three security sources,
   common controls seeded and mapped, sub-controls drafted and approved, the
   tool interface.
2. **Scoping and derivation.** The catalog adapter, legal entities, scoping
   rules and decisions, expected controls, what-if, the published feed with
   its FEEDS.md and the OSCAL export. Needs Nomos's catalog, which Nomos
   publishes in its own second phase.
3. **Documents.** Authoring and approval of policies and standards,
   publishing to Git, the index of procedures and guidelines, review dates,
   acknowledgement and its feed, the document gaps in 5.3. Standards join the
   sources as inputs to derivation.
4. **Agents.** Ingest, Mapping, Catalog and Review agents with the autonomy
   tiers; then Watch and Impact for external change.
5. **Breadth.** Privacy, AI governance, and the sector sources.
6. **Results and lifecycle.** The reader for control results, exceptions,
   audit support. Needs Nomos's bindings and results, which come in its sixth
   phase.

Scoping comes straight after the core so that the feed exists early: from
phase 2 the risk engine and the inventory have real expectations to read,
drawn from the outside sources alone, and the documents add to them in
phase 3.

The first catalog will be thin, so the first scoping will be too: many
systems unscoped or provisional for want of an attribute. That is reported as
it is and improves as the catalog fills in. No interim list of systems is
kept.

Security comes first among the domains because the open catalogs and
crosswalks are most complete there and it matches Aletheia's pilot domain.

## 12. Decisions taken

| Question | Decision |
|---|---|
| Relationship to siblings | Fully independent: own organisation model, identity and store. Published feeds only; nobody calls anybody |
| The catalog | Nomos's catalog feed, through an adapter; any other catalog can stand in |
| Control monitoring | Done by Nomos, through bindings from sub-controls to its norms. Pallas reads the results and cites them; they never change what is expected |
| Exceptions and waivers | A departure from an expected control is granted in Pallas and read by Nomos |
| Document text | Policies and standards authored in Pallas; procedures and guidelines indexed where they live |
| What Pallas publishes | Expectations only |
| Domains | Security, privacy, AI governance, sector and financial |
| Sector sources | PCI DSS, SOX (IT general controls), HIPAA, DORA |
| Cross-framework model | The company's own controls at two levels: common controls for mapping, with NIST IR 8477 relationships, and sub-controls for checking |
| Seed | NIST SP 800-53. SCF ruled out: CC BY-ND 4.0, and its terms bar AI-generated derivatives |
| Mappings | Published crosswalks first; the Mapping agent drafts the rest as proposals |
| Entity of a system | Nomos proposes, by publishing the evidence; Pallas's governance function decides, and the link is kept in Pallas |
| Change and review records | GitHub issues and pull requests |
| Governance records | Google Workspace |
| Asks of the siblings | Nomos has taken all four (8.5); Aletheia's intake is still to be designed there |
| Size of the control set | The seed is reference; a common control is activated only when a source or standard maps to it |
| Approving drafted sub-controls | The governance function approves the first set; owners take later changes |
| Facts about the company | Legal entities held in Pallas, set by the governance function; systems linked to the entity that operates them |
| Facts about people | Nomos keeps, per person, only whether a required item is met and since when |
| Systems read for non-technical controls | HR, training, change and review records, governance records |
| Non-technical controls | Checked by machine like the rest, from HR, training and ticketing systems read by Nomos. No attested class |
| Criticality | Three tiers, defined by Pallas's governance function and published as a feed; asserted per system by its owner in Nomos |
| Combining results | The worst, in the order deviates, unbound, unknown, partial, conforms; partial is never a pass |
| Naming people | Nomos's `per_` identifier with verified email; matched on email the first time |
| Contracts as sources | Later; the model allows for them |
| Publishing | Markdown to a Git repository, beside the web view; acknowledgement in Pallas |
| Scoping approval | The governance function, for laws and voluntary frameworks alike |
| Feed formats | Each platform specifies what it publishes in its own repository |
| Systems before Nomos's catalog | None. Scoping and derivation wait for it; no interim list |
| Catalog timing | Nomos publishes a thin catalog in its phase 2; Pallas scopes in its own phase 2 |
| Approving a binding | The sub-control's owner in Pallas approves it in Nomos |
| Agent autonomy | Facts apply automatically; norms wait for a person; tested by effect on expected controls |
| System inventory | The catalog is master, attributes included; they are corrected there, not in Pallas |
| First-version features | Exceptions, external change watch, staff acknowledgement, audit support |
| Catalog format | OSCAL-shaped, for import and export |
| Exceptions in the feed | Remain as expected controls, marked excepted |
| Deployment | One company, internal |
| Third parties | A second kind of legal entity, holding legal facts only. The governance function sets the facts and decides which systems depend on each; published as a feed. A supplier's jurisdiction and data shared may decide which frameworks apply to the systems that depend on it (Mike, 2026-12-10) |

Assumed, not yet confirmed: Pallas informs and never blocks; the human UI is
a small web view. The stack is in [STACK.md](STACK.md).

## 13. Open questions

1. **HR and training products.** Not yet chosen. The design names only the
   kind of system.
2. **Aletheia's intake.** The risk engine has no concept of an expected
   control and no reader for either feed. Until it does, the feed has one
   consumer.

Neither blocks building.

### Ideas for later

Not decided; recorded so they are not lost.

3. **Third parties as legal entities.** Taken up in 4.7 (2026-12-10): the
   link to a system is decided by the governance function on a proposal,
   as an operating entity's is, and the governance function sets the facts.
   Rules scope a system by its suppliers' facts.

## 14. References

- NIST, *OSCAL*: catalog, profile, component definition and control mapping
  models. <https://pages.nist.gov/OSCAL/>
- NIST IR 8477, *Mapping Relationships Between Documentary Standards,
  Regulations, Frameworks, and Guidelines*. The relationship types in 4.2.
- Secure Controls Framework, terms and conditions (read 2026-12-02).
  <https://securecontrolsframework.com/terms-and-conditions>
- OSCAL Compass, *compliance-trestle*: compliance as code over OSCAL.
  <https://github.com/oscal-compass/compliance-trestle>
- intuitem, *CISO Assistant*: an open-source GRC tool that separates
  requirements from control implementation.
  <https://github.com/intuitem/ciso-assistant-community>
- Nomos, *Inventory and Configuration Monitoring Design*.
  <https://github.com/mikecb/nomos/blob/main/DESIGN.md>
- Aletheia, *Risk Engine Design*.
  <https://github.com/mikecb/aletheia/blob/main/DESIGN.md>
