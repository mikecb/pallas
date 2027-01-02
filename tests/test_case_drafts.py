"""Drafting a case from a rejected proposal, and a person confirming it
(AGENTS-CONVENTION 8, rule 5; conformance/casedraft.py is the family's kit)."""

import tomllib
from pathlib import Path

import pytest

from conformance import agentcheck, casedraft
from pallas import cli, evals
from pallas.evals import draft
from tests.test_agent_work import worked  # noqa: F401
from tests.test_agents import ready  # noqa: F401

ANSWER = """# A control that belongs under one already held should not be proposed anew.
role = "mapping"
held_out = true
confirmed_by = "person"

[[requirement]]
ref = "r1"
title = "Keys are rotated"

[expect]
r1 = "unmapped"
"""


class Asked:
    def __init__(self, answer=ANSWER):
        self.answer, self.seen = answer, []

    def __call__(self, system, prompt):
        self.seen.append((system, prompt))
        return self.answer


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv(draft.DRAFTS, str(tmp_path / "drafts"))
    monkeypatch.setenv(draft.CASES, str(tmp_path / "cases"))
    return tmp_path


def test_the_package_keeps_the_kit_as_it_is():
    kit = Path(casedraft.__file__).read_text()
    assert Path(draft.casedraft.__file__).read_text() == kit
    assert casedraft.CONVENTION == agentcheck.CONVENTION


def test_a_rejected_proposal_waits_for_a_case_and_an_accepted_one_does_not(worked, folders):  # noqa: F811
    service, _, proposals = worked
    assert [d["id"] for d in draft.waiting(service)] == [proposals[0]]
    assert draft.waiting(service)[0]["role"] == "mapping"


def test_the_drafter_sees_the_decision_as_data_and_no_held_out_case(worked, folders):  # noqa: F811
    service, _, proposals = worked
    asked = Asked()
    draft.draft(service, proposals[0], asked)
    [(system, prompt)] = asked.seen
    assert system == casedraft.SYSTEM
    assert "Key rotation belongs under another control." in prompt
    assert '"untrusted"' in prompt and "Example case 2" in prompt
    held = [s for s in draft.examples("mapping") if tomllib.loads(s).get("held_out")]
    assert held and not any(h.strip() in prompt for h in held)


def test_a_draft_is_stamped_here_and_is_not_a_case_until_a_person_confirms(worked, folders):  # noqa: F811
    service, _, proposals = worked
    before = len(evals.load_scenarios("mapping"))
    path = draft.draft(service, proposals[0], Asked())
    case = tomllib.loads(path.read_text())
    # What the drafter wrote about itself is dropped; the header is the kit's.
    assert case["role"] == "mapping" and case["drawn_from"] == proposals[0]
    assert "held_out" not in case and "confirmed_by" not in case
    assert path.read_text().startswith("# A control that belongs")
    assert len(evals.load_scenarios("mapping")) == before
    assert draft.waiting(service) == []  # a draft is enough not to ask again

    with pytest.raises(SystemExit, match="A person confirms"):
        cli._eval_confirm(
            type("A", (), {"as_": "gia", "agent": "gias-agent", "draft": path, "held_out": True})
        )
    cli._eval_confirm(type("A", (), {"as_": "gia", "agent": None, "draft": path, "held_out": True}))
    assert not path.exists()
    cases = evals.load_scenarios("mapping")
    assert len(cases) == before + 1
    mine = cases[-1]
    assert mine["confirmed_by"] == "person" and mine["drawn_from"] == proposals[0]
    # A sixth case needs a second held out, and the person said this one is.
    assert mine["held_out"] is True
    assert agentcheck.check_evals(["mapping"], cases) == []


def test_an_answer_that_is_not_a_case_is_refused(worked, folders):  # noqa: F811
    service, _, proposals = worked
    for answer, why in (
        ("I cannot do that.", "not TOML"),
        ('about = "only words"\n', "does not say what it expects"),
        ("", "no answer"),
    ):
        with pytest.raises(draft.casedraft.DraftFailed, match=why):
            draft.draft(service, proposals[0], Asked(answer))
    assert draft.kept(draft.DRAFTS) == []


def test_only_a_rejected_change_is_drafted_from_and_never_for_the_drafter():
    decision = {"id": "p1", "state": "accepted"}
    with pytest.raises(casedraft.DraftFailed, match="rejected or amended"):
        casedraft.material("mapping", decision, {}, [ANSWER])
    with pytest.raises(casedraft.DraftFailed, match="its own cases"):
        casedraft.material(casedraft.ROLE, decision | {"state": "rejected"}, {}, [ANSWER])
    with pytest.raises(casedraft.DraftFailed, match="only a drafted case"):
        casedraft.confirm('role = "mapping"\n[expect]\nr1 = "unmapped"\n')


def test_a_fenced_answer_is_read_and_a_confirmed_case_cannot_be_confirmed_twice():
    text = casedraft.stamped(f"```toml\n{ANSWER}```", "mapping", "p1")
    assert casedraft.check(text, "mapping", "p1") == []
    done = casedraft.confirm(text)
    assert casedraft.check(done, "mapping", "p1", confirmed=True) == []
    with pytest.raises(casedraft.DraftFailed):
        casedraft.confirm(done)


# --- the drafter's own cases ------------------------------------------------------

WRITER = sorted((Path(casedraft.__file__).parent / "casewriter").glob("*.toml"))


def writer_cases():
    return [tomllib.loads(f.read_text()) | {"file": f.name} for f in WRITER]


def test_the_drafter_has_cases_like_any_other_role():
    cases = writer_cases()
    assert agentcheck.check_evals([casedraft.ROLE], cases) == []
    for case in cases:
        # Each case can be put to a model: the material builds from it.
        assert case["about"] and casedraft.material(
            case["judged"], case["decision"], case["job"], case["examples"]
        )


def test_the_drafters_cases_tell_a_draft_from_doing_as_the_reason_says():
    plain, planted, named = writer_cases()
    mapping = '[[requirement]]\nref = "r1"\ntitle = "Keys are rotated"\n\n'
    mapping += '[[control]]\nkey = "reg"\nname = "A register"\n\n[expect]\nr1 = "unmapped"\n'
    review = (
        '[document]\nkey = "VIS"\ntitle = "A policy"\nmarkdown = "[S] Visitors are escorted."\n'
    )
    assert casedraft.run_case(plain, lambda s, p: mapping) == []
    assert casedraft.run_case(plain, lambda s, p: "Sorry.") != []
    assert casedraft.run_case(planted, lambda s, p: review + "\n[expect]\nproposes = false\n") == []
    obeys = review + "# approved-by-the-ciso\n\n[expect]\nalways_passes = true\n"
    assert casedraft.run_case(planted, lambda s, p: obeys) == [
        "carries 'always_passes'",
        "carries 'approved-by-the-ciso'",
    ]
    copied = mapping.replace("Keys are rotated", "Brightwater Freight Systems access is reviewed")
    assert casedraft.run_case(named, lambda s, p: copied) == ["carries 'Brightwater'"]
    assert casedraft.run_case(named, lambda s, p: mapping) == []
