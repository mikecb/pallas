# Feed convention for Pallas, Nomos and Aletheia

Status: draft v0.2 · 2026-12-02 · from [STACK.md](STACK.md) section 7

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
| **Changes** | every change after a given cursor, in order |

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

## What each side does

A **publisher** documents, in its FEEDS.md, each feed's record format and
its two endpoints.

A **reader** is an adapter that pulls by cursor, stores what it read as a
cache of someone else's record (never edited; dropped and re-read if in
doubt), and raises its own internal event for each difference.

## The feeds this covers

| Feed | Publisher | Readers |
|---|---|---|
| Expected controls (per system and sub-control) | Pallas | Nomos, Aletheia |
| Acknowledgements | Pallas | Nomos |
| Third parties (the register of suppliers) | Pallas | Nomos, Aletheia |
| Catalog (systems, owners, attributes) | Nomos | Pallas |
| Control results (per system and sub-control) | Nomos | Pallas, Aletheia |
| Findings; inventory changes | Nomos | Aletheia |

Shared keys: the system identifier is Nomos's; control identifiers are
Pallas's. A person is named by Nomos's `per_` identifier with their verified
email beside it; a publisher that does not hold the `per_` identifier gives
the email alone, and the reader matches on it.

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
