"""The OSCAL export of expected controls (FEEDS 2.5)."""

import io
import json
import zipfile

from pallas import oscalexport
from pallas.oscal import first_error
from tests.test_exceptions import OLU, ask, decide, held  # noqa: F401  (a fixture)
from tests.test_expected import estate  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)

NS = oscalexport.NS


def props(items, name):
    return [p["value"] for p in items if p["name"] == name and p["ns"] == NS]


def test_the_export_is_a_catalog_and_a_profile_per_system_each_valid_oscal(held):  # noqa: F811
    eid = ask(held, held.any_sub)["exception_id"]
    decide(held, eid)
    docs = held.expected_controls_oscal(check_all=True)
    assert set(docs) == {"catalog.json", "profiles/sys_pay.json"}  # nothing else expected
    for doc in docs.values():
        assert first_error(doc, next(iter(doc))) is None

    cat = docs["catalog.json"]["catalog"]
    [cc] = cat["controls"]  # only the active common control
    assert cc["id"] == "cc_ac-1" and props(cc["props"], "owner") == ["dana"]
    subs = {c["id"]: c for c in cc["controls"]}
    assert set(subs) == {held.any_sub, held.db_sub}
    assert props(subs[held.db_sub]["props"], "relevant-kind") == ["Datastore"]

    snap = held.expected_controls_snapshot()
    header, records = snap[0], snap[1:-1]
    prof = docs["profiles/sys_pay.json"]["profile"]
    assert prof["metadata"]["version"] == header["cursor"]
    assert props(prof["metadata"]["props"], "system-id") == ["sys_pay"]
    assert props(prof["metadata"]["props"], "system-owner") == [OLU]
    [imp] = prof["imports"]
    assert imp["href"] == "../catalog.json"
    assert imp["include-controls"][0]["with-ids"] == sorted(
        r["sub_control"]["id"] for r in records if r["system_id"] == "sys_pay"
    )
    alters = {a["control-id"]: a["adds"][0]["props"] for a in prof["modify"]["alters"]}
    mine = alters[held.any_sub]
    record = next(r for r in records if r["sub_control"]["id"] == held.any_sub)
    assert props(mine, "basis") == [record["basis"]]
    assert props(mine, "since-cursor") == [record["since_cursor"]]
    assert props(mine, "excepted") == ["true"]
    assert props(mine, "exception-id") == [eid]
    assert props(mine, "exception-granted-by") == ["dana"]
    # Each path that reached it, its properties grouped together.
    paths = {p["group"] for p in mine if p["name"].startswith("provenance-")}
    assert len(paths) == len(record["provenance"])
    first = [p for p in mine if p.get("group") == "path-1"]
    assert props(first, "provenance-from") == [record["provenance"][0]["requirement"]["id"]]
    assert props(first, "provenance-mapping") == [record["provenance"][0]["mapping"]["id"]]


def test_the_same_snapshot_gives_the_same_bytes(held):  # noqa: F811
    a = oscalexport.bundle(held.expected_controls_oscal())
    b = oscalexport.bundle(held.expected_controls_oscal())
    assert a == b
    with zipfile.ZipFile(io.BytesIO(a)) as z:
        assert sorted(z.namelist()) == ["catalog.json", "profiles/sys_pay.json"]
        assert json.loads(z.read("catalog.json"))["catalog"]["metadata"]["oscal-version"]


def test_before_anything_is_adopted_the_export_is_a_catalog_alone(estate):  # noqa: F811
    docs = estate.expected_controls_oscal()
    assert list(docs) == ["catalog.json"]
    assert first_error(docs["catalog.json"], "catalog") is None


def test_the_export_can_be_taken_as_it_was_known_at_a_past_moment(held):  # noqa: F811
    before = held.store.clock()
    eid = ask(held, held.any_sub)["exception_id"]
    decide(held, eid)
    then = held.expected_controls_oscal(known_at=before)["profiles/sys_pay.json"]
    alters = then["profile"]["modify"]["alters"]
    assert all(props(a["adds"][0]["props"], "excepted") == ["false"] for a in alters)
