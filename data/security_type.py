"""
data/security_type.py — is this a STOCK or an ETF? (the label the terminal never had)

WHY (2026-08-01): funds need a stock/ETF label. That was right, and it explains a bug I had mislabelled the day before. DRAM and POW returned
HTTP 404 from Yahoo's fundamentals endpoint, and `earnings_risk.py` reported them as
**"NO DATA SOURCE — can surprise you."** That is a category error: an ETF has no earnings date
because **it has no earnings**. It is not a gap, and warning about it is crying wolf.

The deeper problem it exposed: **ETFs were being factor-scored as if they were companies.**
On 2026-07-31 DRAM carried composite **57.7** and POW **46.2**, with growth 50 / quality 50 /
revisions 50 — every fundamental factor sitting at the neutral placeholder because there is nothing
to measure. So a fund was ranked against real businesses on a number that was mostly padding. The
house rule is "missing = n/a, never a plausible default"; for a fund these factors are not missing,
they are **inapplicable**, which is worse — no amount of waiting will fill them in.

WHY ONE SIGNAL IS NOT ENOUGH: Yahoo reports **POW as quoteType EQUITY**. It is the VistaShares
Electrification Supercycle ETF (NYSE, launched 2025-10-28). Trusting `quoteType` alone would have
kept POW mislabelled forever, so classification combines several independent signals and reports
its confidence rather than pretending certainty:

  FUND EVIDENCE   quoteType == ETF/MUTUALFUND · legalType mentions a fund/trust · fundFamily,
                  netAssets, navPrice, fundInceptionDate present · issuer/fund keyword in the name
  EQUITY EVIDENCE quoteType == EQUITY corroborated by real company data — sector, industry,
                  trailingEps, sharesOutstanding, a business summary
  UNKNOWN         neither side corroborated. Reported as UNKNOWN, never silently defaulted to
                  stock, because defaulting to stock is exactly what produced DRAM's 57.7 grade.

MANUAL OVERRIDES exist because the source is demonstrably wrong (POW) and a human can correct it.
An override is recorded with `source='manual'` so it is never confused with detection.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

_DDL = """CREATE TABLE IF NOT EXISTS security_type(
    ticker TEXT PRIMARY KEY, sec_type TEXT, confidence TEXT,
    source TEXT, why TEXT, updated_at TEXT)"""

# Issuer / structure words that appear in fund names but essentially never in an operating
# company's legal name. Deliberately conservative — "Trust" alone is NOT here, because plenty of
# REITs and operating companies are trusts.
_FUND_WORDS = (
    " etf", "etf ", " fund", "index fund", " ucits", "exchange traded",
)
_ISSUERS = (
    "ishares", "spdr", "vanguard", "invesco", "proshares", "roundhill", "vistashares",
    "direxion", "global x", "wisdomtree", "first trust", "ark ", "schwab strategic",
    "janus henderson", "grayscale", "franklin", "amplify", "defiance", "tema ", "themes ",
)

REFRESH_DAYS = 30          # security type essentially never changes; re-check monthly
# EQUITY/ETF are the two he asked for. INDEX/FX/CRYPTO exist because Sentinel prices ^VIX, JPY=X
# and BTC-USD, and lumping those into "UNKNOWN" would imply a lookup could still resolve them.
TYPES = ("EQUITY", "ETF", "INDEX", "FX", "CRYPTO", "UNKNOWN")


def _conn():
    from database import get_conn
    return get_conn()


def classify(ticker: str, info: dict | None = None) -> dict:
    """Classify ONE ticker from Yahoo's info dict (fetched if not supplied).
    Returns {type, confidence, why[]} — never raises."""
    # Symbol shape settles the non-equity instruments without a network call. These are neither
    # stocks nor funds, and calling them UNKNOWN would imply we might learn better later.
    tk = (ticker or "").upper()
    if tk.startswith("^"):
        return {"type": "INDEX", "confidence": "high", "why": ["'^' prefix = index"]}
    if tk.endswith("=X"):
        return {"type": "FX", "confidence": "high", "why": ["'=X' suffix = currency pair"]}
    if tk.endswith("-USD"):
        return {"type": "CRYPTO", "confidence": "high", "why": ["'-USD' suffix = crypto pair"]}

    if info is None:
        try:
            import yfinance as yf
            info = yf.Ticker(ticker).info or {}
        except Exception as e:
            log.debug("security_type %s: %s", ticker, e)
            # A failed LOOKUP is not an ambiguous SECURITY. Say so, so a retry can fix it instead
            # of the ticker sitting mislabelled forever.
            return {"type": "UNKNOWN", "confidence": "none",
                    "why": [f"lookup failed ({type(e).__name__}) — retry, not ambiguous"]}
    info = info or {}
    name = (info.get("shortName") or info.get("longName") or "").lower()
    qt = (info.get("quoteType") or "").upper()
    legal = (info.get("legalType") or "").lower()

    fund, equity = [], []
    if qt in ("ETF", "MUTUALFUND"):
        fund.append(f"quoteType={qt}")
    if "exchange traded" in legal or "fund" in legal or "trust" in legal:
        fund.append(f"legalType={info.get('legalType')}")
    for k in ("fundFamily", "netAssets", "totalAssets", "navPrice", "fundInceptionDate"):
        if info.get(k) is not None:
            fund.append(f"has {k}")
    if any(w in name for w in _FUND_WORDS):
        fund.append("fund word in name")
    if any(i in name for i in _ISSUERS):
        fund.append("known fund issuer in name")

    if qt == "EQUITY":
        equity.append("quoteType=EQUITY")
    for k in ("sector", "industry", "trailingEps", "sharesOutstanding", "longBusinessSummary"):
        if info.get(k) is not None:
            equity.append(f"has {k}")

    # Corroboration, not vote-counting: quoteType is only worth something when the rest of the
    # record agrees with it. POW says EQUITY and carries NO company data at all.
    fund_strong = any(f.startswith(("quoteType=ETF", "quoteType=MUTUALFUND", "legalType"))
                      or f.startswith("has fund") or f.startswith("has net")
                      or f.startswith("has nav") or f.startswith("has total") for f in fund)
    equity_corroborated = len([e for e in equity if e != "quoteType=EQUITY"]) >= 1

    if fund_strong:
        return {"type": "ETF", "confidence": "high", "why": fund}
    if fund and not equity_corroborated:
        # the POW case: source says EQUITY but nothing backs it and the name is a fund's
        return {"type": "ETF", "confidence": "medium", "why": fund + ["no company data to back "
                                                                     "quoteType=EQUITY"]}
    if equity_corroborated:
        return {"type": "EQUITY", "confidence": "high" if len(equity) >= 3 else "medium",
                "why": equity}
    return {"type": "UNKNOWN", "confidence": "none",
            "why": ["no fund evidence and no company data — source has nothing"]}


def set_manual(ticker: str, sec_type: str, why: str = "manually set"):
    """Record a KNOWN type that detection gets wrong (Yahoo calls POW an EQUITY; it is an ETF).
    Marked source='manual' so it is never mistaken for a detected value."""
    tk = ticker.upper().strip()
    st = sec_type.upper().strip()
    if st not in TYPES:
        raise ValueError(f"sec_type must be one of {', '.join(TYPES)}")
    with _conn() as c:
        c.execute(_DDL)
        c.execute("INSERT OR REPLACE INTO security_type"
                  "(ticker,sec_type,confidence,source,why,updated_at) VALUES(?,?,?,?,?,?)",
                  (tk, st, "manual", "manual", why,
                   time.strftime("%Y-%m-%d")))
    return {"ticker": tk, "type": st}


def refresh(tickers, force=False):
    """Classify + cache. Skips anything already labelled unless `force` (type doesn't change).
    NEVER overwrites a manual override."""
    out = {t: [] for t in TYPES}
    with _conn() as c:
        c.execute(_DDL)
        # A previous UNKNOWN is NOT "known" — it usually means the lookup failed (rate limit),
        # and leaving it would freeze a real company as unclassified forever. Retry those.
        known = {r["ticker"]: r["source"] for r in c.execute(
            "SELECT ticker, source FROM security_type WHERE sec_type != 'UNKNOWN'")}
        _universe = {r["ticker"] for r in c.execute("SELECT ticker FROM universe")}
    today = time.strftime("%Y-%m-%d")
    for tk in tickers:
        tk = (tk or "").upper().strip()
        if not tk:
            continue
        if not force and tk in known:
            continue
        if known.get(tk) == "manual":
            continue                     # a manual label outranks detection, always
        r = classify(tk)
        # Yahoo rate-limits, and a failed lookup was leaving real S&P constituents (BK, CTRA,
        # HOLX, LANC, SEE, SEM...) sitting as UNKNOWN. Index membership is a local signal we
        # already trust: the S&P 1500 contains operating companies, not funds. Use it rather than
        # hammering the API or leaving the label blank.
        if r["type"] == "UNKNOWN" and tk in _universe:
            r = {"type": "EQUITY", "confidence": "medium",
                 "why": ["S&P 1500 constituent (index membership; Yahoo lookup unavailable)"]}
            src = "universe"
        else:
            src = "yahoo"
        out[r["type"]].append(tk)
        try:
            with _conn() as c:
                c.execute(_DDL)
                c.execute("INSERT OR REPLACE INTO security_type"
                          "(ticker,sec_type,confidence,source,why,updated_at) VALUES(?,?,?,?,?,?)",
                          (tk, r["type"], r["confidence"], src,
                           "; ".join(r["why"])[:300], today))
        except Exception as e:
            log.warning("security_type store %s: %s", tk, e)
    log.info("security_type: %d ETF, %d equity, %d unknown newly classified",
             len(out["ETF"]), len(out["EQUITY"]), len(out["UNKNOWN"]))
    if out["UNKNOWN"]:
        log.info("security_type: UNKNOWN (not assumed to be stocks): %s",
                 ", ".join(out["UNKNOWN"][:12]))
    return out


_cache = {}


def get_type(ticker: str) -> str:
    """'ETF' | 'EQUITY' | 'UNKNOWN'. Unlabelled returns UNKNOWN — never assumed to be a stock."""
    tk = (ticker or "").upper().strip()
    if tk in _cache:
        return _cache[tk]
    try:
        with _conn() as c:
            c.execute(_DDL)
            r = c.execute("SELECT sec_type FROM security_type WHERE ticker=?", (tk,)).fetchone()
        v = r["sec_type"] if r else "UNKNOWN"
    except Exception:
        v = "UNKNOWN"
    _cache[tk] = v
    return v


def is_etf(ticker: str) -> bool:
    return get_type(ticker) == "ETF"


def all_types() -> dict:
    try:
        with _conn() as c:
            c.execute(_DDL)
            return {r["ticker"]: r["sec_type"] for r in
                    c.execute("SELECT ticker, sec_type FROM security_type")}
    except Exception:
        return {}


if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = [a.upper() for a in sys.argv[1:]]
    if args:
        for t in args:
            r = classify(t)
            print(f"{t:<6} {r['type']:<8} ({r['confidence']})  {'; '.join(r['why'])[:110]}")
    else:
        with _conn() as c:
            c.execute(_DDL)
            rows = list(c.execute("SELECT * FROM security_type ORDER BY sec_type, ticker"))
        print(f"{len(rows)} labelled")
        for r in rows:
            print(f"  {r['ticker']:<6} {r['sec_type']:<8} {r['confidence']:<8} {r['source']}")
