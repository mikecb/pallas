"""Turning a publisher's catalog into requirements (DESIGN 4.1, STACK 6.2)."""

import json

import pytest

from pallas import catalog, oscal
from pallas.catalog import Licence
from pallas.model import PallasError
from tests.oscal_fixture import catalog as fixture
from tests.oscal_fixture import other

OPEN = Licence(name="Public domain")
CLOSED = Licence(name="All rights reserved", store_text=False)


def reqs(licence=OPEN, **changes):
    return catalog.requirements(oscal.parse_catalog(fixture(**changes)), "src_ex_1.0", licence)[0]


def outline(found: dict, ids: list[str]) -> list[tuple[str, str]]:
    return [
        pair
        for i in ids
        for pair in [(found[i]["ref"], found[i]["level"]), *outline(found, found[i]["children"])]
    ]


def test_every_group_and_control_becomes_a_requirement_in_document_order():
    found, roots = catalog.requirements(oscal.parse_catalog(fixture()), "src_ex_1.0", OPEN)
    assert outline(found, roots) == [
        ("AC", "group"),
        ("AC-1", "control"),
        ("AC-1(1)", "control"),
        ("AC-1(2)", "control"),
        ("AC-2", "control"),
    ]
    assert found["req_ex_1.0_ac-1.1"]["parent_id"] == "req_ex_1.0_ac-1"
    assert found["req_ex_1.0_ac-1"]["parent_id"] == "req_ex_1.0_ac"
    assert found["req_ex_1.0_ac"]["parent_id"] is None


def test_the_reference_is_the_label_the_publisher_prints():
    assert reqs()["req_ex_1.0_ac-1"]["ref"] == "AC-1"  # not the zero-padded AC-01


def test_the_statement_reads_as_published_with_its_parameters_shown():
    assert reqs()["req_ex_1.0_ac-1"]["text"] == (
        "a. Require approval by [Assignment: personnel or roles] for new accounts;\n"
        "b. Review accounts:\n"
        "  1. [Selection (one or more): weekly; [Assignment: another period]]."
    )
    assert reqs()["req_ex_1.0_ac-1"]["guidance"].startswith("Accounts include")


def test_links_to_other_controls_are_kept_and_other_links_dropped():
    found = reqs()
    assert found["req_ex_1.0_ac-1"]["related"] == ["req_ex_1.0_ac-2"]
    withdrawn = found["req_ex_1.0_ac-1.2"]
    assert withdrawn["withdrawn"] and withdrawn["text"] is None
    assert withdrawn["incorporated_into"] == ["req_ex_1.0_ac-1"]


def test_text_the_licence_does_not_allow_is_not_kept():
    found = reqs(CLOSED)
    q = found["req_ex_1.0_ac-1"]
    assert q["text"] is None and q["guidance"] is None and q["text_withheld"]
    assert q["title"] == "Account Management" and q["ref"] == "AC-1"
    assert "approval" not in json.dumps(found)


def test_the_same_file_always_gives_the_same_records():
    assert reqs() == reqs()


def test_an_unknown_parameter_does_not_break_the_text():
    def edit(c):
        c["groups"][0]["controls"][1]["parts"][0]["prose"] = "Do {{ insert: param, nope }}."

    assert reqs(edit=edit)["req_ex_1.0_ac-2"]["text"] == (
        "Do [Assignment: organization-defined value]."
    )


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b'{"catalog": {}}',
        b'{"profile": {"uuid": "x"}}',
        json.dumps({"catalog": {"uuid": "not-a-uuid", "metadata": {}}}).encode(),
    ],
)
def test_a_file_that_is_not_a_valid_oscal_catalog_is_refused(content):
    with pytest.raises(PallasError) as e:
        oscal.parse_catalog(content)
    assert e.value.code == "invalid_input"


def test_identifiers_are_stable_and_readable():
    assert catalog.source_id("NIST CSF", "2.0") == "src_nist_csf_2.0"
    assert catalog.requirement_id("src_nist_csf_2.0", "GV.OC-01") == "req_nist_csf_2.0_gv.oc-01"


def test_dropping_one_requirement_changes_only_its_parent():
    def edit(c):
        del c["groups"][0]["controls"][0]["controls"][0]

    before, after = reqs(), reqs(edit=edit)
    assert {i for i in after if after[i] != before[i]} == {"req_ex_1.0_ac-1"}


def test_every_printed_form_of_a_reference_is_kept():
    assert reqs()["req_ex_1.0_ac-1"]["alt_refs"] == ["AC-01", "AC-1"]


def test_links_written_the_other_way_are_read_too():
    # Underscores in the relation, and no # before the target.
    found, _ = catalog.requirements(oscal.parse_catalog(other()), "src_b_3", OPEN)
    dropped = found["req_b_3_id.am-09"]
    assert dropped["withdrawn"] and dropped["incorporated_into"] == ["req_b_3_id.am-01"]
