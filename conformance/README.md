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
