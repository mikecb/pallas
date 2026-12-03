"""The adapter that reads Nomos's `catalog` feed (Nomos FEEDS 2, 3).

It is the only code that knows how the feed is carried: two endpoints that
return JSON Lines, a bearer token, a cursor. What the lines mean is the
service's to apply (`Service.sync_catalog`). The first read takes a snapshot
and follows the changes after its trailer; every later read asks only for
what came after the cursor last applied."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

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


class HttpCatalog:
    """Nomos's catalog feed over HTTPS."""

    def __init__(self, base_url: str, token: str | None = None):
        self.base = base_url.rstrip("/")
        self.token = token

    def _get(self, path: str, **query: str) -> list[dict[str, Any]]:
        url = f"{self.base}/feeds/v1/catalog/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, headers={"Accept": "application/jsonl"})
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - https from config
                return parse_lines(response.read().decode(), url)
        except OSError as e:
            raise PallasError("unavailable", f"could not read {url}: {e}") from e

    def snapshot(self) -> list[dict[str, Any]]:
        return self._get("snapshot")

    def changes(self, after: str) -> list[dict[str, Any]]:
        return self._get("changes", after=after)


class FileCatalog:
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


def pull(service: Any, principal: Principal, feed: Any) -> dict[str, Any]:
    """Bring the catalog up to date: a snapshot the first time, then the
    changes after the cursor held."""
    out: dict[str, Any] = {}
    cursor = service.catalog_cursor()
    if cursor is None:
        out["snapshot"] = service.sync_catalog(principal, feed.snapshot(), snapshot=True)
        cursor = service.catalog_cursor()
    out["changes"] = service.sync_catalog(principal, feed.changes(cursor), snapshot=False)
    return out
