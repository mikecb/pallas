# Feed conformance kit

`feedcheck.py` checks a publisher or a reader against
[FEED-CONVENTION.md](../FEED-CONVENTION.md). It needs only Python's standard
library and imports nothing from Pallas, so each of the four repositories
keeps a copy (in its tests) and runs it in its own CI. When the convention
changes, change the kit with it and copy it again; `feedcheck.CONVENTION`
names the version a copy checks.

- `check_publisher(get, feed)` returns what is wrong with one feed: line and
  trailer shape, paging and `more`, repeatability, a snapshot rebuilt from
  the changes, `as_of`, and the errors (400 for an unknown parameter or a
  bad cursor, 401 without a token).
- `FakePublisher` serves a small recorded history a page at a time, for a
  reader's tests; `problems_with_reader()` says whether the reader took the
  snapshot, followed the changes from its cursor, kept asking while `more`
  was true, and sent only the convention's parameters.

Pallas runs it in `tests/test_feed_conformance.py`.

# Agent conformance kit

`agentcheck.py` checks a service against
[AGENTS-CONVENTION.md](../AGENTS-CONVENTION.md). It is copied with
`feedcheck.py`, which it uses for the carrier, and needs nothing else.

- `check_feed(get)` returns what is wrong with a service's `agent-work`
  feed: everything `feedcheck.check_publisher` finds, then each record's
  fields, its fixed words, and any free text.
- `check_record(record)` checks one record.
- `check_earlier_decisions(view)` checks what a role is told of earlier
  decisions: a list, newest first, ten at most, with text only under
  `untrusted_` names.

Pallas runs it in `tests/test_agent_work.py`.

# Case drafting kit

`casedraft.py` drafts an evaluation case from a change a person rejected or
amended (AGENTS-CONVENTION 8, rule 5). It needs only the standard library. A
service that drafts at run time copies it into its package, since a test
folder is not installed; Pallas keeps that copy at `pallas/evals/casedraft.py`
and a test holds the two the same.

- `undrawn(decisions, cases)` is the rejected and amended changes no case or
  draft was drawn from yet.
- `draft(ask, role, decision, job, examples, fits)` makes one draft. `ask` is
  one call to a model with no tools; `claude_code_ask` and `claude_api_ask`
  are two. The kit leaves held-out cases out of the examples, shows the
  decision as data, and sets the draft's header itself.
- `confirm(text, held_out)` is the only thing that writes `confirmed_by`.
- `score(case, answer)` and `run_case(case, ask)` judge the drafter on its
  own cases, in `casewriter/`.

A person starts every call that reaches a model. Pallas runs the kit in
`tests/test_case_drafts.py`, with a scripted `ask`.
