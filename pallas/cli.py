"""The command line: set-up, loading sources, and reading what is held.
Until the tool interface exists, this is the way in."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import crosswalks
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

    p = command("seed-controls", "start the common controls from a source", who=True)
    p.add_argument("source_id")
    p.add_argument("--rationale", required=True)

    p = command("import-crosswalk", "record a publisher's crosswalk between two sources", who=True)
    p.add_argument("file", type=Path)
    p.add_argument("--format", choices=["pallas", "nist-csf2-xlsx"], default="pallas")
    p.add_argument(
        "--target", help="for nist-csf2-xlsx: the reference prefix, e.g. 'SP 800-53 Rev 5.2.0'"
    )
    p.add_argument("--from-source", required=True)
    p.add_argument("--to-source", required=True)
    p.add_argument("--origin")
    p.add_argument("--rationale", required=True)

    p = command("controls", "list common controls")
    p.add_argument("--active", action="store_true")
    command("control", "one common control or sub-control").add_argument("id")
    p = command("candidates", "common controls a requirement might map to")
    p.add_argument("requirement_id")
    p.add_argument("--limit", type=int, default=10)

    p = command("map", "map a requirement to a common control", who=True)
    p.add_argument("requirement_id")
    p.add_argument("common_control_id")
    p.add_argument("--relationship", required=True)
    p.add_argument("--rationale", required=True)

    p = command("propose-control", "propose a change to a control, as JSON", who=True)
    p.add_argument(
        "change",
        help='e.g. \'{"type": "activate", "common_control_id": "cc_ac-2", "owner": "dana"}\'',
    )
    p.add_argument("--rationale", required=True)

    p = command("proposals", "proposals waiting to be decided")
    p.add_argument("--for", dest="for_", help="only those this person may decide")
    p = command("decide", "accept or reject a proposal", who=True)
    p.add_argument("proposal_id")
    p.add_argument("decision", choices=["accept", "reject"])
    p.add_argument("--rationale", required=True)

    command("index", "bring the search index up to date")
    command("serve", "run the tool interface on stdio, acting for PALLAS_PRINCIPAL")
    p = command("search", "find requirements and controls by words or meaning")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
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
        case "seed-controls":
            key = f"cli:seed:{args.source_id}"
            _show(service.seed_controls(_person(args), args.source_id, args.rationale, key))
        case "import-crosswalk":
            content = args.file.read_bytes()
            if args.format == "nist-csf2-xlsx":
                if not args.target:
                    sys.exit("--target is needed with --format nist-csf2-xlsx")
                crosswalk = crosswalks.from_nist_csf2_xlsx(content, args.target)
            else:
                crosswalk = crosswalks.from_json(content)
            digest = hashlib.sha256(content).hexdigest()[:16]
            _show(
                service.import_crosswalk(
                    _person(args),
                    crosswalk,
                    from_source=args.from_source,
                    to_source=args.to_source,
                    content=content,
                    origin=args.origin or str(args.file),
                    rationale=args.rationale,
                    idempotency_key=f"cli:crosswalk:{args.to_source}:{digest}",
                )
            )
        case "controls":
            for c in service.list_controls(active=True if args.active else None):
                state = f"active, {c['owner']}" if c["active"] else "inactive"
                print(f"{c['id']:<14} {c['name']}  ({state}; {c['sub_controls']} sub-controls)")
        case "control":
            _show(service.get_control(args.id))
        case "candidates":
            _show(service.find_mapping_candidates(args.requirement_id, args.limit))
        case "map":
            key = f"cli:map:{args.requirement_id}:{args.common_control_id}:{args.relationship}"
            _show(
                service.propose_mapping(
                    _person(args),
                    requirement_id=args.requirement_id,
                    common_control_id=args.common_control_id,
                    relationship=args.relationship,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "propose-control":
            change = json.loads(args.change)
            key = "cli:control:" + hashlib.sha256(args.change.encode()).hexdigest()[:16]
            _show(service.propose_control(_person(args), change, args.rationale, key))
        case "proposals":
            who = Principal(id=args.for_, human=True) if args.for_ else None
            _show(service.list_proposals(who))
        case "decide":
            key = f"cli:decide:{args.proposal_id}"
            _show(
                service.decide_proposal(
                    _person(args), args.proposal_id, args.decision, args.rationale, key
                )
            )
        case "serve":
            from .tools import build_server, principal_from_env

            build_server(service, principal_from_env()).run("stdio")
        case "search":
            for hit in service.search(args.query, limit=args.limit)["items"]:
                label = hit.get("name") or hit.get("statement") or f"{hit['ref']}  {hit['title']}"
                where = f"  [{hit['source']}]" if "source" in hit else ""
                print(f"{hit['kind']:<15} {hit['id']:<36} {label}{where}")
        case "index":
            _show(service.refresh_index())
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
