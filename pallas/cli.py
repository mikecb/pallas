"""The command line: set-up, loading sources, and reading what is held.
Until the tool interface exists, this is the way in."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from .catalog import Licence
from .model import PallasError, Principal
from .service import Service
from .store import Store


def _service() -> Service:
    dsn = os.environ.get("PALLAS_DATABASE_URL")
    if not dsn:
        sys.exit("Set PALLAS_DATABASE_URL (scripts/dev-db.sh prints one for a local database).")
    return Service(Store(dsn))


def _person(args) -> Principal:
    return Principal(id=args.as_, human=True)


def _show(value) -> None:
    print(json.dumps(value, indent=2, default=str))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pallas")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help: str, who: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help)
        if who:
            p.add_argument("--as", dest="as_", required=True, help="who is doing this")
        return p

    command("init-db", "create or update the database tables")

    p = command("bootstrap", "name the first member of the governance function", who=True)
    p.add_argument("--governance", required=True)

    p = command("grant-role", "give someone a role", who=True)
    p.add_argument("--to", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--rationale", required=True)

    p = command("import-oscal", "ingest one version of a source from an OSCAL catalog", who=True)
    p.add_argument("file", type=Path)
    p.add_argument("--key", required=True, help="short name shared by every version, e.g. nist_csf")
    p.add_argument("--name", required=True)
    p.add_argument("--version", help="the publication's version; defaults to the file's")
    p.add_argument("--publisher", required=True)
    p.add_argument("--licence", required=True, help="e.g. 'Public domain'")
    p.add_argument("--licence-url")
    p.add_argument(
        "--withhold-text",
        action="store_true",
        help="the licence does not allow the text to be stored",
    )
    p.add_argument("--origin", help="where the file came from; defaults to its path")
    p.add_argument("--rationale", required=True)

    command("sources", "list sources and their versions")
    command("source", "one source version and its outline").add_argument("id")
    command("requirement", "one requirement").add_argument("id")
    command("verify", "check the stored records against a replay of the ledger")

    args = parser.parse_args(argv)
    try:
        _run(args)
    except PallasError as e:
        sys.exit(f"{e.code}: {e.message}")


def _run(args) -> None:
    service = _service()
    match args.command:
        case "init-db":
            applied = service.store.migrate()
            print("Applied: " + ", ".join(applied) if applied else "Already up to date.")
        case "bootstrap":
            _show(service.bootstrap(_person(args), args.governance))
        case "grant-role":
            key = f"cli:grant:{args.to}:{args.role}"
            _show(service.grant_role(_person(args), args.to, args.role, args.rationale, key))
        case "import-oscal":
            content = args.file.read_bytes()
            licence = Licence(
                name=args.licence, store_text=not args.withhold_text, url=args.licence_url
            )
            key = f"cli:import:{args.key}:{hashlib.sha256(content).hexdigest()[:16]}"
            _show(
                service.import_oscal_catalog(
                    _person(args),
                    content,
                    key=args.key,
                    name=args.name,
                    publisher=args.publisher,
                    licence=licence,
                    origin=args.origin or str(args.file),
                    rationale=args.rationale,
                    idempotency_key=key,
                    version=args.version,
                )
            )
        case "sources":
            _show(service.list_sources())
        case "source":
            source = service.get_source(args.id)
            outline = source.pop("outline")
            _show(source)
            depth: dict[str, int] = {}
            for item in outline:
                depth[item["id"]] = depth.get(item["parent_id"], -1) + 1
                gone = "  (withdrawn)" if item["withdrawn"] else ""
                name = "" if item["title"] in item["ref"] else f"  {item['title']}"
                print(f"{'  ' * depth[item['id']]}{item['ref']}{name}{gone}")
        case "requirement":
            _show(service.get_requirement(args.id))
        case "verify":
            result = service.verify()
            _show(result)
            if not result["consistent"]:
                sys.exit(1)


if __name__ == "__main__":
    main()
