"""Scoping conditions: held as data, evaluated three-valued (STACK 5.1, 5.2).

A condition is a small tree over the attributes of a system, as the catalog
publishes them, the facts of the legal entity that operates it, and the
facts of the third parties it depends on:

    {"all": [{"attr": "system.data_kinds", "contains": "cardholder"},
             {"not": {"attr": "system.retired", "is": true}}]}

`all`, `any` and `not` combine; a leaf compares one attribute with a
constant by `is` (equal), `in` (one of a list) or `contains` (a set holds
it). `supplier` holds a condition that some third party the system is
decided to depend on must meet, and inside it `supplier.<fact>` reads that
third party's facts, so one supplier meets the whole of it:

    {"supplier": {"all": [{"attr": "supplier.data_kinds", "contains": "personal"},
                          {"not": {"attr": "supplier.jurisdictions",
                                   "contains": "DE"}}]}}

There is nothing else to learn and nothing to parse. A system with no
decided supplier is unknown for a supplier condition, never out of scope:
absent is not "no", and a link nobody has recorded may still exist. The
unknown is a gap for discovery to investigate and governance to settle,
by recording the link or deciding the system's scope (DESIGN 4.7).

Evaluation answers True (in scope), False (out of scope) or None (unknown).
An attribute the catalog does not have is unknown, never "no", and so is a
fact of an entity that has not been decided. Every answer carries the
attribute values it rested on, so "why does this apply?" is read from it.

This module reads nothing and writes nothing: it is a function of the
condition and the two records it is given."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .model import PallasError

# What the catalog publishes about a system (Nomos FEEDS 3), and the type of
# each: a set of words, a boolean, or one word.
SYSTEM_ATTRIBUTES = {
    "data_kinds": "set",
    "hosted_in": "set",
    "serves": "set",
    "customer_facing": "bool",
    "criticality": "word",
    "contains_ai": "bool",
    # Not an attribute in the catalog: whether the system has been retired.
    "retired": "bool",
}
OPERATORS = ("is", "in", "contains")
FACT = re.compile(r"[a-z][a-z0-9_]{0,62}")
MAX_DEPTH = 8
RESULT = {True: "in_scope", False: "out_of_scope", None: "unknown"}


def _where(path: str) -> str:
    return f"condition{path}"


def validate(condition: Any, path: str = "", within_supplier: bool = False) -> list[str]:
    """Check a condition and return the attributes it reads. Refuses, naming
    the place, anything that is not the language."""
    if path.count(".") + path.count("[") > MAX_DEPTH * 2:
        raise PallasError("invalid_input", "a condition this deep is not readable", _where(path))
    if not isinstance(condition, dict) or len(condition) == 0:
        raise PallasError("invalid_input", "a condition is an object", _where(path))
    if "all" in condition or "any" in condition:
        op = "all" if "all" in condition else "any"
        parts = condition[op]
        if len(condition) != 1 or not isinstance(parts, list) or not parts:
            raise PallasError("invalid_input", f"`{op}` holds a list of conditions", _where(path))
        return [
            a
            for n, p in enumerate(parts)
            for a in validate(p, f"{path}.{op}[{n}]", within_supplier)
        ]
    if "not" in condition:
        if len(condition) != 1:
            raise PallasError("invalid_input", "`not` holds one condition", _where(path))
        return validate(condition["not"], f"{path}.not", within_supplier)
    if "supplier" in condition:
        if len(condition) != 1:
            raise PallasError("invalid_input", "`supplier` holds one condition", _where(path))
        if within_supplier:
            raise PallasError("invalid_input", "a `supplier` is not inside another", _where(path))
        return validate(condition["supplier"], f"{path}.supplier", True)
    attr = condition.get("attr")
    ops = [k for k in OPERATORS if k in condition]
    if not isinstance(attr, str) or len(ops) != 1 or len(condition) != 2:
        raise PallasError(
            "invalid_input",
            "a comparison is `attr` and one of `is`, `in` or `contains`",
            _where(path),
        )
    (op,) = ops
    value = condition[op]
    scope, _, name = attr.partition(".")
    if scope == "system":
        kind = SYSTEM_ATTRIBUTES.get(name)
        if kind is None:
            raise PallasError(
                "invalid_input",
                f"a system has {', '.join(sorted(SYSTEM_ATTRIBUTES))}",
                _where(f"{path}.attr"),
            )
        allowed = {"set": ("contains",), "bool": ("is",), "word": ("is", "in")}[kind]
        if op not in allowed:
            raise PallasError(
                "invalid_input",
                f"system.{name} is a {kind}: compare it with {' or '.join(allowed)}",
                _where(path),
            )
    elif scope == "entity" and FACT.fullmatch(name):
        pass  # facts are not a closed list; a rule for a new law needs no code
    elif scope == "supplier" and FACT.fullmatch(name):
        if not within_supplier:
            raise PallasError(
                "invalid_input",
                "supplier.<fact> is read inside a `supplier` condition",
                _where(f"{path}.attr"),
            )
    else:
        raise PallasError(
            "invalid_input",
            "an attribute is system.<name>, entity.<fact> or supplier.<fact>",
            _where(f"{path}.attr"),
        )
    scalar = isinstance(value, bool) or (isinstance(value, str) and value.strip())
    if op == "in":
        if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
            raise PallasError("invalid_input", "`in` takes a list of words", _where(path))
    elif not scalar:
        raise PallasError("invalid_input", f"`{op}` takes true, false or a word", _where(path))
    return [attr]


@dataclass
class Read:
    """One attribute value a result rested on."""

    attr: str
    value: Any
    basis: str  # asserted, observed, inferred, absent; or decided / undecided for an entity

    def as_dict(self) -> dict[str, Any]:
        return {"attr": self.attr, "value": self.value, "basis": self.basis}


@dataclass
class Verdict:
    value: bool | None
    reads: list[Read] = field(default_factory=list)

    @property
    def provisional(self) -> bool:
        """In or out, but resting on something the catalog only inferred."""
        return self.value is not None and any(r.basis == "inferred" for r in self.reads)

    @property
    def missing(self) -> list[str]:
        """What would have to be known for an unknown to be decided."""
        return sorted({r.attr for r in self.reads if r.value is None})


def _lookup(
    attr: str,
    system: dict[str, Any],
    entity: dict[str, Any] | None,
    supplier: dict[str, Any] | None = None,
) -> Read:
    scope, _, name = attr.partition(".")
    if scope == "supplier":
        fact = ((supplier or {}).get("facts") or {}).get(name)
        where = f"supplier[{(supplier or {}).get('id')}].{name}"
        return Read(where, None if fact is None else fact["value"], "decided")
    if scope == "system":
        if name == "retired":
            return Read(attr, system.get("status") == "retired", "observed")
        held = (system.get("attributes") or {}).get(name) or {}
        value, basis = held.get("value"), held.get("basis") or "absent"
        if value is None or basis == "absent":
            return Read(attr, None, "absent")
        return Read(attr, value, basis)
    if entity is None:
        return Read(
            attr, None, "undecided"
        )  # no decided entity: nothing is read from a proposed one
    fact = (entity.get("facts") or {}).get(name)
    return Read(attr, None if fact is None else fact["value"], "decided")


def _compare(op: str, have: Any, want: Any) -> bool | None:
    if op == "contains":
        return want in have if isinstance(have, list) else None
    if isinstance(have, list):
        return None  # a set is not compared as one value
    if op == "in":
        return have in want
    return have == want


def evaluate(
    condition: dict[str, Any],
    system: dict[str, Any],
    entity: dict[str, Any] | None,
    suppliers: list[dict[str, Any]] | None = None,
    _supplier: dict[str, Any] | None = None,
) -> Verdict:
    """In (True), out (False) or unknown (None), by Kleene's logic: `all` is
    out if any part is out, unknown if none is out and one is unknown; `any`
    the other way about. `supplier` is an `any` over the system's decided
    suppliers, each given with its id and facts, and unknown when none is
    recorded. The reads kept are those
    the answer rested on."""
    if "supplier" in condition:
        found = suppliers or []
        parts = [evaluate(condition["supplier"], system, entity, found, s) for s in found]
        if hit := [p for p in parts if p.value is True]:
            return Verdict(True, [r for p in hit for r in p.reads])
        if unknown := [p for p in parts if p.value is None]:
            return Verdict(None, [r for p in unknown for r in p.reads])
        if not parts:
            # No supplier recorded is not "no supplier" (DESIGN 4.7).
            return Verdict(None, [Read("suppliers", None, "absent")])
        return Verdict(False, [r for p in parts for r in p.reads])
    for op in ("all", "any"):
        if op in condition:
            parts = [evaluate(c, system, entity, suppliers, _supplier) for c in condition[op]]
            decisive = op == "any"  # True decides an `any`, False an `all`
            if hit := [p for p in parts if p.value is decisive]:
                return Verdict(decisive, [r for p in hit for r in p.reads])
            if unknown := [p for p in parts if p.value is None]:
                return Verdict(None, [r for p in unknown for r in p.reads])
            return Verdict(not decisive, [r for p in parts for r in p.reads])
    if "not" in condition:
        inner = evaluate(condition["not"], system, entity, suppliers, _supplier)
        return Verdict(None if inner.value is None else not inner.value, inner.reads)
    (op,) = [k for k in OPERATORS if k in condition]
    read = _lookup(condition["attr"], system, entity, _supplier)
    if read.value is None:
        return Verdict(None, [read])
    return Verdict(_compare(op, read.value, condition[op]), [read])


def combine(rules: list[tuple[str, Verdict]]) -> tuple[bool | None, list[str]]:
    """The answer of several rules for one source and one system: in if any
    rule puts it in, out if every rule puts it out, otherwise unknown. Gives
    the rules the answer rests on."""
    for want in (True, None, False):
        deciding = [rid for rid, v in rules if v.value is want]
        if deciding:
            return want, deciding
    return None, []


def words(value: Any) -> str:
    """A condition in a line, for a person approving it."""
    if "all" in value or "any" in value:
        op = "all" if "all" in value else "any"
        joined = f" {'and' if op == 'all' else 'or'} ".join(words(c) for c in value[op])
        return f"({joined})"
    if "not" in value:
        return f"not {words(value['not'])}"
    if "supplier" in value:
        return f"some supplier has {words(value['supplier'])}"
    (op,) = [k for k in OPERATORS if k in value]
    const = value[op]
    shown = ", ".join(const) if isinstance(const, list) else str(const).lower()
    verb = {"is": "is", "in": "is one of", "contains": "includes"}[op]
    return f"{value['attr']} {verb} {shown}"
