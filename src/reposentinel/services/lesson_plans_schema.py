"""The table of ``lesson_plans``. Apart, because ``state_store`` creates every table."""

LESSON_PLANS_DDL = """
-- One row per planned lesson. run_id is no reference: a plan outlives the logs of its run.
CREATE TABLE IF NOT EXISTS lesson_plans (
    plan_id      SERIAL       PRIMARY KEY,
    repo         VARCHAR(300) NOT NULL,
    run_id       VARCHAR(36)  NOT NULL,
    placed_json  JSONB        NOT NULL,
    status       VARCHAR(20)  NOT NULL DEFAULT 'proposed'
                 CHECK (status IN ('proposed', 'narrowed', 'rejected', 'used', 'dropped',
                                   'replaced')),
    owner_note   TEXT,
    reason       TEXT,
    total_tokens INTEGER      NOT NULL,
    created_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    -- When the owner answered, and when the plan was used, dropped or replaced.
    decided_at   TIMESTAMPTZ,
    closed_at    TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS lesson_plans_one_waits
    ON lesson_plans (repo) WHERE status IN ('proposed', 'narrowed');
"""
