"""Storage: the append-only ledger and the versioned records (STACK 4).

Every record that has history is a row with two ranges: `effective`, when it
applies in the world, and `recorded`, when Pallas held it as current. A change
closes `recorded` on the rows it replaces and inserts new ones, in the same
transaction as the ledger entry that caused it. Reading the past is a query.

The rows can be rebuilt from the ledger alone, because each entry carries the
record ops it made."""

from __future__ import annotations

import builtins
import hashlib
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .model import Entry, Op, PallasError, Principal, Version

Clock = Callable[[], datetime]

_LOCK = 7_255_001  # advisory lock: one writer at a time
_WORKER_LOCK = 7_255_002  # advisory lock: one worker ticking at a time
_TICK = timedelta(microseconds=1)


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _apply(cur, op: Op, seq: int, at: datetime) -> None:
    """Make one op true as of recorded time `at`. Used live and on rebuild, so
    the two cannot differ."""
    start = op.start if op.start is not None else at
    if op.end is not None and op.end <= start:
        raise PallasError("invalid_input", "a record must end after it starts", "end")
    cur.execute(
        "SELECT rid, data, lower(effective), upper(effective), lower(recorded) FROM record"
        " WHERE kind = %s AND id = %s AND upper_inf(recorded)"
        " AND effective && tstzrange(%s, %s) ORDER BY lower(effective) FOR UPDATE",
        (op.kind, op.id, start, op.end),
    )
    replaced = cur.fetchall()
    # A version written earlier in this same entry was never held for any
    # length of time, so it is dropped; anything older is closed.
    fresh = [r[0] for r in replaced if r[4] == at]
    older = [r[0] for r in replaced if r[4] != at]
    if fresh:
        cur.execute("DELETE FROM record WHERE rid = ANY(%s)", (fresh,))
    if older:
        cur.execute(
            "UPDATE record SET recorded = tstzrange(lower(recorded), %s), closed_seq = %s"
            " WHERE rid = ANY(%s)",
            (at, seq, older),
        )
    keep: list[tuple[dict, datetime, datetime | None]] = []
    for _, data, lo, hi, _ in replaced:
        # What the old version still says outside the span being rewritten.
        if lo < start:
            keep.append((data, lo, start))
        if op.end is not None and (hi is None or hi > op.end):
            keep.append((data, op.end, hi))
    if op.op == "put":
        keep.append((op.data or {}, start, op.end))
    for data, lo, hi in keep:
        cur.execute(
            "INSERT INTO record (kind, id, data, effective, recorded, seq)"
            " VALUES (%s, %s, %s, tstzrange(%s, %s), tstzrange(%s, NULL), %s)",
            (op.kind, op.id, Jsonb(data), lo, hi, at, seq),
        )


_ENTRY_COLS = (
    "seq, id, type, payload, principal, rationale, idempotency_key, recorded_at, job_id, agent"
)


def _entry(row) -> Entry:
    payload = dict(row[3])
    ops = [Op.model_validate(o) for o in payload.pop("ops", [])]
    return Entry(
        seq=row[0],
        id=row[1],
        type=row[2],
        payload=payload,
        ops=ops,
        principal=row[4],
        rationale=row[5],
        idempotency_key=row[6],
        recorded_at=row[7],
        job_id=row[8],
        agent=row[9],
    )


_VERSION_COLS = (
    "kind, id, data, lower(effective), upper(effective), lower(recorded), upper(recorded),"
    " seq, closed_seq"
)


def _version(row) -> Version:
    return Version(
        kind=row[0],
        id=row[1],
        data=row[2],
        effective_from=row[3],
        effective_to=row[4],
        recorded_from=row[5],
        recorded_to=row[6],
        seq=row[7],
        closed_seq=row[8],
    )


def _filters(
    sql: str,
    params: list[Any],
    where: dict[str, Any] | None,
    ids: list[str] | None,
    any_of: dict[str, list[str]] | None,
) -> tuple[str, list[Any]]:
    if where:
        sql += " AND data @> %s"
        params.append(Jsonb(where))
    if ids is not None:
        sql += " AND id = ANY(%s)"
        params.append(list(ids))
    for field, values in (any_of or {}).items():
        sql += " AND data->>%s = ANY(%s)"
        params += [field, list(values)]
    return sql, params


class Reader:
    """Reads of the versioned records, inside or outside a transaction.

    `as_of` asks what applied at a moment; the default is now. `known_at` asks
    what Pallas held at a moment; the default is what it holds now."""

    def __init__(self, cur, clock: Clock):
        self._cur = cur
        self._clock = clock

    def today(self):
        """The current date, by the store's clock."""
        return self._clock().date()

    def _when(
        self, as_of: datetime | None, known_at: datetime | None
    ) -> tuple[str, builtins.list[Any]]:
        sql = " AND effective @> %s::timestamptz"
        args: builtins.list[Any] = [as_of or known_at or self._clock()]
        if known_at is None:
            sql += " AND upper_inf(recorded)"
        else:
            sql += " AND recorded @> %s::timestamptz"
            args.append(known_at)
        return sql, args

    def get(
        self,
        kind: str,
        id: str,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
    ) -> dict[str, Any] | None:
        when, args = self._when(as_of, known_at)
        self._cur.execute(
            f"SELECT data FROM record WHERE kind = %s AND id = %s{when}", [kind, id, *args]
        )
        row = self._cur.fetchone()
        return row[0] if row else None

    def need(
        self,
        kind: str,
        id: str,
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
    ) -> dict[str, Any]:
        """As `get`, for a record that must be there: one that is not is
        refused as not found, not passed on as None."""
        found = self.get(kind, id, as_of=as_of, known_at=known_at)
        if found is None:
            raise PallasError("not_found", f"no {kind} {id}")
        return found

    def list(
        self,
        kind: str,
        *,
        where: dict[str, Any] | None = None,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
        order_by: str = "id",
        ids: builtins.list[str] | None = None,
        any_of: dict[str, builtins.list[str]] | None = None,
    ) -> builtins.list[tuple[str, dict[str, Any]]]:
        """Every record of a kind whose data contains `where`, as (id, data).
        `ids` keeps only those ids; `any_of` only those whose top-level
        field is one of the values given. Each is one query, however many."""
        when, args = self._when(as_of, known_at)
        sql = f"SELECT id, data FROM record WHERE kind = %s{when}"
        params: builtins.list[Any] = [kind, *args]
        sql, params = _filters(sql, params, where, ids, any_of)
        order = "id" if order_by == "id" else "data->>%s, id"
        if order_by != "id":
            params.append(order_by)
        self._cur.execute(f"{sql} ORDER BY {order}", params)
        return [(r[0], r[1]) for r in self._cur.fetchall()]

    def versions(
        self,
        kind: str,
        *,
        where: dict[str, Any] | None = None,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
    ) -> builtins.list[Version]:
        """As `list`, but each record with its row: the ledger position that
        wrote it is what a feed calls `since_cursor`."""
        when, args = self._when(as_of, known_at)
        sql = f"SELECT {_VERSION_COLS} FROM record WHERE kind = %s{when}"
        params: builtins.list[Any] = [kind, *args]
        if where:
            sql += " AND data @> %s"
            params.append(Jsonb(where))
        self._cur.execute(f"{sql} ORDER BY id", params)
        return [_version(r) for r in self._cur.fetchall()]

    def during(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        *,
        where: dict[str, Any] | None = None,
        any_of: dict[str, builtins.list[str]] | None = None,
    ) -> builtins.list[Version]:
        """Every version now believed of a kind that applied at some moment
        in [start, end), oldest first: what held across a period."""
        sql = (
            f"SELECT {_VERSION_COLS} FROM record WHERE kind = %s"
            " AND effective && tstzrange(%s, %s) AND upper_inf(recorded)"
        )
        params: builtins.list[Any] = [kind, start, end]
        sql, params = _filters(sql, params, where, None, any_of)
        self._cur.execute(f"{sql} ORDER BY id, lower(effective)", params)
        return [_version(r) for r in self._cur.fetchall()]

    def position(self, known_at: datetime | None = None) -> int:
        """The last ledger position written, or written by `known_at`."""
        if known_at is None:
            self._cur.execute("SELECT coalesce(max(seq), 0) FROM ledger")
        else:
            self._cur.execute(
                "SELECT coalesce(max(seq), 0) FROM ledger WHERE recorded_at <= %s", (known_at,)
            )
        return self._cur.fetchone()[0]

    def recorded_at(self, seq: int) -> datetime | None:
        """When the ledger entry at a position was written."""
        self._cur.execute("SELECT recorded_at FROM ledger WHERE seq = %s", (seq,))
        row = self._cur.fetchone()
        return row and row[0]

    def recorded_at_many(self, seqs: builtins.list[int]) -> dict[int, datetime]:
        """`recorded_at` for many positions in one query."""
        self._cur.execute("SELECT seq, recorded_at FROM ledger WHERE seq = ANY(%s)", (list(seqs),))
        return {r[0]: r[1] for r in self._cur.fetchall()}

    def version_before(self, kind: str, id: str, seq: int) -> dict[str, Any] | None:
        """A thing as the last entry before a position left it: what a feed
        repeats when that position ends it."""
        earlier = [v for v in self.history(kind, id) if v.seq < seq]
        return max(earlier, key=lambda v: v.seq).data if earlier else None

    def entries_of(self, types: builtins.list[str], after: int, limit: int) -> builtins.list[Entry]:
        """Ledger entries of the given types after a position, in order."""
        self._cur.execute(
            f"SELECT {_ENTRY_COLS} FROM ledger WHERE seq > %s AND type = ANY(%s)"
            " ORDER BY seq LIMIT %s",
            (after, types, limit),
        )
        return [_entry(r) for r in self._cur.fetchall()]

    def agent_entries(
        self, types: builtins.list[str], after: int, limit: int, upto: int | None = None
    ) -> builtins.list[Entry]:
        """Ledger entries a job wrote, or of the given types, after a
        position and in order: what the `agent-work` feed is made from."""
        self._cur.execute(
            f"SELECT {_ENTRY_COLS} FROM ledger WHERE seq > %s AND seq <= %s"
            " AND (job_id IS NOT NULL OR type = ANY(%s)) ORDER BY seq LIMIT %s",
            (after, upto if upto is not None else 2**62, types, limit),
        )
        return [_entry(r) for r in self._cur.fetchall()]

    def get_many(
        self,
        kind: str,
        ids: builtins.list[str],
        *,
        as_of: datetime | None = None,
        known_at: datetime | None = None,
    ) -> dict[str, dict[str, Any]]:
        """`get` for many ids in one query: each id held, to its data."""
        if not ids:
            return {}
        return dict(self.list(kind, ids=list(ids), as_of=as_of, known_at=known_at))

    def histories(
        self, kind: str, ids: builtins.list[str] | None = None
    ) -> dict[str, builtins.list[Version]]:
        """`history` for many things of a kind (every one, if `ids` is
        None) in one query, by id."""
        sql = f"SELECT {_VERSION_COLS} FROM record WHERE kind = %s"
        params: builtins.list[Any] = [kind]
        if ids is not None:
            sql += " AND id = ANY(%s)"
            params.append(list(ids))
        self._cur.execute(f"{sql} ORDER BY id, lower(recorded), lower(effective)", params)
        out: dict[str, list[Version]] = {}
        for row in self._cur.fetchall():
            v = _version(row)
            out.setdefault(v.id, []).append(v)
        return out

    def history(self, kind: str, id: str) -> builtins.list[Version]:
        """Every version ever held of one thing, oldest belief first."""
        self._cur.execute(
            f"SELECT {_VERSION_COLS} FROM record WHERE kind = %s AND id = %s"
            " ORDER BY lower(recorded), lower(effective)",
            (kind, id),
        )
        return [_version(r) for r in self._cur.fetchall()]

    def entry_for_key(self, principal: str, key: str) -> Entry | None:
        self._cur.execute(
            f"SELECT {_ENTRY_COLS} FROM ledger WHERE principal = %s AND idempotency_key = %s",
            (principal, key),
        )
        row = self._cur.fetchone()
        return _entry(row) if row else None

    def search_words(self, kind: str, text: str, limit: int) -> builtins.list[tuple[str, float]]:
        """The entries of a kind that share the most telling words with `text`."""
        self._cur.execute(
            "WITH q AS (SELECT to_tsquery('english', string_agg(quote_literal(l), ' | ')) AS q"
            " FROM unnest(tsvector_to_array(to_tsvector('english', %s))) AS l)"
            " SELECT id, ts_rank(tsv, q.q) FROM search_index, q"
            " WHERE kind = %s AND q.q IS NOT NULL AND tsv @@ q.q"
            " ORDER BY 2 DESC, id LIMIT %s",
            (text, kind, limit),
        )
        return [(r[0], float(r[1])) for r in self._cur.fetchall()]

    def search_similar(
        self, kind: str, vector: builtins.list[float], model: str, limit: int
    ) -> builtins.list[tuple[str, float]]:
        """The entries of a kind nearest in meaning, by the named model."""
        literal = "[" + ",".join(f"{x:.6f}" for x in vector) + "]"
        self._cur.execute(
            "SELECT id, 1 - (embedding <=> %s::vector) FROM search_index"
            " WHERE kind = %s AND model = %s ORDER BY embedding <=> %s::vector, id LIMIT %s",
            (literal, kind, model, literal, limit),
        )
        return [(r[0], float(r[1])) for r in self._cur.fetchall()]

    def ledger_is_empty(self) -> bool:
        self._cur.execute("SELECT NOT EXISTS (SELECT 1 FROM ledger)")
        return self._cur.fetchone()[0]


class Transaction(Reader):
    """One atomic change: ledger entries and the record versions they make."""

    def __init__(self, cur, clock: Clock):
        super().__init__(cur, clock)
        cur.execute("SELECT max(recorded_at) FROM ledger")
        self._last: datetime | None = cur.fetchone()[0]
        self.appended: builtins.list[Entry] = []

    def _now(self) -> datetime:
        # Recorded time never repeats or runs backwards, whatever the clock does,
        # so a version is never closed at the instant it was opened.
        now = self._clock()
        if self._last is not None and now <= self._last:
            now = self._last + _TICK
        self._last = now
        return now

    def append(
        self,
        type: str,
        principal: Principal,
        rationale: str,
        *,
        payload: dict[str, Any] | None = None,
        ops: builtins.list[Op] | None = None,
        idempotency_key: str | None = None,
    ) -> Entry:
        entry = Entry(
            id=new_id("led"),
            type=type,
            payload=payload or {},
            ops=ops or [],
            principal=principal.id,
            rationale=rationale,
            idempotency_key=idempotency_key,
            recorded_at=self._now(),
            job_id=principal.job_id,
            agent=principal.agent,
        )
        for op in entry.ops:
            if op.start is None:
                op.start = entry.recorded_at
        stored = entry.payload | {"ops": [o.model_dump(mode="json") for o in entry.ops]}
        self._cur.execute(
            "INSERT INTO ledger (id, type, payload, principal, rationale, idempotency_key,"
            " recorded_at, job_id, agent) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " RETURNING seq",
            (
                entry.id,
                entry.type,
                Jsonb(stored),
                entry.principal,
                entry.rationale,
                entry.idempotency_key,
                entry.recorded_at,
                entry.job_id,
                entry.agent,
            ),
        )
        entry.seq = self._cur.fetchone()[0]
        for op in entry.ops:
            _apply(self._cur, op, entry.seq, entry.recorded_at)
        self.appended.append(entry)
        return entry

    def index_sync(self, kind: str, bodies: dict[str, str], embedder) -> int:
        """Make the search index for a kind match `bodies`, embedding only
        what is new or changed. Returns how many entries were written."""
        self._cur.execute("SELECT id, body_hash, model FROM search_index WHERE kind = %s", (kind,))
        have = {r[0]: (r[1], r[2]) for r in self._cur.fetchall()}
        gone = [i for i in have if i not in bodies]
        if gone:
            self._cur.execute(
                "DELETE FROM search_index WHERE kind = %s AND id = ANY(%s)", (kind, gone)
            )
        hashes = {i: hashlib.sha256(b.encode()).hexdigest() for i, b in bodies.items()}
        stale = [i for i in bodies if have.get(i) != (hashes[i], embedder.name)]
        for start in range(0, len(stale), 64):
            batch = stale[start : start + 64]
            vectors = embedder.embed([bodies[i] for i in batch])
            for i, vec in zip(batch, vectors, strict=True):
                literal = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
                self._cur.execute(
                    "INSERT INTO search_index (kind, id, body, body_hash, model, embedding)"
                    " VALUES (%s, %s, %s, %s, %s, %s::vector)"
                    " ON CONFLICT (kind, id) DO UPDATE SET body = EXCLUDED.body,"
                    " body_hash = EXCLUDED.body_hash, model = EXCLUDED.model,"
                    " embedding = EXCLUDED.embedding",
                    (kind, i, bodies[i], hashes[i], embedder.name, literal),
                )
        return len(stale)

    def put_material(self, content: bytes, media_type: str, origin: str) -> str:
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        self._cur.execute(
            "INSERT INTO material (hash, media_type, content, origin, fetched_at)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (hash) DO NOTHING",
            (digest, media_type, content, origin, self._clock()),
        )
        return digest


# Set for the length of a dry run (STACK 22): every transaction begun under
# it is rolled back instead of committed.
DRY_RUN: ContextVar[bool] = ContextVar("pallas_dry_run", default=False)


@contextmanager
def dry_run() -> Iterator[None]:
    token = DRY_RUN.set(True)
    try:
        yield
    finally:
        DRY_RUN.reset(token)


class Store:
    def __init__(self, dsn: str, clock: Clock = utcnow):
        self._dsn = dsn
        self.clock = clock

    def _connect(self):
        # pgvector's type and operators live in the `ext` schema.
        return psycopg.connect(self._dsn, options="-c search_path=public,ext")

    def migrate(self) -> builtins.list[str]:
        """Apply any migration not yet applied, in name order."""
        files = sorted(
            (f for f in resources.files("pallas.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name,
        )
        done: builtins.list[str] = []
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            cur.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations"
                " (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            cur.execute("SELECT name FROM schema_migrations")
            have = {r[0] for r in cur.fetchall()}
            for f in files:
                if f.name not in have:
                    cur.execute(f.read_text())
                    cur.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                    done.append(f.name)
        return done

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            yield Transaction(cur, self.clock)
            if DRY_RUN.get():
                # A dry run (STACK 22): everything was checked and worked out
                # as for real, and none of it is kept.
                conn.rollback()

    @contextmanager
    def reader(self, consistent: bool = False) -> Iterator[Reader]:
        """Reads. `consistent` sees one moment throughout, as a feed's
        snapshot must: every entry up to its cursor and none after."""
        with self._connect() as conn, conn.cursor() as cur:
            if consistent:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield Reader(cur, self.clock)

    @contextmanager
    def worker_lock(self) -> Iterator[bool]:
        """Hold the worker's lock for as long as the block runs, if no other
        worker holds it. Yields whether this one got it."""
        with self._connect() as conn:
            conn.autocommit = True
            got = conn.execute("SELECT pg_try_advisory_lock(%s)", (_WORKER_LOCK,)).fetchone()[0]
            try:
                yield got
            finally:
                if got:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (_WORKER_LOCK,))

    def task_runs(self) -> dict[str, dict[str, Any]]:
        """When the worker last started and finished each task, and how it went."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT name, started_at, finished_at, ok, result FROM worker_task")
            return {
                r[0]: {"started_at": r[1], "finished_at": r[2], "ok": r[3], "result": r[4]}
                for r in cur.fetchall()
            }

    def task_started(self, name: str, at: datetime) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO worker_task (name, started_at) VALUES (%s, %s) ON CONFLICT (name)"
                " DO UPDATE SET started_at = excluded.started_at, finished_at = NULL,"
                " ok = NULL, result = NULL",
                (name, at),
            )

    def task_finished(self, name: str, at: datetime, ok: bool, result: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE worker_task SET finished_at = %s, ok = %s, result = %s WHERE name = %s",
                (at, ok, Jsonb(result), name),
            )

    def feed_was_read(self, name: str, at: datetime, cursor: str | None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO feed_read (name, read_at, cursor) VALUES (%s, %s, %s)"
                " ON CONFLICT (name) DO UPDATE SET read_at = excluded.read_at,"
                " cursor = excluded.cursor",
                (name, at, cursor),
            )

    def feed_reads(self) -> dict[str, tuple[datetime, str | None]]:
        """Every sibling feed ever read: when last, and the cursor then."""
        with self._connect() as conn:
            rows = conn.execute("SELECT name, read_at, cursor FROM feed_read").fetchall()
        return {name: (at, cursor) for name, at, cursor in rows}

    def feed_read_at(self, name: str) -> datetime | None:
        """When a sibling feed was last read, or None if never."""
        with self._connect() as conn:
            row = conn.execute("SELECT read_at FROM feed_read WHERE name = %s", (name,)).fetchone()
        return row and row[0]

    def entries(self, after: int = 0) -> builtins.list[Entry]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_ENTRY_COLS} FROM ledger WHERE seq > %s ORDER BY seq", (after,))
            return [_entry(r) for r in cur.fetchall()]

    def material(self, digest: str) -> bytes:
        """As `get_material`, for material a record names, which is never
        removed: missing, it is refused as not found."""
        found = self.get_material(digest)
        if found is None:
            raise PallasError("not_found", f"no material {digest}")
        return found

    def get_material(self, digest: str) -> bytes | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT content FROM material WHERE hash = %s", (digest,))
            row = cur.fetchone()
            return bytes(row[0]) if row else None

    @staticmethod
    def _rows(cur) -> builtins.list[tuple]:
        cur.execute(
            f"SELECT {_VERSION_COLS} FROM record"
            " ORDER BY kind, id, lower(recorded), lower(effective)"
        )
        return [(*r[:2], json.dumps(r[2], sort_keys=True), *r[3:]) for r in cur.fetchall()]

    def verify(self) -> dict[str, Any]:
        """Rebuild every record version from the ledger alone and compare with
        what is stored. The stored rows are left as they were."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            stored = self._rows(cur)
            cur.execute("SAVEPOINT before_rebuild")
            cur.execute("TRUNCATE record")
            cur.execute(f"SELECT {_ENTRY_COLS} FROM ledger ORDER BY seq")
            entries = [_entry(r) for r in cur.fetchall()]
            for entry in entries:
                for op in entry.ops:
                    _apply(cur, op, entry.seq, entry.recorded_at)
            rebuilt = self._rows(cur)
            cur.execute("ROLLBACK TO SAVEPOINT before_rebuild")
        differing = len(set(stored) ^ set(rebuilt))
        return {
            "consistent": stored == rebuilt,
            "entries": len(entries),
            "versions": len(stored),
            "differing": differing,
        }

    def rebuild(self) -> int:
        """Replace the record versions with a replay of the ledger."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            cur.execute("TRUNCATE record")
            cur.execute(f"SELECT {_ENTRY_COLS} FROM ledger ORDER BY seq")
            entries = [_entry(r) for r in cur.fetchall()]
            for entry in entries:
                for op in entry.ops:
                    _apply(cur, op, entry.seq, entry.recorded_at)
            cur.execute("SELECT count(*) FROM record")
            return cur.fetchone()[0]
