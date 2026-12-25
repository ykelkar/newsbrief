BEGIN;

CREATE TABLE story_summaries (
    story_id            BIGINT      NOT NULL REFERENCES stories (story_id) ON DELETE CASCADE,
    version             INTEGER     NOT NULL,
    headline            TEXT        NOT NULL,
    -- JSON arrays of strings.
    facts               JSONB       NOT NULL,  -- established: outlets agree / stated as fact
    disputed            JSONB       NOT NULL,  -- contested, single-party, or unconfirmed claims
    model               TEXT        NOT NULL,
    -- Story size when this version was written; the material-change check compares against these.
    input_article_count INTEGER     NOT NULL,
    input_source_count  INTEGER     NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (story_id, version)
);

COMMIT;