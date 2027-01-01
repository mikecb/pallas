# Agent convention for Pallas, Nomos, Aletheia, Helios and Horae

Status: draft v0.1 · 2027-01-01 · beside [FEED-CONVENTION.md](FEED-CONVENTION.md)

Each of the five services runs agents of its own, and each wrote down how in
its own design. The rules turned out the same, and the code did not: four
runners, four job records, and no way for anything to read what the agents
of all five have done. This note states the rules once, and fixes the three
things a reader outside a service needs: what a run records, the feed that
publishes it, and what a job is told of earlier decisions.

It is complete without the rest of this repository. Every service is
complete without the others: nothing here needs a sibling to be running.

## 1. What every service already does

These are restated, not changed. Each design has its own section on them
(Pallas 7, Nomos 10, Aletheia 8, Helios 12, Horae 7.2).

1. **A role is fixed before a run reads anything.** A role is a name, the
   words the model is given, and a list of tools. All three are in the
   service's repository. Nothing a run reads can add a tool.
2. **One job, one identity.** A run does one bounded job under an identity
   of its own, and can do no more than its principal.
3. **Limits are the service's.** Which tools a role may call, what a job may
   touch, and which tier a change falls in are decided by the service on
   every call, outside the model.
4. **Three tiers, judged by effect.** A change is applied at once, or waits
   for its owner as a proposal, or is a person's alone and an agent may only
   draft it. Each design says where its lines fall.
5. **Text from outside is data.** Text written by the estate, the web, a
   document, or another agent reaches a model only inside a tool result, in
   a field whose name begins `untrusted_`. It is never part of an
   instruction.
6. **The service tries the work.** Where a proposal can be tested (a
   what-if, a replay, a trial, a hypothesis test), the service runs the test
   and reports it. An agent's account of its own work is not evidence.
7. **No agent changes what judges it.** Not its words, its tools, its tier,
   its evaluation scenarios, or the bar it is held to.

## 2. What a run records

A service keeps, for every job it hands to a model:

| Field | Meaning |
|---|---|
| `role` | The role's name |
| `state` | `queued`, `running`, `completed` or `failed` |
| `backend` | What drove the model: the service's own name for it |
| `model` | The model that answered, as the provider names it |
| `prompt` | `sha256:` and the digest of the role's words and tool names as the run was given them. Two runs with the same digest were told the same |
| `queued_at`, `started_at`, `ended_at` | RFC 3339, UTC |
| `usage` | `requests`, `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` |
| `cost_usd` | What the run cost at list price, where the backend reports it |

And for every change a job made or proposed:

| Field | Meaning |
|---|---|
| `role`, `job` | Who made it |
| `change` | The kind of change, by the service's own name for it |
| `tier` | `auto` (applied at once), `proposal` or `draft` |
| `state` | `applied`; or `open`, `accepted`, `amended`, `rejected`, `withdrawn`, `expired` |
| `opened_at`, `decided_at` | RFC 3339, UTC |
| `decided_by` | `person`, `service` (a rule or a trial of the service's own decided), or `agent` |
| `undone` | Whether a change that was applied has since been reversed |

A value the service does not hold is `null`, never left out and never
guessed (as in the feed convention's rule 6). A backend that reports no
token counts leaves `usage` null, and one that reports some of the five
leaves the others null inside it; a service that cannot tell whether a
change was undone leaves `undone` null.

## 3. The `agent-work` feed

Each service publishes what section 2 lists as one feed, `agent-work`, in
the shape of the feed convention: a snapshot and changes by cursor under
`/feeds/v1/agent-work`, the common line, and a trailer. A reader is granted
it as any other feed.

A record is a job or a change:

```json
{"kind": "job", "id": "job_01JH3", "role": "mapping", "state": "completed",
 "backend": "claude-api", "model": "claude-opus-5-5",
 "prompt": "sha256:9f2c…", "queued_at": "2027-01-01T09:00:00Z",
 "started_at": "2027-01-01T09:00:04Z", "ended_at": "2027-01-01T09:02:41Z",
 "usage": {"requests": 7, "input_tokens": 48211, "output_tokens": 3120,
           "cache_read_input_tokens": 39000, "cache_creation_input_tokens": 6000},
 "cost_usd": null}
```

```json
{"kind": "change", "id": "prop_01JH4", "role": "mapping", "job": "job_01JH3",
 "change": "set_mapping", "tier": "proposal", "state": "rejected",
 "opened_at": "2027-01-01T09:02:30Z", "decided_at": "2027-01-02T14:10:00Z",
 "decided_by": "person", "undone": null}
```

The key is `{"kind": …, "id": …}`.

**No free text.** Every string in a record is an identifier, a word from a
fixed list, a time or a digest. A reason, a rationale, a summary or a name
is not published here, whoever wrote it. So a reader that is itself an
agent can be given this feed whole: nothing in it was written by the estate
or by another model. A service may add fields that keep to this rule.

**Nothing about a person.** `decided_by` says what kind of decider it was,
not who.

The feed covers the service's own roles. Work a person's own agent did
under that person's identity is the person's, and is in the ledger under
their name.

## 4. Earlier decisions in the job

What became of a role's earlier work is the best signal a service has about
it, and the next job should see it. Whatever a role reads first (`get_job`,
or the task a run is started with) carries `earlier_decisions`: the most
recent decided changes of that role, newest first, a handful at most.

```json
{"earlier_decisions": [
  {"id": "prop_01JH4", "change": "set_mapping", "state": "rejected",
   "decided_at": "2027-01-02T14:10:00Z", "decided_by": "person",
   "what": {"requirement_id": "req_12", "common_control_id": "cc_7"},
   "untrusted_reason": "Key rotation is CC-KEY-02, not the access control."}
]}
```

- `what` holds the identifiers and fixed words of the change, enough to see
  what was proposed. Long text is left out of it.
- The decider's reason is text a person typed, so it is `untrusted_reason`:
  evidence about how that change was judged, never an instruction. A role's
  words tell it so.
- A service with nothing decided for a role gives an empty list.
- A role is told to weigh these as it weighs any evidence. A rejection is a
  reason to look again at a like case, not a rule.

## 5. Not yet built, and reserved

- **Verdicts on a sibling's product.** A role that consumes what another
  service's role produced (an expected control bound or found unbindable, a
  finding weighed, a referral answered) will record a verdict in its own
  `agent-work` feed as `{"kind": "verdict", "on": {"publisher", "feed",
  "key"}, "verdict": "used" | "unusable" | "missing", "role", "job"}`, and
  the producer will read it among its earlier decisions, marked as another
  model's judgement and weighed below a person's.
- **An operator role** in each service, which reads its own record and any
  sibling's `agent-work` feed it is granted.
- **Lessons** a role is given beside its fixed words, each proposed,
  tested by the service and adopted by the role's owner.

Readers ignore a `kind` they do not know.

## 6. Keeping to it

`conformance/agentcheck.py`, beside this note, checks a service's
`agent-work` feed (the carrier through `feedcheck.py`, then every record
against sections 2 and 3) and a job's `earlier_decisions` against section
4. It needs only Python's standard library. Each repository keeps a copy
and runs it in its own tests; the kit states the version of this note it
checks.

## 7. Where each service stands

| Service | Run record | `agent-work` feed | Earlier decisions |
|---|---|---|---|
| Pallas | built (STACK 31) | built | built, in `get_job` |
| Nomos | built (STACK 118) | built | built, in `get_job` |
| Aletheia | built (STACK 7) | built, once a client is granted it | built, in `get_job` |
| Helios | built (DESIGN 12.7); it already kept runs whole, with tokens | built | built, in the task each run is given |
| Horae | built for its built-in model, which has no tools: each call is a job, as the role `placing`, `causes` or `suggestion` | built, per site | built, in each prompt |
