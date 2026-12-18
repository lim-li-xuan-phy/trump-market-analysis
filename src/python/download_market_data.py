"""
Downloads market data through API requests to Massive.com. The user's API key is required in MASSIVE_API_KEY to run 
this program. Stores the data unmodified in the `raw_market_data_1min` / `raw_market_data_1day` tables.

For STOCKS and CRYPTO, all available historical data is downloaded. Note that historical data is limited for free
tier Massive accounts.

Usage: python download_market_data.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--assets JPM X:BTCUSD ...]
"""
import argparse
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import requests
from dateutil.relativedelta import relativedelta
from dotenv import load_dotenv

import db_manager
from config import (CRYPTO, END_DATE, MASSIVE_BASE_URL, MASSIVE_HISTORY_YEARS, START_DATE, STOCKS,
                    TICKER_START_DATES, asset_name)

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
MASSIVE_API_KEY = os.environ.get("MASSIVE_API_KEY")

CHUNK_DAYS = {"1min": 30, "1day": 366}  # how many days of 1-min and 1-day data to query Massive at once
PAGE_LIMIT = 50000 # the most bars we will request Massive to return in a response. 30 days of 1-min 24/7 trading data generates 43,200 bars of data, which fits on one page.
MAX_RETRIES = 8 # number of retries on making API requests
REQUESTS_PER_MINUTE = 5  # Massive free-tier rate limit. Used to estimate the earliest completion time.


# ---------------------------------------------------------------------------
# API access
# ---------------------------------------------------------------------------
def api_get(url, params=None):
    """
    Make API request to Massive for data. Free tier Massive accounts have rate limits on API requests.
    Once the rate limit is exceeded, Massive returns error 429. So we will retry requests `MAX_RETRIES` number of times
    to keep checking if the rate limiter has reset.
    """
    params = dict(params or {})
    params["apiKey"] = MASSIVE_API_KEY
    backoff = 2 # No. of seconds to wait between retries
    for _ in range(MAX_RETRIES):
        try:
            response = requests.get(url, params=params, timeout=30)
        except requests.RequestException as e:
            print(f"  Request error: {e}. Retrying in {backoff}s...")
        else:
            if response.status_code == 200:
                return response.json()
            if response.status_code != 429 and response.status_code < 500:
                print(f"  HTTP {response.status_code} from {url}: {response.text[:200]}")
                return None
            print(f"  HTTP {response.status_code} (rate limited or server error). Retrying in {backoff}s...")
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)
    print(f"  Giving up on {url} after {MAX_RETRIES} attempts.")
    return None


def api_get_all(url, params):
    """
    Makes an API request and combines every page in the response.
    """
    results = []
    while url:
        data = api_get(url, params)
        if data is None:
            return None
        results.extend(data.get("results") or [])
        # The next_url endpoint contains the original query params. When the response has no next_url,
        # results of all the pages of the response is returned.
        url, params = data.get("next_url"), None 
    return results


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def date_chunks(start, end, days):
    """Split [start, end] (inclusive) into consecutive inclusive (chunk_start, chunk_end) ranges."""
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=days - 1), end)
        yield chunk_start, chunk_end
        chunk_start = chunk_end + timedelta(days=1)


def ms_to_utc(timestamp_ms):
    """Converts a timestamp in milliseconds to UTC."""
    return datetime.fromtimestamp(timestamp_ms / 1e3, tz=timezone.utc).replace(tzinfo=None)


def bar_from_aggs(asset, ticker, r):
    """Convert a /v2/aggs response into a row of data (tuple)."""
    return (asset, ticker, ms_to_utc(r["t"]), r["t"], r["o"], r["h"], r["l"], r["c"], r.get("v"))


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------
def fetch_aggs(ticker, frequency, start, end):
    """Fetch stock or crypto OHLCV bars within [start, end] from /v2/aggs."""
    timespan = {"1min": "minute", "1day": "day"}[frequency]
    url = f"{MASSIVE_BASE_URL}/v2/aggs/ticker/{ticker}/range/1/{timespan}/{start}/{end}"
    results = api_get_all(url, {"adjusted": "true", "sort": "asc", "limit": PAGE_LIMIT})
    return None if results is None else [bar_from_aggs(asset_name(ticker), ticker, r) for r in results]


def download_chunk(ticker, frequency, chunk_start, chunk_end, fetch):
    """Downloads and stores one chunk of data. Prints when download is completed."""
    bars = fetch(chunk_start, chunk_end)
    if bars is None:
        status, n_bars = "failed", 0
    else:
        n_bars = db_manager.insert_bars(frequency, bars)
        status = "success" if n_bars else "empty"
    db_manager.log_download(ticker, frequency, chunk_start, chunk_end, status, n_bars)
    print(f"  {ticker} {frequency} {chunk_start} to {chunk_end}: {status} ({n_bars} bars)")


def stock_or_crypto_jobs(ticker, start, end):
    """Return the list of download jobs (ticker, frequency, start, end, fetch function) of a stock or crypto ticker, to be executed."""
    ticker_start = TICKER_START_DATES.get(ticker)
    if ticker_start and ticker_start > start:
        print(f"{ticker} data only starts on {ticker_start}; downloading from there instead of {start}.")
        start = ticker_start
    if start > end:
        print(f"Skipping {ticker}: no data in the requested period.")
        return []
    return [(ticker, frequency, start, end, lambda s, e, f=frequency: fetch_aggs(ticker, f, s, e))
            for frequency in ("1day", "1min")]


# ---------------------------------------------------------------------------
# Resuming downloads
# ---------------------------------------------------------------------------
def first_missing_date(ranges, start, end):
    """
    Return the first date in [start, end] that none of the inclusive (range_start, range_end) date ranges covers,
    or None if they cover all of [start, end].
    """
    day = start
    for range_start, range_end in sorted(ranges):
        if range_start > day:
            break  # Gap before this range
        day = max(day, range_end + timedelta(days=1))
    return day if day <= end else None


def start_of_current_download(ticker, frequency, start, end):
    """
    Return the date from which `ticker`'s `frequency` bars in [start, end] still need downloading, i.e. where the
    previous download stopped: the first date not covered by a completely downloaded chunk in `raw_download_log`.
    Returns `start` for a ticker that is not in the database yet, and None if [start, end] is already complete.

    Coverage is worked out from the dates of all logged chunks rather than by matching exact chunk dates, so the
    download resumes in the right place even if chunk boundaries have moved since the last run (e.g. because the
    free-tier start date moves forward by one day every day).
    """
    return first_missing_date(db_manager.load_completed_ranges(ticker, frequency), start, end)


def pending_chunks(ticker, frequency, start, end):
    """Return the chunks of [start, end] still to download, starting from start_of_current_download()."""
    resume = start_of_current_download(ticker, frequency, start, end)
    if resume is None:
        return []
    completed = db_manager.load_completed_ranges(ticker, frequency)
    # Skip later chunks that are already complete too, e.g. when only a chunk in the middle failed last time
    return [(s, e) for s, e in date_chunks(resume, end, CHUNK_DAYS[frequency])
            if first_missing_date(completed, s, e) is not None]


def format_duration(seconds):
    """
    Converts a number of seconds into a readable time eg. "1h 8 min".
    """
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def print_plan(plan, n_complete):
    """Print what is left to download and the earliest time the download can finish."""
    print(f"\n{n_complete} ticker/frequency pairs are already complete.")
    for ticker, frequency, _, chunks, _ in plan:
        resume = chunks[0][0]
        if db_manager.load_completed_ranges(ticker, frequency):
            where = f"previous download stopped before {resume}"
        else:
            where = "not in the database yet"
        print(f"  {ticker} {frequency}: {where}; {len(chunks)} chunk(s) to download from {resume}.")
    n_chunks = sum(len(chunks) for _, _, _, chunks, _ in plan)
    seconds = n_chunks * 60 / REQUESTS_PER_MINUTE  # At least one request per chunk
    finish = datetime.now().astimezone() + timedelta(seconds=seconds)
    print(f"{n_chunks} chunks to download. At {REQUESTS_PER_MINUTE} requests a minute, the earliest completion "
          f"time is {finish:%Y-%m-%d %H:%M} local time (in about {format_duration(seconds)}).\n")


def main():
    parser = argparse.ArgumentParser(description="Download market data from Massive into the SQLite database.")
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE, help="First date (UTC), inclusive.")
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE, help="Last date (UTC), inclusive.")
    parser.add_argument("--assets", nargs="+", default=STOCKS + CRYPTO,
                        help="Tickers to download (default: all).")
    args, _ = parser.parse_known_args()

    if not MASSIVE_API_KEY:
        print("MASSIVE_API_KEY is not set in src/.env.")
        sys.exit(1)

    today = datetime.now(timezone.utc).date()
    earliest_available = today - relativedelta(years=MASSIVE_HISTORY_YEARS)
    start, end = max(args.start, earliest_available), min(args.end, today)
    if start != args.start:
        print(f"Massive only serves data from {earliest_available}; starting there instead of {args.start}.")
    print(f"Downloading market data from {start} to {end}.")

    db_manager.init_tables()
    jobs = []
    for asset in args.assets:
        jobs += stock_or_crypto_jobs(asset, start, end)

    plan = []  # (ticker, frequency, job start, pending chunks, fetch)
    for ticker, frequency, job_start, job_end, fetch in jobs:
        chunks = pending_chunks(ticker, frequency, job_start, job_end)
        if chunks:
            plan.append((ticker, frequency, job_start, chunks, fetch))
    print_plan(plan, len(jobs) - len(plan))

    for ticker, frequency, _, chunks, fetch in plan:
        print(f"Downloading {ticker} {frequency} from {chunks[0][0]}...")
        for chunk_start, chunk_end in chunks:
            download_chunk(ticker, frequency, chunk_start, chunk_end, fetch)
    print("Market data download completed.")


if __name__ == "__main__":
    main()
