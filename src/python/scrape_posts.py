"""
Stage 1 (posts): download Trump's Truth Social posts from the CNN archive.
Stage 2: store them unmodified in the `raw_posts` table.

Every post in the study period is kept, including media-only posts with empty text; filtering is left to the
data-cleaning stage. Rerunning is safe: new posts are added and engagement counts of existing posts refreshed.

Usage: python scrape_posts.py [--start YYYY-MM-DD] [--end YYYY-MM-DD]
"""
import argparse
import sys
from datetime import date, timezone

import dateutil.parser
import requests

import db_manager
from config import END_DATE, POSTS_ARCHIVE_URL, POSTS_SOURCE, START_DATE


def fetch_archive(url=POSTS_ARCHIVE_URL):
    """Download the full post archive (a JSON list of posts, newest first)."""
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=120)
    response.raise_for_status()
    return response.json()


def parse_post(post):
    """
    Convert one archive entry into a raw_posts record, or return None if it has no ID or no valid timestamp.
    """
    post_id = post.get("id")
    created_at = post.get("created_at")
    if not post_id or not created_at:
        return None
    try:
        dt = dateutil.parser.isoparse(created_at)
    except (ValueError, OverflowError):
        print(f"Warning: could not parse timestamp {created_at!r} of post {post_id}.")
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # Archive timestamps are UTC ('Z')

    return {
        "post_id": str(post_id),
        "timestamp_utc": dt.astimezone(timezone.utc).replace(tzinfo=None),
        "original_timestamp": created_at,
        "content": post.get("content") or "",
        "url": post.get("url"),
        "media": post.get("media") or [],
        "replies_count": post.get("replies_count"),
        "reblogs_count": post.get("reblogs_count"),
        "favourites_count": post.get("favourites_count"),
        "source": POSTS_SOURCE,
    }


def collect_posts(archive, start_date=START_DATE, end_date=END_DATE):
    """Parse the archive and keep posts whose UTC date is within [start_date, end_date], oldest first."""
    posts = []
    for entry in archive:
        post = parse_post(entry)
        if post is not None and start_date <= post["timestamp_utc"].date() <= end_date:
            posts.append(post)
    posts.sort(key=lambda p: (p["timestamp_utc"], p["post_id"]))
    return posts


def main():
    parser = argparse.ArgumentParser(description="Scrape Trump's Truth Social posts into the SQLite database.")
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE, help="First post date (UTC), inclusive.")
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE, help="Last post date (UTC), inclusive.")
    args, _ = parser.parse_known_args()

    print(f"Fetching posts from {POSTS_ARCHIVE_URL}...")
    try:
        archive = fetch_archive()
    except (requests.RequestException, ValueError) as e:
        print(f"Error fetching post archive: {e}")
        sys.exit(1)
    print(f"Archive contains {len(archive)} posts.")

    posts = collect_posts(archive, args.start, args.end)
    print(f"{len(posts)} posts fall between {args.start} and {args.end}.")

    db_manager.init_tables()
    n_new = db_manager.insert_posts(posts)
    print(f"Scraping completed! Added {n_new} new posts and refreshed {len(posts) - n_new} existing posts.")


if __name__ == "__main__":
    main()
