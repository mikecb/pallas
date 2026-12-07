"""Importing a watched publisher's source and crosswalk through the tool
interface (STACK 17): Pallas fetches the file, from the watch list only."""

import json

import pytest

from pallas import fetching
from pallas.catalog import Licence
from pallas.model import PallasError, Principal
from pallas.tools import build_server
from tests.conftest import agent, person
from tests.oscal_fixture import catalog as fixture
from tests.oscal_fixture import other
from tests.test_tools import refused, tool

PAGE = "https://pages.example.org/catalogs/example.json"
OTHER = "https://pages.example.org/catalogs/outcomes.json"
XW_URL = "https://pages.example.org/crosswalks/outcomes-to-example.json"
FILES = {
    PAGE: fixture(),
    OTHER: other(),
    XW_URL: json.dumps(
        {
            "name": "Outcomes to Example",
            "version": "1",
            "publisher": "Example Org",
            "links": [{"from_ref": "ID.AM-02", "to_ref": "AC-2"}],
        }
    ).encode(),
}


@pytest.fixture
def fetched(monkeypatch):
    got: list[str] = []

    def fake(url: str) -> bytes:
        got.append(url)
        if url not in FILES:
            raise PallasError("conflict", f"could not fetch {url}")
        return FILES[url]

    monkeypatch.setattr(fetching, "download", fake)
    return got


@pytest.fixture
def watched(service, fetched):
    service.add_watch(
        person("gia"),
        name="Example Catalog",
        publisher="Example Org",
        url=PAGE,
        source_key="example",
        rationale="The publisher's own file",
        idempotency_key="w1",
    )
    return service


def importing(service, who="gia", **kw):
    args = {
        "licence": Licence(name="Public domain"),
        "rationale": "New version",
        "idempotency_key": "i1",
        "fetch": lambda url: FILES[url],
    } | kw
    return service.import_watched_source(agent(who), "wat_example_catalog", **args)


def test_an_agent_imports_a_watched_source_as_its_publisher_publishes_it(watched):
    result = importing(watched)
    assert result["source_id"] == "src_example_1.0" and result["new_version"]
    assert (result["publisher"], result["origin"]) == ("Example Org", PAGE)
    source = watched.get_source("src_example_1.0")
    assert source["publisher"] == "Example Org" and source["state"] == "ingested"
    [entry] = [e for e in watched.store.entries() if e.type == "source_ingested"]
    assert entry.principal == "gia" and not entry.payload.get("adopted")
    # Again with the same key: the first result, and nothing new recorded.
    assert importing(watched)["source_id"] == "src_example_1.0"
    assert len([e for e in watched.store.entries() if e.type == "source_ingested"]) == 1


def test_a_dry_run_says_what_would_come_in_and_writes_nothing(watched):
    before = len(watched.store.entries())
    seen = importing(watched, dry_run=True)
    assert seen["dry_run"] and seen["new_version"] and seen["source_id"] == "src_example_1.0"
    assert seen["requirements"] == seen["added"] > 0 and seen["removed"] == 0
    assert len(watched.store.entries()) == before
    importing(watched)
    again = importing(watched, dry_run=True)
    assert not again["new_version"] and again["added"] == again["changed"] == 0


def test_only_the_watched_publishers_host_is_fetched(watched):
    importing(watched, url=OTHER, key="outcomes", name="Outcomes")  # same host: fine
    for url in (
        "https://elsewhere.example.net/catalogs/example.json",
        "http://pages.example.org/catalogs/example.json",
        "https://pages.example.org:8443/catalogs/example.json",
    ):
        with pytest.raises(PallasError) as e:
            importing(watched, url=url, idempotency_key=url, fetch=pytest.fail)
        assert e.value.code == "invalid_input" and e.value.field == "url"
    with pytest.raises(PallasError, match="no watch"):
        watched.import_watched_source(
            agent("gia"),
            "wat_nothing",
            licence=Licence(name="x"),
            rationale="r",
            idempotency_key="k",
        )


def test_only_the_governance_function_imports(watched):
    with pytest.raises(PallasError) as e:
        importing(watched, who="dana", fetch=pytest.fail)
    assert e.value.code == "not_permitted_for_tier"


def test_the_tools_import_a_source_seed_controls_and_a_crosswalk(watched, fetched):
    watched.add_watch(
        person("gia"),
        name="Outcomes crosswalk",
        publisher="Example Org",
        url=XW_URL,
        source_key=None,
        rationale="The publisher's crosswalk",
        idempotency_key="w2",
    )
    gia, dana = (build_server(watched, Principal(id=w)) for w in ("gia", "dana"))
    args = {"licence": "Public domain", "rationale": "r"}
    got = tool(gia, "import_source", watch_id="wat_example_catalog", idempotency_key="a", **args)
    assert got["source_id"] == "src_example_1.0"
    got = tool(
        gia,
        "import_source",
        watch_id="wat_example_catalog",
        url=OTHER,
        key="outcomes",
        idempotency_key="b",
        **args,
    )
    assert got["source_id"] == "src_outcomes_3" and fetched == [PAGE, OTHER]
    refused(
        dana,
        "import_source",
        "not_permitted_for_tier",
        watch_id="wat_example_catalog",
        idempotency_key="c",
        **args,
    )

    seeded = tool(
        gia, "seed_controls", source_id="src_example_1.0", rationale="r", idempotency_key="s"
    )
    assert seeded["common_controls_added"] > 0
    xw = tool(
        gia,
        "import_crosswalk",
        watch_id="wat_outcomes_crosswalk",
        from_source="src_outcomes_3",
        to_source="src_example_1.0",
        rationale="Published",
        idempotency_key="x",
    )
    assert xw["links"] == 1 and xw["mappings_added"] == 1 and xw["origin"] == XW_URL
    refused(
        gia,
        "import_crosswalk",
        "invalid_input",
        watch_id="wat_outcomes_crosswalk",
        from_source="src_outcomes_3",
        to_source="src_example_1.0",
        format="nist-csf2-xlsx",
        rationale="r",
        idempotency_key="y",
    )


def test_a_download_is_whole_or_refused(monkeypatch):
    with pytest.raises(PallasError, match="https"):
        fetching.download("http://example.org/x.json")

    class Big:
        status = 200

        def read(self, n):
            return b"x" * n

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(fetching.httpsafe, "urlopen", lambda *a, **k: Big())
    with pytest.raises(PallasError, match="larger than"):
        fetching.download("https://example.org/x.json")
