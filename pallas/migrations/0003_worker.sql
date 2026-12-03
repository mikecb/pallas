-- When the worker last ran each of its tasks (STACK 2). Operational, not
-- governance: what a task did is in the ledger; this only says when to run
-- it next, so that a restarted worker does not run a daily task twice.

CREATE TABLE worker_task (
    name        text PRIMARY KEY,
    started_at  timestamptz NOT NULL,
    finished_at timestamptz,
    ok          boolean,
    result      jsonb
);
