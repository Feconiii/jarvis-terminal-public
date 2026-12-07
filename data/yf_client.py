"""
data/yf_client.py — Raw yfinance facade. THE SINGLE IMPORT POINT FOR YFINANCE.

Architecture contract
─────────────────────
This is the ONLY file in the codebase allowed to import yfinance.
Every other module that needs market data calls through here.

Two consumers, two different caching strategies:
  data/yf_helpers.py      → wraps these functions with @st.cache_data (Streamlit layer)
  data pipeline modules   → call these functions directly, no caching (batch layer)

Swap guide
──────────
To replace yfinance with Polygon, Alpha Vantage, Tiingo, or another provider:
  1. Change the implementations in this file only.
  2. Keep all function signatures identical.
  3. Every caller — dashboard, pipeline, analysis — updates for free.

Design principles
─────────────────
  • Never raises. Returns safe empty values on any failure.
  • Logs at DEBUG on failure — pipeline callers decide what to do with missing data.
  • No caching — callers own their caching strategy.
  • No Streamlit imports — this module runs in batch scripts too.
"""
import html
import logging
import re
import threading
import time

import pandas as pd
import yfinance as yf

log = logging.getLogger(__name__)


# ── Metadata ──────────────────────────────────────────────────────────────────

def fetch_info(ticker: str) -> dict:
    """
    Full ticker info dict (yf.Ticker.info).
    Contains: PE ratios, beta, analyst targets, sector, market cap, margins,
              returnOnEquity, shortPercentOfFloat, forwardEps, and more.
    Returns {} on failure.
    """
    try:
        return yf.Ticker(ticker).info or {}
    except Exception as e:
        log.debug("fetch_info(%s): %s", ticker, e)
        return {}


def fetch_financials(ticker: str) -> dict:
    """
    Annual and quarterly financial statements.
    Returns dict with keys:
      income    — annual income statement  (dict from DataFrame.to_dict())
      balance   — annual balance sheet
      cashflow  — annual cash flow
      q_income  — quarterly income statement
      q_balance — quarterly balance sheet
    All values are {} when the underlying DataFrame is empty or unavailable.
    """
    _empty = {"income": {}, "balance": {}, "cashflow": {}, "q_income": {}, "q_balance": {}}
    try:
        t = yf.Ticker(ticker)

        def _safe(df) -> dict:
            return df.to_dict() if (df is not None and not df.empty) else {}

        return {
            "income":    _safe(t.financials),
            "balance":   _safe(t.balance_sheet),
            "cashflow":  _safe(t.cashflow),
            "q_income":  _safe(t.quarterly_financials),
            "q_balance": _safe(t.quarterly_balance_sheet),
        }
    except Exception as e:
        log.debug("fetch_financials(%s): %s", ticker, e)
        return _empty


# ── Price data ────────────────────────────────────────────────────────────────

def fetch_price_history(
    ticker: str,
    period: str = "1y",
    interval: str = "1d",
) -> pd.DataFrame:
    """
    OHLCV price history via t.history().
    Used by: live dashboard reads, sparklines, entry signal computation.

    Returns DataFrame with DatetimeIndex and columns Open/High/Low/Close/Volume.
    Returns empty DataFrame on failure.
    """
    try:
        df = yf.Ticker(ticker).history(period=period, interval=interval)
        if df.empty:
            return pd.DataFrame()
        df.index = pd.to_datetime(df.index)
        cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in df.columns]
        return df[cols].dropna()
    except Exception as e:
        log.debug("fetch_price_history(%s, %s): %s", ticker, period, e)
        return pd.DataFrame()


def download_ohlcv(
    ticker: str,
    period: str = "3y",
    start: str = None,
    interval: str = "1d",
) -> pd.DataFrame:
    """
    Bulk OHLCV download via yf.download(). Faster than t.history() for long periods.
    Used by: data/market_data.py batch pipeline only.

    start — ISO date string (e.g. "2024-01-15"). If provided, period is ignored.
    interval — "1d" (default) or "1mo"/"1wk". Monthly bars let a multi-decade history be
    pulled and stored cheaply for research; the live pipeline always uses daily.
    Returns raw DataFrame from yf.download() with flattened columns.
    Returns empty DataFrame on failure.
    """
    try:
        kwargs = dict(progress=False, auto_adjust=True, interval=interval)
        df = (
            yf.download(ticker, start=start, **kwargs)
            if start
            else yf.download(ticker, period=period, **kwargs)
        )
        if df.empty:
            return pd.DataFrame()
        # yfinance >= 0.2 returns MultiIndex columns — flatten to single level
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        return df
    except Exception as e:
        log.debug("download_ohlcv(%s): %s", ticker, e)
        return pd.DataFrame()


def download_ohlcv_batch(
    tickers: list,
    period: str = "3y",
    start: str = None,
    interval: str = "1d",
) -> dict:
    """
    Bulk OHLCV download for MANY tickers in a SINGLE yf.download() call.
    Returns {ticker: DataFrame}, each frame shaped exactly like download_ohlcv()'s
    output (single-level Open/High/Low/Close/Volume columns, DatetimeIndex).
    Used by: data/market_data.py batch pipeline only.

    Tickers that come back empty are omitted, so the caller can fall back to a
    per-ticker fetch for the stragglers. Never raises — returns {} on failure.

    start — ISO date string; if given, period is ignored (incremental update).
    interval — "1d" (default) or "1mo"/"1wk"; monthly keeps a multi-decade research pull small.
    """
    if not tickers:
        return {}
    out = {}
    try:
        kwargs = dict(progress=False, auto_adjust=True, group_by="ticker", threads=True,
                      interval=interval)
        raw = (
            yf.download(list(tickers), start=start, **kwargs)
            if start
            else yf.download(list(tickers), period=period, **kwargs)
        )
        if raw is None or raw.empty:
            return {}
        if isinstance(raw.columns, pd.MultiIndex):
            # columns are (ticker, field) — split back into per-ticker frames
            present = set(raw.columns.get_level_values(0))
            for t in tickers:
                if t in present:
                    sub = raw[t].dropna(how="all")
                    if not sub.empty:
                        out[t] = sub
        else:
            # yfinance returned a flat frame (a single ticker came through)
            flat = raw.dropna(how="all")
            if not flat.empty and tickers:
                out[tickers[0]] = flat
    except Exception as e:
        log.debug("download_ohlcv_batch(%d tickers): %s", len(tickers), e)
    return out


# ── News & calendar ───────────────────────────────────────────────────────────

def fetch_news(ticker: str, limit: int = 4) -> list:
    """
    Recent news articles (t.news).
    Each article is a dict with keys: title, publisher, link, providerPublishTime.
    Returns [] on failure.
    """
    try:
        items = (yf.Ticker(ticker).news or [])[:limit]
    except Exception as e:
        log.debug("fetch_news(%s): %s", ticker, e)
        items = []
    if items:
        return items
    # Fallback: Yahoo's keyless per-ticker RSS feed. yfinance's news endpoint began answering 404
    # ("YAHOO! FINANCE IS CURRENTLY DOWN!") around 2026-09-29 while prices kept working, so the
    # sentiment factor and the Market Tape silently went stale for six weeks.
    return fetch_news_rss(ticker, limit)


_RSS_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline?s={}&region=US&lang=en-US"
# The fallback runs once per ticker across ~1,500 names. If the feed itself is down, a long timeout
# per name would stall the whole refresh, so: a short timeout, and after RSS_MAX_FAILS consecutive
# FAILURES (network error, HTTP error, unparseable XML) pause it (see the cool-down below).
# An empty-but-valid feed (a delisted ticker returns HTTP 200 with no items) is NOT a failure.
# The breaker is a COOL-DOWN, not a permanent stop (2026-11-13 review): with 8 sentiment threads
# a short burst of throttling (HTTP 429) used to trip it after 3 failures and leave the rest of
# the ~1,500-name run with no headlines at all while the health check read sentiment OK. Now it
# trips after RSS_MAX_FAILS failures in a row (more than the thread count), stays open for
# RSS_COOLDOWN_S, then lets requests through again (each worker thread probes); a success closes it,
# a failure re-opens it. Names skipped while it is open are recorded (take_rss_skipped) for a retry.
RSS_TIMEOUT_S = 5
RSS_MAX_FAILS = 10
RSS_COOLDOWN_S = 60
_rss_lock = threading.Lock()
_rss_fails = 0
_rss_open_until = 0.0
_now = time.monotonic
# Names that got NO request because the breaker was open. Callers take them after a batch and
# retry (run_data.run_sentiment) or skip caching them (build_dashboard._news), so a throttle
# burst costs a retry, not a day of blank headlines that the health check reads as fresh.
_rss_skipped: set = set()


def take_rss_skipped() -> set:
    """The tickers skipped by the open breaker since the last call (and forget them)."""
    with _rss_lock:
        out = set(_rss_skipped)
        _rss_skipped.clear()
    return out


def rss_breaker_open() -> bool:
    return _rss_fails >= RSS_MAX_FAILS and _now() < _rss_open_until


def rss_wait_s() -> float:
    """Seconds until the open breaker lets requests through again (0 when it is closed)."""
    return max(0.0, _rss_open_until - _now()) if _rss_fails >= RSS_MAX_FAILS else 0.0


_rss_ok = 0


def rss_ok_count() -> int:
    """Successful RSS fetches so far in this process (a retry round with none = the feed is down)."""
    return _rss_ok


def reset_rss_breaker() -> None:
    global _rss_fails, _rss_open_until
    with _rss_lock:
        _rss_fails = 0
        _rss_open_until = 0.0


def _rss_record(ok: bool) -> None:
    global _rss_fails, _rss_open_until, _rss_ok
    with _rss_lock:
        if ok:
            _rss_ok += 1
            if _rss_fails >= RSS_MAX_FAILS:
                log.info("news RSS fallback: feed answering again — breaker closed")
            _rss_fails = 0
        else:
            _rss_fails += 1
            if _rss_fails >= RSS_MAX_FAILS:
                if _rss_fails == RSS_MAX_FAILS:
                    log.warning("news RSS fallback: %d failures in a row — pausing it %ds, then "
                                "probing again", RSS_MAX_FAILS, RSS_COOLDOWN_S)
                _rss_open_until = _now() + RSS_COOLDOWN_S


def _plain(text: str) -> str:
    """RSS descriptions may carry HTML (<p>, <a>, &amp;). Sentiment scores this text and the
    dashboard displays it, so unescape entities, strip tags, collapse whitespace.

    Unescape FIRST, repeatedly (2026-11-13 review): stripping first let double-encoded markup
    (&amp;lt;img onerror=...&amp;gt;) pass the tag regex and come out of the unescape as a real tag.
    The dashboard also escapes on render (build_dashboard newsCard); this keeps the stored text clean."""
    text = text or ""
    for _ in range(3):
        un = html.unescape(text)
        if un == text:
            break
        text = un
    text = re.sub(r"</?[A-Za-z][^>]*>", " ", text)   # tag-shaped only: "EPS < 5 and > 3" survives
    return re.sub(r"\s+", " ", text).strip()


def _parse_rss_items(xml_bytes: bytes, limit: int) -> list:
    """Like parse_news_rss but RAISES on unparseable XML, so the fetcher can count it as a failure."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from urllib.parse import urlparse
    root = ET.fromstring(xml_bytes)
    out = []
    for it in root.iter("item"):
        title = _plain(it.findtext("title") or "")
        if not title:
            continue
        link = (it.findtext("link") or "").strip()
        pub = ""
        try:
            raw = it.findtext("pubDate") or ""
            if raw:
                pub = parsedate_to_datetime(raw).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            pub = ""
        host = urlparse(link).netloc.replace("www.", "") if link else ""
        out.append({"content": {
            "title": title,
            "summary": _plain(it.findtext("description") or ""),
            "pubDate": pub,
            "provider": {"displayName": (it.findtext("source") or host or "").strip()},
            "canonicalUrl": {"url": link},
        }})
        if len(out) >= limit:
            break
    return out


def parse_news_rss(xml_bytes: bytes, limit: int = 4) -> list:
    """Turn a Yahoo headline RSS document into yfinance-shaped articles
    ({"content": {title, summary, pubDate ISO, provider.displayName, canonicalUrl.url}}) so every
    caller (data/sentiment.py, build_dashboard._news / market tape) reads them unchanged.
    Returns [] on anything unparseable."""
    try:
        return _parse_rss_items(xml_bytes, limit)
    except Exception as e:
        log.debug("parse_news_rss: %s", e)
        return []


def fetch_news_rss(ticker: str, limit: int = 4) -> list:
    """Recent headlines from Yahoo's public RSS feed (no key, no cookie). [] on failure, and []
    without a request once the breaker is open (RSS_MAX_FAILS consecutive failures this run)."""
    import urllib.request
    from urllib.parse import quote
    if rss_breaker_open():
        with _rss_lock:
            _rss_skipped.add(ticker)
        return []
    try:
        req = urllib.request.Request(_RSS_URL.format(quote(ticker)),
                                     headers={"User-Agent": "Mozilla/5.0 (jarvis-terminal)"})
        with urllib.request.urlopen(req, timeout=RSS_TIMEOUT_S) as r:
            items = _parse_rss_items(r.read(), limit)
    except Exception as e:
        log.debug("fetch_news_rss(%s): %s", ticker, e)
        _rss_record(False)
        return []
    _rss_record(True)
    return items


def fetch_earnings_dates(ticker: str, limit: int = 6):
    """
    Upcoming and recent earnings dates via t.get_earnings_dates().
    Returns DataFrame or None if unavailable or empty.
    """
    try:
        cal = yf.Ticker(ticker).get_earnings_dates(limit=limit)
        return cal if (cal is not None and not cal.empty) else None
    except Exception as e:
        log.debug("fetch_earnings_dates(%s): %s", ticker, e)
        return None


def fetch_calendar(ticker: str):
    """
    Earnings calendar via t.calendar (legacy format).
    Returns dict / DataFrame depending on yfinance version, or None on failure.
    Used by: data/earnings_calendar.py batch pipeline.
    """
    try:
        return yf.Ticker(ticker).calendar
    except Exception as e:
        log.debug("fetch_calendar(%s): %s", ticker, e)
        return None
