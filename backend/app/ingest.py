"""Ingest worker: polls every feed, dedups on url_hash, stores new articles.

Run once:   python -m app.ingest --once
Run loop:   python -m app.ingest            (every 30 minutes by default)
"""

import argparse
import hashlib
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx
from psycopg.rows import dict_row

from app.db import pool

log = logging.getLogger("ingest")

USER_AGENT = "newsbrief/0.1 (personal news briefing; RSS reader)"
FETCH_TIMEOUT_SECONDS = 15
FETCH_WORKERS = 8
TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ocid", "cmpid", "smid"}
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


def normalize_url(url: str) -> str:
    """Canonical form used for dedup: https, lowercase host, no fragment,
    no trailing slash, no tracking query params."""
    parts = urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    scheme = "https" if parts.scheme.lower() in ("http", "https") else parts.scheme.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, parts.netloc.lower(), path, urlencode(query), ""))


def url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def clean_text(value: str | None, limit: int = 2000) -> str | None:
    if not value:
        return None
    text = html.unescape(TAG_RE.sub(" ", value))
    text = SPACE_RE.sub(" ", text).strip()
    return text[:limit] or None


def entry_published(entry, now: datetime) -> datetime:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        published = datetime(*parsed[:6], tzinfo=timezone.utc)
        return min(published, now)  # some feeds publish timestamps in the future
    return now


@dataclass
class FetchResult:
    feed: dict
    status: str  # "ok" | "not_modified" | "error"
    entries: list = field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None
    error: str | None = None


def fetch_feed(feed: dict) -> FetchResult:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
    }
    if feed["etag"]:
        headers["If-None-Match"] = feed["etag"]
    if feed["last_modified"]:
        headers["If-Modified-Since"] = feed["last_modified"]

    try:
        resp = httpx.get(
            feed["url"],
            headers=headers,
            timeout=FETCH_TIMEOUT_SECONDS,
            follow_redirects=True,
        )
        if resp.status_code == 304:
            return FetchResult(feed, "not_modified")
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
        if not parsed.entries and parsed.bozo:
            raise ValueError(f"unparseable feed: {parsed.bozo_exception}")
        return FetchResult(
            feed,
            "ok",
            entries=parsed.entries,
            etag=resp.headers.get("etag"),
            last_modified=resp.headers.get("last-modified"),
        )
    except Exception as exc:  # network errors, HTTP errors, parse errors
        return FetchResult(feed, "error", error=f"{type(exc).__name__}: {exc}")


INSERT_ARTICLE = """
    INSERT INTO articles (url_hash, url, feed_id, title, description, published_at)
    VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (url_hash) DO NOTHING
"""


def store_result(conn, result: FetchResult, now: datetime) -> int:
    """Writes one feed's results in the caller's transaction. Returns new article count."""
    feed_id = result.feed["feed_id"]
    new_articles = 0

    if result.status == "ok":
        for entry in result.entries:
            link = entry.get("link")
            title = clean_text(entry.get("title"), limit=500)
            if not link or not title:
                continue
            normalized = normalize_url(link)
            cur = conn.execute(
                INSERT_ARTICLE,
                (
                    url_hash(normalized),
                    normalized,
                    feed_id,
                    title,
                    clean_text(entry.get("summary") or entry.get("description")),
                    entry_published(entry, now),
                ),
            )
            new_articles += cur.rowcount
        conn.execute(
            """UPDATE feeds
               SET etag = %s, last_modified = %s, last_fetched_at = %s,
                   consecutive_failures = 0
               WHERE feed_id = %s""",
            (result.etag, result.last_modified, now, feed_id),
        )
    elif result.status == "not_modified":
        conn.execute(
            """UPDATE feeds SET last_fetched_at = %s, consecutive_failures = 0
               WHERE feed_id = %s""",
            (now, feed_id),
        )
    else:
        conn.execute(
            """UPDATE feeds
               SET last_fetched_at = %s, consecutive_failures = consecutive_failures + 1
               WHERE feed_id = %s""",
            (now, feed_id),
        )
    return new_articles


def run_once() -> None:
    now = datetime.now(timezone.utc)

    with pool.connection() as conn:
        feeds = (
            conn.cursor(row_factory=dict_row)
            .execute(
                "SELECT feed_id, url, name, etag, last_modified FROM feeds ORDER BY feed_id"
            )
            .fetchall()
        )

    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as executor:
        results = list(executor.map(fetch_feed, feeds))

    total_new = ok = not_modified = errors = 0
    with pool.connection() as conn:
        for result in results:
            name = result.feed["name"]
            try:
                with conn.transaction():  # one feed failing never loses the others
                    new = store_result(conn, result, now)
            except Exception:
                log.exception("failed to store %s", name)
                errors += 1
                continue

            if result.status == "ok":
                ok += 1
                total_new += new
                log.info("ok            %-34s %3d new / %3d entries", name, new, len(result.entries))
            elif result.status == "not_modified":
                not_modified += 1
                log.info("not modified  %s", name)
            else:
                errors += 1
                log.warning("ERROR         %-34s %s", name, result.error)

    log.info(
        "ingest done: %d feeds, %d ok, %d not modified, %d errors, %d new articles",
        len(feeds), ok, not_modified, errors, total_new,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="RSS ingest worker")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    parser.add_argument("--interval", type=int, default=1800, help="seconds between passes")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    pool.open(wait=True, timeout=10)
    try:
        while True:
            started = time.monotonic()
            try:
                run_once()
            except Exception:
                log.exception("ingest pass failed")
            if args.once:
                break
            time.sleep(max(0, args.interval - (time.monotonic() - started)))
    finally:
        pool.close()


if __name__ == "__main__":
    main()