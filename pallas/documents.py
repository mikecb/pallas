"""Policies and standards as Markdown with a stable identifier on every
statement (DESIGN 4.3, STACK 4.4).

A statement is a paragraph or list item that begins with a marker:

    [S-ACC-014] Access to production requires multi-factor authentication.
    [S] A statement not yet given its identifier.

Pallas assigns identifiers, when a version is approved, and never reuses one.
An identifier is what a mapping, an exception and an acknowledgement point
at, so it has to survive edits to the words around it and to its own words.

Everything here is code with no judgement in it: the same text always gives
the same statements."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .model import PallasError

KEY = re.compile(r"[A-Z]{2,6}")
_MARK = re.compile(
    r"^(?P<lead>\s*(?:[-*+]\s+|\d+[.)]\s+)?)\[S(?:-(?P<key>[A-Z]{2,6})-(?P<n>\d{3,}))?\]\s+(?P<rest>\S.*)$"
)
_BLOCK_START = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s|>|```|~~~)")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Statement:
    id: str | None  # stm_ACC_014, or None for one still to be numbered
    text: str
    line: int  # where its marker is, from 0


def statement_id(key: str, n: int) -> str:
    return f"stm_{key}_{n:03d}"


def display(sid: str) -> str:
    """How an identifier is written in the text: stm_ACC_014 as [S-ACC-014]."""
    _, key, n = sid.split("_")
    return f"[S-{key}-{n}]"


def parse(markdown: str) -> list[Statement]:
    """The statements of a document, in order."""
    lines = markdown.splitlines()
    out: list[Statement] = []
    fenced = False
    i = 0
    while i < len(lines):
        if _FENCE.match(lines[i]):
            fenced = not fenced
            i += 1
            continue
        m = None if fenced else _MARK.match(lines[i])
        if m is None:
            i += 1
            continue
        words = [m["rest"]]
        j = i + 1
        # The statement runs to the next blank line or the next block.
        while j < len(lines) and lines[j].strip() and not _BLOCK_START.match(lines[j]):
            words.append(lines[j].strip())
            j += 1
        sid = statement_id(m["key"], int(m["n"])) if m["key"] else None
        out.append(Statement(id=sid, text=" ".join(" ".join(words).split()), line=i))
        i = j
    return out


def check(markdown: str, key: str, next_number: int, retired: set[str]) -> list[Statement]:
    """Parse a draft and refuse what would break the identifiers: one used
    twice, one from another document, one Pallas never issued, or one that
    was removed in an earlier version and so can never come back."""
    found = parse(markdown)
    seen: set[str] = set()
    for s in found:
        if s.id is None:
            continue
        _, skey, n = s.id.split("_")
        where = f"line {s.line + 1}"
        if s.id in seen:
            raise PallasError(
                "invalid_input", f"{display(s.id)} appears twice ({where})", "markdown"
            )
        if skey != key:
            raise PallasError(
                "invalid_input",
                f"{display(s.id)} belongs to another document ({where})",
                "markdown",
            )
        if int(n) >= next_number:
            raise PallasError(
                "invalid_input",
                f"{display(s.id)} was never issued; mark a new statement with [S] ({where})",
                "markdown",
            )
        if s.id in retired:
            raise PallasError(
                "invalid_input",
                f"{display(s.id)} was removed in an earlier version and is not reused ({where})",
                "markdown",
            )
        seen.add(s.id)
    return found


def number(markdown: str, key: str, next_number: int) -> tuple[str, dict[str, str], int]:
    """Give every [S] its identifier. Returns the text with the identifiers
    written in, the statements by identifier, and the next unused number."""
    lines = markdown.splitlines()
    statements: dict[str, str] = {}
    for s in parse(markdown):
        sid = s.id
        if sid is None:
            sid = statement_id(key, next_number)
            next_number += 1
            lines[s.line] = lines[s.line].replace("[S]", display(sid), 1)
        statements[sid] = s.text
    text = "\n".join(lines) + ("\n" if markdown.endswith("\n") else "")
    return text, statements, next_number


def compare(before: dict[str, str], after: list[Statement] | dict[str, str]) -> dict[str, Any]:
    """What changed between two sets of statements, by identifier."""
    if isinstance(after, dict):
        after = [Statement(id=i, text=t, line=0) for i, t in after.items()]
    known = {s.id: s.text for s in after if s.id}
    return {
        "added": [
            {"id": s.id, "text": s.text} for s in after if s.id is None or s.id not in before
        ],
        "changed": [
            {"id": i, "before": before[i], "after": known[i]}
            for i in known
            if i in before and before[i] != known[i]
        ],
        "removed": [{"id": i, "text": t} for i, t in before.items() if i not in known],
        "unchanged": sum(1 for i in known if before.get(i) == known[i]),
    }


def asks_again(diff: dict[str, list]) -> bool:
    """A version that adds or changes a statement asks its audience to accept
    it again; one that only removes statements, or changes other words, does
    not (DESIGN 6.1)."""
    return bool(diff["added"] or diff["changed"])
