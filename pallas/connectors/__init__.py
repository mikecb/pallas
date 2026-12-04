"""Connectors (STACK 8): code that reads something outside Pallas and turns
it into records, deciding nothing about what they mean.

- `directory`: who works here, in which unit, under whom, from Microsoft
  Entra ID, Google Workspace or Okta.
- `docstores`: the procedures and guidelines Pallas indexes but does not
  hold, read from Google Drive or GitHub.

Each connector reaches its service through a `Transport`, a function from a
request to a response. The default one uses urllib; tests pass one that
answers from a table, so nothing here needs the network to be tested. The
only things a connector writes are through the service, and so into the
ledger."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..model import PallasError

TIMEOUT = 60.0


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)  # names in lower case

    def json(self) -> Any:
        try:
            return json.loads(self.body or b"null")
        except json.JSONDecodeError:
            raise PallasError(
                "unavailable", "the service answered with something not JSON"
            ) from None


# method, url, headers, body -> response
Transport = Callable[[str, str, dict[str, str], bytes | None], Response]


def urllib_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None = None
) -> Response:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as r:  # noqa: S310 - https from config
            return Response(r.status, r.read(), _headers(r.headers))
    except urllib.error.HTTPError as e:
        return Response(e.code, e.read(), _headers(e.headers))
    except OSError as e:
        raise PallasError("unavailable", f"could not reach {_host(url)}: {e}") from e


def _headers(message: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in set(message.keys()):
        out[name.lower()] = ", ".join(message.get_all(name))
    return out


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc


class Http:
    """Requests to one service: JSON in and out, and an error Pallas can
    report when the service refuses."""

    def __init__(self, transport: Transport | None = None):
        self.transport = transport or urllib_transport

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        missing_ok: bool = False,
    ) -> Response | None:
        r = self.transport(method, url, dict(headers or {}), body)
        if missing_ok and r.status in (404, 410):
            return None
        if r.status >= 400:
            raise PallasError("unavailable", f"{_host(url)} answered {r.status}: {_said(r)}")
        return r

    def get(self, url: str, headers: dict[str, str] | None = None, **kw: Any) -> Response | None:
        return self.request("GET", url, headers, **kw)

    def form(self, url: str, fields: dict[str, str]) -> dict[str, Any]:
        """POST a form, as token endpoints take, and read the JSON answer."""
        body = urllib.parse.urlencode(fields).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        r = self.request("POST", url, headers, body)
        assert r is not None
        return r.json()


def _said(r: Response) -> str:
    """What a refusal said, briefly: the error's message where there is one."""
    try:
        data = json.loads(r.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return r.body[:200].decode("utf-8", "replace")
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or err)[:200]
        for k in ("error_description", "errorSummary", "message", "error"):
            if data.get(k):
                return str(data[k])[:200]
    return str(data)[:200]


class Token:
    """A bearer token from an OAuth token endpoint, kept until a minute
    before it expires."""

    def __init__(self, fetch: Callable[[], dict[str, Any]], clock: Callable[[], float] = time.time):
        self._fetch, self._clock = fetch, clock
        self._token: str | None = None
        self._until = 0.0

    def __call__(self) -> str:
        if self._token is None or self._clock() >= self._until:
            answer = self._fetch()
            if not answer.get("access_token"):
                raise PallasError("unavailable", "the token endpoint gave no access token")
            self._token = answer["access_token"]
            self._until = self._clock() + int(answer.get("expires_in", 3600)) - 60
        return self._token


def entra_token(
    http: Http,
    tenant: str,
    client_id: str,
    secret: str,
    scope: str = "https://graph.microsoft.com/.default",
) -> Token:
    """An app-only token for Microsoft Graph: the client credentials grant
    of an app registration in the tenant."""
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(tenant)}/oauth2/v2.0/token"
    return Token(
        lambda: http.form(
            url,
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
                "scope": scope,
            },
        )
    )


def google_token(
    http: Http,
    key: dict[str, Any],
    scopes: list[str],
    subject: str | None = None,
    clock: Callable[[], float] = time.time,
) -> Token:
    """A token for Google's APIs from a service account's key: a JWT signed
    with its private key, exchanged at its token endpoint. `subject` is the
    user it acts as, by domain-wide delegation; the Directory API needs one."""
    import jwt

    uri = key.get("token_uri") or "https://oauth2.googleapis.com/token"
    for name in ("client_email", "private_key"):
        if not key.get(name):
            raise PallasError("invalid_input", f"the service account key has no {name}", name)

    def fetch() -> dict[str, Any]:
        now = int(clock())
        claims = {
            "iss": key["client_email"],
            "scope": " ".join(scopes),
            "aud": uri,
            "iat": now,
            "exp": now + 3600,
        }
        if subject:
            claims["sub"] = subject
        assertion = jwt.encode(
            claims,
            key["private_key"],
            algorithm="RS256",
            headers={"kid": key.get("private_key_id")} if key.get("private_key_id") else None,
        )
        return http.form(
            uri,
            {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        )

    return Token(fetch, clock)


def load_google_key(path: str) -> dict[str, Any]:
    from pathlib import Path

    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise PallasError("invalid_input", f"cannot read the service account key: {e}") from e
