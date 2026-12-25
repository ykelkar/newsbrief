BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

-- Feeds ---------------------------------------------------------------
CREATE TABLE feeds (
    feed_id              BIGSERIAL PRIMARY KEY,
    url                  TEXT        NOT NULL UNIQUE,
    name                 TEXT        NOT NULL,
    -- Feeds owned by the same parent company share a group, so scoring can
    -- count distinct independent sources rather than distinct feeds.
    ownership_group      TEXT        NOT NULL,
    -- Conditional GET state, so unchanged feeds cost almost nothing to poll.
    etag                 TEXT,
    last_modified        TEXT,
    last_fetched_at      TIMESTAMPTZ,
    consecutive_failures INTEGER     NOT NULL DEFAULT 0,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Stories -------------------------------------------------------------
-- Created before articles because articles.story_id references it.
CREATE TABLE stories (
    story_id      BIGSERIAL PRIMARY KEY,
    -- Running mean of member article embeddings. Dimension must match the
    -- embedding model (1536 = OpenAI text-embedding-3-small).
    centroid      vector(1536) NOT NULL,
    first_seen    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_updated  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    article_count INTEGER      NOT NULL DEFAULT 0,
    source_count  INTEGER      NOT NULL DEFAULT 0
);

-- The clusterer only compares against stories updated in the last 48h.
CREATE INDEX stories_last_updated_idx ON stories (last_updated DESC);

-- Articles ------------------------------------------------------------
CREATE TABLE articles (
    article_id   BIGSERIAL PRIMARY KEY,
    -- sha256 hex of the normalized URL; the dedup key for ingest.
    url_hash     TEXT        NOT NULL UNIQUE,
    url          TEXT        NOT NULL,
    feed_id      BIGINT      NOT NULL REFERENCES feeds (feed_id),
    story_id     BIGINT      REFERENCES stories (story_id),
    title        TEXT        NOT NULL,
    -- RSS description/summary text; used for embedding and summarization.
    description  TEXT,
    published_at TIMESTAMPTZ NOT NULL,
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Null until the clustering worker embeds the article.
    embedding    vector(1536)
);

-- The clustering worker's queue: articles not yet assigned to a story.
CREATE INDEX articles_unclustered_idx
    ON articles (published_at)
    WHERE story_id IS NULL;

CREATE INDEX articles_story_idx ON articles (story_id);
CREATE INDEX articles_feed_published_idx ON articles (feed_id, published_at DESC);

COMMIT;