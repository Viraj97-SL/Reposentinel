"""The table of ``lesson_checks``. Apart, because ``state_store`` creates every table."""

LESSON_CHECKS_DDL = """
-- One row per merged lesson. No run_id: a row outlives the run that wrote the lesson.
CREATE TABLE IF NOT EXISTS lesson_checks (
    repo          TEXT      NOT NULL,
    path          TEXT      NOT NULL,
    pr_number     INTEGER   NOT NULL,
    -- When it was written, last edited or last checked again, and the releases then.
    checked_at    TIMESTAMP NOT NULL,
    versions_json JSONB     NOT NULL,
    content_hash  TEXT,
    PRIMARY KEY (repo, path)
);
"""
