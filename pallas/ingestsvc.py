"""Ingesting a source from text, with an agent proposing the split into
requirements and a person accepting it (DESIGN 7.1, STACK 6.2)."""

from __future__ import annotations

import json
from typing import Any

from . import catalog, ingest
from .authority import DECIDED_BY_GOVERNANCE, GOVERNANCE
from .catalog import Licence
from .mixin import Mixin
from .model import Op, PallasError, Principal
from .store import Reader, Transaction

VERBATIM = 0.9  # the least of a requirement's wording that must be the publisher's


class IngestMixin(Mixin):
    """The part of the service that deals in sources read as text."""

    def start_text_ingest(
        self,
        principal: Principal,
        pages: list[str],
        *,
        key: str,
        name: str,
        version: str,
        publisher: str,
        licence: Licence,
        origin: str,
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Keep the text of a source, cut it into sections, and queue a job
        for each. Nothing becomes a requirement until a person accepts what
        an agent proposes for a section."""
        rationale = self._text(rationale, "rationale")
        if not any(p.strip() for p in pages):
            raise PallasError("invalid_input", "there is no text to read", "file")
        src = catalog.source_id(self._text(key, "key"), self._text(version, "version"))
        iid = f"ing_{src.removeprefix('src_')}"
        cut = ingest.sections(pages)
        with self.store.transaction() as tx:
            self._require(tx, principal, GOVERNANCE)
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            if tx.get("ingest", iid) is not None or tx.get("source", src) is not None:
                raise PallasError("conflict", f"{src} is already held or being read")
            digest = tx.put_material(json.dumps(pages).encode(), "application/json", origin)
            record = {
                "source_id": src,
                "source": {
                    "key": catalog.slug(key),
                    "name": self._text(name, "name"),
                    "version": version,
                    "publisher": self._text(publisher, "publisher"),
                    "licence": licence.model_dump(),
                    "origin": origin,
                },
                "material": digest,
                "pages": len(pages),
                "sections": cut,
            }
            result = {"ingest_id": iid, "source_id": src, "pages": len(pages), "sections": len(cut)}
            tx.append(
                "ingest_started",
                principal,
                rationale,
                payload={"result": result},
                ops=[Op(op="put", kind="ingest", id=iid, data=record)],
                idempotency_key=idempotency_key,
            )
        jobs = [
            self.create_job(
                principal,
                "ingest",
                f"Split pages {s['first_page']} to {s['last_page']} of {name} {version} "
                "into its requirements.",
                {"ingest_id": iid, "section": n, "item_ids": [f"{iid}#{n}"]},
                f"ingestjob:{iid}:{n}",
            )["job_id"]
            for n, s in enumerate(cut)
        ]
        return result | {"jobs": jobs}

    def _section(
        self, r: Reader, job: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, int], str]:
        record = r.need("ingest", job["context"]["ingest_id"])
        section = record["sections"][job["context"]["section"]]
        pages = json.loads(self.store.material(record["material"]))
        return record, section, ingest.section_text(pages, section)

    def _view_ingest(self, r: Reader, job: dict[str, Any]) -> dict[str, Any]:
        """One section of the source as extracted, page by page, and the
        references already taken from other sections (those a person has
        accepted and those still waiting for one), and the parents other
        sections name that nobody has taken yet."""
        record, section, text = self._section(r, job)
        iid = job["context"]["ingest_id"]
        held = [q for _, q in r.list("requirement", where={"source_id": record["source_id"]})]
        earlier = {q["ref"] for q in held}
        named = {q["parent_ref"] for q in held if q.get("parent_ref") and not q["parent_id"]}
        for _, p in r.list("proposal", where={"state": "open"}):
            change = p["change"]
            if change["type"] == "add_requirements" and change["ingest_id"] == iid:
                if change["section"] != job["context"]["section"]:
                    earlier |= {q["ref"] for q in change["requirements"]}
                    named |= {q["parent_ref"] for q in change["requirements"] if q["parent_ref"]}
        return {
            "source": {k: record["source"][k] for k in ("name", "version", "publisher")},
            "section": {
                "number": job["context"]["section"] + 1,
                "of": len(record["sections"]),
                **section,
            },
            "already_taken": sorted(earlier, key=ingest.ref_order),
            "parents_not_yet_taken": sorted(named - earlier, key=ingest.ref_order),
            "untrusted_text": text,
        }

    def submit_requirements(
        self,
        principal: Principal,
        requirements: list[dict[str, Any]],
        rationale: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """The Ingest agent's split of its section into requirements. Each is
        checked against the section: its wording must be the publisher's,
        and its page must be one of the section's. What passes becomes a
        proposal for the governance function; it is never applied without a
        person (STACK 6.2)."""
        rationale = self._text(rationale, "rationale")
        with self.store.transaction() as tx:
            if done := tx.entry_for_key(principal.id, idempotency_key):
                return done.payload["result"]
            job = self._job(tx, principal)
            self._within_job(tx, principal, "submit_requirements", None)
            record, section, text = self._section(tx, job)
            clean, seen = [], set()
            for n, q in enumerate(requirements):
                where = f"requirements[{n}]"
                ref = self._text(str(q.get("ref", "")), f"{where}.ref")
                heading = bool(q.get("heading"))
                title = str(q.get("title") or "").strip() or None
                if heading:
                    # A numbered heading that requirements sit under: its
                    # words are its title, and it may have none of its own.
                    title = self._text(title or "", f"{where}.title")
                    body = str(q.get("text") or "").strip() or None
                else:
                    body = self._text(str(q.get("text", "")), f"{where}.text")
                if ref in seen:
                    raise PallasError("invalid_input", f"{ref} is given twice", f"{where}.ref")
                seen.add(ref)
                page = q.get("page")
                if not isinstance(page, int) or not (
                    section["first_page"] <= page <= section["last_page"]
                ):
                    raise PallasError(
                        "invalid_input",
                        f"{ref}: give the page it is on, from {section['first_page']} "
                        f"to {section['last_page']}",
                        f"{where}.page",
                    )
                notes = str(q.get("notes") or "").strip() or None
                parent = str(q.get("parent_ref") or "").strip() or None
                if parent == ref:
                    raise PallasError(
                        "invalid_input", f"{ref} cannot sit under itself", f"{where}.parent_ref"
                    )
                parts = [(body, "text"), (title, "title"), (ref, "ref"), (notes, "notes")]
                for part, field in [(p, f) for p, f in parts if p]:
                    share = ingest.containment(text, part)
                    if share < VERBATIM:
                        raise PallasError(
                            "invalid_input",
                            f"{ref}: its {field} is not the publisher's wording "
                            f"({share:.0%} of it is found in the section). Copy it as written.",
                            f"{where}.{field}",
                        )
                clean.append(
                    {
                        "ref": ref,
                        "title": title,
                        "text": body,
                        "notes": notes,
                        "parent_ref": parent,
                        "heading": heading,
                        "page": page,
                    }
                )
            change = {
                "type": "add_requirements",
                "ingest_id": job["context"]["ingest_id"],
                "section": job["context"]["section"],
                "pages": [section["first_page"], section["last_page"]],
                "requirements": clean,
            }
            return self._settle(
                tx,
                principal,
                change,
                propose=True,
                reason="A source read from text is never applied without a person.",
                decides=DECIDED_BY_GOVERNANCE,
                rationale=rationale,
                idempotency_key=idempotency_key,
                confidence=None,
                extra={"requirements": len(clean), "refs": [q["ref"] for q in clean]},
            )

    def _ingest_change_ops(self, tx: Transaction, change: dict[str, Any]) -> list[Op] | None:
        """The ops for accepting a section's requirements; None for any other
        change. The first section accepted makes the source."""
        if change["type"] != "add_requirements":
            return None
        record = tx.need("ingest", change["ingest_id"])
        src, meta = record["source_id"], record["source"]
        keep = meta["licence"]["store_text"]
        source = tx.get("source", src) or {
            **meta,
            "title": f"{meta['name']} {meta['version']}",
            "content_version": meta["version"],
            "format": "text",
            "material": record["material"],
            "roots": [],
            "state": "ingested",
        }
        have = dict(tx.list("requirement", where={"source_id": src}))
        by_ref = {q["ref"]: rid for rid, q in have.items()}
        touched: dict[str, dict[str, Any]] = {}
        roots = list(source["roots"])

        def held(rid: str) -> dict[str, Any]:
            if rid not in touched:
                touched[rid] = dict(have[rid])
            return touched[rid]

        def loops(child: str, parent: str) -> bool:
            up: str | None = parent
            while up is not None:
                if up == child:
                    return True
                up = (touched.get(up) or have[up])["parent_id"]
            return False

        added = []
        for q in change["requirements"]:
            rid = catalog.requirement_id(src, q["ref"])
            if rid in have or rid in touched:
                continue  # the first accepted wins; a section may overlap the last
            touched[rid] = {
                "source_id": src,
                "ref": q["ref"],
                "alt_refs": [q["ref"]],
                "oscal_id": q["ref"],
                "title": q["title"],
                # A heading is a group in the outline: it is never mapped.
                "level": "group" if q.get("heading") else "control",
                "class": None,
                "parent_id": None,
                # Kept until the parent is held: it may be in a section that
                # is accepted later.
                "parent_ref": q["parent_ref"],
                "children": [],
                "text": q["text"] if keep else None,
                "notes": q.get("notes") if keep else None,
                # Whether the publisher attached a note, even where its words are not kept.
                "has_notes": bool(q.get("notes")),
                "guidance": None,
                "text_withheld": not keep,
                "withdrawn": False,
                "incorporated_into": [],
                "related": [],
                "page": q["page"],
            }
            by_ref[q["ref"]] = rid
            roots.append(rid)
            added.append(rid)
        # Put each requirement under its parent: the new ones under parents
        # already held, and ones held without a parent under a parent that
        # has just arrived.
        new_refs = {touched[rid]["ref"] for rid in added}
        waiting = [
            rid for rid, q in have.items() if rid in roots and q.get("parent_ref") in new_refs
        ]
        for rid in [*added, *waiting]:
            parent = by_ref.get(held(rid)["parent_ref"] or "")
            if parent is None or loops(rid, parent):
                continue
            held(rid)["parent_id"] = parent
            held(parent)["children"] = [*held(parent)["children"], rid]
            roots.remove(rid)

        def order(rid: str) -> tuple[int, list[tuple[int, int | str]]]:
            q = touched.get(rid) or have[rid]
            return q.get("page") or 0, ingest.ref_order(q["ref"])

        for q in touched.values():
            q["children"] = sorted(q["children"], key=order)
        ops = [Op(op="put", kind="requirement", id=i, data=d) for i, d in touched.items()]
        roots = sorted(roots, key=order)
        ops.append(Op(op="put", kind="source", id=src, data=source | {"roots": roots}))
        return ops
