"""The worker (STACK 2): what Pallas does on a clock rather than on request.

Each task runs when it is due, by when it last started, which is kept in the
`worker_task` table so that a restarted worker does not run a daily task
twice. One worker ticks at a time; a second waits its turn. A task that
fails is recorded and does not stop the others. Tasks that need something
configured (Nomos's or Aletheia's address, a backend for agents, a repository to publish
to) are skipped until it is. Everything a task changes goes through the
service, under the platform's own identity, and is in the ledger."""

from __future__ import annotations

import json
import os
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from .jobs import PLATFORM
from .service import Service

Env = Mapping[str, str]


@dataclass(frozen=True)
class Task:
    name: str
    every: timedelta
    run: Callable[[Service, Env], Any]
    does: str
    needs: str | None = None  # an environment variable that must be set


def _sync_catalog(service: Service, env: Env) -> Any:
    from .catalogfeed import HttpFeed, pull

    return pull(service, PLATFORM, HttpFeed.from_env(env))


def _sync_results(service: Service, env: Env) -> Any:
    from .catalogfeed import HttpFeed, pull_results

    return pull_results(service, PLATFORM, HttpFeed.from_env(env, "control-results"))


def _sync_connections(service: Service, env: Env) -> Any:
    from .catalogfeed import HttpFeed, pull_connections

    return pull_connections(service, PLATFORM, HttpFeed.from_env(env, "inventory-changes"))


def _sync_risk(service: Service, env: Env) -> Any:
    from .catalogfeed import HttpFeed, pull_risk

    return pull_risk(service, PLATFORM, HttpFeed.aletheia(env))


def _sync_directory(service: Service, env: Env) -> Any:
    from .connectors import directory

    return directory.sync(service, PLATFORM, directory.from_env(env))


def _read_documents(service: Service, env: Env) -> Any:
    from .connectors import docstores

    return docstores.read_all(service, PLATFORM, docstores.from_env(env))


def _run_jobs(service: Service, env: Env) -> Any:
    from .agents import make_runner, run_queued

    runner = make_runner(env["PALLAS_AGENT_BACKEND"], service, model=env.get("PALLAS_AGENT_MODEL"))
    return run_queued(service, runner, int(env.get("PALLAS_AGENT_JOBS_PER_TICK", "5")))


# In the order they run within a tick: what reads the outside world first,
# then the clocks, then what queues and runs agents, and delivery last, so
# that a briefing written this tick is sent this tick.
TASKS = [
    Task(
        "sync-catalog",
        timedelta(minutes=15),
        _sync_catalog,
        "read Nomos's catalog feed",
        needs="PALLAS_NOMOS_URL",
    ),
    Task(
        "sync-results",
        timedelta(minutes=15),
        _sync_results,
        "read Nomos's control results",
        needs="PALLAS_NOMOS_URL",
    ),
    Task(
        "sync-connections",
        timedelta(minutes=15),
        _sync_connections,
        "read connections outside the company from Nomos's inventory changes",
        needs="PALLAS_NOMOS_URL",
    ),
    Task(
        "sync-risk",
        timedelta(minutes=15),
        _sync_risk,
        "read Aletheia's risk feed",
        needs="PALLAS_ALETHEIA_URL",
    ),
    Task(
        "sync-directory",
        timedelta(hours=6),
        _sync_directory,
        "read people, units and managers from the directory",
        needs="PALLAS_DIRECTORY",
    ),
    Task(
        "read-documents",
        timedelta(days=1),
        _read_documents,
        "read each indexed procedure and guideline from where its team keeps it",
        needs="PALLAS_DOCUMENT_STORES",
    ),
    Task(
        "queue-catalog",
        timedelta(minutes=15),
        lambda s, e: s.queue_catalog_jobs(PLATFORM),
        "queue a catalog job for each system its scoping rules cannot settle",
        needs="PALLAS_NOMOS_URL",
    ),
    Task(
        "lapse-exceptions",
        timedelta(hours=1),
        lambda s, e: s.lapse_exceptions(),
        "lapse exceptions past their end",
    ),
    Task(
        "fetch",
        timedelta(days=1),
        lambda s, e: s.fetch_watches(PLATFORM),
        "read the watch list and queue jobs for what changed",
    ),
    Task(
        "queue-reviews",
        timedelta(days=1),
        lambda s, e: s.queue_review_jobs(PLATFORM),
        "queue a review job for each document coming due or questioned by results",
    ),
    Task(
        "queue-briefings",
        timedelta(days=1),
        lambda s, e: s.queue_briefing_jobs(PLATFORM),
        "queue a briefing job for each person with something waiting",
    ),
    Task(
        "queue-audit",
        timedelta(hours=1),
        lambda s, e: s.queue_audit_jobs(PLATFORM),
        "queue an Audit agent job for each new evidence request",
    ),
    Task(
        "queue-conformance",
        timedelta(days=1),
        lambda s, e: s.queue_conformance_jobs(PLATFORM),
        "queue a Conformance job for each procedure or guideline read new or changed",
        needs="PALLAS_DOCUMENT_STORES",
    ),
    Task(
        "run-jobs", timedelta(0), _run_jobs, "run queued agent jobs", needs="PALLAS_AGENT_BACKEND"
    ),
    Task(
        "publish",
        timedelta(hours=1),
        lambda s, e: s.publish_to_git(PLATFORM, Path(e["PALLAS_PUBLISH_REPO"])),
        "commit approved versions to the Git repository",
        needs="PALLAS_PUBLISH_REPO",
    ),
    Task(
        "index",
        timedelta(days=1),
        lambda s, e: s.refresh_index(),
        "bring the search index up to date",
    ),
    Task(
        "deliver",
        timedelta(0),
        lambda s, e: s.deliver(environ=e),
        "post waiting notifications to their webhooks",
    ),
]
BY_NAME = {t.name: t for t in TASKS}


def status(service: Service, env: Env | None = None) -> list[dict[str, Any]]:
    """Each task: what it does, how often, whether it is configured, and
    when it last ran and how that went."""
    env = os.environ if env is None else env
    runs = service.store.task_runs()
    now = service.store.clock()
    out = []
    for t in TASKS:
        last = runs.get(t.name)
        out.append(
            {
                "task": t.name,
                "does": t.does,
                "every": str(t.every) if t.every else "every tick",
                "configured": not t.needs or bool(env.get(t.needs)),
                "needs": t.needs,
                "last_started": last and last["started_at"].isoformat(),
                "last_finished": last and last["finished_at"] and last["finished_at"].isoformat(),
                "ok": last and last["ok"],
                "due": _due(t, last, now),
            }
        )
    return out


def _due(task: Task, last: dict[str, Any] | None, now) -> bool:
    return last is None or now - last["started_at"] >= task.every


def tick(
    service: Service,
    env: Env | None = None,
    *,
    only: list[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run every task that is due, or only the ones named; `force` runs them
    whether due or not. Returns what each did, or why it did not run."""
    env = os.environ if env is None else env
    if unknown := set(only or []) - set(BY_NAME):
        raise ValueError(f"no task {sorted(unknown)[0]}; there are {', '.join(BY_NAME)}")
    out: dict[str, Any] = {}
    with service.store.worker_lock() as mine:
        if not mine:
            return {"skipped": "another worker is ticking"}
        runs = service.store.task_runs()
        for t in TASKS:
            if only and t.name not in only:
                continue
            if t.needs and not env.get(t.needs):
                continue
            if not force and not _due(t, runs.get(t.name), service.store.clock()):
                continue
            service.store.task_started(t.name, service.store.clock())
            try:
                result, ok = t.run(service, env), True
            except Exception as e:  # noqa: BLE001 - one failed task must not stop the rest
                result = {"error": f"{type(e).__name__}: {e}"[:500]}
                result["trace"] = traceback.format_exc(limit=3)[-1500:]
                ok = False
            service.store.task_finished(t.name, service.store.clock(), ok, _jsonable(result))
            out[t.name] = result if ok else {"error": result["error"]}
    return out


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))
