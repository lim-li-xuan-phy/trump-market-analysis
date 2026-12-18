from datetime import date, datetime

from download_market_data import bar_from_futures_aggs, date_chunks, first_missing_date
from scrape_posts import collect_posts, parse_post


def make_post(post_id, created_at, content="Hello"):
    return {"id": post_id, "created_at": created_at, "content": content, "url": "https://truthsocial.com/x",
            "media": [], "replies_count": 1, "reblogs_count": 2, "favourites_count": 3}


def test_parse_post_converts_to_naive_utc():
    post = parse_post(make_post("1", "2026-12-09T23:58:10.759Z"))
    assert post["post_id"] == "1"
    assert post["timestamp_utc"] == datetime(2026, 12, 9, 23, 58, 10, 759000)
    assert post["original_timestamp"] == "2026-12-09T23:58:10.759Z"


def test_parse_post_rejects_missing_or_bad_timestamp():
    assert parse_post(make_post("1", None)) is None
    assert parse_post(make_post("1", "not a date")) is None
    assert parse_post(make_post(None, "2026-12-09T23:58:10Z")) is None


def test_collect_posts_keeps_empty_and_same_second_posts_and_filters_dates():
    archive = [
        make_post("3", "2026-12-10T12:00:00Z", content=""),   # media-only post is kept
        make_post("2", "2025-06-01T12:00:00Z"),
        make_post("1", "2025-06-01T12:00:00Z"),               # same second as post 2: both kept
        make_post("0", "2024-11-30T23:59:59Z"),               # before start date
    ]
    posts = collect_posts(archive, date(2024, 12, 1), date(2026, 12, 10))
    assert [p["post_id"] for p in posts] == ["1", "2", "3"]


def test_date_chunks_cover_range_without_gaps():
    chunks = list(date_chunks(date(2025, 1, 1), date(2025, 3, 5), 30))
    assert chunks[0] == (date(2025, 1, 1), date(2025, 1, 30))
    assert chunks[-1][1] == date(2025, 3, 5)
    for (_, prev_end), (next_start, _) in zip(chunks, chunks[1:]):
        assert (next_start - prev_end).days == 1


def test_bar_from_futures_aggs_converts_ns_timestamp():
    bar = bar_from_futures_aggs("ES", "ESZ6", {"window_start": 1793599200000000000, "open": 1, "high": 2,
                                               "low": 0.5, "close": 1.5, "volume": 10})
    assert bar == ("ES", "ESZ6", datetime(2026, 11, 2, 6, 0), 1793599200000, 1, 2, 0.5, 1.5, 10)


def test_first_missing_date_with_overlapping_ranges_from_different_runs():
    # Chunks from two runs whose boundaries are one day apart
    ranges = [(date(2025, 1, 2), date(2025, 1, 31)), (date(2025, 1, 1), date(2025, 1, 30)),
              (date(2025, 2, 1), date(2025, 3, 2))]
    assert first_missing_date(ranges, date(2025, 1, 1), date(2025, 3, 31)) == date(2025, 3, 3)
    assert first_missing_date(ranges, date(2025, 1, 3), date(2025, 2, 20)) is None


def test_first_missing_date_finds_gaps_and_new_tickers():
    ranges = [(date(2025, 1, 1), date(2025, 1, 30)), (date(2025, 3, 1), date(2025, 3, 30))]
    assert first_missing_date(ranges, date(2025, 1, 1), date(2025, 3, 30)) == date(2025, 1, 31)
    assert first_missing_date(ranges, date(2024, 12, 1), date(2025, 1, 30)) == date(2024, 12, 1)
    assert first_missing_date([], date(2025, 1, 1), date(2025, 1, 30)) == date(2025, 1, 1)
