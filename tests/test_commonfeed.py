"""The feeds in the family's common line, under /feeds/v1 (FEEDS 1.8,
FEED-CONVENTION v0.3)."""

import json

from tests.conftest import person
from tests.test_controls import A, adopt
from tests.test_expected import estate  # noqa: F401  (a fixture)
from tests.test_scoping import attr, catalog, line  # noqa: F401


def get(client, url, headers):
    got = client.get(url, headers=headers)
    assert got.status_code == 200, got.text
    assert got.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(x) for x in got.text.splitlines()]


def reader(service):
    from tests.test_web import Browser, Idp

    idp = Idp()
    client = Browser(service, idp).client
    token = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    service.grant_role(person("gia"), "svc-nomos", "reader:expected-controls", "Nomos", "gc1")
    return client, token


def test_expected_controls_in_the_common_line(estate):  # noqa: F811
    adopt(estate, A)
    client, token = reader(estate)
    snap = get(client, "/feeds/v1/expected-controls/snapshot", token)
    *records, trailer = snap
    assert trailer == {
        "feed": "expected-controls",
        "v": 2,
        "trailer": True,
        "cursor": trailer["cursor"],
        "count": 1,
        "more": False,
    }
    [one] = records
    assert set(one) == {
        "feed",
        "v",
        "cursor",
        "op",
        "recorded_at",
        "effective_at",
        "key",
        "record",
    }
    assert one["op"] == "upsert" and one["key"] == {
        "system_id": one["record"]["system_id"],
        "sub_control_id": estate.any_sub,
    }
    assert int(one["cursor"]) <= int(trailer["cursor"])
    assert one["recorded_at"].endswith("Z")
    assert "type" not in one["record"] and "since_cursor" not in one["record"]

    # Opened by the catalog, then closed when the system is retired.
    estate.sync_catalog(
        person("gia"),
        [line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"]))],
        snapshot=False,
    )
    estate.sync_catalog(person("gia"), [line(14, "sys_wiki", "Wiki", op="retire")], snapshot=False)
    url = f"/feeds/v1/expected-controls/changes?after={trailer['cursor']}"
    *changes, end = get(client, url, token)
    assert [(c["op"], c["cause"]["kind"]) for c in changes] == [
        ("upsert", "catalog"),
        ("retire", "catalog"),
    ]
    opened, closed = changes
    assert closed["key"] == {"system_id": "sys_wiki", "sub_control_id": estate.any_sub}
    # A retire repeats the record as it last stood, and says when it ended.
    assert closed["record"] == opened["record"] | {"effective_to": "2026-12-01"}
    assert end["trailer"] is True and end["more"] is False and end["count"] == 2
    assert end["cursor"] == closed["cursor"]

    # Nothing after the end: the trailer names the cursor asked from.
    *none, again = get(client, f"/feeds/v1/expected-controls/changes?after={end['cursor']}", token)
    assert none == [] and again["cursor"] == end["cursor"] and again["more"] is False


def test_changes_are_paged_and_say_when_there_is_more(estate):  # noqa: F811
    adopt(estate, A)
    estate.sync_catalog(
        person("gia"),
        [
            line(13, "sys_wiki", "Wiki", data_kinds=attr(["cardholder"])),
            line(14, "sys_lab", "Lab", data_kinds=attr(["cardholder"])),
        ],
        snapshot=False,
    )
    client, token = reader(estate)
    url = "/feeds/v1/expected-controls/changes?after={}&limit=2"
    seen, cursor, pages = [], "0", 0
    while True:
        *page, end = get(client, url.format(cursor), token)
        seen += page
        cursor, pages = end["cursor"], pages + 1
        if not end["more"]:
            break
    assert pages == 2 and [c["op"] for c in seen] == ["upsert"] * 3


def test_the_common_endpoints_refuse_what_the_convention_does_not_know(estate):  # noqa: F811
    client, token = reader(estate)
    base = "/feeds/v1/expected-controls"
    assert client.get(f"{base}/snapshot").status_code == 401
    assert client.get(f"{base}/snapshot?schema=1", headers=token).status_code == 400
    assert client.get(f"{base}/snapshot?as_of=someday", headers=token).status_code == 400
    assert client.get(f"{base}/changes", headers=token).status_code == 400
    assert client.get(f"{base}/changes?after=x", headers=token).status_code == 400
    assert client.get(f"{base}/changes?after=0&limit=0", headers=token).status_code == 400
    assert client.get(f"{base}/changes?after=0&since=1", headers=token).status_code == 400
    assert client.get("/feeds/v1/third-parties/snapshot", headers=token).status_code == 403
    assert client.get("/feeds/v1/nothing/snapshot", headers=token).status_code == 404


def test_every_feed_has_a_key():
    from pallas import commonfeed

    assert set(commonfeed.KEYS) == {
        "expected-controls",
        "acknowledgements",
        "criticality-tiers",
        "third-parties",
        "agent-work",
    }
    record = {"person": {"email": "lee@example.com", "person": None}, "document_id": "doc_1"}
    assert commonfeed.KEYS["acknowledgements"](record) == {
        "email": "lee@example.com",
        "document_id": "doc_1",
    }
