"""Fetching what publishers publish (STACK 6.1).

Agents do not browse. This is the code that reads one address on the watch
list and hands back what is there, and the code that says what changed
since last time. An agent is given the difference and decides whether it
matters; it holds no tool that fetches anything."""

from __future__ import annotations

import difflib
import urllib.request
from html.parser import HTMLParser

from . import httpsafe
from .model import PallasError

LIMIT = 5_000_000  # bytes; a publisher's page or feed, not a download
# A publisher's catalog or crosswalk, whole: NIST's SP 800-53 catalog is
# about 10 MB of JSON.
DOWNLOAD_LIMIT = 64_000_000
SHOWN = 60  # changed lines an agent is shown from each side


def fetch(url: str) -> bytes:
    """What is at an https address, whole."""
    if not url.startswith("https://"):
        raise PallasError("invalid_input", "only https addresses are fetched", "url")
    request = urllib.request.Request(url, headers={"User-Agent": "pallas-watch"})
    try:
        with httpsafe.urlopen(request, timeout=30) as response:
            return response.read(LIMIT + 1)[:LIMIT]
    except OSError as e:
        raise PallasError("conflict", f"could not fetch {url}: {e}") from e


def download(url: str) -> bytes:
    """A file at an https address, whole, or refused: a catalog cut short
    is not a smaller catalog."""
    if not url.startswith("https://"):
        raise PallasError("invalid_input", "only https addresses are fetched", "url")
    request = urllib.request.Request(url, headers={"User-Agent": "pallas-import"})
    try:
        with httpsafe.urlopen(request, timeout=120) as response:
            content = response.read(DOWNLOAD_LIMIT + 1)
    except OSError as e:
        raise PallasError("conflict", f"could not fetch {url}: {e}") from e
    if len(content) > DOWNLOAD_LIMIT:
        raise PallasError("invalid_input", f"{url} is larger than {DOWNLOAD_LIMIT} bytes", "url")
    return content


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        self._skip += tag in ("script", "style", "noscript")

    def handle_endtag(self, tag):
        self._skip -= tag in ("script", "style", "noscript") and self._skip > 0

    def handle_data(self, data):
        text = " ".join(data.split())
        if text and not self._skip:
            self.lines.append(text)


def readable(content: bytes) -> list[str]:
    """The words on a page, a line to each run of text, without markup,
    scripts or styling. Plain text and feeds come through line by line."""
    text = content.decode("utf-8", errors="replace")
    if "<" not in text[:2000]:
        return [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    parser = _Text()
    parser.feed(text)
    return parser.lines


def changes(before: list[str], after: list[str]) -> dict[str, list[str]]:
    """The lines that were added and the lines that went, in order."""
    added, removed = [], []
    for line in difflib.ndiff(before, after):
        if line.startswith("+ "):
            added.append(line[2:])
        elif line.startswith("- "):
            removed.append(line[2:])
    return {"added": added, "removed": removed}
