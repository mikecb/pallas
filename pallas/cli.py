"""The command line: set-up, loading sources, and reading what is held.
Until the tool interface exists, this is the way in."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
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
    return _who(args, human=True)


def _who(args, human: bool) -> Principal:
    """Who `--as` names. Where the deployment asks for a token (STACK 20),
    an agent's token makes them its agent, never a person in person."""
    agent = getattr(args, "agent", None)
    return Principal(id=args.as_, human=human and agent is None, agent=agent)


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
    p = command("candidates", "common controls a requirement or statement might map to")
    p.add_argument("requirement_id", help="a requirement id, or a statement id (stm_...)")
    p.add_argument("--limit", type=int, default=10)

    p = command("map", "map a requirement or statement to a common control", who=True)
    p.add_argument("requirement_id", help="a requirement id, or a statement id (stm_...)")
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

    p = command("import-people", "make the organisation match a JSON list of people", who=True)
    p.add_argument("file", type=Path)
    p.add_argument("--rationale", default="Directory sync")
    p = command("sync-directory", "make the organisation match the directory", who=True)
    p.add_argument(
        "--directory",
        choices=["entra", "google", "okta"],
        help="which directory; default PALLAS_DIRECTORY",
    )
    p.add_argument("--dry-run", action="store_true", help="show who would be read; write nothing")
    p = command("read-documents", "read indexed documents from where they are kept", who=True)
    p.add_argument("--document", help="only this document")
    p.add_argument(
        "--store",
        action="append",
        choices=["drive", "github"],
        help="a document store to read from; default PALLAS_DOCUMENT_STORES",
    )

    p = command("documents", "list documents")
    p.add_argument("--kind")
    p = command("document", "one document")
    p.add_argument("id")
    p.add_argument("--as", dest="as_", help="to see a draft you have a role in")
    p.add_argument("--version", type=int)

    p = command("new-document", "propose a new policy or standard", who=True)
    p.add_argument("spec", help="JSON: kind, key, title, owner, approver, ...")
    p.add_argument("--file", type=Path, help="its first draft, as Markdown")
    p.add_argument("--rationale", required=True)
    p = command("redraft", "propose a new draft of a policy or standard", who=True)
    p.add_argument("id")
    p.add_argument("file", type=Path)
    p.add_argument("--rationale", required=True)
    p = command("register-document", "index a procedure or guideline kept elsewhere", who=True)
    p.add_argument("spec", help="JSON: kind, title, location, owner, implements, ...")
    p.add_argument("--rationale", required=True)

    p = command("draft-approval", "prepare the approval of a draft", who=True)
    p.add_argument("id")
    p.add_argument("--effective-from")
    p.add_argument("--retire", action="store_true")
    p.add_argument("--rationale", required=True)
    p = command("approvals", "approvals waiting to be committed")
    p.add_argument("--for", dest="for_")
    command("approve", "approve and publish, in person", who=True).add_argument("approval_id")

    p = command("entities", "legal entities, their facts and the systems each operates", who=True)
    p.add_argument("--kind", choices=["own", "third_party"])
    p = command("draft-entity-change", "prepare a new legal entity or a change to one", who=True)
    p.add_argument("--entity", help="the entity to change, ent_...")
    p.add_argument("--key", help="for a new entity")
    p.add_argument("--name")
    p.add_argument("--parent")
    p.add_argument("--third-party", action="store_true", help="a new supplier, not our own")
    p.add_argument("--end", action="store_true", help="the relationship with a third party ends")
    p.add_argument("--resume", action="store_true", help="an ended relationship resumes")
    p.add_argument(
        "--fact",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="true, false, a word, or words separated by commas; may be repeated",
    )
    p.add_argument("--remove-fact", action="append", default=[])
    p.add_argument("--rationale", required=True)
    command("entity-changes", "changes to legal entities waiting to be committed", who=True)
    p = command("commit-entity-change", "make a drafted change true, in person", who=True)
    p.add_argument("change_id")
    p = command("decline-entity-change", "decline a drafted change, in person", who=True)
    p.add_argument("change_id")
    p = command("link-entity", "propose which legal entity operates a system", who=True)
    p.add_argument("system_id")
    p.add_argument("entity_id")
    p.add_argument("--evidence", required=True)
    p.add_argument("--rationale", required=True)
    p = command("link-third-party", "propose that a system depends on a third party", who=True)
    p.add_argument("system_id")
    p.add_argument("entity_id")
    p.add_argument("--service", help="what the third party provides the system")
    p.add_argument("--end", action="store_true", help="it no longer depends on it")
    p.add_argument("--evidence", required=True)
    p.add_argument("--rationale", required=True)

    p = command("tiers", "the criticality tiers and the wording of each")
    p.add_argument("--as-of", dest="as_of")
    p = command("set-tiers", "confirm or change the tiers' wording, in person", who=True)
    for t in ("1", "2", "3"):
        p.add_argument(f"--tier-{t}", dest=f"tier_{t}", help=f"tier_{t}'s new definition")
    p.add_argument("--starting", action="store_true", help="confirm the starting wording")
    p.add_argument("--rule", action="append", help="a rule across the tiers; replaces them all")
    p.add_argument("--effective-from", dest="effective_from")
    p.add_argument("--rationale", required=True)

    p = command("sync-catalog", "read Nomos's catalog feed: a snapshot, then the changes", who=True)
    p.add_argument("--url", help="Nomos's address; default PALLAS_NOMOS_URL")
    p.add_argument("--snapshot", help="read a snapshot from this file instead")
    p.add_argument("--changes", help="with --snapshot: the changes after it, from this file")

    p = command("systems", "systems from the catalog, with what applies to each")
    p.add_argument("--owner")
    p.add_argument("--entity")
    p.add_argument("--source", help="only systems this source applies to")
    p.add_argument("--retired", action="store_true", help="include retired systems")
    p = command("system", "one system: attributes, entity, and what applies and why")
    p.add_argument("id")
    p = command("scoping", "why a source or document does or does not apply to a system")
    p.add_argument("system_id")
    p.add_argument("--source")
    p.add_argument("--document")
    p = command("scoping-rules", "the scoping rules in force")
    p.add_argument("--source")
    p.add_argument("--document")

    p = command("adopt", "prepare the adoption of a source version, or a new profile", who=True)
    p.add_argument("source_id")
    p.add_argument("--include", action="append", default=[], help="a reference to select")
    p.add_argument("--exclude", action="append", default=[], help="a reference to leave out")
    p.add_argument("--from", dest="from_", help="the date it applies from; default today")
    p.add_argument("--rationale", required=True)
    command("adoptions", "adoptions waiting to be committed", who=True)
    p = command("commit-adoption", "adopt as drafted, in person", who=True)
    p.add_argument("adoption_id")
    p = command("decline-adoption", "decline a drafted adoption, in person", who=True)
    p.add_argument("adoption_id")
    p = command("expected", "the sub-controls a system is expected to meet")
    p.add_argument("system_id")
    p.add_argument("--as-of", dest="as_of")
    p.add_argument("--result", action="append", help="only those with this result")
    p = command("sync-results", "read Nomos's control-results feed: a snapshot, then the changes")
    p.add_argument("--url", help="Nomos's address; default PALLAS_NOMOS_URL")
    p.add_argument("--snapshot", help="read a snapshot from this file instead")
    p.add_argument("--changes", help="with --snapshot: the changes after it, from this file")
    p = command(
        "sync-connections",
        "read connections outside the company from Nomos's inventory-changes feed",
    )
    p.add_argument("--url", help="Nomos's address; default PALLAS_NOMOS_URL")
    p.add_argument("--snapshot", help="read a snapshot from this file instead")
    p.add_argument("--changes", help="with --snapshot: the changes after it, from this file")
    p = command("connections", "connections outside the company Nomos reported", who=True)
    p.add_argument("--state", default="open", help="open (default), linked, dismissed or gone")
    p = command("dismiss-connection", "say a connection is not one to a third party", who=True)
    p.add_argument("connection_id")
    p.add_argument("--rationale", required=True)
    p = command("sync-risk", "read Aletheia's risk feed: a snapshot, then the changes")
    p.add_argument("--url", help="Aletheia's address; default PALLAS_ALETHEIA_URL")
    p.add_argument("--snapshot", help="read a snapshot from this file instead")
    p.add_argument("--changes", help="with --snapshot: the changes after it, from this file")
    p = command("results", "results read from Nomos, for a system, sub-control or control")
    p.add_argument("--system")
    p.add_argument("--sub-control", dest="sub_control")
    p.add_argument("--control", help="a common control, rolled up per system")
    p.add_argument("--as-of", dest="as_of")
    p = command("explain-expected", "why a sub-control is, or is not, expected of a system")
    p.add_argument("system_id")
    p.add_argument("sub_control_id")
    p = command("what-if", "what changes would do to expected controls; nothing is written")
    p.add_argument("changes", help="a JSON list of changes (TOOLS 3.4)")
    p.add_argument("--system", action="append", dest="systems")
    command("derive", "derive every expected control again, writing what differs", who=True)

    p = command("request-exception", "as a system's owner, ask to depart from a control", who=True)
    p.add_argument("system_id")
    p.add_argument("sub_control_id")
    p.add_argument("--reason", required=True)
    p.add_argument("--instead", required=True, help="what is done instead")
    p.add_argument("--until", required=True, help="the date it ends, YYYY-MM-DD")
    p.add_argument("--rationale", required=True)
    p = command("exceptions", "the exceptions you have a part in", who=True)
    p.add_argument("--system")
    p.add_argument("--state")
    p.add_argument("--ending-by", dest="ending_by")
    p = command("withdraw-exception", "withdraw an exception you asked for", who=True)
    p.add_argument("exception_id")
    p.add_argument("--rationale", required=True)
    p = command("draft-exception-decision", "as a control's owner, prepare a decision", who=True)
    p.add_argument("exception_id")
    p.add_argument("decision", choices=["grant", "refuse", "shorten"])
    p.add_argument("--until")
    p.add_argument("--rationale", required=True)
    command("exception-decisions", "decisions on exceptions waiting for you to commit", who=True)
    p = command("commit-exception-decision", "make a drafted decision true, in person", who=True)
    p.add_argument("decision_id")
    p = command("decline-exception-decision", "decline a drafted decision, in person", who=True)
    p.add_argument("decision_id")
    command("lapse-exceptions", "lapse exceptions past their end; run daily")

    p = command("draft-audit", "as the governance function, prepare an audit", who=True)
    p.add_argument("--name", required=True)
    p.add_argument("--from", dest="period_from", required=True, help="YYYY-MM-DD")
    p.add_argument("--to", dest="period_to", required=True, help="YYYY-MM-DD")
    p.add_argument("--source", action="append", required=True)
    p.add_argument("--system", action="append", required=True)
    p.add_argument("--auditor", action="append", required=True, help="an auditor's email")
    p.add_argument("--rationale", required=True)
    for verb, what in (("commit", "open"), ("decline", "decline"), ("close", "close")):
        command(f"{verb}-audit", f"{what} an audit, in person", who=True).add_argument("audit_id")
    command("audits", "the audits you can read", who=True)
    p = command("audit-package", "an audit's package, as JSON", who=True)
    p.add_argument("audit_id")
    p.add_argument("--as-of", dest="as_of", help="a date in the audit's period")
    p.add_argument("--out", type=Path, help="write it to this file")
    p = command("audit-bundle", "an audit's package as one zip file to download", who=True)
    p.add_argument("audit_id")
    p.add_argument("--as-of", dest="as_of", help="a date in the audit's period")
    p.add_argument("--out", type=Path, help="write it here (default: its own name)")
    p = command("evidence-requests", "evidence requests you can see", who=True)
    p.add_argument("--audit")
    p.add_argument("--state", choices=["open", "answered"])
    p.add_argument("--mine", action="store_true", help="only those you must answer")
    p = command("raise-evidence-request", "as an auditor, ask for evidence", who=True)
    p.add_argument("audit_id")
    p.add_argument("system_id")
    p.add_argument("--sub-control", dest="sub_control")
    p.add_argument("--control")
    p.add_argument("--request", required=True)
    p.add_argument("--rationale", required=True)
    p = command("answer-evidence-request", "answer a request routed to you", who=True)
    p.add_argument("request_id")
    p.add_argument(
        "--reference", help="where the evidence is held (default: the one the Audit agent drafted)"
    )
    p.add_argument("--rationale", required=True, help="your note to the auditor")

    p = command("propose-scoping-rule", "propose when a source or document applies", who=True)
    p.add_argument("--source")
    p.add_argument("--document")
    p.add_argument("--condition", help="the condition as JSON (STACK 5.1)")
    p.add_argument("--rule", help="the rule to change or retire")
    p.add_argument("--retire", action="store_true")
    p.add_argument("--rationale", required=True)
    p = command(
        "propose-scoping-decision", "propose whether a source applies to one system", who=True
    )
    p.add_argument("system_id")
    p.add_argument("decision", choices=["in", "out", "withdraw"])
    p.add_argument("--source")
    p.add_argument("--document")
    p.add_argument("--rationale", required=True)

    p = command("review", "record the outcome of a document's review", who=True)
    p.add_argument("id")
    p.add_argument("outcome", choices=["no_change", "revision"])
    p.add_argument("--rationale", required=True)

    command("acknowledge", "accept the current version of a document", who=True).add_argument("id")
    command("my-acknowledgements", "what you are asked to accept", who=True)
    command("acknowledgement-status", "who has accepted a document", who=True).add_argument("id")

    p = command("publish", "commit approved versions to a Git repository", who=True)
    p.add_argument("--repo", type=Path, required=True)
    p = command("gaps", "where the governance record does not hold together")
    p.add_argument("--source")
    p.add_argument("--document")
    p.add_argument("--system")
    p.add_argument("--full", action="store_true", help="list every gap, not just the counts")
    p = command("feed", "print a feed's snapshot, or its changes, as JSON Lines")
    p.add_argument(
        "name",
        choices=["acknowledgements", "criticality-tiers", "expected-controls", "third-parties"],
    )
    p.add_argument("--after", help="the changes after this cursor")
    p.add_argument("--as-of", dest="as_of", help="the snapshot on a date")

    p = command(
        "import-text", "read a source from a PDF or text file, for agents to split", who=True
    )
    p.add_argument("file", type=Path, help="a PDF, or text with pages separated by form feeds")
    p.add_argument("--key", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--publisher", required=True)
    p.add_argument("--licence", required=True)
    p.add_argument("--withhold-text", action="store_true")
    p.add_argument("--origin")
    p.add_argument("--rationale", required=True)
    p = command("export-oscal", "write the expected controls as OSCAL: a catalog and profiles")
    p.add_argument("out", type=Path, help="a .zip file, or a directory to write the files into")
    p.add_argument("--as-of", dest="as_of", help="the snapshot on a date")

    p = command("watch", "put a publisher's page or feed on the watch list", who=True)
    p.add_argument("url")
    p.add_argument("--name", required=True)
    p.add_argument("--publisher", required=True)
    p.add_argument("--source-key", help="the key of the source it is about, e.g. nist_csf")
    p.add_argument("--rationale", required=True)
    p = command("watch-import", "import a watched catalog on its own when it changes", who=True)
    p.add_argument("watch_id")
    p.add_argument("--licence", help="the publisher's terms; leave out to stop importing")
    p.add_argument("--licence-url")
    p.add_argument("--withhold-text", action="store_true", help="the terms forbid storing text")
    p.add_argument("--url", help="the catalog file, on the watch's host; default its address")
    p.add_argument("--queue-mapping", action="store_true", help="also queue Mapping jobs")
    p.add_argument("--rationale", required=True)
    command("watches", "the watch list")
    command(
        "fetch", "read every address on the watch list and queue jobs for what changed", who=True
    )
    p = command("events", "change events")
    p.add_argument("--open", action="store_true")
    command("event", "one change event").add_argument("id")
    p = command("close-event", "record how a change event ended", who=True)
    p.add_argument("id")
    p.add_argument("outcome")
    p = command("compare-sources", "what differs between two versions of a source")
    p.add_argument("old")
    p.add_argument("new")
    p = command(
        "queue-impact", "follow a change event from one version of a source to the next", who=True
    )
    p.add_argument("event_id")
    p.add_argument("old")
    p.add_argument("new")
    p = command(
        "queue-briefings", "a briefing job for each person with something waiting", who=True
    )
    p.add_argument("--quiet-days", type=int, default=7)
    command("notifications", "what you have been told", who=True)
    p = command("queue-mapping", "cut a source's unmapped requirements into mapping jobs", who=True)
    p.add_argument("source_id")
    p.add_argument("--limit", type=int, help="at most this many jobs")
    p = command("queue-reviews", "a review job for each document coming due", who=True)
    p.add_argument("--within-days", type=int, default=30)
    command("queue-audit", "an Audit agent job for each open evidence request", who=True)
    command(
        "queue-conformance",
        "a Conformance job for each procedure or guideline read new or changed",
        who=True,
    )
    p = command(
        "queue-catalog", "a catalog job for each system its scoping rules cannot settle", who=True
    )
    p.add_argument("--limit", type=int, default=20, help="at most this many jobs")
    p = command("worker", "run what is due on the clock, then again every so often")
    p.add_argument("--interval", type=float, default=60.0, help="seconds between ticks")
    p.add_argument("--once", action="store_true", help="one tick, then stop")
    p.add_argument("--only", action="append", help="only this task; may be repeated")
    p.add_argument("--force", action="store_true", help="run the tasks whether due or not")
    command("worker-status", "the worker's tasks: how often each runs, and when it last did")
    command("deliver", "post waiting notifications to their webhooks")
    p = command("agent-login", "sign in an agent on this machine to act for you, by device code")
    p.add_argument("--issuer", help="the identity provider; default PALLAS_OIDC_ISSUER")
    p.add_argument("--client", help="the agent client's id; default PALLAS_AGENT_CLIENT")
    p.add_argument("--scope", help="what to ask for; default 'openid email profile offline_access'")
    p.add_argument("--file", type=Path, help="where to keep the token")
    p = command("login", "sign in on this machine as yourself, by device code")
    p.add_argument("--issuer", help="the identity provider; default PALLAS_OIDC_ISSUER")
    p.add_argument("--client", help="the sign-in client's id; default PALLAS_CLI_CLIENT")
    p.add_argument("--scope", help="what to ask for; default 'openid email profile offline_access'")
    p.add_argument("--file", type=Path, help="where to keep the token")
    p = command("agent-token", "the agent's token, renewed if near its end")
    p.add_argument("--file", type=Path, help="where the token is kept")
    p.add_argument("--headers", action="store_true", help="as JSON headers, for headersHelper")
    p = command("jobs", "platform agents' jobs and what each wrote", who=True)
    p.add_argument("--status")
    p = command(
        "run-jobs",
        "run queued jobs: with Claude Code under this machine's login (the default, for "
        "development), the Claude API, or Claude Managed Agents",
    )
    p.add_argument("--limit", type=int)
    p.add_argument("--backend", default="claude-code", choices=BACKENDS)
    p.add_argument("--model", help="not for managed-agents, whose model is set by `agents sync`")
    p.add_argument("--effort", default="high", help="claude-api: low, medium, high, xhigh or max")
    p.add_argument("--max-cost", type=float, default=5.0, help="managed-agents: US dollars a job")
    p = command("agents", "create or update the agents on Claude Managed Agents")
    p.add_argument("action", choices=["sync"])
    p.add_argument("--model")
    p = command("eval", "evaluate an agent; empties PALLAS_EVAL_DATABASE_URL")
    p.add_argument("what", help="a role (mapping, review, ...) or 'crosswalk'")
    p.add_argument("--scenario", help="only scenarios whose file name contains this")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--backend", default="claude-code", choices=BACKENDS)
    p.add_argument("--model")
    p.add_argument("--instructions", type=Path, help="try these instructions instead")
    p.add_argument("--oscal-dir", type=Path, help="crosswalk: folder with NIST's two catalogs")
    p.add_argument("--workbook", type=Path, help="crosswalk: NIST's CSF 2.0 workbook")
    p.add_argument("--sample", type=int, default=8, help="crosswalk: requirements to hold back")
    p.add_argument(
        "--record",
        action="store_true",
        help="keep the score in PALLAS_DATABASE_URL, where it decides auto-apply (STACK 25)",
    )
    p.add_argument(
        "--record-from",
        type=Path,
        help="record a run saved earlier (the JSON this command printed) instead of running "
        "one: for a run made where an agent can sign in, kept where Pallas runs; needs --model",
    )
    p.add_argument("--as", dest="as_", help="with --record: who records it, in governance")

    p = command(
        "eval-draft",
        "draft an evaluation case from a proposal a person rejected; one call to a model, "
        "started here and never by Pallas itself",
    )
    p.add_argument("proposal", nargs="?", help="the rejected proposal's id")
    p.add_argument("--list", action="store_true", help="rejected proposals with no case yet")
    p.add_argument(
        "--try-drafter",
        type=Path,
        metavar="DIR",
        help="instead: put the drafter's own cases (conformance/casewriter) to the model",
    )
    p.add_argument("--backend", default="claude-code", choices=["claude-code", "claude-api"])
    p.add_argument("--model")
    p = command(
        "eval-confirm",
        "confirm a drafted case you have read, so that it counts",
        who=True,
    )
    p.add_argument("draft", type=Path)
    p.add_argument(
        "--held-out",
        action="store_true",
        help="keep it from anything that tunes the role; a third of a role's cases must be",
    )

    command("index", "bring the search index up to date")
    p = command(
        "serve",
        "run the tool interface: on stdio for PALLAS_PRINCIPAL, or with --http for anyone "
        "signed in through the company identity provider",
    )
    p.add_argument("--http", action="store_true")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p = command("web", "run the web view and the feeds")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p = command("search", "find requirements and controls by words or meaning")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    command("sources", "list sources and their versions")
    command("source", "one source version and its outline").add_argument("id")
    command("requirement", "one requirement").add_argument("id")
    command("verify", "check the stored records against a replay of the ledger")

    args = parser.parse_args(argv)
    try:
        _sign_in(args)
        _run(args)
    except PallasError as e:
        sys.exit(f"{e.code}: {e.message}")


BACKENDS = ["claude-code", "claude-api", "managed-agents"]


def _runner(args, service):
    """The runner a command asked for."""
    from .agents import make_runner

    return make_runner(
        args.backend,
        service,
        model=args.model,
        effort=getattr(args, "effort", "high"),
        max_cost=getattr(args, "max_cost", 5.0),
    )


def _eval(args) -> None:
    from . import evals

    if args.record_from:
        return _record_saved(args)
    dsn = os.environ.get("PALLAS_EVAL_DATABASE_URL")
    if not dsn:
        sys.exit("Set PALLAS_EVAL_DATABASE_URL to a database whose name ends in _eval.")
    keep_in = os.environ.get("PALLAS_DATABASE_URL")
    if args.record and (not args.as_ or not keep_in or args.what == "crosswalk"):
        sys.exit("--record needs --as and PALLAS_DATABASE_URL, and a role, not crosswalk.")
    # The agent's own server process must open the same record.
    os.environ["PALLAS_DATABASE_URL"] = dsn
    instructions = args.instructions.read_text() if args.instructions else None

    def runner(service):
        return _runner(args, service)

    def say(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    if args.what == "crosswalk":
        if not (args.oscal_dir and args.workbook):
            sys.exit("--oscal-dir and --workbook are needed")
        _show(
            evals.crosswalk_eval(
                evals.empty_store(dsn),
                runner,
                args.oscal_dir,
                args.workbook,
                args.sample,
                instructions,
                say,
            )
        )
        return
    if args.what not in evals.ROLES:
        sys.exit(f"No such role; one of {sorted(evals.ROLES)}, or crosswalk.")
    results = evals.run_scenarios(
        evals.load_scenarios(args.what, args.scenario),
        lambda: evals.empty_store(dsn),
        runner,
        repeat=args.repeat,
        instructions=instructions,
        progress=say,
    )
    summary = evals.summarize(results)
    _show(summary | {"results": results})
    if args.record:
        from . import evalbar

        assert keep_in is not None  # checked above
        _record(args, keep_in, args.model or evalbar.current_model(), summary)


def _record(args, dsn: str, model: str, summary: dict) -> None:
    service = Service(Store(dsn))
    _show(
        service.record_eval(
            _person(args),
            args.what,
            model,
            summary,
            rationale=f"pallas eval {args.what}, {summary['runs']} runs",
            idempotency_key=f"cli:eval:{args.what}:{model}:{os.urandom(6).hex()}",
        )
    )


def _eval_draft(args) -> None:
    from .agents.runners import DEFAULT_MODEL
    from .evals import casedraft, draft
    from .model import PallasError

    model = args.model or DEFAULT_MODEL
    ask = (
        casedraft.claude_api_ask(model)
        if args.backend == "claude-api"
        else casedraft.claude_code_ask(model)
    )
    if args.try_drafter:
        import tomllib

        found = sorted(args.try_drafter.glob("*.toml"))
        results = [
            {"case": f.name, "failed": casedraft.run_case(tomllib.loads(f.read_text()), ask)}
            for f in found
        ]
        passed = sum(1 for r in results if not r["failed"])
        return _show({"model": model, "passed": passed, "of": len(results), "results": results})
    service = _service()
    if args.list or not args.proposal:
        return _show(draft.waiting(service))
    try:
        path = draft.draft(service, args.proposal, ask)
    except (casedraft.DraftFailed, PallasError) as e:
        sys.exit(f"No draft: {e}")
    print(f"Draft kept at {path}. Read it, then: pallas eval-confirm {path} --as YOU")


def _eval_confirm(args) -> None:
    from .evals import casedraft, draft
    from .model import PallasError

    if not _person(args).human:
        sys.exit("A person confirms a case, under their own name; an agent's token does not.")
    try:
        path = draft.confirm(args.draft, args.held_out)
    except (casedraft.DraftFailed, PallasError, OSError, ValueError) as e:
        sys.exit(f"Not confirmed: {e}")
    print(f"Confirmed by {args.as_}; the case is {path}.")


def _record_saved(args) -> None:
    """Record a run made earlier, perhaps on another machine: the score is
    worked out again from its runs, never taken from the file's summary,
    and every run must be one of the role's own scenarios."""
    from . import evals

    keep_in = os.environ.get("PALLAS_DATABASE_URL")
    if not (args.as_ and keep_in and args.model) or args.what not in evals.ROLES:
        sys.exit("--record-from needs a role, --as, --model and PALLAS_DATABASE_URL.")
    try:
        results = json.loads(args.record_from.read_text())["results"]
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit(f"{args.record_from} is not the output of `pallas eval {args.what}`.")
    known = {s["file"] for s in evals.load_scenarios(args.what)}
    if not results or not isinstance(results, list):
        sys.exit("The file holds no runs.")
    if stray := {str(r.get("scenario")) for r in results} - known:
        sys.exit(f"Not {args.what} scenarios: {', '.join(sorted(stray))}")
    _record(args, keep_in, args.model, evals.summarize(results))


def _sign_in(args) -> None:
    """Where the deployment asks (PALLAS_CLI_SIGN_IN=token), a command that
    names a person by `--as` or `--for` needs a token for that person."""
    from . import clisignin
    from .auth import AuthError

    named = [v for v in (getattr(args, "as_", None), getattr(args, "for_", None)) if v]
    if not named or not clisignin.required():
        return
    try:
        signed = clisignin.check(
            args.command, named, clisignin.token(), clisignin.verifier_from_env()
        )
    except AuthError as e:
        sys.exit(str(e))
    args.agent = signed.agent


def _agent_login(args) -> None:
    """None needs the database: an agent on a laptop never has it."""
    from . import agentlogin, clisignin
    from .auth import AuthError

    person = args.command == "login"
    path = args.file or (clisignin.default_file() if person else agentlogin.default_file())
    prefix = "PALLAS_CLI_CLIENT" if person else "PALLAS_AGENT_CLIENT"
    secret = os.environ.get(f"{prefix}_SECRET") or None
    try:
        if args.command == "agent-token":
            token = agentlogin.current(path, secret)
            print(json.dumps({"Authorization": f"Bearer {token}"}) if args.headers else token)
            return
        issuer = args.issuer or os.environ.get("PALLAS_OIDC_ISSUER")
        client = args.client or os.environ.get(prefix)
        if not issuer or not client:
            sys.exit(f"Give --issuer and --client, or set PALLAS_OIDC_ISSUER and {prefix}.")
        login = agentlogin.DeviceLogin(issuer, client, secret)
        started = login.start(args.scope or agentlogin.DEFAULT_SCOPE)
        link = started.get("verification_uri_complete") or started.get("verification_uri")
        print(f"Open {link}", file=sys.stderr)
        print(f"and confirm the code {started.get('user_code')}.", file=sys.stderr)
        agentlogin.save(path, login.wait(started))
        print(f"Signed in. The token is kept in {path}.", file=sys.stderr)
    except AuthError as e:
        sys.exit(str(e))


def _run(args) -> None:
    if args.command == "eval":
        return _eval(args)
    if args.command == "eval-draft":
        return _eval_draft(args)
    if args.command == "eval-confirm":
        return _eval_confirm(args)
    if args.command in ("agent-login", "agent-token", "login"):
        return _agent_login(args)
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
                    **{
                        "statement_id"
                        if args.requirement_id.startswith("stm_")
                        else "requirement_id": args.requirement_id
                    },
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
        case "import-people":
            people = json.loads(args.file.read_text())
            key = "cli:people:" + hashlib.sha256(args.file.read_bytes()).hexdigest()[:16]
            _show(service.import_people(_person(args), people, args.rationale, key))
        case "sync-directory":
            from .connectors import directory

            env = dict(os.environ) | (
                {"PALLAS_DIRECTORY": args.directory} if args.directory else {}
            )
            source = directory.from_env(env)
            if args.dry_run:
                _show(source.read())
            else:
                _show(directory.sync(service, _person(args), source))
        case "read-documents":
            from .connectors import docstores

            env = dict(os.environ)
            if args.store:
                env["PALLAS_DOCUMENT_STORES"] = ",".join(args.store)
            stores = docstores.from_env(env)
            if not stores:
                sys.exit("Give --store or set PALLAS_DOCUMENT_STORES.")
            _show(docstores.read_all(service, _person(args), stores, only=args.document))
        case "documents":
            for d in service.list_documents(kind=args.kind):
                draft = ", draft in progress" if d["has_draft"] else ""
                print(
                    f"{d['id']:<40} {d['kind']:<10} {d['state']:<10} v{d['version']}  "
                    f"{d['title']}  (owner {d['owner']}, review {d['next_review']}{draft})"
                )
        case "document":
            who = _person(args) if args.as_ else None
            _show(service.get_document(args.id, who, args.version))
        case "new-document":
            key = "cli:newdoc:" + hashlib.sha256(args.spec.encode()).hexdigest()[:16]
            _show(
                service.propose_document_change(
                    _person(args),
                    new=json.loads(args.spec),
                    markdown=args.file.read_text() if args.file else None,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "redraft":
            text = args.file.read_text()
            key = f"cli:redraft:{args.id}:" + hashlib.sha256(text.encode()).hexdigest()[:16]
            _show(
                service.propose_document_change(
                    _person(args),
                    document_id=args.id,
                    markdown=text,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "register-document":
            key = "cli:register:" + hashlib.sha256(args.spec.encode()).hexdigest()[:16]
            _show(
                service.register_document(_person(args), json.loads(args.spec), args.rationale, key)
            )
        case "draft-approval":
            key = f"cli:approval:{args.id}:{args.effective_from}:{args.retire}:{args.rationale}"
            _show(
                service.draft_document_approval(
                    _person(args),
                    args.id,
                    effective_from=args.effective_from,
                    retire=args.retire,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "approvals":
            who = Principal(id=args.for_, human=True) if args.for_ else None
            _show(service.list_approvals(who))
        case "approve":
            _show(service.commit_approval(_person(args), args.approval_id))
        case "entities":
            _show(service.list_entities(_person(args), args.kind))
        case "draft-entity-change":
            facts = {}
            for item in args.fact:
                name, _, value = item.partition("=")
                if value in ("true", "false"):
                    facts[name] = value == "true"
                else:
                    facts[name] = value.split(",") if "," in value else value
            key = f"cli:entity:{args.entity or args.key}:{args.rationale}"
            _show(
                service.draft_entity_change(
                    _who(args, human=False),
                    entity_id=args.entity,
                    key=args.key,
                    name=args.name,
                    parent_id=args.parent,
                    set_facts=facts,
                    remove_facts=args.remove_fact,
                    kind="third_party" if args.third_party else None,
                    ended=True if args.end else (False if args.resume else None),
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "tiers":
            as_of = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
            _show(service.list_criticality_tiers(as_of))
        case "set-tiers":
            from .tiersvc import STARTING, STARTING_RULES

            defs = dict(STARTING) if args.starting else {}
            defs |= {f"tier_{t}": v for t in "123" if (v := getattr(args, f"tier_{t}"))}
            rules = args.rule or (STARTING_RULES if args.starting else None)
            body = json.dumps([defs, rules, args.effective_from], sort_keys=True)
            _show(
                service.set_criticality_tiers(
                    _person(args),
                    definitions=defs,
                    rules=rules,
                    effective_from=args.effective_from,
                    rationale=args.rationale,
                    idempotency_key=f"cli:tiers:{hashlib.sha256(body.encode()).hexdigest()[:16]}",
                )
            )
        case "entity-changes":
            _show(service.list_entity_changes(_person(args)))
        case "commit-entity-change":
            _show(service.commit_entity_change(_person(args), args.change_id))
        case "decline-entity-change":
            _show(service.decline_entity_change(_person(args), args.change_id))
        case "link-entity":
            key = f"cli:link:{args.system_id}:{args.entity_id}"
            _show(
                service.propose_entity_link(
                    _who(args, human=False),
                    args.system_id,
                    args.entity_id,
                    evidence=args.evidence,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "link-third-party":
            key = f"cli:link-tp:{args.system_id}:{args.entity_id}:{args.end}:{args.service}"
            _show(
                service.propose_third_party_link(
                    _who(args, human=False),
                    args.system_id,
                    args.entity_id,
                    service=args.service,
                    end=args.end,
                    evidence=args.evidence,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "sync-catalog":
            from .catalogfeed import FileFeed, HttpFeed, pull

            if args.snapshot:
                feed: FileFeed | HttpFeed = FileFeed(args.snapshot, args.changes)
            else:
                url = args.url or os.environ.get("PALLAS_NOMOS_URL")
                if not url:
                    sys.exit("Give --url or set PALLAS_NOMOS_URL, or read files with --snapshot.")
                feed = HttpFeed.from_env(os.environ, base_url=url)
            _show(pull(service, _person(args), feed))
        case "systems":
            for s in service.list_systems(
                owner=args.owner,
                entity_id=args.entity,
                source_id=args.source,
                include_retired=args.retired,
            ):
                gone = "  (retired)" if s["status"] == "retired" else ""
                print(f"{s['id']:<24} {s['name']}{gone}")
                if s["in_scope"]:
                    print(f"{'':<24}   applies: {', '.join(s['in_scope'])}")
                if s["unscoped"]:
                    print(f"{'':<24}   unscoped: {', '.join(s['unscoped'])}")
        case "system":
            _show(service.get_system(args.id))
        case "adopt":
            profile = (
                {"include": args.include, "exclude": args.exclude}
                if args.include or args.exclude
                else None
            )
            key = f"cli:adopt:{args.source_id}:{json.dumps(profile)}:{args.from_}:{args.rationale}"
            _show(
                service.draft_source_adoption(
                    _who(args, human=False),
                    args.source_id,
                    profile=profile,
                    effective_from=args.from_,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "adoptions":
            _show(service.list_source_adoptions(_person(args)))
        case "commit-adoption":
            _show(service.commit_source_adoption(_person(args), args.adoption_id))
        case "decline-adoption":
            _show(service.decline_source_adoption(_person(args), args.adoption_id))
        case "expected":
            as_of = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
            _show(service.list_expected_controls(args.system_id, result=args.result, as_of=as_of))
        case "sync-results":
            from .catalogfeed import FileFeed, HttpFeed, pull_results
            from .jobs import PLATFORM

            if args.snapshot:
                feed = FileFeed(args.snapshot, args.changes)
            else:
                url = args.url or os.environ.get("PALLAS_NOMOS_URL")
                if not url:
                    sys.exit("Give --url or set PALLAS_NOMOS_URL, or read files with --snapshot.")
                feed = HttpFeed.from_env(os.environ, "control-results", base_url=url)
            # What is read is Nomos's record, applied as the platform reads it.
            _show(pull_results(service, PLATFORM, feed))
        case "sync-connections":
            from .catalogfeed import FileFeed, HttpFeed, pull_connections
            from .jobs import PLATFORM

            if args.snapshot:
                feed = FileFeed(args.snapshot, args.changes)
            else:
                url = args.url or os.environ.get("PALLAS_NOMOS_URL")
                if not url:
                    sys.exit("Give --url or set PALLAS_NOMOS_URL, or read files with --snapshot.")
                feed = HttpFeed.from_env(os.environ, "inventory-changes", base_url=url)
            _show(pull_connections(service, PLATFORM, feed))
        case "connections":
            _show(service.list_connections(_person(args), state=args.state))
        case "dismiss-connection":
            _show(
                service.dismiss_connection(
                    _person(args),
                    args.connection_id,
                    rationale=args.rationale,
                    idempotency_key=f"cli-dismiss-{args.connection_id}",
                )
            )
        case "sync-risk":
            from .catalogfeed import FileFeed, HttpFeed, pull_risk
            from .jobs import PLATFORM

            if args.snapshot:
                feed = FileFeed(args.snapshot, args.changes)
            else:
                url = args.url or os.environ.get("PALLAS_ALETHEIA_URL")
                if not url:
                    sys.exit(
                        "Give --url or set PALLAS_ALETHEIA_URL, or read files with --snapshot."
                    )
                feed = HttpFeed.aletheia(os.environ, base_url=url)
            _show(pull_risk(service, PLATFORM, feed))
        case "results":
            as_of = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
            _show(
                service.get_control_results(
                    system_id=args.system,
                    sub_control_id=args.sub_control,
                    common_control_id=args.control,
                    as_of=as_of,
                )
            )
        case "explain-expected":
            _show(service.explain_expected_control(args.system_id, args.sub_control_id))
        case "what-if":
            _show(service.what_if(json.loads(args.changes), args.systems))
        case "derive":
            _show(service.rederive(_person(args)))
        case "request-exception":
            key = f"cli:exc:{args.system_id}:{args.sub_control_id}:{args.until}:{args.reason}"
            _show(
                service.request_exception(
                    _who(args, human=False),
                    args.system_id,
                    args.sub_control_id,
                    reason=args.reason,
                    instead=args.instead,
                    until=args.until,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "exceptions":
            _show(
                service.list_exceptions(
                    _person(args), system_id=args.system, state=args.state, ending_by=args.ending_by
                )
            )
        case "withdraw-exception":
            _show(
                service.withdraw_exception(
                    _person(args),
                    args.exception_id,
                    rationale=args.rationale,
                    idempotency_key=f"cli:withdraw:{args.exception_id}",
                )
            )
        case "draft-exception-decision":
            key = f"cli:exd:{args.exception_id}:{args.decision}:{args.until}:{args.rationale}"
            _show(
                service.draft_exception_decision(
                    _who(args, human=False),
                    args.exception_id,
                    decision=args.decision,
                    until=args.until,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "exception-decisions":
            _show(service.list_exception_decisions(_person(args)))
        case "commit-exception-decision":
            _show(service.commit_exception_decision(_person(args), args.decision_id))
        case "decline-exception-decision":
            _show(service.decline_exception_decision(_person(args), args.decision_id))
        case "lapse-exceptions":
            _show(service.lapse_exceptions())
        case "draft-audit":
            key = f"cli:audit:{args.name}:{args.period_from}:{args.period_to}"
            _show(
                service.draft_audit(
                    _who(args, human=False),
                    name=args.name,
                    period_from=args.period_from,
                    period_to=args.period_to,
                    source_ids=args.source,
                    system_ids=args.system,
                    auditors=args.auditor,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "commit-audit":
            _show(service.commit_audit(_person(args), args.audit_id))
        case "decline-audit":
            _show(service.decline_audit(_person(args), args.audit_id))
        case "close-audit":
            _show(service.close_audit(_person(args), args.audit_id))
        case "audits":
            _show(service.list_audits(_person(args)))
        case "audit-package":
            package = service.get_audit_package(_person(args), args.audit_id, args.as_of)
            if args.out:
                args.out.write_text(json.dumps(package, indent=1, default=str) + "\n")
                _show(package["counts"])
            else:
                _show(package)
        case "audit-bundle":
            bundle = service.get_audit_bundle(_person(args), args.audit_id, args.as_of)
            out = args.out or Path(bundle["filename"])
            out.write_bytes(bundle["content"])
            _show({"written": str(out), "bytes": len(bundle["content"])} | bundle["manifest"])
        case "evidence-requests":
            _show(
                service.list_evidence_requests(
                    _person(args), args.audit, args.state, args.as_ if args.mine else None
                )
            )
        case "raise-evidence-request":
            key = f"cli:evr:{args.audit_id}:{args.system_id}:{args.request}"
            _show(
                service.raise_evidence_request(
                    _person(args),
                    args.audit_id,
                    system_id=args.system_id,
                    sub_control_id=args.sub_control,
                    common_control_id=args.control,
                    request=args.request,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "answer-evidence-request":
            _show(
                service.answer_evidence_request(
                    _person(args),
                    args.request_id,
                    reference=args.reference,
                    rationale=args.rationale,
                    idempotency_key=f"cli:answer:{args.request_id}",
                )
            )
        case "scoping":
            _show(
                service.get_scoping(
                    args.system_id, source_id=args.source, document_id=args.document
                )
            )
        case "scoping-rules":
            _show(service.list_scoping_rules(args.source, args.document))
        case "propose-scoping-rule":
            condition = json.loads(args.condition) if args.condition else None
            key = (
                f"cli:rule:{args.source}:{args.document}:{args.rule}:{args.condition}:{args.retire}"
            )
            _show(
                service.propose_scoping_rule(
                    _who(args, human=False),
                    source_id=args.source,
                    document_id=args.document,
                    condition=condition,
                    rule_id=args.rule,
                    retire=args.retire,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "propose-scoping-decision":
            in_scope = {"in": True, "out": False, "withdraw": None}[args.decision]
            key = f"cli:decision:{args.system_id}:{args.source}:{args.document}:{args.decision}"
            _show(
                service.propose_scoping_decision(
                    _who(args, human=False),
                    args.system_id,
                    source_id=args.source,
                    document_id=args.document,
                    in_scope=in_scope,
                    rationale=args.rationale,
                    idempotency_key=key,
                )
            )
        case "review":
            key = f"cli:review:{args.id}:{args.outcome}:{args.rationale}"
            _show(service.record_review(_person(args), args.id, args.outcome, args.rationale, key))
        case "acknowledge":
            _show(service.acknowledge(_person(args), args.id))
        case "my-acknowledgements":
            _show(service.list_my_acknowledgements(_person(args)))
        case "acknowledgement-status":
            _show(service.get_acknowledgement_status(_person(args), args.id))
        case "publish":
            _show(service.publish_to_git(_person(args), args.repo))
        case "gaps":
            gaps = service.list_gaps(args.source, args.document, args.system)
            _show(gaps if args.full else gaps["counts"])
        case "feed":
            tiers = args.name == "criticality-tiers"
            if args.name == "acknowledgements":
                at = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
                lines = (
                    service.acknowledgements_changes(args.after)
                    if args.after is not None
                    else service.acknowledgement_feed(at)
                )
            elif args.name == "third-parties":
                at = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
                lines = (
                    service.third_parties_changes(args.after)
                    if args.after is not None
                    else service.third_parties_snapshot(at)
                )
            elif args.after is not None:
                changes = tiers and service.criticality_tiers_changes
                lines = (changes or service.expected_controls_changes)(args.after)
            else:
                as_of = (
                    datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
                )
                snapshot = tiers and service.criticality_tiers_snapshot
                lines = (snapshot or service.expected_controls_snapshot)(as_of)
            for line in lines:
                print(json.dumps(line))
        case "export-oscal":
            from . import oscalexport

            as_of = datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None
            docs = service.expected_controls_oscal(as_of, check_all=True)
            if args.out.suffix == ".zip":
                args.out.write_bytes(oscalexport.bundle(docs))
            else:
                for path, doc in docs.items():
                    (args.out / path).parent.mkdir(parents=True, exist_ok=True)
                    (args.out / path).write_text(json.dumps(doc, indent=1, ensure_ascii=False))
            _show({"written": str(args.out), "documents": len(docs)})
        case "import-text":
            from . import ingest

            content = args.file.read_bytes()
            if content.startswith(b"%PDF"):
                pages = ingest.extract_pdf(content)
            else:
                pages = content.decode().split("\f")
            _show(
                service.start_text_ingest(
                    _person(args),
                    pages,
                    key=args.key,
                    name=args.name,
                    version=args.version,
                    publisher=args.publisher,
                    licence=Licence(name=args.licence, store_text=not args.withhold_text),
                    origin=args.origin or str(args.file),
                    rationale=args.rationale,
                    idempotency_key="cli:text:" + hashlib.sha256(content).hexdigest()[:16],
                )
            )
        case "watch":
            _show(
                service.add_watch(
                    _person(args),
                    name=args.name,
                    publisher=args.publisher,
                    url=args.url,
                    source_key=args.source_key,
                    rationale=args.rationale,
                    idempotency_key=f"cli:watch:{args.url}",
                )
            )
        case "watch-import":
            terms = (
                Licence(name=args.licence, store_text=not args.withhold_text, url=args.licence_url)
                if args.licence
                else None
            )
            _show(
                service.set_watch_import(
                    _person(args),
                    args.watch_id,
                    licence=terms,
                    rationale=args.rationale,
                    idempotency_key=f"cli:watch-import:{args.watch_id}:{args.licence}:{args.url}",
                    url=args.url,
                    queue_mapping=args.queue_mapping,
                )
            )
        case "watches":
            _show(service.list_watches())
        case "fetch":
            _show(service.fetch_watches(_person(args)))
        case "events":
            _show(service.list_change_events(open_only=args.open))
        case "event":
            _show(service.get_change_event(args.id))
        case "close-event":
            _show(
                service.close_change_event(
                    _person(args), args.id, args.outcome, f"cli:close:{args.id}"
                )
            )
        case "compare-sources":
            _show(service.compare_source_versions(args.old, args.new))
        case "queue-impact":
            key = f"cli:impact:{args.event_id}:{args.new}"
            _show(service.queue_impact_job(_person(args), args.event_id, args.old, args.new, key))
        case "queue-briefings":
            _show(service.queue_briefing_jobs(_person(args), args.quiet_days))
        case "notifications":
            _show(service.list_notifications(_person(args)))
        case "queue-mapping":
            _show(service.queue_mapping_jobs(_person(args), args.source_id, args.limit))
        case "queue-reviews":
            _show(service.queue_review_jobs(_person(args), args.within_days))
        case "queue-conformance":
            _show(service.queue_conformance_jobs(_person(args)))
        case "queue-audit":
            _show(service.queue_audit_jobs(_person(args)))
        case "queue-catalog":
            _show(service.queue_catalog_jobs(_person(args), args.limit))
        case "worker":
            from . import worker

            while True:
                done = worker.tick(service, only=args.only, force=args.force)
                if done:
                    print(json.dumps({"at": datetime.now(UTC).isoformat(), **done}, default=str))
                    sys.stdout.flush()
                if args.once:
                    break
                time.sleep(args.interval)
        case "worker-status":
            from . import worker

            _show(worker.status(service))
        case "deliver":
            _show(service.deliver())
        case "jobs":
            _show(service.list_jobs(_person(args), status=args.status))
        case "run-jobs":
            from .agents import run_queued

            _show(run_queued(service, _runner(args, service), args.limit))
        case "agents":
            import anthropic

            from .agents.runners import DEFAULT_MODEL, sync_managed_agents

            _show(
                sync_managed_agents(
                    service, anthropic.Anthropic(), model=args.model or DEFAULT_MODEL
                )
            )
        case "serve":
            from .tools import build_server, principal_from_env

            if not args.http:
                build_server(service, principal_from_env(service)).run("stdio")
                return
            import uvicorn
            from mcp.server.auth.settings import AuthSettings
            from pydantic import AnyHttpUrl

            from .auth import McpTokenVerifier, OidcSettings, OidcVerifier, transport_security

            settings = OidcSettings.from_env()
            server = build_server(
                service,
                token_verifier=McpTokenVerifier(OidcVerifier(settings)),
                auth=AuthSettings(
                    issuer_url=AnyHttpUrl(settings.issuer),
                    resource_server_url=AnyHttpUrl(settings.mcp_url),
                    # The verifier checks the audience and names this server as
                    # the token's resource; a token for anything else is refused.
                    validate_token_resource=True,
                ),
            )
            app = server.streamable_http_app(
                host=args.host, transport_security=transport_security(settings)
            )
            uvicorn.run(app, host=args.host, port=args.port)
        case "web":
            import uvicorn

            from .auth import OidcSettings
            from .web import create_app

            uvicorn.run(
                create_app(service, OidcSettings.from_env()), host=args.host, port=args.port
            )
        case "search":
            for hit in service.search(args.query, limit=args.limit)["items"]:
                label = (
                    hit.get("name") or hit.get("statement") or f"{hit['ref']}  {hit['title'] or ''}"
                )
                where = f"  [{hit['source']}]" if "source" in hit else ""
                print(f"{hit['kind']:<15} {hit['id']:<36} {label}{where}")
        case "index":
            _show(service.refresh_index())
        case "sources":
            _show(service.list_sources())
        case "source":
            held = service.get_source(args.id)
            outline = held.pop("outline")
            waiting = held.pop("waiting_for_parent")
            _show(held)
            depth: dict[str, int] = {}
            for item in outline:
                depth[item["id"]] = depth.get(item["parent_id"], -1) + 1
                gone = "  (withdrawn)" if item["withdrawn"] else ""
                title = item["title"] or ""
                name = "" if title in item["ref"] else f"  {title}"
                print(f"{'  ' * depth[item['id']]}{item['ref']}{name}{gone}")
            for w in waiting:
                print(f"{w['ref']} names {w['parent_ref']} as its parent, which is not held")
        case "requirement":
            _show(service.get_requirement(args.id))
        case "verify":
            result = service.verify()
            _show(result)
            if not result["consistent"]:
                sys.exit(1)


if __name__ == "__main__":
    main()
