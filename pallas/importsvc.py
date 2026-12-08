"""Bringing in what a publisher publishes, by the tool interface (STACK 17).

An agent asks for a source or a crosswalk to be imported by naming an entry
on the watch list; code fetches the file. The watch list is the governance
function's, so the publisher recorded is the one the governance function
named for that address, never one the caller asserts, and nothing is fetched
from a host that is not on the list. Importing adopts nothing: it is
auto-apply (DESIGN 7.3), and adopting a version stays a person's act."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import catalog, crosswalks, fetching, httpsafe, oscal
from .authority import GOVERNANCE
from .catalog import Licence
from .mixin import Mixin
from .model import PallasError, Principal
from .store import Reader

Fetch = Callable[[str], bytes]


class ImportMixin(Mixin):
    """The part of the service that imports from a watched publisher."""

    def _watched(self, r: Reader, watch_id: str, url: str | None) -> tuple[dict[str, Any], str]:
        """The watch, and the address to read: the watch's own, or another
        file at the same publisher's host."""
        watch = r.get("watch", watch_id)
        if watch is None:
            raise PallasError("not_found", f"no watch {watch_id}", "watch_id")
        url = url or watch["url"]
        if not url.startswith("https://"):
            raise PallasError("invalid_input", "an https address", "url")
        if httpsafe.origin(url) != httpsafe.origin(watch["url"]):
            host = httpsafe.origin(watch["url"])[1]
            raise PallasError(
                "invalid_input",
                f"the file must be at the watched publisher's address ({host})",
                "url",
            )
        return watch, url

    def import_watched_source(
        self,
        principal: Principal,
        watch_id: str,
        *,
        licence: Licence,
        rationale: str,
        idempotency_key: str,
        url: str | None = None,
        key: str | None = None,
        name: str | None = None,
        version: str | None = None,
        dry_run: bool = False,
        fetch: Fetch | None = None,
    ) -> dict[str, Any]:
        """Import one version of a source from an OSCAL catalog its watched
        publisher publishes. With `dry_run`, say what would be imported and
        write nothing."""
        with self.store.reader() as r:
            self._require(r, principal, GOVERNANCE)
            self._require_earned(r, principal, "import_source")
            watch, url = self._watched(r, watch_id, url)
        key = key or watch.get("source_key")
        if not key:
            raise PallasError("invalid_input", "the watch names no source; give key", "key")
        content = (fetch or fetching.download)(url)
        if not dry_run:
            result = self.import_oscal_catalog(
                principal,
                content,
                key=key,
                name=name or watch["name"],
                publisher=watch["publisher"],
                licence=licence,
                origin=url,
                rationale=rationale,
                idempotency_key=idempotency_key,
                version=version,
            )
            return result | {"publisher": watch["publisher"], "origin": url}
        parsed = oscal.parse_catalog(content)
        version = (version or parsed.metadata.version).strip()
        src = catalog.source_id(key, version)
        wanted, _ = catalog.requirements(parsed, src, licence)
        with self.store.reader() as r:
            have = dict(r.list("requirement", where={"source_id": src}))
            new = r.get("source", src) is None
        return {
            "dry_run": True,
            "source_id": src,
            "title": parsed.metadata.title,
            "version": version,
            "publisher": watch["publisher"],
            "origin": url,
            "new_version": new,
            "requirements": len(wanted),
            "added": len([i for i in wanted if i not in have]),
            "changed": len([i for i in wanted if i in have and have[i] != wanted[i]]),
            "removed": len([i for i in have if i not in wanted]),
            "text_withheld": not licence.store_text,
        }

    def import_watched_crosswalk(
        self,
        principal: Principal,
        watch_id: str,
        *,
        from_source: str,
        to_source: str,
        rationale: str,
        idempotency_key: str,
        url: str | None = None,
        format: str = "pallas",
        target: str | None = None,
        fetch: Fetch | None = None,
    ) -> dict[str, Any]:
        """Record a crosswalk its watched publisher publishes, and the
        mappings that follow from it."""
        with self.store.reader() as r:
            self._require(r, principal, GOVERNANCE)
            self._require_earned(r, principal, "import_crosswalk")
            watch, url = self._watched(r, watch_id, url)
        if format == "nist-csf2-xlsx" and not target:
            raise PallasError("invalid_input", "target is needed for nist-csf2-xlsx", "target")
        if format not in ("pallas", "nist-csf2-xlsx"):
            raise PallasError("invalid_input", "pallas or nist-csf2-xlsx", "format")
        content = (fetch or fetching.download)(url)
        crosswalk = (
            crosswalks.from_nist_csf2_xlsx(content, target or "")
            if format == "nist-csf2-xlsx"
            else crosswalks.from_json(content)
        )
        result = self.import_crosswalk(
            principal,
            crosswalk,
            from_source=from_source,
            to_source=to_source,
            content=content,
            origin=url,
            rationale=rationale,
            idempotency_key=idempotency_key,
        )
        return result | {"publisher": watch["publisher"], "origin": url}
