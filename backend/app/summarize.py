"""Summarization worker: one versioned LLM summary per story.

Run once:   python -m app.summarize --once [--limit 5]
Run loop:   python -m app.summarize          (every 15 minutes by default)

Debugging:
    --force          ignore the material-change rule and write a new version
    --story ID       only this story
    --print-prompt   print exactly what the model is shown

A story is summarized when it has enough independent sources and either has
no summary yet or has changed materially since its latest version.
"""

import argparse
import json
import logging
import re
import sys
import time

from psycopg.types.json import Jsonb

from app.config import settings
from app.db import pool
from app.llm import get_llm

log = logging.getLogger("summarize")

MAX_ESTABLISHED = 5
MAX_DISPUTED = 3

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "established": {"type": "array", "items": {"type": "string"}},
        "disputed": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["headline", "established", "disputed"],
}

SYSTEM_PROMPT = (
    "You write neutral entries for a daily news briefing. You are given headlines and "
    "snippets from several outlets covering the same story; each snippet comes from a "
    "different, independent source. Use ONLY information in the snippets; never add "
    "outside knowledge or guess. Use neutral wording: never repeat an outlet's loaded "
    "labels or characterizations in your own voice. Respond with JSON only."
)

RULES = """Return JSON with these fields.

"headline": neutral, under 90 characters. If parties disagree about what happened, do not take a side.

"established": 2-5 short sentences covering the verifiable record only: events, official acts, dates, places, and confirmed numbers. Include a statement only if ALL are true:
  1. At least two of the outlets above report it, in their own voice or as a plain record of events.
  2. Nothing in the snippets contradicts it.
  3. It is a verifiable fact, not an interpretation.
Never put these in established, even when several outlets agree:
  - motives ("the move is meant to ...") and blame
  - effects, predictions, and warnings about consequences ("X could lead to Y", "X warned that ...")
  - loaded labels and characterizations
  - reactions, opinions, and background color
  - mutual accusations: when each side blames the other, that belongs ONLY in disputed
  - any number that outlets give differently: leave it out of established, state the event without the number, and give the range in disputed
An official act is a fact: "A court ordered X" is established. What the actor said about it is also established, worded with attribution ("The court said ..."). A named party's own position may appear if it is central to the story, worded as that party's statement.

"disputed": 0-3 short items. An empty list is correct when nothing is contested. Include an item ONLY if one of these is true:
  (a) Two parties contradict each other, including mutual accusations. Write them as one item, for example "Russia and Ukraine each accuse the other of violating the truce."
  (b) Outlets report different facts or numbers. State the actual differing figures or facts, for example "Reports vary: 19 to 27 killed."
  (c) A party's claim about its own conduct is questioned or denied by someone else.
  (d) Outlets say something is unconfirmed or unanswered. Say what is unanswered, for example "It is unclear who ordered the slowdown."
Every item must be specific: name each side, the figures, or what is unanswered. NEVER write a vague item such as "Reports vary on the extent of ..." If you cannot state the specific difference, leave the item out.
Name the party making the claim (a company, a government, a court), not the outlet, unless the outlets themselves disagree.
These are NOT disputed: a statement that is merely attributed to someone, reactions, opinions, plain events, background, or situations that changed over time (a plan announced and later reversed). For a change over time, state the latest confirmed position in established.

Illustration only (invented, unrelated to this story):
  established: "A court ordered the retailer Brightway to recall a kettle model." / "The court said the kettle breached safety rules."
  disputed: "Brightway says the ruling rests on a flawed test, while the regulator says its testing was sound." / "Reports vary: 12 to 15 injuries." / "Brightway and the regulator each blame the other for the delay."
  left out entirely: "The recall is a blow to the retailer's reputation." (interpretation) / "Shoppers cheered the decision." (reaction) / "Analysts warned the recall could cost millions." (prediction) / "Brightway injuries: 12" (a number outlets disagree on, so it appears only in disputed)
Illustration of a plain event (invented):
  established: "A bridge in Harlow closed on Monday after a crack was found." / "Engineers said repairs would take weeks."
  disputed: (empty)

Use only information in the snippets. If they are thin, write fewer items rather than inventing detail."""

# "Reports vary on the extent of ..." with no figures or specifics is filler.
VAGUE_DISPUTE = re.compile(r"^(reports|outlets|sources|accounts)\s+(vary|differ|disagree|conflict)", re.I)

CANDIDATES_SQL = """
    SELECT s.story_id, s.source_count, s.article_count, coalesce(ls.version, 0)
    FROM stories s
    LEFT JOIN LATERAL (
        SELECT version, created_at, input_source_count, input_article_count
        FROM story_summaries
        WHERE story_id = s.story_id
        ORDER BY version DESC
        LIMIT 1
    ) ls ON true
    WHERE s.source_count >= %(min_sources)s
      AND s.last_updated > now() - make_interval(hours => %(window)s)
      AND (%(story_id)s::bigint IS NULL OR s.story_id = %(story_id)s::bigint)
      AND (
            %(force)s
            OR ls.version IS NULL
            OR (
                ls.created_at < now() - make_interval(hours => %(gap)s)
                AND (
                    s.source_count - ls.input_source_count >= %(new_sources)s
                    OR (s.article_count - ls.input_article_count >= 3
                        AND s.article_count >= ls.input_article_count * 1.5)
                )
            )
          )
    ORDER BY s.source_count DESC, s.article_count DESC
    LIMIT %(limit)s
"""

ARTICLES_SQL = """
    SELECT DISTINCT ON (f.ownership_group) f.name, a.title, a.description, a.published_at
    FROM articles a JOIN feeds f USING (feed_id)
    WHERE a.story_id = %s
    ORDER BY f.ownership_group, a.published_at DESC
"""


def load_articles(conn, story_id: int) -> list[tuple]:
    rows = conn.execute(ARTICLES_SQL, (story_id,)).fetchall()
    rows.sort(key=lambda r: r[3], reverse=True)  # newest first
    rows = rows[: settings.summary_max_articles]
    rows.reverse()  # present oldest to newest
    return rows


def build_prompt(articles: list[tuple]) -> str:
    lines = []
    for name, title, description, _published in articles:
        snippet = (description or "")[:400]
        lines.append(f"[{name}] {title}" + (f"\n    {snippet}" if snippet else ""))
    return (
        "Coverage of one story from different independent outlets, oldest to newest:\n\n"
        + "\n".join(lines)
        + "\n\n"
        + RULES
    )


def is_vague_dispute(item: str) -> bool:
    """Heuristic: 'Reports vary ...' with no figures and no colon-introduced specifics."""
    return bool(VAGUE_DISPUTE.match(item)) and not re.search(r"\d", item) and ":" not in item


def clean(raw: dict) -> dict:
    headline = str(raw["headline"]).strip()[:200]
    established = [s.strip() for s in raw["established"] if isinstance(s, str) and s.strip()]
    disputed = [
        s.strip()
        for s in raw["disputed"]
        if isinstance(s, str) and s.strip() and not is_vague_dispute(s.strip())
    ]
    if not headline or not established:
        raise ValueError("summary missing headline or established facts")
    return {
        "headline": headline,
        "established": established[:MAX_ESTABLISHED],
        "disputed": disputed[:MAX_DISPUTED],
    }


def summarize_story(llm, prompt: str) -> dict:
    last_error: Exception | None = None
    for _attempt in range(2):
        try:
            return clean(llm.generate_json(SYSTEM_PROMPT, prompt, SCHEMA))
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            last_error = exc
    raise ValueError(f"model returned unusable output twice: {last_error}")


def run_once(limit: int, force: bool, story_id: int | None, print_prompt: bool) -> None:
    llm = get_llm()
    with pool.connection() as conn:
        candidates = conn.execute(
            CANDIDATES_SQL,
            {
                "min_sources": settings.summary_min_sources,
                "window": settings.cluster_window_hours,
                "gap": settings.summary_min_hours_between_versions,
                "new_sources": settings.summary_resummarize_new_sources,
                "limit": limit,
                "force": force,
                "story_id": story_id,
            },
        ).fetchall()
    log.info("%d stories need a summary", len(candidates))

    done = failed = 0
    for sid, source_count, article_count, last_version in candidates:
        with pool.connection() as conn:
            articles = load_articles(conn, sid)
        prompt = build_prompt(articles)
        if print_prompt:
            print(f"\n----- model input for story {sid} -----\n{prompt}\n----- end input -----\n")

        started = time.monotonic()
        try:
            summary = summarize_story(llm, prompt)
        except Exception as exc:
            failed += 1
            log.warning("story %d failed: %s", sid, exc)
            continue

        version = last_version + 1
        with pool.connection() as conn:
            conn.execute(
                """INSERT INTO story_summaries
                       (story_id, version, headline, facts, disputed, model,
                        input_article_count, input_source_count)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    sid, version, summary["headline"],
                    Jsonb(summary["established"]), Jsonb(summary["disputed"]),
                    llm.model_id, article_count, source_count,
                ),
            )
        done += 1
        log.info(
            "story %d v%d (%d sources, %d articles) %.1fs: %s",
            sid, version, source_count, article_count,
            time.monotonic() - started, summary["headline"],
        )

    log.info("summarize pass done: %d written, %d failed", done, failed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Story summarization worker")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    parser.add_argument("--limit", type=int, default=50, help="max stories per pass")
    parser.add_argument("--interval", type=int, default=900, help="seconds between passes")
    parser.add_argument("--force", action="store_true", help="write a new version even without a material change")
    parser.add_argument("--story", type=int, default=None, help="only summarize this story id")
    parser.add_argument("--print-prompt", action="store_true", help="print the model input for each story")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        get_llm().check_ready()
    except RuntimeError as exc:
        log.error("%s", exc)
        sys.exit(1)

    pool.open(wait=True, timeout=10)
    try:
        while True:
            started = time.monotonic()
            try:
                run_once(args.limit, args.force, args.story, args.print_prompt)
            except Exception:
                log.exception("summarize pass failed")
            if args.once:
                break
            time.sleep(max(0, args.interval - (time.monotonic() - started)))
    finally:
        pool.close()


if __name__ == "__main__":
    main()