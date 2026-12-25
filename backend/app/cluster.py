"""Clustering worker: embeds new articles and groups them into stories.

Run once:   python -m app.cluster --once
Run loop:   python -m app.cluster            (every 10 minutes by default)

Only one instance may run at a time (enforced with a Postgres advisory lock).
Only articles published inside the clustering window are processed; older
backlog stays unembedded and unclustered.
"""

import argparse
import json
import logging
import sys
import time

import psycopg

from app.config import settings
from app.db import pool
from app.embeddings import get_embedder, to_pgvector

log = logging.getLogger("cluster")

LOCK_KEY = 727001
BATCH_SIZE = 64
EMBED_TEXT_LIMIT = 1000


def article_text(title: str, description: str | None) -> str:
    return f"{title}. {(description or '')[:EMBED_TEXT_LIMIT]}".strip()


def check_model_consistency(model_id: str) -> None:
    with pool.connection() as conn:
        bad_articles, bad_stories = conn.execute(
            """SELECT
                 (SELECT count(*) FROM articles
                   WHERE embedding IS NOT NULL
                     AND embedding_model IS DISTINCT FROM %(m)s),
                 (SELECT count(*) FROM stories
                   WHERE embedding_model IS DISTINCT FROM %(m)s)""",
            {"m": model_id},
        ).fetchone()
    if bad_articles or bad_stories:
        log.error(
            "Database holds %d articles and %d stories embedded with a different "
            "model than the configured %s. Run: python -m app.reembed --yes",
            bad_articles, bad_stories, model_id,
        )
        sys.exit(1)


def refresh_source_count(conn, story_id: int) -> None:
    conn.execute(
        """UPDATE stories SET source_count = (
               SELECT count(DISTINCT f.ownership_group)
               FROM articles a JOIN feeds f USING (feed_id)
               WHERE a.story_id = %(s)s)
           WHERE story_id = %(s)s""",
        {"s": story_id},
    )


def process_batch(conn, embedder, rows) -> tuple[int, int]:
    threshold = settings.cluster_similarity_threshold
    vectors = embedder.embed([article_text(r[2], r[3]) for r in rows])
    joined = created = 0

    for (article_id, _feed_id, _title, _desc, published_at), vec in zip(rows, vectors):
        literal = to_pgvector(vec)
        match = conn.execute(
            """SELECT story_id, centroid::text, article_count,
                      1 - (centroid <=> %(v)s::vector) AS sim
               FROM stories
               WHERE embedding_model = %(m)s
                 AND last_updated > now() - make_interval(hours => %(h)s)
               ORDER BY centroid <=> %(v)s::vector
               LIMIT 1""",
            {"v": literal, "m": embedder.model_id, "h": settings.cluster_window_hours},
        ).fetchone()

        if match and match[3] >= threshold:
            story_id, centroid_text, n, _sim = match
            old = json.loads(centroid_text)
            new = [(o * n + x) / (n + 1) for o, x in zip(old, vec)]
            conn.execute(
                """UPDATE stories
                   SET centroid = %s::vector,
                       article_count = article_count + 1,
                       last_updated = GREATEST(last_updated, %s)
                   WHERE story_id = %s""",
                (to_pgvector(new), published_at, story_id),
            )
            joined += 1
        else:
            story_id = conn.execute(
                """INSERT INTO stories
                       (centroid, embedding_model, first_seen, last_updated, article_count)
                   VALUES (%s::vector, %s, %s, %s, 1)
                   RETURNING story_id""",
                (literal, embedder.model_id, published_at, published_at),
            ).fetchone()[0]
            created += 1

        conn.execute(
            """UPDATE articles
               SET story_id = %s, embedding = %s::vector, embedding_model = %s
               WHERE article_id = %s""",
            (story_id, literal, embedder.model_id, article_id),
        )
        refresh_source_count(conn, story_id)

    return joined, created


def run_once() -> None:
    embedder = get_embedder()
    started = time.monotonic()
    embedded = joined_total = created_total = 0

    while True:
        with pool.connection() as conn:
            rows = conn.execute(
                """SELECT article_id, feed_id, title, description, published_at
                   FROM articles
                   WHERE story_id IS NULL
                     AND published_at > now() - make_interval(hours => %s)
                   ORDER BY published_at ASC
                   LIMIT %s""",
                (settings.cluster_window_hours, BATCH_SIZE),
            ).fetchall()
            if not rows:
                break
            joined, created = process_batch(conn, embedder, rows)

        embedded += len(rows)
        joined_total += joined
        created_total += created
        log.info("batch: %d articles (%d joined, %d new stories)", len(rows), joined, created)

    log.info(
        "cluster pass done: %d articles embedded, %d joined existing stories, "
        "%d new stories, %.1fs",
        embedded, joined_total, created_total, time.monotonic() - started,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Embedding + clustering worker")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    parser.add_argument("--interval", type=int, default=600, help="seconds between passes")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    lock_conn = psycopg.connect(settings.database_url, autocommit=True)
    if not lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
        log.error("another clustering worker is already running; exiting")
        sys.exit(1)

    pool.open(wait=True, timeout=10)
    try:
        log.info("loading embedding model (the first run downloads it)...")
        model_id = get_embedder().model_id
        log.info("using %s, threshold %.2f", model_id, settings.cluster_similarity_threshold)
        check_model_consistency(model_id)

        while True:
            started = time.monotonic()
            try:
                run_once()
            except Exception:
                log.exception("cluster pass failed")
            if args.once:
                break
            time.sleep(max(0, args.interval - (time.monotonic() - started)))
    finally:
        pool.close()
        lock_conn.close()


if __name__ == "__main__":
    main()