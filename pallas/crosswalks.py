"""Published crosswalks: what a publisher says relates to what.

A crosswalk is a fact about the outside world, read by code. What it means
for the company's own controls is worked out in the service."""

from __future__ import annotations

import io
import json
import re
from typing import Literal

from pydantic import BaseModel

from .model import PallasError

Relationship = Literal["subset_of", "superset_of", "equal_to", "intersects_with", "no_relationship"]


class Link(BaseModel):
    from_ref: str
    to_ref: str
    # Left out where the publisher says only that the two are related.
    relationship: Relationship | None = None


class Crosswalk(BaseModel):
    name: str
    version: str
    publisher: str
    links: list[Link]


def norm_ref(ref: str) -> str:
    """References are written with and without zero padding (AC-02, AC-2)."""
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", ref.strip().lower())


def from_json(content: bytes) -> Crosswalk:
    """Pallas's own format: name, version, publisher, and a list of links."""
    try:
        return Crosswalk.model_validate(json.loads(content))
    except ValueError as e:
        raise PallasError("invalid_input", f"not a crosswalk file: {e}", "file") from e


def from_nist_csf2_xlsx(content: bytes, target: str) -> Crosswalk:
    """NIST's CSF 2.0 workbook of informative references, as downloaded from
    its reference tool. `target` picks one referenced document by the prefix
    NIST writes before each reference, for example "SP 800-53 Rev 5.2.0".

    An informative reference says the two are related and no more, so the
    links carry no relationship type."""
    import openpyxl

    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True)
        sheet = max(book.worksheets, key=lambda w: w.max_row or 0)
        rows = list(sheet.iter_rows(values_only=True))
    except Exception as e:  # openpyxl raises many kinds for a bad file
        raise PallasError("invalid_input", f"not a readable workbook: {e}", "file") from e

    header = next(
        (i for i, r in enumerate(rows) if r and "Informative References" in [str(c) for c in r]),
        None,
    )
    if header is None:
        raise PallasError("invalid_input", "no 'Informative References' column found", "file")
    refs_col = [str(c) for c in rows[header]].index("Informative References")

    prefix = target.strip() + ":"
    links: dict[tuple[str, str], Link] = {}
    for row in rows[header + 1 :]:
        # The element is the first filled cell: "GV.OC-01: The mission ..." or
        # "Organizational Context (GV.OC): ...".
        element = next((str(c) for c in row[:refs_col] if c), None)
        cell = row[refs_col] if len(row) > refs_col else None
        if not element or not cell:
            continue
        head = element.split(":", 1)[0].strip()
        inside = re.search(r"\(([A-Z]{2}(?:\.[A-Z]{2})?)\)$", head)
        from_ref = inside.group(1) if inside else head
        for line in str(cell).splitlines():
            if line.startswith(prefix):
                to_ref = line[len(prefix) :].strip()
                if to_ref:
                    links[(from_ref, to_ref)] = Link(from_ref=from_ref, to_ref=to_ref)
    if not links:
        raise PallasError("invalid_input", f"no references to '{target}' in the file", "target")
    return Crosswalk(
        name=f"NIST CSF 2.0 informative references to {target}",
        version="2.0",
        publisher="NIST",
        links=list(links.values()),
    )
