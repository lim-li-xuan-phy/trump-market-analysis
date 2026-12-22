"""
Configurations for downloading and storing data.
"""
from datetime import date

# Range of data to be downloaded. Both dates are inclusive and in UTC.
START_DATE = date(2024, 12, 18)
END_DATE = date(2026, 12, 18)

# Social media posts
POSTS_ARCHIVE_URL = "https://ix.cnn.io/data/truth-social/truth_archive.json"
POSTS_SOURCE = "Truth Social"

# Details for using Massive API
MASSIVE_BASE_URL = "https://api.massive.com"
MASSIVE_HISTORY_YEARS = 2  # Free-tier Massive accounts only serve the last 2 years of data

# Stocks under each topic
STOCKS_BY_TOPIC = {
    "Domestic economy": ["JPM", "BAC", "WFC"],
    "China": ["GLW", "ALB", "INTC"],
    "Tariffs": ["WMT", "TGT", "HD"],
    "Iran war/Oil": ["XOM", "CVX", "COP"],
    "Russia/Ukraine": ["LMT", "GE", "RTX"],
    "Technology": ["AAPL", "MSFT", "NVDA"],
    "Federal politics": ["AAPL", "MSFT", "NVDA"],
}
STOCKS = list(dict.fromkeys(t for tickers in STOCKS_BY_TOPIC.values() for t in tickers)) 

# First date on which a ticker refers to the company we study, for tickers that were used by a different security
# before then. Prices before that date are not downloaded. eg. {"SPCX": date(2026, 6, 12)} because SpaceX listed on
# Nasdaq on 12 Jun 2026, and before that the SPCX symbol belonged to a different ETF.
TICKER_START_DATES = {}

CRYPTO = ["X:BTCUSD"]        # Add 'X:' to indicate that the ticker is a cryptocurrency

def asset_name(ticker):
    """Converts the ticker code for Massive API into a column name in the database. eg. 'X:BTCUSD' -> 'X_BTCUSD'"""
    return ticker.replace(":", "_")
