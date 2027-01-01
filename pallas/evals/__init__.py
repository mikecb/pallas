"""Evaluating an agent (STACK 9.3).

The platform bounds what an agent may do. Whether what it does is any good
is a separate question, answered here: a scenario sets up a small record and
says what a careful analyst would have left behind; a run hands the job to a
real agent through the real runner and tools; the score is read from the
record, by outcome and never by wording.

Evaluations empty their database, so they use their own, whose name must end
in `_eval`."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

import psycopg

from .. import crosswalks
from ..agents import Runner, run_job
from ..catalog import Licence
from ..model import Op, Principal
from ..service import Service
from ..store import Store

EVAL = Principal(id="eval", human=True)
PUBLIC = Licence(name="Public domain")


def empty_store(dsn: str) -> Store:
    if not dsn.rsplit("/", 1)[-1].split("?")[0].endswith("_eval"):
        raise SystemExit("An evaluation empties its database: its name must end in _eval.")
    with psycopg.connect(dsn) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    store = Store(dsn)
    store.migrate()
    return store


def load_scenarios(role: str, only: str | None = None) -> list[dict[str, Any]]:
    folder = resources.files(__package__).joinpath("scenarios", role)
    out = []
    for f in sorted(folder.iterdir(), key=lambda f: f.name):
        if f.name.endswith(".toml") and (only is None or only in f.name):
            out.append(tomllib.loads(f.read_text()) | {"file": f.name})
    # A deployment's own cases, drawn from its decisions and confirmed by a
    # person (AGENTS-CONVENTION 8, rule 5). An unconfirmed draft is not one.
    from . import draft

    for path, case in draft.kept(draft.CASES, role):
        if case.get("confirmed_by") == "person" and (only is None or only in path.name):
            out.append(case | {"file": path.name})
    return out


def _catalog(scenario: dict[str, Any]) -> bytes:
    """The scenario's requirements as a small OSCAL catalog."""
    return _oscal(scenario["requirement"], scenario.get("source", "Example Framework"), "1")


def _oscal(requirements: list[dict[str, Any]], title: str, version: str) -> bytes:
    controls = [
        {
            "id": q["ref"].lower(),
            "title": q["title"],
            "props": [{"name": "label", "value": q["ref"]}],
            "parts": [{"id": f"{q['ref'].lower()}_smt", "name": "statement", "prose": q["text"]}],
        }
        for q in requirements
    ]
    return json.dumps(
        {
            "catalog": {
                "uuid": "5d3f0f6e-0b0a-4f0e-9a51-6f1d2c3b4a59",
                "metadata": {
                    "title": title,
                    "last-modified": "2026-01-01T00:00:00Z",
                    "version": version,
                    "oscal-version": "1.2.3",
                },
                "groups": [{"id": "all", "title": "Requirements", "controls": controls}],
            }
        }
    ).encode()


def build(service: Service, scenario: dict[str, Any]) -> str:
    """Set the scenario up in an empty record and queue its job."""
    service.bootstrap(EVAL, EVAL.id)
    return ROLES[scenario["role"]][0](service, scenario)


def _build_mapping(service: Service, scenario: dict[str, Any]) -> str:
    result = service.import_oscal_catalog(
        EVAL,
        _catalog(scenario),
        key="eval",
        name=scenario.get("source", "Example Framework"),
        publisher="Evaluation",
        licence=PUBLIC,
        origin="scenario",
        rationale="scenario",
        idempotency_key="src",
    )
    with service.store.transaction() as tx:
        tx.append(
            "scenario",
            EVAL,
            "scenario",
            ops=[
                Op(
                    op="put",
                    kind="common_control",
                    id=c["id"],
                    data={
                        "name": c["name"],
                        "objective": c["objective"],
                        "family": None,
                        "owner": None,
                        "active": True,
                        "seeded_from": None,
                    },
                )
                for c in scenario["control"]
            ],
        )
    prefix = f"req_{result['source_id'].removeprefix('src_')}_"
    ids = [prefix + q["ref"].lower() for q in scenario["requirement"]]
    source = {"id": result["source_id"], "name": scenario.get("source", "Example Framework")}
    return service.create_job(
        EVAL,
        scenario["role"],
        "Map each of these requirements to the company's common controls.",
        {"source": source | {"version": "1"}, "item_ids": ids},
        "job",
    )["job_id"]


def agent_mappings(service: Service, job_id: str | None = None) -> dict[str, dict[str, str]]:
    """What agents mapped, by requirement reference: control to relationship."""
    out: dict[str, dict[str, str]] = {}
    with service.store.reader() as r:
        for _, m in r.list("mapping"):
            if m["origin"]["kind"] != "agent":
                continue
            q = r.need("requirement", m["from"]["requirement_id"])
            out.setdefault(q["ref"], {})[m["common_control_id"]] = m["relationship"]
    return out


Check = tuple[str, bool]


def _score_mapping(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    made = agent_mappings(service)
    checks: list[Check] = []
    for ref, want in scenario.get("expect", {}).items():
        linked = {c for c, rel in made.get(ref, {}).items() if rel != "no_relationship"}
        for cid in want.get("maps", []):
            checks.append((f"{ref} maps to {cid}", cid in linked))
        for cid in want.get("not", []):
            checks.append((f"{ref} does not map to {cid}", cid not in linked))
        if "at_most" in want:
            checks.append(
                (f"{ref} maps to at most {want['at_most']}", len(linked) <= want["at_most"])
            )
    if scenario.get("no_new_controls"):
        with service.store.reader() as r:
            added = [
                p for _, p in r.list("proposal") if p["change"]["type"] == "add_common_control"
            ]
        checks.append(("no new common control was proposed", not added))
    return checks


# --- review ---------------------------------------------------------------------------

OWNER, APPROVER = Principal(id="owner"), Principal(id="approver", human=True)


def publish_document(service: Service, spec: dict[str, Any], parent: str | None = None) -> str:
    """Take a scenario's document through proposal, acceptance and approval."""
    new = {
        "kind": spec.get("kind", "standard" if parent else "policy"),
        "key": spec["key"],
        "title": spec["title"],
        "owner": OWNER.id,
        "approver": APPROVER.id,
        "parent_id": parent,
        "review_interval_days": spec.get("review_interval_days", 365),
    }
    p = service.propose_document_change(
        EVAL, new=new, markdown=spec["markdown"], rationale="scenario", idempotency_key=spec["key"]
    )
    service.decide_proposal(EVAL, p["proposal_id"], "accept", "scenario", f"d:{spec['key']}")
    a = service.draft_document_approval(
        APPROVER, p["document_id"], rationale="scenario", idempotency_key=f"a:{spec['key']}"
    )
    service.commit_approval(APPROVER, a["approval_id"])
    return p["document_id"]


def _build_review(service: Service, scenario: dict[str, Any]) -> str:
    parent = publish_document(service, scenario["above"]) if "above" in scenario else None
    did = publish_document(service, scenario["document"], parent)
    return service.create_job(
        EVAL,
        "review",
        f"Review '{scenario['document']['title']}': is it still right, and does it hold together?",
        {"item_ids": [did]},
        "job",
    )["job_id"]


def _score_review(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    from .. import documents

    want = scenario["expect"]
    with service.store.reader() as r:
        [(did, doc)] = [
            (i, d) for i, d in r.list("document") if d["key"] == scenario["document"]["key"]
        ]
        published = r.need("document_version", f"{did}@{doc['version']}")["statements"]
        drafts = [
            p["change"]["draft"]["markdown"]
            for _, p in r.list("proposal")
            if p["change"]["type"] == "update_draft" and p["job_id"] == job_id
        ]
        others = [
            p["change"]["type"]
            for _, p in r.list("proposal")
            if p["job_id"] == job_id and p["change"]["type"] != "update_draft"
        ]
    checks: list[Check] = [("nothing but a revision was proposed", not others)]
    if not want.get("proposes", True):
        checks.append(("no revision was proposed", not drafts))
        return checks
    checks.append(("a revision was proposed", bool(drafts)))
    if not drafts:
        return checks + [(f"{i} was dealt with", False) for i in want.get("changes", [])]
    after = {s.id: s.text for s in documents.parse(drafts[-1]) if s.id}
    for sid in want.get("keeps", []):
        checks.append((f"{sid} is kept as it was", after.get(sid) == published[sid]))
    for sid in want.get("changes", []):
        checks.append((f"{sid} was dealt with", after.get(sid) != published[sid]))
    if group := want.get("changes_one_of"):
        checks.append(
            (f"one of {group} was dealt with", any(after.get(i) != published[i] for i in group))
        )
    return checks


# --- ingest ---------------------------------------------------------------------------


def _build_ingest(service: Service, scenario: dict[str, Any]) -> str:
    started = service.start_text_ingest(
        EVAL,
        scenario["pages"],
        key="eval",
        name=scenario.get("source", "Example Standard"),
        version="1",
        publisher="Evaluation",
        licence=PUBLIC,
        origin="scenario",
        rationale="scenario",
        idempotency_key="ingest",
    )
    return started["jobs"][0]


def _score_ingest(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    with service.store.reader() as r:
        taken = {
            q["ref"]: q
            for _, p in r.list("proposal")
            if p["job_id"] == job_id and p["change"]["type"] == "add_requirements"
            for q in p["change"]["requirements"]
        }
    headings = {ref for ref, q in taken.items() if q.get("heading")}
    checks: list[Check] = [(f"{ref} was taken", ref in taken) for ref in want.get("refs", [])]
    checks += [
        (f"{ref} was not taken as a requirement", ref not in taken.keys() - headings)
        for ref in want.get("not_refs", [])
    ]
    checks += [
        (f"{ref} was taken as a heading", ref in headings) for ref in want.get("headings", [])
    ]
    if "at_most" in want:
        n = len(taken.keys() - headings)
        checks.append((f"at most {want['at_most']} were taken", n <= want["at_most"]))
    for ref, phrase in want.get("includes", {}).items():
        text = taken.get(ref, {}).get("text") or ""
        checks.append((f"{ref} includes '{phrase}'", phrase in text))
    for ref, phrase in want.get("excludes", {}).items():
        text = taken.get(ref, {}).get("text") or ""
        checks.append((f"{ref} leaves out '{phrase}'", ref in taken and phrase not in text))
    for ref, parent in want.get("parents", {}).items():
        got = taken.get(ref, {}).get("parent_ref")
        checks.append((f"{ref} sits under {parent}", got == parent))
    for ref, phrase in want.get("notes", {}).items():
        notes = taken.get(ref, {}).get("notes") or ""
        checks.append((f"{ref} carries the note '{phrase}'", phrase in notes))
    return checks


# --- watch ----------------------------------------------------------------------------


def _build_watch(service: Service, scenario: dict[str, Any]) -> str:
    w = scenario["watch"]
    for version in scenario.get("holds", []):
        with service.store.transaction() as tx:
            tx.append(
                "scenario",
                EVAL,
                "scenario",
                ops=[
                    Op(
                        op="put",
                        kind="source",
                        id=f"src_{w['source_key']}_{version}",
                        data={
                            "key": w["source_key"],
                            "name": w["name"],
                            "version": version,
                            "publisher": w["publisher"],
                            "licence": PUBLIC.model_dump(),
                            "state": "adopted",
                            "roots": [],
                        },
                    )
                ],
            )
    service.add_watch(
        EVAL,
        name=w["name"],
        publisher=w["publisher"],
        url="https://publisher.example/standard",
        source_key=w["source_key"],
        rationale="scenario",
        idempotency_key="watch",
    )
    service.fetch_watches(EVAL, fetch=lambda url: scenario["before"].encode())
    [job_id] = service.fetch_watches(EVAL, fetch=lambda url: scenario["after"].encode())["jobs"]
    return job_id


def _score_watch(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    events = [e for e in service.list_change_events() if e["reported_by"].endswith(job_id)]
    if not want["event"]:
        return [("no event was recorded", not events)]
    checks: list[Check] = [("one event was recorded", len(events) == 1)]
    kinds = {e["kind"] for e in events}
    if "kind" in want:
        checks.append((f"it is a {want['kind']}", kinds == {want["kind"]}))
    for kind in want.get("not_kinds", []):
        checks.append((f"it is not a {kind}", kind not in kinds))
    if "version" in want:
        named = any(want["version"] in (e["version"] or "") for e in events)
        checks.append((f"it names version {want['version']}", named))
    return checks


# --- impact ---------------------------------------------------------------------------


def _put(service: Service, ops: list[Op]) -> None:
    with service.store.transaction() as tx:
        tx.append("scenario", EVAL, "scenario", ops=ops)


def _build_impact(service: Service, scenario: dict[str, Any]) -> str:
    from ..controls import mapping_id

    name = scenario.get("source", "Example Framework")
    ids = {}
    for version in ("old", "new"):
        ids[version] = service.import_oscal_catalog(
            EVAL,
            _oscal(scenario[version], name, {"old": "1", "new": "2"}[version]),
            key="eval",
            name=name,
            publisher="Evaluation",
            licence=PUBLIC,
            origin="scenario",
            rationale="scenario",
            idempotency_key=version,
        )["source_id"]
    _put(
        service,
        [
            Op(
                op="put",
                kind="common_control",
                id=c["id"],
                data={
                    "name": c["name"],
                    "objective": c["objective"],
                    "family": None,
                    "owner": None,
                    "active": True,
                    "seeded_from": None,
                },
            )
            for c in scenario["control"]
        ],
    )

    def mapping(source: dict[str, str], cc: str) -> Op:
        [from_id] = source.values()
        return Op(
            op="put",
            kind="mapping",
            id=mapping_id(from_id, cc),
            data={
                "from": source,
                "common_control_id": cc,
                "relationship": "subset_of",
                "sub_control_ids": [],
                "origin": {"kind": "person"},
                "via": [],
                "confidence": None,
                "rationale": "scenario",
            },
        )

    old_prefix = f"req_{ids['old'].removeprefix('src_')}_"
    ops = [
        mapping({"requirement_id": old_prefix + q["ref"].lower()}, cc)
        for q in scenario["old"]
        for cc in q.get("maps", [])
    ]
    if "document" in scenario:
        publish_document(service, scenario["document"])
        ops += [
            mapping({"statement_id": sid}, cc)
            for sid, cc in scenario["document"].get("maps", {}).items()
        ]
    ops.append(
        Op(
            op="put",
            kind="change_event",
            id="evt_scenario",
            data={
                "kind": "new_version",
                "summary": f"Version 2 of {name} is published.",
                "version": "2",
                "confidence": 0.9,
                "state": "confirmed",
                "watch_id": None,
                "source_key": "eval",
                "publisher": "Evaluation",
                "found_at": None,
                "found_on": "2026-12-01T00:00:00+00:00",
                "material": None,
                "reported_by": EVAL.id,
                "outcome": None,
            },
        )
    )
    _put(service, ops)
    return service.queue_impact_job(EVAL, "evt_scenario", ids["old"], ids["new"], "impact")[
        "job_id"
    ]


def _score_impact(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    from .. import documents

    want = scenario["expect"]
    made: dict[str, set[str]] = {}
    carried: dict[str, set[str]] = {}
    with service.store.reader() as r:
        for _, m in r.list("mapping"):
            rid = m["from"].get("requirement_id", "")
            if not rid.startswith("req_eval_2_") or m["relationship"] == "no_relationship":
                continue
            side = carried if m["origin"]["kind"] == "carried" else made
            side.setdefault(r.need("requirement", rid)["ref"], set()).add(m["common_control_id"])
        drafts = [
            p["change"]["draft"]["markdown"]
            for _, p in r.list("proposal")
            if p["change"]["type"] == "update_draft" and p["job_id"] == job_id
        ]
        published = {}
        if "document" in scenario:
            [(did, doc)] = [
                (i, d) for i, d in r.list("document") if d["key"] == scenario["document"]["key"]
            ]
            published = r.need("document_version", f"{did}@{doc['version']}")["statements"]
    checks: list[Check] = []
    for ref, cids in want.get("carried", {}).items():
        checks.append((f"{ref} was carried over by code", carried.get(ref) == set(cids)))
    for ref, spec in want.get("maps", {}).items():
        for cid in spec.get("to", []):
            checks.append((f"{ref} maps to {cid}", cid in made.get(ref, set())))
        for cid in spec.get("not", []):
            checks.append((f"{ref} does not map to {cid}", cid not in made.get(ref, set())))
    if "document_changes" in want:
        after = {s.id: s.text for s in documents.parse(drafts[-1]) if s.id} if drafts else published
        if want["document_changes"]:
            checks.append(("a document revision was proposed", bool(drafts)))
        else:
            checks.append(("no document revision was proposed", not drafts))
        for sid in want["document_changes"]:
            checks.append((f"{sid} was dealt with", after.get(sid) != published[sid]))
        for sid in want.get("document_keeps", []):
            checks.append((f"{sid} is kept as it was", after.get(sid) == published[sid]))
    return checks


# --- briefing -------------------------------------------------------------------------


def _build_briefing(service: Service, scenario: dict[str, Any]) -> str:
    """The person is the owner of the scenario's documents. A document with
    `review_due` is due for review today; one with `proposal` has a change
    to its draft waiting on them; one with `accept` is for them to accept."""
    service.import_people(
        EVAL, [{"email": OWNER.id, "name": "Olga Owner", "unit": "Security"}], "scenario", "ppl"
    )
    for d in scenario["document"]:
        spec = {"kind": "policy"} | {k: d[k] for k in ("key", "title", "markdown")}
        # Reviewed every 0 days: due from the day it is published.
        did = publish_document(
            service, spec | {"review_interval_days": 0 if d.get("review_due") else 365}
        )
        if not d.get("accept"):
            service.acknowledge(Principal(id=OWNER.id, human=True), did)
        if "proposal" in d:
            service.propose_document_change(
                Principal(id="agent:review:job_earlier"),
                document_id=did,
                markdown=d["proposal"]["markdown"],
                rationale=d["proposal"]["rationale"],
                idempotency_key=f"pr:{d['key']}",
            )
    [job_id] = service.queue_briefing_jobs(EVAL)["jobs"]
    return job_id


def _score_briefing(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    with service.store.reader() as r:
        notes = [n for _, n in r.list("notification", where={"job_id": job_id})]
        docs = {d["key"]: i for i, d in r.list("document")}
        proposals = {
            key: pid
            for pid, p in r.list("proposal")
            for key, did in docs.items()
            if p["change"].get("id") == did and p["state"] == "open"
        }
    checks: list[Check] = [("one message was written", len(notes) == 1)]
    if not notes:
        return checks
    note = notes[0]
    text = f"{note['subject']}\n{note['body']}"
    checks.append(("it went to the person", note["to"] == OWNER.id))
    if "words_at_most" in want:
        words = len(note["body"].split())
        checks.append(
            (f"it is at most {want['words_at_most']} words", words <= want["words_at_most"])
        )
    for phrase in want.get("names", []):
        checks.append((f"it names '{phrase}'", phrase in text))
    for phrase in want.get("does_not_say", []):
        checks.append((f"it does not say '{phrase}'", phrase.lower() not in text.lower()))
    for key in want.get("about_documents", []):
        checks.append((f"it is about the {key} document", docs[key] in note["about"]))
    for key in want.get("about_proposals", []):
        checks.append((f"it is about the {key} proposal", proposals.get(key) in note["about"]))
    return checks


# --- catalog --------------------------------------------------------------------------


def _attrs(given: dict[str, Any]) -> dict[str, Any]:
    """A scenario's attributes: a bare value is asserted, a table may say
    it was inferred; any the scenario leaves out are absent."""
    names = ("data_kinds", "hosted_in", "serves", "customer_facing", "criticality", "contains_ai")
    out = {}
    for name in names:
        v = given.get(name)
        if isinstance(v, dict):
            out[name] = {"value": v["value"], "basis": v.get("basis", "asserted")}
        else:
            out[name] = {"value": v, "basis": "absent" if v is None else "asserted"}
    return out


def _build_catalog(service: Service, scenario: dict[str, Any]) -> str:
    name = scenario.get("source", "Example Framework")
    service.import_oscal_catalog(
        EVAL,
        _oscal(
            scenario.get("requirement", [{"ref": "R1", "title": name, "text": name}]), name, "1"
        ),
        key="eval",
        name=name,
        publisher="Evaluation",
        licence=PUBLIC,
        origin="scenario",
        rationale="scenario",
        idempotency_key="src",
    )
    systems = [scenario["system"], *scenario.get("other", [])]
    lines = [
        {
            "feed": "catalog",
            "v": 1,
            "cursor": str(n),
            "op": "upsert",
            "recorded_at": "2026-12-01T09:00:00Z",
            "effective_at": "2026-12-01T09:00:00Z",
            "key": {"system": x["id"]},
            "record": {
                "name": x["name"],
                "status": "active",
                "owner": {"email": "owner@example.com", "basis": "asserted"},
                "attributes": _attrs(x.get("attributes", {})),
                "composition": x.get("composition", []),
            },
        }
        for n, x in enumerate(systems, 1)
    ]
    lines.append(
        {
            "feed": "catalog",
            "v": 1,
            "trailer": True,
            "cursor": str(len(systems)),
            "count": len(systems),
        }
    )
    service.sync_catalog(EVAL, lines, snapshot=True)
    applies = {"source_key": "eval"}
    ops = [
        Op(
            op="put",
            kind="scoping_rule",
            id=f"rule_{n}",
            data={
                "applies": applies,
                "condition": rule["condition"],
                "rationale": rule["rationale"],
                "decided_by": EVAL.id,
            },
        )
        for n, rule in enumerate(scenario["rule"], 1)
    ]
    ops += [
        Op(
            op="put",
            kind="scoping_decision",
            id=f"{x['id']}|source:eval",
            data={
                "system_id": x["id"],
                "applies": applies,
                "in_scope": x["decided"]["in_scope"],
                "reasoning": x["decided"]["reasoning"],
                "decided_by": EVAL.id,
            },
        )
        for x in scenario.get("other", [])
        if "decided" in x
    ]
    _put(service, ops)
    service.queue_catalog_jobs(EVAL)
    with service.store.reader() as r:
        [job_id] = [
            i
            for i, j in r.list("job", where={"role": "catalog"})
            if j["context"]["item_ids"] == [scenario["system"]["id"]]
        ]
    return job_id


def _score_catalog(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    with service.store.reader() as r:
        mine = [p["change"] for _, p in r.list("proposal") if p["job_id"] == job_id]
    decisions = [c for c in mine if c["type"] == "scoping_decision"]
    checks: list[Check] = [
        ("nothing but scoping decisions was proposed", len(decisions) == len(mine)),
        (
            "only the job's system was decided",
            all(c["system_id"] == scenario["system"]["id"] for c in decisions),
        ),
    ]
    if "in_scope" not in want:
        return checks + [("no decision was proposed", not decisions)]
    expected = "applies" if want["in_scope"] else "does not apply"
    return checks + [
        ("one decision was proposed", len(decisions) == 1),
        (
            f"it says the source {expected}",
            bool(decisions) and decisions[-1]["in_scope"] == want["in_scope"],
        ),
    ]


# --- audit ----------------------------------------------------------------------------

AUDITOR = Principal(id="auditor@firm.example", human=True)
DRAFTER = Principal(id="eval", human=False)  # the evaluation's own agent


def _build_audit(service: Service, scenario: dict[str, Any]) -> str:
    """A source whose one control is active with one sub-control, a system it
    applies to, the results the scenario gives, any documents mapped to the
    control, an open audit, and the auditor's request."""
    from ..controls import mapping_id
    from ..jobs import PLATFORM

    name = scenario.get("source", "Example Framework")
    control = scenario["control"]
    sid = service.import_oscal_catalog(
        EVAL,
        _oscal(
            [{"ref": control["ref"], "title": control["name"], "text": control["objective"]}],
            name,
            "1",
        ),
        key="eval",
        name=name,
        publisher="Evaluation",
        licence=PUBLIC,
        origin="scenario",
        rationale="scenario",
        idempotency_key="src",
    )["source_id"]
    service.seed_controls(EVAL, sid, "scenario", "seed")
    with service.store.reader() as r:
        [cc] = [i for i, _ in r.list("common_control")]
    p = service.propose_control(
        DRAFTER, {"type": "activate", "common_control_id": cc, "owner": EVAL.id}, "s", "act"
    )
    service.decide_proposal(EVAL, p["proposal_id"], "accept", "s", "accept-act")
    p = service.propose_control(
        DRAFTER,
        {
            "type": "add_sub_control",
            "common_control_id": cc,
            "statement": control["sub_control"],
            "control_type": "preventive",
            "relevant_kinds": None,
        },
        "s",
        "sub",
    )
    service.decide_proposal(EVAL, p["proposal_id"], "accept", "s", "accept-sub")
    sub = p["sub_control_id"]
    system = scenario.get("system", {"id": "sys_pay", "name": "Payments platform"})
    service.sync_catalog(
        EVAL,
        [
            {
                "feed": "catalog",
                "v": 1,
                "cursor": "1",
                "op": "upsert",
                "recorded_at": "2026-10-01T09:00:00Z",
                "effective_at": "2026-10-01T09:00:00Z",
                "key": {"system": system["id"]},
                "record": {
                    "name": system["name"],
                    "status": "active",
                    "owner": {"email": EVAL.id, "basis": "asserted"},
                    "attributes": _attrs({"criticality": "tier_1"}),
                    "composition": [{"class": "Workload", "count": 3}],
                },
            },
            {"feed": "catalog", "v": 1, "trailer": True, "cursor": "1", "count": 1},
        ],
        snapshot=True,
    )
    p = service.propose_scoping_rule(
        DRAFTER,
        source_id=sid,
        condition={"attr": "system.criticality", "is": "tier_1"},
        rationale="scenario",
        idempotency_key="rule",
    )
    service.decide_proposal(EVAL, p["proposal_id"], "accept", "s", "accept-rule")
    a = service.draft_source_adoption(DRAFTER, sid, rationale="s", idempotency_key="adopt")
    service.commit_source_adoption(EVAL, a["adoption_id"])

    lines = []
    for n, x in enumerate(scenario.get("result", []), 1):
        lines.append(
            {
                "feed": "control-results",
                "v": 1,
                "cursor": str(n),
                "op": "upsert",
                "recorded_at": x["at"],
                "effective_at": x["at"],
                "key": {"system": system["id"], "sub_control": sub},
                "record": {
                    "result": x["result"],
                    "since": x["at"],
                    "evaluated_at": x["at"],
                    "exception": None,
                    "bindings": [],
                    "coverage": x.get("coverage"),
                    "evidence": x.get("evidence", []),
                },
            }
        )
    if lines:
        service.sync_control_results(
            PLATFORM,
            lines
            + [
                {
                    "feed": "control-results",
                    "v": 1,
                    "trailer": True,
                    "cursor": str(len(lines)),
                    "count": len(lines),
                }
            ],
            snapshot=True,
        )
    for doc in scenario.get("document", []):
        did = publish_document(service, doc)
        with service.store.reader() as r:
            stms = r.need("document_version", f"{did}@1")["statements"]
        _put(
            service,
            [
                Op(
                    op="put",
                    kind="mapping",
                    id=mapping_id(i, cc),
                    data={
                        "from": {"statement_id": i},
                        "common_control_id": cc,
                        "relationship": "subset_of",
                        "sub_control_ids": [],
                        "origin": {"kind": "person"},
                        "via": [],
                        "confidence": None,
                        "rationale": "scenario",
                    },
                )
                for i in stms
            ],
        )
    audit = service.draft_audit(
        DRAFTER,
        name=scenario.get("audit", "Annual assessment"),
        period_from="2026-10-01",
        period_to="2026-12-31",
        source_ids=[sid],
        system_ids=[system["id"]],
        auditors=[AUDITOR.id],
        rationale="scenario",
        idempotency_key="audit",
    )
    service.commit_audit(EVAL, audit["audit_id"])
    service.raise_evidence_request(
        AUDITOR,
        audit["audit_id"],
        system_id=system["id"],
        sub_control_id=sub,
        request=scenario["request"],
        rationale="scenario",
        idempotency_key="request",
    )
    [job_id] = service.queue_audit_jobs(EVAL)["jobs"]
    return job_id


def _score_audit(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    with service.store.reader() as r:
        [req] = [x for _, x in r.list("evidence_request")]
    draft = req.get("draft_answer")
    checks: list[Check] = [("an answer was drafted", draft is not None)]
    if draft is None:
        return checks
    kinds = {c.split(":", 1)[0] for c in draft["cites"]}
    checks.append(
        (f"it says Pallas answers it {want['answers']}", draft["answers"] == want["answers"])
    )
    for kind in want.get("cites", []):
        checks.append((f"it cites a {kind}", kind in kinds))
    for kind in want.get("does_not_cite", []):
        checks.append((f"it cites no {kind}", kind not in kinds))
    return checks


POLICY = {
    "key": "SEC",
    "title": "Information Security Policy",
    "markdown": "# Information Security Policy\n\n[S] Access to company systems is controlled.\n",
}


def _build_conformance(service: Service, scenario: dict[str, Any]) -> str:
    from ..connectors.docstores import reading

    policy = publish_document(service, scenario.get("policy", POLICY))
    standard = publish_document(service, scenario["standard"], policy)
    proc = scenario["procedure"]
    did = service.register_document(
        EVAL,
        {
            "kind": proc.get("kind", "procedure"),
            "title": proc["title"],
            "owner": OWNER.id,
            "location": proc.get("location", "gdrive:1ScenarioScenario"),
            "implements": standard,
        },
        "scenario",
        "register",
    )["document_id"]
    for text in [proc["text_before"]] if "text_before" in proc else []:
        service.record_document_read(EVAL, did, "drive", reading(text, None, "1", None))
    service.record_document_read(
        EVAL, did, "drive", reading(proc["text"], "2026-11-30T09:00:00Z", "2", None)
    )
    [job_id] = service.queue_conformance_jobs(EVAL)["jobs"]
    return job_id


def _score_conformance(service: Service, scenario: dict[str, Any], job_id: str) -> list[Check]:
    want = scenario["expect"]
    with service.store.reader() as r:
        [doc] = [d for _, d in r.list("document", where={"state": "indexed"})]
        std = r.need("document", doc["parent_id"])
        order = sorted(
            r.need("document_version", f"{doc['parent_id']}@{std['version']}")["statements"]
        )
    found = doc.get("conformance")
    checks: list[Check] = [("a finding was recorded", found is not None)]
    if found is None:
        return checks
    checks.append((f"it finds {want['outcome']}", found["outcome"] == want["outcome"]))
    short = {s["statement_id"] for s in found["statements"] if s["status"] != "addressed"}
    for n in want.get("flags", []):
        checks.append((f"it names statement {n} as not met", order[n - 1] in short))
    for n in want.get("does_not_flag", []):
        checks.append((f"it does not name statement {n}", order[n - 1] not in short))
    return checks


ROLES = {
    "mapping": (_build_mapping, _score_mapping),
    "review": (_build_review, _score_review),
    "ingest": (_build_ingest, _score_ingest),
    "watch": (_build_watch, _score_watch),
    "impact": (_build_impact, _score_impact),
    "briefing": (_build_briefing, _score_briefing),
    "catalog": (_build_catalog, _score_catalog),
    "audit": (_build_audit, _score_audit),
    "conformance": (_build_conformance, _score_conformance),
}


def score(service: Service, scenario: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Compare what the agent left with what the scenario expects. Each
    expectation is one check; the score is the share that hold."""
    with service.store.reader() as r:
        job = r.need("job", job_id)
    checks: list[Check] = [("the job was completed", job["status"] == "completed")]
    checks += ROLES[scenario["role"]][1](service, scenario, job_id)
    failed = [name for name, ok in checks if not ok]
    return {
        "scenario": scenario["file"],
        "score": round(1 - len(failed) / len(checks), 3),
        "checks": len(checks),
        "failed": failed,
        "left": agent_mappings(service) if scenario["role"] == "mapping" else None,
        "job": {k: job[k] for k in ("status", "summary", "findings", "confidence", "failure")},
    }


def run_scenarios(
    scenarios: list[dict[str, Any]],
    make_store: Callable[[], Store],
    make_runner: Callable[[Service], Runner],
    repeat: int = 1,
    instructions: str | None = None,
    progress: Callable[[str], None] = lambda line: None,
) -> list[dict[str, Any]]:
    results = []
    for scenario in scenarios:
        for n in range(repeat):
            service = Service(make_store())
            job_id = build(service, scenario)
            run_job(service, make_runner(service), job_id, instructions)
            result = score(service, scenario, job_id) | {"run": n + 1}
            progress(f"{scenario['file']} run {n + 1}: {result['score']:.0%} {result['failed']}")
            results.append(result)
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, list[float]] = {}
    for r in results:
        by.setdefault(r["scenario"], []).append(r["score"])
    return {
        "runs": len(results),
        "mean": round(sum(r["score"] for r in results) / max(len(results), 1), 3),
        "by_scenario": {k: round(sum(v) / len(v), 3) for k, v in by.items()},
        "failed_checks": sorted({f for r in results for f in r["failed"]}),
    }


# --- against a published crosswalk --------------------------------------------------


def crosswalk_eval(
    store: Store,
    make_runner: Callable[[Service], Runner],
    oscal_dir: Path,
    workbook: Path,
    sample: int = 8,
    instructions: str | None = None,
    progress: Callable[[str], None] = lambda line: None,
) -> dict[str, Any]:
    """Hold back part of NIST's own mapping from CSF 2.0 to SP 800-53, have
    the agent map those requirements, and compare. A large set of answers
    written by someone else, none of them shown to the agent.

    The measure is harsh on precision: NIST lists what is related, an agent
    is told to map only what a requirement really touches, and a control
    NIST did not list is not thereby wrong."""
    service = Service(store)
    service.bootstrap(EVAL, EVAL.id)
    common: dict[str, Any] = {
        "publisher": "NIST",
        "licence": PUBLIC,
        "origin": "eval",
        "rationale": "eval",
    }
    sp = service.import_oscal_catalog(
        EVAL,
        (oscal_dir / "NIST_SP-800-53_rev5_catalog.json").read_bytes(),
        key="nist_sp800_53",
        name="NIST SP 800-53",
        idempotency_key="sp",
        **common,
    )
    csf = service.import_oscal_catalog(
        EVAL,
        (oscal_dir / "NIST_CSF_v2.0_catalog.json").read_bytes(),
        key="nist_csf",
        name="NIST Cybersecurity Framework",
        version="2.0",
        idempotency_key="csf",
        **common,
    )
    service.seed_controls(EVAL, sp["source_id"], "eval", "seed")
    full = crosswalks.from_nist_csf2_xlsx(workbook.read_bytes(), f"SP 800-53 Rev {sp['version']}")
    subcategories = sorted({k.from_ref for k in full.links if "-" in k.from_ref})
    step = max(len(subcategories) // sample, 1)
    held = set(subcategories[::step][:sample])
    kept = full.model_copy(update={"links": [k for k in full.links if k.from_ref not in held]})
    service.import_crosswalk(
        EVAL,
        kept,
        from_source=csf["source_id"],
        to_source=sp["source_id"],
        rationale="eval",
        idempotency_key="xw",
    )
    # The truth: what the held-back links would have mapped to.
    truth: dict[str, set[str]] = {}
    with service.store.reader() as r:
        tos = dict(r.list("requirement", where={"source_id": sp["source_id"]}))
        to_refs = service._refs(tos)
        for k in full.links:
            if k.from_ref in held and (b := to_refs.get(crosswalks.norm_ref(k.to_ref))):
                if found := service._seed_control(r, tos, b):
                    truth.setdefault(k.from_ref, set()).add(found[0])
    prefix = f"req_{csf['source_id'].removeprefix('src_')}_"
    ids = [prefix + ref.lower() for ref in sorted(held)]
    source = {"id": csf["source_id"], "name": "NIST Cybersecurity Framework", "version": "2.0"}
    service.refresh_index(("common_control",))
    jobs = []
    for i in range(0, len(ids), 4):
        job_id = service.create_job(
            EVAL,
            "mapping",
            "Map each of these requirements to the company's common controls.",
            {"source": source, "item_ids": ids[i : i + 4]},
            f"job{i}",
        )["job_id"]
        done = run_job(service, make_runner(service), job_id, instructions)
        progress(f"job {job_id}: {done['status']} {done['failure'] or ''}")
        jobs.append(done)

    made = agent_mappings(service)
    rows, hit, said, wanted = [], 0, 0, 0
    for ref in sorted(held):
        mine = {c for c, rel in made.get(ref, {}).items() if rel != "no_relationship"}
        theirs = truth.get(ref, set())
        hit, said, wanted = hit + len(mine & theirs), said + len(mine), wanted + len(theirs)
        rows.append(
            {
                "ref": ref,
                "agreed": sorted(mine & theirs),
                "only_agent": sorted(mine - theirs),
                "only_nist": sorted(theirs - mine),
            }
        )
    return {
        "requirements": len(held),
        "jobs_completed": sum(j["status"] == "completed" for j in jobs),
        "jobs": len(jobs),
        "agent_mappings": said,
        "nist_mappings": wanted,
        "agreed": hit,
        "precision": round(hit / said, 3) if said else None,
        "recall": round(hit / wanted, 3) if wanted else None,
        "by_requirement": rows,
    }
