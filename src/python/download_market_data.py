"""
Stage 1 (market data): download OHLCV bars from the Massive API. Requires MASSIVE_API_KEY in src/.env.
Stage 2: store them unmodified in the `raw_market_data_1min` / `raw_market_data_1day` tables.

Data is downloaded for every day in the study period, not just post days, so that pre-post baselines, moving
averages and other market features can be computed in later stages. Market data does not depend on the posts,
so this script can run before or after scrape_posts.py.

- Stocks and crypto: 1-min and 1-day bars over the whole period (or from the ticker's start date in
  TICKER_START_DATES, e.g. SPCX only from SpaceX's listing on 12 Jun 2026).
- Futures: for each product, the front-month contract on every calendar day is resolved and saved in
  `futures_front_month`; then 1-min and 1-day bars are downloaded for each contract over the days it was front
  month (plus ROLL_OVERLAP_DAYS before, so later stages can splice contracts at roll dates).

Downloads are split into chunks recorded in `raw_download_log`. Before downloading, start_of_current_download()
works out from that log where the previous download of each ticker stopped (or that a ticker has not been
downloaded yet), and the script continues from there. It then prints how many chunks are left and the earliest
time the download can finish. Note that free-tier Massive accounts only serve the last MASSIVE_HISTORY_YEARS years
and are rate limited to REQUESTS_PER_MINUTE requests a minute.

Usage: python download_market_data.py [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--assets JPM X:BTCUSD ES ...]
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
from config import (CRYPTO, END_DATE, FUTURES_PRODUCTS, MASSIVE_BASE_URL, MASSIVE_HISTORY_YEARS, START_DATE,
                    STOCKS, TICKER_START_DATES, asset_name)

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))
MASSIVE_API_KEY = os.environ.get("MASSIVE_API_KEY")

CHUNK_DAYS = {"1min": 30, "1day": 366}  # how many days of 1-min and 1-day data to query Massive at once
PAGE_LIMIT = 50000 # the most bars we will request Massive to return in a response. 30 days of 1-min 24/7 trading data generates 43,200 bars of data, which fits on one page.
ROLL_OVERLAP_DAYS = 5 # days of data kept before a contract becomes front month. The data collected of consecutive contracts will overlap by this number of days.
FRONT_MONTH_LOOKBACK_DAYS = 5  # how far back to look for an active contract when none is listed on a date
MAX_RETRIES = 8
REQUESTS_PER_MINUTE = 5  # Massive free-tier rate limit, used to estimate the earliest completion time


# ---------------------------------------------------------------------------
# API access
# ---------------------------------------------------------------------------
def api_get(url, params=None):
    """
    GET a Massive endpoint and return the decoded JSON, or None on failure. Rate-limit (429) responses,
    server errors and network errors are retried with exponential backoff.
    """
    params = dict(params or {})
    params["apiKey"] = MASSIVE_API_KEY
    backoff = 2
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
    """Return all results of a paginated endpoint by following `next_url`, or None if any page fails."""
    results = []
    while url:
        data = api_get(url, params)
        if data is None:
            return None
        results.extend(data.get("results") or [])
        url, params = data.get("next_url"), None  # next_url already carries the query (except the API key)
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


def daterange(start, end):
    for i in range((end - start).days + 1):
        yield start + timedelta(days=i)


def ms_to_utc(timestamp_ms):
    return datetime.fromtimestamp(timestamp_ms / 1e3, tz=timezone.utc).replace(tzinfo=None)


def bar_from_aggs(asset, ticker, r):
    """Convert a /v2/aggs result (stock, crypto) into a raw bar tuple."""
    return (asset, ticker, ms_to_utc(r["t"]), r["t"], r["o"], r["h"], r["l"], r["c"], r.get("v"))


def bar_from_futures_aggs(asset, ticker, r):
    """Convert a /futures/v1/aggs result (timestamps in ns) into a raw bar tuple."""
    timestamp_ms = r["window_start"] // 1_000_000
    return (asset, ticker, ms_to_utc(timestamp_ms), timestamp_ms, r["open"], r["high"], r["low"], r["close"],
            r.get("volume"))


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------
def fetch_aggs(ticker, frequency, start, end):
    """Fetch stock/crypto bars for [start, end] from /v2/aggs."""
    timespan = {"1min": "minute", "1day": "day"}[frequency]
    url = f"{MASSIVE_BASE_URL}/v2/aggs/ticker/{ticker}/range/1/{timespan}/{start}/{end}"
    results = api_get_all(url, {"adjusted": "true", "sort": "asc", "limit": PAGE_LIMIT})
    return None if results is None else [bar_from_aggs(asset_name(ticker), ticker, r) for r in results]


def fetch_futures_aggs(product, ticker, frequency, start, end):
    """Fetch futures contract bars whose window starts within [start, end] from /futures/v1/aggs."""
    resolution = {"1min": "1min", "1day": "1session"}[frequency]
    params = {
        "resolution": resolution,
        "window_start.gte": start.isoformat(),
        "window_start.lt": (end + timedelta(days=1)).isoformat(),
        "limit": PAGE_LIMIT,
    }
    results = api_get_all(f"{MASSIVE_BASE_URL}/futures/v1/aggs/{ticker}", params)
    return None if results is None else [bar_from_futures_aggs(product, ticker, r) for r in results]


def download_chunk(ticker, frequency, chunk_start, chunk_end, fetch):
    """Download one chunk with `fetch(chunk_start, chunk_end)`, store its bars and log the outcome."""
    bars = fetch(chunk_start, chunk_end)
    if bars is None:
        status, n_bars = "failed", 0
    else:
        n_bars = db_manager.insert_bars(frequency, bars)
        status = "success" if n_bars else "empty"
    db_manager.log_download(ticker, frequency, chunk_start, chunk_end, status, n_bars)
    print(f"  {ticker} {frequency} {chunk_start} to {chunk_end}: {status} ({n_bars} bars)")


def stock_or_crypto_jobs(ticker, start, end):
    """Return the (ticker, frequency, start, end, fetch) download jobs of a stock or crypto ticker."""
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
# Resuming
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


def query_front_month(product, on_date):
    """
    Ask Massive for the contracts of `product` that were active on `on_date` and return the
    (ticker, last_trade_date) of the one expiring soonest. Returns None if none were listed and
    raises RuntimeError if the request failed.
    """
    data = api_get(f"{MASSIVE_BASE_URL}/futures/v1/contracts", {
        "product_code": product,
        "date": on_date.isoformat(),  # Point-in-time date; the API defaults to today if omitted
        "active": "true",             # Only contracts tradeable on `date`
        "limit": 1000,
    })
    if data is None:
        raise RuntimeError(f"Could not query {product} contracts on {on_date}.")
    contracts = [
        c for c in data.get("results") or []
        if ":" not in c["ticker"] and "-" not in c["ticker"]  # Skip spread contracts
        and date.fromisoformat(c["last_trade_date"]) >= on_date
    ]
    if not contracts:
        return None
    front = min(contracts, key=lambda c: c["last_trade_date"])
    return front["ticker"], date.fromisoformat(front["last_trade_date"])


def resolve_front_months(product, start, end):
    """
    Return {date: (ticker, last_trade_date)} with the front-month contract of `product` for every calendar day in
    [start, end], using cached values from the database where possible.

    A contract that is front month on day d stays front month until its last trade date, so the API is only
    queried on the first day of each contract rather than on every day.
    """
    cached = db_manager.load_front_months(product)
    resolved, new = {}, {}
    current = None  # (ticker, last_trade_date) of the contract found most recently
    try:
        for day in daterange(start, end):
            if day in cached and cached[day][0] is not None:
                current = cached[day]
            elif current is None or day > current[1]:
                current = None
                # Weekends/holidays may list no active contracts, so fall back to the nearest earlier day that does.
                for lookback in range(FRONT_MONTH_LOOKBACK_DAYS + 1):
                    found = query_front_month(product, day - timedelta(days=lookback))
                    if found and found[1] >= day:
                        current = found
                        break
                new[day] = current or (None, None)
                if current is None:
                    print(f"  No active {product} contract found around {day}.")
            else:
                new[day] = current
            resolved[day] = current or (None, None)
    finally:
        db_manager.save_front_months(product, new)  # Keep progress even if a request failed part-way
    return resolved


def futures_jobs(product, start, end):
    """
    Resolve the front-month contracts of a futures product and return the (ticker, frequency, start, end, fetch)
    download jobs of each contract.
    """
    print(f"Resolving front-month {product} contracts...")
    front_months = resolve_front_months(product, start, end)

    # Days on which each contract was front month
    periods = {}
    for day, (ticker, _) in front_months.items():
        if ticker is not None:
            first, last = periods.get(ticker, (day, day))
            periods[ticker] = (min(first, day), max(last, day))

    jobs = []
    for ticker, (first, last) in sorted(periods.items(), key=lambda item: item[1]):
        first = max(first - timedelta(days=ROLL_OVERLAP_DAYS), start)
        for frequency in ("1day", "1min"):
            jobs.append((ticker, frequency, first, last,
                         lambda s, e, f=frequency, t=ticker: fetch_futures_aggs(product, t, f, s, e)))
    return jobs


def main():
    parser = argparse.ArgumentParser(description="Download market data from Massive into the SQLite database.")
    parser.add_argument("--start", type=date.fromisoformat, default=START_DATE, help="First date (UTC), inclusive.")
    parser.add_argument("--end", type=date.fromisoformat, default=END_DATE, help="Last date (UTC), inclusive.")
    parser.add_argument("--assets", nargs="+", default=STOCKS + CRYPTO + FUTURES_PRODUCTS,
                        help="Tickers/futures products to download (default: all).")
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
        if asset in FUTURES_PRODUCTS:
            try:
                jobs += futures_jobs(asset, start, end)
            except RuntimeError as e:
                print(f"Skipping {asset}: {e} Rerun to resume.")
        else:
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
