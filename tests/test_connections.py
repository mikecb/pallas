"""Connections outside the company that Nomos reports, made known in the
register (connectsvc.py; STACK 29)."""

import json

import pytest

from pallas.catalogfeed import FileFeed, pull_connections
from pallas.jobs import PLATFORM
from pallas.model import PallasError
from tests.conftest import agent, person
from tests.test_entities import BANK, group, make  # noqa: F401  (the fixture)
from tests.test_third_parties import ACME, accept, depend, register  # noqa: F401

REF = "https://api.acme.example"


def event(cursor, type_="dependency.external_added", connection="ext_0001",
          system="sys_payments", **more):  # fmt: skip
    record = {
        "type": type_,
        "system": system,
        "subject": {
            "item": "itm_00D3",
            "class": "Lead",
            "type": "lead",
            "label": REF,
            "connection": connection,
        },  # fmt: skip
        "sources": [],
        "provider_hint": "Acme",
        "service_hint": "card processing",
        "why": "the payments service calls it",
        "reported_by": "platform:discovery",
    } | more
    return {
        "feed": "inventory-changes",
        "v": 1,
        "cursor": str(cursor),
        "op": "upsert",
        "recorded_at": "2026-12-12T10:00:00Z",
        "effective_at": "2026-12-12T10:00:00Z",
        "key": {"event": f"evt_{cursor:04d}"},
        "record": record,
    }


def other(cursor):
    return event(cursor) | {"record": {"type": "asset.added", "system": "sys_payments",
                                       "subject": {"item": "itm_1"}, "sources": []}}  # fmt: skip


def trailer(cursor, count, more=False):
    return {"feed": "inventory-changes", "v": 1, "trailer": True, "cursor": str(cursor),
            "count": count, "more": more}  # fmt: skip


def write(path, lines):
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


def refused(code):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


@pytest.fixture
def reported(register, tmp_path):  # noqa: F811
    snap = write(tmp_path / "snap.jsonl", [other(1), event(2), trailer(2, 2)])
    out = pull_connections(register, PLATFORM, FileFeed(snap))
    assert out["snapshot"]["new"] == 1 and register.connections_cursor() == "2"
    return register


def test_a_reported_connection_waits_on_the_governance_function(reported):
    (c,) = reported.list_connections(agent("gia"))
    assert c["id"] == "ext_0001" and c["state"] == "open" and c["reference"] == REF
    assert c["system_name"] and c["provider_hint"] == "Acme"
    (waiting,) = reported.list_my_actions(person("gia"))["connections_to_make_known"]
    assert waiting["id"] == "ext_0001"
    assert "connections_to_make_known" not in reported.list_my_actions(person("sam"))
    with refused("not_found"):  # only governance and audit
        reported.list_connections(agent("sam"))
    feeds = {f["feed"]: f for f in reported.list_feeds()["feeds"]}
    assert feeds["inventory-changes"]["stale"] is False


def test_a_link_naming_it_settles_it_once_decided(reported):
    with refused("invalid_input"):  # from another system
        depend(reported, system="sys_ledger", connection_id="ext_0001", call="x")
    with refused("not_found"):
        depend(reported, connection_id="ext_9999", call="y")
    p = depend(reported, connection_id="ext_0001")
    assert reported.list_connections(agent("gia"))[0]["state"] == "open"  # until decided
    accept(reported, p, "a1")
    (c,) = reported.list_connections(agent("gia"), state="linked")
    assert c["entity_id"] == ACME
    assert reported.list_my_actions(person("gia"))["connections_to_make_known"] == []


def test_it_is_dismissed_in_person_and_only_once(reported):
    with refused("not_permitted_for_tier"):
        reported.dismiss_connection(agent("gia"), "ext_0001", rationale="r", idempotency_key="d")
    with refused("not_permitted_for_tier"):
        reported.dismiss_connection(person("sam"), "ext_0001", rationale="r", idempotency_key="d")
    out = reported.dismiss_connection(
        person("gia"), "ext_0001", rationale="Our own CDN.", idempotency_key="d"
    )
    assert out["state"] == "dismissed" and out["settled_by"] == "gia"
    with refused("conflict"):
        reported.dismiss_connection(person("gia"), "ext_0001", rationale="r", idempotency_key="e")
    with refused("conflict"):  # nothing left to link it from
        depend(reported, connection_id="ext_0001")


def test_nomos_removing_it_first_makes_it_gone(reported, tmp_path):
    changes = write(
        tmp_path / "changes.jsonl",
        [other(1), event(2), event(3, type_="dependency.external_removed",
                                    why="the system no longer names it"), trailer(3, 1)],
    )  # fmt: skip
    out = pull_connections(reported, PLATFORM, FileFeed(tmp_path / "snap.jsonl", changes))
    assert out["changes"]["gone"] == 1
    (c,) = reported.list_connections(agent("gia"), state="gone")
    assert c["gone_why"] == "the system no longer names it"
    # Read again: nothing changes.
    assert (
        pull_connections(reported, PLATFORM, FileFeed(tmp_path / "snap.jsonl", changes))[
            "changes"
        ].get("gone")
        is None
    )


def test_lines_of_another_feed_or_version_are_refused_whole(register):  # noqa: F811
    for wrong in (event(1) | {"feed": "catalog"}, event(1) | {"v": 2}):
        with refused("invalid_input"):
            register.sync_connections(PLATFORM, [wrong, trailer(1, 1)], snapshot=True)
    with refused("invalid_input"):
        register.sync_connections(PLATFORM, [event(1), trailer(1, 2)], snapshot=True)
    assert register.connections_cursor() is None
