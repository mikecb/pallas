"""An audit's package as one file to download (DESIGN 6.2; STACK 5.4b).

A zip of what `get_audit_package` returns, laid out for an auditor who works
in a spreadsheet and a text editor:

- `package.json`, the package as the tool returns it;
- `documents/`, each version of a policy or standard in force in the
  period, in full, as Markdown;
- `tables/`, the package's lists as CSV, one row to a thing;
- `manifest.json`, which names the audit, the date the controls were read
  as of, and the ledger position the package was read at, with the SHA-256
  of every other file;
- `README.txt`, saying what each file is.

It is built from the package alone, so the same package gives the same
bytes. Nothing in it is evidence held by Pallas: results are cited from
Nomos, and evidence requests are answered with where the evidence is."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from typing import Any

FORMAT = 1

README = """\
Audit package: {name}
Period: {period_from} to {period_to}
Expected controls as of: {as_of}
Read from Pallas's ledger at position {cursor}, at {generated_at}.

manifest.json     the audit, the date, the ledger position, and the SHA-256
                  of every other file in this package
package.json      everything below, as one JSON document
documents/        each version of a policy or standard in force at some
                  time in the period, in full
tables/           the same material as CSV:
  expected_controls.csv   each system's expected controls as of the date,
                          with the result Nomos reported and the
                          requirements behind it
  results_in_period.csv   every result held for those controls at some
                          time in the period
  to_answer_by_hand.csv   what the results cannot answer for, and why
  exceptions.csv          exceptions in force at some time in the period
  scoping_rules.csv       the rules that decide what applies, in force on
                          the date
  scoping_decisions.csv   decisions about single systems, with reasoning
  acknowledgements.csv    who accepted which version of a document, when
  changes.csv             what began or ended in the period
  evidence_requests.csv   what the auditors asked for, and the answers

In the CSV files, text that a spreadsheet would read as a formula starts
with an apostrophe, so that it is shown and never run; package.json has it
as written.

Pallas holds no evidence that a control operated. Results are cited from
Nomos as Pallas read them, and are dated from when Pallas read them.
Evidence requests are answered with where the evidence is held.
"""


# What a spreadsheet reads as the start of a formula. A cell that begins
# with one of these, even after spaces, is opened as a formula by Excel,
# LibreOffice and Google Sheets.
FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def _cell(value: Any) -> str:
    """A value as CSV text. Text that a spreadsheet would run as a formula
    (an auditor's request, an owner's note, a reason: anything someone typed)
    gets a leading apostrophe, which spreadsheets show as text; the value is
    otherwise unchanged, and package.json holds it as it was."""
    if value is None:
        return ""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True, default=str)
    else:
        text = str(value)
    if text.lstrip(" \u00a0").startswith(FORMULA):
        return "'" + text
    return text


def _csv(rows: list[dict[str, Any]], columns: list[str]) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(columns)
    for row in rows:
        w.writerow([_cell(row.get(c)) for c in columns])
    return out.getvalue().encode("utf-8")


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "x"


def _document(d: dict[str, Any], markdown: str | None) -> bytes:
    lines = [
        f"<!-- {d['title']}, version {d['version']} ({d['kind']}) -->",
        f"<!-- In force from {d['in_force_from']}"
        + (f" until {d['in_force_until']}" if d.get("in_force_until") else "")
        + " -->",
        f"<!-- Approved by {d.get('approved_by') or 'not recorded'}"
        + (f" on {d['approved_at']}" if d.get("approved_at") else "")
        + f"; owner {d.get('owner') or 'not recorded'} -->",
        "",
    ]
    if markdown is not None:
        body = markdown
    else:  # Only the statements were kept.
        body = "\n\n".join(f"[{i}] {t}" for i, t in d["statements"].items())
    return ("\n".join(lines) + body.rstrip("\n") + "\n").encode("utf-8")


def tables(package: dict[str, Any], requests: list[dict[str, Any]]) -> dict[str, bytes]:
    names = {s["system_id"]: s.get("name") for s in package["systems"]}
    controls, seen = [], []
    for s in package["systems"]:
        for c in s["expected_controls"]:
            cited = c.get("cited") or {}
            controls.append(
                c
                | {
                    "system_id": s["system_id"],
                    "system_name": s.get("name"),
                    "requirements": "; ".join(
                        f"{q['source_id']} {q['ref'] or ''}".strip() for q in c["requirements"]
                    ),
                    "exception_id": (c.get("exception") or {}).get("exception_id"),
                    "result_since": cited.get("since"),
                    "evaluated_at": cited.get("evaluated_at"),
                    "coverage": cited.get("coverage"),
                    "evidence": cited.get("evidence"),
                    "nomos_cursor": cited.get("cursor"),
                    "answer_by_hand": "; ".join(c["answer_by_hand"] or []),
                }
            )
            for x in c["results_in_period"]:
                seen.append(
                    x
                    | {
                        "system_id": s["system_id"],
                        "sub_control_id": c["sub_control_id"],
                        "nomos_cursor": x.get("cursor"),
                    }
                )
    by_hand = [
        x | {"system_name": names.get(x["system_id"]), "because": "; ".join(x["because"])}
        for x in package["to_answer_by_hand"]
    ]
    rules = [
        x | {"applies_to": x["applies"].get("source_key") or x["applies"].get("document_id")}
        for x in package["scoping"]["rules"]
    ]
    decisions = [
        x
        | {
            "system_name": names.get(x["system_id"]),
            "applies_to": x["applies"].get("source_key") or x["applies"].get("document_id"),
        }
        for x in package["scoping"]["decisions"]
    ]
    return {
        "expected_controls.csv": _csv(
            controls,
            [
                "system_id",
                "system_name",
                "sub_control_id",
                "common_control_id",
                "owner",
                "basis",
                "effective_from",
                "requirements",
                "exception_id",
                "result",
                "result_since",
                "evaluated_at",
                "coverage",
                "evidence",
                "nomos_cursor",
                "answer_by_hand",
            ],
        ),
        "results_in_period.csv": _csv(
            seen,
            [
                "system_id",
                "sub_control_id",
                "result",
                "from",
                "until",
                "evaluated_at",
                "nomos_cursor",
            ],
        ),
        "to_answer_by_hand.csv": _csv(
            by_hand,
            ["system_id", "system_name", "sub_control_id", "common_control_id", "owner", "because"],
        ),
        "exceptions.csv": _csv(
            package["exceptions"],
            [
                "exception_id",
                "system_id",
                "sub_control_id",
                "common_control_id",
                "state",
                "reason",
                "instead",
                "requested_by",
                "requested_on",
                "granted_by",
                "granted_on",
                "until",
                "decision_rationale",
            ],
        ),
        "scoping_rules.csv": _csv(
            rules, ["rule_id", "applies_to", "condition", "rationale", "decided_by"]
        ),
        "scoping_decisions.csv": _csv(
            decisions,
            [
                "decision_id",
                "system_id",
                "system_name",
                "applies_to",
                "in_scope",
                "reasoning",
                "decided_by",
            ],
        ),
        "acknowledgements.csv": _csv(
            package["acknowledgements"], ["document_id", "version", "person", "on"]
        ),
        "changes.csv": _csv(
            package["changes"], ["kind", "id", "system_id", "from", "until", "seq"]
        ),
        "evidence_requests.csv": _csv(
            [
                x | (x.get("answer") or {})
                for x in sorted(requests, key=lambda x: (x["raised_on"], x["request_id"]))
            ],
            [
                "request_id",
                "system_id",
                "sub_control_id",
                "common_control_id",
                "request",
                "raised_by",
                "raised_on",
                "assigned_to",
                "state",
                "reference",
                "note",
                "answered_by",
                "answered_on",
            ],
        ),
    }


def build(
    package: dict[str, Any],
    markdown: dict[str, str | None],
    requests: list[dict[str, Any]],
) -> tuple[str, bytes, dict[str, Any]]:
    """The file name, the zip, and its manifest. `markdown` is each
    document version's text, keyed `document_id@version`."""
    audit = package["audit"]
    folder = _slug(f"{audit['audit_id']}-as-of-{package['as_of']}")
    files: dict[str, bytes] = {
        "README.txt": README.format(**audit, **package).encode("utf-8"),
        "package.json": (
            json.dumps(
                package | {"evidence_requests": requests}, indent=1, sort_keys=True, default=str
            )
            + "\n"
        ).encode("utf-8"),
    }
    for d in package["documents"]:
        key = f"{d['document_id']}@{d['version']}"
        files[f"documents/{_slug(key)}.md"] = _document(d, markdown.get(key))
    for name, content in tables(package, requests).items():
        files[f"tables/{name}"] = content
    manifest = {
        "format": FORMAT,
        "audit_id": audit["audit_id"],
        "name": audit["name"],
        "period_from": audit["period_from"],
        "period_to": audit["period_to"],
        "as_of": package["as_of"],
        "cursor": package["cursor"],
        "generated_at": package["generated_at"],
        "counts": package["counts"] | {"evidence_requests": len(requests)},
        "files": [
            {"path": p, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()}
            for p, b in sorted(files.items())
        ],
    }
    files["manifest.json"] = (json.dumps(manifest, indent=1) + "\n").encode("utf-8")
    # Fixed times and order, so that the same package gives the same bytes.
    y, mo, d, h, mi, sec = (int(x) for x in re.findall(r"\d+", package["generated_at"])[:6])
    stamp = (y, mo, d, h, mi, sec)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in [
            "manifest.json",
            "README.txt",
            *sorted(set(files) - {"manifest.json", "README.txt"}),
        ]:
            info = zipfile.ZipInfo(f"{folder}/{path}", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, files[path])
    return f"{folder}.zip", buf.getvalue(), manifest
