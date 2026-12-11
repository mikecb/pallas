"""Pallas's feeds against the family's conformance kit (FEED-CONVENTION
v0.3, conformance/feedcheck.py)."""

import pytest

from conformance import feedcheck
from tests.conftest import person
from tests.test_controls import A, adopt
from tests.test_expected import estate  # noqa: F401  (a fixture)
from tests.test_scoping import attr, catalog, line  # noqa: F401

FEEDS = ("expected-controls", "criticality-tiers", "third-parties")


@pytest.fixture
def served(estate):  # noqa: F811
    from tests.test_web import Browser, Idp

    adopt(estate, A)
    estate.sync_catalog(
        person("gia"),
        [
            line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"])),
            line(14, "sys_lab", "Lab", data_kinds=attr(["cardholder"])),
        ],
        snapshot=False,
    )
    estate.sync_catalog(person("gia"), [line(15, "sys_lab", "Lab", op="retire")], snapshot=False)
    idp = Idp()
    client = Browser(estate, idp).client
    token = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    for n, feed in enumerate((*FEEDS, "acknowledgements")):
        estate.grant_role(person("gia"), "svc-nomos", f"reader:{feed}", "Nomos", f"gk{n}")

    def get(path, query, headers=token):
        got = client.get(path, params=query, headers=headers)
        return got.status_code, got.text

    return get, lambda path, query: get(path, query, {})


@pytest.mark.parametrize("feed", FEEDS)
def test_a_feed_keeps_the_convention(served, feed):
    get, anonymous = served
    assert feedcheck.check_publisher(get, feed, anonymous=anonymous) == []


def test_the_kit_finds_a_feed_that_breaks_it(served):
    get, _ = served

    def no_trailer(path, query):
        status, text = get(path, query)
        return status, "\n".join(text.splitlines()[:-1])

    assert feedcheck.check_publisher(no_trailer, "expected-controls") == [
        "snapshot: the last line is not a trailer"
    ]


def test_the_fake_publisher_pages_and_catches_a_lazy_reader():
    pub = feedcheck.FakePublisher()
    status, text = pub.get("/feeds/v1/things/snapshot", {})
    assert (
        status == 200
        and feedcheck.check_response(feedcheck.parse(text), "things", "snapshot") == []
    )
    # A reader that reads one page of changes and stops is caught.
    pub.get("/feeds/v1/things/changes", {"after": "3"})
    assert pub.problems_with_reader() == ["the reader stopped while the last page said more"]
    held = {}
    after = "3"
    while True:
        _, text = pub.get("/feeds/v1/things/changes", {"after": after})
        lines = feedcheck.parse(text)
        assert feedcheck.check_response(lines, "things", "changes", after) == []
        for x in lines[:-1]:
            held[x["key"]["id"]] = x
        after = lines[-1]["cursor"]
        if not lines[-1]["more"]:
            break
    assert pub.problems_with_reader() == []
    snap = {
        x["key"]["id"]: x for x in feedcheck.parse(pub.get("/feeds/v1/things/snapshot", {})[1])[:-1]
    }
    current = {k: v["record"] for k, v in (snap | held).items() if v["op"] == "upsert"}
    assert current == pub.expected()
