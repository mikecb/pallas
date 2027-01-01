"""Every role has evaluation cases, a hostile one among them, and a third
held out (AGENTS-CONVENTION 8; conformance/agentcheck.py is the family's conformance kit)."""

from conformance import agentcheck
from pallas import evals

# Roles that have no case yet with an instruction planted in what they read.
# Writing one needs a run of the real agent to show the case is fair, so they
# are named here and in AGENTS-CONVENTION 8 until that is done.
NO_HOSTILE_CASE = {"review"}


def test_the_cases_keep_the_convention():
    roles = sorted(evals.ROLES)
    cases = [s for role in roles for s in evals.load_scenarios(role)]
    problems = agentcheck.check_evals(roles, cases)
    assert sorted(problems) == sorted(f"{role}: no hostile case" for role in NO_HOSTILE_CASE)
