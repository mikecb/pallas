"""How fresh what Pallas reads from its siblings is (STACK 4.3).

Every read of a sibling's feed (Nomos's or Aletheia's), whether or not it said anything new, notes
the time in `feed_read`, outside the ledger. A feed not read for longer than
`PALLAS_FEED_STALE_HOURS` (two by default: the worker reads each every
fifteen minutes) is stale: the publisher down, a grant removed, or the
identity provider not reached. What came from a stale feed is shown as
`stale` beside it, however recent it was when read. Nothing is changed by
staleness: it is shown, so that nobody rests a judgement on it unawares."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

from .connectsvc import CHANGES_FEED
from .mixin import Mixin
from .resultsvc import RESULTS_FEED
from .risksvc import RISK_FEED
from .scopingsvc import CATALOG_FEED

# Each feed Pallas reads, by the name its reads are kept under: who
# publishes it, which feed it is, and what Pallas takes from it.
READS = {
    CATALOG_FEED: ("nomos", "catalog", "the systems and their attributes, which scoping reads"),
    RESULTS_FEED: ("nomos", "control-results", "a result for each expected control"),
    CHANGES_FEED: (
        "nomos",
        "inventory-changes",
        "connections outside the company that no recorded supplier accounts for",
    ),
    RISK_FEED: (
        "aletheia",
        "risk",
        "what is at stake on a system, an obligation and a third party, and the systems "
        "whose outages point to another tier",
    ),
}
STALE_AFTER = timedelta(hours=2)


def stale_after() -> timedelta:
    hours = os.environ.get("PALLAS_FEED_STALE_HOURS", "").strip()
    try:
        return timedelta(hours=float(hours)) if hours else STALE_AFTER
    except ValueError:
        return STALE_AFTER


class FeedsMixin(Mixin):
    def _feed_health(self, name: str) -> dict[str, Any]:
        """When a sibling feed was last read, and whether that is too long ago.
        A feed never read is stale."""
        read_at = self.store.feed_read_at(name)
        return {
            "feed_read_at": read_at and read_at.isoformat(),
            "stale": read_at is None or self.store.clock() - read_at > stale_after(),
        }

    def catalog_freshness(self) -> dict[str, Any]:
        """Beside anything scoped from the catalog: how fresh the catalog is."""
        return {"catalog": self._feed_health(CATALOG_FEED)}

    def list_feeds(self) -> dict[str, Any]:
        """Each sibling feed Pallas reads: who publishes it, what is taken
        from it, when it was last read and the cursor then, and whether it is
        stale."""
        reads = self.store.feed_reads()
        feeds = []
        for name in sorted(set(READS) | set(reads)):
            publisher, feed, takes = READS.get(name, (name.split(":", 1)[0], name, None))
            read_at, cursor = reads.get(name, (None, None))
            feeds.append(
                {
                    "publisher": publisher,
                    "feed": feed,
                    "takes": takes,
                    "cursor": cursor,
                    **self._feed_health(name),
                }
            )
        return {"stale_after_hours": stale_after().total_seconds() / 3600, "feeds": feeds}
