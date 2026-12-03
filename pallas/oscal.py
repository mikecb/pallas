"""The parts of OSCAL Pallas reads and writes (STACK 6.3): the catalog model,
and NIST's schemas for the catalogs and profiles it reads or writes.

OSCAL is an exchange format here, not the storage model. These classes hold a
catalog long enough to turn it into requirements, and ignore what Pallas does
not use."""

from __future__ import annotations

import json
import re
from functools import cache
from importlib import resources
from typing import Any

import jsonschema
import regex
from pydantic import BaseModel, ConfigDict, Field

from .model import PallasError

OSCAL_VERSION = "1.2.3"
SCHEMAS = {
    "catalog": f"oscal_catalog_schema_{OSCAL_VERSION}.json",
    "profile": f"oscal_profile_schema_{OSCAL_VERSION}.json",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Prop(_Model):
    name: str
    value: str
    cls: str | None = Field(None, alias="class")


class Link(_Model):
    href: str
    rel: str | None = None


class Select(_Model):
    how_many: str | None = Field(None, alias="how-many")
    choice: list[str] = []


class Param(_Model):
    id: str
    label: str | None = None
    select: Select | None = None


class Part(_Model):
    id: str | None = None
    name: str
    cls: str | None = Field(None, alias="class")
    title: str | None = None
    props: list[Prop] = []
    prose: str | None = None
    parts: list[Part] = []


class Control(_Model):
    id: str
    cls: str | None = Field(None, alias="class")
    title: str
    params: list[Param] = []
    props: list[Prop] = []
    links: list[Link] = []
    parts: list[Part] = []
    controls: list[Control] = []


class Group(_Model):
    id: str | None = None
    cls: str | None = Field(None, alias="class")
    title: str
    params: list[Param] = []
    props: list[Prop] = []
    parts: list[Part] = []
    groups: list[Group] = []
    controls: list[Control] = []


class Metadata(_Model):
    title: str
    version: str
    oscal_version: str = Field(alias="oscal-version")
    last_modified: str | None = Field(None, alias="last-modified")


class Catalog(_Model):
    uuid: str
    metadata: Metadata
    params: list[Param] = []
    groups: list[Group] = []
    controls: list[Control] = []


def _pattern(validator, pattern, instance, schema):
    # NIST's schema uses Unicode property classes (\p{L}), which Python's own
    # `re` does not have, so patterns are checked with `regex` instead.
    if isinstance(instance, str) and not regex.search(pattern, instance):
        yield jsonschema.ValidationError(f"{instance!r} does not match {pattern!r}")


_Validator = jsonschema.validators.extend(jsonschema.Draft7Validator, {"pattern": _pattern})


@cache
def _validator(model: str = "catalog") -> jsonschema.Draft7Validator:
    name = SCHEMAS[model]
    return _Validator(json.loads(resources.files("pallas.schemas").joinpath(name).read_text()))


def first_error(doc: Any, model: str) -> str | None:
    """Where and why a document is not a valid OSCAL `model`, or None."""
    error = next(iter(_validator(model).iter_errors(doc)), None)
    if error is None:
        return None
    where = "/".join(str(p) for p in error.absolute_path) or "(top level)"
    return f"at {where}: {error.message}"


def parse_catalog(raw: bytes) -> Catalog:
    """Read an OSCAL catalog in JSON, checked against NIST's schema."""
    try:
        doc = json.loads(raw)
    except ValueError as e:
        raise PallasError("invalid_input", f"not JSON: {e}", "file") from e
    if (error := first_error(doc, "catalog")) is not None:
        raise PallasError("invalid_input", f"not a valid OSCAL catalog {error}", "file")
    return Catalog.model_validate(doc["catalog"])


def label(props: list[Prop], fallback: str) -> str:
    """The human reference for a control: its plain label, as the publisher
    prints it (AC-2(1), GV.OC-01)."""
    plain = [p.value for p in props if p.name == "label" and p.cls is None]
    anyl = [p.value for p in props if p.name == "label"]
    return (plain or anyl or [fallback])[0]


def prop(props: list[Prop], name: str) -> str | None:
    return next((p.value for p in props if p.name == name), None)


_INSERT = re.compile(r"\{\{\s*insert:\s*param,\s*([^\s}]+)\s*\}\}")


def render(prose: str, params: dict[str, Param], depth: int = 0) -> str:
    """Replace parameter insertions with what the published text prints: an
    assignment to be made, or a selection among choices."""

    def one(match: re.Match) -> str:
        param = params.get(match.group(1))
        if param is None or depth > 4:
            return "[Assignment: organization-defined value]"
        if param.select is not None:
            choices = "; ".join(render(c, params, depth + 1) for c in param.select.choice)
            many = " (one or more)" if param.select.how_many == "one-or-more" else ""
            return f"[Selection{many}: {choices}]"
        return f"[Assignment: {param.label or 'organization-defined value'}]"

    return _INSERT.sub(one, prose)


def statement_text(parts: list[Part], params: dict[str, Param]) -> str | None:
    """A control's statement as indented text, one line per item."""
    lines: list[str] = []

    def walk(part: Part, depth: int) -> None:
        mark = prop(part.props, "label")
        prose = render(part.prose, params).strip() if part.prose else ""
        if prose or mark:
            lines.append("  " * depth + " ".join(x for x in (mark, prose) if x))
        for child in part.parts:
            walk(child, depth + (1 if (prose or mark) else 0))

    for part in parts:
        if part.name == "statement":
            walk(part, 0)
    return "\n".join(lines) or None


def guidance_text(parts: list[Part], params: dict[str, Param]) -> str | None:
    """Everything the publisher offers as guidance, discussion or examples."""
    found = [
        render(p.prose, params).strip()
        for p in parts
        if p.name in ("guidance", "overview") and p.prose
    ]
    return "\n".join(found) or None


def all_params(catalog: Catalog) -> dict[str, Param]:
    out: dict[str, Param] = {p.id: p for p in catalog.params}

    def controls(cs: list[Control]) -> None:
        for c in cs:
            out.update((p.id, p) for p in c.params)
            controls(c.controls)

    def groups(gs: list[Group]) -> None:
        for g in gs:
            out.update((p.id, p) for p in g.params)
            groups(g.groups)
            controls(g.controls)

    groups(catalog.groups)
    controls(catalog.controls)
    return out


def raw_dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True)
