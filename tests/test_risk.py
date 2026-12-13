"""Aletheia's risk feed, read and shown beside exceptions (STACK 28)."""

import json

import pytest

from pallas.catalogfeed import FileFeed, aletheia_token, pull_risk
from pallas.jobs import PLATFORM
from pallas.model import PallasError
from tests.conftest import agent, person
from tests.test_exceptions import OLU, ask, held  # noqa: F401  (a fixture)
from tests.test_expected import add_sub, estate  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)

FIGURES = {"currency": "USD", "expected_loss": 120000.0, "expected_shortfall_95": 900000.0}


def system_line(cursor, band="medium", op="upsert", figures=True, breach=False):
    record = {
        "kind": "system",
        "name": "Payments",
        "active_risks": 2,
        "scopes": ["scp_pay"],
        "band": band,
        "breach_open": breach,
    }
    if figures:
        record["figures"] = FIGURES
    return line(cursor, {"system_id": "sys_pay"}, record, op)


def obligation_line(cursor, sub, band="high", met=True, figures=True):
    record = {"kind": "obligation", "met": met, "controls": 1 if met else 0, "band_if_failed": band}
    if figures:
        record["figures"] = {
            "currency": "USD",
            "expected_loss_if_failed": 310000.0,
            "change_if_failed": 190000.0,
        }
    return line(cursor, {"system_id": "sys_pay", "sub_control": sub}, record)


def line(cursor, key, record, op="upsert"):
    return {
        "feed": "risk",
        "v": 1,
        "cursor": str(cursor),
        "op": op,
        "recorded_at": "2026-12-12T10:00:00Z",
        "effective_at": "2026-12-12T10:00:00Z",
        "key": key,
        "record": record,
    }


def trailer(cursor, count, more=False):
    return {"feed": "risk", "v": 1, "trailer": True, "cursor": str(cursor), "count": count,
            "more": more}  # fmt: skip


def write(path, lines):
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return path


@pytest.fixture
def snapshot(tmp_path, held):  # noqa: F811
    lines = [system_line(1), obligation_line(2, held.any_sub)]
    return write(tmp_path / "snap.jsonl", [*lines, trailer(2, 2)])


def test_before_anything_is_read_nothing_is_known_and_never_low(held):  # noqa: F811
    ask(held, held.any_sub)
    exc = held.list_exceptions(person(OLU))[0]
    assert exc["risk"]["known"] is False and exc["risk"]["band"] is None
    assert exc["risk"]["stale"] is True and exc["risk"]["feed_read_at"] is None


def test_the_band_is_shown_to_all_with_a_part_and_figures_only_to_the_decider(held, snapshot):  # noqa: F811
    out = pull_risk(held, PLATFORM, FileFeed(snapshot))
    assert out["snapshot"]["new"] == 2 and held.risk_cursor() == "2"
    ask(held, held.any_sub)
    owner = held.list_exceptions(person(OLU))[0]["risk"]
    assert owner["known"] and owner["band"] == "medium" and owner["band_if_failed"] == "high"
    assert owner["met"] is True and owner["stale"] is False
    assert "figures" not in owner  # the requester weighs nothing
    decider = held.list_my_actions(person("dana"))["exceptions_to_decide"][0]["risk"]
    assert decider["band_if_failed"] == "high"
    assert decider["figures"]["expected_loss_if_failed"] == 310000.0
    assert decider["figures"]["expected_loss"] == 120000.0
    eid = held.list_exceptions(person("dana"))[0]["id"]
    d = held.draft_exception_decision(
        agent("dana"), eid, decision="grant", rationale="r", idempotency_key="k"
    )
    assert d["risk"]["band_if_failed"] == "high"
    waiting = held.list_exception_decisions(person("dana"))[0]
    assert waiting["risk"]["figures"]["change_if_failed"] == 190000.0


def test_without_the_figures_grant_there_are_no_figures_to_show(held, tmp_path):  # noqa: F811
    lines = [system_line(1, figures=False), obligation_line(2, held.any_sub, figures=False)]
    pull_risk(held, PLATFORM, FileFeed(write(tmp_path / "s.jsonl", [*lines, trailer(2, 2)])))
    ask(held, held.any_sub)
    risk = held.list_my_actions(person("dana"))["exceptions_to_decide"][0]["risk"]
    assert risk["band"] == "medium" and risk["figures"] is None


def test_changes_follow_the_snapshot_and_a_retirement_ends_the_record(held, snapshot, tmp_path):  # noqa: F811
    changes = write(
        tmp_path / "changes.jsonl",
        [
            system_line(1),
            obligation_line(2, held.any_sub),
            system_line(3, band="severe", breach=True),
            line(4, {"system_id": "sys_pay", "sub_control": held.any_sub}, {}, op="retire"),
            trailer(4, 2),
        ],
    )
    feed = FileFeed(snapshot, changes)
    pull_risk(held, PLATFORM, feed)
    assert held.risk_cursor() == "4"
    ask(held, held.any_sub)
    risk = held.list_exceptions(person(OLU))[0]["risk"]
    assert risk["band"] == "severe" and risk["breach_open"] is True
    assert risk["band_if_failed"] is None and risk["met"] is None
    # Read again, nothing new: nothing is written.
    assert pull_risk(held, PLATFORM, feed)["changes"].get("changed") is None


def test_a_snapshot_that_leaves_a_system_out_ends_it(held, snapshot, tmp_path):  # noqa: F811
    pull_risk(held, PLATFORM, FileFeed(snapshot))
    empty = write(tmp_path / "empty.jsonl", [trailer(9, 0)])
    assert held.sync_risk(PLATFORM, FileFeed(empty).snapshot(), snapshot=True)["ended"] == 2


def test_lines_of_another_feed_version_or_band_are_refused_whole(held):  # noqa: F811
    bad = system_line(1)
    for wrong in (
        bad | {"feed": "findings"},
        bad | {"v": 2},
        bad | {"record": bad["record"] | {"band": "catastrophic"}},
        bad | {"record": bad["record"] | {"kind": "scope"}},
    ):
        with pytest.raises(PallasError):
            held.sync_risk(PLATFORM, [wrong, trailer(1, 1)], snapshot=True)
    with pytest.raises(PallasError):  # incomplete
        held.sync_risk(PLATFORM, [bad, trailer(1, 2)], snapshot=True)
    assert held.risk_cursor() is None


def test_the_feed_is_listed_with_its_health(held, snapshot):  # noqa: F811
    feeds = {f["feed"]: f for f in held.list_feeds()["feeds"]}
    assert feeds["risk"]["publisher"] == "aletheia" and feeds["risk"]["stale"] is True
    pull_risk(held, PLATFORM, FileFeed(snapshot))
    feeds = {f["feed"]: f for f in held.list_feeds()["feeds"]}
    assert feeds["risk"]["stale"] is False and feeds["risk"]["cursor"] == "2"


def test_pallas_signs_in_to_aletheia_as_itself():
    assert aletheia_token({"PALLAS_ALETHEIA_TOKEN": "t"}) == "t"
    env = {
        "PALLAS_OIDC_ISSUER": "https://id.example.test",
        "PALLAS_NOMOS_CLIENT_ID": "pallas",
        "PALLAS_NOMOS_CLIENT_SECRET": "s",
    }
    assert callable(aletheia_token(env))  # the client it reads Nomos with
    with pytest.raises(PallasError):
        aletheia_token({"PALLAS_ALETHEIA_CLIENT_ID": "pallas"})
