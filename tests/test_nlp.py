import nltk
import pytest
from nltk.sentiment.vader import SentimentIntensityAnalyzer
from topic_sentiment import classify_topic, get_sentiment

@pytest.fixture(scope="module")
def sia():
    return SentimentIntensityAnalyzer()

# Ensure NLP VADER lexicon is present.
try:
    nltk.data.find('sentiment/vader_lexicon.zip')
except LookupError:
    nltk.download('vader_lexicon')

def test_get_sentiment_positive(sia):
    label, score = get_sentiment("This is a wonderful and fantastic day, I am so happy!", sia)
    assert label == 'positive'
    assert score >= 0.05

    label, score = get_sentiment("Great job by everyone involved!", sia)
    assert label == 'positive'
    assert score >= 0.05

def test_get_sentiment_negative(sia):
    label, score = get_sentiment("This is a terrible, horrible, and very bad situation.", sia)
    assert label == 'negative'
    assert score <= -0.05

    label, score = get_sentiment("Very disappointed with the performance.", sia)
    assert label == 'negative'
    assert score <= -0.05

def test_get_sentiment_neutral(sia):
    label, score = get_sentiment("The meeting is scheduled for tomorrow at 2 PM.", sia)
    assert label == 'neutral'
    assert -0.05 < score < 0.05

    label, score = get_sentiment("I walked to the store.", sia)
    assert label == 'neutral'
    assert -0.05 < score < 0.05

def test_get_sentiment_edge_cases(sia):
    # Non-string input should be treated as empty string and yield neutral
    label, score = get_sentiment(None, sia)
    assert label == 'neutral'
    assert score == 0.0

    label, score = get_sentiment(12345, sia)
    assert label == 'neutral'
    assert score == 0.0

def test_classify_topic_china():
    assert classify_topic("Meeting with President Xi today in Beijing.")[0] == "China"
    assert classify_topic("Chinese exports are increasing.")[0] == "China"

def test_classify_topic_fed_interest_rates():
    assert classify_topic("The Federal Reserve interest rates are too high. Powell must act.")[0] == "Fed/Interest rates"


def test_classify_topic_federal_politics():
    assert classify_topic("We will support Republicans in the Senate election.")[0] == "Federal politics"

def test_classify_topic_tariffs():
    assert classify_topic("We will impose heavy tariffs on goods from Mexico and Canada.")[0] == "Tariffs"
    assert classify_topic("New trade restrictions will be set soon.")[0] == "Tariffs"

def test_classify_topic_miscellaneous():
    assert classify_topic("Just had a wonderful lunch with the team.")[0] == "Miscellaneous"
    assert classify_topic(None)[0] == "Miscellaneous"
    assert classify_topic(12345)[0] == "Miscellaneous"


def test_classify_topic_returns_keyword_counts():
    topic, counts = classify_topic("Tariffs on China! China must pay.")
    assert topic == "China"
    assert counts["China"] == 2 and counts["Tariffs"] == 1 and counts["Technology"] == 0





def test_clean_text_removes_urls_and_entities():
    from topic_sentiment import clean_text
    assert clean_text("Read this &amp; share: https://www.foxnews.com/politics/china-trade  NOW") == "Read this & share: NOW"
    assert clean_text("https://truthsocial.com/x") == ""
    assert clean_text(None) == ""


def test_main_skips_empty_posts_and_saves_results(tmp_path, monkeypatch):
    from datetime import datetime
    import db_manager
    import topic_sentiment
    monkeypatch.setattr(db_manager, "DB_PATH", str(tmp_path / "test.db"))
    db_manager.init_tables()
    posts = [("1", "Tariffs on China! China must pay. Great deal!"), ("2", ""), ("3", "https://example.com/china")]
    db_manager.insert_posts([
        {"post_id": post_id, "timestamp_utc": datetime(2025, 1, 1), "original_timestamp": "2025-01-01T00:00:00Z",
         "content": content, "url": None, "media": [], "replies_count": 0, "reblogs_count": 0,
         "favourites_count": 0, "source": "Truth Social"}
        for post_id, content in posts
    ])

    topic_sentiment.main()

    with db_manager.cursor() as cur:
        cur.execute("SELECT post_id, topic, topic_matches, kw_china, kw_tariffs, sentiment FROM post_topic_sentiment")
        assert cur.fetchall() == [("1", "China", 2, 2, 1, "positive")]
