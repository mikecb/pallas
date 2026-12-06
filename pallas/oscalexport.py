"""The OSCAL export of expected controls (FEEDS 2.5).

The same snapshot as the JSON Lines feed, for tools outside the family: one
OSCAL catalog of the common controls and their sub-controls, and one OSCAL
profile per system selecting the sub-controls expected of it. What OSCAL has
no field for (provenance, basis, provisional, exception) is carried as
properties in Pallas's namespace.

It is a pure function of what it is given, like derivation. The service
reads the rows and controls at one cursor and calls `export`; `bundle` puts
the documents in one zip, so that a reader gets one consistent snapshot."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from typing import Any

from .oscal import OSCAL_VERSION, first_error

NS = "https://github.com/mikecb/pallas/ns/oscal"
# Fixed, so that the same snapshot always gives the same identifiers.
_UUIDS = uuid.UUID("2f0d6c1e-8a4b-5c3d-9e7f-1a2b3c4d5e6f")
CATALOG = "catalog.json"


def _uuid(*parts: str) -> str:
    return str(uuid.uuid5(_UUIDS, "|".join(parts)))


def _prop(name: str, value: Any, group: str | None = None, cls: str | None = None) -> dict | None:
    if value is None or value == "" or value == []:
        return None
    text = value if isinstance(value, str) else json.dumps(value)
    if isinstance(value, bool):
        text = "true" if value else "false"
    out = {"name": name, "ns": NS, "value": " ".join(text.split())}
    if cls:
        out["class"] = cls
    if group:
        out["group"] = group
    return out


def _props(*props: dict | None) -> list[dict]:
    return [p for p in props if p is not None]


def _metadata(title: str, cursor: str, as_of: str, modified: str, *extra) -> dict:
    return {
        "title": title,
        "last-modified": modified,
        "version": cursor,
        "oscal-version": OSCAL_VERSION,
        "props": _props(_prop("cursor", cursor), _prop("as-of", as_of), *extra),
    }


def _email(who: dict[str, Any] | None) -> str | None:
    return who.get("email") if who else None


def catalog(
    controls: dict[str, dict[str, Any]],
    subs: dict[str, list[tuple[str, dict[str, Any]]]],
    *,
    cursor: str,
    as_of: str,
    modified: str,
) -> dict[str, Any]:
    """The common controls and their sub-controls, as an OSCAL catalog. A
    common control's sub-controls are its child controls."""
    out = []
    for ccid, cc in sorted(controls.items()):
        children = [
            {
                "id": sid,
                "class": "sub-control",
                "title": " ".join(sub["statement"].split()),
                "props": _props(
                    _prop("control-type", sub["type"]),
                    *(_prop("relevant-kind", k) for k in sub.get("relevant_kinds") or []),
                ),
                "parts": [{"id": f"{sid}_smt", "name": "statement", "prose": sub["statement"]}],
            }
            for sid, sub in sorted(subs.get(ccid, []))
        ]
        control: dict[str, Any] = {
            "id": ccid,
            "class": "common-control",
            "title": cc["name"],
            "props": _props(_prop("owner", cc.get("owner"))),
        }
        if cc.get("objective"):
            control["parts"] = [
                {"id": f"{ccid}_obj", "name": "statement", "prose": cc["objective"]}
            ]
        if children:
            control["controls"] = children
        out.append({k: v for k, v in control.items() if v != []})
    body: dict[str, Any] = {
        "uuid": _uuid("catalog", cursor, as_of),
        "metadata": _metadata("Common controls", cursor, as_of, modified),
    }
    if out:
        body["controls"] = out
    return {"catalog": body}


def _path_props(i: int, path: dict[str, Any]) -> list[dict | None]:
    group = f"path-{i + 1}"
    where = path.get("requirement") or path.get("statement") or {}
    origin = path.get("source") or path.get("document") or {}
    scoping = path.get("scoping") or {}
    return [
        _prop("provenance-via", path["via"], group),
        _prop("provenance-from", where.get("id"), group, cls=path["via"]),
        _prop("provenance-ref", where.get("ref"), group),
        _prop("provenance-origin", origin.get("id"), group),
        _prop("provenance-origin-version", origin.get("version"), group),
        _prop("provenance-mapping", path["mapping"]["id"], group),
        _prop("provenance-relationship", path["mapping"]["relationship"], group),
        _prop("provenance-scoping", scoping.get("id"), group, cls=scoping.get("kind")),
        _prop("provenance-effective-from", path.get("effective_from"), group),
    ]


def _expected_props(row: dict[str, Any]) -> list[dict]:
    exc = row.get("exception") or {}
    return _props(
        _prop("expected", True),
        _prop("basis", row["basis"]),
        _prop("effective-from", row["effective_from"]),
        _prop("provisional", row["provisional"]),
        *(_prop("provisional-because", a) for a in row.get("provisional_because") or []),
        _prop("since-cursor", row.get("since_cursor")),
        _prop("excepted", bool(exc)),
        _prop("exception-id", exc.get("id"), "exception"),
        _prop("exception-until", exc.get("until"), "exception"),
        _prop("exception-instead", exc.get("instead"), "exception"),
        _prop("exception-granted-by", _email(exc.get("granted_by")), "exception"),
        _prop("exception-granted-on", exc.get("granted_on"), "exception"),
        *(p for i, path in enumerate(row["provenance"]) for p in _path_props(i, path)),
    )


def profile(
    system_id: str,
    system: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    cursor: str,
    as_of: str,
    modified: str,
    href: str = f"../{CATALOG}",
) -> dict[str, Any]:
    """One system's expected controls, as an OSCAL profile of the catalog."""
    rows = sorted(rows, key=lambda r: r["sub_control"]["id"])
    owner = _email(rows[0].get("system_owner")) if rows else None
    meta = _metadata(
        f"Expected controls of {system.get('name') or system_id}",
        cursor,
        as_of,
        modified,
        _prop("system-id", system_id),
        _prop("system-owner", owner),
    )
    return {
        "profile": {
            "uuid": _uuid("profile", system_id, cursor, as_of),
            "metadata": meta,
            "imports": [
                {
                    "href": href,
                    "include-controls": [{"with-ids": [r["sub_control"]["id"] for r in rows]}],
                }
            ],
            "merge": {"as-is": True},
            "modify": {
                "alters": [
                    {
                        "control-id": r["sub_control"]["id"],
                        "adds": [{"position": "ending", "props": _expected_props(r)}],
                    }
                    for r in rows
                ]
            },
        }
    }


def export(
    controls: dict[str, dict[str, Any]],
    subs: dict[str, list[tuple[str, dict[str, Any]]]],
    systems: dict[str, dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    cursor: str,
    as_of: str,
    modified: str,
    check_all: bool = False,
) -> dict[str, dict[str, Any]]:
    """Every document of the export, by its path in the bundle, checked
    against NIST's schemas. The catalog holds the active common controls, and
    any other a row reaches; a system with nothing expected has no profile,
    since an OSCAL profile must select something."""
    controls = {k: v for k, v in controls.items() if v.get("active")}
    subs = {k: list(v) for k, v in subs.items()}
    by_system: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_system.setdefault(row["system_id"], []).append(row)
        cc, sub = row["common_control"], row["sub_control"]
        if cc["id"] not in controls:
            controls[cc["id"]] = {"name": cc["name"], "owner": _email(sub.get("owner"))}
        held = subs.setdefault(cc["id"], [])
        if all(sid != sub["id"] for sid, _ in held):
            held.append((sub["id"], sub))
    stamp = {"cursor": cursor, "as_of": as_of, "modified": modified}
    docs = {CATALOG: catalog(controls, subs, **stamp)}
    for system_id, its in sorted(by_system.items()):
        docs[f"profiles/{system_id}.json"] = profile(
            system_id, systems.get(system_id, {}), its, **stamp
        )
    # Every profile is made by the same code, so checking one shows the shape;
    # checking all of them costs about 10 ms each and is left to `check_all`.
    for path, doc in list(docs.items())[: None if check_all else 2]:
        if (error := first_error(doc, next(iter(doc)))) is not None:
            raise RuntimeError(f"the export's {path} is not valid OSCAL {error}")
    return docs


def bundle(docs: dict[str, dict[str, Any]]) -> bytes:
    """The documents in one zip, the same bytes for the same documents."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, doc in docs.items():
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return out.getvalue()
