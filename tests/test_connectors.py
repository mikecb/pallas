"""Connectors (STACK 8): the directory and the document stores, against
stand-ins that answer as each service's documented API does. Nothing here
reaches the network."""

import base64
import json
import urllib.parse

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from pallas.connectors import Http, Response, Token, docstores, entra_token, google_token
from pallas.connectors import directory as dirs
from pallas.jobs import PLATFORM
from pallas.model import PallasError
from tests.conftest import agent


class Stub:
    """A transport that answers from a table of (method, url) and records
    every request it was given."""

    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.calls = []

    def __call__(self, method, url, headers, body=None):
        self.calls.append((method, url, headers, body))
        answer = self.answers.get((method, url))
        if answer is None:
            return Response(404, b'{"error": {"message": "Not Found"}}')
        return answer() if callable(answer) else answer


def ok(value, headers=None):
    body = value if isinstance(value, bytes) else json.dumps(value).encode()
    return Response(200, body, headers or {})


def constant(token="t0k"):
    return lambda: token


# --- shared pieces ------------------------------------------------------------------


def test_a_refusal_is_reported_as_unavailable_with_what_the_service_said():
    stub = Stub({("GET", "https://x/y"): Response(401, b'{"errorSummary": "Invalid token"}')})
    with pytest.raises(PallasError) as e:
        Http(stub).get("https://x/y")
    assert e.value.code == "unavailable" and "401" in e.value.message
    assert "Invalid token" in e.value.message
    assert Http(stub).get("https://x/missing", missing_ok=True) is None


def test_a_token_is_kept_until_a_minute_before_it_expires():
    now = [1000.0]
    fetched = []

    def fetch():
        fetched.append(now[0])
        return {"access_token": f"t{len(fetched)}", "expires_in": 3600}

    token = Token(fetch, clock=lambda: now[0])
    assert token() == "t1" and token() == "t1"
    now[0] += 3600 - 61
    assert token() == "t1"
    now[0] += 2
    assert token() == "t2" and len(fetched) == 2


def test_entra_uses_the_client_credentials_grant():
    url = "https://login.microsoftonline.com/contoso.onmicrosoft.com/oauth2/v2.0/token"
    stub = Stub({("POST", url): ok({"access_token": "graph", "expires_in": 3599})})
    assert entra_token(Http(stub), "contoso.onmicrosoft.com", "app", "s3cret")() == "graph"
    _, _, headers, body = stub.calls[0]
    form = dict(urllib.parse.parse_qsl(body.decode()))
    assert form == {
        "grant_type": "client_credentials",
        "client_id": "app",
        "client_secret": "s3cret",
        "scope": "https://graph.microsoft.com/.default",
    }
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"


@pytest.fixture(scope="module")
def google_key():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    key = {
        "type": "service_account",
        "client_email": "pallas@acme-gov.iam.gserviceaccount.com",
        "private_key_id": "kid1",
        "private_key": pem,
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    return key, private.public_key()


def test_google_signs_a_jwt_for_the_service_account_acting_as_an_admin(google_key):
    key, public = google_key
    stub = Stub({("POST", key["token_uri"]): ok({"access_token": "ya29", "expires_in": 3600})})
    scope = dirs.GoogleDirectory.SCOPE
    token = google_token(
        Http(stub), key, [scope], subject="admin@acme.com", clock=lambda: 1_800_000_000
    )
    assert token() == "ya29"
    form = dict(urllib.parse.parse_qsl(stub.calls[0][3].decode()))
    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    header = jwt.get_unverified_header(form["assertion"])
    claims = jwt.decode(
        form["assertion"],
        public,
        algorithms=["RS256"],
        audience=key["token_uri"],
        options={"verify_exp": False, "verify_iat": False},
    )
    assert header["kid"] == "kid1" and header["alg"] == "RS256"
    assert claims == {
        "iss": key["client_email"],
        "sub": "admin@acme.com",
        "scope": scope,
        "aud": key["token_uri"],
        "iat": 1_800_000_000,
        "exp": 1_800_003_600,
    }


# --- directories --------------------------------------------------------------------

GRAPH_FIRST = (
    "https://graph.microsoft.com/v1.0/users?$select=id,displayName,mail,userPrincipalName,"
    "department,accountEnabled,userType&$expand=manager($select=id,mail,userPrincipalName)"
    "&$top=100"
)
GRAPH_NEXT = "https://graph.microsoft.com/v1.0/users?$skiptoken=X1"


def entra_stub():
    return Stub(
        {
            ("GET", GRAPH_FIRST): ok(
                {
                    "value": [
                        {
                            "id": "1",
                            "displayName": "Mia Lee",
                            "mail": "Mia@Acme.com",
                            "department": "Engineering",
                            "accountEnabled": True,
                            "userType": "Member",
                            "manager": None,
                        },
                        {
                            "id": "2",
                            "displayName": "Omar Diaz",
                            "mail": None,
                            "userPrincipalName": "omar@acme.com",
                            "department": "Engineering",
                            "accountEnabled": True,
                            "userType": "Member",
                            "manager": {"id": "1", "mail": "mia@acme.com"},
                        },
                    ],
                    "@odata.nextLink": GRAPH_NEXT,
                }
            ),
            ("GET", GRAPH_NEXT): ok(
                {
                    "value": [
                        {
                            "id": "3",
                            "displayName": "Former",
                            "mail": "gone@acme.com",
                            "department": "Sales",
                            "accountEnabled": False,
                            "userType": "Member",
                        },
                        {
                            "id": "4",
                            "displayName": "Visiting Auditor",
                            "mail": "aud@firm.com",
                            "accountEnabled": True,
                            "userType": "Guest",
                        },
                        {
                            "id": "5",
                            "displayName": "Sal Park",
                            "mail": "sal@acme.com",
                            "department": None,
                            "accountEnabled": True,
                            "userType": "Member",
                            "manager": {"id": "9", "userPrincipalName": "vp@acme.com"},
                        },
                    ]
                }
            ),
        }
    )


def test_entra_reads_every_page_and_keeps_only_active_members():
    stub = entra_stub()
    read = dirs.EntraDirectory(constant("graph"), stub).read()
    assert read["people"] == [
        {"email": "mia@acme.com", "name": "Mia Lee", "unit": "Engineering", "manager": None},
        {
            "email": "omar@acme.com",
            "name": "Omar Diaz",
            "unit": "Engineering",
            "manager": "mia@acme.com",
        },
        {
            "email": "sal@acme.com",
            "name": "Sal Park",
            "unit": dirs.NO_UNIT,
            "manager": "vp@acme.com",
        },
    ]
    assert read["skipped"] == {"disabled": 1, "guest": 1}
    assert read["no_unit"] == ["sal@acme.com"]
    assert all(h["Authorization"] == "Bearer graph" for _, _, h, _ in stub.calls)
    assert [u for _, u, _, _ in stub.calls] == [GRAPH_FIRST, GRAPH_NEXT]


GOOGLE = "https://admin.googleapis.com/admin/directory/v1/users"


def test_google_workspace_reads_departments_org_units_and_manager_relations():
    first = f"{GOOGLE}?customer=my_customer&maxResults=500&orderBy=email"
    stub = Stub(
        {
            ("GET", first): ok(
                {
                    "users": [
                        {
                            "primaryEmail": "eve@acme.com",
                            "name": {"fullName": "Eve Ng"},
                            "suspended": False,
                            "orgUnitPath": "/Engineering/Platform",
                            "organizations": [
                                {"department": "Old", "primary": False},
                                {"department": "Security", "primary": True},
                            ],
                            "relations": [
                                {"type": "assistant", "value": "pa@acme.com"},
                                {"type": "manager", "value": "mia@acme.com"},
                            ],
                        },
                        {
                            "primaryEmail": "kai@acme.com",
                            "name": {"fullName": "Kai"},
                            "orgUnitPath": "/Finance",
                        },
                    ],
                    "nextPageToken": "p2",
                }
            ),
            ("GET", first + "&pageToken=p2"): ok(
                {
                    "users": [
                        {"primaryEmail": "old@acme.com", "suspended": True, "orgUnitPath": "/"},
                        {"primaryEmail": "arch@acme.com", "archived": True, "orgUnitPath": "/"},
                        {"primaryEmail": "root@acme.com", "name": {}, "orgUnitPath": "/"},
                    ]
                }
            ),
        }
    )
    read = dirs.GoogleDirectory(constant(), stub).read()
    assert read["people"] == [
        {"email": "eve@acme.com", "name": "Eve Ng", "unit": "Security", "manager": "mia@acme.com"},
        {"email": "kai@acme.com", "name": "Kai", "unit": "Finance", "manager": None},
        {"email": "root@acme.com", "name": "root@acme.com", "unit": dirs.NO_UNIT, "manager": None},
    ]
    assert read["skipped"] == {"suspended": 2}


def test_okta_follows_link_headers_and_resolves_managers_by_id_or_login():
    base = "https://acme.okta.com"
    nxt = f"{base}/api/v1/users?after=00u3&limit=200"
    link = f'<{base}/api/v1/users?limit=200>; rel="self", <{nxt}>; rel="next"'
    stub = Stub(
        {
            ("GET", f"{base}/api/v1/users?limit=200"): ok(
                [
                    {
                        "id": "00u1",
                        "status": "ACTIVE",
                        "profile": {
                            "login": "mia@acme.com",
                            "email": "mia@acme.com",
                            "firstName": "Mia",
                            "lastName": "Lee",
                            "department": "Engineering",
                        },
                    },
                    {
                        "id": "00u2",
                        "status": "PASSWORD_EXPIRED",
                        "profile": {
                            "login": "omar",
                            "email": "omar@acme.com",
                            "displayName": "Omar D.",
                            "department": "Engineering",
                            "managerId": "00u1",
                        },
                    },
                ],
                {"link": link},
            ),
            ("GET", nxt): ok(
                [
                    {
                        "id": "00u3",
                        "status": "LOCKED_OUT",
                        "profile": {
                            "login": "sal@acme.com",
                            "email": "sal@acme.com",
                            "firstName": "Sal",
                            "department": "Sales",
                            "managerId": "OMAR",
                        },
                    },
                    {"id": "00u4", "status": "SUSPENDED", "profile": {"email": "s@acme.com"}},
                    {"id": "00u5", "status": "STAGED", "profile": {"email": "new@acme.com"}},
                ],
                {"link": f'<{nxt}>; rel="self"'},
            ),
        }
    )
    read = dirs.OktaDirectory(base, "00abc", stub).read()
    assert read["people"] == [
        {"email": "mia@acme.com", "name": "Mia Lee", "unit": "Engineering", "manager": None},
        {
            "email": "omar@acme.com",
            "name": "Omar D.",
            "unit": "Engineering",
            "manager": "mia@acme.com",
        },
        {"email": "sal@acme.com", "name": "Sal", "unit": "Sales", "manager": "omar@acme.com"},
    ]
    assert read["skipped"] == {"inactive": 2}
    assert stub.calls[0][2]["Authorization"] == "SSWS 00abc"


def test_which_directory_is_read_follows_the_configuration(tmp_path, google_key):
    with pytest.raises(PallasError, match="PALLAS_DIRECTORY"):
        dirs.from_env({})
    with pytest.raises(PallasError, match="PALLAS_OKTA_TOKEN"):
        dirs.from_env({"PALLAS_DIRECTORY": "okta", "PALLAS_OKTA_URL": "https://a.okta.com"})
    okta = dirs.from_env(
        {
            "PALLAS_DIRECTORY": "okta",
            "PALLAS_OKTA_URL": "https://a.okta.com/",
            "PALLAS_OKTA_TOKEN": "t",
        }
    )
    assert isinstance(okta, dirs.OktaDirectory) and okta.base == "https://a.okta.com"
    entra = dirs.from_env(
        {
            "PALLAS_DIRECTORY": "entra",
            "PALLAS_ENTRA_TENANT": "t",
            "PALLAS_ENTRA_CLIENT_ID": "c",
            "PALLAS_ENTRA_CLIENT_SECRET": "s",
        }
    )
    assert isinstance(entra, dirs.EntraDirectory)
    path = tmp_path / "key.json"
    path.write_text(json.dumps(google_key[0]))
    google = dirs.from_env(
        {
            "PALLAS_DIRECTORY": "google",
            "PALLAS_GOOGLE_CREDENTIALS": str(path),
            "PALLAS_GOOGLE_ADMIN": "admin@acme.com",
        }
    )
    assert isinstance(google, dirs.GoogleDirectory)


def test_a_directory_sync_makes_the_people_match_and_writes_nothing_when_nothing_changed(service):
    stub = entra_stub()
    entra = dirs.EntraDirectory(constant(), stub)
    first = dirs.sync(service, PLATFORM, entra)
    assert first["people"] == 3 and first["changed"] == 3 and first["ledger_ref"]
    assert first["skipped"] == {"disabled": 1, "guest": 1}
    again = dirs.sync(service, PLATFORM, entra)
    assert again["changed"] == 0 and again["ledger_ref"] == []

    # Omar's account is disabled: he has left.
    page = json.loads(stub.answers[("GET", GRAPH_FIRST)].body)
    page["value"][1]["accountEnabled"] = False
    stub.answers[("GET", GRAPH_FIRST)] = ok(page)
    gone = dirs.sync(service, PLATFORM, entra)
    assert gone["left"] == 1 and gone["ledger_ref"]
    with service.store.reader() as r:
        assert sorted(e for e, _ in r.list("person")) == ["mia@acme.com", "sal@acme.com"]

    # Only the governance function, or the platform, makes the organisation.
    with pytest.raises(PallasError) as e:
        dirs.sync(service, agent("mallory"), entra)
    assert e.value.code == "not_permitted_for_tier"


def test_a_directory_that_lists_nobody_is_taken_as_a_fault(service):
    service.import_people(agent("gia"), [{"email": "a@acme.com", "unit": "X"}], "r", "k")
    empty = dirs.OktaDirectory(
        "https://a.okta.com",
        "t",
        Stub({("GET", "https://a.okta.com/api/v1/users?limit=200"): ok([])}),
    )
    with pytest.raises(PallasError) as e:
        dirs.sync(service, PLATFORM, empty)
    assert e.value.code == "unavailable"
    with service.store.reader() as r:
        assert [e for e, _ in r.list("person")] == ["a@acme.com"]


# --- document stores -----------------------------------------------------------------

DRIVE = "https://www.googleapis.com/drive/v3/files"
FIELDS = "id,name,mimeType,modifiedTime,version,trashed,webViewLink"


def drive_file(fid, mime, **extra):
    return ok(
        {
            "id": fid,
            "name": "Quarterly access review",
            "mimeType": mime,
            "modifiedTime": "2026-11-20T10:00:00.000Z",
            "version": "41",
            "webViewLink": f"https://docs.google.com/document/d/{fid}/edit",
        }
        | extra
    )


def test_drive_locations_are_links_or_file_ids():
    drive = docstores.DriveStore(constant())
    fid = "1AbCdEfGhIjKlMnOp"
    assert drive.claims(f"https://docs.google.com/document/d/{fid}/edit#heading=h.1") == fid
    assert drive.claims(f"https://drive.google.com/file/d/{fid}/view?usp=sharing") == fid
    assert drive.claims(f"https://drive.google.com/open?id={fid}") == fid
    assert drive.claims(f"gdrive:{fid}") == fid
    assert drive.claims("https://github.com/acme/ops/blob/main/x.md") is None
    assert drive.claims("https://docs.example.com/d/123") is None


def test_drive_exports_a_google_doc_as_text_and_reads_other_files_as_they_are():
    doc, txt = "1DocDocDocDoc", "1TxtTxtTxtTxt"
    stub = Stub(
        {
            ("GET", f"{DRIVE}/{doc}?fields={FIELDS}&supportsAllDrives=true"): drive_file(
                doc, "application/vnd.google-apps.document"
            ),
            ("GET", f"{DRIVE}/{doc}/export?mimeType=text%2Fplain"): ok(
                "﻿Quarterly access review\r\n1. Pull the list.".encode()
            ),
            ("GET", f"{DRIVE}/{txt}?fields={FIELDS}&supportsAllDrives=true"): drive_file(
                txt, "text/markdown"
            ),
            ("GET", f"{DRIVE}/{txt}?alt=media&supportsAllDrives=true"): ok(b"# Runbook\n"),
        }
    )
    drive = docstores.DriveStore(constant("ya29"), stub)
    got = drive.read(f"https://docs.google.com/document/d/{doc}/edit")
    assert got["text"] == "Quarterly access review\r\n1. Pull the list."
    assert got["changed_at"] == "2026-11-20T10:00:00.000Z" and got["revision"] == "41"
    assert len(got["sha256"]) == 64
    assert drive.read(f"gdrive:{txt}")["text"] == "# Runbook\n"
    assert all(h["Authorization"] == "Bearer ya29" for _, _, h, _ in stub.calls)


def test_a_drive_file_deleted_or_trashed_is_missing():
    fid = "1TrashedTrashed"
    stub = Stub(
        {
            ("GET", f"{DRIVE}/{fid}?fields={FIELDS}&supportsAllDrives=true"): drive_file(
                fid, "text/plain", trashed=True
            )
        }
    )
    drive = docstores.DriveStore(constant(), stub)
    assert drive.read(f"gdrive:{fid}") is None
    assert drive.read("gdrive:1NotThereAtAll") is None
    form = "1FormFormForm"
    stub.answers[("GET", f"{DRIVE}/{form}?fields={FIELDS}&supportsAllDrives=true")] = drive_file(
        form, "application/vnd.google-apps.form"
    )
    with pytest.raises(PallasError, match="cannot give the text"):
        drive.read(f"gdrive:{form}")


API = "https://api.github.com/repos/acme/ops"


def test_github_locations_are_blob_links_or_short_forms():
    gh = docstores.GitHubStore("t")
    assert gh.claims("https://github.com/acme/ops/blob/main/runbooks/access%20review.md") == (
        "acme",
        "ops",
        "runbooks/access review.md",
        "main",
    )
    assert gh.claims("github:acme/ops/runbooks/access.md@v2") == (
        "acme",
        "ops",
        "runbooks/access.md",
        "v2",
    )
    assert gh.claims("github:acme/ops/runbooks/access.md") == (
        "acme",
        "ops",
        "runbooks/access.md",
        None,
    )
    assert gh.claims("https://gitlab.com/acme/ops/-/blob/main/x.md") is None


def test_github_reads_the_file_and_the_commit_that_last_changed_it():
    text = "# Access review\n\nEvery quarter.\n"
    stub = Stub(
        {
            ("GET", f"{API}/contents/runbooks/access.md?ref=main"): ok(
                {
                    "type": "file",
                    "encoding": "base64",
                    "sha": "blob1",
                    "content": base64.encodebytes(text.encode()).decode(),
                    "html_url": "https://github.com/acme/ops/blob/main/runbooks/access.md",
                }
            ),
            (
                "GET",
                f"{API}/commits?path=runbooks%2Faccess.md&per_page=1&sha=main",
            ): ok([{"sha": "c0ffee", "commit": {"committer": {"date": "2026-11-02T08:00:00Z"}}}]),
        }
    )
    gh = docstores.GitHubStore("ghp_x", stub)
    got = gh.read("https://github.com/acme/ops/blob/main/runbooks/access.md")
    assert got["text"] == text
    assert got["changed_at"] == "2026-11-02T08:00:00Z" and got["revision"] == "c0ffee"
    headers = stub.calls[0][2]
    assert headers["Authorization"] == "Bearer ghp_x"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"


def test_a_large_github_file_is_read_as_raw_and_a_directory_is_not_a_document():
    stub = Stub(
        {
            ("GET", f"{API}/contents/big.md"): lambda: (
                ok(b"big text")
                if stub.calls[-1][2]["Accept"] == "application/vnd.github.raw+json"
                else ok({"type": "file", "encoding": "none", "content": "", "sha": "b"})
            ),
            ("GET", f"{API}/commits?path=big.md&per_page=1"): ok([]),
            ("GET", f"{API}/contents/runbooks"): ok([{"type": "file", "name": "a.md"}]),
        }
    )
    gh = docstores.GitHubStore("t", stub)
    got = gh.read("github:acme/ops/big.md")
    assert got["text"] == "big text" and got["revision"] == "b" and got["changed_at"] is None
    assert gh.read("github:acme/ops/runbooks") is None
    assert gh.read("github:acme/ops/nope.md") is None


def test_which_stores_are_read_follows_the_configuration():
    assert docstores.from_env({}) == []
    with pytest.raises(PallasError, match="PALLAS_GITHUB_TOKEN"):
        docstores.from_env({"PALLAS_DOCUMENT_STORES": "github"})
    with pytest.raises(PallasError, match="no document store sharepoint"):
        docstores.from_env({"PALLAS_DOCUMENT_STORES": "sharepoint"})
    [gh] = docstores.from_env(
        {
            "PALLAS_DOCUMENT_STORES": "github",
            "PALLAS_GITHUB_TOKEN": "t",
            "PALLAS_GITHUB_API": "https://ghe.acme.com/api/v3/",
        }
    )
    assert gh.api == "https://ghe.acme.com/api/v3"


def index(service, title, location):
    return service.register_document(
        agent("mia@example.com"),
        {"kind": "procedure", "title": title, "location": location, "owner": "mia@example.com"},
        "We have one",
        f"reg:{title}",
    )["document_id"]


class Store:
    """A document store answering from a dict of location to text."""

    name = "stub"

    def __init__(self, texts):
        self.texts = texts

    def claims(self, location):
        return location.startswith("stub:")

    def read(self, location):
        if location == "stub:broken":
            raise PallasError("unavailable", "store answered 500")
        text = self.texts.get(location)
        return text and docstores.reading(text, "2026-11-30T00:00:00Z", "r1", None)


def test_reading_indexed_documents_records_changes_and_absences(service):
    a = index(service, "Access review", "stub:a")
    b = index(service, "Key rotation", "stub:b")
    c = index(service, "Kept on paper", "https://intranet.acme/c")
    d = index(service, "Flaky", "stub:broken")
    store = Store({"stub:a": "Step one.", "stub:b": "Rotate yearly."})

    first = docstores.read_all(service, PLATFORM, [store])
    assert first["first_read"] == [a, b]
    assert first["no_store"] == [c] and first["failed"] == {d: "store answered 500"}
    doc = service.get_document(a)
    assert doc["untrusted_text"] == "Step one."
    assert doc["last_read"]["store"] == "stub" and doc["last_read"]["changed_at"]

    with service.store.reader() as r:
        before = r.position()
    again = docstores.read_all(service, PLATFORM, [store])
    assert again["unchanged"] == [a, b]
    with service.store.reader() as r:
        assert r.position() == before  # nothing written for nothing new

    store.texts["stub:a"] = "Step one. Step two."
    del store.texts["stub:b"]
    third = docstores.read_all(service, PLATFORM, [store])
    assert third["changed"] == [a] and third["missing"] == [b]
    doc = service.get_document(a)
    assert doc["untrusted_text"] == "Step one. Step two."
    assert (
        doc["last_read"]["previous_sha256"]
        == docstores.reading("Step one.", None, None, None)["sha256"]
    )
    assert service.get_document(b)["last_read"]["missing_since"] == "2026-12-01"
    # Still missing: nothing more is written, and it is still reported.
    assert docstores.read_all(service, PLATFORM, [store])["missing"] == [b]

    store.texts["stub:b"] = "Rotate yearly."
    back = docstores.read_all(service, PLATFORM, [store], only=b)
    assert back["back"] == [b] and back["unchanged"] == []
    assert service.get_document(b)["last_read"]["missing_since"] is None


def test_only_the_governance_function_or_the_platform_records_a_reading(service):
    a = index(service, "Access review", "stub:a")
    got = docstores.reading("x", None, None, None)
    with pytest.raises(PallasError) as e:
        service.record_document_read(agent("mia@example.com"), a, "stub", got)
    assert e.value.code == "not_permitted_for_tier"
    assert service.record_document_read(agent("gia"), a, "stub", got)["outcome"] == "first_read"


def test_the_urllib_transport_carries_status_headers_and_body():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from pallas.connectors import urllib_transport

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status = 200 if self.headers["Authorization"] == "Bearer ok" else 401
            self.send_response(status)
            self.send_header("Link", '<http://x/next>; rel="next"')
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/u"
    try:
        good = urllib_transport("GET", url, {"Authorization": "Bearer ok"})
        assert good.status == 200 and good.json() == {"ok": True}
        assert dirs._next_link(good) == "http://x/next"
        assert urllib_transport("GET", url, {}).status == 401
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(PallasError) as e:
        urllib_transport("GET", url, {})
    assert e.value.code == "unavailable"


# --- hardening (#32) ----------------------------------------------------------------


def _server(handler):
    import threading
    from http.server import HTTPServer

    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_a_redirect_to_another_host_does_not_carry_the_credential():
    from http.server import BaseHTTPRequestHandler

    from pallas.connectors import urllib_transport

    seen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers["Authorization"], self.headers["X-Kept"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    target = _server(Target)

    class Redirector(BaseHTTPRequestHandler):
        def do_GET(self):
            # To the same server, named differently: another origin.
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{target.server_port}/elsewhere")
            self.end_headers()

        def log_message(self, *a):
            pass

    source = _server(Redirector)
    try:
        headers = {"Authorization": "Bearer secret", "X-Kept": "yes"}
        r = urllib_transport("GET", f"http://127.0.0.1:{source.server_port}/start", headers)
        assert r.status == 200
        assert seen == [("/elsewhere", None, "yes")]
        # Within the host it was sent to, it is kept.
        seen.clear()

        class Inside(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/a":
                    self.send_response(301)
                    self.send_header("Location", "/b")
                    self.end_headers()
                    return
                seen.append((self.path, self.headers["Authorization"], None))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        inside = _server(Inside)
        assert urllib_transport("GET", f"http://127.0.0.1:{inside.server_port}/a", headers).status
        assert seen == [("/b", "Bearer secret", None)]
        inside.shutdown()
        inside.server_close()
    finally:
        for s in (source, target):
            s.shutdown()
            s.server_close()


def test_a_redirect_from_https_to_http_is_refused():
    import urllib.error
    import urllib.request

    from pallas.httpsafe import SafeRedirects

    request = urllib.request.Request(
        "https://api.example.test/x", headers={"Authorization": "Bearer s"}
    )
    with pytest.raises(urllib.error.URLError) as e:
        SafeRedirects().redirect_request(
            request, None, 302, "Found", {}, "http://api.example.test/x"
        )
    assert "https to http" in str(e.value.reason)
    kept = SafeRedirects().redirect_request(
        request, None, 302, "Found", {}, "https://api.example.test/y"
    )
    assert kept.get_header("Authorization") == "Bearer s"
    moved = SafeRedirects().redirect_request(
        request, None, 302, "Found", {}, "https://other.example.test/y"
    )
    assert moved.get_header("Authorization") is None


def test_a_busy_or_failing_service_is_tried_again_waiting_as_it_asks():
    answers = iter(
        [
            Response(429, b"", {"retry-after": "7"}),
            Response(503, b""),
            Response(200, b'{"ok": 1}'),
        ]
    )
    stub = Stub({("GET", "https://x/y"): lambda: next(answers)})
    waited = []
    assert Http(stub, sleep=waited.append).get_json("https://x/y") == {"ok": 1}
    assert waited == [7.0, 2.0] and len(stub.calls) == 3

    # A long Retry-After is capped; after four tries it gives up.
    stub = Stub({("GET", "https://x/y"): Response(503, b"", {"retry-after": "9999"})})
    waited.clear()
    with pytest.raises(PallasError) as e:
        Http(stub, sleep=waited.append).get("https://x/y")
    assert "503" in e.value.message
    assert waited == [60.0, 60.0, 60.0] and len(stub.calls) == 4

    # A refusal other than these is not tried again.
    stub = Stub({("GET", "https://x/y"): Response(403, b"")})
    with pytest.raises(PallasError):
        Http(stub, sleep=waited.append).get("https://x/y")
    assert len(stub.calls) == 1


def test_a_token_the_service_refuses_is_replaced_once():
    issued = []

    def fetch():
        issued.append(f"t{len(issued) + 1}")
        return {"access_token": issued[-1], "expires_in": 3600}

    token = Token(fetch)
    sent = []

    def answer(method, url, headers, body=None):
        sent.append(headers["Authorization"])
        return Response(401 if headers["Authorization"] == "Bearer t1" else 200, b"{}")

    assert Http(answer).get_json("https://x/y", token=token) == {}
    assert sent == ["Bearer t1", "Bearer t2"]
    # A service that refuses every token is reported, not asked forever.
    with pytest.raises(PallasError) as e:
        Http(lambda *a: Response(401, b"{}")).get("https://x/y", token=token)
    assert "401" in e.value.message and len(issued) == 3


def test_a_token_given_for_a_short_time_is_not_used_past_its_end():
    now = [0.0]
    token = Token(lambda: {"access_token": "t", "expires_in": 60}, clock=lambda: now[0])
    token()
    assert token._until == 30.0


def test_a_next_page_on_another_host_is_not_followed():
    stub = entra_stub()
    stub.answers[("GET", GRAPH_FIRST)] = ok(
        {"value": [], "@odata.nextLink": "https://evil.example/users?$skiptoken=X1"}
    )
    with pytest.raises(PallasError) as e:
        list(dirs.EntraDirectory(constant(), stub).users())
    assert "another host" in e.value.message
    assert [c[1] for c in stub.calls] == [GRAPH_FIRST]


@pytest.mark.parametrize(
    "location",
    [
        "github:acme/policies/../../../orgs/acme/members",
        "github:acme/policies/docs/./x.md",
        "github:acme/policies//x.md",
        "github:../policies/x.md",
        "github:acme/policies/a\\..\\b.md",
        "https://github.com/acme/policies/blob/main/%2e%2e/%2e%2e/user",
        "https://github.com/acme/policies/blob/main/a%0Ab.md",
    ],
)
def test_a_github_location_cannot_reach_outside_its_repository(location):
    stub = Stub()
    with pytest.raises(PallasError) as e:
        docstores.GitHubStore("t", stub).read(location)
    assert e.value.code == "invalid_input" and stub.calls == []


@pytest.mark.parametrize("location", ["gdrive:../../about", "gdrive:abc/permissions", "gdrive:a?b"])
def test_a_drive_location_is_only_a_file_id(location):
    stub = Stub()
    with pytest.raises(PallasError) as e:
        docstores.DriveStore(constant(), stub).read(location)
    assert e.value.code == "invalid_input" and stub.calls == []


def test_a_refused_location_is_reported_for_its_document_and_the_rest_are_read(service):
    bad = index(service, "Sneaky", "github:acme/p/../../user")
    good = index(service, "Fine", "stub:a")
    stores = [docstores.GitHubStore("t", Stub()), Store({"stub:a": "Text."})]
    done = docstores.read_all(service, PLATFORM, stores)
    assert done["first_read"] == [good]
    assert "not a path within a repository" in done["failed"][bad]
