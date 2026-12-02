"""Statements with stable identifiers (STACK 4.4)."""

import pytest

from pallas import documents
from pallas.model import PallasError

TEXT = """# Access Policy

Some words of introduction that are not a statement.

[S-ACC-001] Access to production requires
multi-factor authentication.

- [S-ACC-002] Access is reviewed every quarter.
- [S] Shared accounts are not used.
- An ordinary bullet.

```
[S] This is inside a code block and is not a statement.
```

1. [S] Leavers lose access within one day.

## Next section
"""


def test_statements_are_found_with_their_words_and_place():
    found = documents.parse(TEXT)
    assert [(s.id, s.text) for s in found] == [
        ("stm_ACC_001", "Access to production requires multi-factor authentication."),
        ("stm_ACC_002", "Access is reviewed every quarter."),
        (None, "Shared accounts are not used."),
        (None, "Leavers lose access within one day."),
    ]
    assert TEXT.splitlines()[found[2].line].startswith("- [S] Shared")


def test_new_statements_are_numbered_from_the_next_unused_number():
    text, statements, nxt = documents.number(TEXT, "ACC", 5)
    assert nxt == 7 and list(statements) == [
        "stm_ACC_001",
        "stm_ACC_002",
        "stm_ACC_005",
        "stm_ACC_006",
    ]
    assert "- [S-ACC-005] Shared accounts are not used." in text
    assert "1. [S-ACC-006] Leavers lose access" in text
    assert "[S] This is inside a code block" in text  # left alone
    # Numbering again changes nothing.
    assert documents.number(text, "ACC", nxt) == (text, statements, nxt)


def test_the_same_text_always_gives_the_same_statements():
    assert documents.parse(TEXT) == documents.parse(TEXT)


@pytest.mark.parametrize(
    "line, why",
    [
        ("[S-ACC-001] Said twice.", "twice"),
        ("[S-NET-001] From elsewhere.", "another document"),
        ("[S-ACC-009] Made up.", "never issued"),
        ("[S-ACC-003] Brought back.", "not reused"),
    ],
)
def test_a_draft_that_would_break_the_identifiers_is_refused(line, why):
    with pytest.raises(PallasError, match=why):
        documents.check(TEXT + "\n" + line + "\n", "ACC", 5, {"stm_ACC_003"})
    assert len(documents.check(TEXT, "ACC", 5, {"stm_ACC_003"})) == 4


def test_versions_are_compared_by_identifier_not_by_position():
    before = {"stm_ACC_001": "A.", "stm_ACC_002": "B.", "stm_ACC_003": "C."}
    after = documents.parse("[S-ACC-003] C.\n\n[S-ACC-001] A, reworded.\n\n[S] D.\n")
    diff = documents.compare(before, after)
    assert [c["id"] for c in diff["changed"]] == ["stm_ACC_001"]
    assert [a["text"] for a in diff["added"]] == ["D."]
    assert [r["id"] for r in diff["removed"]] == ["stm_ACC_002"]
    assert diff["unchanged"] == 1 and documents.asks_again(diff)


def test_only_adding_or_changing_a_statement_asks_people_again():
    before = {"stm_ACC_001": "A.", "stm_ACC_002": "B."}
    assert not documents.asks_again(documents.compare(before, {"stm_ACC_001": "A."}))
    assert not documents.asks_again(documents.compare(before, dict(before)))
    assert documents.asks_again(documents.compare(before, before | {"stm_ACC_003": "C."}))


def test_how_an_identifier_is_written():
    assert documents.display("stm_ACC_014") == "[S-ACC-014]"
    assert documents.statement_id("ACC", 14) == "stm_ACC_014"
