-- The search index: words and embeddings for finding mapping candidates
-- (STACK 4.3, 9.2). Derived and disposable: nothing else refers to it, and it
-- is refilled from the records.

-- pgvector lives in its own schema so that it can be installed once by a
-- superuser and used by the application role. scripts/dev-db.sh does this.
CREATE SCHEMA IF NOT EXISTS ext;
CREATE EXTENSION IF NOT EXISTS vector SCHEMA ext;

CREATE TABLE search_index (
    kind      text NOT NULL,
    id        text NOT NULL,
    body      text NOT NULL,
    body_hash text NOT NULL,
    tsv       tsvector GENERATED ALWAYS AS (to_tsvector('english', body)) STORED,
    model     text,
    embedding ext.vector,
    PRIMARY KEY (kind, id)
);
CREATE INDEX search_words ON search_index USING gin (tsv);
