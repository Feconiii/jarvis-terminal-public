"""
data/sentiment.py — News-sentiment signal (the attention/tone factor).

Fetches recent news headlines per ticker (Yahoo, the same source the dashboard drill-down
uses) and scores each with VADER, BOOSTED by a finance lexicon so finance jargon reads the
way a trader hears it ("beats/tops/raises guidance/crushes earnings" = bullish; "misses/cuts
guidance/probe/recall" = bearish — plain VADER gets these backwards). Stores two signals:

  - polarity : recency-weighted mean tone of recent coverage, in [-1, 1]
  - buzz     : how many headlines we scored (an attention proxy)

Thin / no coverage → the factor returns NEUTRAL 50 (never a faked signal — house rule).
$0 / keyless: VADER is an offline lexicon (no model download, no network, no API). If the
library is ever missing, a small built-in finance lexicon takes over so a refresh can't break.
"""
import logging
from datetime import datetime, date, timezone
from database import get_conn

log = logging.getLogger(__name__)

# PK (ticker, date) — see the note in data/estimates.py. Keyed on ticker alone this table kept
# only the newest reading per name, so the sentiment factor had no history to be graded against.
_SENT_DDL = """CREATE TABLE IF NOT EXISTS news_sentiment(
    ticker TEXT, date TEXT,
    polarity REAL, buzz INTEGER,
    pos INTEGER, neg INTEGER, n_articles INTEGER,
    PRIMARY KEY (ticker, date))"""

# Finance terms VADER scores wrong (or doesn't know). Valence on VADER's scale (~-4..+4).
# These OVERRIDE/EXTEND the base lexicon so financial tone reads correctly.
_FINANCE_LEXICON = {
    # bullish — VADER reads several of these as violent/negative
    "beat": 2.5, "beats": 2.5, "beating": 2.2, "tops": 2.2, "topped": 2.2,
    "crushes": 3.0, "crushed": 2.5, "smashes": 3.0, "smashed": 2.8, "blowout": 3.0,
    "surpass": 2.3, "surpasses": 2.3, "surpassed": 2.3, "exceeds": 2.2, "exceeded": 2.2,
    "raises": 2.2, "raised": 2.0, "raise": 1.8, "boost": 2.0, "boosts": 2.0, "boosted": 2.0,
    "upgrade": 2.6, "upgrades": 2.6, "upgraded": 2.6, "outperform": 2.4, "outperforms": 2.4,
    "buyback": 1.8, "buybacks": 1.8, "record": 1.6, "surge": 2.2, "surges": 2.2, "surged": 2.2,
    "soar": 2.5, "soars": 2.5, "soared": 2.5, "rally": 1.8, "rallies": 1.8, "rallied": 1.8,
    "jumps": 1.8, "jumped": 1.8, "breakthrough": 2.5, "approval": 2.0, "approved": 2.0,
    "wins": 1.8, "awarded": 1.8, "bullish": 2.5, "robust": 1.8, "upbeat": 2.0, "accelerates": 1.8,
    # bearish
    "miss": -2.3, "misses": -2.5, "missed": -2.3, "missing": -2.0,
    "cuts": -2.2, "cut": -1.8, "slashed": -2.6, "slashes": -2.6, "lowered": -2.0, "lowers": -2.0,
    "downgrade": -2.6, "downgrades": -2.6, "downgraded": -2.6, "underperform": -2.4,
    "lawsuit": -2.2, "sued": -2.2, "probe": -2.3, "investigation": -2.0, "investigating": -2.0,
    "recall": -2.3, "recalls": -2.3, "bankruptcy": -3.5, "bankrupt": -3.5, "default": -2.8,
    "plunge": -2.5, "plunges": -2.5, "plunged": -2.5, "tumble": -2.3, "tumbles": -2.3,
    "sinks": -2.0, "sank": -2.0, "slump": -2.0, "slumps": -2.0, "warns": -2.2, "warning": -1.8,
    "halts": -1.8, "halted": -1.8, "delay": -1.6, "delays": -1.6, "delayed": -1.6,
    "fraud": -3.5, "layoffs": -2.0, "bearish": -2.5, "disappointing": -2.4, "shortfall": -2.2,
    "weak": -1.6, "soft": -1.2, "subpoena": -2.5, "halt": -1.8,
}

_analyzer = None  # lazy singleton


def _get_analyzer():
    """VADER + finance lexicon. Falls back to a tiny built-in scorer if VADER is missing."""
    global _analyzer
    if _analyzer is not None:
        return _analyzer
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        a = SentimentIntensityAnalyzer()
        a.lexicon.update(_FINANCE_LEXICON)  # finance terms win
        _analyzer = ("vader", a)
    except Exception as e:
        log.warning("VADER unavailable (%s) — using built-in finance lexicon fallback", e)
        _analyzer = ("fallback", None)
    return _analyzer


def _score_text(text: str) -> float:
    """Compound sentiment of one headline in [-1, 1]."""
    if not text:
        return 0.0
    kind, a = _get_analyzer()
    if kind == "vader":
        try:
            return float(a.polarity_scores(text)["compound"])
        except Exception:
            return 0.0
    # Fallback: net finance-lexicon hits, squashed to [-1, 1].
    toks = "".join(ch.lower() if (ch.isalnum() or ch.isspace()) else " " for ch in text).split()
    s = sum(_FINANCE_LEXICON.get(t, 0.0) for t in toks)
    if s == 0.0:
        return 0.0
    return max(-1.0, min(1.0, s / 4.0))


def _age_days(datestr: str) -> float:
    """Age in days of a YYYY-MM-DD(...) date string; 0 if unparseable."""
    if not datestr:
        return 0.0
    try:
        d = datetime.fromisoformat(datestr[:10]).date()
        return max(0.0, (date.today() - d).days)
    except Exception:
        return 0.0


def fetch_sentiment_signal(ticker: str):
    """Recent-news tone for one ticker. Recency-weighted (newer headlines count more).
    Returns a dict, or None if there's no usable coverage."""
    from data.yf_client import fetch_news
    try:
        raw = fetch_news(ticker, limit=8) or []
    except Exception as e:
        log.debug("fetch_sentiment_signal(%s): %s", ticker, e)
        return None

    scores, weights = [], []
    pos = neg = 0
    for art in raw:
        c = art.get("content") or art  # newer yfinance nests under "content"
        title = (c.get("title") or "")[:200]
        summary = (c.get("summary") or "")[:300]
        if not title:
            continue
        text = (title + ". " + summary).strip()
        s = _score_text(text)
        # recency weight: ~14-day half-life; missing/old dates still count, just less.
        age = _age_days(c.get("pubDate") or c.get("date") or "")
        w = 0.5 ** (age / 14.0)
        scores.append(s)
        weights.append(max(w, 0.05))
        if s >= 0.25:
            pos += 1
        elif s <= -0.25:
            neg += 1

    if not scores:
        return None

    tot_w = sum(weights) or 1.0
    polarity = sum(s * w for s, w in zip(scores, weights)) / tot_w
    return {
        "polarity": round(float(polarity), 4),
        "buzz": len(scores),
        "pos": pos,
        "neg": neg,
        "n_articles": len(raw),
    }


def store_sentiment_signal(ticker: str):
    """Fetch + persist the current sentiment signal (run weekly). The sentiment step."""
    sig = fetch_sentiment_signal(ticker)
    if not sig:
        return
    today = datetime.now().date().isoformat()
    try:
        with get_conn() as conn:
            conn.execute(_SENT_DDL)
            conn.execute(
                "INSERT OR REPLACE INTO news_sentiment "
                "(ticker,date,polarity,buzz,pos,neg,n_articles) VALUES (?,?,?,?,?,?,?)",
                (ticker, today, sig["polarity"], sig["buzz"],
                 sig["pos"], sig["neg"], sig["n_articles"]),
            )
    except Exception as e:
        log.debug("store_sentiment_signal(%s): %s", ticker, e)


def get_sentiment_signal(ticker: str):
    try:
        with get_conn() as conn:
            conn.execute(_SENT_DDL)
            r = conn.execute("SELECT * FROM news_sentiment WHERE ticker=?", (ticker,)).fetchone()
        return dict(r) if r else None
    except Exception:
        return None
