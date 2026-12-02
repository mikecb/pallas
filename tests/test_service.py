"""Set-up, roles, and ingesting sources (DESIGN 4.1, 7.3)."""

import os
from datetime import timedelta
from pathlib import Path

import pytest

from pallas.catalog import Licence
from pallas.model import PallasError
from pallas.service import Service
from tests.conftest import agent, person
from tests.oscal_fixture import catalog as fixture

OPEN = Licence(name="Public domain")


def ingest(service, content=None, who=None, key="k1", **kw):
    args = {
        "key": "example",
        "name": "Example Catalog",
        "publisher": "Example Org",
        "licence": OPEN,
        "origin": "https://example.org/catalog.json",
        "rationale": "test",
        "idempotency_key": key,
    } | kw
    return service.import_oscal_catalog(who or agent("gia"), content or fixture(), **args)


def refused(code: str):
    return pytest.raises(PallasError, check=lambda e: e.code == code)


# --- set-up and roles ------------------------------------------------------------


def test_set_up_happens_once_and_by_a_person(store):
    s = Service(store)
    with refused("not_permitted_for_tier"):
        s.bootstrap(agent("gia"), "gia")
    s.bootstrap(person("gia"), "gia")
    with refused("conflict"):
        s.bootstrap(person("mallory"), "mallory")
    assert s.whoami(agent("gia"))["roles"] == ["governance"]


def test_only_a_person_in_the_governance_function_grants_roles(service):
    with refused("not_permitted_for_tier"):
        service.grant_role(agent("gia"), "ana", "audit", "r", "g1")
    with refused("not_permitted_for_tier"):
        service.grant_role(person("ana"), "ana", "governance", "r", "g2")
    with refused("invalid_input"):
        service.grant_role(person("gia"), "ana", "emperor", "r", "g3")
    service.grant_role(person("gia"), "ana", "audit", "Joins internal audit", "g4")
    assert service.whoami(agent("ana"))["roles"] == ["audit"]


# --- ingesting a source ----------------------------------------------------------


def test_ingesting_a_catalog_makes_a_source_and_its_requirements(service):
    result = ingest(service)
    assert result["source_id"] == "src_example_1.0" and result["new_version"]
    assert (result["added"], result["changed"], result["removed"]) == (5, 0, 0)

    [listed] = service.list_sources()
    assert listed["state"] == "ingested" and listed["requirements"] == 4

    source = service.get_source("src_example_1.0")
    assert source["counts"] == {"groups": 1, "requirements": 4, "withdrawn": 1}
    assert [o["ref"] for o in source["outline"]] == ["AC", "AC-1", "AC-1(1)", "AC-1(2)", "AC-2"]

    q = service.get_requirement("req_example_1.0_ac-1")
    assert q["source"] == {"id": "src_example_1.0", "name": "Example Catalog", "version": "1.0"}
    assert q["untrusted_text"].startswith("a. Require approval by [Assignment: personnel")
    assert [c["ref"] for c in q["children"]] == ["AC-1(1)", "AC-1(2)"]
    assert service.verify()["consistent"]


def test_the_file_is_kept_whole_and_the_source_says_which(service):
    content = fixture()
    result = ingest(service, content)
    assert service.store.get_material(result["material"]) == content
    assert service.get_source(result["source_id"])["material"] == result["material"]


def test_ingesting_is_for_the_governance_function(service):
    with refused("not_permitted_for_tier"):
        ingest(service, who=agent("someone"))
    assert service.list_sources() == []


def test_ingesting_does_not_adopt(service):
    ingest(service)
    assert service.get_source("src_example_1.0")["state"] == "ingested"


def test_repeating_a_call_returns_the_first_result_and_records_nothing(service):
    first = ingest(service)
    before = len(service.store.entries())
    assert ingest(service) == {k: v for k, v in first.items() if k != "ledger_ref"}
    assert len(service.store.entries()) == before


def test_the_same_file_again_under_a_new_key_changes_nothing(service):
    ingest(service)
    before = len(service.store.entries())
    again = ingest(service, key="k2")
    assert (again["added"], again["changed"], again["removed"], again["unchanged"]) == (0, 0, 0, 5)
    assert again["ledger_ref"] == [] and len(service.store.entries()) == before


def test_a_reissue_of_the_same_version_records_only_what_differs(service):
    first = ingest(service)

    def edit(c):
        controls = c["groups"][0]["controls"]
        controls[1]["parts"][0]["prose"] = "Allow only the access a task needs, and review it."
        del controls[0]["controls"][0]  # AC-1(1) is dropped
        controls.append({"id": "ac-3", "title": "Session Lock"})

    second = ingest(service, fixture(edit=edit), key="k2")
    assert not second["new_version"]
    # Changed: AC-2's words, AC-1's list of enhancements, and the family's list of controls.
    assert (second["added"], second["changed"], second["removed"]) == (1, 3, 1)

    assert service.get_requirement("req_example_1.0_ac-2")["untrusted_text"].endswith("review it.")
    with refused("not_found"):
        service.get_requirement("req_example_1.0_ac-1.1")

    # What was held before the reissue is still there to be read.
    [entry] = [e for e in service.store.entries() if e.id == first["ledger_ref"][0]]
    then = entry.recorded_at + timedelta(seconds=1)
    assert service.get_requirement("req_example_1.0_ac-1.1", known_at=then)["ref"] == "AC-1(1)"
    old = service.get_requirement("req_example_1.0_ac-2", known_at=then)
    assert old["untrusted_text"] == "Allow only the access a task needs."
    assert len(service.get_source("src_example_1.0", known_at=then)["outline"]) == 5
    assert service.verify()["consistent"]


def test_a_new_version_is_ingested_beside_the_old_one(service):
    ingest(service)
    second = ingest(service, fixture(version="2.0"), key="k2")
    assert second["source_id"] == "src_example_2.0" and second["new_version"]
    assert [s["version"] for s in service.list_sources()] == ["1.0", "2.0"]
    assert service.get_requirement("req_example_1.0_ac-2")["source"]["version"] == "1.0"
    assert service.get_requirement("req_example_2.0_ac-2")["source"]["version"] == "2.0"


def test_the_publications_version_can_differ_from_the_files(service):
    result = ingest(service, version="2024")
    source = service.get_source("src_example_2024")
    assert result["version"] == "2024" and source["content_version"] == "1.0"


def test_licensed_text_is_withheld_but_the_outline_is_kept(service):
    ingest(service, licence=Licence(name="All rights reserved", store_text=False))
    q = service.get_requirement("req_example_1.0_ac-1")
    assert q["text_withheld"] and q["untrusted_text"] is None and q["untrusted_guidance"] is None
    assert q["title"] == "Account Management"
    assert service.list_sources()[0]["text_stored"] is False


def test_a_bad_file_is_refused_and_leaves_nothing(service):
    before = len(service.store.entries())
    with refused("invalid_input"):
        ingest(service, b'{"catalog": {"uuid": "x"}}')
    with refused("invalid_input"):
        ingest(service, rationale="  ")
    assert len(service.store.entries()) == before and service.list_sources() == []


def test_nothing_is_reported_for_what_does_not_exist(service):
    with refused("not_found"):
        service.get_source("src_missing")
    with refused("not_found"):
        service.get_requirement("req_missing")


# --- the publishers' own files -----------------------------------------------------

OSCAL_DIR = os.environ.get("PALLAS_OSCAL_DIR")


@pytest.mark.skipif(not OSCAL_DIR, reason="set PALLAS_OSCAL_DIR to a folder of NIST's catalogs")
def test_nists_own_catalogs_ingest_cleanly(service):
    folder = Path(OSCAL_DIR)
    sp = service.import_oscal_catalog(
        agent("gia"),
        (folder / "NIST_SP-800-53_rev5_catalog.json").read_bytes(),
        key="nist_sp800_53",
        name="NIST SP 800-53",
        publisher="NIST",
        licence=OPEN,
        origin="test",
        rationale="test",
        idempotency_key="a",
    )
    assert sp["requirements"] > 1000
    csf = service.import_oscal_catalog(
        agent("gia"),
        (folder / "NIST_CSF_v2.0_catalog.json").read_bytes(),
        key="nist_csf",
        name="NIST Cybersecurity Framework",
        publisher="NIST",
        licence=OPEN,
        origin="test",
        rationale="test",
        idempotency_key="b",
        version="2.0",
    )
    assert csf["source_id"] == "src_nist_csf_2.0"
    ac2 = service.get_requirement(f"req_{sp['source_id'].removeprefix('src_')}_ac-2")
    assert "{{" not in ac2["untrusted_text"] and "[Assignment:" in ac2["untrusted_text"]
    assert service.get_requirement("req_nist_csf_2.0_gv.oc-01")["untrusted_text"]
    assert service.verify()["consistent"]
