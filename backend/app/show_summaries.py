"""Print the latest summary per story for review.

    python -m app.show_summaries [--limit 10]
"""

import argparse

from app.db import pool

SQL = """
    SELECT story_id, version, headline, facts, disputed,
           input_source_count, input_article_count, model
    FROM (
        SELECT DISTINCT ON (story_id) *
        FROM story_summaries
        ORDER BY story_id, version DESC
    ) latest
    ORDER BY input_source_count DESC, input_article_count DESC
    LIMIT %s
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    pool.open(wait=True, timeout=10)
    try:
        with pool.connection() as conn:
            rows = conn.execute(SQL, (args.limit,)).fetchall()
    finally:
        pool.close()

    if not rows:
        print("no summaries yet")
    for story_id, version, headline, facts, disputed, sources, articles, model in rows:
        print(f"\nstory {story_id} v{version} | {sources} sources, {articles} articles | {model}")
        print(f"  {headline}")
        print("  Established:")
        for item in facts:
            print(f"    - {item}")
        print("  Disputed:")
        for item in disputed or ["(none)"]:
            print(f"    - {item}")


if __name__ == "__main__":
    main()