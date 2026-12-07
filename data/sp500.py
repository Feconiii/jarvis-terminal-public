"""
data/sp500.py — Current S&P 500 constituents, pulled live from Wikipedia.

This is the CANONICAL universe source. Each company comes back as
(ticker, name, GICS sector, GICS sub-industry), cached on disk for 24h,
with a graceful fallback to the curated list in data/universe.py when the
network or page is unavailable.

Replaces the old hand-maintained ticker list as the primary source, so the
universe stays current — no delisted names, no duplicates, correct sectors.
"""
import io
import json
import time
import logging
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger(__name__)

CACHE_FILE = Path(__file__).parent.parent / "cache" / "sp500_constituents.json"
WIKI_URL   = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
# Wikipedia returns HTTP 403 to default urllib/pandas user-agents, so send a browser UA.
_HEADERS   = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}


def _read_cache() -> list[tuple] | None:
    try:
        if CACHE_FILE.exists():
            return [tuple(r) for r in json.loads(CACHE_FILE.read_text())]
    except Exception as e:
        log.warning(f"S&P 500 cache unreadable: {e}")
    return None


def get_sp500_constituents(max_age_hours: int = 24) -> list[tuple]:
    """
    Return list of (ticker, name, sector, sub_industry) for the current S&P 500.

    Preference order:
      1. Fresh on-disk cache (< max_age_hours old)
      2. Live fetch from Wikipedia (then cached)
      3. Stale cache (any age)
      4. Curated fallback list (data/universe.SP500_CLEAN)
    """
    # 1. fresh cache
    if CACHE_FILE.exists():
        age_h = (time.time() - CACHE_FILE.stat().st_mtime) / 3600
        if age_h < max_age_hours:
            cached = _read_cache()
            if cached:
                return cached

    # 2. live fetch from Wikipedia (browser UA required, else 403)
    try:
        resp = requests.get(WIKI_URL, headers=_HEADERS, timeout=20)
        resp.raise_for_status()
        tables = pd.read_html(io.StringIO(resp.text), attrs={"id": "constituents"})
        df = tables[0]
        rows = []
        for _, r in df.iterrows():
            ticker = str(r["Symbol"]).strip().upper().replace(".", "-")
            if not ticker or ticker == "NAN":
                continue
            rows.append((
                ticker,
                str(r.get("Security", "")).strip(),
                str(r.get("GICS Sector", "")).strip(),
                str(r.get("GICS Sub-Industry", "")).strip(),
            ))
        if rows:
            try:
                CACHE_FILE.write_text(json.dumps(rows))
            except Exception as e:
                log.warning(f"Could not write S&P 500 cache: {e}")
            log.info(f"Fetched {len(rows)} S&P 500 constituents from Wikipedia")
            return rows
        log.warning("Wikipedia S&P 500 table parsed but produced no rows")
    except Exception as e:
        log.warning(f"Live S&P 500 fetch failed ({e}); falling back to cache/curated list")

    # 3. stale cache
    stale = _read_cache()
    if stale:
        log.info(f"Using stale S&P 500 cache ({len(stale)} names)")
        return stale

    # 4. curated offline fallback
    return _fallback_constituents()


_SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
_SP600_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"
SP1500_CACHE = Path(__file__).parent.parent / "cache" / "sp1500_constituents.json"


def _fetch_index(url: str) -> list[tuple]:
    """Fetch one Wikipedia index page → (ticker, name, sector, sub_industry) rows.
    Handles the column-name variants across the S&P 500/400/600 pages."""
    rows = []
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=20)
        resp.raise_for_status()
        df = pd.read_html(io.StringIO(resp.text), attrs={"id": "constituents"})[0]
        cols = {str(c).lower(): c for c in df.columns}
        sym = cols.get("symbol") or cols.get("ticker")
        nme = cols.get("security") or cols.get("company")
        sec = cols.get("gics sector")
        sub = cols.get("gics sub-industry")
        if not sym:
            return []
        for _, r in df.iterrows():
            tk = str(r[sym]).strip().upper().replace(".", "-")
            if not tk or tk == "NAN":
                continue
            rows.append((tk,
                         str(r.get(nme, "")).strip() if nme else tk,
                         str(r.get(sec, "")).strip() if sec else "",
                         str(r.get(sub, "")).strip() if sub else ""))
    except Exception as e:
        log.warning(f"Index fetch failed ({url}): {e}")
    return rows


def get_sp1500_constituents(max_age_hours: int = 24) -> list[tuple]:
    """S&P 1500 = S&P 500 + S&P 400 (mid) + S&P 600 (small). Deduped by ticker, cached 24h.
    Falls back to just the S&P 500 if the mid/small pages don't load — never empty."""
    if SP1500_CACHE.exists():
        if (time.time() - SP1500_CACHE.stat().st_mtime) / 3600 < max_age_hours:
            try:
                return [tuple(r) for r in json.loads(SP1500_CACHE.read_text())]
            except Exception:
                pass
    seen, rows = set(), []
    for r in get_sp500_constituents(max_age_hours):           # canonical 500 (own cache/fallback)
        t = tuple(r)
        if t[0] not in seen:
            seen.add(t[0]); rows.append(t)
    for url in (_SP400_URL, _SP600_URL):
        for r in _fetch_index(url):
            if r[0] not in seen:
                seen.add(r[0]); rows.append(r)
    if len(rows) > 700:                                       # got the extended set
        try:
            SP1500_CACHE.write_text(json.dumps(rows))
        except Exception:
            pass
        log.info(f"S&P 1500 universe: {len(rows)} names")
    else:
        log.warning(f"S&P 1500 fetch incomplete ({len(rows)}); using what we have")
    return rows


def get_sp500_tickers() -> list[str]:
    """Just the ticker symbols of the current S&P 500."""
    return [c[0] for c in get_sp500_constituents()]


def get_sp100_tickers() -> list[str]:
    """Smaller universe for faster scoring during dev."""
    return get_sp500_tickers()[:100]


def _fallback_constituents() -> list[tuple]:
    """Last-resort universe when offline: the curated list in data/universe.py."""
    try:
        from data.universe import SP500_CLEAN
        log.info(f"Using curated fallback universe ({len(SP500_CLEAN)} names)")
        return [tuple(r[:4]) for r in SP500_CLEAN]
    except Exception:
        return [
            ("AAPL",  "Apple Inc",    "Information Technology",   "Technology Hardware"),
            ("MSFT",  "Microsoft",    "Information Technology",   "Systems Software"),
            ("NVDA",  "NVIDIA",       "Information Technology",   "Semiconductors"),
            ("AMZN",  "Amazon",       "Consumer Discretionary",   "Internet Retail"),
            ("GOOGL", "Alphabet A",   "Communication Services",   "Interactive Media"),
        ]
