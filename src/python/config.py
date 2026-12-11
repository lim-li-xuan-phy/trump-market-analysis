"""
Shared settings for stage 1 (data collection) and stage 2 (raw data storage).
"""
from datetime import date

# Study period (see README "Data source"). Both dates are inclusive and in UTC.
START_DATE = date(2024, 12, 10)
END_DATE = date(2026, 12, 10)

# Social media posts
POSTS_ARCHIVE_URL = "https://ix.cnn.io/data/truth-social/truth_archive.json"
POSTS_SOURCE = "Truth Social"

# Market data (Massive API)
MASSIVE_BASE_URL = "https://api.massive.com"
MASSIVE_HISTORY_YEARS = 2  # Free-tier Massive accounts only serve the last 2 years of data

# Assets. Index and crypto tickers are stored with ':' replaced by '_' as their asset name (e.g. I_NDX).
INDICES = ["I:NDX"]          # NASDAQ 100
CRYPTO = ["X:BTCUSD"]        # Bitcoin
FUTURES_PRODUCTS = ["CL", "ZN", "ES", "YM"]  # Crude Oil, 10Y T-Note, E-mini S&P 500, E-mini Dow


def asset_name(ticker):
    """Asset name used in the database for an index/crypto ticker, e.g. 'I:NDX' -> 'I_NDX'."""
    return ticker.replace(":", "_")
