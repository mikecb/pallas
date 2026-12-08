"""Auto-apply earned by evaluations (STACK 25).

What an agent may apply at once without a person (DESIGN 7.3) it applies
only while its role's evaluation, on the model the agents now run, meets the
bar. A role below the bar falls back: a mapping that would have applied
becomes a proposal to the control's owner, and an import or seeding an
agent asks for is refused, for a person to do. A person's own acts are
never gated, and nothing a person must commit is changed by it.

The bar is set by whoever runs Pallas, in `PALLAS_EVAL_BAR` (a share of
checks, 0 to 1). Unset, there is no bar and agents apply as before. A
result counts for `PALLAS_EVAL_MAX_AGE_DAYS` (90 by default) and only for the
model it was run on: changing `PALLAS_AGENT_MODEL` sends every role back to
proposals until it is evaluated again. A result is recorded by a person in
the governance function (`pallas eval ROLE --record`), never by an agent."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

from .authority import GOVERNANCE
from .mixin import Mixin
from .model import Op, PallasError, Principal

KIND = "eval_result"
DEFAULT_MAX_AGE_DAYS = 90

# What a person's agent (one with no job) is held to, by what it does.
ROLE_OF = {
    "propose_mapping": "mapping",
    "import_source": "ingest",
    "import_crosswalk": "ingest",
    "seed_controls": "ingest",
    "set_watch_import": "watch",
}


def current_model() -> str:
    from .agents.runners import DEFAULT_MODEL

    return os.environ.get("PALLAS_AGENT_MODEL") or DEFAULT_MODEL


def bar() -> float | None:
    raw = os.environ.get("PALLAS_EVAL_BAR", "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        raise PallasError("invalid_input", "PALLAS_EVAL_BAR is a share, 0 to 1") from None
    if not 0 <= value <= 1:
        raise PallasError("invalid_input", "PALLAS_EVAL_BAR is a share, 0 to 1")
    return value


def max_age() -> timedelta:
    raw = os.environ.get("PALLAS_EVAL_MAX_AGE_DAYS", "").strip()
    return timedelta(days=int(raw) if raw.isdigit() else DEFAULT_MAX_AGE_DAYS)


class EvalBarMixin(Mixin):
    """Recording evaluations, and whether a role has earned auto-apply."""

    def record_eval(
        self,
        principal: Principal,
        role: str,
        model: str,
        summary: dict[str, Any],
        *,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """A person in the governance function records how a role's agent
        scored on its evaluation, on one model. Never an agent: a role does
        not vouch for itself."""
        from .evals import ROLES

        self._human(principal)
        if role not in ROLES:
            raise PallasError("invalid_input", f"one of {sorted(ROLES)}", "role")
        model = self._text(model, "model")
        mean, runs = summary.get("mean"), summary.get("runs")
        if not isinstance(mean, (int, float)) or not 0 <= mean <= 1:
            raise PallasError("invalid_input", "a mean score, 0 to 1", "summary")
        if not isinstance(runs, int) or runs < 1:
            raise PallasError("invalid_input", "at least one run", "summary")
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._require(tx, principal, GOVERNANCE)
            result = {
                "role": role,
                "model": model,
                "mean": round(float(mean), 3),
                "runs": runs,
                "by_scenario": summary.get("by_scenario") or {},
                "failed_checks": summary.get("failed_checks") or [],
                "recorded_by": principal.id,
                "at": self.store.clock().isoformat(),
            }
            entry = tx.append(
                "eval_recorded",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind=KIND, id=role, data=result)],
                idempotency_key=idempotency_key,
            )
        return result | {"standing": self.eval_standing(role)} | {"ledger_ref": [entry.id]}

    def eval_standing(self, role: str) -> dict[str, Any]:
        """Whether a role's agents may apply at once, and why."""
        with self.store.reader() as r:
            latest = r.get(KIND, role)
        return {"role": role, **self._standing(latest)}

    def list_eval_standing(self) -> dict[str, Any]:
        from .evals import ROLES

        with self.store.reader() as r:
            held = dict(r.list(KIND))
        return {
            "bar": bar(),
            "model": current_model(),
            "roles": [{"role": role, **self._standing(held.get(role))} for role in sorted(ROLES)],
        }

    def _standing(self, latest: dict[str, Any] | None) -> dict[str, Any]:
        needed, model = bar(), current_model()
        out: dict[str, Any] = {"bar": needed, "model": model, "latest": latest}
        if needed is None:
            return out | {"earned": True, "why": "No bar is set, so agents apply as before."}
        if latest is None:
            return out | {"earned": False, "why": "Never evaluated."}
        if latest["model"] != model:
            return out | {
                "earned": False,
                "why": f"Evaluated on {latest['model']}, and the agents now run {model}.",
            }
        from datetime import datetime

        age = self.store.clock() - datetime.fromisoformat(latest["at"])
        if age > max_age():
            return out | {"earned": False, "why": f"Last evaluated {age.days} days ago."}
        if latest["mean"] < needed:
            return out | {
                "earned": False,
                "why": f"Scored {latest['mean']:.0%}, below the bar of {needed:.0%}.",
            }
        return out | {"earned": True, "why": f"Scored {latest['mean']:.0%} on {model}."}

    def _earned(self, r, principal: Principal, action: str) -> tuple[bool, str]:
        """Whether this caller may apply `action` at once. A person always
        may; an agent only while its role meets the bar."""
        if principal.human:
            return True, ""
        role = self._job(r, principal)["role"] if principal.job_id else ROLE_OF.get(action)
        if role is None:
            return True, ""
        standing = self._standing(r.get(KIND, role))
        if standing["earned"]:
            return True, ""
        return False, f"The {role} agent has not earned auto-apply: {standing['why']}"

    def _require_earned(self, r, principal: Principal, action: str) -> None:
        ok, why = self._earned(r, principal, action)
        if not ok:
            raise PallasError("not_permitted_for_tier", f"{why} A person may do this.")
