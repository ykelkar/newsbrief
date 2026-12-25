"""Print cluster quality stats so you can tune CLUSTER_SIMILARITY_THRESHOLD.

    python -m app.inspect_clusters                 # biggest multi-source stories
    python -m app.inspect_clusters --near-miss     # also: story pairs just under the threshold
"""

import argparse

from app.config import settings
from app.db import pool


def story_titles(conn, story_id: int, limit: int) -> list[tuple[str, str]]:
    return conn.execute(
        """SELECT a.title, f.name
           FROM articles a JOIN feeds f USING (feed_id)
           WHERE a.story_id = %s
           ORDER BY a.published_at
           LIMIT %s""",
        (story_id, limit),
    ).fetchall()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=12, help="how many stories to show")
    parser.add_argument("--titles", type=int, default=5, help="titles shown per story")
    parser.add_argument("--near-miss", action="store_true", help="show pairs just under the threshold")
    args = parser.parse_args()

    pool.open(wait=True, timeout=10)
    try:
        with pool.connection() as conn:
            clustered, unclustered = conn.execute(
                """SELECT count(*) FILTER (WHERE story_id IS NOT NULL),
                          count(*) FILTER (WHERE story_id IS NULL)
                   FROM articles"""
            ).fetchone()
            stories, singletons, multi_source, biggest = conn.execute(
                """SELECT count(*),
                          count(*) FILTER (WHERE article_count = 1),
                          count(*) FILTER (WHERE source_count >= 2),
                          coalesce(max(article_count), 0)
                   FROM stories"""
            ).fetchone()

            print(f"threshold {settings.cluster_similarity_threshold:.2f}, window {settings.cluster_window_hours}h")
            print(f"articles: {clustered} clustered, {unclustered} unclustered (older than window or not yet processed)")
            print(f"stories: {stories} total, {singletons} single-article, "
                  f"{multi_source} with 2+ independent sources, largest has {biggest} articles")

            print(f"\n=== top {args.top} stories by independent sources ===")
            top = conn.execute(
                """SELECT story_id, source_count, article_count
                   FROM stories
                   ORDER BY source_count DESC, article_count DESC
                   LIMIT %s""",
                (args.top,),
            ).fetchall()
            for story_id, source_count, article_count in top:
                print(f"\nstory {story_id}: {article_count} articles, {source_count} independent sources")
                for title, feed in story_titles(conn, story_id, args.titles):
                    print(f"  - [{feed}] {title}")

            if args.near_miss:
                hi = settings.cluster_similarity_threshold
                lo = hi - 0.08
                print(f"\n=== story pairs with similarity in [{lo:.2f}, {hi:.2f}) (possible splits) ===")
                pairs = conn.execute(
                    """SELECT a.story_id, b.story_id, 1 - (a.centroid <=> b.centroid) AS sim
                       FROM stories a
                       JOIN stories b
                         ON a.story_id < b.story_id
                        AND a.embedding_model = b.embedding_model
                       WHERE a.last_updated > now() - make_interval(hours => %(h)s)
                         AND b.last_updated > now() - make_interval(hours => %(h)s)
                         AND 1 - (a.centroid <=> b.centroid) >= %(lo)s
                         AND 1 - (a.centroid <=> b.centroid) <  %(hi)s
                       ORDER BY sim DESC
                       LIMIT 12""",
                    {"h": settings.cluster_window_hours, "lo": lo, "hi": hi},
                ).fetchall()
                for a_id, b_id, sim in pairs:
                    a_title = story_titles(conn, a_id, 1)[0][0]
                    b_title = story_titles(conn, b_id, 1)[0][0]
                    print(f"\nsim {sim:.3f}")
                    print(f"  A ({a_id}): {a_title}")
                    print(f"  B ({b_id}): {b_title}")
                if not pairs:
                    print("(none)")
    finally:
        pool.close()


if __name__ == "__main__":
    main()