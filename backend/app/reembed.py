"""Reset clustering so it can be rebuilt with the configured model/threshold.

Clears all embeddings, story assignments, and stories. Articles are kept.
Then run:  python -m app.cluster --once
"""

import argparse

from app.db import pool


def main() -> None:
    parser = argparse.ArgumentParser(description="Clear embeddings and stories")
    parser.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    args = parser.parse_args()

    if not args.yes:
        answer = input("This clears all embeddings, story assignments and stories. Type 'yes': ")
        if answer.strip().lower() != "yes":
            print("aborted")
            return

    pool.open(wait=True, timeout=10)
    try:
        with pool.connection() as conn:
            cleared = conn.execute(
                "UPDATE articles SET story_id = NULL, embedding = NULL, embedding_model = NULL"
            ).rowcount
            deleted = conn.execute("DELETE FROM stories").rowcount
        print(f"reset {cleared} articles, deleted {deleted} stories")
        print("next: python -m app.cluster --once")
    finally:
        pool.close()


if __name__ == "__main__":
    main()