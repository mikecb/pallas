"""What a change to a source means for the record (DESIGN 7.1, 7.4)."""

from __future__ import annotations

from typing import Any

from .authority import GOVERNANCE
from .controls import mapping_id
from .crosswalks import norm_ref
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    def words(q: dict[str, Any]) -> str:
        return " ".join(f"{q['title']} {q['text'] or ''}".split()).lower()

    return words(a) == words(b)


class ImpactMixin(Mixin):
    """The part of the service that follows a change through the record."""

    @staticmethod
    def _versions(r: Reader, old_id: str, new_id: str) -> dict[str, Any]:
        """Two versions of a source compared by requirement reference. Code,
        with no judgement in it (STACK 6.2)."""
        for sid in (old_id, new_id):
            if r.get("source", sid) is None:
                raise PallasError("not_found", f"no source {sid}")

        def controls(sid: str) -> dict[str, tuple[str, dict[str, Any]]]:
            return {
                norm_ref(q["ref"]): (rid, q)
                for rid, q in r.list("requirement", where={"source_id": sid})
                if q["level"] == "control" and not q["withdrawn"]
            }

        old, new = controls(old_id), controls(new_id)
        return {
            "unchanged": [
                (old[k], new[k]) for k in new if k in old and _same(old[k][1], new[k][1])
            ],
            "reworded": [
                (old[k], new[k]) for k in new if k in old and not _same(old[k][1], new[k][1])
            ],
            "added": [new[k] for k in new if k not in old],
            "removed": [old[k] for k in old if k not in new],
        }

    def compare_source_versions(self, old_id: str, new_id: str) -> dict[str, Any]:
        """The differences between two versions of a source, by requirement:
        added, removed, reworded, and how many are unchanged."""
        with self.store.reader() as r:
            c = self._versions(r, old_id, new_id)

        def brief(pair: tuple[str, dict[str, Any]]) -> dict[str, Any]:
            return {"requirement_id": pair[0], "ref": pair[1]["ref"], "title": pair[1]["title"]}

        return {
            "from": old_id,
            "to": new_id,
            "unchanged": len(c["unchanged"]),
            "reworded": [
                brief(new)
                | {
                    "was": old[0],
                    "untrusted_before": old[1]["text"],
                    "untrusted_after": new[1]["text"],
                }
                for old, new in c["reworded"]
            ],
            "added": [brief(x) for x in c["added"]],
            "removed": [brief(x) for x in c["removed"]],
        }

    @staticmethod
    def _mappings_from(r: Reader, requirement_id: str) -> list[dict[str, Any]]:
        return [
            m
            for _, m in r.list("mapping", where={"from": {"requirement_id": requirement_id}})
            if m["relationship"] != "no_relationship"
        ]

    def queue_impact_job(
        self,
        principal: Principal,
        event_id: str,
        from_source: str,
        to_source: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Follow a change event through the record. Where a requirement of
        the new version reads the same as in the old, its mappings are
        carried over by code: the same words map to the same controls. What
        was reworded or added is left for an agent, with the company's
        documents that rest on the controls affected."""
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            if tx.get("change_event", event_id) is None:
                raise PallasError("not_found", f"no change event {event_id}")
            c = self._versions(tx, from_source, to_source)
            ops = []
            for (old_id, _), (new_id, _) in c["unchanged"]:
                for m in self._mappings_from(tx, old_id):
                    mid = mapping_id(new_id, m["common_control_id"])
                    if tx.get("mapping", mid) is None:
                        carried = m | {
                            "from": {"requirement_id": new_id},
                            "origin": {"kind": "carried", "from_requirement": old_id},
                            "rationale": "Reads the same as in the version before.",
                        }
                        ops.append(Op(op="put", kind="mapping", id=mid, data=carried))
            touched = {
                m["common_control_id"]
                for old, _ in c["reworded"]
                for m in self._mappings_from(tx, old[0])
            } | {
                m["common_control_id"]
                for old in c["removed"]
                for m in self._mappings_from(tx, old[0])
            }
            documents = sorted(
                {
                    found["document_id"]
                    for _, m in tx.list("mapping")
                    if m["common_control_id"] in touched and "statement_id" in m["from"]
                    if (found := self._statement(tx, m["from"]["statement_id"]))
                }
            )
            todo = [new[0] for _, new in c["reworded"]] + [x[0] for x in c["added"]]
            result = {
                "event_id": event_id,
                "carried_over": len(ops),
                "for_the_agent": len(todo),
                "documents": documents,
            }
            tx.append(
                "mappings_carried",
                principal,
                f"Carried over from {from_source} to {to_source}",
                payload={"result": result},
                ops=ops,
                idempotency_key=idempotency_key,
            )
        job = self.create_job(
            principal,
            "impact",
            "A source has a new version. Say what it means for the mappings and for the "
            "company's own documents.",
            {
                "event_id": event_id,
                "from": from_source,
                "to": to_source,
                "item_ids": todo + documents,
            },
            f"impactjob:{event_id}:{to_source}",
        )
        return result | {"job_id": job["job_id"]}

    def _view_impact(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """The event, the two versions compared, what each changed
        requirement used to map to, and the company's statements that rest
        on the controls affected."""
        ctx = job["context"]
        c = self._versions(r, ctx["from"], ctx["to"])
        event = r.need("change_event", ctx["event_id"])

        def was(old_id: str) -> list[dict[str, Any]]:
            return [
                {"common_control_id": m["common_control_id"], "relationship": m["relationship"]}
                for m in self._mappings_from(r, old_id)
            ]

        documents = []
        for did in ctx["item_ids"]:
            if not did.startswith("doc_"):
                continue
            doc = self._doc(r, did)
            v = r.need("document_version", f"{did}@{doc['version']}")
            documents.append(
                {
                    "document_id": did,
                    "title": doc["title"],
                    "kind": doc["kind"],
                    "markdown": v["markdown"],
                    "statements": [
                        {
                            "id": i,
                            "text": t,
                            "maps_to": [
                                m["common_control_id"]
                                for _, m in r.list("mapping", where={"from": {"statement_id": i}})
                            ],
                        }
                        for i, t in v["statements"].items()
                    ],
                }
            )
        return {
            "event": {
                "kind": event["kind"],
                "summary": event["summary"],
                "version": event["version"],
            },
            "from": ctx["from"],
            "to": ctx["to"],
            "unchanged_and_carried_over": len(c["unchanged"]),
            "reworded": [
                {
                    "requirement_id": new[0],
                    "ref": new[1]["ref"],
                    "untrusted_before": old[1]["text"],
                    "untrusted_after": new[1]["text"],
                    "mapped_before": was(old[0]),
                }
                for old, new in c["reworded"]
            ],
            "added": [
                {
                    "requirement_id": x[0],
                    "ref": x[1]["ref"],
                    "title": x[1]["title"],
                    "untrusted_text": x[1]["text"],
                }
                for x in c["added"]
            ],
            "removed": [
                {"ref": x[1]["ref"], "title": x[1]["title"], "mapped_before": was(x[0])}
                for x in c["removed"]
            ],
            "documents": documents,
        }
