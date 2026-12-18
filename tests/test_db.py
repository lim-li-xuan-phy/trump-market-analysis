from datetime import date, datetime

import pytest

import db_manager


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """Point db_manager at a fresh SQLite file so tests never touch the real database in data/."""
    monkeypatch.setattr(db_manager, "DB_PATH", str(tmp_path / "data" / "test.db"))
    db_manager.init_tables()
    return db_manager


def test_default_db_path_is_in_data_folder():
    assert db_manager.DEFAULT_DB_PATH.replace("\\", "/").endswith("dec-2026/data/trump_market_analysis.db")


def test_db_init_tables(temp_db):
    """
    Test whether all expected tables exist in the database.
    """
    with temp_db.cursor() as cur:
        cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = {name for (name,) in cur.fetchall()}
    expected_tables = {'raw_posts', 'raw_market_data_1min', 'raw_market_data_1day', 'futures_front_month',
                       'raw_download_log'}
    assert expected_tables <= tables


def make_post(post_id, likes):
    return {"post_id": post_id, "timestamp_utc": datetime(2025, 6, 1, 12, 0, 0, 123000),
            "original_timestamp": "2025-06-01T12:00:00.123Z", "content": "Hello", "url": None, "media": [],
            "replies_count": 0, "reblogs_count": 0, "favourites_count": likes, "source": "Truth Social"}


def test_insert_posts_counts_new_and_refreshes_existing(temp_db):
    assert temp_db.insert_posts([make_post("1", 5), make_post("2", 5)]) == 2
    assert temp_db.insert_posts([make_post("1", 9)]) == 0
    with temp_db.cursor() as cur:
        cur.execute("SELECT timestamp_utc, favourites_count FROM raw_posts WHERE post_id = '1'")
        assert cur.fetchone() == ("2025-06-01 12:00:00.123000", 9)


def test_insert_bars_upserts(temp_db):
    bar = ("ES", "ESZ6", datetime(2026, 11, 2, 6, 0), 1793599200000, 1.0, 2.0, 0.5, 1.5, 10.0)
    temp_db.insert_bars("1min", [bar])
    temp_db.insert_bars("1min", [bar[:-2] + (1.75, 20.0)])
    with temp_db.cursor() as cur:
        cur.execute("SELECT timestamp_utc, close, volume FROM raw_market_data_1min")
        assert cur.fetchall() == [("2026-11-02 06:00:00", 1.75, 20.0)]


def test_front_months_round_trip(temp_db):
    front_months = {date(2025, 12, 19): ("ESZ5", date(2025, 12, 19)), date(2025, 12, 20): (None, None)}
    temp_db.save_front_months("ES", front_months)
    assert temp_db.load_front_months("ES") == front_months


def test_download_log(temp_db):
    start, end = date(2025, 1, 1), date(2025, 1, 30)
    assert not temp_db.is_chunk_downloaded("I:NDX", "1min", start, end)
    temp_db.log_download("I:NDX", "1min", start, end, "success", 100)
    assert temp_db.is_chunk_downloaded("I:NDX", "1min", start, end)  # Logged after the chunk's last day
    temp_db.log_download("I:NDX", "1min", start, end, "failed", 0)
    assert not temp_db.is_chunk_downloaded("I:NDX", "1min", start, end)
