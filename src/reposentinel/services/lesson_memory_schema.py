"""Tables for corrections, rules and decision links (SPEC-006).

None of them refers to ``pipeline_runs``: they stay when a run's logs are deleted.
"""

LESSON_MEMORY_DDL = """
-- The head of the bot's pull request when the run ended. NULL: a run from before this
-- column, or one without a pull request. Empty: it could not be read.
ALTER TABLE lesson_runs ADD COLUMN IF NOT EXISTS bot_commit VARCHAR(40);

-- What a person changed in a merged lesson. No name or email address is stored.
CREATE TABLE IF NOT EXISTS lesson_corrections (
    correction_id SERIAL       PRIMARY KEY,
    repo          VARCHAR(300) NOT NULL,
    pr_number     INTEGER      NOT NULL,
    run_id        VARCHAR(36)  NOT NULL,
    lesson_path   TEXT         NOT NULL,
    status        VARCHAR(20)  NOT NULL
                  CHECK (status IN ('corrected', 'no correction', 'skipped')),
    reason        TEXT,
    bot_commit    VARCHAR(40)  NOT NULL,
    merge_commit  VARCHAR(40),
    merged_at     TIMESTAMPTZ,
    changes_json  JSONB        NOT NULL DEFAULT '[]',
    draft_tries   INTEGER      NOT NULL DEFAULT 0,
    drafted_at    TIMESTAMPTZ,
    total_tokens  INTEGER      NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (repo, pr_number)
);

-- The text never changes after it is drafted: what the owner approved is what is used.
CREATE TABLE IF NOT EXISTS lesson_rules (
    rule_id       SERIAL       PRIMARY KEY,
    repo          VARCHAR(300) NOT NULL,
    correction_id INTEGER      NOT NULL REFERENCES lesson_corrections(correction_id),
    pr_number     INTEGER      NOT NULL,
    text          VARCHAR(300) NOT NULL,
    reason        VARCHAR(300) NOT NULL,
    scope         VARCHAR(200) NOT NULL,
    error_type    VARCHAR(40)  NOT NULL,
    forbidden     VARCHAR(80),
    status        VARCHAR(20)  NOT NULL DEFAULT 'proposed'
                  CHECK (status IN ('proposed', 'active', 'rejected', 'retired')),
    repeats       INTEGER      NOT NULL DEFAULT 0,
    times_sent    INTEGER      NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    decided_at    TIMESTAMPTZ
);

-- One row for each link in an email. Only the hash of its token is stored.
CREATE TABLE IF NOT EXISTS decision_tokens (
    token_id   SERIAL       PRIMARY KEY,
    token_hash VARCHAR(64)  UNIQUE NOT NULL,
    kind       VARCHAR(20)  NOT NULL,
    subject    VARCHAR(100) NOT NULL,
    action     VARCHAR(20)  NOT NULL,
    expires_at TIMESTAMPTZ  NOT NULL,
    used_at    TIMESTAMPTZ,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS decision_tokens_subject ON decision_tokens (kind, subject);
"""
