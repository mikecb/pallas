"""The adapters that read Nomos's feeds, `catalog` and `control-results`
(Nomos FEEDS 2 to 4), and Aletheia's `risk` feed (Aletheia DESIGN 10.8).

It is the only code that knows how the feed is carried: two endpoints that
return JSON Lines, a bearer token, a cursor. The token is Pallas's own, got
from the identity provider by client credentials (PALLAS_NOMOS_CLIENT_ID and
PALLAS_NOMOS_CLIENT_SECRET), or else a static PALLAS_NOMOS_TOKEN. What the lines mean is the
service's to apply (`Service.sync_catalog`). The first read takes a snapshot
and follows the changes after its trailer; every later read asks only for
what came after the cursor last applied."""

from __future__ import annotations

import hashlib
import json
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import httpsafe
from .model import PallasError, Principal

TIMEOUT = 60.0


def parse_lines(text: str, where: str = "feed") -> list[dict[str, Any]]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            raise PallasError("invalid_input", f"line {n} is not JSON", where) from None
    return out


# One per client, kept for the life of the process, so that a token is
# reused across the worker's ticks until it is about to expire.
_CLIENTS: dict[tuple[str, str, str], Any] = {}
_CLIENTS_LOCK = threading.Lock()


def nomos_token(env: Mapping[str, str]) -> str | Callable[[], str] | None:
    """What Pallas reads Nomos with: a token got by client credentials when
    a client is configured, else the static token, if any."""
    client_id = env.get("PALLAS_NOMOS_CLIENT_ID")
    secret = env.get("PALLAS_NOMOS_CLIENT_SECRET")
    if not client_id and not secret:
        return env.get("PALLAS_NOMOS_TOKEN") or None
    if not client_id or not secret:
        raise PallasError(
            "invalid_input",
            "set both PALLAS_NOMOS_CLIENT_ID and PALLAS_NOMOS_CLIENT_SECRET, or neither",
        )
    issuer = env.get("PALLAS_OIDC_ISSUER")
    if not issuer:
        raise PallasError(
            "invalid_input",
            "PALLAS_NOMOS_CLIENT_ID needs PALLAS_OIDC_ISSUER, where tokens come from",
        )
    from .auth import ClientCredentials

    # A changed secret is a new client: never a token got with the old one.
    key = (issuer.rstrip("/"), client_id, hashlib.sha256(secret.encode()).hexdigest())
    with _CLIENTS_LOCK:
        if key not in _CLIENTS:
            _CLIENTS[key] = ClientCredentials(issuer, client_id, secret)
        return _CLIENTS[key].token


def aletheia_token(env: Mapping[str, str]) -> str | Callable[[], str] | None:
    """What Pallas reads Aletheia with: its own client, PALLAS_ALETHEIA_CLIENT_ID
    and PALLAS_ALETHEIA_CLIENT_SECRET, where it has one for Aletheia; else
    the client it reads Nomos with, since both are Pallas signing in as itself;
    else a static PALLAS_ALETHEIA_TOKEN."""
    if env.get("PALLAS_ALETHEIA_CLIENT_ID") or env.get("PALLAS_ALETHEIA_CLIENT_SECRET"):
        return nomos_token(
            {
                "PALLAS_NOMOS_CLIENT_ID": env.get("PALLAS_ALETHEIA_CLIENT_ID", ""),
                "PALLAS_NOMOS_CLIENT_SECRET": env.get("PALLAS_ALETHEIA_CLIENT_SECRET", ""),
                "PALLAS_OIDC_ISSUER": env.get("PALLAS_OIDC_ISSUER", ""),
            }
        )
    if env.get("PALLAS_NOMOS_CLIENT_ID"):
        return nomos_token(env)
    return env.get("PALLAS_ALETHEIA_TOKEN") or None


class HttpFeed:
    """One of Nomos's feeds over HTTPS. `token` is a bearer token, or what
    gives one each time it is asked."""

    feed = "catalog"

    def __init__(
        self,
        base_url: str,
        token: str | Callable[[], str] | None = None,
        feed: str | None = None,
    ):
        self.base = base_url.rstrip("/")
        self.token = token
        self.feed = feed or self.feed

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], feed: str | None = None, base_url: str | None = None
    ) -> HttpFeed:
        return cls(base_url or env["PALLAS_NOMOS_URL"], nomos_token(env), feed)

    @classmethod
    def aletheia(cls, env: Mapping[str, str], base_url: str | None = None) -> HttpFeed:
        """Aletheia's risk feed (Aletheia DESIGN 10.8)."""
        return cls(base_url or env["PALLAS_ALETHEIA_URL"], aletheia_token(env), "risk")

    def _get(self, path: str, **query: str) -> list[dict[str, Any]]:
        url = f"{self.base}/feeds/v1/{self.feed}/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, headers={"Accept": "application/jsonl"})
        token = self.token() if callable(self.token) else self.token
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with httpsafe.urlopen(request, timeout=TIMEOUT) as response:
                return parse_lines(response.read().decode(), url)
        except OSError as e:
            raise PallasError("unavailable", f"could not read {url}: {e}") from e

    def snapshot(self) -> list[dict[str, Any]]:
        return self._get("snapshot")

    def changes(self, after: str) -> list[dict[str, Any]]:
        return self._get("changes", after=after)


class FileFeed:
    """The feed as files, for development and tests: a snapshot file, and
    optionally a file of the changes after it."""

    def __init__(self, snapshot: str | Path, changes: str | Path | None = None):
        self.snapshot_path, self.changes_path = Path(snapshot), changes and Path(changes)

    def snapshot(self) -> list[dict[str, Any]]:
        return parse_lines(self.snapshot_path.read_text(), str(self.snapshot_path))

    def changes(self, after: str) -> list[dict[str, Any]]:
        if not self.changes_path:
            return []
        lines = parse_lines(self.changes_path.read_text(), str(self.changes_path))
        # The cursor is opaque: the lines after it are those after its own line.
        cursors = [ln.get("cursor") for ln in lines]
        return lines[cursors.index(after) + 1 :] if after in cursors else lines


def _more(lines: list[dict[str, Any]]) -> bool:
    """Whether a page of changes says there are more after it
    (FEED-CONVENTION v0.3: the trailer's `more`)."""
    return bool(lines and lines[-1].get("trailer") and lines[-1].get("more"))


def _follow(sync, held, principal: Principal, feed: Any) -> list[dict[str, Any]]:
    """Apply the changes after the cursor held, a page at a time, storing
    the cursor after each page, until the publisher says there is no more."""
    pages = []
    while True:
        cursor = held()
        lines = feed.changes(cursor)
        pages.append(sync(principal, lines, snapshot=False))
        if not _more(lines) or held() == cursor:
            return pages


def _merge(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """One page's result as it always was; several, added together: counts
    summed, lists joined, maps merged, anything else as the last page says."""
    if len(pages) == 1:
        return pages[0]
    out = dict(pages[-1])
    for k, v in pages[-1].items():
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            out[k] = sum(p.get(k, 0) for p in pages)
        elif isinstance(v, list):
            out[k] = [x for p in pages for x in p.get(k, [])]
        elif isinstance(v, dict):
            out[k] = {x: y for p in pages for x, y in p.get(k, {}).items()}
    return out | {"pages": len(pages)}


def pull(service: Any, principal: Principal, feed: Any) -> dict[str, Any]:
    """Bring the catalog up to date: a snapshot the first time, then the
    changes after the cursor held, page by page."""
    out: dict[str, Any] = {}
    if service.catalog_cursor() is None:
        out["snapshot"] = service.sync_catalog(principal, feed.snapshot(), snapshot=True)
    out["changes"] = _merge(_follow(service.sync_catalog, service.catalog_cursor, principal, feed))
    return out


def pull_risk(service: Any, principal: Principal, feed: Any) -> dict[str, Any]:
    """Bring what Aletheia says is at stake up to date, as `pull` does the
    catalog."""
    out: dict[str, Any] = {}
    if service.risk_cursor() is None:
        out["snapshot"] = service.sync_risk(principal, feed.snapshot(), snapshot=True)
    out["changes"] = _merge(_follow(service.sync_risk, service.risk_cursor, principal, feed))
    return out


def pull_connections(service: Any, principal: Principal, feed: Any) -> dict[str, Any]:
    """Bring the connections Nomos reports up to date, from its
    inventory-changes feed, as `pull` does the catalog."""
    out: dict[str, Any] = {}
    if service.connections_cursor() is None:
        out["snapshot"] = service.sync_connections(principal, feed.snapshot(), snapshot=True)
    out["changes"] = _merge(
        _follow(service.sync_connections, service.connections_cursor, principal, feed)
    )
    return out


def pull_results(service: Any, principal: Principal, feed: Any) -> dict[str, Any]:
    """Bring the control results up to date, as `pull` does the catalog."""
    out: dict[str, Any] = {}
    if service.results_cursor() is None:
        out["snapshot"] = service.sync_control_results(principal, feed.snapshot(), snapshot=True)
    out["changes"] = _merge(
        _follow(service.sync_control_results, service.results_cursor, principal, feed)
    )
    return out
