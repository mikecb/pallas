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
