"""The watch list and change events (DESIGN 7.4)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import fetching
from .authority import GOVERNANCE
from .catalog import Licence, slug
from .jobs import PLATFORM
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, new_id

EVENT_KINDS = {"new_version", "amendment", "withdrawal", "guidance", "other"}


class WatchMixin(Mixin):
    """The part of the service that watches publishers."""

    def add_watch(
        self,
        principal: Principal,
        *,
        name: str,
        publisher: str,
        url: str,
        source_key: str | None,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Put a publisher's page or feed on the watch list. The list is the
        governance function's: it is the whole of what Pallas will fetch."""
        rationale = self._text(rationale, "rationale")
        if not url.startswith("https://"):
            raise PallasError("invalid_input", "an https address", "url")
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            wid = f"wat_{slug(name)}"
            if tx.get("watch", wid) is not None:
                raise PallasError("conflict", f"{wid} is already watched")
            watch = {
                "name": self._text(name, "name"),
                "publisher": self._text(publisher, "publisher"),
                "url": url,
                "source_key": slug(source_key) if source_key else None,
                "last": None,
            }
            result = {"watch_id": wid}
            tx.append(
                "watch_added",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="watch", id=wid, data=watch)],
                idempotency_key=idempotency_key,
            )
        return result

    def set_watch_import(
        self,
        principal: Principal,
        watch_id: str,
        *,
        licence: Licence | None,
        rationale: str,
        idempotency_key: str,
        url: str | None = None,
        queue_mapping: bool = False,
    ) -> dict[str, Any]:
        """Have the worker import a watched publisher's OSCAL catalog on its
        own, whenever the file changes: the watch's address or `url` on the
        same host, under the watch's source key and publisher, with these
        licence terms. With `queue_mapping`, the new requirements are cut
        into Mapping jobs as well. No licence turns it off. Importing adopts
        nothing (DESIGN 7.3), so nothing here waits for a person."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            self._require_earned(tx, principal, "set_watch_import")
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            watch, url = self._watched(tx, watch_id, url)
            if licence is not None and not watch.get("source_key"):
                raise PallasError(
                    "invalid_input", "the watch names no source to import it as", "watch_id"
                )
            settings = (
                None
                if licence is None
                else {
                    "url": url,
                    "licence": licence.model_dump(),
                    "queue_mapping": bool(queue_mapping),
                    "last": None,
                }
            )
            result = {"watch_id": watch_id, "import": settings}
            tx.append(
                "watch_import_set",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="watch", id=watch_id, data=watch | {"import": settings})],
                idempotency_key=idempotency_key,
            )
        return result

    def _import_watched(
        self, wid: str, download: Callable[[str], bytes], out: dict[str, Any]
    ) -> None:
        """Import a watch's file if it changed since it was last imported.
        A failure is reported in `out` and stops nothing else."""
        with self.store.reader() as r:
            watch = r.need("watch", wid)
        settings = watch.get("import")
        if not settings:
            return
        try:
            content = download(settings["url"])
            with self.store.transaction() as tx:
                digest = tx.put_material(content, "application/oscal+json", settings["url"])
            if settings.get("last") and settings["last"]["material"] == digest:
                return
            result = self.import_oscal_catalog(
                PLATFORM,
                content,
                key=watch["source_key"],
                name=watch["name"],
                publisher=watch["publisher"],
                licence=Licence(**settings["licence"]),
                origin=settings["url"],
                rationale=f"The file on the watch list changed: {settings['url']}",
                idempotency_key=f"autoimport:{wid}:{digest}",
            )
            done = {"watch_id": wid} | {
                k: result[k]
                for k in ("source_id", "version", "new_version", "added", "changed", "removed")
            }
            if settings.get("queue_mapping"):
                done["mapping_jobs"] = self.queue_mapping_jobs(PLATFORM, result["source_id"])[
                    "jobs"
                ]
            with self.store.transaction() as tx:
                current = tx.need("watch", wid)
                last = {"material": digest, "source_id": result["source_id"]}
                last["imported_at"] = self.store.clock().isoformat()
                tx.append(
                    "watch_imported",
                    PLATFORM,
                    "Imported",
                    payload={"result": done},
                    ops=[
                        Op(
                            op="put",
                            kind="watch",
                            id=wid,
                            data=current | {"import": settings | {"last": last}},
                        )
                    ],
                )
            out["imported"].append(done)
        except PallasError as e:
            out["failed"].append({"watch_id": wid, "why": f"importing: {e.message}"})
        except ValueError as e:  # not an OSCAL catalog
            out["failed"].append({"watch_id": wid, "why": f"importing: {e}"})

    def list_watches(self) -> list[dict[str, Any]]:
        with self.store.reader() as r:
            return [{"id": i, **w} for i, w in r.list("watch")]

    def fetch_watches(
        self,
        principal: Principal,
        fetch: Callable[[str], bytes] = fetching.fetch,
        download: Callable[[str], bytes] | None = None,
    ) -> dict[str, Any]:
        """Read every address on the watch list. What is new is kept whole;
        where the words changed since last time, a job is queued for an
        agent to say whether it matters. The first reading of an address is
        only kept: there is nothing yet to compare it with. A watch set to
        import (`set_watch_import`) has its file imported whenever it
        changed."""
        with self.store.reader() as r:
            self._require_or_platform(r, principal, GOVERNANCE)
            watches = r.list("watch")
        out: dict[str, Any] = {
            "fetched": 0,
            "unchanged": 0,
            "failed": [],
            "jobs": [],
            "imported": [],
        }
        for wid, watch in watches:
            if watch.get("import"):
                self._import_watched(wid, download or fetching.download, out)
            try:
                content = fetch(watch["url"])
            except PallasError as e:
                out["failed"].append({"watch_id": wid, "why": e.message})
                continue
            out["fetched"] += 1
            with self.store.transaction() as tx:
                digest = tx.put_material(content, "application/octet-stream", watch["url"])
                last = watch["last"]
                if last and last["material"] == digest:
                    out["unchanged"] += 1
                    continue
                at = self.store.clock().isoformat()
                tx.append(
                    "watch_fetched",
                    principal,
                    "Fetched",
                    ops=[
                        Op(
                            op="put",
                            kind="watch",
                            id=wid,
                            # As it is now: importing may have changed it.
                            data=tx.need("watch", wid)
                            | {"last": {"material": digest, "fetched_at": at}},
                        )
                    ],
                )
            if not last:
                continue
            diff = fetching.changes(
                fetching.readable(self.store.material(last["material"])),
                fetching.readable(content),
            )
            if not (diff["added"] or diff["removed"]):
                out["unchanged"] += 1  # only the markup moved
                continue
            out["jobs"].append(
                self.create_job(
                    principal,
                    "watch",
                    f"Something changed at {watch['publisher']} about {watch['name']}. "
                    "Does it matter?",
                    {
                        "item_ids": [wid],
                        "material": digest,
                        "previous": last["material"],
                        "fetched_at": at,
                    },
                    f"watchjob:{wid}:{digest[-12:]}",
                )["job_id"]
            )
        return out

    def _view_watch(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """What changed at one publisher's address since it was last read,
        worked out by code, and what Pallas holds from that source."""
        ctx = job["context"]
        [wid] = ctx["item_ids"]
        watch = r.need("watch", wid)
        diff = fetching.changes(
            fetching.readable(self.store.material(ctx["previous"])),
            fetching.readable(self.store.material(ctx["material"])),
        )
        held = [
            {"source_id": i, "version": s["version"], "state": s["state"]}
            for i, s in r.list("source")
            if watch["source_key"] and s["key"] == watch["source_key"]
        ]
        return {
            "watch": {k: watch[k] for k in ("name", "publisher", "url")},
            "fetched_at": ctx["fetched_at"],
            "versions_held": held,
            "untrusted_added": diff["added"][: fetching.SHOWN],
            "untrusted_removed": diff["removed"][: fetching.SHOWN],
            "lines_not_shown": max(len(diff["added"]) - fetching.SHOWN, 0)
            + max(len(diff["removed"]) - fetching.SHOWN, 0),
        }

    def record_change_event(
        self,
        principal: Principal,
        *,
        kind: str,
        summary: str,
        confidence: float,
        idempotency_key: str,
        version: str | None = None,
    ) -> dict[str, Any]:
        """The Watch agent records that something changed at the publisher
        its job is about. It was found at the source's named publisher, so
        it is confirmed. Recording it is a fact; what follows from it is
        for people (DESIGN 7.3)."""
        if kind not in EVENT_KINDS:
            raise PallasError("invalid_input", f"one of {sorted(EVENT_KINDS)}", "kind")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            job = self._job(tx, principal)
            self._within_job(tx, principal, "record_change_event", None)
            [wid] = job["context"]["item_ids"]
            watch = tx.need("watch", wid)
            eid = new_id("evt")
            event = {
                "kind": kind,
                "summary": self._text(summary, "summary"),
                "version": version,
                "confidence": confidence,
                "state": "confirmed",
                "watch_id": wid,
                "source_key": watch["source_key"],
                "publisher": watch["publisher"],
                "found_at": watch["url"],
                "found_on": job["context"]["fetched_at"],
                "material": job["context"]["material"],
                "reported_by": principal.id,
                "outcome": None,
            }
            result = {"outcome": "applied", "event_id": eid, "state": "confirmed"}
            entry = tx.append(
                "change_event_recorded",
                principal,
                event["summary"],
                payload={"result": result},
                ops=[Op(op="put", kind="change_event", id=eid, data=event)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    def report_change_event(
        self,
        principal: Principal,
        *,
        summary: str,
        rationale: str,
        idempotency_key: str,
        source_key: str | None = None,
        seen_at: str | None = None,
    ) -> dict[str, Any]:
        """Anyone reports something they saw: a new regulation, an amended
        standard. It is held as unconfirmed until the publisher's own page
        has been fetched and bears it out (DESIGN 7.4)."""
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            self._within_job(tx, principal, "report_change_event", None)
            eid = new_id("evt")
            event = {
                "kind": "other",
                "summary": self._text(summary, "summary"),
                "version": None,
                "confidence": None,
                "state": "unconfirmed",
                "watch_id": None,
                "source_key": slug(source_key) if source_key else None,
                "publisher": None,
                "found_at": seen_at,
                "found_on": self.store.clock().isoformat(),
                "material": None,
                "reported_by": principal.id,
                "outcome": None,
            }
            result = {"outcome": "applied", "event_id": eid, "state": "unconfirmed"}
            entry = tx.append(
                "change_event_reported",
                principal,
                self._text(rationale, "rationale"),
                payload={"result": result},
                ops=[Op(op="put", kind="change_event", id=eid, data=event)],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}

    @staticmethod
    def _event_out(eid: str, e: dict[str, Any]) -> dict[str, Any]:
        """An event as shown: what was found outside is marked as such."""
        out = {"id": eid} | {k: v for k, v in e.items() if k not in ("found_at", "material")}
        out["untrusted_found_at"] = e["found_at"]
        out["open"] = e["outcome"] is None
        return out

    def list_change_events(
        self, state: str | None = None, open_only: bool = False
    ) -> list[dict[str, Any]]:
        with self.store.reader() as r:
            rows = r.list("change_event", where={"state": state} if state else None)
        events = [self._event_out(i, e) for i, e in rows]
        return [e for e in events if e["open"] or not open_only]

    def get_change_event(self, event_id: str) -> dict[str, Any]:
        with self.store.reader() as r:
            e = r.get("change_event", event_id)
            if e is None:
                raise PallasError("not_found", f"no change event {event_id}")
            jobs = [
                {"job_id": i, "role": j["role"], "status": j["status"], "summary": j["summary"]}
                for i, j in r.list("job")
                if j["context"].get("event_id") == event_id
            ]
        return self._event_out(event_id, e) | {"jobs": jobs}

    def close_change_event(
        self, principal: Principal, event_id: str, outcome: str, idempotency_key: str
    ) -> dict[str, Any]:
        """The governance function records how an event ended, which may be
        that nothing needed doing. Every event ends in a recorded outcome."""
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if principal.job_id is not None:
                raise PallasError("not_permitted_for_tier", "a platform agent cannot decide")
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            e = tx.get("change_event", event_id)
            if e is None:
                raise PallasError("not_found", f"no change event {event_id}")
            if e["outcome"] is not None:
                raise PallasError("conflict", "the event already has an outcome")
            result = {"event_id": event_id, "outcome": self._text(outcome, "outcome")}
            entry = tx.append(
                "change_event_closed",
                principal,
                result["outcome"],
                payload={"result": result},
                ops=[
                    Op(
                        op="put",
                        kind="change_event",
                        id=event_id,
                        data=e | {"outcome": result["outcome"], "closed_by": principal.id},
                    )
                ],
                idempotency_key=idempotency_key,
            )
        return result | {"ledger_ref": [entry.id]}
