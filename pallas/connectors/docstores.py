"""The document-store connectors (STACK 8; DESIGN 4.3): read the procedures
and guidelines that teams keep elsewhere and Pallas indexes.

For each indexed document, a store is asked for what is at its location now:
- the SHA-256 of its text;
- when the store says it last changed, and the store's revision;
- the text itself, for an agent to compare with the standard it implements.

Or, if there is nothing there, that it is missing. The service records each
reading and says whether the document is unchanged, changed, missing or back
(`Service.record_document_read`). A store reads; it never writes.

- `DriveStore`: Google Drive, API v3. A Google Doc is exported as plain
  text, a Sheet as CSV, a Slides deck as plain text; a PDF's text is
  extracted; any other file is read as UTF-8. Needs a service account with
  `drive.readonly`, which the document is shared with, or which acts as a
  user who can read it.
- `GitHubStore`: the GitHub REST API's contents endpoint, and the commits
  endpoint for when the file last changed. Needs a token that can read the
  repository's contents.

A location is the address a person gave when indexing the document: a
`docs.google.com` or `drive.google.com` link, or `gdrive:<file id>`; a
`github.com/<owner>/<repo>/blob/<ref>/<path>` link, or
`github:<owner>/<repo>/<path>[@<ref>]`."""

from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from ..model import PallasError, Principal
from . import Http, Transport, google_token, load_google_key

MAX_TEXT = 500_000  # characters kept of one document's text


def reading(text: str, changed_at: str | None, revision: str | None, url: str | None) -> dict:
    return {
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "changed_at": changed_at,
        "revision": revision,
        "url": url,
        "text": text,
    }


class DriveStore:
    name = "drive"
    API = "https://www.googleapis.com/drive/v3/files"
    SCOPE = "https://www.googleapis.com/auth/drive.readonly"
    FIELDS = "id,name,mimeType,modifiedTime,version,trashed,webViewLink"
    EXPORT = {
        "application/vnd.google-apps.document": "text/plain",
        "application/vnd.google-apps.spreadsheet": "text/csv",
        "application/vnd.google-apps.presentation": "text/plain",
    }
    _LINK = re.compile(
        r"^https://(?:docs|drive)\.google\.com/.*?(?:/d/|[?&]id=)([A-Za-z0-9_-]{10,})"
    )

    def __init__(self, token: Callable[[], str], transport: Transport | None = None):
        self.token, self.http = token, Http(transport)

    @classmethod
    def from_env(cls, env: Mapping[str, str], transport: Transport | None = None):
        if not env.get("PALLAS_GOOGLE_CREDENTIALS"):
            raise PallasError("invalid_input", "set PALLAS_GOOGLE_CREDENTIALS")
        key = load_google_key(env["PALLAS_GOOGLE_CREDENTIALS"])
        token = google_token(
            Http(transport), key, [cls.SCOPE], subject=env.get("PALLAS_GOOGLE_DRIVE_AS") or None
        )
        return cls(token, transport)

    _ID = re.compile(r"^[A-Za-z0-9_-]+$")

    def claims(self, location: str) -> str | None:
        """The file id a location names, if it is a Drive location. An id is
        letters, digits, `_` and `-`; anything else, such as a `/` or `..`
        that would reach another endpoint with the token, is refused."""
        location = location.strip()
        if location.startswith("gdrive:"):
            fid = location[len("gdrive:") :]
            if fid and not self._ID.match(fid):
                raise PallasError("invalid_input", f"not a Drive file id: {fid}")
            return fid or None
        m = self._LINK.match(location)
        return m.group(1) if m else None

    def read(self, location: str) -> dict[str, Any] | None:
        fid = self.claims(location)
        if not fid:
            raise PallasError("invalid_input", f"not a Drive location: {location}")
        base = f"{self.API}/{urllib.parse.quote(fid, safe='')}"
        meta = self.http.get(
            f"{base}?fields={self.FIELDS}&supportsAllDrives=true", token=self.token, missing_ok=True
        )
        if meta is None:
            return None
        f = meta.json()
        if f.get("trashed"):
            return None
        mime = f.get("mimeType", "")
        if mime in self.EXPORT:
            q = urllib.parse.urlencode({"mimeType": self.EXPORT[mime]})
            body = self.http.get(f"{base}/export?{q}", token=self.token, missing_ok=True)
        elif mime.startswith("application/vnd.google-apps."):
            raise PallasError("unavailable", f"Drive cannot give the text of a {mime}")
        else:
            body = self.http.get(
                f"{base}?alt=media&supportsAllDrives=true", token=self.token, missing_ok=True
            )
        if body is None:
            return None
        if mime == "application/pdf":
            from ..ingest import MARK, extract_pdf

            pages = extract_pdf(body.body)
            text = "\n\n".join(f"{MARK.format(n=i)}\n{p}" for i, p in enumerate(pages, 1))
        else:
            text = body.body.decode("utf-8", "replace").lstrip("﻿")
        return reading(text, f.get("modifiedTime"), f.get("version"), f.get("webViewLink"))


class GitHubStore:
    name = "github"
    _LINK = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+?)/?$")
    _SHORT = re.compile(r"^github:([^/]+)/([^/]+)/(.+?)(?:@([^@/]+))?$")

    def __init__(
        self,
        token: str | None,
        transport: Transport | None = None,
        api: str = "https://api.github.com",
    ):
        self.http, self.api = Http(transport), api.rstrip("/")
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    @classmethod
    def from_env(cls, env: Mapping[str, str], transport: Transport | None = None):
        if not env.get("PALLAS_GITHUB_TOKEN"):
            raise PallasError("invalid_input", "set PALLAS_GITHUB_TOKEN")
        api = env.get("PALLAS_GITHUB_API") or "https://api.github.com"
        return cls(env["PALLAS_GITHUB_TOKEN"], transport, api)

    def claims(self, location: str) -> tuple[str, str, str, str | None] | None:
        """(owner, repo, path, ref) for a GitHub location; ref None is the
        repository's default branch."""
        location = location.strip()
        if m := self._LINK.match(location):
            owner, repo, ref, path = m.groups()
            path = urllib.parse.unquote(path.split("#")[0].split("?")[0])
        elif m := self._SHORT.match(location):
            owner, repo, path, ref = m.groups()
        else:
            return None
        return _name(owner), _name(repo), _repo_path(path), ref

    def read(self, location: str) -> dict[str, Any] | None:
        where = self.claims(location)
        if not where:
            raise PallasError("invalid_input", f"not a GitHub location: {location}")
        owner, repo, path, ref = where
        repo_url = f"{self.api}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(repo)}"
        q = f"?ref={urllib.parse.quote(ref, safe='')}" if ref else ""
        # GitHub answers 404 for a private repository the token cannot read,
        # as for a file that is not there; both are reported as missing.
        r = self.http.get(
            f"{repo_url}/contents/{urllib.parse.quote(path)}{q}", self.headers, missing_ok=True
        )
        if r is None:
            return None
        f = r.json()
        if not isinstance(f, dict) or f.get("type") != "file":
            return None  # a directory, a submodule or a symlink is not a document
        if f.get("encoding") == "base64" and f.get("content"):
            raw = base64.b64decode(f["content"])
        else:  # over 1 MB the contents come only as the raw media type
            raw_r = self.http.get(
                f"{repo_url}/contents/{urllib.parse.quote(path)}{q}",
                self.headers | {"Accept": "application/vnd.github.raw+json"},
                missing_ok=True,
            )
            if raw_r is None:
                return None
            raw = raw_r.body
        params = {"path": path, "per_page": "1"} | ({"sha": ref} if ref else {})
        commits = self.http.get_ok(
            f"{repo_url}/commits?{urllib.parse.urlencode(params)}", self.headers
        )
        last = (commits.json() or [{}])[0]
        changed_at = ((last.get("commit") or {}).get("committer") or {}).get("date")
        text = raw.decode("utf-8", "replace").lstrip("﻿")
        # The revision is the commit that last changed the file, falling back
        # to the file's blob sha.
        return reading(text, changed_at, last.get("sha") or f.get("sha"), f.get("html_url"))


_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def _name(part: str) -> str:
    """An owner or repository name: GitHub allows letters, digits, `.`, `_`
    and `-`, and never `.` or `..` alone."""
    if not _NAME.match(part) or part in (".", ".."):
        raise PallasError("invalid_input", f"not a GitHub owner or repository: {part}")
    return part


def _repo_path(path: str) -> str:
    """A path within a repository, refused if a segment is empty, `.` or
    `..`, or it holds a backslash or a control character: any of these could
    take the request, and its token, to another endpoint of the API."""
    parts = path.split("/")
    if (
        any(p in ("", ".", "..") for p in parts)
        or "\\" in path
        or any(ord(c) < 32 or ord(c) == 127 for c in path)
    ):
        raise PallasError("invalid_input", f"not a path within a repository: {path}")
    return path


STORES: dict[str, type[DriveStore] | type[GitHubStore]] = {
    "drive": DriveStore,
    "github": GitHubStore,
}


def from_env(env: Mapping[str, str], transport: Transport | None = None) -> list[Any]:
    """The stores `PALLAS_DOCUMENT_STORES` names (comma-separated)."""
    names = [n.strip() for n in env.get("PALLAS_DOCUMENT_STORES", "").split(",") if n.strip()]
    if unknown := [n for n in names if n not in STORES]:
        raise PallasError(
            "invalid_input", f"no document store {unknown[0]}; there are drive, github"
        )
    return [STORES[n].from_env(env, transport) for n in names]


def read_all(
    service: Any, principal: Principal, stores: list[Any], only: str | None = None
) -> dict[str, Any]:
    """Read every indexed document from the store its location names, and
    record what was read. A store that fails on one document does not stop
    the others."""
    out: dict[str, Any] = {
        k: [] for k in ("first_read", "unchanged", "changed", "missing", "back", "no_store")
    }
    out["failed"] = {}
    for d in service.indexed_documents():
        if only and d["id"] != only:
            continue
        try:
            store = next((s for s in stores if s.claims(d["untrusted_location"])), None)
            if store is None:
                out["no_store"].append(d["id"])
                continue
            got = store.read(d["untrusted_location"])
            if got is not None and len(got["text"]) > MAX_TEXT:
                got = got | {"text": got["text"][:MAX_TEXT], "truncated": True}
            done = service.record_document_read(principal, d["id"], store.name, got)
        except PallasError as e:
            out["failed"][d["id"]] = e.message
            continue
        out[done["outcome"]].append(d["id"])
    return out
