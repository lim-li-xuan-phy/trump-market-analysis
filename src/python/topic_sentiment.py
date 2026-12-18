"""
Classifies posts into preset topics and performs sentiment analysis on posts and using VADER NLP.

Reads posts from `raw_posts` and writes one row per post with text to the `post_topic_sentiment` table. The 
table is rebuilt on every run of topic_sentiment.py. Before classification and scoring, the text is cleaned
(HTML entities decoded, mis-encoded characters repaired, Unicode normalised, URLs removed). Posts with no text
left, and posts that endorse a candidate or announce a nomination/appointment, are dropped: they are frequent,
routine and not market-relevant, and would otherwise swamp the 'Federal politics' topic.

Topic classification: 
Each post is assigned the topic whose keywords occur most often in it, or 'Miscellaneous' if no keyword occurs.
Ties go to the topic listed first in TOPIC_KEYWORDS, which is ordered from the most market-specific topic to the
most general one. Rules-based classification was chosen for its transparency and high speed. In reality,
vocabulary related to a topic will change over time, so the keywords in TOPIC_KEYWORDS would have to be updated.

Sentiment scoring: 
VADER compound score in [-1, 1]; labelled positive if >= 0.05, negative if <= -0.05, else neutral.

Usage: python topic_sentiment.py
"""
import html
import re
import sys
import unicodedata
from datetime import datetime, timezone

import nltk
import pandas as pd
from nltk.sentiment.vader import SentimentIntensityAnalyzer

import db_manager

MISC_TOPIC = 'Miscellaneous'
POSITIVE_THRESHOLD = 0.05
NEGATIVE_THRESHOLD = -0.05

# Regex patterns for topic classification. If a post is tied in two or more topics, the post would
# be classified as the earlier topic.
TOPIC_KEYWORDS = {
    'Domestic economy': [
        r'\bfederal reserve\b', r'\bthe fed\b', r'(?-i:\bFED\b)', r'\bfed (?:chair\w*|governors?|board)\b', 
        r'\binterest rates?\b', r'\brate cuts?\b', r'\bcut(?:s|ting)? (?:interest )?rates\b', r'\bmonetary policy\b', 
        r'\bwarsh\b', r'\bhassett\b', r'\btreasury\b', r'\binflation\b', r'\brecession\b', r'\bgdp\b', 
        r'\bstock market\b', r'\bdow\b', r'\bnasdaq\b', r'\bs&p\b', r'\bunemployment\b', r'\bjobs report\b', 
        r'\btax cuts?\b', r'\bjobs\b', r'\bprices\b', r'\bhousing\b', r'\bmortgages?\b', r'\bwages\b', 
        r'\bmanufacturing\b', r'\btaxes\b', r'\bdeductions?\b', r'\binvestments?\b', r'\bdeficit\b', 
        r'(?<!dina )(?<!colin )\bpowell\b'
    ],

    'China': [
        r'\bchina\b', r'\bchinese\b', r'\bbeijing\b', r'\bxi\b', r'\bccp\b', r'\bshanghai\b', r'\btaiwan\b'
    ],

    'Tariffs': [
        r'\btariff(?:s|ed)?\b', r'\btrade\b', r'\breciprocal\b', r'\bnafta\b', r'\busmca\b', r'\bsection 232\b',
        r'\bimports?\b', r'\bexports?\b', r'\bdut(?:y|ies)\b', r'\beu\b', r'\beuropean union\b'
    ],

    'Iran war/Oil': [
        r'\biran(?:ian)?s?\b', r'\btehran\b', r'\bhormuz\b', r'\bisrael\w*\b', r'\boil\b', r'\bcrude\b',
        r'\bpetroleum\b', r'\bgasoline\b', r'\bgas prices?\b', r'\bnatural gas\b', r'\blng\b', r'\bopec\b',
        r'\bfracking\b', r'\bdrill(?:ing)?\b', r'\bpipelines?\b', r'\bgas\b', r'\bcoal\b', r'\bpower plants?\b', 
        r'\bblockade\b', r'\blebanon\b', r'\bhezbollah\b', r'\bmines\b', r'\bships\b', r'\btankers?\b'
    ],

    'Russia/Ukraine': [
        r'\bputin', r'\brussia', r'\bukrain', r'\bzelensk', r'\bkremlin\b', r'\bmoscow\b', r'\bkyiv\b', r'\bkiev\b'
    ],

    'Technology': [
        r'\btechnology\b', r'\btech\b', r'\bgoogle\b', r'\bfacebook\b', r'\bmicrosoft\b', r'\btesla\b',
        r'\bspacex\b', r'\bnvidia\b', r'\btim cook\b', r'\bai\b', r'\bartificial intelligence\b',
        r'\bsemiconductors?\b', r'\btiktok\b', r'\bcrypto\w*\b', r'\bbitcoin\b', r'\bapple\b', r'\bmeta\b',
        r'\bamazon\b', r'\btwitter\b', r'\belon musk\b', r'\binternet\b', r'\bchips\b', r'\bdoge\b'
    ],

    'Federal politics': [
        r'\bsupreme court\b', r'\bfilibuster\b', r'\bshutdown\b', r'\bdemocrats?\b', r'\bdumocrats?\b',
        r'\bdems\b', r'\brepublicans?\b', r'\bsenate\b', r'\bcongress\b', r'\bschumer\b', r'\bjeffries\b',
        r'\bpelosi\b', r'\bbiden\b', r'\belections?\b', r'\bimpeach\w*\b', r'\bgop\b', r'\bsenators?\b',
        r'\bcongress(?:wo)?m[ae]n\b', r'\bjustices?\b', r'\bjudges?\b', r'\bcourts?\b', r'\bendorse(?:ment|d)?\b',
        r'\bvot(?:e|es|ing|ers?)\b', r'\bprimary\b', r'\bballots?\b', r'\bveto\b', r'\blegislation\b',
        r'\b(?:the|this|a|spending|funding|house|senate|beautiful) bills?\b', r'\badministration\b', r'\brinos?\b', 
        r'\bgovernors?\b', r'\bfederal\b', r'\bvance\b', r'\bredistricting\b'
    ]
}

# Compile regular expressions with ignorecase for efficiency
COMPILED_KEYWORDS = {
    topic: [re.compile(pattern, re.IGNORECASE) for pattern in patterns]
    for topic, patterns in TOPIC_KEYWORDS.items()
}

URL_PATTERN = re.compile(r'https?://\S+|www\.\S+', re.IGNORECASE)

# Runs of Latin-1 characters, e.g. 'â\x80\x99', which are usually UTF-8 text that was decoded as Latin-1
MOJIBAKE_PATTERN = re.compile(r'[\u0080-\u00ff]{2,}')

# Posts endorsing a candidate, e.g. '... has my Complete and Total Endorsement', 'It is my Great Honor to endorse'
ENDORSEMENT_PATTERN = re.compile(
    r'complete (?:and|&) total endorsement'
    r'|\bmy (?:complete and total |complete |full |strong |total |enthusiastic )?endorsement\b'
    r'|\b(?:honou?r|proud|pleased|thrilled|happy|privilege) to (?:fully |strongly )?endorse\b'
    r'|\bI (?:fully |strongly |proudly |enthusiastically )?endorse\b'
    r'|\bget out and vote for\b',
    re.IGNORECASE
)
# Nomination/appointment announcements, e.g. 'I am pleased to nominate X to serve as Judge ...'. An opener near
# the start of the post must be followed shortly by a role, so that e.g. 'pleased to announce a Trade Deal' is kept.
NOMINATION_OPENER_PATTERN = re.compile(
    r"\b(?:I am|I'm|It is my|It is with|I will be|I have)\b[^.!?]{0,60}?\b(?:announc\w*|nominat\w*|appoint\w*)\b",
    re.IGNORECASE
)
NOMINATION_ROLE_PATTERN = re.compile(
    r'\b(?:nominat\w*|appoint\w*|(?:will|to) serve (?:as|on)|as (?:our|the) (?:next|new)|ambassador|judge|secretary'
    r'|director|administrator|commissioner|attorney|chairman|chair|envoy|board of)\b',
    re.IGNORECASE
)


def _fix_mojibake(match):
    run = match.group(0)
    try:
        return run.encode('latin-1').decode('utf-8')
    except UnicodeError:
        return run  # genuine accented text, e.g. 'café'


def clean_text(text):
    """
    Decode HTML entities, repair mis-encoded characters (e.g. 'â\x80\x99' -> '’'), apply NFKC normalisation
    (e.g. bold Unicode letters -> plain letters), remove URLs and collapse whitespace. Returns '' for non-string
    input.
    """
    if not isinstance(text, str):
        return ''
    text = MOJIBAKE_PATTERN.sub(_fix_mojibake, html.unescape(text))
    text = URL_PATTERN.sub(' ', unicodedata.normalize('NFKC', text))
    return ' '.join(text.split())


def is_endorsement_or_nomination(text):
    """Returns True if a post endorses a candidate or announces a nomination/appointment."""
    if not isinstance(text, str):
        return False
    if ENDORSEMENT_PATTERN.search(text):
        return True
    opener = NOMINATION_OPENER_PATTERN.search(text[:300])
    return bool(opener and NOMINATION_ROLE_PATTERN.search(text, opener.start(), opener.start() + 300))


def classify_topic(text):
    """
    Classifies a text post into a topic by counting occurrences of topic keywords.
    Returns a tuple of (topic, keyword_counts), where topic is the one with the highest keyword frequency, or
    'Miscellaneous' if no keywords match, and keyword_counts is {topic: number of keyword matches}.
    """
    if not isinstance(text, str):
        text = ''
    counts = {
        topic: sum(len(pattern.findall(text)) for pattern in patterns)
        for topic, patterns in COMPILED_KEYWORDS.items()
    }
    best_topic, max_count = MISC_TOPIC, 0
    for topic, count in counts.items():  # strict '>' so ties go to the topic listed first
        if count > max_count:
            best_topic, max_count = topic, count
    return best_topic, counts


def get_sentiment(text, sia):
    """
    Analyzes sentiment of a text using VADER SentimentIntensityAnalyzer.
    Returns a tuple of (sentiment_label, compound_score).
    """
    if not isinstance(text, str):
        text = ''
    compound = sia.polarity_scores(text)['compound']
    if compound >= POSITIVE_THRESHOLD:
        return 'positive', compound
    if compound <= NEGATIVE_THRESHOLD:
        return 'negative', compound
    return 'neutral', compound


def main():
    # Load posts
    posts = pd.read_sql('SELECT post_id, timestamp_utc, content FROM raw_posts ORDER BY timestamp_utc',
                        db_manager.get_engine())
    n_total = len(posts)
    print(f'Loaded {n_total} posts from raw_posts.')
    if posts.empty:
        print('No posts found. Run scrape_posts.py first.')
        sys.exit(0)

    # Clean text, then drop posts with no text left and posts about endorsements or nominations
    df = posts[['post_id', 'timestamp_utc']].copy()
    df['text'] = posts['content'].map(clean_text)
    df = df[df['text'] != ''].copy()
    n_with_text = len(df)
    df = df[~df['text'].map(is_endorsement_or_nomination)].copy()
    n_endorse = n_with_text - len(df)

    # Record topic and the keyword count for each topic
    topics = df['text'].map(classify_topic)
    df['topic'] = [topic for topic, _ in topics]
    df['topic_matches'] = [counts.get(topic, 0) for topic, counts in topics]  # 0 for Miscellaneous
    kw_columns = {}  # topic -> column name, e.g. 'Iran war/Oil' -> 'kw_iran_war_oil'
    for topic in COMPILED_KEYWORDS:
        kw_columns[topic] = 'kw_' + re.sub(r'[^a-z0-9]+', '_', topic.lower()).strip('_')
        df[kw_columns[topic]] = [counts[topic] for _, counts in topics]

    # Use VADER NLP model for scoring the sentiment of posts
    try:
        nltk.data.find('sentiment/vader_lexicon.zip')
    except LookupError:
        nltk.download('vader_lexicon', quiet=True)
    sia = SentimentIntensityAnalyzer()
    sentiment = df['text'].map(lambda text: get_sentiment(text, sia))
    df['sentiment'] = [label for label, _ in sentiment]
    df['sentiment_score'] = [score for _, score in sentiment]
    df['processed_at'] = db_manager.to_db(datetime.now(timezone.utc))

    # Replace the old post_topic_sentiment table with the new posts, topics, and sentiments
    columns = ['post_id', 'timestamp_utc', 'topic', 'topic_matches', *kw_columns.values(), 'sentiment',
               'sentiment_score', 'processed_at']
    kw_ddl = ''.join(f'{column} INTEGER NOT NULL,\n' for column in kw_columns.values())
    with db_manager.cursor() as cur:
        cur.executescript(f"""
            DROP TABLE IF EXISTS post_topic_sentiment;
            CREATE TABLE post_topic_sentiment (
                post_id TEXT PRIMARY KEY REFERENCES raw_posts (post_id),
                timestamp_utc TEXT NOT NULL,        -- post creation time, UTC (copied from raw_posts)
                topic TEXT NOT NULL,                -- topic with highest keyword score, or 'Miscellaneous'
                topic_matches INTEGER NOT NULL,     -- keyword matches of the assigned topic
                {kw_ddl}
                sentiment TEXT NOT NULL,            -- 'positive', 'neutral' or 'negative'
                sentiment_score REAL NOT NULL,      -- VADER compound score in [-1, 1]
                processed_at TEXT NOT NULL          -- UTC
            );
            CREATE INDEX post_topic_sentiment_timestamp_idx ON post_topic_sentiment (timestamp_utc);
        """)
        cur.executemany(
            f"INSERT INTO post_topic_sentiment ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            df[columns].itertuples(index=False, name=None),
        )
    print(f'Saved {len(df)} rows to post_topic_sentiment in {db_manager.DB_PATH}.')

    # Print summary
    n = len(df)
    print('\n' + '=' * 50)
    print('TOPIC AND SENTIMENT SUMMARY')
    print('=' * 50)
    print(f'Posts scored: {n} of {n_total} ({n_total - n_with_text} skipped with no text after removing URLs, '
          f'{n_endorse} skipped as endorsements or nominations)')
    print('\nSentiment distribution:')
    for label, count in df['sentiment'].value_counts().items():
        print(f'  {label:<10}: {count:>6} ({count / n * 100:>5.1f}%)')
    print('\nTopic distribution:')
    for label, count in df['topic'].value_counts().items():
        print(f'  {label:<30}: {count:>6} ({count / n * 100:>5.1f}%)')
    print('\nMean sentiment score by topic:')
    print(df.groupby('topic')['sentiment_score'].agg(['count', 'mean']).round(3).sort_values('count', ascending=False)
          .to_string())
    print('=' * 50)


if __name__ == '__main__':
    main()
