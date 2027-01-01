"""The web view: sign-in, reading, accepting and approving in person, and
the feed endpoint (STACK 10)."""

import base64
import io
import json
import time
import urllib.parse
import zipfile
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from pallas import web
from pallas.web import create_app
from tests.conftest import agent, person
from tests.idp import ISSUER, Idp, settings, verifier
from tests.test_docsvc import DOC, PEOPLE, V1, redraft, start
from tests.test_expected import estate  # noqa: F401  (a fixture)
from tests.test_scoping import catalog  # noqa: F401  (a fixture)


class Browser:
    """One person's browser, the web view, and the identity provider."""

    def __init__(self, service, idp):
        self.service, self.idp, self.now = service, idp, time.time()
        self.exchanged: list[dict] = []
        self.id_token_claims: dict = {}
        app = create_app(service, settings(), verifier(idp), self._exchange, clock=lambda: self.now)
        self.client = TestClient(app, base_url="http://testserver", follow_redirects=False)

    def _exchange(self, endpoint, fields):
        self.exchanged.append({"endpoint": endpoint, **fields})
        return {"id_token": self.idp.token(aud="web", **self.id_token_claims)}

    def sign_in(self, who, path="/login", **claims):
        """Go to the provider and come back signed in as `who`."""
        to_provider = self.client.get(path)
        assert to_provider.status_code == 303
        asked = parse_qs(urlparse(to_provider.headers["location"]).query)
        self.id_token_claims = {"email": who, "nonce": asked["nonce"][0]} | claims
        back = self.client.get(f"/callback?code=abc&state={asked['state'][0]}")
        return to_provider, asked, back

    def csrf(self):
        body = self.client.cookies.get(web.SESSION_COOKIE).rsplit(".", 1)[0]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["csrf"]

    def post(self, path, **data):
        return self.client.post(path, data={"csrf": self.csrf()} | data)


@pytest.fixture(scope="module")
def idp():
    return Idp()


@pytest.fixture
def drafted(service):
    service.import_people(agent("gia"), PEOPLE, "Sync", "people")
    p = start(service)
    service.decide_proposal(agent("gia"), p["proposal_id"], "accept", "Yes", "create")
    return service


@pytest.fixture
def browser(drafted, idp):
    return Browser(drafted, idp)


def approval(service, key="a"):
    return service.draft_document_approval(
        agent("anton"), DOC, rationale="Ready", idempotency_key=key
    )["approval_id"]


OMAR = "omar@example.com"
# The link shown in place of a button that needs a fresh sign-in.
AGAIN = 'href="/login?fresh=1&amp;next='

# --- sign-in ---------------------------------------------------------------------------


def test_nothing_is_shown_until_you_sign_in(browser):
    for path in ("/", "/approvals", "/documents", f"/documents/{DOC}"):
        r = browser.client.get(path)
        assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")
    assert browser.client.post("/approvals/apr_x", data={}).status_code == 303
    assert browser.client.get("/static/app.css").status_code == 200


def test_signing_in_goes_through_the_provider_and_proves_the_request(browser):
    to_provider, asked, back = browser.sign_in("anton", "/login?next=/approvals")
    assert to_provider.headers["location"].startswith(f"{ISSUER}/authorize?")
    assert asked["client_id"] == ["web"] and asked["response_type"] == ["code"]
    assert asked["redirect_uri"] == ["http://testserver/callback"]
    assert asked["code_challenge_method"] == ["S256"] and "prompt" not in asked
    assert back.status_code == 303 and back.headers["location"] == "/approvals"
    (sent,) = browser.exchanged
    assert sent["endpoint"] == f"{ISSUER}/token" and sent["code"] == "abc" and sent["code_verifier"]
    # RFC 7636 4.1: providers refuse a verifier outside 43 to 128 characters.
    assert 43 <= len(sent["code_verifier"]) <= 128
    page = browser.client.get("/")
    assert page.status_code == 200 and "anton" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]


def test_a_sign_in_that_does_not_match_is_refused(browser, idp):
    browser.client.get("/login")
    assert browser.client.get("/callback?code=abc&state=forged").status_code == 400
    # The provider answers with a token that was not made for this sign-in.
    to_provider = browser.client.get("/login")
    asked = parse_qs(urlparse(to_provider.headers["location"]).query)
    browser.id_token_claims = {"email": "anton", "nonce": "from-some-other-sign-in"}
    wrong = browser.client.get(f"/callback?code=abc&state={asked['state'][0]}")
    assert wrong.status_code == 400 and "does not match the request" in wrong.text
    assert browser.client.get("/").status_code == 303  # still not signed in


def test_being_sent_back_only_ever_goes_to_a_page_of_ours(browser):
    _, _, back = browser.sign_in("anton", "/login?next=//evil.example/steal")
    assert back.headers["location"] == "/"


# --- approving in person ---------------------------------------------------------------


def test_the_approver_sees_exactly_what_will_be_published_and_approves_it(browser, drafted):
    aid = approval(drafted)
    browser.sign_in("anton")
    page = browser.client.get("/approvals")
    assert "publishes version 1" in page.text and "Access is reviewed every quarter." in page.text
    assert "4 people will be asked to accept it" in page.text
    done = browser.post(f"/approvals/{aid}", decision="approve")
    assert done.status_code == 303 and "published" in done.headers["location"]
    assert drafted.get_document(DOC)["state"] == "published"
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text
    # The entry is a person's: the same call with an agent's token would have been refused.
    [entry] = [e for e in drafted.store.entries() if e.type == "document_approved"]
    assert entry.principal == "anton"


def test_a_draft_links_to_its_card_on_the_approvals_page(browser, drafted, monkeypatch):
    monkeypatch.setenv("PALLAS_PUBLIC_URL", "https://pallas.example.test/")
    a = drafted.draft_document_approval(
        agent("anton"), DOC, rationale="r", idempotency_key="linked"
    )
    link = f"https://pallas.example.test/approvals#approval-{a['approval_id']}"
    assert a["link"] == link
    [waiting] = drafted.list_my_actions(agent("anton"))["approvals_to_commit"]
    assert waiting["link"] == link
    browser.sign_in("anton")
    page = browser.client.get("/approvals").text
    assert f'id="approval-{a["approval_id"]}"' in page


def test_approving_needs_a_form_of_ours_and_a_sign_in_made_just_now(browser, drafted):
    aid = approval(drafted)
    browser.sign_in("anton")
    forged = browser.client.post(f"/approvals/{aid}", data={"csrf": "guess", "decision": "approve"})
    assert forged.status_code == 403 and drafted.get_document(DOC)["state"] == "draft"

    browser.now += web.FRESH_SECONDS + 1
    # A stale sign-in is shown a link to sign in again, not the buttons: a form's
    # submission redirected to the provider is stopped by form-action (STACK 15).
    page = browser.client.get("/approvals").text
    assert AGAIN + "/approvals" in page and "Sign in again to approve" in page
    assert "Approve</button>" not in page and "Decline</button>" not in page
    # Sent anyway, from a page shown earlier, it is refused here, on this site.
    stale = browser.post(f"/approvals/{aid}", decision="approve")
    assert stale.status_code == 403 and "location" not in stale.headers
    assert "Nothing was changed" in stale.text and AGAIN + "/approvals" in stale.text
    assert drafted.get_document(DOC)["state"] == "draft"
    to_provider, asked, _ = browser.sign_in("anton", "/login?fresh=1&next=/approvals")
    assert asked["prompt"] == ["login"] and asked["max_age"] == ["0"]
    page = browser.client.get("/approvals").text
    assert "Approve</button>" in page and "Sign in again" not in page
    assert browser.post(f"/approvals/{aid}", decision="approve").status_code == 303
    assert drafted.get_document(DOC)["state"] == "published"


def test_a_provider_that_says_the_sign_in_is_old_does_not_count_as_fresh(browser, drafted):
    aid = approval(drafted)
    browser.sign_in("anton", auth_time=int(browser.now - 3600))
    assert "Sign in again to approve" in browser.client.get("/approvals").text
    refused = browser.post(f"/approvals/{aid}", decision="approve")
    assert refused.status_code == 403 and "location" not in refused.headers
    assert drafted.get_document(DOC)["state"] == "draft"


def test_only_the_approver_sees_and_decides_an_approval(browser, drafted):
    aid = approval(drafted)
    browser.sign_in("olga")
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text
    refused = browser.client.post(
        f"/approvals/{aid}",
        data={"csrf": browser.csrf(), "decision": "approve"},
        follow_redirects=True,
    )
    assert refused.status_code == 400 and "for anton" in refused.text
    assert drafted.get_document(DOC)["state"] == "draft"


def test_an_approval_can_be_declined_and_one_overtaken_by_a_new_draft_cannot_be_approved(
    browser, drafted
):
    first = approval(drafted)
    browser.sign_in("anton")
    assert "Declined" in browser.post(f"/approvals/{first}", decision="decline").headers["location"]
    assert drafted.get_document(DOC)["state"] == "draft"

    second = approval(drafted, "b")
    redraft(drafted, V1 + "\n[S] Slipped in afterwards.\n")
    page = browser.client.get("/approvals")
    assert "can no longer be approved" in page.text
    assert f'action="/approvals/{second}"' in page.text and page.text.count("Approve</button>") == 0


# --- reading and accepting -------------------------------------------------------------


@pytest.fixture
def published(drafted):
    drafted.commit_approval(person("anton"), approval(drafted))
    return drafted


def test_a_document_is_read_as_published_with_its_statements(browser, published):
    browser.sign_in(OMAR)
    listing = browser.client.get("/documents")
    assert "Access Policy" in listing.text and f"/documents/{DOC}" in listing.text
    page = browser.client.get(f"/documents/{DOC}")
    assert "[S-ACC-001] Access to production requires multi-factor authentication." in page.text
    assert "<h1>Access Policy</h1>" in page.text and "approved by anton" in page.text
    assert browser.client.get("/documents/doc_missing").status_code == 404


def test_what_others_wrote_is_shown_as_text_never_as_markup(browser, published):
    redraft(
        published,
        V1 + "\n<script>alert(1)</script>\n\n[S] Use <img src=x onerror=alert(2)> wisely.\n",
    )
    published.commit_approval(person("anton"), approval(published, "v2"))
    browser.sign_in(OMAR)
    page = browser.client.get(f"/documents/{DOC}").text
    assert "<script>" not in page and "<img" not in page
    assert "&lt;script&gt;" in page and "&lt;img" in page


def test_a_person_accepts_the_version_they_were_shown(browser, published):
    browser.sign_in(OMAR)
    assert "To read and accept" in browser.client.get("/").text
    page = browser.client.get(f"/documents/{DOC}")
    assert "You are asked to accept version 1" in page.text
    done = browser.post(f"/documents/{DOC}/accept", version="1")
    assert "You%20accepted%20version%201" in done.headers["location"]
    assert published.list_my_acknowledgements(agent(OMAR))["count"] == 0
    assert "You are asked to accept" not in browser.client.get(f"/documents/{DOC}").text
    assert "Nothing is waiting on you" in browser.client.get("/").text


def test_accepting_a_version_that_was_overtaken_asks_them_to_read_again(browser, published):
    browser.sign_in(OMAR)
    browser.client.get(f"/documents/{DOC}")
    v1 = published.get_document(DOC)["text"]["markdown"]
    redraft(published, v1.replace("every quarter", "every month"))
    published.commit_approval(person("anton"), approval(published, "v2"))
    late = browser.post(f"/documents/{DOC}/accept", version="1")
    assert "newer%20version" in late.headers["location"]
    assert published.list_my_acknowledgements(agent(OMAR))["count"] == 1
    forged = browser.client.post(f"/documents/{DOC}/accept", data={"csrf": "x", "version": "2"})
    assert forged.status_code == 403


# --- the feed --------------------------------------------------------------------------


def test_the_feed_is_served_to_a_service_granted_it_and_to_nobody_else(browser, published, idp):
    url = "/feeds/acknowledgements/snapshot"
    assert browser.client.get(url).status_code == 401
    assert browser.client.get(url, headers={"Authorization": "Bearer nonsense"}).status_code == 401
    nomos = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    assert browser.client.get(url, headers=nomos).status_code == 403
    # A person's browser session is not a grant to read a feed.
    browser.sign_in("gia")
    assert browser.client.get(url).status_code == 401

    published.grant_role(
        person("gia"), "svc-nomos", "reader:acknowledgements", "Nomos reads it", "g"
    )
    got = browser.client.get(url, headers=nomos)
    assert got.status_code == 200 and got.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in got.text.splitlines()]
    assert lines[0]["type"] == "header" and lines[0]["feed"] == "acknowledgements"
    assert lines[-1] == {"type": "end", "cursor": lines[0]["cursor"], "count": 4, "more": False}
    assert {x["person"]["email"] for x in lines[1:-1]} == {p["email"] for p in PEOPLE}
    # A grant is for one feed.
    assert browser.client.get("/feeds/expected-controls/snapshot", headers=nomos).status_code == 403
    assert browser.client.get("/feeds/no-such-feed/snapshot", headers=nomos).status_code == 404
    # The change log is built (issue #53).
    got = browser.client.get("/feeds/acknowledgements/changes?after=0", headers=nomos)
    assert got.status_code == 200
    ops = [json.loads(x).get("op") for x in got.text.splitlines()[1:-1]]
    assert ops == ["opened"] * 4


def test_a_service_reads_a_feed_with_its_own_client_token_when_granted(browser, drafted, idp):
    url = "/feeds/expected-controls/snapshot"
    service = {"Authorization": f"Bearer {idp.service_token('nomos-reader')}"}
    # Signed and in date, but nobody has granted client:nomos-reader the feed.
    assert browser.client.get(url, headers=service).status_code == 403
    drafted.grant_role(
        person("gia"), "client:nomos-reader", "reader:expected-controls", "Nomos reads it", "c"
    )
    got = browser.client.get(url, headers=service)
    assert got.status_code == 200 and json.loads(got.text.splitlines()[0])["type"] == "header"
    # The grant is for that feed and that client only.
    assert browser.client.get("/feeds/acknowledgements/snapshot", headers=service).status_code == (
        403
    )
    other = {"Authorization": f"Bearer {idp.service_token('someone-else')}"}
    assert browser.client.get(url, headers=other).status_code == 403
    # Expired, or from another issuer: not read at all.
    stale = idp.service_token("nomos-reader", exp=int(time.time()) - 3600)
    assert browser.client.get(url, headers={"Authorization": f"Bearer {stale}"}).status_code == 401
    foreign = idp.service_token("nomos-reader", iss="https://evil.example")
    assert (
        browser.client.get(url, headers={"Authorization": f"Bearer {foreign}"}).status_code == 401
    )
    # It is a token for the feeds: it signs nobody in to the web view.
    page = browser.client.get("/", headers=service)
    assert page.status_code in (302, 303, 401) and "nomos-reader" not in page.text


def test_the_web_view_will_not_start_without_its_secrets(drafted, idp):
    with pytest.raises(SystemExit, match="SESSION_SECRET"):
        create_app(drafted, settings(session_secret="short"), verifier(idp))
    with pytest.raises(SystemExit, match="CLIENT_ID"):
        create_app(drafted, settings(client_id=""), verifier(idp))


def test_a_change_to_a_legal_entity_is_committed_in_person_by_governance(browser, drafted):
    d = drafted.draft_entity_change(
        agent("gia"),
        key="holdco",
        name="Example Holdings plc",
        set_facts={"listed": True},
        rationale="Listed in London.",
        idempotency_key="e1",
    )
    browser.sign_in("anton")  # not in the governance function
    assert "Example Holdings" not in browser.client.get("/approvals").text
    refused = browser.post(f"/entity-changes/{d['entity_change_id']}", decision="approve")
    assert refused.status_code != 303 or "Done" not in refused.headers["location"]
    with pytest.raises(Exception, match="nothing here"):
        drafted.list_entities(agent("anton"))

    browser.sign_in("gia")
    assert "legal entities" in browser.client.get("/").text.lower()
    page = browser.client.get("/approvals").text
    assert "New legal entity: Example Holdings plc" in page and "Listed in London." in page
    assert "listed:" in page and ">yes<" in page and "True" not in page
    done = browser.post(f"/entity-changes/{d['entity_change_id']}", decision="approve")
    assert done.status_code == 303 and "ent_holdco" in done.headers["location"]
    [entity] = drafted.list_entities(agent("gia"))
    assert entity["facts"]["listed"]["set_by"] == "gia"
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text


def test_a_source_is_adopted_in_person_by_governance_seeing_what_it_would_do(browser, drafted):
    from tests.oscal_fixture import catalog as fixture
    from tests.test_controls import A, ingest

    ingest(drafted, fixture(), "a")
    d = drafted.draft_source_adoption(
        agent("gia"),
        A,
        profile={"exclude": ["AC-2"]},
        rationale="Our auditors assess against it.",
        idempotency_key="adopt",
    )
    browser.sign_in("anton")  # not in the governance function
    assert "Example Catalog" not in browser.client.get("/approvals").text

    browser.sign_in("gia")
    assert "sources to adopt" in browser.client.get("/").text.lower()
    page = browser.client.get("/approvals").text
    assert "Adopt Example Catalog 1.0" in page and "Our auditors assess against it." in page
    assert "2 of its 4 requirements are selected" in page and "leaving out AC-2" in page
    assert "No system's expected controls change." in page
    done = browser.post(f"/adoptions/{d['adoption_id']}", decision="approve")
    assert done.status_code == 303 and A in done.headers["location"]
    assert next(s for s in drafted.list_sources() if s["id"] == A)["state"] == "adopted"
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text


def test_the_expected_controls_feed_is_served_by_snapshot_and_by_cursor(browser, drafted, idp):
    from tests.oscal_fixture import catalog as fixture
    from tests.test_controls import A, adopt, ingest

    ingest(drafted, fixture(), "a")
    adopt(drafted, A)
    nomos = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    snap = "/feeds/expected-controls/snapshot"
    assert browser.client.get(snap).status_code == 401
    assert browser.client.get(snap, headers=nomos).status_code == 403
    drafted.grant_role(person("gia"), "svc-nomos", "reader:expected-controls", "Nomos", "g2")
    got = browser.client.get(snap, headers=nomos)
    assert got.status_code == 200 and got.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in got.text.splitlines()]
    assert lines[0]["feed"] == "expected-controls" and lines[0]["kind"] == "snapshot"
    assert lines[-1] == {"type": "end", "cursor": lines[0]["cursor"], "count": 0, "more": False}

    changes = f"/feeds/expected-controls/changes?after={lines[0]['cursor']}"
    got = browser.client.get(changes, headers=nomos)
    assert [json.loads(x)["type"] for x in got.text.splitlines()] == ["header", "end"]
    assert browser.client.get(snap + "?schema=2", headers=nomos).status_code == 400
    assert browser.client.get(snap + "?as_of=someday", headers=nomos).status_code == 400
    bad = "/feeds/expected-controls/changes?after=x"
    assert browser.client.get(bad, headers=nomos).status_code == 400
    # A grant is for one feed: this one does not reach the acknowledgements.
    assert browser.client.get("/feeds/acknowledgements/snapshot", headers=nomos).status_code == 403
    zipped = browser.client.get(snap, headers=nomos | {"Accept-Encoding": "gzip"})
    assert zipped.status_code == 200

    # The same snapshot as OSCAL, in one zip.
    oscal = "/feeds/expected-controls/oscal"
    assert browser.client.get(oscal).status_code == 401
    got = browser.client.get(oscal, headers=nomos)
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(got.content)) as z:
        assert z.namelist() == ["catalog.json"]  # nothing is expected of any system yet
    assert browser.client.get(oscal + "?as_of=someday", headers=nomos).status_code == 400
    assert browser.client.get("/feeds/acknowledgements/oscal", headers=nomos).status_code == 403


def test_an_exception_is_granted_in_person_by_the_controls_owner(catalog, idp):  # noqa: F811
    from tests.oscal_fixture import catalog as fixture
    from tests.test_controls import A, activate, adopt, ingest
    from tests.test_exceptions import OLU, ask
    from tests.test_expected import add_sub, rule
    from tests.test_scoping import PCI

    service = catalog
    ingest(service, fixture(), "a")
    service.seed_controls(agent("gia"), A, "seed", "seed")
    activate(service, "cc_ac-1", "dana")
    sub = add_sub(service, "cc_ac-1", "Accounts are reviewed every quarter.")
    rule(service, PCI, "r:pci", source_id=A)
    adopt(service, A)
    eid = ask(service, sub)["exception_id"]
    d = service.draft_exception_decision(
        agent("dana"),
        eid,
        decision="grant",
        rationale="With the operators named.",
        idempotency_key="g",
    )
    b = Browser(service, idp)
    b.sign_in(OLU)  # the requester sees nothing to commit
    assert "Grant an exception" not in b.client.get("/approvals").text
    b.sign_in("dana")
    page = b.client.get("/approvals").text
    assert "Grant an exception for sys_pay" in page and "two named operators" in page
    assert "nothing is known: no risk on Aletheia" in page
    from pallas.jobs import PLATFORM
    from tests.test_risk import obligation_line, system_line, trailer

    lines = [system_line(1), obligation_line(2, sub)]
    service.sync_risk(PLATFORM, [*lines, trailer(2, 2)], snapshot=True)
    page = b.client.get("/approvals").text
    assert "exposure is medium, and would be high if what meets this control" in page
    assert "Expected loss 310,000 USD a year, 190,000 more than now" in page
    done = b.post(f"/exception-decisions/{d['decision_id']}", decision="approve")
    assert done.status_code == 303 and "granted" in done.headers["location"]
    assert service.list_exceptions(person("dana"))[0]["state"] == "granted"


def test_the_tiers_are_confirmed_in_person_and_served_as_a_feed(browser, drafted, idp):
    from pallas.tiersvc import STARTING

    b = browser
    b.sign_in("eve")  # anyone may read them; only governance sees the form
    page = b.client.get("/tiers").text
    assert "starting wording" in page and "Confirm the wording" not in page
    b.sign_in("gia")
    page = b.client.get("/tiers").text
    assert "Confirm the wording" in page
    form = {t: STARTING[t] for t in STARTING} | {"rules": "The highest tier wins."}
    done = b.post("/tiers", rationale="As DESIGN 4.4 has them", **form)
    assert done.status_code == 303 and "tier_1%20v1" in done.headers["location"]
    assert "starting wording" not in b.client.get("/tiers").text
    # Sending the form again unchanged but for one tier changes that tier alone.
    done = b.post("/tiers", rationale="Plainer", **(form | {"tier_3": "Anything else."}))
    assert "tier_3%20v2" in done.headers["location"] and "tier_1" not in done.headers["location"]
    # Changing them needs a sign-in from the last few minutes.
    b.now += 3600
    page = b.client.get("/tiers").text
    assert AGAIN + "/tiers" in page and "Sign in again to change" in page
    assert "Change</button>" not in page
    stale = b.post("/tiers", rationale="Later", **(form | {"tier_3": "Anything at all."}))
    assert stale.status_code == 403 and AGAIN + "/tiers" in stale.text
    assert "location" not in stale.headers
    assert "Anything at all." not in b.client.get("/tiers").text

    nomos = {"Authorization": f"Bearer {idp.token(email='svc-nomos')}"}
    snap = "/feeds/criticality-tiers/snapshot"
    assert b.client.get(snap, headers=nomos).status_code == 403
    drafted.grant_role(person("gia"), "svc-nomos", "reader:criticality-tiers", "Nomos", "g3")
    lines = [json.loads(x) for x in b.client.get(snap, headers=nomos).text.splitlines()]
    assert [x["tier"] for x in lines[1:-1]] == ["tier_1", "tier_2", "tier_3"]
    assert lines[3]["definition"] == "Anything else." and lines[3]["version"] == 2
    got = b.client.get("/feeds/criticality-tiers/changes?after=0", headers=nomos)
    assert [json.loads(x)["type"] for x in got.text.splitlines()].count("change") == 4


def test_pages_read_the_record_off_the_event_loop(browser, drafted, monkeypatch):
    """Issue #33: a handler that waits on the database must not hold up
    every other request by waiting on the event loop."""
    import asyncio

    seen = []
    real = drafted.list_my_actions

    def watched(who):
        try:
            asyncio.get_running_loop()
            seen.append("event loop")
        except RuntimeError:
            seen.append("worker thread")
        return real(who)

    monkeypatch.setattr(drafted, "list_my_actions", watched)
    browser.sign_in("gia")
    assert browser.client.get("/").status_code == 200
    assert seen and set(seen) == {"worker thread"}


# --- the first-run claim (STACK 23) ------------------------------------------------------


def test_the_first_person_with_the_setup_code_sets_pallas_up(store, idp, capsys, monkeypatch):
    from pallas.authority import GOVERNANCE, roles
    from pallas.embedding import HashingEmbedder
    from pallas.service import Service

    monkeypatch.delenv("PALLAS_SETUP_CODE", raising=False)
    empty = Service(store, embedder=HashingEmbedder())
    browser = Browser(empty, idp)
    logged = capsys.readouterr().err
    assert "Pallas is not set up" in logged and "/claim" in logged
    code = logged.rsplit("setup code ", 1)[1].strip()
    browser.sign_in("gia")
    assert "Enter the setup code" in browser.client.get("/claim").text
    wrong = browser.post("/claim", code="not-the-code")
    assert wrong.status_code == 400 and "not the setup code" in wrong.text
    stale = Browser(empty, idp)
    stale.sign_in("omar", auth_time=int(stale.now) - 3600)
    assert stale.post("/claim", code=code).status_code == 403
    done = browser.post("/claim", code=code)
    assert done.status_code == 303 and "first%20member" in done.headers["location"]
    with store.reader() as r:
        assert GOVERNANCE in roles(r, "gia")
    # Once set up, the code does nothing and no new one is printed.
    again = browser.post("/claim", code=code)
    assert again.status_code == 400 and "already been set up" in again.text
    assert "has been set up" in browser.client.get("/claim").text
    capsys.readouterr()
    Browser(empty, idp)
    assert "not set up" not in capsys.readouterr().err


def test_a_setup_code_can_be_given_and_must_be_long(store, idp, capsys, monkeypatch):
    from pallas.embedding import HashingEmbedder
    from pallas.service import Service

    empty = Service(store, embedder=HashingEmbedder())
    monkeypatch.setenv("PALLAS_SETUP_CODE", "short")
    with pytest.raises(SystemExit, match="at least 16"):
        Browser(empty, idp)
    monkeypatch.setenv("PALLAS_SETUP_CODE", "a-long-enough-setup-code")
    browser = Browser(empty, idp)
    assert "a-long-enough-setup-code" not in capsys.readouterr().err
    browser.sign_in("gia")
    assert browser.post("/claim", code="a-long-enough-setup-code").status_code == 303


def test_a_drafted_role_grant_and_tier_wording_are_committed_in_person(browser, drafted):
    from pallas.tiersvc import STARTING, STARTING_RULES

    g = drafted.draft_role_grant(
        agent("gia"), "omar", "audit", rationale="Joins audit.", idempotency_key="g"
    )
    t = drafted.draft_tiers(
        agent("gia"),
        definitions=dict(STARTING),
        rules=STARTING_RULES,
        rationale="As written.",
        idempotency_key="t",
    )
    browser.sign_in("anton")  # not in the governance function
    assert "omar" not in browser.client.get("/approvals").text
    refused = browser.post(f"/role-grants/{g['role_grant_id']}", decision="approve")
    assert refused.status_code != 303 or "Done" not in refused.headers["location"]

    browser.sign_in("gia")
    home = browser.client.get("/").text
    assert "Roles to give" in home and "wording: to commit" in home
    page = browser.client.get("/approvals").text
    assert f'id="role-grant-{g["role_grant_id"]}"' in page
    assert "Give omar the audit role" in page and "Joins audit." in page
    assert f'id="tiers-draft-{t["tiers_draft_id"]}"' in page
    done = browser.post(f"/role-grants/{g['role_grant_id']}", decision="approve")
    assert done.status_code == 303 and "omar" in done.headers["location"]
    done = browser.post(f"/tier-drafts/{t['tiers_draft_id']}", decision="approve")
    assert done.status_code == 303 and "tier_1" in done.headers["location"]
    assert drafted.list_criticality_tiers()["confirmed"] is True
    assert "Nothing is waiting for you" in browser.client.get("/approvals").text


# --- proposals (STACK 27) ----------------------------------------------------------------


@pytest.fixture
def proposed(estate):  # noqa: F811
    """Source A adopted, applying where there is cardholder data. Waiting on
    governance (gia): a mapping agent's job's mapping of AC-1 to the inactive
    cc_ac-2, and a change to the scoping rule. Waiting on dana, who owns
    cc_ac-1: a mapping of AC-2 to it."""
    from tests.test_controls import AC1, AC2, A, adopt

    service = estate
    adopt(service, A)
    context = {"source": {"id": A, "name": "Example Catalog", "version": "1.0"}, "item_ids": [AC1]}
    job = service.create_job(person("gia"), "mapping", "Map these.", context, "job1")["job_id"]
    service.start_job(job)
    m = service.propose_mapping(
        service.principal_for_job(job),
        requirement_id=AC1,
        common_control_id="cc_ac-2",
        relationship="intersects_with",
        confidence=0.7,
        rationale="Both limit <b>who</b> holds an account.",
        idempotency_key="pm1",
    )
    d = service.propose_mapping(
        agent("mapper"),
        requirement_id=AC2,
        common_control_id="cc_ac-1",
        relationship="subset_of",
        rationale="Reviewing accounts limits access.",
        idempotency_key="pm2",
    )
    [standing] = service.list_scoping_rules()
    s = service.propose_scoping_rule(
        agent("gia"),
        rule_id=standing["rule_id"],
        condition={"attr": "system.customer_facing", "is": True},
        rationale="What customers reach is what the source is about.",
        idempotency_key="ps1",
    )
    assert m["outcome"] == d["outcome"] == s["outcome"] == "proposed"
    service.ids = {"job": job, "map": m["proposal_id"], "dana": d["proposal_id"]}
    service.ids |= {"rule": s["proposal_id"]}
    return service


def state(service, pid):
    return service.get_proposal(pid)["state"]


def test_a_mapping_proposal_shows_what_is_needed_to_decide_it(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    home = b.client.get("/").text
    assert 'href="/proposals"' in home and "2 waiting" in home
    assert '<a href="/proposals?kind=mapping">1 in mappings</a>' in home
    assert "through the tool interface</p>" not in home.split("Proposals to decide")[1][:300]

    page = b.client.get("/proposals").text
    card = page.split(f'id="proposal-{proposed.ids["map"]}"')[1].split('<div class="card"')[0]
    # The requirement, in the publisher's words, and the control.
    assert "Example Catalog 1.0 AC-1" in card and "Account Management" in card
    assert "Require approval by" in card and "Accounts include individual and shared" in card
    assert "Least Privilege" in card and "Allow only the access a task needs." in card
    assert "Not active" in card
    # The relationship in plain words, the agent's confidence and reasons, and its job.
    assert "Intersects with</strong>: they overlap; neither covers the other" in card
    assert "Confidence 70%" in card
    assert "Both limit &lt;b&gt;who&lt;/b&gt; holds an account." in card and "<b>who" not in card
    assert f"mapping job {proposed.ids['job']} on Example Catalog 1.0" in card
    assert "It has not reported yet." in card and "(1 item in it; running)" in card
    # What is already mapped from it, and what accepting would do.
    assert "Equal to Account Management" in card and "seeded from this requirement" in card
    assert "cc_ac-2 is not active, so nothing is expected through it" in card
    # The owner's proposal is not shown to governance.
    assert proposed.ids["dana"] not in page


def test_a_scoping_rule_proposal_shows_its_effect_on_systems(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    page = b.client.get("/proposals?kind=scoping").text
    assert proposed.ids["map"] not in page  # filtered to scoping
    assert "Change a scoping rule for Example Catalog" in page
    assert "applies where <strong>system.customer_facing is true</strong>" in page
    assert "Now it applies where system.data_kinds includes cardholder" in page
    assert "Example Catalog 1.0 is adopted." in page
    assert "1 in scope, 1 out of scope, 1 unknown" in page
    # Payments stops being in scope and loses its control; Lab comes in.
    assert "2 systems change" in page
    pay = page.split("<li>Payments")[1].split("</li>")[0]
    assert '<span class="removed">1 lost</span>' in pay and "in scope" in pay and "unknown" in pay
    lab = page.split("<li>Lab")[1].split("</li>")[0]
    assert '<span class="added">1 gained</span>' in lab


def test_a_proposal_is_accepted_or_rejected_from_the_page(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    done = b.post(f"/proposals/{proposed.ids['map']}", decision="accept", rationale="")
    assert done.status_code == 303 and done.headers["location"].startswith("/proposals?done=")
    assert "Accepted" in done.headers["location"]
    assert state(proposed, proposed.ids["map"]) == "accepted"
    assert proposed.get_proposal(proposed.ids["map"])["decision_rationale"] == (
        "Accepted in the web view"
    )
    assert any(m["ref"] == "AC-1" for m in proposed.get_control("cc_ac-2")["mappings"])

    back = "/proposals?kind=scoping"
    done = b.post(
        f"/proposals/{proposed.ids['rule']}", decision="reject", rationale="Not yet", back=back
    )
    assert done.headers["location"].startswith("/proposals?kind=scoping&done=Rejected")
    p = proposed.get_proposal(proposed.ids["rule"])
    assert (p["state"], p["decision_rationale"], p["decided_by"]) == ("rejected", "Not yet", "gia")
    assert "Nothing is waiting for you to decide" in b.client.get("/proposals").text


def test_several_proposals_are_decided_at_once(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    nothing = b.post("/proposals", decision="accept")
    assert "Nothing was ticked" in urllib.parse.unquote(nothing.headers["location"])
    done = b.client.post(
        "/proposals",
        data={
            "csrf": b.csrf(),
            "decision": "accept",
            "ids": [proposed.ids["map"], proposed.ids["rule"]],
            "rationale": "Checked",
        },
    )
    assert done.status_code == 303 and "Accepted%202%20proposals" in done.headers["location"]
    for key in ("map", "rule"):
        assert proposed.get_proposal(proposed.ids[key])["decision_rationale"] == "Checked"

    # All shown, for the owner: one is decided already, and says so.
    b.sign_in("dana")
    proposed.decide_proposal(agent("dana"), proposed.ids["dana"], "reject", "No", "d-x")
    done = b.client.post(
        "/proposals",
        data={"csrf": b.csrf(), "decision": "accept_all", "shown": [proposed.ids["dana"]]},
    )
    where = urllib.parse.unquote(done.headers["location"])
    assert "Accepted 0 proposals" in where and "already rejected" in where
    assert state(proposed, proposed.ids["dana"]) == "rejected"


def test_deciding_needs_a_form_of_ours_and_a_say_in_it(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    forged = b.client.post(
        f"/proposals/{proposed.ids['map']}", data={"csrf": "guess", "decision": "accept"}
    )
    assert forged.status_code == 403 and state(proposed, proposed.ids["map"]) == "open"
    forged = b.client.post("/proposals", data={"decision": "accept", "ids": proposed.ids["map"]})
    assert forged.status_code == 403 and state(proposed, proposed.ids["map"]) == "open"

    # Dana sees only what she decides, and cannot decide governance's.
    b.sign_in("dana")
    page = b.client.get("/proposals").text
    assert proposed.ids["dana"] in page and proposed.ids["map"] not in page
    assert proposed.ids["rule"] not in page
    refused = b.post(f"/proposals/{proposed.ids['map']}", decision="accept")
    assert refused.status_code == 400 and "governance function to decide" in refused.text
    assert state(proposed, proposed.ids["map"]) == "open"
    # A sign-in older than the approvals' window still decides: this is not human-only.
    b.now += web.FRESH_SECONDS + 1
    assert b.post(f"/proposals/{proposed.ids['dana']}", decision="accept").status_code == 303
    assert state(proposed, proposed.ids["dana"]) == "accepted"


def test_a_proposal_decided_elsewhere_is_reported_not_decided_again(proposed, idp):
    b = Browser(proposed, idp)
    b.sign_in("gia")
    proposed.decide_proposal(agent("gia"), proposed.ids["map"], "accept", "By my agent", "k")
    late = b.post(f"/proposals/{proposed.ids['map']}", decision="reject")
    where = urllib.parse.unquote(late.headers["location"])
    assert (
        late.status_code == 303 and "Nothing was changed" in where and "already accepted" in where
    )
    assert state(proposed, proposed.ids["map"]) == "accepted"
    # Sent twice, the same decision is not an error.
    b.post(f"/proposals/{proposed.ids['rule']}", decision="accept")
    again = b.post(f"/proposals/{proposed.ids['rule']}", decision="accept")
    assert "Accepted" in urllib.parse.unquote(again.headers["location"])
    assert b.client.get("/proposals/nope").status_code == 405
    missing = b.post("/proposals/prop_missing", decision="accept")
    assert missing.status_code == 404


def test_governance_sees_the_systems_whose_outages_point_to_another_tier(browser, drafted):
    from tests.test_risk import evidence_line, read

    read(drafted, evidence_line(1))
    browser.sign_in("eve")  # anyone may read the tiers; the evidence is governance's
    assert "point to another tier" not in browser.client.get("/tiers").text
    browser.sign_in("gia")
    page = browser.client.get("/tiers").text
    assert "Systems whose outages point to another tier" in page
    assert "Payments" in page and "sys_pay" in page and "2026-11-20" in page
    assert "<td>tier_3</td>\n<td>tier_1</td><td>3</td>" in page
    assert "Nothing here changes a tier" in page
    assert drafted.list_criticality_tiers()["confirmed"] is False


def test_a_change_to_a_third_party_shows_what_is_at_stake_under_approvals(browser, drafted):
    from tests.test_risk import party_line, read, supplier

    acme = supplier(drafted)
    d = drafted.draft_entity_change(
        agent("gia"),
        entity_id=acme,
        set_facts={"contract_end": "2028-06-30"},
        rationale="Renewed for a year.",
        idempotency_key="renew",
    )
    browser.sign_in("gia")
    page = browser.client.get("/approvals").text
    assert "At stake at this third party, says Aletheia:" in page
    assert "nothing is known: Aletheia has sent no record of it." in page

    read(drafted, party_line(1, acme, breach_open=True))
    page = browser.client.get("/approvals").text
    assert "what rides on it and on the systems it serves is high" in page
    assert "5 active risks reach it (1 name it, 3 through systems that depend on it" in page
    assert "1 through third parties that belong to it" in page
    assert "a breach is open on their scopes" in page
    assert "Expected loss 182,000 GBP a year, expected shortfall at 95% 1,240,000." in page

    read(drafted, party_line(1, acme, figures=False))  # no grant for the figures
    page = browser.client.get("/approvals").text
    assert "is high" in page and "Expected loss" not in page
    done = browser.post(f"/entity-changes/{d['entity_change_id']}", decision="approve")
    assert done.status_code == 303 and acme in done.headers["location"]
