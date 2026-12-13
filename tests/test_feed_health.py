"""How fresh what Pallas reads from Nomos is (STACK 4.3; TOOLS 1)."""

from datetime import timedelta

from pallas.catalogfeed import FileFeed, pull, pull_results
from pallas.jobs import PLATFORM
from tests.test_exceptions import held  # noqa: F401  (a fixture)
from tests.test_expected import estate  # noqa: F401  (a fixture)
from tests.test_results import line, trailer, write
from tests.test_scoping import catalog  # noqa: F401  (a fixture)


def feeds(service):
    return {f["feed"]: f for f in service.list_feeds()["feeds"]}


def read_catalog(service, tmp_path):
    """Read the catalog again, finding nothing new. The test clock moves a
    minute at each reading, so setting up the estate takes hours."""
    pull(
        service, PLATFORM, FileFeed(tmp_path / "snapshot.jsonl", write(tmp_path / "none.jsonl", []))
    )


def test_each_feed_read_is_listed_with_when_and_whether_stale(held, tmp_path):  # noqa: F811
    # The catalog was read when the estate was set up; no result yet.
    assert feeds(held)["catalog"]["feed_read_at"] is not None
    read_catalog(held, tmp_path)
    listed = feeds(held)
    assert set(listed) == {"catalog", "control-results", "inventory-changes", "risk"}
    assert listed["catalog"]["stale"] is False and listed["catalog"]["cursor"] == "12"
    assert listed["control-results"] == {
        "publisher": "nomos",
        "feed": "control-results",
        "takes": "a result for each expected control",
        "cursor": None,
        "feed_read_at": None,
        "stale": True,
    }
    snap = write(tmp_path / "snap.jsonl", [line(10, held.any_sub, "conforms"), trailer(10, 1)])
    pull_results(held, PLATFORM, FileFeed(snap))
    assert feeds(held)["control-results"]["stale"] is False


def test_a_catalog_not_read_for_long_is_shown_stale_beside_what_was_scoped_from_it(
    held,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    read_catalog(held, tmp_path)
    assert held.get_system("sys_pay")["catalog"]["stale"] is False
    assert held.list_expected_controls("sys_pay")["catalog"]["stale"] is False

    held.store.clock.now += timedelta(hours=3)
    system = held.get_system("sys_pay")
    assert system["catalog"]["stale"] is True
    assert system["catalog"]["feed_read_at"] is not None
    assert held.list_expected_controls("sys_pay")["catalog"]["stale"] is True
    # Nothing is changed by staleness: the system is still there, as read.
    assert system["status"] != "retired" and system["attributes"]

    # A longer allowance, for a deployment that reads less often.
    monkeypatch.setenv("PALLAS_FEED_STALE_HOURS", "26")
    assert held.get_system("sys_pay")["catalog"]["stale"] is False
    assert held.list_feeds()["stale_after_hours"] == 26
    monkeypatch.delenv("PALLAS_FEED_STALE_HOURS")

    # A read that brings nothing new still makes it fresh.
    read_catalog(held, tmp_path)
    assert held.get_system("sys_pay")["catalog"]["stale"] is False
