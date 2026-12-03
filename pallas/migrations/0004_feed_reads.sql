-- When each sibling feed was last read, whether or not it said anything new
-- (STACK 4.3). Operational, like worker_task: what was read is in the
-- ledger; this only says how fresh it is.

CREATE TABLE feed_read (
    name    text PRIMARY KEY,
    read_at timestamptz NOT NULL,
    cursor  text
);
