# Feed convention for Pallas, Nomos, Aletheia and Horae

Status: draft v0.3 · 2026-12-11 · from [STACK.md](STACK.md) section 7

v0.3 fixes what v0.2 left to each publisher: the path, the line, the query
parameters, paging of changes, and errors (sections "The carrier" to
"Errors"). v0.2 fixed only the rules, and two line formats grew from it.

This note is written to be handed to whoever works on the Nomos and Aletheia
designs. It is complete without the rest of this repository.

## What is being asked

The three systems integrate only through published feeds: nobody calls
anybody, and a reader pulls on its own schedule. Each publisher specifies its
feeds in a FEEDS.md in its own repository. So far the designs say nothing
about how a feed is carried, which would leave every reader to cope with a
different transport.

The ask: **all three publish feeds in the same shape**, described below, so
one reader pattern serves every feed. What the records contain stays each
publisher's to define.

## The shape

Every feed is two read-only HTTP endpoints that return JSON Lines (one JSON
object per line).

| Endpoint | Returns |
|---|---|
| **Snapshot** | every current record; or, given a date, the records as of that date |
| **Changes** | the changes after a given cursor, in order, a page at a time |

Rules:

1. **Cursor.** A cursor is an opaque, ordered position in the publisher's
   record (in Pallas, the ledger sequence number). A reader keeps the last
   cursor it processed and asks for what came after.
2. **Repeatable.** Asking again from an old cursor returns the same lines.
3. **No gap.** A snapshot states the cursor it is consistent with, so a
   reader can take a snapshot and then follow changes from that cursor.
4. **As of a date.** A snapshot can be asked for as of any past date.
5. **Schema version.** Every line carries one. Fields are added, never
   repurposed or removed within a version.
6. **Absent is said.** A value the publisher does not have is published as
   absent, not left out and not defaulted.
7. **Retired, not deleted.** A record that ends stays readable, marked as
   ended, so a reader that was offline still learns of it.
8. **Authentication.** A reader is a service identity from the company's
   identity provider, granted one feed at a time.
9. **No writes.** A feed endpoint accepts nothing. Anything one system needs
   another to change is asked of a person, in that system.
10. **One order across feeds, if the publisher says so.** By default a
    cursor belongs to the feed it came from. A publisher may guarantee more:
    that every line in every one of its feeds takes its cursor from a single
    sequence. Its FEEDS.md must say whether it does. Where it does, a reader
    may compare cursors from two of that publisher's feeds to tell which
    change came first, may give a cursor from one feed to another feed's
    changes endpoint, and may line up snapshots of two feeds at the cursor
    either states. The FEEDS.md must also say how two cursors are compared,
    since a cursor is otherwise opaque. The guarantee is a commitment about
    how the publisher is built and is not withdrawn within a schema version.
    Nothing orders one publisher's cursors against another's.

## The carrier

```
GET /feeds/v1/{feed}/snapshot[?as_of=DATE]
GET /feeds/v1/{feed}/changes?after=CURSOR[&limit=N]
```

Responses are `application/x-ndjson`, UTF-8, one JSON object per line, and
may be compressed with gzip. `v1` is the version of this carrier, not of any
feed's records.

**Parameters.** Every publisher takes these, and a reader written to this
convention sends no others:

| Parameter | Endpoint | Meaning |
|---|---|---|
| `as_of` | snapshot | A date (`YYYY-MM-DD`) or an RFC 3339 time. The records as of then (rule 4). Default: now |
| `after` | changes | Required. A cursor this feed gave, or `0` for everything |
| `limit` | changes | The most change lines wanted. Default and largest: 10,000 |

A publisher may take further parameters that its FEEDS.md documents (Pallas
takes `known_at`). It refuses one it does not know with 400, so a typing
mistake is not silently ignored.

## The line

Every record or change line, in a snapshot or in changes:

```json
{"feed": "catalog", "v": 1, "cursor": "48211", "op": "upsert",
 "recorded_at": "2026-12-02T09:14:07Z", "effective_at": "2026-12-02T09:14:07Z",
 "key": {"system": "sys_01JE6Z3K8Q"}, "record": { }}
```

| Field | Meaning |
|---|---|
| `feed` | The feed's name |
| `v` | The schema version of `record` (rule 5). On every line |
| `cursor` | The position of this change in the publisher's record (rule 1). A string |
| `op` | `upsert`: this record replaces any earlier one with the same key. `retire`: the thing has ended (rule 7); `record` is its last record, marked as ended where the feed has a field for it |
| `recorded_at` | When the publisher held this as current. RFC 3339, UTC |
| `effective_at` | When it became true, where that differs; otherwise the same as `recorded_at`; `null` if not known |
| `key` | An object that identifies the record within the feed. Its fields are named in the publisher's FEEDS.md |
| `record` | The feed's own fields, defined by the publisher |

A publisher may add fields to the line (Pallas adds `cause`); a reader
ignores fields it does not know. In a snapshot, each line's `cursor` is the
change that last wrote that record.

**The trailer.** Every response, snapshot or changes, ends with one trailer
line:

```json
{"feed": "catalog", "v": 1, "trailer": true, "cursor": "48211", "count": 1873, "more": false}
```

- `count` is the number of record or change lines before it.
- In a snapshot, `cursor` is the position the snapshot is consistent with
  (rule 3), and `more` is always `false`: a snapshot is never paged.
- In changes, `cursor` is the last position the response covers: the last
  line's cursor, or a later position where nothing in between belongs to
  this feed, or `after` itself when there was nothing. `more: true` means
  there are further changes: ask again with `after` set to this cursor.
  `more` is never true on a page with no lines.
- A response without its trailer was cut short and must be discarded.

**Paging.** A changes response holds at most `limit` lines, except that a
publisher may run past `limit` to avoid splitting the lines of one cursor
across two responses. Every line of a cursor is in the same response, so a
reader may store the trailer's cursor after applying each page and lose
nothing if it stops between pages.

## Errors

| Status | When |
|---|---|
| 400 | A parameter is malformed or unknown, or `after` is not a cursor this feed gave |
| 401 | No token, or one that cannot be verified |
| 403 | The reader is not granted this feed |
| 404 | No such feed |

A body, where there is one, is a line of plain text naming the parameter.

## What each side does

A **publisher** documents, in its FEEDS.md, each feed's record format and
its two endpoints.

A **reader** is an adapter that pulls by cursor, stores what it read as a
cache of someone else's record (never edited; dropped and re-read if in
doubt), and raises its own internal event for each difference. With no
cursor it reads the snapshot and keeps the trailer's cursor. After that it
asks for changes after its cursor, applies the page, stores the trailer's
cursor, and asks again while `more` is true. It ignores lines it does not
recognise as a record, change or trailer, and fields it does not know.

## Keeping to it

A conformance kit, `conformance/feedcheck.py` beside this note, checks a
publisher's endpoints against these rules and a reader against recorded
lines. It depends on nothing but Python's standard library. Each repository
keeps a copy, runs it in its own CI, and updates the copy when this note
changes; the kit states the version of this note it checks.

The kit checks each side alone. `platform/run.sh` checks them together: it runs
the four services side by side, each signing in to the others through a
throwaway identity provider, puts every live feed through the kit as its
granted readers see it, and runs every reader against the real publisher. CI
runs it here on every pull request and daily (`platform/README.md`).

## The feeds this covers

| Feed | Publisher | Readers |
|---|---|---|
| Expected controls (per system and sub-control) | Pallas | Nomos, Aletheia |
| Acknowledgements | Pallas | Nomos |
| Criticality tiers | Pallas | Nomos, Aletheia |
| Third parties (the register of suppliers) | Pallas | Nomos, Aletheia |
| Catalog (systems, owners, attributes) | Nomos | Pallas |
| Control results (per system and sub-control) | Nomos | Pallas, Aletheia |
| Findings; inventory changes | Nomos | Aletheia |
| Risk (per system, per obligation and per third party: what is at stake, as bands) | Aletheia | Pallas, Nomos |
| Readings (counts about its posture) | Nomos | Aletheia |
| Agent work (what a service's own agents did and what became of it; [AGENTS-CONVENTION.md](AGENTS-CONVENTION.md)) | Pallas so far; each service in time | Whoever is granted it |
| Structure (relationships between items: what rests on what) | Nomos | Horae |
| Readings; anomalies | Horae | Aletheia; Nomos (anomalies) |

A readings feed, whoever publishes it, has one record per indicator: its
identifier (`<publisher>:<where>:<measure>`), name, value, unit, the time it
describes (`at`), an optional period (`ref`), and `counts`, what records it
counts. It says nothing about risk; the reader decides what a reading
measures (Aletheia DESIGN 10.7 and 10.9).

The structure feed is proposed (Nomos FEEDS 6b) and not yet served. It
carries what the estate is and no judgement about it, and no fact about a
person: one record per relationship between two items, with which end
rests on the other. A reader groups what it watches by it and decides
nothing from it alone.

Shared keys: the system identifier is Nomos's; control identifiers are
Pallas's. A person is named by Nomos's `per_` identifier with their verified
email beside it; a publisher that does not hold the `per_` identifier gives
the email alone, and the reader matches on it.

## Moving to v0.3

Nomos and Horae already serve this line, and add the trailer and `more` to
changes. Pallas served a different line under `/feeds/{feed}` (a header
line, `type`, `schema`, ops `opened`, `changed`, `closed`, and an end line).
It now serves the common line under `/feeds/v1/{feed}` as its schema 2, and
keeps the old path at schema 1 for six months.

## What changes in each design

- **Nomos.** Its design already says every feed is a snapshot plus a change
  log readable as of a past date. This adds the carrier (HTTP, JSON Lines),
  the cursor rules, and the schema version. Its catalog feed, in its second
  phase, would be the first feed built to this shape. Nomos guarantees one
  order across its feeds under rule 10, and so does Pallas.
- **Aletheia.** It publishes nothing yet and reads nothing yet. This fixes
  the shape of the readers it will need for Pallas's expected controls and
  Nomos's control results and findings.

Exports for tools outside the family (OSCAL, OCSF) are separate
representations and are not covered by this.
