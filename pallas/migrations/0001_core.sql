-- The ledger and the versioned records (STACK 4.1, 4.2).

-- Lets an exclusion constraint mix equality on text with overlap on ranges.
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE ledger (
    seq             bigserial PRIMARY KEY,
    id              text NOT NULL UNIQUE,
    type            text NOT NULL,
    payload         jsonb NOT NULL,
    principal       text NOT NULL,
    rationale       text NOT NULL,
    idempotency_key text,
    recorded_at     timestamptz NOT NULL,
    job_id          text
);
CREATE UNIQUE INDEX ledger_once ON ledger (principal, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE FUNCTION ledger_is_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'the ledger is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER ledger_no_change BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_is_append_only();

-- One row per version of anything that has history. `effective` is when it
-- applies in the world; `recorded` is when Pallas held it as current. A
-- change closes `recorded` on the old row and inserts a new one.
CREATE TABLE record (
    rid        bigserial PRIMARY KEY,
    kind       text NOT NULL,
    id         text NOT NULL,
    data       jsonb NOT NULL,
    effective  tstzrange NOT NULL,
    recorded   tstzrange NOT NULL,
    seq        bigint NOT NULL REFERENCES ledger (seq),
    closed_seq bigint REFERENCES ledger (seq),
    CHECK (NOT isempty(effective) AND NOT isempty(recorded)),
    CHECK (lower_inc(effective) AND NOT upper_inc(effective)),
    CHECK (lower_inc(recorded) AND NOT upper_inc(recorded)),
    -- No two versions of one thing are believed at the same time to apply
    -- at the same time.
    EXCLUDE USING gist (kind WITH =, id WITH =, effective WITH &&, recorded WITH &&)
);
CREATE INDEX record_current ON record (kind, id) WHERE upper_inf(recorded);
CREATE INDEX record_data ON record USING gin (data jsonb_path_ops);

-- A row is never edited. The one change allowed is to close `recorded`.
CREATE FUNCTION record_only_closes() RETURNS trigger AS $$
BEGIN
    IF NEW.rid IS DISTINCT FROM OLD.rid
        OR NEW.kind IS DISTINCT FROM OLD.kind
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.data IS DISTINCT FROM OLD.data
        OR NEW.effective IS DISTINCT FROM OLD.effective
        OR NEW.seq IS DISTINCT FROM OLD.seq
        OR lower(NEW.recorded) IS DISTINCT FROM lower(OLD.recorded)
        OR NOT upper_inf(OLD.recorded)
        OR upper_inf(NEW.recorded)
    THEN
        RAISE EXCEPTION 'a record version is never edited, only closed';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER record_no_edit BEFORE UPDATE ON record
    FOR EACH ROW EXECUTE FUNCTION record_only_closes();

-- Everything read from outside, whole, by the hash of its content (STACK 4.3).
CREATE TABLE material (
    hash       text PRIMARY KEY,
    media_type text NOT NULL,
    content    bytea NOT NULL,
    origin     text NOT NULL,
    fetched_at timestamptz NOT NULL
);
