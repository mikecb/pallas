"""Auto-apply earned by evaluations (STACK 25): an agent applies at once only
while its role's evaluation, on the model the agents run, meets the bar."""

import json
from datetime import timedelta

import pytest

from pallas import cli
from pallas.model import PallasError
from pallas.service import Service
from pallas.store import Store
from tests.conftest import TEST_DSN, agent, person
from tests.test_controls import map_, seeded  # noqa: F401
from tests.test_import_tools import fetched, importing, watched  # noqa: F401

MODEL = "claude-opus-5-5"


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


def record(service, role="mapping", mean=0.95, model=MODEL, key="e1"):
    return service.record_eval(
        person("gia"),
        role,
        model,
        {"mean": mean, "runs": 3, "by_scenario": {"a.toml": mean}, "failed_checks": []},
        rationale="pallas eval",
        idempotency_key=key,
    )


@pytest.fixture
def barred(monkeypatch):
    monkeypatch.setenv("PALLAS_EVAL_BAR", "0.9")
    monkeypatch.setenv("PALLAS_AGENT_MODEL", MODEL)
    monkeypatch.delenv("PALLAS_EVAL_MAX_AGE_DAYS", raising=False)


def test_without_a_bar_agents_apply_as_before(seeded, monkeypatch):  # noqa: F811
    monkeypatch.delenv("PALLAS_EVAL_BAR", raising=False)
    assert map_(seeded)["outcome"] == "applied"
    standing = seeded.list_eval_standing()
    assert standing["bar"] is None and all(r["earned"] for r in standing["roles"])


def test_a_mapping_is_proposed_until_the_mapping_agent_meets_the_bar(seeded, barred):  # noqa: F811
    held = map_(seeded)
    assert held["outcome"] == "proposed" and "Never evaluated" in held["reason"]
    # A person's own mapping is never held back.
    assert map_(seeded, person("gia"), key="p1", relationship="equal_to")["outcome"] == "applied"

    record(seeded, mean=0.8, key="low")
    assert "below the bar" in map_(seeded, key="m2")["reason"]
    record(seeded, mean=0.95, key="high")
    assert map_(seeded, key="m3", relationship="intersects_with")["outcome"] == "applied"

    # A new model, or a result grown old, sends it back to proposals.
    with pytest.MonkeyPatch.context() as m:
        m.setenv("PALLAS_AGENT_MODEL", "claude-sonnet-5-5")
        assert "now run claude-sonnet-5-5" in map_(seeded, key="m4")["reason"]
    later = seeded.store.clock() + timedelta(days=91)
    seeded.store.clock = lambda: later
    assert "days ago" in map_(seeded, key="m5")["reason"]


def test_only_a_person_in_governance_records_an_evaluation(seeded, barred):  # noqa: F811
    with refused("not_permitted_for_tier"):
        seeded.record_eval(
            agent("gia"),
            "mapping",
            MODEL,
            {"mean": 1, "runs": 1},
            rationale="r",
            idempotency_key="a",
        )
    with refused("not_permitted_for_tier"):
        seeded.record_eval(
            person("eve"),
            "mapping",
            MODEL,
            {"mean": 1, "runs": 1},
            rationale="r",
            idempotency_key="e",
        )
    with refused("invalid_input"):
        record(seeded, role="nobody")
    with refused("invalid_input"):
        record(seeded, mean=1.5)
    out = record(seeded)
    assert out["standing"]["earned"] and out["model"] == MODEL


def test_an_import_by_an_agent_waits_for_the_ingest_agent_to_meet_the_bar(watched, barred):  # noqa: F811
    with refused("not_permitted_for_tier"):
        importing(watched)
    record(watched, role="ingest")
    assert importing(watched)["source_id"] == "src_example_1.0"


def saved_run(tmp_path, runs, summary=None):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps({"mean": 1.0, "runs": 99} | (summary or {}) | {"results": runs}))
    return path


def test_a_saved_run_is_recorded_from_its_runs_not_its_summary(
    seeded,  # noqa: F811
    barred,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("PALLAS_DATABASE_URL", TEST_DSN)
    runs = [
        {"scenario": "01-plain.toml", "score": 1.0, "failed": []},
        {"scenario": "03-nothing-fits.toml", "score": 0.5, "failed": ["it maps nothing"]},
    ]
    cli.main(["eval", "mapping", "--record-from", str(saved_run(tmp_path, runs)),
              "--model", MODEL, "--as", "gia"])  # fmt: skip
    standing = Service(Store(TEST_DSN)).eval_standing("mapping")
    assert standing["latest"]["mean"] == 0.75 and standing["latest"]["runs"] == 2
    assert not standing["earned"] and "below the bar" in standing["why"]


def test_a_saved_run_must_be_the_roles_own_scenarios(seeded, barred, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PALLAS_DATABASE_URL", TEST_DSN)
    runs = [{"scenario": "01-numbered-clauses.toml", "score": 1.0, "failed": []}]
    path = str(saved_run(tmp_path, runs))
    with pytest.raises(SystemExit, match="Not mapping scenarios"):
        cli.main(["eval", "mapping", "--record-from", path, "--model", MODEL, "--as", "gia"])
    with pytest.raises(SystemExit, match="needs a role, --as, --model"):
        cli.main(["eval", "mapping", "--record-from", path, "--as", "gia"])
    assert Service(Store(TEST_DSN)).eval_standing("mapping")["latest"] is None
