"""
Stage 2: raw data storage in SQLite.

All data collected in stage 1 is written, unmodified apart from timestamp normalisation to UTC, into a single
SQLite database file, by default dec-2026/data/trump_market_analysis.db (override with DB_PATH in src/.env).
Cleaning and feature engineering happen in later stages and must write to their own tables, so the raw tables can
always be rebuilt or re-cleaned.

Tables:
    raw_posts               One row per social media post (keyed by the platform's post ID).
    raw_market_data_1min    1-minute OHLCV bars, one row per (instrument ticker, bar start time).
    raw_market_data_1day    1-day OHLCV bars, one row per (instrument ticker, bar start time).
    futures_front_month     Front-month futures contract for each product on each calendar date.
    raw_download_log        Which (ticker, frequency, date range) chunks have been downloaded, so reruns resume.

SQLite has no date/time types, so timestamps are stored as UTC ISO-8601 text ('YYYY-MM-DD HH:MM:SS[.ffffff]')
and dates as 'YYYY-MM-DD'; both sort and compare correctly as text.

Run this file directly to create the database and tables.
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone

from dotenv import load_dotenv
from sqlalchemy import create_engine

# Load environment variables relative to this file's directory
db_manager_dir = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(db_manager_dir, "..", ".env"))
DEFAULT_DB_PATH = os.path.abspath(os.path.join(db_manager_dir, "..", "..", "data", "trump_market_analysis.db"))
DB_PATH = os.environ.get("DB_PATH") or DEFAULT_DB_PATH

MARKET_DATA_TABLES = {"1min": "raw_market_data_1min", "1day": "raw_market_data_1day"}


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------
def get_connection():
    """
    Open a connection to the SQLite database, creating the file and its folder if needed.
    Must close the connection after calling this function.
    """
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA journal_mode = WAL")  # Lets readers (e.g. notebooks) query while a download is writing
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_engine():
    """
    SQLAlchemy engine for the database, e.g. for pandas.read_sql in notebooks.
    """
    return create_engine(f"sqlite:///{DB_PATH}")


@contextmanager
def cursor():
    """Yield a cursor; commit on success, roll back on error, and always close the connection."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Value conversion
# ---------------------------------------------------------------------------
def to_db(value):
    """Convert datetimes/dates to the ISO text stored in the database; leave other values unchanged."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return value


def _utcnow():
    return to_db(datetime.now(timezone.utc))


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
def init_tables():
    """
    Create the database file (if needed) and all raw data tables.
    """
    with cursor() as cur:
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS raw_posts (
                post_id TEXT PRIMARY KEY,
                timestamp_utc TEXT NOT NULL,        -- post creation time, UTC
                original_timestamp TEXT,            -- creation time exactly as given by the source
                content TEXT,                       -- post text as given by the source (may be empty for media-only posts)
                url TEXT,
                media TEXT,                         -- JSON list of attached media
                replies_count INTEGER,
                reblogs_count INTEGER,
                favourites_count INTEGER,
                source TEXT,
                scraped_at TEXT NOT NULL            -- when this row was last fetched, UTC (engagement counts change over time)
            );
            CREATE INDEX IF NOT EXISTS raw_posts_timestamp_idx ON raw_posts (timestamp_utc);

            CREATE TABLE IF NOT EXISTS futures_front_month (
                product TEXT NOT NULL,
                date TEXT NOT NULL,
                ticker TEXT,                        -- NULL if no active contract was found
                last_trade_date TEXT,
                PRIMARY KEY (product, date)
            );

            CREATE TABLE IF NOT EXISTS raw_download_log (
                ticker TEXT NOT NULL,
                frequency TEXT NOT NULL,            -- '1min' or '1day'
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                status TEXT NOT NULL,               -- 'success', 'empty' or 'failed'
                n_bars INTEGER,
                downloaded_at TEXT NOT NULL,        -- UTC
                PRIMARY KEY (ticker, frequency, start_date, end_date)
            );
        """)
        for table in MARKET_DATA_TABLES.values():
            cur.executescript(f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    asset TEXT NOT NULL,            -- e.g. JPM, X_BTCUSD, ES (futures product)
                    ticker TEXT NOT NULL,           -- instrument actually traded, e.g. JPM, X:BTCUSD, ESZ6
                    timestamp_utc TEXT NOT NULL,    -- bar start time, UTC
                    timestamp_ms INTEGER NOT NULL,  -- bar start time, Unix epoch milliseconds
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    volume REAL,
                    PRIMARY KEY (ticker, timestamp_utc)
                ) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS {table}_asset_time_idx ON {table} (asset, timestamp_utc);
            """)
    print(f"Database tables initialized successfully in {DB_PATH}.")


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------
def insert_posts(posts):
    """
    Upsert posts (dicts with the raw_posts columns, except scraped_at). Existing posts get their engagement
    counts refreshed. Returns the number of posts that were not in the database before.
    """
    if not posts:
        return 0
    scraped_at = _utcnow()
    rows = [
        (p["post_id"], to_db(p["timestamp_utc"]), p["original_timestamp"], p["content"], p["url"],
         json.dumps(p["media"]), p["replies_count"], p["reblogs_count"], p["favourites_count"], p["source"],
         scraped_at)
        for p in posts
    ]
    with cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM raw_posts")
        n_before = cur.fetchone()[0]
        cur.executemany("""
            INSERT INTO raw_posts (post_id, timestamp_utc, original_timestamp, content, url, media,
                                   replies_count, reblogs_count, favourites_count, source, scraped_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (post_id) DO UPDATE SET
                replies_count = excluded.replies_count,
                reblogs_count = excluded.reblogs_count,
                favourites_count = excluded.favourites_count,
                scraped_at = excluded.scraped_at
        """, rows)
        cur.execute("SELECT COUNT(*) FROM raw_posts")
        return cur.fetchone()[0] - n_before


def insert_bars(frequency, bars):
    """
    Upsert OHLCV bars into the raw market data table for `frequency` ('1min' or '1day').
    Each bar is a tuple (asset, ticker, timestamp_utc, timestamp_ms, open, high, low, close, volume).
    """
    if not bars:
        return 0
    table = MARKET_DATA_TABLES[frequency]
    with cursor() as cur:
        cur.executemany(f"""
            INSERT INTO {table} (asset, ticker, timestamp_utc, timestamp_ms, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (ticker, timestamp_utc) DO UPDATE SET
                open = excluded.open, high = excluded.high, low = excluded.low,
                close = excluded.close, volume = excluded.volume
        """, [tuple(to_db(v) for v in bar) for bar in bars])
    return len(bars)


def load_front_months(product):
    """Return {date: (ticker, last_trade_date)} of cached front-month contracts for a futures product."""
    with cursor() as cur:
        cur.execute("SELECT date, ticker, last_trade_date FROM futures_front_month WHERE product = ?", (product,))
        return {
            date.fromisoformat(d): (ticker, date.fromisoformat(last) if last else None)
            for d, ticker, last in cur.fetchall()
        }


def save_front_months(product, front_months):
    """Upsert {date: (ticker, last_trade_date)} front-month contracts for a futures product."""
    if not front_months:
        return
    rows = [(product, to_db(d), ticker, to_db(last)) for d, (ticker, last) in front_months.items()]
    with cursor() as cur:
        cur.executemany("""
            INSERT INTO futures_front_month (product, date, ticker, last_trade_date)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (product, date) DO UPDATE SET
                ticker = excluded.ticker, last_trade_date = excluded.last_trade_date
        """, rows)


def is_chunk_downloaded(ticker, frequency, start_date, end_date):
    """
    True if this chunk was downloaded successfully (or confirmed empty) after its last day had finished,
    i.e. the stored data cannot be missing bars that only appeared later.
    """
    with cursor() as cur:
        cur.execute("""
            SELECT 1 FROM raw_download_log
            WHERE ticker = ? AND frequency = ? AND start_date = ? AND end_date = ?
              AND status IN ('success', 'empty') AND date(downloaded_at) > end_date
        """, (ticker, frequency, to_db(start_date), to_db(end_date)))
        return cur.fetchone() is not None


def load_completed_ranges(ticker, frequency):
    """
    Return the inclusive (start_date, end_date) ranges of every chunk of `ticker` at `frequency` that was downloaded
    completely (see is_chunk_downloaded), sorted by start date. Chunks from different runs may overlap.
    """
    with cursor() as cur:
        cur.execute("""
            SELECT start_date, end_date FROM raw_download_log
            WHERE ticker = ? AND frequency = ?
              AND status IN ('success', 'empty') AND date(downloaded_at) > end_date
            ORDER BY start_date
        """, (ticker, frequency))
        return [(date.fromisoformat(s), date.fromisoformat(e)) for s, e in cur.fetchall()]


def log_download(ticker, frequency, start_date, end_date, status, n_bars):
    """Record the outcome of downloading one chunk of market data."""
    with cursor() as cur:
        cur.execute("""
            INSERT INTO raw_download_log (ticker, frequency, start_date, end_date, status, n_bars, downloaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (ticker, frequency, start_date, end_date) DO UPDATE SET
                status = excluded.status, n_bars = excluded.n_bars, downloaded_at = excluded.downloaded_at
        """, (ticker, frequency, to_db(start_date), to_db(end_date), status, n_bars, _utcnow()))


if __name__ == "__main__":
    init_tables()
