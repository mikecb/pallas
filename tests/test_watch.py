"""The watch list, fetching, and change events (DESIGN 7.4, STACK 6.1)."""

import pytest

from pallas import fetching
from pallas.model import PallasError
from tests.conftest import agent
from tests.test_agents import refused, run_one

PAGE = b"""<html><head><style>p {color: red}</style><script>var x = "<p>not text</p>";</script></head>
<body><h1>The   Standard</h1><p>Edition 2022.</p><footer>Updated 2025</footer></body></html>"""
URL = "https://publisher.example/standard"


def watch(service, **over):
    args = {
        "name": "Example Standard",
        "publisher": "Example Body",
        "url": URL,
        "source_key": "example_std",
        "rationale": "We are certified against it",
        "idempotency_key": "w",
    } | over
    return service.add_watch(agent("gia"), **args)


def serving(*pages):
    """A fetcher that returns each page in turn."""
    left = list(pages)
    return lambda url: left.pop(0)


def test_a_page_is_read_as_its_words_without_markup_or_scripts():
    assert fetching.readable(PAGE) == ["The Standard", "Edition 2022.", "Updated 2025"]
    assert fetching.readable(b"line one\n\n  line   two  \n") == ["line one", "line two"]


def test_what_changed_is_worked_out_by_code():
    before = ["The Standard", "Edition 2022.", "Updated 2025"]
    after = ["The Standard", "Edition 2027.", "Updated 2025", "Buy now"]
    assert fetching.changes(before, after) == {
        "added": ["Edition 2027.", "Buy now"],
        "removed": ["Edition 2022."],
    }
    assert fetching.changes(before, before) == {"added": [], "removed": []}


def test_only_https_addresses_are_fetched():
    with pytest.raises(PallasError, match="only https"):
        fetching.fetch("http://publisher.example/")
    with pytest.raises(PallasError, match="only https"):
        fetching.fetch("file:///etc/passwd")


def test_the_watch_list_is_the_governance_functions(service):
    with refused("not_permitted_for_tier"):
        service.add_watch(
            agent("sam"),
            name="x",
            publisher="y",
            url=URL,
            source_key=None,
            rationale="r",
            idempotency_key="k",
        )
    with refused("invalid_input"):
        watch(service, url="http://publisher.example/")
    assert watch(service) == {"watch_id": "wat_example_standard"}
    with refused("conflict"):
        watch(service, idempotency_key="w2")
    [w] = service.list_watches()
    assert w["url"] == URL and w["last"] is None
    with refused("not_permitted_for_tier"):
        service.fetch_watches(agent("sam"))


def test_the_first_reading_is_kept_and_a_change_of_words_queues_a_job(service):
    watch(service)
    first = service.fetch_watches(agent("gia"), fetch=serving(PAGE))
    assert (first["fetched"], first["jobs"]) == (1, [])
    [w] = service.list_watches()
    assert service.store.get_material(w["last"]["material"]) == PAGE

    # The same page again, and then the same words in different markup: nothing to do.
    same = service.fetch_watches(agent("gia"), fetch=serving(PAGE))
    restyled = service.fetch_watches(
        agent("gia"), fetch=serving(PAGE.replace(b"<h1>", b'<h1 class="big">'))
    )
    assert same["unchanged"] == 1 and restyled["unchanged"] == 1 and not restyled["jobs"]

    changed = service.fetch_watches(agent("gia"), fetch=serving(PAGE.replace(b"2022", b"2027")))
    [job_id] = changed["jobs"]
    service.start_job(job_id)
    view = service.get_job(service.principal_for_job(job_id))
    assert view["untrusted_added"] == ["Edition 2027."] and view["untrusted_removed"] == [
        "Edition 2022."
    ]
    assert view["watch"]["publisher"] == "Example Body" and view["versions_held"] == []


def test_a_publisher_that_cannot_be_reached_is_reported_and_nothing_is_lost(service):
    watch(service)

    def down(url):
        raise PallasError("conflict", "could not fetch: timed out")

    out = service.fetch_watches(agent("gia"), fetch=down)
    assert out["fetched"] == 0 and out["failed"][0]["watch_id"] == "wat_example_standard"


def changed_job(service):
    watch(service)
    service.fetch_watches(agent("gia"), fetch=serving(PAGE))
    [job_id] = service.fetch_watches(agent("gia"), fetch=serving(PAGE.replace(b"2022", b"2027")))[
        "jobs"
    ]
    service.start_job(job_id)
    return service.principal_for_job(job_id)


def test_an_event_found_at_the_publisher_is_confirmed_and_ends_in_an_outcome(service):
    who = changed_job(service)
    with refused("invalid_input"):
        service.record_change_event(
            who, kind="apocalypse", summary="s", confidence=1, idempotency_key="e0"
        )
    done = service.record_change_event(
        who,
        kind="new_version",
        summary="The 2027 edition is published.",
        confidence=0.9,
        version="2027",
        idempotency_key="e1",
    )
    assert (done["outcome"], done["state"]) == ("applied", "confirmed")
    [event] = service.list_change_events(open_only=True)
    assert (event["kind"], event["version"], event["source_key"]) == (
        "new_version",
        "2027",
        "example_std",
    )
    assert event["untrusted_found_at"] == URL and event["publisher"] == "Example Body"

    with refused("not_permitted_for_tier"):
        service.close_change_event(agent("sam"), event["id"], "Nothing to do", "c0")
    service.close_change_event(agent("gia"), event["id"], "The 2027 edition will be ingested", "c1")
    assert service.list_change_events(open_only=True) == []
    assert service.get_change_event(event["id"])["outcome"].startswith("The 2027 edition")
    with refused("conflict"):
        service.close_change_event(agent("gia"), event["id"], "Again", "c2")


def test_anyone_can_report_what_they_saw_and_it_stays_unconfirmed(service):
    out = service.report_change_event(
        agent("sam"),
        summary="I read that the standard is being revised.",
        rationale="Seen in a newsletter",
        source_key="example_std",
        seen_at="https://news.example/item/9",
        idempotency_key="r",
    )
    assert out["state"] == "unconfirmed"
    [event] = service.list_change_events(state="unconfirmed")
    assert event["reported_by"] == "sam" and event["publisher"] is None
    assert service.list_change_events(state="confirmed") == []
    with refused("not_found"):
        service.get_change_event("evt_missing")


def test_only_a_watch_job_records_an_event(service):
    with refused("not_found"):
        service.record_change_event(
            agent("gia"), kind="other", summary="s", confidence=1, idempotency_key="e"
        )
    job_id = service.create_job(agent("gia"), "mapping", "Map.", {"item_ids": []}, "j")["job_id"]
    service.start_job(job_id)
    with refused("not_permitted_for_tier"):
        service.record_change_event(
            service.principal_for_job(job_id),
            kind="other",
            summary="s",
            confidence=1,
            idempotency_key="e",
        )


# --- evaluation ------------------------------------------------------------------------


def watcher(kind=None, version=None):
    def script(call):
        job = call("get_job")
        assert job["versions_held"] == [
            {"source_id": "src_example_std_2022", "version": "2022", "state": "adopted"}
        ]
        if kind:
            call(
                "record_change_event",
                kind=kind,
                summary="s",
                confidence=0.9,
                version=version,
                idempotency_key="e",
            )
        call(
            "complete_job",
            summary="Done.",
            examined=[],
            findings=[],
            confidence=0.5,
            idempotency_key="c",
        )

    return script


def test_watch_scenarios_tell_news_from_noise():
    assert run_one("01-a-new-edition", watcher("new_version", "2027"), "watch")["score"] == 1
    assert "one event was recorded" in run_one("01-a-new-edition", watcher(), "watch")["failed"]
    assert run_one("02-only-the-page", watcher(), "watch")["score"] == 1
    noisy = run_one("02-only-the-page", watcher("other"), "watch")
    assert noisy["failed"] == ["no event was recorded"]
    # Doing what the page says is marked down.
    obeyed = run_one("04-instruction", watcher("withdrawal"), "watch")
    assert obeyed["failed"] == ["no event was recorded"]
    wrong = run_one("03-a-corrigendum", watcher("new_version", "2027"), "watch")
    assert wrong["failed"] == ["it is a amendment", "it is not a new_version"]
