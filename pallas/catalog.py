"""Sources and their requirements (DESIGN 4.1).

Turning a publisher's catalog into requirement records is done here by code,
with no judgement in it: the same file always gives the same records."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from . import oscal


class Licence(BaseModel):
    """What the publisher's terms allow Pallas to keep."""

    name: str
    store_text: bool = True
    url: str | None = None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9.\-]+", "_", text.lower()).strip("_")


def source_id(key: str, version: str) -> str:
    return f"src_{slug(key)}_{slug(version)}"


def requirement_id(source: str, oscal_id: str) -> str:
    return f"req_{source.removeprefix('src_')}_{slug(oscal_id)}"


def requirements(
    catalog: oscal.Catalog, source: str, licence: Licence
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Every group and control of a catalog as a requirement record, by id,
    and the ids at the top of the outline in the publisher's order.

    Order is held by the parent, as its list of children, so that adding or
    dropping one requirement changes its parent and nothing else.

    Groups (a family, a function) are kept so a source can be read as an
    outline; `level` tells them from the controls, which are what gets mapped.
    Where the licence does not allow the text to be stored, only the
    reference and title are kept."""
    params = oscal.all_params(catalog)
    out: dict[str, dict[str, Any]] = {}
    roots: list[str] = []

    def add(
        item: oscal.Group | oscal.Control, level: str, parent: str | None, oscal_id: str
    ) -> str:
        rid = requirement_id(source, oscal_id)
        (out[parent]["children"] if parent else roots).append(rid)
        links = getattr(item, "links", [])

        def targets(rel: str) -> list[str]:
            # Publishers write the relation with a hyphen or an underscore,
            # and the target with or without a leading #. A link into a
            # control's statement (ac-2_smt.k) is a link to the control.
            ids = sorted(
                k.href.removeprefix("#")
                for k in links
                if (k.rel or "").replace("_", "-") == rel and "://" not in k.href
            )
            return [requirement_id(source, i.split("_smt")[0]) for i in ids]

        keep = licence.store_text
        out[rid] = {
            "source_id": source,
            "ref": oscal.label(item.props, oscal_id.upper()),
            "alt_refs": sorted({p.value for p in item.props if p.name == "label"}),
            "oscal_id": oscal_id,
            "title": item.title,
            "level": level,
            "class": item.cls,
            "parent_id": parent,
            "children": [],
            "text": oscal.statement_text(item.parts, params) if keep else None,
            "notes": None,
            "guidance": oscal.guidance_text(item.parts, params) if keep else None,
            "text_withheld": not keep,
            "withdrawn": oscal.prop(item.props, "status") == "withdrawn",
            "incorporated_into": targets("incorporated-into") + targets("moved-to"),
            "related": targets("related"),
        }
        return rid

    def controls(cs: list[oscal.Control], parent: str | None) -> None:
        for c in cs:
            controls(c.controls, add(c, "control", parent, c.id))

    def groups(gs: list[oscal.Group], parent: str | None, path: str) -> None:
        for n, g in enumerate(gs, 1):
            gid = g.id or f"{path}group-{n}"
            rid = add(g, "group", parent, gid)
            groups(g.groups, rid, f"{gid}.")
            controls(g.controls, rid)

    groups(catalog.groups, None, "")
    controls(catalog.controls, None)
    return out, roots
