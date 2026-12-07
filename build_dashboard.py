"""
build_dashboard.py — generate the instant Jarvis dashboard.

Reads the live DB (via the jarvis_mcp data layer the /jarvis advisor uses), bakes
one JSON payload, and writes a single self-contained HTML file:
    output/jarvis_dashboard.html

No server, framework, internet, or build step — double-click the file (or its desktop
shortcut) and it opens instantly. The daily auto-refresh re-runs this so it's current.

Every shown ticker carries a full detail bundle (factors, valuation, price chart,
score history, description) so clicking a row opens a drill-down instantly.

Run manually:  python build_dashboard.py
"""
import os
import sys
import json
import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

# This module calls log.warning() in 13 places but never defined `log` — so every one of
# those handlers raised NameError INSIDE an except block, converting a soft "this tab is
# unavailable" into a hard build failure. Latent since the handlers were written; it only
# surfaced 2026-08-09 when market_brief.full() first raised. Caught by the build, not by a user.
log = logging.getLogger("build_dashboard")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

import jarvis_mcp as J
from database import get_conn, get_latest_score_date

OUT = ROOT / "output" / "jarvis_dashboard.html"
OUT.parent.mkdir(parents=True, exist_ok=True)
INFO_CACHE = ROOT / "cache" / "info_extras.json"
NEWS_CACHE = ROOT / "cache" / "news_cache.json"

SECTOR_PALETTE = ['#5b9dff', '#a78bfa', '#34d399', '#fbbf24', '#fb7185', '#38bdf8',
                  '#f97316', '#c084fc', '#2dd4bf', '#facc15', '#94a3b8']
_FK = ("f_momentum", "f_value", "f_quality", "f_growth",
       "f_revisions", "f_short", "f_insider", "f_institutional", "f_sentiment")
DEPOSIT_JUMP = 0.18   # a >18% single-step equity jump = a deposit / position add, not return


def _series(ticker, n=30):
    if not ticker:
        return []
    try:
        with get_conn() as c:
            rows = c.execute("SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
                             (ticker, n)).fetchall()
        return [round(float(r["close"]), 2) for r in reversed(rows)]
    except Exception:
        return []


def _last_closes(tickers):
    """Latest daily close per ticker, with the date it belongs to.

    `fundamentals.current_price` is written by the WEEKLY fundamentals fetch, so it can be up
    to a week stale while the header says "as of <today>". That put two different prices for
    the same ticker on one page (DAVE $316.19 on Top Longs vs a $334.57 close in the alert)
    and priced the action panel's entry zones off a days-old bar. daily_prices is the same
    feed the holdings table and the level monitor already use — everything reads it now.
    """
    if not tickers:
        return {}
    try:
        ph = ",".join("?" * len(tickers))
        with get_conn() as c:
            rows = c.execute(
                f"""SELECT p.ticker, p.close, p.date FROM daily_prices p
                    JOIN (SELECT ticker, MAX(date) d FROM daily_prices
                          WHERE ticker IN ({ph}) GROUP BY ticker) m
                      ON p.ticker = m.ticker AND p.date = m.d""",
                list(tickers),
            ).fetchall()
        return {r["ticker"]: (float(r["close"]), r["date"]) for r in rows if r["close"] is not None}
    except Exception:
        return {}


def _score_hist(ticker):
    try:
        with get_conn() as c:
            rows = c.execute("SELECT date,composite FROM factor_scores WHERE ticker=? ORDER BY date",
                             (ticker,)).fetchall()
        return [round(float(r["composite"]), 1) for r in rows]
    except Exception:
        return []


def _regime():
    try:
        from factors.regime_weights import get_weights
        _, regime = get_weights()
        return regime
    except Exception:
        return "Normal"


def _names():
    try:
        with get_conn() as c:
            return {r["ticker"]: (r["name"] or r["ticker"])
                    for r in c.execute("SELECT ticker,name FROM universe").fetchall()}
    except Exception:
        return {}


def _info_extras(tickers):
    """Yahoo .info extras (description + the residual fields SEC can't carry: analyst
    target, forward EPS, short interest, beta, rating) for the shown tickers — fetched
    once and cached, so clicking a ticker shows them filled in, not blank."""
    cache = {}
    try:
        cache = json.loads(INFO_CACHE.read_text(encoding="utf-8"))
    except Exception:
        pass
    # re-fetch entries that predate the 'sector' field so off-index names get categorised
    missing = [t for t in tickers if t and (t not in cache or "sector" not in cache.get(t, {}))]
    if missing:
        try:
            from data.yf_client import fetch_info
            from concurrent.futures import ThreadPoolExecutor

            def f(t):
                try:
                    i = fetch_info(t) or {}
                    return t, {
                        "desc": (i.get("longBusinessSummary") or "")[:600],
                        "target": i.get("targetMeanPrice") or 0,
                        "fwd_eps": i.get("forwardEps") or 0,
                        "short": i.get("shortPercentOfFloat") or 0,
                        "beta": i.get("beta") or 0,
                        "pe": i.get("trailingPE") or 0,
                        "rating": i.get("recommendationMean") or 0,
                        "sector": i.get("sector") or "",
                    }
                except Exception:
                    return t, {}
            with ThreadPoolExecutor(max_workers=8) as ex:
                for t, d in ex.map(f, missing):
                    cache[t] = d
            INFO_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        except Exception:
            pass
    return cache


import re as _re

def _news_relevant(ticker, name, title, summary):
    """Yahoo .news often returns cross-listed / sector-adjacent junk (Nucor's feed showing
    ArcelorMittal/BASF). Keep an item only if it actually mentions the ticker or the company."""
    text = f"{title} {summary}"
    if _re.search(r'\b' + _re.escape(ticker) + r'\b', text, _re.I):
        return True
    key = _re.sub(r'[^A-Za-z ].*$', '', (name or '')).strip().split(" ")[0]  # first name word
    return len(key) >= 3 and key.lower() in text.lower()


def _news(tickers, names=None):
    """Recent headlines per ticker (only ones actually about the stock), baked into the
    drill-down so news shows offline. Cached by day (NEWS_CACHE)."""
    names = names or {}
    cache = {}
    try:
        cache = json.loads(NEWS_CACHE.read_text(encoding="utf-8"))
    except Exception:
        pass
    today = datetime.now().strftime("%Y-%m-%d")
    # re-fetch entries cached before the relevance filter existed (marked with 'filt')
    missing = [t for t in tickers if t and (cache.get(t, {}).get("day") != today or not cache.get(t, {}).get("filt"))]
    if missing:
        try:
            from data.yf_client import fetch_news
            from concurrent.futures import ThreadPoolExecutor

            def f(t):
                items = []
                try:
                    for a in (fetch_news(t, limit=8) or []):
                        c = a.get("content") or {}
                        url = ((c.get("canonicalUrl") or {}).get("url")
                               or (c.get("clickThroughUrl") or {}).get("url") or "")
                        title = c.get("title") or ""
                        summary = (c.get("summary") or "")[:220]
                        if not title or not _news_relevant(t, names.get(t, t), title, summary):
                            continue
                        items.append({
                            "title": title[:160],
                            "pub": (c.get("provider") or {}).get("displayName") or "",
                            "date": (c.get("pubDate") or "")[:10],
                            "url": url,
                            "summary": summary,
                        })
                        if len(items) >= 4:
                            break
                except Exception:
                    pass
                return t, {"day": today, "filt": 1, "items": items}
            from data.yf_client import take_rss_skipped
            take_rss_skipped()
            with ThreadPoolExecutor(max_workers=8) as ex:
                got = list(ex.map(f, missing))
            # a name the news breaker skipped got NO request: don't cache it as "no news today",
            # so the next build asks again (2026-11-13 review: the tape stayed blank all day)
            skipped = take_rss_skipped()
            for t, d in got:
                if t not in skipped:
                    cache[t] = d
            NEWS_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        except Exception:
            pass
    return {t: (cache.get(t, {}) or {}).get("items", []) for t in tickers}


def _superinvestors(tickers):
    """Which tracked 13F superinvestors hold each ticker, + their latest action."""
    if not tickers:
        return {}
    out = {}
    try:
        ph = ",".join("?" * len(tickers))
        with get_conn() as c:
            rows = c.execute(
                f"SELECT ticker, fund_name, change_shares, prev_shares, pct_portfolio "
                f"FROM institutional_holdings WHERE ticker IN ({ph})", list(tickers)
            ).fetchall()
        for r in rows:
            d = out.setdefault(r["ticker"], {"n": 0, "holders": []})
            d["n"] += 1
            ch = r["change_shares"] or 0
            prev = r["prev_shares"] or 0
            act = "NEW" if (prev == 0 and ch > 0) else ("ADD" if ch > 0 else ("TRIM" if ch < 0 else "HOLD"))
            d["holders"].append({"fund": r["fund_name"], "act": act, "pct": r["pct_portfolio"] or 0})
        for d in out.values():
            d["holders"].sort(key=lambda h: -h["pct"])
    except Exception:
        pass
    return out


def _spy_series():
    """All SPY closes as a sorted list of (date, close) — loaded once and reused for every
    alpha-vs-SPY computation (don't hit the DB per ticker)."""
    try:
        with get_conn() as c:
            rows = c.execute("SELECT date, close FROM daily_prices WHERE ticker='SPY' "
                             "ORDER BY date").fetchall()
        return [(r["date"], float(r["close"])) for r in rows if r["close"] is not None]
    except Exception:
        return []


def _spy_price_on_or_after(spy, d0):
    """First SPY close on or after date d0. None if d0 is past the end of our SPY history."""
    for d, px in spy:
        if d >= d0:
            return px
    return None


def _spy_price_on_or_before(spy, d1):
    """Last SPY close on or before date d1 — walk from the end (spy is date-ascending)."""
    px = None
    for d, p in spy:
        if d > d1:
            break
        px = p
    return px


def _spy_return(spy, d0, d1):
    """SPY's % return from d0 to d1 (inclusive window), or None if either end is missing —
    never fake a 0% when the benchmark data doesn't cover the window."""
    if not spy or not d0 or not d1:
        return None
    p0 = _spy_price_on_or_after(spy, d0)
    p1 = _spy_price_on_or_before(spy, d1)
    if not p0 or not p1:
        return None
    return (p1 - p0) / p0 * 100


def _verdicts():
    """Jarvis's persisted researched calls + how each has done since the call.
    'since' = (current close − price-at-call) / price-at-call. Guards against a STALE current
    price: if a name dropped out of the price feed (delisted / no longer in the universe) its
    last close can be days old — we flag that so the since-call number isn't read as live.
    'alpha' = since − SPY's return over the SAME window — did the call actually beat the
    market, or did it just ride a rising tape? None (not 0) when SPY data doesn't cover it."""
    try:
        import verdicts as V
        vs = V.all_verdicts()
    except Exception:
        return {}
    # majority market date, NOT MAX(date) — a stray intraday row (e.g. ^VIX fetched
    # mid-market) would otherwise flag the entire book stale and blank the scorecard
    from database import get_latest_market_date
    latest_mkt = get_latest_market_date()
    spy = _spy_series()
    out = {}
    for tk, v in vs.items():
        try:
            with get_conn() as c:
                r = c.execute("SELECT close, date FROM daily_prices WHERE ticker=? "
                              "ORDER BY date DESC LIMIT 1", (tk,)).fetchone()
        except Exception:
            r = None
        cur = round(float(r["close"]), 2) if (r and r["close"] is not None) else None
        pdate = r["date"] if r else None
        pac = v.get("price_at_call")
        since = ((cur - pac) / pac * 100) if (cur and pac) else None
        # price feed went stale for this name -> its since-call is no longer current
        stale = bool(pdate and latest_mkt and pdate < latest_mkt)
        first_seen = v.get("first_seen") or v.get("date")
        spy_since = _spy_return(spy, first_seen, pdate) if (since is not None and not stale) else None
        since_r = round(since, 1) if since is not None else None
        spy_since_r = round(spy_since, 1) if spy_since is not None else None
        # derive alpha from the ROUNDED since/spy_since (the numbers actually shown) so a user
        # subtracting the two displayed columns by hand always matches the "vs SPY" column.
        alpha = round(since_r - spy_since_r, 1) if (since_r is not None and spy_since_r is not None) else None
        # Days held is a FIRST-CLASS stat as of 2026-08-09. The measured gap between what this
        # system surfaces and what actually multiplies was not stock selection — it was the
        # clock: closed calls ran a median of 14 DAYS (mean 18, longest 48, none past 90) while
        # the names that did >=5x in this database took 3.2 YEARS. An alpha column with no
        # holding-period column next to it hides the single most decisive variable.
        days_held = None
        if first_seen:
            try:
                from datetime import date as _d
                _end = str(pdate)[:10] if pdate else _d.today().isoformat()
                # A call made today is measured against the last CLOSE, which can be several days
                # back over a holiday weekend — never render that as a negative holding period.
                days_held = max(0, (_d.fromisoformat(_end) - _d.fromisoformat(str(first_seen)[:10])).days)
            except Exception:
                days_held = None
        out[tk] = {**v, "price": cur, "price_date": pdate, "stale_price": stale,
                   "since": since_r, "spy_since": spy_since_r, "alpha": alpha,
                   "days_held": days_held}
    return out


def _median_days(calls):
    """Median days-held across live calls. None (not 0) when nothing is measurable —
    a missing clock must never render as 'held 0 days'."""
    ds = sorted(v["days_held"] for v in calls if v.get("days_held") is not None)
    if not ds:
        return None
    n = len(ds)
    return ds[n // 2] if n % 2 else round((ds[n // 2 - 1] + ds[n // 2]) / 2)


def _closed_calls():
    """The learning ledger: every call that has CHANGED (verdicts.py archives the old call to
    cache/verdicts_history.json the moment its call value changes). Computes each entry's real
    return, its return vs SPY over the SAME window, and how long it was held — the honest
    post-mortem on what actually worked."""
    try:
        import verdicts as V
        hist = V.history()
    except Exception:
        return []
    if not hist:
        return []
    spy = _spy_series()
    out = []
    for e in hist:
        pac = e.get("price_at_call")
        pclose = e.get("price_at_close")
        ret = None
        if pac and pclose:
            raw = (pclose - pac) / pac * 100
            # A bearish call EARNS when the price falls, so EXIT is signed like SHORT (2026-09-08).
            # Unsigned, the ledger listed a failed exit as its best call ever: a name exited
            # that then rose ~24% showed as the best closed call. Green for
            # being wrong is the exact flattery this ledger exists to prevent.
            ret = round(-raw if e.get("call") in ("SHORT", "EXIT") else raw, 1)
        first_seen = e.get("first_seen")
        closed = e.get("closed_date")
        spy_ret = _spy_return(spy, first_seen, closed) if (first_seen and closed) else None
        spy_ret_r = round(spy_ret, 1) if spy_ret is not None else None
        alpha = round(ret - spy_ret_r, 1) if (ret is not None and spy_ret_r is not None) else None
        days_held = None
        if first_seen and closed:
            try:
                from datetime import date as _date
                days_held = (_date.fromisoformat(closed) - _date.fromisoformat(first_seen)).days
            except Exception:
                days_held = None
        out.append({**e, "ret_pct": ret, "spy_ret": spy_ret_r, "alpha": alpha, "days_held": days_held})
    return sorted(out, key=lambda x: x.get("closed_date", ""), reverse=True)


EARN_MCAP_MIN = 100e9  # earnings rows below this market cap are noise unless the name is his


def _earnings(names, held):
    """Earnings dates: upcoming + only the LAST WEEK of reports (older ones are noise).
    Grade is attached straight from factor_scores (not the limited `details` set) so every
    scored name shows its grade.
    Big-player filter (2026-07-09, the owner's ask): the full S&P 1500 forward calendar buried
    the real catalysts under hundreds of small-cap reports nobody trades on. Keep a row only
    if the name can move market sentiment (mcap >= EARN_MCAP_MIN) OR it's HIS name (held, or
    carries an active non-AVOID Jarvis call). Missing market cap counts as small — this is a
    display filter, not a scored number, and his names are exempt regardless."""
    from datetime import date as _date, timedelta as _td
    # Useful window only: last week of reports + the next ~4 weeks of upcoming dates.
    # (No upper bound would dump the entire forward calendar for the whole universe — 100s of rows.)
    lo = (_date.today() - _td(days=7)).isoformat()
    hi = (_date.today() + _td(days=14)).isoformat()
    d = get_latest_score_date()
    try:
        with get_conn() as c:
            rows = c.execute(
                "SELECT ticker,earnings_date,estimate_eps,actual_eps,surprise_pct "
                "FROM earnings_calendar WHERE earnings_date IS NOT NULL "
                "AND earnings_date >= ? AND earnings_date <= ? "
                "ORDER BY earnings_date", (lo, hi)
            ).fetchall()
            grades, mcaps = {}, {}
            if rows:
                tks = [r["ticker"] for r in rows]
                ph = ",".join("?" * len(tks))
                mcaps = {m["ticker"]: m["market_cap"] for m in c.execute(
                    f"SELECT ticker,market_cap FROM fundamentals WHERE period='latest' "
                    f"AND ticker IN ({ph})", tks).fetchall()}
                if d:
                    grades = {g["ticker"]: g["composite"] for g in c.execute(
                        f"SELECT ticker,composite FROM factor_scores WHERE date=? AND ticker IN ({ph})",
                        [d] + tks).fetchall()}
    except Exception:
        return []
    try:
        import verdicts as V
        called = {t for t, v in V.all_verdicts().items()
                  if ((v.get("call") or "").upper() != "AVOID")}
    except Exception:
        called = set()
    out = []
    for r in rows:
        tk = r["ticker"]
        mc = mcaps.get(tk)
        if tk not in held and tk not in called and not (mc and mc >= EARN_MCAP_MIN):
            continue
        out.append({
            "kind": "EARNINGS", "importance": "med",
            "ticker": tk, "name": names.get(tk, tk), "date": r["earnings_date"],
            "est": r["estimate_eps"], "act": r["actual_eps"], "surp": r["surprise_pct"],
            "grade": grades.get(tk), "owned": tk in held, "mcap": mc,
        })
    # merge in the macro catalysts (FOMC / CPI / jobs ... — verified dates, data/events.py)
    try:
        from data.events import get_events
        for e in get_events(lo=lo, hi=(_date.today() + _td(days=45)).isoformat()):
            out.append({"kind": e["kind"], "importance": e["importance"],
                        "ticker": None, "name": e["title"], "date": e["date"],
                        "est": None, "act": None, "surp": None,
                        "grade": None, "owned": False, "note": e.get("note", "")})
    except Exception:
        pass
    out.sort(key=lambda x: x["date"])
    return out


_FLABEL = {
    "momentum": "price momentum", "growth": "growth", "revisions": "analyst revisions",
    "quality": "quality", "value": "valuation", "institutional": "smart-money 13F",
    "short": "short pressure", "sentiment": "news tone", "insider": "insider activity",
}


def _why(factors, weights):
    """Plain-English score attribution: which factors actually push this name's composite
    up or down, using the LIVE regime-conditional weights (weight x distance from neutral).
    Neutral/missing factors are skipped — no signal is not a driver, and nothing is faked."""
    parts = []
    for k, v in (factors or {}).items():
        w = (weights or {}).get(k)
        if v is None or not w:
            continue
        parts.append((k, v, (v - 50) * w))
    if not parts:
        return ""
    ups = sorted((p for p in parts if p[2] > 1), key=lambda p: -p[2])[:3]
    downs = sorted((p for p in parts if p[2] < -1), key=lambda p: p[2])[:2]
    frag = lambda items: ", ".join(f"{_FLABEL.get(k, k)} ({round(v)})" for k, v, _ in items)
    if not ups and not downs:
        return "Score sits near neutral — no factor gives a strong signal either way right now."
    bits = []
    if ups:
        bits.append("lifted mainly by " + frag(ups))
    if downs:
        bits.append("dragged by " + frag(downs))
    return "Score " + ", ".join(bits) + "."


def _fund_trends(tickers):
    """Annual revenue / net-margin / FCF series per ticker (fundamental_history, ~6yr) —
    the 'is growth durable?' read behind each snapshot. Empty until a name's weekly SEC
    fetch has run; the drill-down simply omits the block (missing = absent, never faked)."""
    out = {}
    try:
        ph = ",".join("?" * len(tickers))
        with get_conn() as c:
            rows = c.execute(
                f"SELECT ticker, fiscal_end, revenue, net_income, cfo, capex "
                f"FROM fundamental_history WHERE ticker IN ({ph}) ORDER BY fiscal_end",
                list(tickers)).fetchall()
        for r in rows:
            fcf = (r["cfo"] - (r["capex"] or 0)) if r["cfo"] is not None else None
            nm = (r["net_income"] / r["revenue"] * 100) if (r["net_income"] is not None
                                                            and r["revenue"]) else None
            out.setdefault(r["ticker"], []).append({
                "y": (r["fiscal_end"] or "")[:4], "rev": r["revenue"],
                "nm": round(nm, 1) if nm is not None else None,
                "fcf": round(fcf) if fcf is not None else None})
    except Exception as e:
        log.debug("fund trends: %s", e)
    return out


def _details(tickers, held, names, extras, news=None):
    d = get_latest_score_date()
    if not d or not tickers:
        return {}
    news = news or {}
    out = {}
    trends = _fund_trends(list(tickers))
    try:
        from factors.regime_weights import get_weights
        wts, _ = get_weights()
    except Exception:
        wts = {}
    try:
        ph = ",".join("?" * len(tickers))
        with get_conn() as c:
            rows = c.execute(
                f"""SELECT fs.ticker, fs.composite, fs.long_short_flag, fs.sector, fs.piotroski, fs.altman_z,
                    fs.f_momentum,fs.f_value,fs.f_quality,fs.f_growth,fs.f_revisions,fs.f_short,fs.f_insider,fs.f_institutional,fs.f_sentiment,
                    fu.pe_ratio,fu.pb_ratio,fu.ev_ebitda,fu.target_price,fu.beta,fu.short_pct_float,fu.debt_to_equity,
                    fu.gross_margin,fu.revenue_growth_yoy,fu.analyst_rating,fu.forward_eps,fu.current_price
                    FROM factor_scores fs LEFT JOIN fundamentals fu ON fs.ticker=fu.ticker
                    WHERE fs.date=? AND fs.ticker IN ({ph})""",
                [d] + list(tickers),
            ).fetchall()
        closes = _last_closes(list(tickers))
        for r in rows:
            r = dict(r)
            tk = r["ticker"]
            ex = extras.get(tk, {}) or {}
            # daily close first; the weekly fundamentals snapshot is only a fallback.
            px = closes.get(tk)
            price = (px[0] if px else None) or r.get("current_price") or 0
            tgt = ex.get("target") or r.get("target_price") or 0          # Yahoo residual; DB has 0
            feps = ex.get("fwd_eps") or r.get("forward_eps") or 0
            short = ex.get("short") or r.get("short_pct_float") or 0
            beta = r.get("beta") or ex.get("beta") or None   # prefer OUR Blume-adjusted DB beta
            pe = r.get("pe_ratio") or ex.get("pe") or None               # (matches the risk engine)
            rating = ex.get("rating") or r.get("analyst_rating") or None
            out[tk] = {
                "ticker": tk, "name": names.get(tk, tk), "grade": r.get("composite"),
                "signal": r.get("long_short_flag"), "sector": r.get("sector") or "—",
                "owned": tk in held,
                "factors": {k.replace("f_", ""): r.get(k) for k in _FK},
                "m": {
                    "pe": pe, "pb": r.get("pb_ratio"), "ev": r.get("ev_ebitda"),
                    "target": tgt or None,
                    "upside": ((tgt - price) / price * 100) if (tgt and price) else None,
                    "fpe": (price / feps) if (feps and feps > 0 and price) else None,
                    "beta": beta, "short": short or None,
                    "de": r.get("debt_to_equity"), "gm": r.get("gross_margin"),
                    "revg": r.get("revenue_growth_yoy"), "pio": r.get("piotroski"),
                    "az": r.get("altman_z"), "rating": rating, "price": price,
                    "price_date": px[1] if px else None,
                },
                "chart": _series(tk, 120),
                "shist": _score_hist(tk),
                "desc": ex.get("desc", ""),
                "news": news.get(tk, []),
                "why": _why({k.replace("f_", ""): r.get(k) for k in _FK}, wts),
                "fhist": trends.get(tk) or [],
            }
    except Exception:
        pass
    return out


def _ideas(order, n, held):
    # A name's GRADE is just the screen. The real conviction lives in the verdict store, so
    # attach it to every idea row and HIDE confirmed traps (AVOID) entirely — never surface
    # a name we've already researched and rejected. Tag a trap with: verdicts.py set TK AVOID.
    try:
        import verdicts as V
        vmap = V.all_verdicts()
    except Exception:
        vmap = {}
    avoid = {t for t, v in vmap.items() if v.get("call") == "AVOID"}
    out = []
    for r in J._ranked(order, min(60, n + 25)):
        if not isinstance(r, dict) or "error" in r or not r.get("ticker"):
            continue
        tk = r["ticker"]
        if tk in avoid:            # confirmed score trap → invisible, backfill from deeper
            continue
        v = vmap.get(tk) or {}
        out.append({
            "ticker": tk, "name": r.get("name") or tk, "grade": r.get("composite"),
            "sector": r.get("sector") or "—", "signal": r.get("long_short_flag"),
            "owned": tk in held,
            "call": v.get("call"), "conviction": v.get("conviction"),
            "factors": {k.replace("f_", ""): r.get(k) for k in _FK},
            "spark": _series(tk, 30),
        })
        if len(out) >= n:
            break
    # Float the vetted ideas to the top so the real call leads, not the raw score:
    # LONGS → researched BUYs first; PUTS → researched SHORTs first. Unvetted screen names
    # sit in the middle; WATCH/HOLD ("not now") sink to the bottom.
    if order == "DESC":   # longs: BUY leads, higher grade first within tier
        tier = {"BUY": 0, None: 1}
        out.sort(key=lambda s: (tier.get(s["call"], 2), -(s["grade"] or 0)))
    else:                 # puts: SHORT leads, lower grade (weaker = better short) first
        tier = {"SHORT": 0, None: 1}
        out.sort(key=lambda s: (tier.get(s["call"], 2), (s["grade"] or 0)))
    return out


# A theme older than this without being re-confirmed by a /jarvis-themes run is labelled STALE.
# ~6 weeks: long enough that a real multi-year theme isn't nagged every fortnight, short enough
# that "EARLY MOMENTUM · discovered 2026-06-08" can't keep implying "early" 68 days later.
THEME_STALE_DAYS = 45


def _themes():
    try:
        import themes_lib
        lib = themes_lib.load()
    except Exception:
        lib = {"themes": {}, "updated_at": None}
    today = datetime.now().date()

    def _new(d):
        try:
            return (today - datetime.strptime(str(d), "%Y-%m-%d").date()).days <= 7
        except Exception:
            return False

    def _age(d):
        """Days since the theme was last CONFIRMED by a discovery run — not since it was born."""
        try:
            return (today - datetime.strptime(str(d), "%Y-%m-%d").date()).days
        except Exception:
            return None

    # Fold same-theme-different-spelling entries before display. Cheap, and it means a library
    # that has drifted still reads as one theme per idea even before the next /jarvis-themes run.
    try:
        import themes_lib as _TL
        lib = _TL.consolidate(lib)
    except Exception:
        pass

    out = []
    for th in lib.get("themes", {}).values():
        names = [{"ticker": n["ticker"], "reason": (n.get("reason") or "")[:200],
                  "moat": (n.get("moat") or "")[:160], "new": _new(n.get("first_seen", ""))}
                 for n in th.get("names", {}).values()]
        age = _age(th.get("last_seen") or th.get("first_seen"))
        out.append({
            "name": th.get("name"), "phase": th.get("phase") or "",
            "thesis": (th.get("thesis") or "")[:400], "macro": (th.get("macro") or "")[:240],
            "first_seen": th.get("first_seen"), "last_seen": th.get("last_seen"),
            "new": _new(th.get("first_seen", "")), "names": names,
            # A theme is a time-sensitive claim ("early", "accumulation"). Left unstamped, a
            # 68-day-old "EARLY MOMENTUM" tag reads as current. THEME_STALE_DAYS is the line.
            "age_days": age, "stale": bool(age is not None and age > THEME_STALE_DAYS),
        })
    out.sort(key=lambda t: (t.get("last_seen") or "", len(t["names"])), reverse=True)
    return out, lib.get("updated_at")


_MACRO_KEY = _re.compile(r'\b(fed|fomc|rate[s]?|inflation|cpi|pce|powell|warsh|treasur|yield|tariff'
                         r'|jobs report|payroll|unemployment|recession|sell-?off|correction|s&p|nasdaq'
                         r'|stock market|bond|dollar|liquidity)\b', _re.I)
# ETF-product marketing noise that sneaks past the macro filter (fee comparisons, product pitches)
_MACRO_JUNK = _re.compile(r'\b(expense ratio|fee could cost|dividend trap|covered.?call etf'
                          r'|best etf|etf to buy|vs\.? (spy|voo|qqq))\b', _re.I)

def _market_news(limit=5):
    """Market-level headlines for the main dashboard (Fed speak, inflation, tape-movers) —
    pulled from the index ETFs' news feeds (SPY/QQQ/DIA), filtered to macro-relevant items.
    Day-cached alongside ticker news. This is where a 'Warsh: prices too high' lands."""
    today = datetime.now().strftime("%Y-%m-%d")
    cache = {}
    try:
        cache = json.loads(NEWS_CACHE.read_text(encoding="utf-8"))
    except Exception:
        pass
    hit = cache.get("_MARKET", {})
    if hit.get("day") == today:
        return hit.get("items", [])
    items, seen = [], set()
    try:
        from data.yf_client import fetch_news, take_rss_skipped
        take_rss_skipped()
        for etf in ("SPY", "QQQ", "DIA"):
            for a in (fetch_news(etf, limit=10) or []):
                c = a.get("content") or {}
                title = (c.get("title") or "")[:170]
                summary = (c.get("summary") or "")[:220]
                blob = f"{title} {summary}"
                if not title or title in seen or not _MACRO_KEY.search(blob) or _MACRO_JUNK.search(blob):
                    continue
                seen.add(title)
                items.append({"title": title,
                              "pub": (c.get("provider") or {}).get("displayName") or "",
                              "date": (c.get("pubDate") or "")[:10],
                              "url": ((c.get("canonicalUrl") or {}).get("url")
                                      or (c.get("clickThroughUrl") or {}).get("url") or ""),
                              "summary": summary})
        items.sort(key=lambda x: x.get("date") or "", reverse=True)
        items = items[:limit]
        if not take_rss_skipped():       # a breaker-skipped feed is not "no macro news today"
            cache["_MARKET"] = {"day": today, "items": items}
            NEWS_CACHE.write_text(json.dumps(cache), encoding="utf-8")
    except Exception:
        pass
    return items


def _book_curve(holds, days=120):
    """Detailed daily value of the CURRENT book = Σ(shares × close) per day, from our own
    daily_prices — a smooth, accurate mark-to-market (fixed shares → no deposit spikes)."""
    from datetime import date as _date, timedelta as _td
    shares = {h["ticker"]: (h.get("shares") or 0) for h in holds
              if h.get("ticker") and (h.get("shares") or 0) > 0}
    tks = list(shares)
    if not tks:
        return []
    from collections import defaultdict
    byd = defaultdict(dict)
    try:
        with get_conn() as c:
            ph = ",".join("?" * len(tks))
            cutoff = (_date.today() - _td(days=days)).isoformat()
            for r in c.execute(f"SELECT ticker,date,close FROM daily_prices "
                               f"WHERE ticker IN ({ph}) AND date>=? ORDER BY date",
                               [*tks, cutoff]):
                if r["close"] is not None:
                    byd[r["date"]][r["ticker"]] = float(r["close"])
    except Exception:
        return []
    out = []
    for d0 in sorted(byd):
        px = byd[d0]
        if all(t in px for t in tks):   # only dates with a complete book (no phantom dips)
            out.append({"date": d0, "equity": round(sum(shares[t] * px[t] for t in tks), 2)})
    return out


def _book_sync():
    """When were the Robinhood POSITIONS last synced? Market data auto-refreshes daily, but
    holdings (which names / share counts) only update on a manual MCP sync — so surface the age
    loudly: a buy/sell won't show until re-synced. Returns {date, days_ago}."""
    from datetime import date as _date
    try:
        pj = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8"))
        s = pj.get("synced_at") if isinstance(pj, dict) else None
        days = (_date.today() - _date.fromisoformat(s)).days if s else None
        return {"date": s, "days_ago": days}
    except Exception:
        return {"date": None, "days_ago": None}


def _level_alerts():
    """Currently-active stop/target/buy-zone events (written by monitor.py on the daily
    refresh), CROSS-CHECKED against the live verdict store at build time. level_state.json
    is only rewritten when the monitor runs, so between runs it can hold events for calls
    that were closed meanwhile (PENG 2026-07-11: sold + call closed, banner still said
    'take profit'). An event with no matching OPEN call must never reach the banner —
    stale advice about a finished position is exactly the kind of lie this dashboard
    exists to prevent."""
    try:
        p = ROOT / "cache" / "level_state.json"
        events = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except Exception:
        return []
    try:
        import verdicts as V
        vs = V.all_verdicts()
        open_calls = {t for t, v in vs.items()
                      if v.get("call") in ("BUY", "HOLD", "SHORT", "WATCH")}
        events = [e for e in events if e.get("ticker") in open_calls]
    except Exception:
        pass   # verdict store unreadable -> show monitor state as-is (never hide silently)
    return events


def _factor_tilt(holds, details):
    """Weight-averaged factor profile of the LIVE book — 'what is my book actually betting
    on?' (the Aladdin-style exposure read, from scores already in the DB). Only names with
    real factor scores count; weights renormalized over that subset and the coverage %
    reported — missing scores never fake a neutral 50 into the average."""
    rows = []
    for h in holds:
        tk, mv = h.get("ticker"), h.get("market_value") or 0
        f = (details.get(tk, {}) or {}).get("factors") or {}
        if mv > 0 and any(v is not None for v in f.values()):
            rows.append((mv, f))
    total_mv = sum(mv for mv, _ in rows)
    book_mv = sum(h.get("market_value") or 0 for h in holds)
    if not total_mv:
        return None
    keys = ["momentum", "growth", "revisions", "quality", "value",
            "institutional", "short", "sentiment", "insider"]
    tilt = {}
    for k in keys:
        pts = [(mv, f[k]) for mv, f in rows if f.get(k) is not None]
        w = sum(mv for mv, _ in pts)
        tilt[k] = round(sum(mv * v for mv, v in pts) / w, 1) if w else None
    return {"tilt": tilt, "coverage": round(total_mv / book_mv * 100) if book_mv else None}


def _rotation():
    """Factor-crowding + seasonality early warning (rotation_monitor.py) — the module the
    July 2026 momentum unwind proved we needed. None on failure (card simply absent)."""
    try:
        import rotation_monitor
        return rotation_monitor.assess()
    except Exception as e:
        log.debug("rotation bake: %s", e)
        return None


def _brief():
    """The Market Brief (market_brief.py) — the tape, the internals, all 11 sectors' health, and
    his book laid against them, ending in WHAT'S GOOD / BAD / MEANS FOR YOU / YOUR MOVE.

    Baked at build time so the page stays self-contained and offline. None on failure — the tab
    then says so rather than rendering a half-brief that looks complete."""
    try:
        import market_brief
        return market_brief.full()
    except Exception as e:
        log.warning("market brief bake failed: %s", e)
        return None


def _dix_gex():
    """Institutional dark-pool + gamma read (data/dix_gex.py). None = n/a, never a default."""
    try:
        from data.dix_gex import latest
        return latest()
    except Exception as e:
        log.debug("dix_gex bake: %s", e)
        return None


def _model_track():
    """The frozen Jarvis model book + its daily NAV series (model_track.py) — bakes the
    paper-track so 'how is the model doing vs SPY' is a glance, not a CLI command."""
    try:
        import model_track as MT
        snap = MT.load_snapshot()
        if not snap:
            return None
        with get_conn() as c:
            rows = c.execute("SELECT date,nav,spy FROM model_history WHERE model_id=? ORDER BY date",
                             (snap["model_id"],)).fetchall()
        hist = [{"date": r["date"], "nav": r["nav"], "spy": r["spy"]} for r in rows]
        last = hist[-1] if hist else None
        ret = round((last["nav"] - 1) * 100, 2) if last else None
        spy = round((last["spy"] - 1) * 100, 2) if last and last["spy"] is not None else None
        # THEME CONCENTRATION + per-bloc attribution (2026-07-29). "10 names" is not "10 bets": the
        # previous book's 26% semis sleeve produced -5.00% of its -5.05% loss while the other seven
        # names netted -0.05%. Showing names without showing blocs is what let that hide. Recomputed
        # live (not read from the snapshot) so a book frozen before the gate existed still gets read
        # by the current detector.
        conc = None
        try:
            import blocs as _B
            import portfolio_builder as _PB
            w = {p["ticker"]: p["weight"] for p in snap["positions"]}
            entry = {p["ticker"]: p["entry"] for p in snap["positions"]}
            rets = {t: _PB._returns(t) for t in w}
            conc = _B.report(w, rets, _PB._returns("SPY"))
            conc["text"] = _B.to_text(conc)
            # contribution per bloc = sum(weight * since-entry return) — which bet moved the NAV
            with get_conn() as c2:
                px = {}
                for t in w:
                    r = c2.execute("SELECT close FROM daily_prices WHERE ticker=? "
                                   "ORDER BY date DESC LIMIT 1", (t,)).fetchone()
                    if r and r["close"] and entry.get(t):
                        px[t] = r["close"] / entry[t] - 1
            for b in conc["blocs"]:
                have = [t for t in b["tickers"] if t in px]
                b["contrib"] = (round(sum(w[t] * px[t] for t in have) * 100, 2)
                                if len(have) == len(b["tickers"]) else None)
        except Exception as e:
            log.debug("model_track concentration: %s", e)
        return {"id": snap["model_id"], "since": snap["date"], "cash_pct": snap["cash_pct"],
                "note": snap.get("note", ""), "positions": snap["positions"], "hist": hist,
                "ret": ret, "spy_ret": spy, "concentration": conc,
                "forced": bool(snap.get("forced")),
                "alpha": round(ret - spy, 2) if (ret is not None and spy is not None) else None}
    except Exception as e:
        log.debug("model_track bake: %s", e)
        return None


def _fund():
    """The Flagship Fund (fund.py) — the managed successor of the frozen model book. An index and
    weights only (no dollar figures exist in it), so it is safe to publish to the phone."""
    try:
        import fund as F
        return F.summary()
    except Exception as e:
        log.debug("fund bake: %s", e)
        return None


def _earnings_risk():
    """What in HIS book walks into an earnings print, in dollars and % of equity. None on failure
    (card simply absent — never a fake all-clear)."""
    try:
        import earnings_risk as ER
        rows, meta = ER.upcoming()
        return {"rows": rows[:14], "meta": meta,
                "imminent_days": ER.IMMINENT_DAYS}
    except Exception as e:
        log.debug("earnings_risk bake: %s", e)
        return None


def _reversal_watch():
    """The rare-reversal noticeboard (reversal_watch.py) + its accumulating record. Kept SEPARATE
    from the model book on purpose (the owner 2026-07-30: "keep it separate so its sth to take note
    of") — these are unproven setups to research, never book positions. None on any failure."""
    try:
        import reversal_watch as RW
        setups, d = RW.scan()
        ledger = RW.status()
        one_bet = None
        if setups and len(setups) > 1:
            try:
                import blocs as _B
                import portfolio_builder as _PB
                tks = [o["ticker"] for o in setups]
                w = {t: 1.0 / len(tks) for t in tks}
                rep = _B.report(w, {t: _PB._returns(t) for t in tks}, _PB._returns("SPY"))
                one_bet = {"n_blocs": rep["n_blocs"], "top_label": rep["top_label"],
                           "same_bet": rep["n_blocs"] <= max(2, len(tks) // 3)}
            except Exception:
                pass
        # score only setups that have had elapsed time — a same-day flag is +0.0% by definition
        scored = [r for r in ledger if r.get("alpha") is not None
                  and r.get("first_flagged") < r.get("last_seen")]
        return {"asof": d, "setups": setups, "ledger": ledger, "one_bet": one_bet,
                "bar": {"off_high": RW.OFF_HIGH_MIN, "mom": RW.MOM_MAX, "qual": RW.QUALITY_MIN,
                        "grow": RW.GROWTH_MIN, "rev": RW.REVISIONS_MIN},
                "n_scored": len(scored), "n_fresh": len(ledger) - len(scored),
                "beating": sum(1 for r in scored if r["alpha"] > 0)}
    except Exception as e:
        log.debug("reversal_watch bake: %s", e)
        return None


def _data_ages():
    """When did each WEEKLY data step last actually run (run_data.py's risk_state
    last_run:<step> markers)? Daily/quantitative steps (prices, scoring, regime) are excluded
    — they always run and staleness isn't the risk there. This lets the drill-down show
    'fundamentals 3d · insider 5d · ...' instead of the owner having to trust a hidden
    freshness window; the dashboard JS flags anything older than expected in amber."""
    steps = ("fundamentals", "insider", "estimates", "earnings", "institutional", "short", "sentiment")
    out = {}
    try:
        with get_conn() as c:
            ph = ",".join("?" * len(steps))
            keys = [f"last_run:{s}" for s in steps]
            rows = c.execute(f"SELECT key, value FROM risk_state WHERE key IN ({ph})", keys).fetchall()
        for r in rows:
            step = r["key"].split(":", 1)[1]
            out[step] = r["value"]
    except Exception:
        pass
    return out


def _technical_levels(tk, price):
    """Shared entry/stop math (used by the action panel AND scripts/backfill_levels.py so a
    ticker's technical read is computed exactly once, the same way everywhere)."""
    import statistics as _st
    cl = _series(tk, 60) or []
    if len(cl) < 5 or not price:
        return {}
    sma20 = _st.mean(cl[-20:]) if len(cl) >= 20 else _st.mean(cl)
    low30 = min(cl[-30:])
    # entry: a realistic add-zone — at most ~6% below current, never a fantasy dip
    entry_lo = round(max(min(sma20, price), price * 0.94), 2)
    # stop: recent support, but floored at ~−20% so it's a usable risk line, not −40%
    invalid = round(max(low30 * 0.97, price * 0.80), 2)
    return {"entry_lo": entry_lo, "invalid": invalid,
            "invalid_pct": round((invalid - price) / price * 100, 1) if price else None}


def _sentinel():
    """Local daily Sentinel read (same engine as the droplet, run on the terminal's daily data
    at build time). Walks the last ~90 sessions through the state machine so the state has
    history, not just today's score. The droplet's intraday read supersedes this during market
    hours — this is the honest end-of-day baseline. None on any failure (card simply absent)."""
    try:
        import sqlite3 as _sq
        from sentinel import signals as S
        from sentinel.replay import TERMINAL_DB, SEMIS, TAPE, load_panel
        from sentinel.state import StateMachine
        conn = _sq.connect(TERMINAL_DB)
        conn.row_factory = _sq.Row
        pj = ROOT / "cache" / "portfolio.json"
        book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []
        # cross-asset tickers must be IN the panel or the carry/dollar/EM channels compute to
        # None and the new read is silently absent from the card (2026-07-26).
        from sentinel import crossasset as CA
        from sentinel import sectors as SEC
        _cross = [CA.YEN_PAIR, CA.YEN_ETF, CA.NIKKEI, CA.JAPAN_ETF, CA.DOLLAR,
                  CA.GOLD, CA.EM, CA.BANKS, CA.CRYPTO]
        universe = sorted(set(TAPE + SEMIS + book) - {"^VIX", "TLT", "HYG"})
        panel = load_panel(conn, sorted(set(TAPE + SEMIS + book + _cross + list(SEC.SECTORS.values()))))
        dates = panel["SPY"]["dates"][-90:]
        sm = StateMachine(persist=1, cooldown=2)
        reading = None
        for d in dates:
            reading = S.compute(panel, d, book, SEMIS, universe)
            sm.step(reading)
        if reading is None:
            return None
        # the honest crystal ball — historical forward-outcome distribution from THIS state
        forecast = None
        try:
            from sentinel import probability as P
            hist = P.build_history(panel, book, 10)
            bystate = P.distribution(hist, lambda r: r["state"])
            fc = bystate.get(sm.state)
            if fc and fc["n"] >= 8:
                forecast = {"horizon": 10, "n": fc["n"], "p_drop5": round(fc["p_drop5"] * 100),
                            "p_up": round(fc["p_up"] * 100), "p_gain5": round(fc["p_gain5"] * 100),
                            "median": round(fc["median"] * 100, 1), "p10": round(fc["p10"] * 100),
                            "p90": round(fc["p90"] * 100)}
        except Exception as e:
            log.debug("forecast bake: %s", e)

        top = sorted(reading["subs"].items(), key=lambda kv: -kv[1]["score"])[:4]
        # the healing checklist — the EXACT conditions that would flip the machine's mind,
        # each shown met/unmet so "what would change this" is never vague
        _heal_labels = {
            "breadth": "Most stocks back above their 20-day trend",
            "semis_breadth": "Semis basket back above trend",
            "semis_rs": "Semis outperforming SPY again",
            "spy_trend": "SPY back above its own trend lines",
            "semis_updown_vol": "Volume flowing into up-days, not down-days",
            "smh_dist_days": "Institutional distribution days clearing",
        }
        healing_items = []
        for k, label in _heal_labels.items():
            sub = reading["subs"].get(k)
            healing_items.append({"label": label, "met": bool(sub and sub["score"] < 40),
                                  "detail": sub["detail"] if sub else "n/a"})
        # cross-asset / carry read (2026-07-26) + any dark feeds. Both are CONTEXT surfaces: the
        # channels carry no danger weight (graded, see grade_crossasset), and a stale feed must be
        # visible rather than merely missing — a signal that drops out silently looks like calm.
        asof = dates[-1]
        cross, cross_cluster, stale = [], None, []
        try:
            from sentinel.glossary import SIGNAL_PLAIN
            for r in CA.cross_asset_report(panel, asof):
                nice, plain = SIGNAL_PLAIN.get(r["channel"], (r["channel"], ""))
                cross.append({**r, "label": nice, "plain": plain})
            sim = CA.simultaneity(panel, asof)
            if sim:
                cross_cluster = {"score": round(sim[0], 1), "detail": sim[1]}
            # Only warn about feeds that still DRIVE a scored signal. The cross-asset panel is no
            # longer rendered (it carried no weight in the danger scores and 4 of its 6 channels
            # had no data), so its dark feeds were 7 lines of noise about a surface nobody reads.
            # A core tape/semis feed going dark is still stated outright — that one matters, since
            # a signal that silently drops out looks exactly like a signal saying "calm".
            _ca = set(_cross)
            stale = [{"ticker": tk, "last_bar": v["last_bar"],
                      "missed_sessions": v.get("missed_sessions")}
                     for tk, v in sorted(S.stale_tickers(panel, asof).items()) if tk not in _ca]
        except Exception as e:
            log.debug("crossasset bake: %s", e)

        # "WHAT DO I DO NOW" — the fact->decision bridge (2026-07-26, his ask). Replays stops and
        # calls he already set; invents nothing. Same engine as the phone alert so the two surfaces
        # can never disagree.
        whatnow = None
        try:
            from sentinel import whatnow as WN
            pf = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8"))
            vpath = ROOT / "cache" / "verdicts.json"
            _calls = json.loads(vpath.read_text(encoding="utf-8")).get("verdicts", {}) if vpath.exists() else {}
            _hot = [{"ticker": h["ticker"], "score": h.get("score", 0), "stop": h.get("stop")}
                    for h in (_overheating() or [])]
            _lit = [c["channel"] for c in cross if c.get("read") == "LIT"]
            whatnow = WN.build(sm.state, pf.get("stocks", []), _calls,
                               tactical=reading["tactical"], fragility=reading["fragility"],
                               healing=reading["healing"], hot=_hot,
                               stressed=set(SEMIS) if (reading.get("fragility") or 0) >= 55 else set(),
                               cross_lit=_lit)
            whatnow["synced_at"] = pf.get("synced_at")
        except Exception as e:
            log.debug("whatnow bake: %s", e)

        return {"state": sm.state, "tactical": reading["tactical"], "fragility": reading["fragility"],
                "healing": reading["healing"], "asof": asof, "forecast": forecast, "whatnow": whatnow,
                "evidence": [{"name": k, "score": v["score"], "detail": v["detail"]} for k, v in top],
                "subs_all": [{"name": k, "score": v["score"], "detail": v["detail"]}
                             for k, v in sorted(reading["subs"].items(), key=lambda kv: -kv[1]["score"])],
                "healing_items": healing_items,
                # `cross` is still computed above — it feeds whatnow's cross_lit — but is no longer
                # shipped to the page. It was context that explicitly carried no weight.
                "stale_feeds": stale}
    except Exception as e:
        log.debug("sentinel bake: %s", e)
        return None


def _overheating():
    """Profit-protect read on the LIVE holdings — his #1 leak is giving back gains. NOT a sell
    signal (graded: hot names keep running); a stop-tighten nudge on overextended winners. None on
    failure (card absent)."""
    try:
        import sqlite3 as _sq
        from sentinel import overheating as OH
        from sentinel.replay import TERMINAL_DB, load_panel
        pj = ROOT / "cache" / "portfolio.json"
        book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []
        if not book:
            return None
        conn = _sq.connect(TERMINAL_DB); conn.row_factory = _sq.Row
        panel = load_panel(conn, book + ["SPY"])
        d = max((panel[t]["dates"][-1] for t in book if t in panel), default=None)
        out = []
        for tk in book:
            r = OH.overheat_score(panel, tk, d)
            if r and r["score"] >= 50:
                st = OH.suggested_stop(panel, tk, d)
                top = max(r["subs"].items(), key=lambda kv: kv[1]["score"])
                out.append({"ticker": tk, "score": r["score"], "why": f"{top[0]}: {top[1]['detail']}",
                            "price": st["price"] if st else None, "stop": st["stop"] if st else None,
                            "give_back": st["give_back_pct"] if st else None})
        out.sort(key=lambda x: -x["score"])
        return out or None
    except Exception as e:
        log.debug("overheating bake: %s", e)
        return None


def _action_plan(held, total, regime, verdicts, details, sentinel=None):
    """The 'do this now' bridge — turn vetted BUY calls into SIZED, PRICED, risk-defined
    actions so there's nothing left to decide. Size is conviction-based off book NAV (the
    client can enter current cash to switch to $-to-deploy + rotation framing). Every action
    carries an entry zone + an invalidation level, so the downside is known before acting."""
    conv_rank = {"high": 0, "med": 1, "low": 2, "": 3}
    conv_wt   = {"high": 0.08, "med": 0.06, "low": 0.04, "": 0.05}

    # A name whose stop just breached must never be pushed as a sized BUY action —
    # the monitor is saying "thesis check" while this panel would say "deploy cash".
    # The risk veto outranks the opportunity signal.
    stop_breached = {e.get("ticker") for e in _level_alerts() if e.get("event") == "stop_breach"}

    buys = []
    for tk, v in verdicts.items():
        if v.get("call") != "BUY" or tk in held or tk in stop_breached:
            continue
        d = details.get(tk, {}) or {}
        m = d.get("m", {}) or {}
        price = round(m.get("price") or 0, 2)
        # Upside vs the CALL's own target when set (the researched view) — falling back to
        # analyst consensus. A stale street number must not hide a fresh vetted BUY (TWLO
        # 2026-07: consensus $194 < price while the call's researched target was $260).
        vt = v.get("target")
        up = ((vt - price) / price * 100) if (vt and price) else m.get("upside")
        # Only surface buys with real risk/reward LEFT: skip names already at/above target
        # (a BUY tag can go stale after the name runs — don't push fresh money into no upside).
        if up is not None and up < 8:
            continue
        conv = v.get("conviction") or ""
        wt = conv_wt.get(conv, 0.05)
        buys.append({
            "ticker": tk, "name": d.get("name", tk), "conviction": conv,
            "thesis": v.get("thesis", ""), "grade": d.get("grade"),
            "price": price, "target": vt or m.get("target"),
            "upside": round(up, 1) if up is not None else None,
            "weight_pct": round(wt * 100, 1),
            "dollars": round(wt * total) if total else None,
            **_technical_levels(tk, price),
        })
    buys.sort(key=lambda b: (conv_rank.get(b["conviction"], 3), -(b["grade"] or 0)))

    funds = [tk for tk, v in verdicts.items() if v.get("call") == "EXIT" and tk in held]

    dir_calls = [v for v in verdicts.values() if v.get("since") is not None
                 and not v.get("stale_price")
                 and v.get("call") in ("BUY", "HOLD", "EXIT", "SHORT", "COMPOUND")]
    working = sum(1 for v in dir_calls
                  if (v["since"] > 0 if v["call"] in ("BUY", "HOLD", "COMPOUND") else v["since"] < 0))
    # "beating SPY" = alpha (return minus the market's return over the SAME window) is positive.
    # None (missing SPY coverage) never counts either way — no fake credit or blame.
    alpha_calls = [v for v in dir_calls if v.get("alpha") is not None]
    beating = sum(1 for v in alpha_calls if v["alpha"] > 0)
    # TACTICAL VETO: an active Sentinel breakdown state suppresses new-BUY sizing entirely —
    # a bullish strategic regime must never put fresh money to work mid-breakdown. Buys are
    # withheld (not shown greyed) so the panel can't tempt; the veto banner says why.
    veto = None
    if sentinel and sentinel.get("state") in ("FRAGILE", "DEFENSIVE", "HIGH_RISK"):
        veto = sentinel["state"]
        buys = []
    return {
        "nav": round(total) if total else None,
        # EARNINGS EXPOSURE (2026-07-31). BTSG reported, beat, RAISED guidance and fell 18% on a
        # green tape. Nobody saw it coming. The date was in earnings_calendar the whole
        # time and rendered on the Events tab — a tab he does not read before a trading day. So it
        # moves to the panel he DOES read. A known date nobody sees is the same as no date.
        "earnings_risk": _earnings_risk(),
        "regime_label": regime.get("label"), "equity_pct": regime.get("equity_pct"),
        "cash_pct": regime.get("cash_pct"),
        "buys": buys[:3], "funds": funds, "sentinel_veto": veto,
        # median_days: the clock, surfaced next to the alpha. Closed calls ran a median of
        # 14 days while the >=5x names in this database took 3.2 years — if this number stays
        # in the teens, no amount of selection quality can produce a multi-bagger.
        "track": {"working": working, "total": len(dir_calls),
                  "beating": beating, "beating_total": len(alpha_calls),
                  "median_days": _median_days(dir_calls),
                  "compounders": sum(1 for v in verdicts.values() if v.get("call") == "COMPOUND")},
    }


def gather():
    status = J._status()
    port = J._portfolio()
    holds = port.get("holdings", []) or []
    opts = port.get("options", []) or []
    held = {h.get("ticker") for h in holds if h.get("ticker")}

    # The synced portfolio.json FREEZES price + day-change at sync time (can be days stale —
    # showing a green sync-day while the last real session was a bloodbath). Re-price every
    # stock holding from our OWN daily_prices (last two closes) so the book reflects the
    # ACTUAL last trading session. Falls back to the synced value only if we have no price.
    def _last_two_closes(tk):
        try:
            with get_conn() as c:
                rs = c.execute("SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT 2",
                               (tk,)).fetchall()
            return [float(r["close"]) for r in rs if r["close"] is not None]
        except Exception:
            return []
    for h in holds:
        px = _last_two_closes((h.get("ticker") or "").upper())
        if px and px[0] > 0:
            sh = h.get("shares", 0) or 0
            h["current_price"] = round(px[0], 2)
            h["market_value"] = round(sh * px[0], 2)
            h["day_change_pct"] = round((px[0] - px[1]) / px[1] * 100, 2) if len(px) >= 2 and px[1] else 0.0

    total = sum(h.get("market_value", 0) or 0 for h in holds)
    total = total or (port.get("summary", {}) or {}).get("total_equity") or 0

    day_d = sum((h.get("market_value", 0) or 0) * (h.get("day_change_pct", 0) or 0) / 100 for h in holds)
    prev = total - day_d
    day_pct = (day_d / prev * 100) if prev else 0
    opt_val = sum(o.get("notional", 0) or 0 for o in opts)

    # equity curve:
    #  • "Book" = a DETAILED daily mark-to-market of the CURRENT holdings from our own closes
    #    (every trading day → real spikes), anchored at the LAST ADD so the return is honest —
    #    marking today's shares back months would fake a return on shares you didn't own yet.
    #  • "All"  = the real synced account snapshots (portfolio_history), deposits included.
    with get_conn() as c:
        eq = [{"date": r["date"], "equity": round(float(r["total_equity"]), 2)}
              for r in c.execute("SELECT date,total_equity FROM portfolio_history WHERE total_equity>0 ORDER BY date").fetchall()]
    anchor = None
    for i in range(1, len(eq)):
        p = eq[i - 1]["equity"]
        if p > 0 and (eq[i]["equity"] - p) / p > DEPOSIT_JUMP:
            anchor = eq[i]["date"]           # last deposit / position add
    full_curve = _book_curve(holds, days=120)
    seg = [pt for pt in full_curve if not anchor or pt["date"] >= anchor] or full_curve
    ret_d = ret_pct = 0.0
    ret_since = None
    if len(seg) >= 2 and seg[0]["equity"]:
        ret_d = seg[-1]["equity"] - seg[0]["equity"]
        ret_pct = ret_d / seg[0]["equity"] * 100
        ret_since = seg[0]["date"]

    # Resolve each holding's sector: prefer the GICS sector from scoring; for off-index names
    # that lack one, fall back to Yahoo .info sector (already cached) so the allocation isn't a
    # giant "Unknown" blob. Only if both are missing → "Uncategorized".
    _hinfo = _info_extras([h.get("ticker") for h in holds if h.get("ticker")])

    def _sector_of(h):
        s = h.get("sector")
        if s and s not in ("Unknown", "—", ""):
            return s
        return (_hinfo.get(h.get("ticker"), {}) or {}).get("sector") or "Uncategorized"

    sec = defaultdict(float)
    for h in holds:
        sec[_sector_of(h)] += (h.get("market_value", 0) or 0)
    alloc = [{"sector": s, "value": round(v, 2), "pct": round(v / total * 100, 1) if total else 0,
              "color": SECTOR_PALETTE[i % len(SECTOR_PALETTE)]}
             for i, (s, v) in enumerate(sorted(sec.items(), key=lambda x: -x[1]))]

    holdings = []
    for h in sorted(holds, key=lambda x: -(x.get("market_value", 0) or 0)):
        mv = h.get("market_value", 0) or 0
        price = h.get("current_price", 0) or 0
        shares = h.get("shares", 0) or 0
        # avg_cost arrives on the NEXT Robinhood re-sync (portfolio.json doesn't carry it yet)
        # — until then this is honestly None/'—', never a fake 0% P/L.
        cost = h.get("avg_cost")
        shares_r = round(shares, 4)   # pl_d uses the ROUNDED shares (the number actually shown)
        # so a user multiplying (price-cost)×displayed-shares by hand matches pl_d exactly.
        pl_d = round((price - cost) * shares_r, 2) if (cost and price and shares) else None
        pl_pct = round((price - cost) / cost * 100, 1) if cost else None
        # SECURITY TYPE (2026-08-01, the owner: "dram and pow are etfs"). A fund's factor grade is
        # meaningless — DRAM scored 57.7 and POW 46.2 with growth/quality/revisions all sitting at
        # the neutral 50 placeholder, because a fund has no fundamentals to measure. Ranking that
        # next to a real company's grade is the "plausible default" the house rule forbids, so the
        # grade is SUPPRESSED for funds and the row is labelled instead.
        _tk = h.get("ticker")
        try:
            from data.security_type import get_type as _sec_type
            _st = _sec_type(_tk)
        except Exception:
            _st = "UNKNOWN"
        _is_fund = _st in ("ETF", "INDEX", "FX", "CRYPTO")
        holdings.append({
            "ticker": _tk, "shares": shares_r,
            "price": price, "value": round(mv, 2),
            "day": h.get("day_change_pct", 0) or 0,
            "grade": None if _is_fund else h.get("composite_score"),
            "sec_type": _st, "is_fund": _is_fund,
            "signal": h.get("signal"), "sector": _sector_of(h),
            "weight": round(mv / total * 100, 1) if total else 0, "spark": _series(h.get("ticker"), 30),
            "cost": cost, "pl_d": pl_d, "pl_pct": pl_pct,
        })

    # The options block read qty/price/expiry, but the Robinhood sync writes contracts/avg_price/
    # expiration — so every field came out None and the table printed a literal "null" row per
    # contract. Read BOTH spellings: the sync's names first, the older ones as fallback.
    # `strike` and `side` are genuinely absent from the sync; they stay None and render as "—"
    # rather than a plausible default (house rule: missing is missing).
    # NOTE: no notional is derived. The sync's `avg_price` is ambiguous —
    # per-share premium, per-contract cost and strike are all readable from it, and they differ by
    # 100x. Guessing "contracts x price x 100" would have printed a small option as a huge line
    # and shown absurd options exposure on the Risk tab. Cost stays blank until
    # the sync states its units. Wrong number > no number is exactly backwards on a risk surface.
    def _opt(o):
        return {"ticker": o.get("ticker"), "strike": o.get("strike"), "type": o.get("type"),
                "expiry": o.get("expiration") or o.get("expiry"),
                "qty": o.get("contracts") if o.get("contracts") is not None else o.get("qty"),
                "side": o.get("side"),
                "price": o.get("avg_price") if o.get("avg_price") is not None else o.get("price"),
                "day": o.get("day_change_pct", 0) or 0,
                "notional": o.get("notional") or 0}

    options = [_opt(o) for o in opts]

    try:
        import risk_engine
        from data.portfolio_loader import account_equity
        # M5 (2026-11-13 review): state the stress against HIS money too, re-marked to the same
        # closes `total` uses. M7: contracts held with no notional are NOT valued at 0 — pass None
        # so "Options exposure" reads n/a instead of a reassuring OK.
        opt_risk = (None if any(not o.get("notional") for o in opts) else opt_val)
        risk = risk_engine.analyze(holdings, total, opt_risk,
                                   net_equity=account_equity(gross_now=total))
    except Exception as e:
        risk = {"ok": False, "note": str(e)}

    try:
        import regime_engine
        regime = regime_engine.regime_summary()
    except Exception as e:
        regime = {"ok": False, "note": str(e)}

    try:
        import data.macro_data as MD
        macro = {"snapshot": MD.snapshot(), "internals": MD.internals(),
                 "semis_cycle": MD.semis_cycle(), "oil_shock": MD.oil_shock()}
    except Exception as e:
        macro = {"snapshot": {}, "internals": {}, "note": str(e)}

    top_longs = _ideas("DESC", 20, held)
    top_puts = _ideas("ASC", 12, held)
    themes, themes_updated = _themes()

    try:
        import portfolio_builder as PB
        build = {"model": PB.model_portfolio("aggressive"), "reshape": PB.construct()}
    except Exception as e:
        build = {"model": {"ok": False, "note": str(e)}, "reshape": {"ok": False, "note": str(e)}}
    build_tks = set()
    if build["model"].get("ok"):
        build_tks |= {r["ticker"] for r in build["model"]["rows"]}
    if build["reshape"].get("ok"):
        build_tks |= {x["ticker"] for x in (build["reshape"].get("keeps", []) + build["reshape"].get("buys", []))}

    names = _names()
    theme_tks = {n["ticker"] for th in themes for n in th.get("names", [])}
    shown = sorted({*(h["ticker"] for h in holdings if h["ticker"]),
                    *(s["ticker"] for s in top_longs), *(s["ticker"] for s in top_puts), *theme_tks, *build_tks})
    extras = _info_extras(shown)
    news = _news(shown, names)
    details = _details(shown, held, names, extras, news)
    earnings = _earnings(names, held)
    verdicts = _verdicts()
    smart = _superinvestors(shown)
    hold_by_tk = {h["ticker"]: h for h in holdings if h.get("ticker")}
    for tk, dd in details.items():
        dd["verdict"] = verdicts.get(tk)
        dd["smart"] = smart.get(tk)
        hb = hold_by_tk.get(tk)
        if hb and dd.get("m") is not None:
            # your actual cost basis + unrealized P/L, reusing the SAME numbers as My Book
            # (not recomputed) so the drill-down never disagrees with the holdings table.
            dd["m"]["cost"] = hb.get("cost")
            dd["m"]["pl_pct"] = hb.get("pl_pct")

    def _m(t):
        return (details.get(t, {}).get("m", {}) or {})

    def _call(t):
        return (verdicts.get(t, {}) or {}).get("call")
    for h in holdings:
        h["pe"] = _m(h["ticker"]).get("pe")
        h["call"] = _call(h["ticker"])
    for s in top_longs + top_puts:
        mm = _m(s["ticker"]); f = s.get("factors", {}) or {}
        s["price"] = mm.get("price") or 0
        s["pe"] = mm.get("pe")
        s["mom"] = f.get("momentum"); s["val"] = f.get("value")
        s["qual"] = f.get("quality"); s["grow"] = f.get("growth")
        s["call"] = _call(s["ticker"])

    sentinel = _sentinel()

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "scored_date": status.get("latest_scored_date"), "scored_count": status.get("scored_count", 0),
        "regime": _regime(),
        "kpis": {"value": round(total, 2), "day_d": round(day_d, 2), "day_pct": round(day_pct, 2),
                 "ret_d": round(ret_d, 2), "ret_pct": round(ret_pct, 2), "ret_since": ret_since,
                 "opt_val": round(opt_val, 2), "num_positions": len(holds), "num_options": len(opts)},
        "equity": seg, "equity_full": eq,
        "alloc": alloc, "holdings": holdings, "options": options,
        "top_longs": top_longs, "top_puts": top_puts,
        "themes": themes, "themes_updated": themes_updated, "details": details,
        "earnings": earnings, "verdicts": verdicts, "risk": risk, "regime": regime, "build": build, "macro": macro,
        "actions": _action_plan(set(held), total, regime, verdicts, details, sentinel=sentinel),
        "sentinel": sentinel,
        "overheating": _overheating(),
        "book_sync": _book_sync(),
        "market_news": _market_news(),
        "level_alerts": _level_alerts(),
        "closed_calls": _closed_calls(),
        "model_track": _model_track(),
        "fund": _fund(),
        "reversal_watch": _reversal_watch(),
        "factor_tilt": _factor_tilt(holds, details),
        "data_ages": _data_ages(),
        "rotation": _rotation(),
        "dix_gex": _dix_gex(),
        "brief": _brief(),
    }


def main():
    data = gather()
    payload = json.dumps(data, default=str).replace("</", "<\\/")
    html = TEMPLATE.replace("__DATA__", payload)
    OUT.write_text(html, encoding="utf-8")
    print(f"Dashboard written: {OUT}")
    nnews = sum(1 for v in data["details"].values() if v.get("news"))
    print(f"  {data['scored_count']} scored ({data['scored_date']}) · {data['kpis']['num_positions']} holdings · "
          f"{len(data['top_longs'])} longs · {len(data['details'])} drill-downs · "
          f"{len(data['earnings'])} earnings · {nnews} w/ news · {len(data['verdicts'])} calls")


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Jarvis Terminal</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root{--bg:#05080d;--panel:#0a0e15;--panel2:#0f1521;--border:#1b2535;--accent:#34d2e8;
    --accent-soft:rgba(52,210,232,.10);--green:#22e0a1;--red:#ff5470;--amber:#f7b733;
    --text:#cdd6e2;--muted:#5f6c7e;--mono:"IBM Plex Mono",ui-monospace,monospace;--sans:"IBM Plex Sans","Segoe UI",sans-serif;}
  *{box-sizing:border-box}
  body{margin:0;font-family:var(--sans);color:var(--text);font-size:13.5px;letter-spacing:.1px;
    background:linear-gradient(180deg,#070b11,#05080d) fixed;}
  .num{font-family:var(--mono);font-variant-numeric:tabular-nums}
  .up{color:var(--green)} .down{color:var(--red)} a{color:inherit;text-decoration:none}
  ::-webkit-scrollbar{width:9px;height:9px}::-webkit-scrollbar-track{background:#0a0e15}
  ::-webkit-scrollbar-thumb{background:#1f2c3f;border:2px solid #0a0e15}
  .app{display:flex;min-height:100vh}
  .sidebar{width:204px;flex:0 0 204px;background:#070b11;border-right:1px solid var(--border);
    display:flex;flex-direction:column;padding:0;position:sticky;top:0;height:100vh}
  .brand{display:flex;align-items:center;gap:10px;padding:15px 16px;border-bottom:1px solid var(--border)}
  .brand .logo{width:30px;height:30px;border-radius:3px;background:linear-gradient(135deg,var(--accent),#1b8fa3);
    display:flex;align-items:center;justify-content:center;font-weight:800;color:#04070b;font-size:16px;box-shadow:0 0 14px rgba(52,210,232,.35)}
  .brand b{font-size:15px;letter-spacing:2.5px;font-weight:700}.brand span{display:block;font-size:7px;color:var(--accent);letter-spacing:4px;margin-top:1px}
  .nav{display:flex;flex-direction:column;gap:1px;margin-top:8px;padding:0 8px}
  .nav a{display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:3px;color:var(--muted);
    font-size:11.5px;font-weight:500;cursor:pointer;text-transform:uppercase;letter-spacing:.7px;border-left:2px solid transparent;transition:.1s}
  .nav a:hover{background:var(--panel2);color:var(--text)} .nav a.active{background:var(--accent-soft);color:var(--accent);border-left-color:var(--accent)}
  .nav a .ic{width:15px;text-align:center;font-size:13px}
  .side-foot{margin-top:auto;font-size:9.5px;color:var(--muted);padding:12px 16px;line-height:1.8;border-top:1px solid var(--border);text-transform:uppercase;letter-spacing:.4px}
  .side-foot .dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--green);margin-right:6px;box-shadow:0 0 6px var(--green)}
  .main{flex:1;min-width:0;padding:0}
  .topbar{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;padding:13px 22px;border-bottom:1px solid var(--border);background:#070b11;position:sticky;top:0;z-index:10}
  .topbar h1{font-size:15px;margin:0;font-weight:700;text-transform:uppercase;letter-spacing:1.6px}.topbar .sub{color:var(--muted);font-size:11px;margin-top:3px;letter-spacing:.3px}
  .badges{display:flex;gap:0;align-items:stretch;flex-wrap:wrap;border:1px solid var(--border);border-radius:3px;overflow:hidden}
  .badge{background:var(--panel);padding:6px 13px;font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;border-right:1px solid var(--border)}
  .badge:last-child{border-right:none}
  .badge b{color:var(--accent);font-family:var(--mono);font-weight:600}
  .section{display:none;padding:18px 22px 42px}.section.active{display:block}
  .kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;margin-bottom:16px;background:var(--border);border:1px solid var(--border);border-radius:3px;overflow:hidden}
  .kpi{background:var(--panel);padding:13px 16px;position:relative;overflow:hidden}
  .kpi .lbl{color:var(--muted);font-size:9.5px;font-weight:500;text-transform:uppercase;letter-spacing:.8px}.kpi .big{font-size:24px;font-weight:700;margin-top:6px;font-family:var(--mono);letter-spacing:-.5px}
  .kpi .delta{font-size:11px;margin-top:4px;font-family:var(--mono)}.kpi .spark{position:absolute;right:12px;bottom:12px;opacity:.9}
  .grid2{display:grid;grid-template-columns:1.7fr 1fr;gap:14px;margin-bottom:16px}
  .grid2b{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:16px}
  @media(max-width:1080px){.kpis{grid-template-columns:repeat(2,1fr)}.grid2,.grid2b{grid-template-columns:1fr}}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:3px;padding:0}
  .card h3{margin:0;font-size:10.5px;font-weight:600;display:flex;justify-content:space-between;align-items:center;text-transform:uppercase;letter-spacing:1px;
    padding:10px 14px;border-bottom:1px solid var(--border);border-left:3px solid var(--accent);color:var(--text);background:linear-gradient(180deg,rgba(52,210,232,.05),transparent)}
  .card h3 .muted{color:var(--muted);font-size:9.5px;font-weight:400;letter-spacing:.4px;text-transform:none}
  .card>div{padding:0}.card>.empty{padding:20px}#perf,#donut{padding:14px 15px}
  .chips{display:flex;gap:0;border:1px solid var(--border);border-radius:3px;overflow:hidden}.chip{font-size:9.5px;padding:3px 9px;background:var(--panel2);color:var(--muted);cursor:pointer;text-transform:uppercase;letter-spacing:.5px;border-right:1px solid var(--border)}.chip:last-child{border-right:none}
  .chip.active{background:var(--accent-soft);color:var(--accent)}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th{color:var(--muted);font-weight:600;text-align:right;padding:8px 9px;font-size:9px;text-transform:uppercase;
    letter-spacing:.7px;border-bottom:1px solid var(--border);cursor:pointer;user-select:none;white-space:nowrap;background:#0c1119}
  th:first-child,td:first-child{text-align:left;padding-left:15px}th:last-child,td:last-child{padding-right:15px}.l{text-align:left!important}
  td{padding:7px 9px;text-align:right;border-bottom:1px solid rgba(27,37,53,.55);white-space:nowrap;font-family:var(--mono);font-size:12px}
  td.l{font-family:var(--sans)}
  tbody tr{cursor:pointer;transition:.08s}tbody tr:hover{background:var(--accent-soft)}tbody tr:last-child td{border-bottom:none}
  .tkr{font-family:var(--mono);font-weight:600;margin-right:7px;color:var(--text)}.sec{display:block;color:var(--muted);font-size:9.5px;font-weight:400;margin-top:2px;font-family:var(--sans)}
  .grade{display:inline-block;min-width:32px;text-align:center;padding:2px 6px;border-radius:2px;font-family:var(--mono);font-weight:700;font-size:11px}
  .sig{font-size:9px;padding:2px 6px;border-radius:2px;font-weight:700;letter-spacing:.5px;font-family:var(--mono)}
  .sig.LONG{background:rgba(34,224,161,.14);color:var(--green)}.sig.SHORT{background:rgba(255,84,112,.14);color:var(--red)}
  .sig.NEUTRAL{background:var(--panel2);color:var(--muted)}
  .own{display:inline-block;width:5px;height:5px;border-radius:50%;background:var(--accent);margin-left:5px;vertical-align:middle;box-shadow:0 0 5px var(--accent)}
  .fbars{display:flex;gap:2px;justify-content:flex-end}.fbar{width:4px;border-radius:0;background:var(--accent)}
  .themecard{background:var(--panel);border:1px solid var(--border);border-radius:3px;padding:0;margin-bottom:12px;overflow:hidden}
  .themecard .ph{font-size:9px;color:var(--accent);text-transform:uppercase;letter-spacing:1.2px;padding:9px 14px;border-bottom:1px solid var(--border);background:linear-gradient(180deg,rgba(52,210,232,.05),transparent)}
  .themecard h4{margin:12px 14px 6px;font-size:14px;letter-spacing:.3px}.themecard p{color:var(--muted);font-size:11.5px;line-height:1.6;margin:0 14px 9px}
  /* Collapsed themes: the whole header is the toggle. The default disclosure triangle is hidden
     (Safari needs the ::-webkit- rule) and replaced by a caret that rotates when open. */
  .themecard>summary{list-style:none;outline:none}
  .themecard>summary::-webkit-details-marker{display:none}
  .themecard>summary h4{margin:10px 14px 10px 30px;position:relative}
  .themecard>summary h4::before{content:'▸';position:absolute;left:-16px;color:var(--muted);font-size:11px;transition:transform .12s}
  .themecard[open]>summary h4::before{transform:rotate(90deg)}
  .themecard>summary:hover h4{color:var(--accent)}
  .ttk{display:inline-block;font-family:var(--mono);font-size:10.5px;background:var(--panel2);border:1px solid var(--border);border-radius:2px;padding:3px 6px;margin:0 4px 4px 0}
  .tnames{display:grid;grid-template-columns:repeat(auto-fill,minmax(212px,1fr));gap:8px;padding:0 14px 14px}
  .tn{background:var(--panel2);border:1px solid var(--border);border-radius:3px;padding:9px 11px;cursor:pointer;transition:.1s}
  .tn:hover{border-color:var(--accent);background:#11202c}
  .tn .tkr{font-family:var(--mono);font-size:12.5px}
  .tn-r{color:var(--muted);font-size:10.5px;line-height:1.45;margin-top:5px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .nb{font-size:7.5px;background:var(--accent);color:#04070b;padding:1px 5px;border-radius:2px;font-weight:700;letter-spacing:.5px;vertical-align:middle}
  .empty{color:var(--muted);font-size:12px;padding:22px;text-align:center}
  .modal{position:fixed;inset:0;background:rgba(3,6,10,.8);display:none;align-items:center;justify-content:center;z-index:50;padding:24px;backdrop-filter:blur(2px)}
  .modal.open{display:flex}
  .modal-card{background:var(--panel);border:1px solid #283750;border-radius:4px;width:min(880px,96vw);max-height:90vh;overflow:auto;
    box-shadow:0 0 0 1px rgba(52,210,232,.1),0 30px 80px -20px rgba(0,0,0,.85)}
  .mh{display:flex;align-items:flex-start;justify-content:space-between;padding:15px 20px;border-bottom:1px solid var(--border);position:sticky;top:0;background:#0c1119;z-index:2}
  .mh .x{cursor:pointer;color:var(--muted);font-size:20px;line-height:1;padding:4px 8px;border-radius:3px}.mh .x:hover{background:var(--panel2);color:var(--text)}
  .mb{padding:16px 20px}
  .mgrid{display:grid;grid-template-columns:1.4fr 1fr;gap:16px}@media(max-width:760px){.mgrid{grid-template-columns:1fr}}
  .metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--border);border:1px solid var(--border);border-radius:3px;overflow:hidden}
  .met{background:var(--panel2);padding:8px;text-align:center}
  .met .k{font-size:8.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}.met .v{font-family:var(--mono);font-weight:600;font-size:13px;margin-top:3px}
  .facrow{display:flex;align-items:center;gap:8px;margin:5px 0;font-size:11px}
  .facrow .fn{width:74px;color:var(--muted);text-transform:uppercase;font-size:9.5px;letter-spacing:.4px}.facrow .ftrack{flex:1;height:6px;background:var(--panel2);border-radius:0;overflow:hidden;border:1px solid var(--border)}
  .facrow .ftrack{display:block}.facrow .ffill{display:block;height:100%;border-radius:0}.facrow .fv{width:26px;text-align:right;font-family:var(--mono)}
  .desc{color:var(--muted);font-size:11.5px;line-height:1.65;margin-top:12px;padding:12px 14px;background:var(--panel2);border-radius:3px;border:1px solid var(--border);border-left:2px solid var(--border)}
  .askj{margin-top:12px;padding:10px 14px;background:var(--accent-soft);border:1px solid rgba(52,210,232,.25);border-left:3px solid var(--accent);border-radius:3px;font-size:11.5px;color:var(--accent)}
  /* ── Action panel — the 'do this now' bridge ── */
  .actpanel{border:1px solid rgba(34,224,161,.35);border-left:3px solid var(--green);border-radius:3px;background:linear-gradient(180deg,rgba(34,224,161,.05),var(--panel));padding:14px 16px;margin-bottom:16px}
  .sentpanel{border-radius:3px;padding:16px 18px;margin-bottom:16px;border:1px solid var(--red);border-left:4px solid var(--red);background:linear-gradient(180deg,rgba(255,84,112,.08),var(--panel))}
  .sentpanel.calm{border-color:rgba(34,224,161,.5);border-left-color:var(--green);background:linear-gradient(180deg,rgba(34,224,161,.05),var(--panel))}
  .sentpanel.rec{border-color:rgba(255,193,7,.5);border-left-color:#ffc107;background:linear-gradient(180deg,rgba(255,193,7,.06),var(--panel))}
  .sentstate{font-size:20px;font-weight:800;letter-spacing:1px}
  .sentladder{display:flex;gap:4px;margin:10px 0 4px}
  .sentladder span{flex:1;text-align:center;font-size:9.5px;letter-spacing:.5px;padding:4px 2px;border-radius:2px;background:rgba(255,255,255,.05);color:var(--muted)}
  .sentladder span.on{background:var(--red);color:#fff;font-weight:700}
  .sentladder span.on.g{background:var(--green)} .sentladder span.on.y{background:#ffc107;color:#000}
  .sentcols{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:12px}
  @media(max-width:900px){.sentcols{grid-template-columns:1fr}}
  .sentbox{background:rgba(0,0,0,.25);border-radius:3px;padding:10px 12px}
  .sentbox h4{margin:0 0 8px;font-size:11px;letter-spacing:1px;color:var(--muted)}
  .sentplay{font-size:13px;line-height:1.65}
  .sentheal{font-size:12px;line-height:1.9}
  .sentheal .met{color:var(--green)} .sentheal .unmet{color:var(--muted)}
  .sentevid{font-size:11.5px;color:var(--muted);line-height:1.7;margin-top:10px}
  .sentoutlook{margin-top:12px;padding:10px 12px;border-radius:3px;background:rgba(255,84,112,.10);font-size:13px;line-height:1.6}
  .sentpanel.calm .sentoutlook{background:rgba(34,224,161,.08)} .sentpanel.rec .sentoutlook{background:rgba(255,193,7,.08)}
  .acttop{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:6px;margin-bottom:10px}
  .acttitle{font-family:var(--mono);font-size:12px;font-weight:700;letter-spacing:1.5px;color:var(--green)}
  .actposture{font-size:11.5px;color:var(--muted)}.actposture b{color:var(--text)}
  .actcash{font-size:11px;color:var(--muted);margin-bottom:11px}
  .actcash input{width:118px;background:var(--panel2);border:1px solid var(--border);border-radius:3px;color:var(--text);font-family:var(--mono);font-size:11px;padding:3px 7px;margin:0 4px}
  .actrow{border:1px solid var(--border);border-radius:3px;background:var(--panel);padding:11px 13px;margin-bottom:8px;cursor:pointer;transition:border-color .12s}
  .actrow:hover{border-color:rgba(34,224,161,.5)}
  .actrow.lead{border-left:3px solid var(--green)}
  .acthd{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .actno{font-family:var(--mono);font-size:10px;color:var(--muted);background:var(--panel2);border:1px solid var(--border);border-radius:2px;width:16px;height:16px;display:inline-flex;align-items:center;justify-content:center}
  .acthd .tkr{font-size:14px}.actname{color:var(--muted);font-size:11px}
  .actmeta{font-size:11.5px;color:var(--muted);margin-top:7px;line-height:1.7}.actmeta b{color:var(--text);font-family:var(--mono)}
  .actmeta .warn{color:var(--amber)}
  .actthesis{font-size:11px;color:var(--muted);font-style:italic;margin-top:5px;line-height:1.5}
  .actnone{font-size:12.5px;color:var(--text);padding:6px 2px;line-height:1.6}
  .actfund{font-size:11px;color:var(--amber);margin-top:6px;padding:8px 11px;background:rgba(247,183,51,.08);border-radius:3px}
  .actstale{font-size:11px;color:var(--amber);margin:0 0 10px;padding:8px 11px;background:rgba(247,183,51,.1);border:1px solid rgba(247,183,51,.3);border-radius:3px;line-height:1.5}
  .actsub{font-size:9.5px;color:var(--muted);text-transform:uppercase;letter-spacing:1.1px;margin:16px 0 8px;padding-top:12px;border-top:1px solid var(--border)}
  .actlevel{font-size:11.5px;margin:0 0 8px;padding:9px 12px;border-radius:3px;line-height:1.55;cursor:pointer}
  .actlevel.stop_breach{color:var(--red);background:rgba(255,84,112,.10);border:1px solid rgba(255,84,112,.35)}
  .actlevel.target_hit,.actlevel.buy_zone{color:var(--green);background:rgba(34,224,161,.08);border:1px solid rgba(34,224,161,.3)}
  .actlevel.zone_blown{color:var(--muted);background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.14)}
  .actlevel b{color:var(--text)}
  .lvlpill{font-size:8px;font-weight:700;letter-spacing:.5px;padding:1px 5px;border-radius:2px;margin-left:5px;vertical-align:middle;font-family:var(--mono)}
  .lvlpill.stop_breach{background:rgba(255,84,112,.18);color:var(--red)}
  .lvlpill.target_hit{background:rgba(34,224,161,.16);color:var(--green)}
  .lvlpill.buy_zone{background:rgba(34,224,161,.16);color:var(--green)}
  .lvlpill.zone_blown{background:rgba(255,255,255,.07);color:var(--muted)}
  .acttrust{font-size:10.5px;color:var(--muted);margin-top:10px;padding-top:9px;border-top:1px solid var(--border);line-height:1.55}.acttrust b{color:var(--text)}
  .navcount{margin-left:auto;font-family:var(--mono);font-size:9.5px;background:var(--panel2);color:var(--accent);border:1px solid var(--border);border-radius:2px;padding:1px 6px}
  .news{margin-top:12px}
  .news .nh{font-size:9.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin-bottom:7px}
  .nart{display:block;padding:9px 11px;border:1px solid var(--border);border-left:2px solid var(--border);border-radius:3px;background:var(--panel2);margin-bottom:7px;transition:.1s}
  .nart:hover{border-left-color:var(--accent);border-color:var(--accent)}
  .nart .nt{font-size:12px;font-weight:500;line-height:1.4;color:var(--text)}
  .nart .ns{font-size:10.5px;color:var(--muted);line-height:1.5;margin-top:4px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .nart .nm{font-size:9.5px;color:#56627a;margin-top:5px;font-family:var(--mono);text-transform:uppercase;letter-spacing:.3px}
  .smart{margin-top:12px;border:1px solid var(--border);border-left:2px solid var(--amber);border-radius:3px;background:var(--panel2);padding:10px 12px}
  .smart .nh{font-size:9.5px;color:var(--amber);text-transform:uppercase;letter-spacing:.7px;margin-bottom:7px}
  .smart .row{display:flex;justify-content:space-between;align-items:center;padding:4px 0;font-size:11.5px;border-bottom:1px solid rgba(27,37,53,.5)}
  .smart .row:last-child{border-bottom:none}
  .act{font-size:8px;font-weight:700;letter-spacing:.5px;padding:1px 5px;border-radius:2px;font-family:var(--mono)}
  .act.NEW,.act.ADD{background:rgba(34,224,161,.16);color:var(--green)}
  .act.TRIM{background:rgba(255,84,112,.16);color:var(--red)}.act.HOLD{background:var(--bg);color:var(--muted)}
  .star{cursor:pointer;font-size:19px;line-height:1;padding:4px 9px;border-radius:3px;color:var(--muted);user-select:none}
  .star:hover{background:var(--panel2)}.star.on{color:var(--amber);text-shadow:0 0 8px rgba(247,183,51,.5)}
  .when{font-size:9px;padding:2px 6px;border-radius:2px;font-weight:700;letter-spacing:.3px;font-family:var(--mono)}
  .when.soon{background:rgba(247,183,51,.16);color:var(--amber)}.when.next{background:var(--accent-soft);color:var(--accent)}
  .when.past{background:var(--panel2);color:var(--muted)}
  .call{font-size:8.5px;font-weight:700;letter-spacing:.6px;padding:2px 6px;border-radius:2px;vertical-align:middle;white-space:nowrap;font-family:var(--mono);border:1px solid transparent}
  .call.BUY{background:rgba(34,224,161,.16);color:var(--green);border-color:rgba(34,224,161,.4)}
  .call.ADD{background:rgba(34,224,161,.1);color:var(--green)}
  .call.HOLD{background:var(--accent-soft);color:var(--accent)}
  .call.WATCH{background:rgba(95,108,126,.16);color:var(--muted)}
  .call.TRIM{background:rgba(247,183,51,.16);color:var(--amber);border-color:rgba(247,183,51,.4)}
  .call.EXIT{background:rgba(255,84,112,.18);color:var(--red);border-color:rgba(255,84,112,.5)}
  .call.AVOID{background:rgba(255,84,112,.16);color:var(--red);border-color:rgba(255,84,112,.4)}
  .call.UNVETTED{background:rgba(95,108,126,.10);color:var(--muted);border-color:rgba(95,108,126,.30)}
  .call.SHORT{background:rgba(255,84,112,.16);color:var(--red);border-color:rgba(255,84,112,.45)}
.call.COMPOUND{background:rgba(126,231,255,.15);color:var(--accent);border-color:rgba(126,231,255,.45);letter-spacing:.4px}
  .conv{font-size:8px;color:var(--muted);margin-left:5px;text-transform:uppercase;letter-spacing:.5px;font-family:var(--mono)}
  .riskhead{display:flex;gap:14px;margin-bottom:14px;align-items:stretch}@media(max-width:760px){.riskhead{flex-direction:column}}
  .rscore{flex:0 0 auto;width:154px;border:1px solid var(--border);border-radius:3px;background:var(--panel);padding:16px;text-align:center;display:flex;flex-direction:column;justify-content:center}
  .rscore .n{font-family:var(--mono);font-size:42px;font-weight:700;line-height:1}.rscore .d{font-size:9px;color:var(--muted);text-transform:uppercase;letter-spacing:1px;margin-top:4px}
  .rscore .lab{font-size:10px;letter-spacing:1.5px;text-transform:uppercase;margin-top:9px;font-weight:700;font-family:var(--mono)}
  .rverdict{flex:1;border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:3px;background:var(--panel);padding:14px 16px;display:flex;align-items:center;font-size:13px;line-height:1.55}
  .rrule{display:flex;align-items:center;gap:11px;padding:9px 14px;border-bottom:1px solid rgba(27,37,53,.55)}.rrule:last-child{border-bottom:none}
  .rdot{width:9px;height:9px;border-radius:50%;flex:0 0 auto}
  .rrule .rl{flex:1;font-size:12px}.rrule .rn{font-size:9.5px;color:var(--muted);margin-top:1px}
  .rrule .rv{font-family:var(--mono);font-size:13px;font-weight:600;width:66px;text-align:right}
  .d-ok{background:var(--green);box-shadow:0 0 6px var(--green)}.d-warn{background:var(--amber);box-shadow:0 0 6px var(--amber)}.d-alert{background:var(--red);box-shadow:0 0 6px var(--red)}.d-na{background:var(--muted)}
  .blocrow{display:flex;align-items:center;gap:10px;padding:8px 14px;border-bottom:1px solid rgba(27,37,53,.55);font-size:12px}.blocrow:last-child{border-bottom:none}
  .blocw{font-family:var(--mono);font-weight:700;width:48px;color:var(--amber)}
  .wbar{display:inline-block;height:7px;background:var(--accent);border-radius:0;vertical-align:middle}
  .btag{font-size:8px;font-weight:700;letter-spacing:.5px;padding:1px 4px;border-radius:2px;font-family:var(--mono);margin-left:5px}
  .btag.own{background:var(--accent-soft);color:var(--accent)}.btag.asym{background:rgba(247,183,51,.16);color:var(--amber)}
  .bnote{font-size:11px;color:var(--muted);padding:10px 14px;border:1px solid var(--border);border-left:3px solid var(--amber);border-radius:3px;background:var(--panel);margin-bottom:14px;line-height:1.5}
  .mrow{display:flex;align-items:center;gap:10px;padding:8px 14px;border-bottom:1px solid rgba(27,37,53,.55);font-size:12px}.mrow:last-child{border-bottom:none}
  .mrow .ml{flex:1}.mrow .mv{font-family:var(--mono);font-weight:600;width:80px;text-align:right}.mrow .mc{font-family:var(--mono);font-size:10.5px;width:90px;text-align:right;color:var(--muted)}
  .mdot{width:8px;height:8px;border-radius:50%;flex:0 0 auto}
  .mig{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:1px;background:var(--border);border:1px solid var(--border);border-radius:3px;overflow:hidden;margin-bottom:14px}
  .mim{background:var(--panel);padding:12px 14px}.mim .k{font-size:9.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}.mim .v{font-family:var(--mono);font-size:18px;font-weight:700;margin-top:4px}
  .rghero{display:flex;margin-bottom:16px;border:1px solid var(--border);border-radius:3px;overflow:hidden;background:var(--panel)}
  @media(max-width:900px){.rghero{flex-wrap:wrap}}
  .rghero .blk{padding:14px 18px;border-right:1px solid var(--border)}
  .rgsig{flex:0 0 auto;min-width:210px;border-left:4px solid var(--accent)}
  .rgsig .lab{font-size:9px;color:var(--muted);text-transform:uppercase;letter-spacing:1.2px}
  .rgsig .sig{font-size:23px;font-weight:700;letter-spacing:.5px;margin-top:5px}
  .rgsig .sc{font-family:var(--mono);font-size:12px;margin-top:4px;color:var(--muted)}
  .rgmid{flex:1;min-width:240px;display:flex;flex-direction:column;justify-content:center;gap:8px}
  .rgalloc{display:flex;height:24px;border-radius:2px;overflow:hidden;border:1px solid var(--border)}
  .rgalloc div{display:flex;align-items:center;justify-content:center;font-family:var(--mono);font-size:10px;font-weight:600}
  .rgalloc .eq{background:rgba(52,210,232,.22);color:var(--accent)}.rgalloc .csh{background:var(--panel2);color:var(--muted)}
  .rgnote{font-size:11.5px;color:var(--text);line-height:1.5}
  .rgright{flex:0 0 auto;width:215px;border-right:none;display:flex;flex-direction:column;justify-content:center;gap:4px}
  .rgright .t{font-size:9px;color:var(--muted);text-transform:uppercase;letter-spacing:.8px}
  .rgind{display:flex;align-items:center;gap:10px;padding:9px 14px;border-bottom:1px solid rgba(27,37,53,.55)}
  .rgind:last-child{border-bottom:none}
  .rgind .nm{width:118px;font-size:11.5px;text-transform:capitalize}
  .rgind .track{display:block;flex:1;height:8px;background:var(--panel2);border:1px solid var(--border);border-radius:0;overflow:hidden}
  .rgind .fill{display:block;height:100%}.rgind .vv{width:34px;text-align:right;font-family:var(--mono);font-size:12px}
  .rgind .nt{width:230px;font-size:10.5px;color:var(--muted);text-align:right}
  @media(max-width:760px){.rgind .nt{display:none}}
</style></head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand"><div class="logo">J</div><div><b>JARVIS</b><span>TERMINAL</span></div></div>
    <nav class="nav" id="nav">
      <a data-sec="dashboard" class="active"><span class="ic">&#9638;</span>Dashboard</a>
      <a data-sec="brief"><span class="ic">&#9993;</span>Market Brief</a>
      <a data-sec="regime"><span class="ic">&#9678;</span>Macro &amp; Regime <span class="navcount" id="rg-label"></span></a>
      <a data-sec="book"><span class="ic">&#9635;</span>My Book</a>
      <a data-sec="risk"><span class="ic">&#9888;</span>Risk <span class="navcount" id="rk-count"></span></a>
      <a data-sec="build"><span class="ic">&#9874;</span>Build</a>
      <a data-sec="calls"><span class="ic">&#9873;</span>Jarvis Calls <span class="navcount" id="cl-count"></span></a>
      <a data-sec="ideas"><span class="ic">&#9650;</span>Top Longs</a>
      <a data-sec="puts"><span class="ic">&#9660;</span>Top Puts</a>
      <a data-sec="themes"><span class="ic">&#9211;</span>Themes</a>
      <a data-sec="earnings"><span class="ic">&#9202;</span>Events</a>
    </nav>
    <div class="side-foot" id="foot"></div>
  </aside>
  <main class="main">
    <div class="topbar"><div><h1 id="ttl">Dashboard</h1><div class="sub" id="sub"></div></div><div class="badges" id="badges"></div></div>
    <!-- Age of THIS PAGE, not of the data. Sits above every tab (not just Dashboard) because a
         stale build misleads the Risk and Calls tabs exactly as much. Hidden when fresh. -->
    <div id="freshbar" style="display:none;margin:0 0 12px;padding:8px 12px;border:1px solid;border-radius:6px;font-size:12.5px;line-height:1.6"></div>
    <section class="section active" id="sec-dashboard">
      <div id="action-panel"></div>
      <div id="regime-hero"></div>
      <div class="kpis" id="kpis"></div>
      <div class="grid2">
        <div class="card"><h3>Portfolio Performance <span class="chips" id="perfchips"></span></h3><div id="perf"></div></div>
        <div class="card"><h3>Allocation <span class="muted" id="allocsub"></span></h3><div id="donut"></div></div>
      </div>
      <!-- The full holdings table lives on the My Book tab. It used to render here too, byte for
           byte identical, which pushed the Market Tape a screen further down for no new information.
           The KPIs + allocation donut above already give the book's shape at a glance. -->
      <div class="card" style="margin-top:14px"><h3>Market Tape <span class="muted">Fed speak, inflation, macro movers — what you should know today</span></h3><div id="mktnews-wrap"></div></div>
    </section>
    <section class="section" id="sec-book">
      <div class="card"><h3>Holdings <span class="muted">click a row to drill down</span></h3><div id="book-wrap"></div></div>
      <div class="card" style="margin-top:14px"><h3>Options</h3><div id="opt-wrap"></div></div>
    </section>
    <section class="section" id="sec-ideas"><div class="card"><h3>Top Longs <span class="muted">highest-graded · click to drill down</span></h3><div id="longs-wrap"></div></div></section>
    <section class="section" id="sec-puts"><div class="card"><h3>Top Puts <span class="muted">weakest-graded · click to drill down</span></h3><div id="puts-wrap"></div></div></section>
    <section class="section" id="sec-themes"><div id="themes-wrap"></div></section>
    <section class="section" id="sec-brief"><div id="brief-wrap"></div></section>
    <section class="section" id="sec-regime"><div id="regime-wrap"></div></section>
    <section class="section" id="sec-build"><div id="build-wrap"></div></section>
    <section class="section" id="sec-risk"><div id="risk-wrap"></div></section>
    <section class="section" id="sec-calls"><div class="card"><h3>Jarvis Calls <span class="muted" id="calls-sub"></span></h3><div id="calls-wrap"></div></div>
      <div class="card" style="margin-top:14px"><h3>Closed Calls <span class="muted" id="closed-sub">the learning ledger — what happened when a call changed</span></h3><div id="closed-wrap"></div></div></section>
    <section class="section" id="sec-earnings"><div class="card"><h3>Events &amp; Catalysts <span class="muted" id="earn-sub"></span></h3><div id="earn-wrap"></div></div></section>
  </main>
</div>
<div class="modal" id="modal"><div class="modal-card">
  <div class="mh"><div id="m-title"></div><div style="display:flex;align-items:center;gap:2px"><div class="x" onclick="closeModal()">&times;</div></div></div>
  <div class="mb" id="m-body"></div>
</div></div>
<script>
const DATA = __DATA__;
const $ = s => document.querySelector(s);
const fmt = (n,d=2) => (n==null||isNaN(n))?'—':Number(n).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const money = n => (n==null||isNaN(n))?'—':'$'+fmt(n,2);
const moneyK = n => Math.abs(n)>=1000?'$'+fmt(n/1000,1)+'k':'$'+fmt(n,0);
const pct = n => (n==null||isNaN(n))?'—':(n>=0?'+':'')+fmt(n,2)+'%';
const cls = n => n>0?'up':(n<0?'down':'');
// Valuation-multiple display (P/E, Fwd P/E, EV/EBITDA, P/B): a multiple is meaningless when the
// denominator is ~zero or negative (it explodes to hundreds/thousands or goes negative). Show
// 'n/m' (not meaningful) instead of a fake number that looks like a real signal.
const xFmt = v => (v==null||isNaN(v)||v<=0)?'—':(v>150?'n/m':fmt(v,1)+'x');
function gColor(g){if(g==null)return '#2a3445';g=Math.max(0,Math.min(100,g));const L=(a,b,t)=>a+(b-a)*t;let c1,c2,t;
  if(g<48){c1=[251,113,133];c2=[251,191,36];t=(g-30)/18;}else{c1=[251,191,36];c2=[52,211,153];t=(g-48)/14;}
  t=Math.max(0,Math.min(1,t));return `rgb(${Math.round(L(c1[0],c2[0],t))},${Math.round(L(c1[1],c2[1],t))},${Math.round(L(c1[2],c2[2],t))})`;}
function pill(g){if(g==null)return '<span class="grade" style="background:#1a2230;color:#7d8a9c">—</span>';const c=gColor(g);return `<span class="grade" style="background:${c}22;color:${c}">${Number(g).toFixed(0)}</span>`;}
function callPill(c){return c?`<span class="call ${c}">${c}</span>`:'';}
// Loud conviction state for idea rows: a GRADE is just the screen, this is the verdict.
function convBadge(s){const c=s.call;
  if(!c)return '<span class="call UNVETTED" title="Scored by the model but NOT researched by Jarvis yet — a screen, not a buy signal. Run /jarvis-longs.">UNVETTED</span>';
  if(c==='BUY')return `<span class="call BUY">BUY</span>${s.conviction?`<span class="conv">${s.conviction} conv</span>`:''}`;
  if(c==='SHORT')return `<span class="call SHORT">SHORT</span>${s.conviction?`<span class="conv">${s.conviction} conv</span>`:''}`;
  if(c==='WATCH')return `<span class="call WATCH">WATCH</span><span class="conv" style="color:var(--amber)">not now</span>`;
  return `<span class="call ${c}">${c}</span>${s.conviction?`<span class="conv">${s.conviction}</span>`:''}`;}
function spark(v,w=64,h=20,stroke){if(!v||v.length<2)return '';const mn=Math.min(...v),mx=Math.max(...v),r=(mx-mn)||1;
  const col=stroke||(v[v.length-1]>=v[0]?'var(--green)':'var(--red)');
  const p=v.map((x,i)=>`${(i/(v.length-1)*w).toFixed(1)},${(h-(x-mn)/r*h).toFixed(1)}`).join(' ');
  return `<svg width="${w}" height="${h}" style="vertical-align:middle"><polyline points="${p}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round"/></svg>`;}
function fbars(f){const o=['momentum','value','quality','growth','revisions','sentiment','short','insider','institutional'];
  return '<div class="fbars" title="'+o.map(k=>k+':'+(f[k]==null?'—':Math.round(f[k]))).join('  ')+'">'+
    o.map(k=>{const v=Math.max(0,Math.min(100,f[k]||0));return `<div class="fbar" style="height:${4+v/100*13}px;opacity:${0.35+v/100*0.6}"></div>`;}).join('')+'</div>';}

function renderKPIs(){const k=DATA.kpis;const cards=[
  {lbl:'Portfolio Value',big:money(k.value),delta:`<span style="color:var(--muted)">${k.num_positions} positions</span>`,spark:DATA.equity.map(e=>e.equity)},
  {lbl:'Day Change',big:money(k.day_d),delta:`<span class="${cls(k.day_pct)}">${pct(k.day_pct)}</span>`,cl:cls(k.day_d)},
  {lbl:'Return · book'+(k.ret_since?` since ${k.ret_since}`:''),big:money(k.ret_d),delta:`<span class="${cls(k.ret_pct)}">${pct(k.ret_pct)}</span> <span style="color:var(--muted)">excl. adds</span>`,cl:cls(k.ret_d)},
  // "$0.00" for options was a plausible default, not a fact: the sync carries no option marks and
  // its avg_price units are ambiguous, so the value is UNKNOWN, not zero. House rule — show n/a.
  {lbl:'Options',big:(k.opt_val?money(k.opt_val):(k.num_options?'n/a':money(0))),
   delta:`<span style="color:var(--muted)">${k.num_options} contract${k.num_options===1?'':'s'}${k.num_options&&!k.opt_val?' · not valued':''}</span>`}];
  $('#kpis').innerHTML=cards.map(c=>`<div class="kpi"><div class="lbl">${c.lbl}</div><div class="big ${c.cl||''}">${c.big}</div><div class="delta">${c.delta||''}</div>${c.spark?`<div class="spark">${spark(c.spark,84,28,'var(--accent)')}</div>`:''}</div>`).join('');}

function renderPerf(useFull){let eq=(useFull?DATA.equity_full:DATA.equity)||[];
  if(!eq||eq.length<2){$('#perf').innerHTML='<div class="empty">Equity curve fills in as the daily refresh records your book each day.</div>';$('#perfchips').innerHTML='';return;}
  const W=620,H=205,P=8,vals=eq.map(e=>e.equity),mn=Math.min(...vals),mx=Math.max(...vals),r=(mx-mn)||1;
  const x=i=>P+i/(eq.length-1)*(W-2*P),y=v=>P+(1-(v-mn)/r)*(H-2*P-16);
  const line=eq.map((e,i)=>`${x(i).toFixed(1)},${y(e.equity).toFixed(1)}`).join(' ');
  const area=`${P},${H-16} `+line+` ${W-P},${H-16}`;const up=vals[vals.length-1]>=vals[0],col=up?'var(--green)':'var(--red)';
  $('#perf').innerHTML=`<svg viewBox="0 0 ${W} ${H}" width="100%" preserveAspectRatio="none" style="display:block">
    <defs><linearGradient id="ag" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${up?'rgba(52,211,153,.22)':'rgba(251,113,133,.22)'}"/><stop offset="1" stop-color="rgba(0,0,0,0)"/></linearGradient></defs>
    <polygon points="${area}" fill="url(#ag)"/><polyline points="${line}" fill="none" stroke="${col}" stroke-width="2" stroke-linejoin="round"/>
    <circle cx="${x(eq.length-1)}" cy="${y(vals[vals.length-1])}" r="3.5" fill="${col}"/></svg>
    <div class="num" style="display:flex;justify-content:space-between;color:var(--muted);font-size:10px;margin-top:2px"><span>${eq[0].date}</span><span>${moneyK(mn)} – ${moneyK(mx)}</span><span>${eq[eq.length-1].date}</span></div>`;
  $('#perfchips').innerHTML=`<span class="chip ${!useFull?'active':''}" data-f="0">Book</span><span class="chip ${useFull?'active':''}" data-f="1">All</span>`;
  $('#perfchips').querySelectorAll('.chip').forEach(ch=>ch.onclick=()=>renderPerf(ch.dataset.f==='1'));}

function renderDonut(){const a=DATA.alloc;if(!a||!a.length){$('#donut').innerHTML='<div class="empty">No holdings.</div>';return;}
  const C=110,R=66,r=44,cir=2*Math.PI*((R+r)/2),sw=R-r;let off=0;
  const segs=a.map(s=>{const dash=s.pct/100*cir;const g=`<circle cx="${C}" cy="${C}" r="${(R+r)/2}" fill="none" stroke="${s.color}" stroke-width="${sw}" stroke-dasharray="${dash} ${cir-dash}" stroke-dashoffset="${-off}" transform="rotate(-90 ${C} ${C})"/>`;off+=dash;return g;}).join('');
  const legend=a.slice(0,7).map(s=>`<div style="display:flex;justify-content:space-between;font-size:11.5px;padding:2px 0"><span><span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${s.color};margin-right:7px"></span>${s.sector}</span><span class="num" style="color:var(--muted)">${s.pct}%</span></div>`).join('');
  $('#allocsub').textContent=DATA.kpis.num_positions+' positions';
  $('#donut').innerHTML=`<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><svg width="200" height="200" viewBox="0 0 220 220" style="flex:0 0 auto">${segs}<text x="${C}" y="${C-4}" text-anchor="middle" fill="var(--text)" font-size="16" font-weight="700" font-family="var(--mono)">${moneyK(DATA.kpis.value)}</text><text x="${C}" y="${C+14}" text-anchor="middle" fill="var(--muted)" font-size="10">TOTAL</text></svg><div style="flex:1;min-width:140px">${legend}</div></div>`;}

function holdRows(list){if(!list.length)return '<div class="empty">No holdings. Ask Claude Code to "sync my Robinhood".</div>';
  return `<table><thead><tr><th class="l" data-k="ticker">Ticker</th><th data-k="grade">Grade</th><th data-k="shares">Shares</th><th data-k="price">Price</th><th data-k="day">Day</th><th data-k="pe">P/E</th><th data-k="value">Value</th><th data-k="pl_d" title="unrealized profit/loss vs your average cost">P/L</th><th data-k="pl_pct" title="unrealized profit/loss %, vs your average cost">P/L %</th><th data-k="weight">Weight</th><th>30d</th></tr></thead><tbody>`+
    list.map(h=>`<tr onclick="openModal('${h.ticker}')"><td class="l"><span class="tkr">${h.ticker}</span>${h.is_fund?` <span class="sig SHORT" title="${h.sec_type} — a fund, not a company. It has no earnings and no fundamentals, so a factor grade would be meaningless.">${h.sec_type}</span>`:''}${h.call?' '+callPill(h.call):''}<span class="sec">${h.sector}</span></td><td>${h.is_fund?'<span style="color:var(--muted)" title="not applicable — a fund has no fundamentals to grade">n/a</span>':pill(h.grade)}</td><td class="num">${fmt(h.shares,h.shares<10?3:0)}</td><td class="num">${money(h.price)}</td><td class="num ${cls(h.day)}">${pct(h.day)}</td><td class="num">${xFmt(h.pe)}</td><td class="num">${money(h.value)}</td><td class="num ${h.pl_d!=null?cls(h.pl_d):''}" title="${h.cost==null?'cost basis arrives on the next Robinhood re-sync':'avg cost $'+fmt(h.cost,2)}">${h.pl_d!=null?money(h.pl_d):'—'}</td><td class="num ${h.pl_pct!=null?cls(h.pl_pct):''}">${h.pl_pct!=null?pct(h.pl_pct):'—'}</td><td class="num">${fmt(h.weight,1)}%</td><td>${spark(h.spark)}</td></tr>`).join('')+`</tbody></table>`;}

function fnum(v){return v==null?'<td class="num" style="color:#5c6675">—</td>':`<td class="num" style="color:${gColor(v)}">${Math.round(v)}</td>`;}
function ideaRows(list){if(!list.length)return '<div class="empty">No graded names yet — run a refresh.</div>';
  return `<table><thead><tr><th class="l" data-k="ticker">Name</th><th data-k="grade">Grade</th><th data-k="price">Price</th><th data-k="pe">P/E</th><th data-k="mom">Mom</th><th data-k="val">Val</th><th data-k="qual">Qual</th><th data-k="grow">Grow</th><th class="l" data-k="sector">Sector</th><th>30d</th></tr></thead><tbody>`+
    list.map(s=>`<tr onclick="openModal('${s.ticker}')"><td class="l"><span class="tkr">${s.ticker}${s.owned?'<span class="own" title="you own this"></span>':''}</span> ${convBadge(s)}<span class="sec">${(s.name||'').slice(0,24)}</span></td><td>${pill(s.grade)}</td><td class="num">${money(s.price)}</td><td class="num">${xFmt(s.pe)}</td>${fnum(s.mom)}${fnum(s.val)}${fnum(s.qual)}${fnum(s.grow)}<td class="l" style="color:var(--muted);font-size:11px">${s.sector}</td><td>${spark(s.spark)}</td></tr>`).join('')+`</tbody></table>`;}

// Columns render only where the sync actually supplies them — strike and side are not in the
// Robinhood export, so showing empty columns for them just widened the table with nothing.
function optRows(list){if(!list.length)return '<div class="empty">No options.</div>';
  const has=k=>list.some(o=>o[k]!=null&&o[k]!=='');
  const S=has('strike'),SD=has('side');
  return `<table><thead><tr><th class="l">Underlying</th><th>Type</th>${S?'<th>Strike</th>':''}<th>Expiry</th><th>Qty</th>${SD?'<th>Side</th>':''}<th>Avg price</th><th>Cost</th></tr></thead><tbody>`+
    list.map(o=>{const isCall=(o.type||'').toLowerCase()==='call',isLong=(o.type||o.side||'').toLowerCase()==='long',bull=(isCall||isLong);
    return `<tr onclick="openModal('${o.ticker}')"><td class="l"><span class="tkr">${o.ticker}</span></td><td><span class="sig ${bull?'LONG':'SHORT'}" title="${bull?'bullish position':'bearish position'}">${(o.type||'—').toUpperCase()}</span></td>${S?`<td class="num">${o.strike!=null?'$'+fmt(o.strike,1):'—'}</td>`:''}<td class="num" style="color:var(--muted)">${o.expiry||'—'}</td><td class="num">${o.qty!=null?o.qty:'—'}</td>${SD?`<td class="num">${o.side||'—'}</td>`:''}<td class="num">${o.price!=null?money(o.price):'—'}</td><td class="num">${o.notional?money(o.notional):'—'}</td></tr>`;}).join('')+`</tbody></table>`
    +`<div style="color:var(--muted);font-size:10.5px;margin-top:6px">From your last Robinhood sync. Live option marks are not fetched (no keyless feed), so there is no current value or day change — and <b>Cost is left blank on purpose</b>: the sync does not say whether its avg price is per share or per contract, and those differ by 100×. Ask for a re-sync if you want these sized.</div>`;}

// ---- Market Brief tab. The order is fixed on purpose (tape -> internals -> sectors -> your book
// -> bottom line): a letter you read the same way every day is a letter you actually read.
const _QC={LEADING:'var(--green)',IMPROVING:'var(--accent)',WEAKENING:'var(--amber)',LAGGING:'var(--red)'};
function _bn(v,d,suf){return v==null?'<span class="muted">n/a</span>':
  `<span style="color:${v>0?'var(--green)':v<0?'var(--red)':'var(--text)'}">${v>0?'+':''}${v.toFixed(d==null?2:d)}${suf||''}</span>`;}
function _md(s){return String(s).replace(/\*\*(.+?)\*\*/g,'<b style="color:var(--text)">$1</b>');}
function renderBrief(){
  const B=DATA.brief;
  if(!B){$('#brief-wrap').innerHTML='<div class="card"><div class="empty">Brief unavailable — <b>market_brief.py</b> failed to run at build time. Nothing is being hidden; there is simply no brief for this refresh.</div></div>';return;}
  const b=B.bottom_line||{};
  const U={pct:'%',bp:'bp',pt:'pts'};
  const tape=B.tape.map(r=>`<tr><td style="text-align:left">${r.label}${r.stale?' <span class="muted" title="last close older than the market\'s latest date — excluded from every claim">STALE</span>':''}</td>
    <td>${r.last==null?'n/a':r.last.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})}</td>
    <td>${_bn(r['1d'],2)}</td><td>${_bn(r['1w'],2)}</td><td>${_bn(r['1m'],2)}</td><td>${_bn(r['3m'],2)}</td>
    <td class="muted" style="text-align:left">${U[r.unit]||''} · ${r.why}</td></tr>`).join('');

  const inter=Object.keys(B.internals).map(k=>{const v=B.internals[k];
    return `<tr><td style="text-align:left">${k.replace(/_/g,' ')}</td><td>${_bn(v['1m'],2,'pp')}</td><td>${_bn(v['3m'],2,'pp')}</td>
      <td class="muted" style="text-align:left;white-space:normal">${v.means}</td></tr>`;}).join('');

  // Outside ideas that passed our own test (tested_signals.py). Missing = say so, never hide the card.
  const T=B.tested;
  const tcol=r=>r.state==='IN'?'var(--green)':r.state==='OUT'?'var(--red)':'var(--muted)';
  const tested=!T?'<div class="empty">n/a — the tested-signals read failed this run. Nothing is being hidden.</div>':
    (T.trend_gate||[]).map(r=>`<div style="margin-bottom:10px;font-size:12.5px;line-height:1.65"><b style="color:${tcol(r)}">${escH(r.state||'n/a')}</b> · ${escH(r.line)}</div>`).join('')
    +(T.midterm?`<div style="margin-bottom:10px;font-size:12.5px;line-height:1.65"><b style="color:var(--amber)">BASE RATE</b> · ${escH(T.midterm.line)}</div>`:'')
    +`<div class="muted" style="font-size:10.5px;line-height:1.6">Tested and dropped: the yield curve as an 18-month clock, net liquidity → inflation, the KOSPI canary, credit widening while stocks rise. Source: ${escH(T.source)}${T.evidence_ok?'':' · <span style="color:var(--amber)">evidence file missing</span>'}</div>`;

  const hcol=h=>h==null?'var(--muted)':h>=65?'var(--green)':h>=55?'var(--accent)':h>=45?'var(--amber)':'var(--red)';
  const secs=B.sectors.map(s=>`<tr>
    <td style="text-align:left">${s.sector}${s.book_weight?` <span style="color:var(--accent);font-size:10px">you ${s.book_weight.toFixed(1)}%</span>`:''}</td>
    <td><b style="color:${hcol(s.health)}">${s.health==null?'n/a':s.health.toFixed(0)}</b></td>
    <td style="color:${_QC[s.quadrant]||'var(--muted)'};font-size:10px">${s.quadrant||'n/a'}</td>
    <td>${_bn(s.rel_1m,2)}</td><td>${_bn(s.rel_3m,2)}</td>
    <td>${s.pct_above_50==null?'<span class="muted">n/a</span>':s.pct_above_50.toFixed(0)+'%'}</td>
    <td>${s.pct_above_200==null?'<span class="muted">n/a</span>':s.pct_above_200.toFixed(0)+'%'}</td>
    <td>${s.rev_breadth==null?'<span class="muted">n/a</span>':s.rev_breadth.toFixed(0)+'%'}</td>
    <td class="muted" style="text-align:left;white-space:normal;font-family:var(--sans)">${s.verdict}</td></tr>`).join('');

  const tens=B.sectors.filter(s=>s.tension);
  const bk=B.book||{};
  const own=(bk.overlay||[]).map(o=>`<tr><td style="text-align:left">${o.sector}</td><td>${o.weight.toFixed(1)}%</td>
    <td>${o.health==null?'n/a':o.health.toFixed(0)}</td><td class="muted" style="text-align:left;white-space:normal;font-family:var(--sans)">${o.verdict}</td></tr>`).join('')
    +(bk.funds||[]).map(f=>`<tr><td style="text-align:left">${f.ticker}</td><td>${f.weight.toFixed(1)}%</td><td class="muted">—</td>
    <td class="muted" style="text-align:left;font-family:var(--sans)">thematic fund — not a GICS sector, so it carries no sector verdict by design</td></tr>`).join('');

  const list=(a,sym,col)=>(a&&a.length?a:['<i class="muted">nothing flagged</i>']).map(x=>
    `<li style="margin:0 0 9px 0"><span style="color:${col};font-weight:700;margin-right:7px">${sym}</span>${_md(x)}</li>`).join('');

  $('#brief-wrap').innerHTML=`
  <div class="card"><h3>The Tape <span class="muted">data as of ${B.as_of} · yields in basis points, VIX in points — a rate move is not a percent return</span></h3>
    <table><thead><tr><th style="text-align:left">&nbsp;</th><th>last</th><th>1d</th><th>1w</th><th>1m</th><th>3m</th><th style="text-align:left">what it tells you</th></tr></thead><tbody>${tape}</tbody></table></div>

  <div class="card" style="margin-top:14px"><h3>What the market is paying for <span class="muted">the divergences that matter more than the index level</span></h3>
    <table><thead><tr><th style="text-align:left">&nbsp;</th><th>1m</th><th>3m</th><th style="text-align:left">so what</th></tr></thead><tbody>${inter}</tbody></table></div>

  <div class="card" style="margin-top:14px"><h3>Tested outside signals <span class="muted">Bravos ideas that passed this terminal's own test · a read with its sample size, not a call · your stops and Sentinel govern your book</span></h3>
    <div style="padding:14px 16px">${tested}</div></div>

  <div class="card" style="margin-top:14px"><h3>Sector health — all 11 <span class="muted">breadth is % of the sector's OWN constituents above their own 50d / 200d — not the ETF · rev = share of analyst revisions going up</span></h3>
    <table><thead><tr><th style="text-align:left">sector</th><th>health</th><th style="text-align:left">rotation</th><th>rel 1m</th><th>rel 3m</th><th>&gt;50d</th><th>&gt;200d</th><th>rev</th><th style="text-align:left">read</th></tr></thead><tbody>${secs}</tbody></table></div>

  ${tens.length?`<div class="card" style="margin-top:14px"><h3>Sectors arguing with themselves <span class="muted">where the average hides the trade</span></h3>
    <div style="padding:14px 16px">${tens.map(s=>`<div style="margin-bottom:10px;font-size:12.5px;line-height:1.65"><b style="color:${_QC[s.quadrant]||'var(--text)'}">${s.sector}</b> — ${s.tension}</div>`).join('')}</div></div>`:''}

  <div class="card" style="margin-top:14px"><h3>Your book against that <span class="muted">${bk.gross?`gross $${Math.round(bk.gross).toLocaleString()} · synced ${bk.synced_at||'—'}`:'no synced positions'}${bk.covered_pct!=null?` · sector view covers ${bk.covered_pct.toFixed(0)}% of gross`:''}</span></h3>
    <table><thead><tr><th style="text-align:left">sector</th><th>your weight</th><th>health</th><th style="text-align:left">read</th></tr></thead><tbody>${own||'<tr><td class="empty" colspan="4">no positions mapped</td></tr>'}</tbody></table>
    ${bk.unmapped&&bk.unmapped.length?`<div style="padding:10px 16px;color:var(--amber);font-size:11px">No sector on file — invisible to this table: ${bk.unmapped.join(', ')}</div>`:''}</div>

  <div class="card" style="margin-top:14px;border-color:var(--accent)"><h3 style="color:var(--accent)">The bottom line</h3>
    <div class="grid2" style="padding:14px 16px;gap:16px">
      <div><div style="font-size:10px;text-transform:uppercase;letter-spacing:.09em;color:var(--green);margin-bottom:10px">What's good</div>
        <ul style="list-style:none;padding:0;margin:0;font-size:12.5px;line-height:1.62">${list(b.good,'+','var(--green)')}</ul></div>
      <div><div style="font-size:10px;text-transform:uppercase;letter-spacing:.09em;color:var(--red);margin-bottom:10px">What's bad</div>
        <ul style="list-style:none;padding:0;margin:0;font-size:12.5px;line-height:1.62">${list(b.bad,'–','var(--red)')}</ul></div>
    </div>
    <div style="padding:0 16px 14px"><div style="font-size:10px;text-transform:uppercase;letter-spacing:.09em;color:var(--amber);margin-bottom:10px">What this means for you</div>
      <ul style="list-style:none;padding:0;margin:0;font-size:12.5px;line-height:1.62">${list(b.means,'&rsaquo;','var(--amber)')}</ul></div>
    <!-- The Brief no longer issues its own "YOUR MOVE TODAY". It used to, and it disagreed with the
         Dashboard's: the Brief said "answer 3 breached stops", the Dashboard said "EXIT 4 names".
         Both true, neither final. The single ranked answer lives on the Dashboard; this reads as
         what it is — the evidence the answer was drawn from. -->
    <div style="margin:0 16px 16px;padding:12px 16px;background:rgba(255,255,255,.02);border:1px solid var(--border);border-radius:3px">
      <div style="font-size:10px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);margin-bottom:6px">What this points at</div>
      <div style="font-size:12.5px;color:var(--muted);line-height:1.62">${b.move_why||b.move||'—'}
        <span style="color:var(--text)"> Your ranked to-do list is on the <b style="color:var(--accent)">Dashboard</b>.</span></div></div>
    <div style="padding:0 16px 14px;font-size:10.5px;color:var(--muted);line-height:1.6">
      Read of the evidence, not a forecast. Facts refresh with the daily run; the narrative behind them is
      <b style="color:var(--accent)">/jarvis-brief</b> in Claude Code, which adds live research and cites it.</div>
  </div>
  ${B.stale_series&&B.stale_series.length?`<div style="margin-top:12px;font-size:11px;color:var(--amber)">Stale inputs, excluded from every claim above: ${B.stale_series.join(', ')}</div>`:''}`;
}

function renderThemes(){
  if(!DATA.themes.length){$('#themes-wrap').innerHTML='<div class="card"><div class="empty">Library empty. In Claude Code, run <b>/jarvis-themes</b> to discover emerging-moat names.</div></div>';return;}
  const NB='<span class="nb">NEW</span>';
  const total=DATA.themes.reduce((a,t)=>a+t.names.length,0);
  const nstale=DATA.themes.filter(t=>t.stale).length;
  // Collapsed by default. 11 themes x 62 names as one open scroll meant the tab was read once and
  // never again; a fresh theme still opens on its own so what's current is in front of you.
  $('#themes-wrap').innerHTML=`<div style="color:var(--muted);font-size:12px;margin-bottom:12px">${DATA.themes.length} themes · ${total} names in your library${nstale?` · <span style="color:var(--amber)">${nstale} not re-confirmed in ${'>'}45 days</span>`:''} — click a theme to open it. Run <b style="color:var(--accent)">/jarvis-themes</b> in Claude Code to refresh them (they accumulate, nothing gets wiped)</div>`+
    DATA.themes.map(t=>{
      const names=t.names.map(n=>{const d=DATA.details[n.ticker]||{};return `<div class="tn" onclick="openModal('${n.ticker}')">
        <div style="display:flex;align-items:center;gap:7px"><span class="tkr">${n.ticker}</span>${d.grade!=null?pill(d.grade):''}${n.new?NB:''}${d.owned?'<span class="own" title="you own this"></span>':''}</div>
        <div class="tn-r">${n.reason||n.moat||''}</div></div>`;}).join('');
      const age=t.age_days==null?'':(t.stale
        ? ` · <span style="color:var(--amber)" title="Last confirmed by a /jarvis-themes run ${t.age_days} days ago. The phase label above describes the theme as it was THEN.">STALE — ${t.age_days}d since last confirmed</span>`
        : ` · <span style="color:var(--muted)">confirmed ${t.age_days}d ago</span>`);
      return `<details class="themecard"${t.stale?'':' open'}>
        <summary style="cursor:pointer;list-style:none">
          <div class="ph">${t.phase||'Theme'} · discovered ${t.first_seen||'—'}${t.new?' '+NB:''}${age}</div>
          <h4>${t.name} <span style="color:var(--muted);font-weight:400;font-size:11px">${t.names.length} names</span></h4>
        </summary>
        ${t.thesis?`<p>${t.thesis}</p>`:''}${t.macro?`<p style="font-size:11px;color:#5c6675;margin-top:-4px">🌐 ${t.macro}</p>`:''}
        <div class="tnames">${names}</div></details>`;
    }).join('');}

// Per-factor staleness: WEEKLY data steps (fundamentals/insider/13F/estimates/short/sentiment)
// are allowed to be a few days old by design — but the owner should be able to SEE that, not
// just trust a hidden freshness window. >10d (the step should have refreshed by then) -> amber.
const _AGE_LABELS={fundamentals:'fundamentals',insider:'insider',institutional:'13F',estimates:'estimates',earnings:'earnings',short:'short',sentiment:'sentiment'};
function dataAgeLine(){const ages=DATA.data_ages||{};const ref=DATA.scored_date;
  if(!ref||!Object.keys(ages).length)return '';
  const refD=new Date(ref+'T00:00:00');
  const bits=Object.keys(_AGE_LABELS).filter(k=>ages[k]).map(k=>{
    const d=Math.max(0,Math.round((refD-new Date(ages[k]+'T00:00:00'))/86400000));
    const stale=d>10;
    return `<span style="${stale?'color:var(--amber)':''}" title="${_AGE_LABELS[k]} data last refreshed ${ages[k]}${stale?' — older than expected':''}">${_AGE_LABELS[k]} ${d}d</span>`;});
  return bits.length?`<div style="font-size:9.5px;color:var(--muted);margin-top:8px;line-height:1.6">${bits.join(' · ')}</div>`:'';}
let CUR=null;
function openModal(tk){CUR=tk;const d=DATA.details[tk];const mt=$('#m-title');
  if(!d){mt.innerHTML=`<span class="tkr" style="font-size:17px">${tk}</span>`;$('#m-body').innerHTML='<div class="empty">No detail for this ticker (it may be outside the scored set or an option underlying).</div>';$('#modal').classList.add('open');return;}
  const m=d.m,up=m.upside,v=d.verdict;
  const lvlBits=v?[v.stop!=null?`stop $${fmt(v.stop,2)}`:null,v.target!=null?`target $${fmt(v.target,2)}`:null,v.buy_below!=null?`buy below $${fmt(v.buy_below,2)}`:null].filter(Boolean):[];
  const lvlLine=lvlBits.length?`<div style="color:var(--muted);font-size:10.5px;margin-top:3px">${lvlBits.join(' · ')}</div>`:'';
  const vline=v?`<div style="margin-top:5px">${callPill(v.call)}${v.conviction?`<span class="conv">${v.conviction} conv</span>`:''}${v.since!=null?` <span class="${cls(v.since)}" style="font-size:11px">${pct(v.since)} since call</span>`:''}<span style="color:#5c6675;font-size:10.5px;margin-left:7px">Jarvis · ${v.date||''}</span></div>${lvlLine}${v.thesis?`<div style="color:var(--muted);font-size:11.5px;margin-top:4px;font-style:italic">“${v.thesis}”</div>`:''}`:'';
  const costLine=(d.owned&&m.cost!=null)?`<div style="color:var(--muted);font-size:10.5px;margin-top:3px">your cost $${fmt(m.cost,2)}${m.pl_pct!=null?` · <span class="${cls(m.pl_pct)}">${pct(m.pl_pct)} P/L</span>`:''}</div>`:'';
  mt.innerHTML=`<div><span class="tkr" style="font-size:17px">${d.ticker}</span> ${pill(d.grade)} ${d.signal?`<span class="sig ${d.signal}">${d.signal}</span>`:''}<div style="color:var(--muted);font-size:12px;margin-top:2px">${d.name} · ${d.sector}</div>${costLine}${vline}</div>`;
  const chart=spark(d.chart,400,90,'var(--accent)');
  const shist=d.shist&&d.shist.length>1?`<div style="margin-top:6px;color:var(--muted);font-size:10.5px">GRADE TREND ${spark(d.shist,120,22)}</div>`:'';
  const fac=['momentum','value','quality','growth','revisions','sentiment','short','insider','institutional'].map(k=>{const v=d.factors[k];const c=gColor(v);
    return `<div class="facrow"><span class="fn">${k}</span><span class="ftrack"><span class="ffill" style="width:${Math.max(0,Math.min(100,v||0))}%;background:${c}"></span></span><span class="fv" style="color:${c}">${v==null?'—':Math.round(v)}</span></div>`;}).join('');
  const ageLine=dataAgeLine();
  const met=(k,v)=>`<div class="met"><div class="k">${k}</div><div class="v">${v}</div></div>`;
  const metrics=[met('Price',money(m.price)),met('Trail P/E',xFmt(m.pe)),met('Fwd P/E',xFmt(m.fpe)),met('EV/EBITDA',xFmt(m.ev)),
    met('P/B',xFmt(m.pb)),met('Target',m.target?'$'+fmt(m.target,0)+(up!=null?` <span class="${cls(up)}" style="font-size:10px">${pct(up)}</span>`:''):'—'),met('Gross Mgn',m.gm!=null?fmt(m.gm*100,0)+'%':'—'),met('Rev Grw',m.revg!=null?`<span class="${cls(m.revg)}">${fmt(m.revg*100,0)}%</span>`:'—'),
    met('Piotroski',(m.pio!=null?m.pio:'—')+'/9'),met('Altman Z',m.az?fmt(m.az,1):'—'),met('Beta',m.beta?fmt(m.beta,2):'—'),met('Short %',m.short?fmt(m.short*100,1)+'%':'—')].join('');
  const news=(d.news&&d.news.length)?`<div class="news"><div class="nh">Recent news</div>`+
    d.news.map(newsCard).join('')+`</div>`:'';
  const sm=d.smart;
  const smartHtml=(sm&&sm.n)?`<div class="smart"><div class="nh">Smart money · ${sm.n} superinvestor${sm.n>1?'s':''} hold this</div>`+
    sm.holders.map(h=>`<div class="row"><span>${h.fund}</span><span>${h.pct?`<span class="num" style="color:var(--muted);font-size:10px;margin-right:7px">${fmt(h.pct,1)}%</span>`:''}<span class="act ${h.act}">${h.act}</span></span></div>`).join('')+`</div>`:'';
  let fh='';
  if(d.fhist&&d.fhist.length>1){const H=d.fhist;const maxR=Math.max.apply(null,H.map(r=>r.rev||0))||1;
    const b=(v,mx,color)=>v==null?'<span style="color:#5c6675">—</span>':`<span style="display:inline-block;width:34px;text-align:center">${v}</span>`;
    const fmtB=v=>v==null?null:(Math.abs(v)>=1e9?(v/1e9).toFixed(1)+'B':(v/1e6).toFixed(0)+'M');
    fh=`<div style="background:var(--panel2);border:1px solid var(--border);border-radius:10px;padding:10px 12px;margin-top:10px"><div style="font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:6px">Fundamental trend · annual (SEC)</div>`+
      `<table style="width:100%;font-size:10.5px;border-collapse:collapse"><tr><td style="color:var(--muted)"></td>${H.map(r=>`<td class="num" style="text-align:right;color:var(--muted)">${r.y}</td>`).join('')}</tr>`+
      `<tr><td style="color:var(--muted)">Revenue</td>${H.map(r=>`<td class="num" style="text-align:right">${fmtB(r.rev)||'—'}<div style="height:3px;margin-top:2px;background:var(--accent);opacity:.75;width:${Math.max(4,(r.rev||0)/maxR*100)}%;margin-left:auto"></div></td>`).join('')}</tr>`+
      `<tr><td style="color:var(--muted)">Net margin</td>${H.map(r=>`<td class="num" style="text-align:right;color:${r.nm==null?'#5c6675':r.nm>=0?'var(--green)':'var(--red)'}">${r.nm==null?'—':r.nm.toFixed(1)+'%'}</td>`).join('')}</tr>`+
      `<tr><td style="color:var(--muted)">FCF</td>${H.map(r=>`<td class="num" style="text-align:right;color:${r.fcf==null?'#5c6675':r.fcf>=0?'var(--green)':'var(--red)'}">${fmtB(r.fcf)||'—'}</td>`).join('')}</tr></table></div>`;}
  $('#m-body').innerHTML=`<div class="mgrid"><div><div style="background:var(--panel2);border:1px solid var(--border);border-radius:10px;padding:10px">${chart}${shist}</div>${fh}${d.desc?`<div class="desc">${escH(d.desc)}</div>`:''}${smartHtml}${news}</div>
    <div><div style="font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px;margin-bottom:6px">Factor scores</div>${d.why?`<div style="color:var(--muted);font-size:11.5px;line-height:1.45;margin-bottom:8px">${d.why} <span style="color:#5c6675">The grade is a screen, not a call.</span></div>`:''}${fac}${ageLine}<div style="margin-top:14px"><div class="metrics">${metrics}</div></div></div></div>
    <div class="askj">In Claude Code: <b>/jarvis</b> → "deep dive on ${d.ticker}" for the macro-first take, news, and the call.</div>`;
  $('#modal').classList.add('open');}
function closeModal(){$('#modal').classList.remove('open');}
$('#modal').addEventListener('click',e=>{if(e.target.id==='modal')closeModal();});
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeModal();});

// Watchlist removed 2026-08-15: the tab shipped empty and stayed empty. The WATCH verdict
// on the Calls tab already tracks "names I'm interested in but not buying yet", with a thesis
// and a buy-below level attached — a browser-local star list was a second, weaker copy of that.

function rgColor(l){return (l==='AGGRESSIVE'||l==='CONSTRUCTIVE')?'var(--green)':l==='NEUTRAL'?'var(--accent)':l==='DEFENSIVE'?'var(--amber)':'var(--red)';}
function money0(x){return x==null?'—':'$'+Math.round(x).toLocaleString();}
const ACASH='jarvis_cash';
function getCash(){const v=localStorage.getItem(ACASH);return(v==null||v==='')?null:Number(v);}
function setCash(v){if(v==null||v==='')localStorage.removeItem(ACASH);else localStorage.setItem(ACASH,String(v));renderActions();}
// Sentinel briefing panel — the tactical risk desk's full read: state ladder, playbook,
// forward base case, and the exact checklist that flips it. Direct + actionable by design.
const _SENT_MEAN={
  NORMAL:'Tape is healthy. No tactical objection to the strategic plan.',
  WATCH:'Early cracks showing. Nothing confirmed — but the machine is leaning forward.',
  FRAGILE:'Conditions are vulnerable. Odds of a drawdown are elevated — this is the "get ready" state.',
  DEFENSIVE:'Breakdown CONFIRMED and active. This is no longer a dip warning — it is happening.',
  HIGH_RISK:'Severe, broad breakdown in force. Survival mode: protecting capital beats catching bottoms.',
  RECOVERY_WATCH:'Selling pressure is easing — but first bounces fail more often than not. Patience state.',
  RECOVERY_CONFIRMED:'Recovery confirmed by real healing evidence. Re-entry window is open.'};
const _SENT_PLAY={
  NORMAL:['✅ New buys allowed per the regime sizing below','✅ Normal position management'],
  WATCH:['⏸ Slow down new adds — let setups prove themselves','🚫 No NEW margin from here','👀 Watch the healing checklist — 2 calm sessions clears this'],
  FRAGILE:['🚫 NO new buys, NO new margin — buy list is frozen below','🔍 Review your weakest / most recent adds — know which go first','💵 Know your cash need: if this escalates, the plan is staged selling on BOUNCES, not panic days'],
  DEFENSIVE:['🚫 Buy list stays frozen','📉 Reduce borrowed/tactical exposure IN STAGES — use up-days, not red days','🛡 Core positions hold ONLY if the company thesis is intact — check the Calls tab','⚠️ Do NOT buy this dip until the checklist heals'],
  HIGH_RISK:['🛡 Full defense: protect the margin maintenance cushion FIRST','🚫 No bottom-fishing — no matter how cheap it looks','💵 Cash is the position. The re-entry signal is the checklist →','📵 Expect more red — do not let one green day change the plan'],
  RECOVERY_WATCH:['✋ Do NOT chase this bounce — confirmation is not in yet','📝 Build the shopping list now (Top Longs tab) so re-entry is instant when confirmed','👀 Checklist needs ≥3 green to confirm'],
  RECOVERY_CONFIRMED:['🟢 Re-enter GRADUALLY — first tranche only, best setups first','🚫 Margin stays off until well into recovery','📈 Add on follow-through, not on day one']};
function _sentOutlook(s){
  const dng=['FRAGILE','DEFENSIVE','HIGH_RISK'].includes(s.state);
  const h=s.healing||0;
  if(dng&&h<=1)return `<b>Base case: MORE DOWNSIDE.</b> ${h}/6 healing signals present — historically this pattern continues until real healing appears. Any bounce here is guilty until proven innocent. First thing that changes this picture: the checklist on the right turning green.`;
  if(dng)return `<b>Base case: stabilization attempt forming.</b> ${h}/6 healing signals lit — not enough to trust yet (needs ≥3 and follow-through). If the next sessions add healing signals, expect a RECOVERY WATCH; if they fail, the decline resumes.`;
  if(s.state==='RECOVERY_WATCH')return `<b>Base case: bottoming process.</b> ${h}/6 healing — the machine expects chop, not a straight rip. Confirmation (≥3 healing + follow-through) is the green light; a failed bounce sends it straight back to defense.`;
  if(s.state==='RECOVERY_CONFIRMED')return `<b>Base case: uptrend resuming.</b> Backtest: after confirmed recoveries, semis averaged +2.7% over the next 2 weeks (12/16 positive) — good odds, not a promise.`;
  if(s.state==='WATCH')return `<b>Base case: coin toss.</b> Cracks are early and often heal on their own — but this is where breakdowns are born. Two calm sessions clears it; two more weak ones escalates it.`;
  return `<b>Base case: trend continues.</b> No elevated breakdown odds in the data. The machine re-checks every 10 minutes during market hours.`;}
// WHICH SCORE IS THIS? (2026-07-28). Every "Grade" on this dashboard comes from ONE system, and
// its validation status is stated next to it — a number whose track record is unknown must never
// look identical to one that's been proven. Collapsed by default; the honesty line is not.
// EARNINGS EXPOSURE — the warning that did not exist on 2026-07-31, when BTSG beat, raised
// guidance, fell 18% on a green tape with no warning. The date was in the DB and
// on the Events tab the whole time. This puts it on the panel he actually reads, in the only units
// that matter to him: dollars of HIS book and % of HIS equity.
function earningsBlock(){const E=(DATA.actions||{}).earnings_risk;if(!E||!E.rows||!E.rows.length)return '';
  const m=E.meta||{},soon=E.imminent_days||7;
  const head=m.n_imminent
    ?`<b>${m.n_imminent} position${m.n_imminent>1?'s':''} you OWN report within ${soon} days</b>`
      +(m.at_risk_soon?` — <b>${money0(m.at_risk_soon)}</b>${m.pct_at_risk_soon?` = <b>${m.pct_at_risk_soon}% of your equity</b>`:''} walking into a binary event`:'')
    :`<b>${m.n_events} earnings event${m.n_events>1?'s':''}</b> in the next ${m.horizon_days} days on names you're exposed to`;
  const chips=E.rows.map(r=>{
    const when=r.days_out===0?'TODAY':(r.days_out===1?'TOMORROW':`${r.days_out}d`);
    const urgent=r.days_out<=1,own=r.held;
    const col=urgent?'var(--red)':(own?'var(--amber)':'var(--muted)');
    const d=r.date_uncertain?`${r.date}–${r.date_uncertain}`:r.date;
    const rx=r.reaction;
    // How violently this name reacts to its OWN prints, in dollars. A date says "something
    // happens"; this says how much of his money is in play. No profile = UNKNOWN, shown as "?"
    // and never as calm — a recent IPO has no history and can move most of all.
    const rxTip=rx
      ? ` · typically ±${rx.median_abs}% (${rx.n} prints) ≈ ±${money0(rx.typical_dollars)}; worst seen ${rx.worst}% ≈ ${money0(rx.worst_seen_dollars)}; 2x tail ≈ ${money0(rx.tail_dollars)}`
      : (r.held?' · NO reaction history — unknown, not calm':'');
    const rxMark=rx?(rx.median_abs>=5?' 🔥':''):(r.held?' <span style="opacity:.6">?</span>':'');
    return `<span title="${d} · ${(r.why||[]).join(' + ')}${r.date_uncertain?' · date not confirmed — could be either day':''}${rxTip}" onclick="openModal('${r.ticker}')" style="display:inline-block;border:1px solid ${col};color:${col};border-radius:3px;padding:2px 7px;margin:2px 4px 2px 0;font-size:10.5px;cursor:pointer">`
      +`<b>${r.ticker}</b> ${when}${r.value?` <span style="opacity:.75">${money0(r.value)}</span>`:''}${rxMark}${r.date_uncertain?' <span style="opacity:.6">?</span>':''}</span>`;}).join('');
  // total dollars in play across the imminent prints, plus what we cannot characterise
  const im=E.rows.filter(r=>r.held&&r.days_out<=soon);
  const tail=im.reduce((a,r)=>a+((r.reaction&&r.reaction.tail_dollars)||0),0);
  const noHist=im.filter(r=>!r.reaction).map(r=>r.ticker);
  // A PARTIAL sum shown as a total is false comfort — the exact thing this whole card exists to
  // stop. If some imminent prints can't be characterised, say what the number does NOT cover and
  // how much money that is, right next to it, instead of quietly summing the half we know.
  const unsizedVal=im.filter(r=>!r.reaction).reduce((a,r)=>a+(r.value||0),0);
  const cov=`${im.length-noHist.length}/${im.length}`;
  const sized=tail?`<div style="font-size:11px;margin-top:6px">If the <b>${cov}</b> prints we can characterise go badly at <b>twice each name's worst-ever reaction</b>: ≈ <b class="down">${money0(tail)}</b>${m.equity?` (${(tail/m.equity*100).toFixed(1)}% of equity)`:''}. 🔥 = reacts ±5%+ typically.`
    +(noHist.length?` <b class="down">This EXCLUDES ${money0(unsizedVal)} in ${noHist.length} name(s) with no history — the true figure is higher, not lower.</b>`:'')+`</div>`:'';
  const nh=noHist.length?`<div style="color:var(--amber);font-size:11px;margin-top:3px"><b>No reaction history:</b> ${noHist.join(', ')} (${money0(unsizedVal)}) — unknown, <b>not calm</b>. A young listing has no track record and can move most of all.</div>`:'';
  const unk=(m.unknown_date||[]).length
    ?`<div style="color:var(--muted);font-size:10px;margin-top:5px">No calendar date on file for ${m.unknown_date.join(', ')} — <b>unknown, not confirmed-clear</b>.</div>`:'';
  const stale=(m.sync_age_days!=null&&m.sync_age_days>3)
    ?`<div style="color:var(--muted);font-size:10px;margin-top:3px">Dollar figures are from a book synced ${m.sync_age_days}d ago — re-sync for current sizes.</div>`:'';
  return `<div style="margin:10px 0;padding:9px 11px;border:1px solid ${m.n_imminent?'var(--red)':'rgba(255,255,255,.12)'};border-radius:6px;background:${m.n_imminent?'rgba(255,64,64,.07)':'rgba(255,255,255,.02)'}">
    <div style="font-size:12.5px">📅 EARNINGS AHEAD — ${head}</div>
    <div style="margin-top:6px">${chips}</div>${sized}${nh}
    <div style="color:var(--muted);font-size:10.5px;margin-top:6px;line-height:1.5">Decide <b>before</b> the print — after it you're reacting, not choosing. <b>A beat is not a guarantee:</b> BTSG beat on both lines AND raised full-year guidance on 2026-07-31, and closed <b class="down">−18%</b>.</div>${unk}${stale}</div>`;}
function sentinelPanel(){const s=DATA.sentinel;if(!s)return '';
  const LAD=['NORMAL','WATCH','FRAGILE','DEFENSIVE','HIGH_RISK'];
  const dng=['FRAGILE','DEFENSIVE','HIGH_RISK'].includes(s.state),rec=s.state.startsWith('RECOVERY');
  const cls=dng?'':(rec?'rec':'calm');
  const ladBase=rec?'FRAGILE':s.state;
  const ladder=LAD.map(l=>`<span class="${l===ladBase?('on '+(l==='NORMAL'?'g':(l==='WATCH'?'y':''))):''}">${l.replace('_',' ')}</span>`).join('');
  const play=(_SENT_PLAY[s.state]||[]).map(p=>`<div>${p}</div>`).join('');
  const heal=(s.healing_items||[]).map(h=>`<div class="${h.met?'met':'unmet'}" title="${h.detail}">${h.met?'✓':'○'} ${h.label}</div>`).join('');
  const evid=(s.subs_all||s.evidence||[]).filter(e=>e.score>=60).slice(0,6).map(e=>`• ${e.detail} <span style="opacity:.55">(${Math.round(e.score)}/100)</span>`).join('<br>');
  const veto=DATA.actions&&DATA.actions.sentinel_veto?`<div style="margin-top:10px;font-size:12.5px;color:var(--red)"><b>⛔ VETO ACTIVE:</b> the buy list below is frozen by Sentinel — regardless of the strategic regime reading ${s.state==='HIGH_RISK'?'':''}. Your existing calls and stops are unaffected.</div>`:'';
  return `<div class="sentpanel ${cls}">
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px">
      <div class="sentstate">🛰 SENTINEL: <span style="color:${dng?'var(--red)':(rec?'#ffc107':'var(--green)')}">${s.state.replace('_',' ')}</span></div>
      <div style="font-size:11px;color:var(--muted)">tactical risk <b>${s.tactical??'n/a'}</b>/100 · semis fragility <b>${s.fragility??'n/a'}</b>/100 · as of ${s.asof} close · cloud re-checks every 10 min</div>
    </div>
    <div class="sentladder">${ladder}</div>
    <div style="font-size:13.5px;margin-top:8px">${_SENT_MEAN[s.state]||''}</div>
    <div class="sentcols">
      <div class="sentbox"><h4>THE PLAYBOOK — DO THIS</h4><div class="sentplay">${play}</div>${veto}</div>
      <div class="sentbox"><h4>WHAT FLIPS THIS PICTURE (${s.healing}/6 healed)</h4><div class="sentheal">${heal}</div></div>
    </div>
    <div class="sentoutlook">${_sentOutlook(s)}</div>
    ${sentForecast(s.forecast,s.state)}
    ${staleBlock(s)}
    ${evid?`<div class="sentevid"><b style="color:var(--fg)">The evidence (signals ≥60/100):</b><br>${evid}</div>`:''}
  </div>`;}
// WHAT DO I DO NOW (2026-07-26) — the fact->decision bridge, top of the Sentinel panel. Mirrors
// the phone alert exactly (same engine) so the two surfaces can never contradict each other.
// Every line replays a decision he already made; this panel originates no opinions.
// ONE ranked "what do I do" list (2026-08-15). There used to be four, and on a single refresh they
// gave four different answers: the earnings block said "XYZ prints", Sentinel's WHAT DO I DO NOW
// said "EXIT four names", the buy list said "buy three", and the Market Brief said "answer three
// stops". All four were correct; none of them was THE answer. They are merged here in the order
// consequence actually runs — a line you already set, breached, on money you already hold, beats
// an idea you might buy — and the Market Brief no longer issues a competing verdict.
//
// Priority: 1 breached stops / overdue EXITs you OWN  ->  2 broken setups on names you don't own
//           ->  3 earnings you're exposed to  ->  4 targets hit  ->  then buys, then WATCH NEXT.
function moveToday(){
  const s=DATA.sentinel||{},w=s.whatnow||null;
  const owned=new Set((DATA.holdings||[]).map(h=>h.ticker));
  const alerts=(DATA.level_alerts||[]);
  const seen=new Set();                       // whatnow already names the tickers it acts on
  const doNow=[],later=[],dont=[];
  if(w&&w.do)w.do.forEach(x=>{doNow.push(x);(x.match(/\b[A-Z]{1,5}\b/g)||[]).forEach(t=>seen.add(t));});
  const lvl=(e,verb)=>`${_LVL_LABEL[e.event]||e.event} <b>${e.ticker}</b> — ${verb}`;
  // Not-owned breaks and dead setups: these close a CALL, they don't move money. Still "do now",
  // just after anything touching a live position.
  alerts.filter(e=>!owned.has(e.ticker)&&!seen.has(e.ticker)).forEach(e=>{
    if(e.event==='stop_breach')doNow.push(lvl(e,`closed $${fmt(e.close,2)} through your $${fmt(e.level,2)} line. You don't hold it — the entry thesis broke before you got in. <b>Close the call</b>, don't buy the dip.`));
    else if(e.event==='zone_blown')doNow.push(lvl(e,`closed $${fmt(e.close,2)}, well under your $${fmt(e.level,2)} buy level — the entry came and went while it kept falling. <b>Re-research or close the WATCH.</b>`));
    else if(e.event==='target_hit')later.push(lvl(e,`hit $${fmt(e.level,2)} without you. Bank it as a win on the scorecard, or re-rate for a fresh entry.`));
    else if(e.event==='buy_zone')later.push(lvl(e,`closed $${fmt(e.close,2)}, at/under your $${fmt(e.level,2)} add level — the pullback you were waiting for.`));
  });
  // Owned names that hit a level whatnow didn't already cover.
  alerts.filter(e=>owned.has(e.ticker)&&!seen.has(e.ticker)).forEach(e=>{
    if(e.event==='stop_breach')doNow.unshift(lvl(e,`closed $${fmt(e.close,2)} through your $${fmt(e.level,2)} stop — <b>you hold this</b>. Thesis broken or price dipped? Answer it.`));
    else if(e.event==='target_hit')doNow.push(lvl(e,`closed $${fmt(e.close,2)}, at/past your $${fmt(e.level,2)} target — <b>you hold this</b>. Take profit or re-rate higher?`));
  });
  // Earnings you're exposed to — a binary event you are choosing to hold through.
  const E=(DATA.actions||{}).earnings_risk,ER=(E&&E.rows)||[];
  ER.filter(r=>r.days_out!=null&&r.days_out>=0).slice(0,4).forEach(r=>{
    const when=r.days_out===0?'TODAY':(r.days_out===1?'TOMORROW':`in ${r.days_out}d`);
    const line=`📅 <b>${r.ticker}</b> reports ${when}${r.held?' — <b>you own it</b>':''}. Decide before the print; after it you're reacting, not choosing.`;
    (r.held&&r.days_out<=2?doNow:later).push(line);
  });
  if(w&&w.dont)w.dont.forEach(x=>dont.push(x));
  if(w&&w.if_worse)w.if_worse.forEach(x=>later.push(x));
  const urgent=doNow.length;
  const li=(a,c,n)=>a.map((x,i)=>`<div style="padding:2px 0;color:${c}">${n?`<b>${i+1}.</b> `:'• '}${x}</div>`).join('');
  const head=w&&w.headline?w.headline:(urgent?`${doNow.length} thing(s) need an answer today.`:'Nothing of yours has hit a line you set.');
  return `<div class="sentbox" style="margin-top:2px;border-color:${urgent?'rgba(255,82,82,.5)':'rgba(76,175,80,.35)'}">
    <h4 style="color:${urgent?'var(--red)':'var(--green)'}">➤ WHAT DO I DO NOW</h4>
    <div style="font-size:13.5px;font-weight:600;margin-bottom:6px">${head}</div>
    <div style="font-size:12.5px;line-height:1.65"><b style="color:var(--muted)">DO NOW</b>${
      urgent?li(doNow,'var(--fg)',true):'<div style="color:var(--green)">Nothing. No position of yours has hit a line you set.</div>'}</div>
    ${dont.length?`<div style="font-size:12.5px;line-height:1.65;margin-top:8px"><b style="color:var(--muted)">DON'T</b>${li(dont,'var(--muted)')}</div>`:''}
    ${later.length?`<div style="font-size:12.5px;line-height:1.65;margin-top:8px"><b style="color:var(--muted)">${(!w||w.state==='NORMAL'||w.state==='WATCH')?'WATCH NEXT':'IF IT GETS WORSE'}</b>${li(later,'var(--muted)')}</div>`:''}
    <div style="color:var(--muted);font-size:10.5px;margin-top:9px">This invents nothing — every line replays a decision <b>you</b> already made (your stop, your call, your conviction), surfaced when it starts to matter. Full cut order: <code>python -m sentinel.now</code>.${w&&w.synced_at?` Book synced ${w.synced_at}.`:''}</div>
  </div>`;}
// Dark feeds. A signal that silently drops out looks EXACTLY like a signal saying "calm" —
// so a stale feed is stated outright, never merely absent (2026-07-26 staleness fix).
// Scoped to feeds that still drive a scored signal; see the stale filter in _sentinel().
function staleBlock(s){const st=s.stale_feeds;if(!st||!st.length)return '';
  return `<div class="sentbox" style="margin-top:12px;border-color:rgba(255,193,7,.4)">
    <h4 style="color:#ffc107">⚠ STALE DATA FEEDS — ${st.length} excluded from the scores</h4>
    <div style="font-size:12.5px;line-height:1.7">${st.map(f=>`<b>${f.ticker}</b> — last price ${f.last_bar}${f.missed_sessions?` (${f.missed_sessions} sessions behind)`:''}`).join('<br>')}</div>
    <div style="color:var(--muted);font-size:10.5px;margin-top:6px">These feeds stopped updating, so any signal depending on them was <b>dropped</b> rather than computed off a stale price. Shown because a missing signal and a calm signal look identical otherwise.</div>
  </div>`;}
function sentForecast(f,state){if(!f)return '';
  const down=f.p_drop5,up=f.p_up,med=f.median;
  const barDown=`<div style="flex:${Math.max(down,3)}" title="${down}% chance of a 5%+ drop"></div>`;
  return `<div class="sentbox" style="margin-top:12px">
    <h4>THE ODDS FROM HERE — SMH next ${f.horizon} trading days (${f.n} historical analogs)</h4>
    <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:13px;line-height:1.7;margin-top:2px">
      <div><span style="font-size:20px;font-weight:800;color:var(--red)">${down}%</span><br><span style="color:var(--muted);font-size:11px">chance of a 5%+ drop</span></div>
      <div><span style="font-size:20px;font-weight:800;color:var(--green)">${up}%</span><br><span style="color:var(--muted);font-size:11px">chance semis end UP</span></div>
      <div><span style="font-size:20px;font-weight:800">${med>0?'+':''}${med}%</span><br><span style="color:var(--muted);font-size:11px">typical (median) move</span></div>
      <div><span style="font-size:20px;font-weight:800">${f.p10>0?'+':''}${f.p10}% … ${f.p90>0?'+':''}${f.p90}%</span><br><span style="color:var(--muted);font-size:11px">80% cone of outcomes</span></div>
    </div>
    <div style="color:var(--muted);font-size:10.5px;margin-top:8px">Base rates from history when Sentinel was in <b>${state.replace('_',' ')}</b> — a distribution, not a prophecy. Read it like a weather forecast: the cone is the honest part.</div>
  </div>`;}
// Protect Your Winners — overheating holdings + gain-locking stops (his #1 leak: giving back gains).
function overheatCard(){const oh=DATA.overheating;if(!oh||!oh.length)return '';
  const hot=oh.filter(h=>h.score>=70),warm=oh.filter(h=>h.score>=55&&h.score<70);
  if(!hot.length&&!warm.length)return '';
  const row=h=>`<div style="display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-top:1px solid rgba(255,255,255,.06);font-size:12.5px">
    <div><b>${h.ticker}</b> <span style="color:${h.score>=70?'#ffc107':'var(--muted)'}">heat ${Math.round(h.score)}</span> <span style="color:var(--muted);font-size:10.5px">${h.why}</span></div>
    <div style="white-space:nowrap">${h.stop!=null?`stop <b>$${h.stop}</b> <span class="${cls(h.give_back)}">(${h.give_back}%)</span>`:''}</div></div>`;
  const body=[...hot,...warm].map(row).join('');
  return `<div class="sentbox" style="margin-bottom:16px;border-left:3px solid #ffc107">
    <h4>PROTECT YOUR WINNERS ${hot.length?`- ${hot.length} running HOT`:'- watch'}</h4>
    <div style="font-size:11px;color:var(--muted);margin-bottom:4px">Overextended names. Backtest: hot names usually keep running, so <b>don't sell</b> - <b>tighten the stop</b> to lock the gain. Winner keeps ripping -> you stay in; rolls over -> out with profit.</div>
    ${body}</div>`;}
// "YOUR MOVE TODAY" — the action bridge: sized, priced, risk-defined buys, first thing you see.
const _LVL_LABEL={stop_breach:'⚠ STOP BREACHED',target_hit:'🎯 TARGET HIT',buy_zone:'🌱 BUY ZONE',zone_blown:'⊘ SETUP STALE'};
function renderActions(){const a=DATA.actions,el=$('#action-panel');if(!el||!a)return;
  const cash=getCash();
  const bd=(DATA.book_sync||{}).days_ago;
  const staleWarn=(bd!=null&&bd>=3)?`<div class="actstale">⚠ Your book was last synced <b>${bd} days ago</b> — sizing is off your last-known positions. If you've traded since, ask Claude to <b>re-sync your Robinhood</b> before acting.</div>`:'';
  // The level alerts and the earnings block are no longer rendered as their own stacks — both
  // now feed the single ranked list in moveToday(). No SCORE IN USE banner either: the validation
  // history is research provenance, and lives in RESEARCH_STOCKPICKING.md / JARVIS_AGENT_LOG.md.
  const posture=`Regime <b>${a.regime_label||'—'}</b> → lean ~<b>${a.equity_pct!=null?a.equity_pct+'%':'—'}</b> invested${a.cash_pct!=null?`, ${a.cash_pct}% cash`:''}.`;
  const sentinelCard=sentinelPanel(),vetoBanner='';
  const cashRow=`<div class="actcash">💵 Cash on hand: $<input id="cashIn" type="number" min="0" step="100" value="${cash!=null?cash:''}" placeholder="optional" oninput="setCash(this.value)"><span>${cash!=null?'— sizing vs your cash':'— sizing vs your ~'+money0(a.nav)+' book (enter cash for $-to-deploy)'}</span></div>`;
  let body;
  if(!a.buys||!a.buys.length){
    body=`<div class="actnone">No high-conviction buys on the board right now — <b>sit tight. Cash is a position.</b><br><span style="color:var(--muted);font-size:11px">Run <b style="color:var(--accent)">/jarvis-longs</b> in Claude Code to research fresh ideas.</span></div>`;
  }else{
    body=a.buys.map((b,i)=>{
      const dol=b.dollars,needTrim=(cash!=null&&dol!=null&&cash<dol);
      const size=cash!=null
        ?`Deploy ~<b>${money0(needTrim?cash:dol)}</b>${needTrim?` <span class="warn">(+${money0(dol-cash)} more — trim to fund full size)</span>`:''}`
        :`Size ~<b>${money0(dol)}</b> (≈${b.weight_pct}% of book)`;
      const entry=b.entry_lo?`Entry ~<b>$${b.price}</b>, add toward <b>$${b.entry_lo}</b>`:`Entry ~<b>$${b.price}</b>`;
      const risk=b.invalid?`Risk: out below <b>$${b.invalid}</b> <span class="${cls(b.invalid_pct)}">(${b.invalid_pct}%)</span>`:'';
      const tgt=(b.target&&b.upside!=null)?`Target <b>$${Math.round(b.target)}</b> <span class="${cls(b.upside)}">(${b.upside>0?'+':''}${Math.round(b.upside)}%)</span>`:'';
      return `<div class="actrow${i===0?' lead':''}" onclick="openModal('${b.ticker}')">
        <div class="acthd"><span class="actno">${i+1}</span><span class="call BUY">BUY</span> <span class="tkr">${b.ticker}</span><span class="conv">${b.conviction||''} conv</span><span class="actname">${(b.name||'').slice(0,30)}</span></div>
        <div class="actmeta">${[size,entry,risk,tgt].filter(Boolean).join(' &nbsp;·&nbsp; ')}</div>
        ${b.thesis?`<div class="actthesis">"${b.thesis}"</div>`:''}</div>`;
    }).join('');
    if(a.funds&&a.funds.length&&cash!=null&&cash<=0)
      body+=`<div class="actfund">Fully invested? Fund a buy by trimming your EXIT-tagged names: <b>${a.funds.join(', ')}</b>.</div>`;
  }
  const tr=a.track||{},trust=tr.total?`Track record: <b>${tr.working}/${tr.total} calls working</b>`+(tr.beating_total?` · <b>${tr.beating}/${tr.beating_total} beating SPY</b>`:'')+(tr.median_days!=null?` · median hold <b>${tr.median_days}d</b>`+(tr.median_days<90?` <span title="Closed calls ran a median of 14 days. The names that did 5x or better in this database took 3.2 YEARS. A short clock caps winners before they compound — that is a bigger constraint than stock selection." style="color:var(--amber)">(short clock)</span>`:''):'')+(tr.compounders?` · <b>${tr.compounders}</b> on a multi-year clock`:'')+'. ':'';
  // Order: the ranked answer FIRST, then the buys it defers to, then the tape context that
  // explains them. The buy list is explicitly subordinate — it is what you do once the lines
  // you already set have been answered, not a competing headline.
  const buysHead=(a.buys&&a.buys.length)
    ?`<div class="actsub">THEN, IF YOU HAVE CASH — ${a.buys.length} vetted buy${a.buys.length>1?'s':''}, sized and risk-defined</div>`:'';
  el.innerHTML=rotationCard()+`<div class="actpanel"><div class="acttop"><div class="acttitle">▸ YOUR MOVE TODAY</div><div class="actposture">${posture}</div></div>${moveToday()}${staleWarn}${buysHead}${cashRow}${body}<div class="acttrust">${trust}These are <b>researched calls with a defined exit</b>, not raw scores — you know your downside before you act. Tap any for the full thesis.</div>${sentinelCard}${overheatCard()}${vetoBanner}</div>`;}
// Rotation early-warning — crowded momentum + extended trade + hostile calendar (the July-2026 module).
// EXPLICIT course of action, never an auto-sell. OK-state renders one thin line so silence is never ambiguous.
function rotationCard(){const r=DATA.rotation;if(!r)return '';
  const col=r.level==='WARNING'?'var(--red)':r.level==='CAUTION'?'var(--amber)':'var(--green)';
  const facts=[
    r.tilt!=null?`book momentum tilt <b>${r.tilt}</b>${r.crowded?' (crowded ≥65)':''}`:'book tilt <b>n/a</b>',
    r.spread!=null?`momentum trade (MTUM−SPY, 3-mo) <b>${r.spread>0?'+':''}${r.spread}%</b>${r.extended?' (extended ≥8%)':''}`:'momentum spread <b>n/a</b>',
    r.hostile?('<b>hostile window</b>: '+r.window_reasons.join('; ')):'calendar window clear'
  ].join(' &nbsp;·&nbsp; ');
  const frag=r.fragility?`<div style="font-size:11px;color:var(--muted);margin-top:5px">Institutions: DIX ${r.fragility.dix}% — ${r.fragility.dix_read} · GEX ${r.fragility.gex}B (${r.fragility.gex_pctile}th pctile 1yr) — ${r.fragility.gex_read}.</div>`:'';
  if(r.level==='OK')
    return `<div style="border:1px solid var(--border);border-left:3px solid ${col};background:var(--panel);border-radius:8px;padding:8px 14px;margin-bottom:12px;font-size:12px"><b style="color:${col}">ROTATION RISK: OK</b> <span style="color:var(--muted)">— ${facts}</span></div>`;
  const acts=(r.actions||[]).map((a,i)=>`<div style="display:flex;gap:8px;margin:5px 0;font-size:12.5px"><span style="color:${col};font-weight:700;font-family:var(--mono)">${i+1}.</span><span>${a}</span></div>`).join('');
  return `<div style="border:1px solid ${col};border-left:4px solid ${col};background:var(--panel);border-radius:8px;padding:12px 16px;margin-bottom:12px">`+
    `<div style="font-weight:700;color:${col};letter-spacing:.5px">${r.level==='WARNING'?'⚠ ROTATION WARNING':'ROTATION CAUTION'} — your book is a crowded momentum bet in a hostile window</div>`+
    `<div style="font-size:11.5px;color:var(--muted);margin:6px 0 8px">${facts}${r.unknowns&&r.unknowns.length?` · unknown: ${r.unknowns.join(', ')}`:''}</div>`+
    `<div style="font-size:11px;text-transform:uppercase;letter-spacing:.7px;color:${col};margin-bottom:2px">Course of action</div>${acts}${frag}</div>`;}
function renderRegimeHero(){const r=DATA.regime;const el=$('#regime-hero');if(!el)return;
  if(!r||!r.ok){el.innerHTML='';return;}
  const col=rgColor(r.label);const hist=(r.history||[]).map(h=>h.score);
  const flip=r.flipped?`<span class="down">⚑ flipped from ${r.prev_label}</span> · `:'';
  const dn=r.to_downgrade!=null?`${r.to_downgrade} pts from a downgrade`:'';
  const concern=(r.weakest&&r.weakest[0])?`Watch: ${r.weakest[0].note}`:'';
  el.innerHTML=`<div class="rghero">
    <div class="blk rgsig" style="border-left-color:${col}"><div class="lab">Market regime</div><div class="sig" style="color:${col}">${r.label}</div><div class="sc">${r.score}/100${r.raw_score!=null&&Math.abs(r.raw_score-r.score)>=1?` <span style="color:var(--muted)">(today ${r.raw_score})</span>`:''} · ${flip}${r.duration_days}d</div></div>
    <div class="blk rgmid"><div class="rgalloc"><div class="eq" style="flex:${r.equity_pct}">${r.equity_pct}% LONG</div><div class="csh" style="flex:${r.cash_pct}">${r.cash_pct}% CASH</div></div>
      <div class="rgnote">${r.cycle?`<span style="color:var(--muted)">Cycle:</span> <b>${r.cycle.phase}</b> · `:''}${concern}. ${dn}. <span style="color:var(--muted)">Signal-driven — rotate when it flips.</span></div></div>
    <div class="blk rgright"><div class="t">90-day score trend</div>${hist.length>1?spark(hist,200,40,col):'<span class="rgnote" style="color:var(--muted)">builds daily</span>'}<div class="t" style="margin-top:5px">click <b style="color:var(--accent)">Macro &amp; Regime</b> for the breakdown</div></div>
  </div>`;}
function renderRegime(){const r=DATA.regime;const w=$('#regime-wrap');if(!w)return;
  if(!r||!r.ok){w.innerHTML='<div class="card"><div class="empty">'+((r&&r.note)||'No regime data — run a refresh.')+'</div></div>';return;}
  const col=rgColor(r.label);
  const cyc=r.cycle;const cycCol=cyc?({ok:'var(--green)',warn:'var(--amber)',alert:'var(--red)'}[cyc.read]||'var(--accent)'):'var(--accent)';
  const order=['trend','credit','breadth','liquidity','cycle','rotation','ai_lead','volatility','curve'];
  const names={trend:'SPY trend',credit:'Credit spread (HY)',breadth:'Market breadth',liquidity:'Fed net liquidity',cycle:'Business cycle (growth)',rotation:'Sector rotation',ai_lead:'AI / semis leadership',volatility:'Volatility (VIX)',curve:'Yield curve'};
  const inds=order.filter(k=>r.indicators[k]).map(k=>{const v=r.indicators[k];const c=gColor(v.score);
    return `<div class="rgind"><span class="nm">${names[k]||k}</span><span class="track"><span class="fill" style="width:${Math.max(2,v.score)}%;background:${c}"></span></span><span class="vv" style="color:${c}">${Math.round(v.score)}</span><span class="nt">${v.note} · ${v.detail}</span></div>`;}).join('');
  const hist=(r.history||[]).map(h=>h.score);
  const top=cyc?`<div class="rghero"><div class="blk rgsig" style="border-left-color:${cycCol}"><div class="lab">Business cycle — where we are</div><div class="sig" style="color:${cycCol};font-size:17px">${cyc.phase}</div><div class="sc">${cyc.growth} growth · ${cyc.inflation} inflation</div></div>`+
    `<div class="blk rgmid" style="border-right:none"><div class="rgnote">${cyc.meaning}</div><div class="rgnote" style="margin-top:6px"><span style="color:var(--muted)">Tends to favor:</span> ${cyc.favors}</div></div></div>`:'';
  const bl=r.bottom_line?`<div class="bnote" style="border-left-color:${col}"><b style="color:${col}">Bottom line:</b> ${r.bottom_line}</div>`:'';
  const M=DATA.macro||{};const snap=M.snapshot||{},iz=M.internals||{};
  let strip='';
  if(iz&&iz.n){strip=`<div class="mig">`+
    `<div class="mim"><div class="k">Above 50-day</div><div class="v" style="color:${iz.above50>=55?'var(--green)':iz.above50<40?'var(--red)':'var(--amber)'}">${iz.above50}%</div></div>`+
    `<div class="mim"><div class="k">Above 200-day</div><div class="v" style="color:${iz.above200>=55?'var(--green)':iz.above200<40?'var(--red)':'var(--amber)'}">${iz.above200}%</div></div>`+
    `<div class="mim"><div class="k">52wk Hi / Lo</div><div class="v">${iz.new_highs} / ${iz.new_lows}</div></div>`+
    `<div class="mim"><div class="k">Advance / Decline</div><div class="v" style="color:${(iz.ad_ratio||0)>=1?'var(--green)':'var(--red)'}">${iz.adv}/${iz.dec}</div></div>`+
    (iz.cap_vs_eq!=null?`<div class="mim"><div class="k">SPY vs Equal-wt (1mo)</div><div class="v" style="color:${Math.abs(iz.cap_vs_eq)<2?'var(--muted)':iz.cap_vs_eq>0?'var(--amber)':'var(--accent)'}">${iz.spy_1mo>=0?'+':''}${iz.spy_1mo}% / ${iz.rsp_1mo>=0?'+':''}${iz.rsp_1mo}%</div></div>`:'')+
    (DATA.dix_gex?`<div class="mim"><div class="k">Dark-pool buying (DIX)</div><div class="v" style="color:${DATA.dix_gex.dix>=45?'var(--green)':DATA.dix_gex.dix<=40?'var(--red)':'var(--muted)'}">${DATA.dix_gex.dix}%</div></div>`+
      `<div class="mim"><div class="k">Dealer gamma (GEX)</div><div class="v" style="color:${DATA.dix_gex.gex_pctile<=25?'var(--amber)':'var(--muted)'}">$${DATA.dix_gex.gex}B</div></div>`:'')+
    (M.semis_cycle&&M.semis_cycle.status?`<div class="mim"><div class="k">Chip inv/shipments (YoY)</div><div class="v" style="color:${M.semis_cycle.read==='alert'?'var(--red)':M.semis_cycle.read==='warn'?'var(--amber)':'var(--green)'}">${M.semis_cycle.yoy>=0?'+':''}${M.semis_cycle.yoy}%</div></div>`:'')+
    (M.oil_shock&&M.oil_shock.status?`<div class="mim"><div class="k">Oil (WTI) · 3mo</div><div class="v" style="color:${M.oil_shock.read==='alert'?'var(--red)':M.oil_shock.read==='warn'?'var(--amber)':'var(--green)'}">$${M.oil_shock.wti} / ${M.oil_shock.chg_3mo>=0?'+':''}${M.oil_shock.chg_3mo}%</div></div>`:'')+
    (iz.market_pe!=null?`<div class="mim"><div class="k">Market P/E (median)</div><div class="v" style="color:${iz.market_pe>=25?'var(--amber)':'var(--muted)'}">${iz.market_pe}x</div></div>`:'')+
    (iz.vix!=null?`<div class="mim"><div class="k">Volatility (VIX)</div><div class="v" style="color:${iz.vix>=28?'var(--red)':iz.vix>=18?'var(--amber)':'var(--green)'}">${iz.vix}</div></div>`:'')+
    (iz.tnx10y!=null?`<div class="mim"><div class="k">10Y Treasury</div><div class="v" style="color:var(--muted)">${iz.tnx10y}%</div></div>`:'')+
    (iz.hy_spread!=null?`<div class="mim"><div class="k">HY credit spread</div><div class="v" style="color:${iz.hy_spread>=5?'var(--red)':iz.hy_spread>=4?'var(--amber)':'var(--green)'}">${iz.hy_spread}%</div></div>`:'')+
    (iz.gold!=null?`<div class="mim"><div class="k">Gold (GLD) · 3mo</div><div class="v" style="color:${(iz.gold_3mo||0)>=0?'var(--green)':'var(--muted)'}">$${iz.gold}${iz.gold_3mo!=null?` / ${iz.gold_3mo>=0?'+':''}${iz.gold_3mo}%`:''}</div></div>`:'')+
    (iz.smh!=null?`<div class="mim"><div class="k">Semis (SMH) · 3mo</div><div class="v" style="color:${(iz.smh_3mo||0)>=0?'var(--green)':'var(--red)'}">$${iz.smh}${iz.smh_3mo!=null?` / ${iz.smh_3mo>=0?'+':''}${iz.smh_3mo}%`:''}</div></div>`:'')+`</div>`;}
  let capNote='';
  if(iz&&iz.cap_vs_eq!=null){const dv=iz.cap_vs_eq;
    const msg=dv<=-2?`the average stock is holding up ${Math.abs(dv).toFixed(1)}pts better than the index — index weakness is a megacap/AI story, not a market story. A red SPY day is not automatically a your-book problem.`
      :dv>=2?`the index is beating the average stock by ${dv.toFixed(1)}pts — narrow megacap leadership; participation is weaker than SPY makes it look.`
      :`cap- and equal-weight are moving together — the tape's move is broad, not a megacap artifact.`;
    capNote=`<div style="font-size:11px;color:var(--muted);margin:6px 0 10px">Cap vs equal weight: ${msg}</div>`;}
  if(DATA.dix_gex){const dg=DATA.dix_gex;
    capNote+=`<div style="font-size:11px;color:var(--muted);margin:0 0 10px">Institutional flow (free SqueezeMetrics data, ${dg.date}): DIX ${dg.dix}% (${dg.dix_pctile}th pctile 1yr) — ${dg.dix_read}; GEX $${dg.gex}B (${dg.gex_pctile}th pctile) — ${dg.gex_read}. Context read, not a regime vote.</div>`;}
  if(M.semis_cycle&&M.semis_cycle.status){const sc=M.semis_cycle;
    capNote+=`<div style="font-size:11px;color:var(--muted);margin:0 0 10px">Semis cycle (Census M3 via FRED, ${sc.date}): inventory-to-shipment ratio ${sc.ratio}, ${sc.yoy>=0?'+':''}${sc.yoy}% YoY — <b>${sc.status}</b>. ${sc.meaning} Context read, not a regime vote.</div>`;}
  if(iz&&(iz.market_pe!=null||iz.vix!=null||iz.hy_spread!=null)){
    const parts=[];
    if(iz.market_pe!=null)parts.push(`the typical S&P 1500 stock trades at ${iz.market_pe}× trailing earnings (median — long-run norm is mid-teens, so ${iz.market_pe>=22?'on the fuller side':iz.market_pe>=17?'a touch rich':'reasonable'})`);
    if(iz.vix!=null)parts.push(`VIX ${iz.vix} = ${iz.vix>=28?'real fear':iz.vix>=18?'some nerves':'calm/complacent'}`);
    if(iz.hy_spread!=null)parts.push(`junk-bond spreads ${iz.hy_spread}% = ${iz.hy_spread>=5?'credit stress building':iz.hy_spread>=4?'mild caution':'credit markets relaxed'}`);
    capNote+=`<div style="font-size:11px;color:var(--muted);margin:0 0 10px">Market snapshot: ${parts.join('; ')}. Valuation + vol + credit together read the risk backdrop; none is a timing signal on its own.</div>`;}
  if(M.oil_shock&&M.oil_shock.status){const os=M.oil_shock;
    capNote+=`<div style="font-size:11px;color:var(--muted);margin:0 0 10px">Oil-shock read (WTI via FRED, ${os.date}): $${os.wti}, ${os.chg_3mo>=0?'+':''}${os.chg_3mo}% 3mo, ${os.above_avg>=0?'+':''}${os.above_avg}% vs 12mo avg (peaked +${os.shock_peak}% this year)${os.cfnai_ma3!=null?`; activity CFNAI-MA3 ${os.cfnai_ma3>=0?'+':''}${os.cfnai_ma3}`:''} — <b>${os.status}</b>. ${os.meaning} Context read, not a regime vote.</div>`;}
  const dotc={ok:'var(--green)',alert:'var(--red)',neutral:'var(--muted)'};
  const mcards=Object.entries(snap).map(([grp,items])=>`<div class="card"><h3>${grp}</h3><div>`+
    items.map(it=>`<div class="mrow"><span class="mdot" style="background:${dotc[it.read]}"></span><span class="ml">${it.label}<div style="font-size:10px;color:var(--muted);margin-top:1px;white-space:normal">${it.meaning||''}</div></span><span class="mc">${it.chg}</span><span class="mv">${it.value}</span></div>`).join('')+`</div></div>`).join('');
  w.innerHTML=top+bl+
    `<div class="riskhead"><div class="rscore"><div class="n" style="color:${col}">${r.score}</div><div class="d">/ 100 risk-on</div><div class="lab" style="color:${col}">${r.label}</div></div>`+
     `<div class="rverdict" style="border-left-color:${col}">Lean ~<b>${r.equity_pct}% long / ${r.cash_pct}% cash</b>. In the ${r.label} regime ~${r.duration_days} day(s)${r.flipped?` — just flipped from ${r.prev_label}`:''}. ${r.to_downgrade!=null?`${r.to_downgrade} pts from a downgrade${r.to_upgrade!=null?', '+r.to_upgrade+' from an upgrade':''}.`:''} Nearest to flipping: <b>${r.weakest&&r.weakest[0]?r.weakest[0].note:'—'}</b>.</div></div>`+
   `<div class="grid2"><div class="card"><h3>Regime signals <span class="muted">${r.n_indicators} inputs · 0–100 risk-on · now includes the cycle</span></h3><div>${inds}</div></div>`+
     `<div class="card"><h3>Regime score <span class="muted">daily history</span></h3><div id="regime-chart"></div></div></div>`+
   `<div style="font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin:4px 0 8px">Market internals · ${iz.n||0} names</div>${strip}${capNote}`+
   `<div style="font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.7px;margin-bottom:8px">Economic tape (FRED) — green dot = the latest move helps stocks, red = headwind</div>`+
   `<div class="grid2b">${mcards}</div>`;
  const c2=$('#regime-chart');if(c2){c2.innerHTML=(hist.length>1)?`<div style="padding:14px 15px">${spark(hist,360,130,col)}<div class="num" style="display:flex;justify-content:space-between;color:var(--muted);font-size:10px;margin-top:4px"><span>${r.history[0].date}</span><span>now ${r.score}</span></div></div>`:'<div class="empty">Builds daily — the timeline fills in as the refresh runs each day.</div>';}}
function modelRows(list){const maxw=Math.max.apply(null,list.map(r=>r.weight))||1;
  return `<table><thead><tr><th class="l">#</th><th class="l" data-k="ticker">Ticker</th><th data-k="grade">Grade</th><th data-k="weight">Weight</th><th class="l">Size</th><th data-k="beta">Beta</th><th data-k="theme">Theme</th></tr></thead><tbody>`+
  list.map((r,i)=>`<tr onclick="openModal('${r.ticker}')"><td class="l num" style="color:var(--muted)">${i+1}</td>`+
    `<td class="l"><span class="tkr">${r.ticker}</span>${r.held?'<span class="btag own">OWN</span>':''}${r.asym?'<span class="btag asym">THEME</span>':''}<span class="sec">${(r.sector||'').slice(0,20)}</span></td>`+
    `<td>${pill(r.grade)}</td><td class="num">${(r.weight*100).toFixed(1)}%</td>`+
    `<td class="l"><span class="wbar" style="width:${Math.round(r.weight/maxw*110)}px"></span></td>`+
    `<td class="num">${fmt(r.beta,2)}</td><td class="num" style="color:var(--muted)">#${r.theme}</td></tr>`).join('')+`</tbody></table>`;}
// HOW MANY BETS IS THIS REALLY? — the answer "10 names" hid the thing that actually mattered: the
// 2026-07-10 model book's 26% semis sleeve produced -5.00% of its -5.05% loss while the other seven
// names netted -0.05%. So blocs get their own row WITH their contribution to the NAV, and an over-cap
// bloc is called out in red rather than left for him to notice.
function blocBlock(mt){const c=mt&&mt.concentration;if(!c||!c.blocs||!c.blocs.length)return '';
  const cap=c.max_theme;
  const rows=c.blocs.slice(0,7).map(b=>{const over=b.weight>cap+1e-9;
    return `<tr><td class="num" style="${over?'color:var(--red);font-weight:700':''}">${(b.weight*100).toFixed(1)}%</td>`+
      `<td class="l" style="${over?'color:var(--red)':''}">${b.label}${over?' <b>&larr; ONE BET</b>':''}</td>`+
      `<td class="l" style="font-size:10.5px">${b.tickers.map(t=>`<span class="tkr" style="cursor:pointer" onclick="openModal('${t}')">${t}</span>`).join(' ')}</td>`+
      `<td class="num ${b.contrib!=null?cls(b.contrib):''}">${b.contrib!=null?pct(b.contrib):'—'}</td></tr>`;}).join('');
  const verdict=c.ok
    ?`<span class="up">PASS</span> — biggest single bet ${((c.top_weight||0)*100).toFixed(1)}% (${c.top_label||'—'}), cap ${(cap*100).toFixed(0)}%.`
    :`<span class="down"><b>OVER CAP</b></span> — ${c.breaches[0].label} is ${(c.breaches[0].weight*100).toFixed(1)}% across ${c.breaches[0].n} tickers. That is <b>one bet, not ${c.breaches[0].n}</b>.`;
  const forced=mt.forced?`<div style="color:var(--red);font-size:11px;margin-top:5px"><b>Frozen over the cap deliberately (force).</b> The concentration was known and accepted, not missed.</div>`:'';
  return `<div style="margin-top:11px;border-top:1px solid var(--border);padding-top:9px">
    <div style="font-size:11.5px;margin-bottom:5px"><b>${c.n_blocs} independent bet(s)</b> across ${(mt.positions||[]).length} names · effective bets <b>${c.eff_bets}</b>
      <span style="color:var(--muted)"> — names that move together are one bet, however many tickers it wears</span></div>
    <table style="font-size:11px"><thead><tr><th>Weight</th><th class="l">Theme</th><th class="l">Names</th>
      <th title="this bloc's contribution to the book's return since it was frozen">Contrib</th></tr></thead><tbody>${rows}</tbody></table>
    <div style="font-size:11px;margin-top:6px">${verdict}</div>${forced}
    <div style="color:var(--muted);font-size:10px;margin-top:4px">grouped by ${(c.mechanisms||[]).join(' + ')}</div></div>`;}
// THE RARE-REVERSAL NOTICEBOARD — separate from the model book on purpose. These are setups to
// RESEARCH, never book positions, and the card must say so: it has no track record yet.
function reversalBlock(){const R=DATA.reversal_watch;if(!R)return '';
  const b=R.bar||{},S=R.setups||[],L=R.ledger||[];
  const bar=`&ge;${Math.round((b.off_high||0)*100)}% off its 52w high · momentum &le;${b.mom} · quality &ge;${b.qual} · growth &ge;${b.grow} · revisions &ge;${b.rev} (analysts <b>raising</b>) · <b>above</b> its 50dma`;
  let body;
  if(!S.length){
    body=`<div class="empty">Nothing qualifies today. <b>That is the expected answer</b> — the setup is rare by design, and an empty board is information, not a failure.</div>`;
  }else{
    const rows=S.map(o=>`<tr onclick="openModal('${o.ticker}')"><td class="l"><span class="tkr">${o.ticker}</span></td>`+
      `<td class="num">$${fmt(o.price,2)}</td><td class="num down">${Math.round(o.off_high*100)}%</td>`+
      `<td class="num ${cls(o.vs50)}">${pct(o.vs50*100)}</td><td class="num">${Math.round(o.momentum)}</td>`+
      `<td class="num">${Math.round(o.quality)}</td><td class="num">${Math.round(o.growth)}</td>`+
      `<td class="num up">${Math.round(o.revisions)}</td><td class="num"><b>+${fmt(o.divergence,1)}</b></td></tr>`).join('');
    const ob=R.one_bet;
    const oneBet=(ob&&ob.same_bet)
      ?`<div style="color:var(--amber);font-size:11.5px;margin-top:7px"><b>These are ONE bet, not ${S.length}.</b> All of them sit in <b>${ob.top_label}</b> — the same de-rating wearing several tickers. Research it as a single idea and pick the best name, don't buy the list.</div>`
      :(ob?`<div style="color:var(--muted);font-size:11px;margin-top:7px">${ob.n_blocs} independent theme(s) across ${S.length} names.</div>`:'');
    body=`<table style="font-size:11.5px"><thead><tr><th class="l">Ticker</th><th>Price</th>`+
      `<th title="how far below its 52-week high">Off high</th><th title="above its 50-day average = the turn is confirmed, not hoped for">vs 50dma</th>`+
      `<th>Mom</th><th>Qual</th><th>Grow</th><th title="analysts actively RAISING estimates - the filter that separates a reversal from a falling knife">Rev</th>`+
      `<th title="(quality+growth+revisions)/3 minus momentum - the gap IS the claim">Diverg</th></tr></thead><tbody>${rows}</tbody></table>${oneBet}`;
  }
  const rec=R.n_scored
    ?`<b>${R.beating}/${R.n_scored}</b> beating SPY since flagged`
    :`no setup has had elapsed time yet`;
  const fresh=R.n_fresh?` · ${R.n_fresh} flagged today (not scored — zero elapsed days)`:'';
  return `<div class="card" style="margin-bottom:14px"><h3>⟲ Rare-Reversal Watch <span class="muted">separate from the model book · ${L.length} in the ledger · ${rec}${fresh}</span></h3>`+
    `<div style="padding:12px 15px"><div style="color:var(--muted);font-size:10.5px;margin-bottom:8px">Bar: ${bar}</div>`+
    body+
    `<div style="color:var(--muted);font-size:10px;margin-top:8px;line-height:1.5"><b>Unproven.</b> The divergence needs point-in-time revisions and that feed only began keeping history 2026-07-28, so this cannot be backtested yet — it records every setup to build a real record instead of an argument. Note: AXON itself would not clear this bar today (revisions 49), so this catches one kind of perfect storm, not all of them. <b>Research before acting.</b></div></div></div>`;}
// The FLAGSHIP FUND (fund.py, 2026-11-15) — the managed successor of the frozen model book.
function fundBlock(){const F=DATA.fund;if(!F)return '';
  const perf=(F.ret!=null)?`<span class="${cls(F.ret)}">${pct(F.ret)}</span> vs SPY <span class="${cls(F.spy_ret)}">${F.spy_ret!=null?pct(F.spy_ret):'n/a'}</span>${F.alpha!=null?` · ahead by <b class="${cls(F.alpha)}">${pct(F.alpha)}</b>`:''}`:'no NAV yet';
  const risk=`beta ${F.beta!=null?F.beta:'n/a (needs 21+ days)'} · worst drop ${F.max_dd!=null?F.max_dd+'%':'—'} (SPY ${F.spy_max_dd!=null?F.spy_max_dd+'%':'—'}) · cash ${F.cash_w!=null?(F.cash_w*100).toFixed(0)+'%':'—'}${F.cash_rate!=null?` earning ${F.cash_rate}%/yr`:''}`;
  const sp=(F.hist||[]).length>1?spark(F.hist.map(h=>h.idx),220,34,'var(--accent)'):'';
  const due=(F.checks_due||[]).length?`<div style="color:var(--amber);font-size:11.5px;margin-top:6px">⚠ Thesis check due: <b>${escH(F.checks_due.join(', '))}</b> — the next review must answer HOLD or SELL, or the fund sells after 10 sessions.</div>`:'';
  const pend=(F.pending||[]).length?`<div style="font-size:11.5px;margin-top:6px">Waiting to fill at the next close: ${F.pending.map(o=>`<b>${o.op} ${o.ticker}</b>${o.reason?` (${o.reason})`:''}`).join(' · ')}</div>`:'';
  const rev=`<div style="font-size:11px;color:${F.review_overdue?'var(--amber)':'var(--muted)'};margin-top:6px">Last review: ${F.last_review||'none yet'} (${F.days_since_review} days ago)${F.review_overdue?' — OVERDUE':''} · reviews run monthly and read the news on every holding</div>`;
  const rows=(F.positions||[]).map(p=>`<tr onclick="openModal('${p.ticker}')"><td class="l"><span class="tkr">${p.ticker}</span>${p.breach?' <span class="lvlpill stop_breach">CHECK</span>':''}</td><td class="num">${p.weight!=null?(p.weight*100).toFixed(1)+'%':'—'}</td><td class="num ${cls(p.ret)}">${p.ret!=null?pct(p.ret):'—'}</td><td class="num" style="color:var(--muted)">${p.entry_date}</td><td class="num">${p.stop!=null?fmt(p.stop,2):'—'}</td><td class="num" style="color:var(--muted)">${p.next_earnings||''}</td><td class="l" style="color:var(--muted);font-size:11px;white-space:normal;max-width:340px;line-height:1.4">${escH((p.thesis||'').slice(0,160))}</td></tr>`).join('');
  const tbl=`<table><thead><tr><th class="l">Ticker</th><th>Weight</th><th>Since entry</th><th>Entered</th><th title="a close through this line triggers a thesis check, not an automatic sale">Check line</th><th>Next print</th><th class="l">Thesis</th></tr></thead><tbody>${rows}</tbody></table>`;
  const tr=(F.trades||[]).filter(t=>t.reason!=='seed').slice(0,8);
  const trades=tr.length?`<div style="font-size:11px;margin-top:8px;line-height:1.6"><b>Recent trades</b><br>${tr.map(t=>`${t.date} <b class="${t.side==='BUY'?'up':'down'}">${t.side}</b> ${t.ticker} @ ${fmt(t.price,2)} — ${escH(t.reason)}${t.note?`: <span style="color:var(--muted)">${escH(String(t.note).slice(0,120))}</span>`:''}`).join('<br>')}</div>`:`<div style="font-size:11px;color:var(--muted);margin-top:8px">No trades since inception yet — the first review decides what changes.</div>`;
  const fr=(F.frozen||[]).map(f=>`${f.id}: ${f.from} → ${f.to} <span class="${cls(f.ret)}">${pct(f.ret)}</span> vs SPY ${pct(f.spy)}`).join(' · ');
  return `<div class="card" style="margin-bottom:14px"><h3>Jarvis Flagship Fund · managed <span class="muted">since ${F.inception} · ${F.days} day(s) · a long-term stock picker, paper-tracked vs SPY · judged at 6 and 12 months, not 5 days</span></h3>`+
    `<div style="padding:12px 15px"><div style="font-size:13px;margin-bottom:4px">${perf} ${sp?`<span style="margin-left:12px">${sp}</span>`:''}</div><div style="font-size:11px;color:var(--muted)">${risk}</div>${due}${pend}${rev}</div>`+
    `<div>${tbl}</div><div style="padding:6px 15px 12px">${trades}`+
    `<div style="color:var(--muted);font-size:10.5px;margin-top:8px;line-height:1.5">Sells only for a reason — thesis broken · takeover · theme over the cap · a researched better name — never because something else ranks higher. A line break is a thesis check, not a sale. Max 3 new names a month; a name past 20% is cut to 15%. Rules: FUND_RULES.md. The fund's own paper book, not your account.${fr?`<br>Earlier frozen books (unmanaged, not credited to the fund): ${fr}`:''}</div></div></div>`;}
function renderBuild(){const w=$('#build-wrap');if(!w)return;const B=DATA.build||{};const m=B.model,rs=B.reshape;
  if(!m||!m.ok){w.innerHTML='<div class="card"><div class="empty">'+((m&&m.note)||'Portfolio builder unavailable.')+'</div></div>';return;}
  const mt=DATA.fund?null:DATA.model_track;
  let mtHtml=fundBlock();
  if(mt){const days=(mt.hist||[]).length;
    const perf=(mt.ret!=null)?`<span class="${cls(mt.ret)}">${pct(mt.ret)}</span> vs SPY <span class="${cls(mt.spy_ret)}">${mt.spy_ret!=null?pct(mt.spy_ret):'n/a'}</span>${mt.alpha!=null?` · alpha <b class="${cls(mt.alpha)}">${pct(mt.alpha)}</b>`:''}`:'no NAV points yet — first lands on the next refresh';
    const chips=(mt.positions||[]).map(p=>`<span style="display:inline-block;border:1px solid var(--border);border-radius:3px;padding:2px 7px;margin:2px 3px 2px 0;font-size:10.5px;cursor:pointer" onclick="openModal('${p.ticker}')"><span class="tkr">${p.ticker}</span> <span style="color:var(--muted)">${(p.weight*100).toFixed(0)}%</span></span>`).join('')+`<span style="display:inline-block;border:1px dashed var(--border);border-radius:3px;padding:2px 7px;margin:2px 0;font-size:10.5px;color:var(--muted)">CASH ${(mt.cash_pct*100).toFixed(0)}%</span>`;
    const navSpark=days>1?spark(mt.hist.map(h=>h.nav),220,34,'var(--accent)'):'';
    mtHtml=`<div class="card" style="margin-bottom:14px"><h3>Jarvis Model Book · tracked <span class="muted">frozen ${mt.since} · ${days} day(s) of NAV · paper-tracked vs SPY bought the same day — judge at 60+ days, not 5</span></h3>`+
      `<div style="padding:12px 15px"><div style="font-size:13px;margin-bottom:8px">${perf} ${navSpark?`<span style="margin-left:12px">${navSpark}</span>`:''}</div><div>${chips}</div>`+
      blocBlock(mt)+
      `<div style="color:var(--muted);font-size:10.5px;margin-top:8px;line-height:1.5">${mt.note||''} · Cash sleeve earns 0 here (real cash ~4%) · every constituent carries a researched call + stop on the Calls tab.</div></div></div>`;}
  const cmp=(rs&&rs.ok)?`beta ${m.beta} vs your live ${rs.before.beta} · ${m.n_themes} themes vs your ~${rs.before.eff_bets} bets`:`beta ${m.beta} · ${m.n_themes} themes`;
  let html=mtHtml+reversalBlock()+`<div class="bnote"><b style="color:var(--amber)">Model portfolio · aggressive</b> — a diversified candidate slate the engine rates strong (${m.n_held} you own · ${m.n_asym} from your themes library). <b>Pick what you believe and run /jarvis before buying</b> — these are screen candidates, not researched calls.</div>`+
    `<div class="card"><h3>Model book · ${m.names} names / ${m.n_themes} themes · ${cmp} · ${m.equity_pct}% invested <span class="muted">click a header to sort · a row to drill down</span></h3><div id="model-wrap"></div></div>`;
  if(rs&&rs.ok){
    const ex=rs.exits.map(x=>x.ticker).join(', ')||'none';
    const ad=rs.buys.map(x=>x.ticker).join(', ')||'none';
    html+=`<div class="card" style="margin-top:14px"><h3>Or reshape your CURRENT book <span class="muted">consolidate, don't replace</span></h3>`+
      `<div style="padding:12px 15px;font-size:12px;line-height:1.8">Keep <b>${rs.keeps.length}</b> · Exit <b class="down">${rs.exits.length}</b> · Add <b class="up">${rs.buys.length}</b> → ${rs.n_names} names, beta <b>${rs.port_beta}</b> (from ${rs.before.beta}), ${rs.n_themes} independent themes.<br>`+
      `<span style="color:var(--muted)">EXIT:</span> ${ex}<br><span style="color:var(--muted)">ADD:</span> ${ad}</div></div>`;
  }
  w.innerHTML=html;
  $('#model-wrap').innerHTML=modelRows(m.rows);sortable('#model-wrap',m.rows,modelRows,{k:'weight',d:-1});}
function rColor(s){return s>=60?'var(--red)':s>=38?'var(--amber)':'var(--green)';}
function riskHoldRows(list){return `<table><thead><tr><th class="l" data-k="ticker">Ticker</th><th data-k="grade">Grade</th><th data-k="weight">Weight</th><th data-k="beta">Beta</th><th data-k="bloc">Bloc</th><th data-k="contrib">Risk contrib</th></tr></thead><tbody>`+
  list.map(h=>`<tr onclick="openModal('${h.ticker}')"><td class="l"><span class="tkr">${h.ticker}</span>${h.spec?' <span class="call TRIM">SPEC</span>':''}</td><td>${h.grade!=null?pill(h.grade):'—'}</td><td class="num">${Math.round(h.weight*100)}%</td><td class="num" title="${h.beta==null?'beta not computable yet (thin price history)':''}">${h.beta!=null?fmt(h.beta,2):'n/a'}</td><td class="num" style="color:var(--muted)">${h.bloc>=0?('#'+(h.bloc+1)):'—'}</td><td class="num">${fmt(h.contrib*100,1)}</td></tr>`).join('')+`</tbody></table>`;}
function renderRisk(){const r=DATA.risk;
  if(!r||!r.ok){$('#risk-wrap').innerHTML='<div class="card"><div class="empty">'+((r&&r.note)||'No portfolio to analyze — sync your book first.')+'</div></div>';if($('#rk-count'))$('#rk-count').textContent='';return;}
  const alerts=r.rules.filter(x=>x.status==='alert').length;if($('#rk-count'))$('#rk-count').textContent=alerts||'';
  const betaCov=(r.beta_coverage!=null&&r.beta_coverage<0.999)?` (of ${Math.round(r.beta_coverage*100)}% measured)`:'';
  const mets=[['Independent bets',r.eff_bets+' / '+r.n_positions],['Avg correlation',r.avg_corr==null?'—':r.avg_corr],['Portfolio beta',(r.port_beta==null?'n/a':r.port_beta)+betaCov],['If market −10%',r.stress_10==null?'n/a':r.stress_10+'% book'+(r.stress_10_equity!=null?` · <b style="color:var(--red)">${r.stress_10_equity}% your money</b>`:' · your money n/a')],['Largest pos',Math.round(r.largest_w*100)+'% '+r.largest+(r.largest_w_equity!=null?` · ${Math.round(r.largest_w_equity*100)}% of equity`:'')],['Top 5 weight',Math.round(r.top5*100)+'%'],['Worst day*',r.worst_day==null?'—':r.worst_day+'%'],['Ann. volatility',r.ann_vol==null?'—':r.ann_vol+'%']];
  const metHtml=mets.map(m=>`<div class="met"><div class="k">${m[0]}</div><div class="v">${m[1]}</div></div>`).join('');
  const ruleHtml=r.rules.map(x=>`<div class="rrule"><span class="rdot d-${x.status}"></span><div class="rl">${x.label}<div class="rn">${x.note||''}</div></div><div class="rv" style="color:${x.status==='alert'?'var(--red)':x.status==='warn'?'var(--amber)':'var(--text)'}">${x.display}</div></div>`).join('');
  const blocs=r.blocs.filter(b=>b.tickers.length>1);
  const blocHtml=blocs.length?blocs.map((b,i)=>`<div class="blocrow"><span class="blocw">${Math.round(b.weight*100)}%</span><span style="color:var(--muted);font-family:var(--mono);font-size:10px">#${i+1}</span><span>${b.tickers.join(', ')}</span></div>`).join(''):'<div class="empty">No tightly-correlated clusters (corr ≥ 0.6) — good.</div>';
  $('#risk-wrap').innerHTML=
    `<div class="riskhead"><div class="rscore"><div class="n" style="color:${rColor(r.score)}">${r.score}</div><div class="d">/ 100 risk</div><div class="lab" style="color:${rColor(r.score)}">${r.label}</div></div>`+
       `<div class="rverdict">${r.verdict}</div></div>`+
     `<div class="metrics" style="margin-bottom:14px">${metHtml}</div>`+
     (function(){const ft=DATA.factor_tilt;if(!ft||!ft.tilt)return '';
        const order=['momentum','growth','revisions','quality','value','institutional','short','sentiment','insider'];
        const bars=order.map(k=>{const v=ft.tilt[k];const c=v==null?'var(--muted)':gColor(v);
          return `<div class="facrow"><span class="fn">${k}</span><span class="ftrack"><span class="ffill" style="width:${Math.max(0,Math.min(100,v||0))}%;background:${c}"></span></span><span class="fv" style="color:${c}">${v==null?'—':Math.round(v)}</span></div>`;}).join('');
        const hi=order.filter(k=>ft.tilt[k]!=null&&ft.tilt[k]>=65),lo=order.filter(k=>ft.tilt[k]!=null&&ft.tilt[k]<=40);
        const read=hi.length?`Your book is a <b>${hi.join(' + ')}</b> bet${lo.length?` and is light on <b>${lo.join(' / ')}</b>`:''} — if ${hi[0]} leadership breaks, most of the book breaks with it.`:'No factor dominates — the book is factor-balanced.';
        return `<div class="card" style="margin-bottom:14px"><h3>Book factor tilt <span class="muted">weight-averaged factor scores of your holdings · ${ft.coverage}% of book scored</span></h3><div style="padding:10px 15px;max-width:520px">${bars}<div style="color:var(--muted);font-size:11px;margin-top:8px;line-height:1.5">${read}</div></div></div>`;})()+
     `<div class="grid2b"><div class="card"><h3>Risk checks <span class="muted">${alerts} red flag(s)</span></h3><div>${ruleHtml}</div></div>`+
       `<div class="card"><h3>What moves together <span class="muted">correlated blocs</span></h3><div>${blocHtml}</div></div></div>`+
     `<div class="card" style="margin-top:14px"><h3>Risk by holding <span class="muted">risk contribution = weight × beta · click a header to sort · click a row to drill down</span></h3><div id="riskhold-wrap"></div></div>`+
     `<div style="color:var(--muted);font-size:10.5px;margin-top:10px;line-height:1.5">*Worst day/week & volatility use your current weights over the available daily history (window limited by your newest holdings — recent IPOs/ETFs shorten it). Correlations from daily returns; a low reading on thin history can understate true concentration.</div>`;
  $('#riskhold-wrap').innerHTML=riskHoldRows(r.holdings);sortable('#riskhold-wrap',r.holdings,riskHoldRows,{k:'contrib',d:-1});}

// AVOID is a suppression tag, not a call — it never appears on the Calls scorecard.
function callsList(){return Object.values(DATA.verdicts||{}).filter(v=>v.call!=='AVOID').map(v=>{const d=DATA.details[v.ticker]||{};
  return Object.assign({},v,{grade:d.grade,name:d.name||v.ticker,owned:d.owned});});}
function updateCallCount(){const e=$('#cl-count');if(e)e.textContent=callsList().length||'';}
const _LVL_PILL_TXT={stop_breach:'STOP',target_hit:'TGT',buy_zone:'ZONE',zone_blown:'STALE'};
function lvlPill(tk){const e=(DATA.level_alerts||[]).find(x=>x.ticker===tk);
  if(!e)return '';
  return `<span class="lvlpill ${e.event}" title="${e.event==='stop_breach'?'stop breached':e.event==='target_hit'?'target hit':e.event==='zone_blown'?'fell through your buy level and kept going — setup stale':'in your buy zone'} — closed $${fmt(e.close,2)} vs $${fmt(e.level,2)}">${_LVL_PILL_TXT[e.event]}</span>`;}
function callRows(l){return `<table><thead><tr><th class="l" data-k="ticker">Ticker</th><th class="l" data-k="call">Call</th><th class="l" data-k="conviction">Conv</th><th data-k="grade">Grade</th><th data-k="since">Since call</th><th data-k="alpha" title="your call's return minus SPY's return over the same days — green means the call actually added value, not just rode the tape">vs SPY</th><th data-k="days_held" title="how long this call has been open. Measured 2026-08-09: closed calls ran a MEDIAN of 14 days, while the names that did 5x or better in this database took 3.2 YEARS. If this column stays in the teens, selection quality cannot produce a multi-bagger.">Held</th><th class="l" data-k="thesis">Thesis</th><th data-k="date">Date</th></tr></thead><tbody>`+
  l.map(v=>`<tr onclick="openModal('${v.ticker}')"><td class="l"><span class="tkr">${v.ticker}${v.owned?'<span class="own" title="you own this"></span>':''}</span>${lvlPill(v.ticker)}<span class="sec">${(v.name||'').slice(0,26)}</span></td><td class="l">${callPill(v.call)}</td><td class="l" style="color:var(--muted);font-size:11px">${v.conviction||'—'}</td><td>${v.grade!=null?pill(v.grade):'—'}</td><td class="num ${v.since!=null&&!v.stale_price?cls(v.since):''}" style="${v.stale_price?'color:var(--muted)':''}" title="${v.stale_price?('price feed stale — last close '+(v.price_date||'')+', not current'):''}">${v.since!=null?pct(v.since)+(v.stale_price?' ⚠':''):'—'}</td><td class="num ${v.alpha!=null&&!v.stale_price?cls(v.alpha):''}" style="${v.stale_price?'color:var(--muted)':''}">${v.alpha!=null?pct(v.alpha):'—'}</td><td class="num" style="color:var(--muted)" title="${v.call==='COMPOUND'?'COMPOUND call — multi-year clock, no target by design':''}">${v.days_held!=null?v.days_held+'d':'—'}</td><td class="l" style="color:var(--muted);font-size:11px;white-space:normal;max-width:360px;line-height:1.45">${v.thesis||''}</td><td class="num" style="color:var(--muted)">${v.date||''}</td></tr>`).join('')+`</tbody></table>`;}
function renderCalls(){const l=callsList();
  if(!l.length){$('#calls-wrap').innerHTML='<div class="empty">No calls yet. Run <b style="color:var(--accent)">/jarvis</b>, <b style="color:var(--accent)">/jarvis-portfolio</b>, or <b style="color:var(--accent)">/jarvis-longs</b> in Claude Code — each researched BUY / HOLD / EXIT / SHORT is recorded here and tracked vs the price at the call. (AVOID just hides a trap — it is not a call.)</div>';$('#calls-sub').textContent='';return;}
  const dir=l.filter(v=>v.since!=null&&!v.stale_price&&['BUY','HOLD','EXIT','SHORT'].includes(v.call));
  const right=dir.filter(v=>(v.call==='BUY'||v.call==='HOLD')?v.since>0:v.since<0).length;
  const alphaCalls=dir.filter(v=>v.alpha!=null);
  const beating=alphaCalls.filter(v=>v.alpha>0).length;
  const beatTxt=alphaCalls.length?` · ${beating}/${alphaCalls.length} beating SPY`:'';
  $('#calls-sub').textContent=`${l.length} researched calls`+(dir.length?` · ${right}/${dir.length} working${beatTxt}`:'')+` · click a header to sort · click a row to drill down`;
  l.sort((a,b)=>String(b.date||'').localeCompare(String(a.date||'')));   // default: newest first
  $('#calls-wrap').innerHTML=callRows(l);sortable('#calls-wrap',l,callRows,{k:'date',d:-1});}

// Closed Calls — the learning ledger: every call that CHANGED, archived with its real outcome.
function closedRows(l){return `<table><thead><tr><th class="l" data-k="ticker">Ticker</th><th class="l" data-k="call">Was</th><th class="l" data-k="close_reason">Became</th><th data-k="days_held">Held</th><th data-k="ret_pct" title="what the CALL earned, not what the price did: a BUY/HOLD earns when the price rises, an EXIT or SHORT earns when it falls. Green always means the call was right.">Return</th><th data-k="alpha" title="the call's return minus SPY's return over the same window">vs SPY</th><th class="l" data-k="thesis">Thesis</th></tr></thead><tbody>`+
  l.map(e=>`<tr onclick="openModal('${e.ticker}')"><td class="l"><span class="tkr">${e.ticker}</span></td><td class="l">${callPill(e.call)}</td><td class="l">${callPill(e.close_reason)}</td><td class="num" style="color:var(--muted)">${e.days_held!=null?e.days_held+'d':'—'}</td><td class="num ${e.ret_pct!=null?cls(e.ret_pct):''}">${e.ret_pct!=null?pct(e.ret_pct):'—'}</td><td class="num ${e.alpha!=null?cls(e.alpha):''}">${e.alpha!=null?pct(e.alpha):'—'}</td><td class="l" style="color:var(--muted);font-size:11px;white-space:normal;max-width:340px;line-height:1.45">${e.thesis||''}</td></tr>`).join('')+`</tbody></table>`;}
function renderClosedCalls(){const l=DATA.closed_calls||[];
  const sub=$('#closed-sub');
  if(!l.length){$('#closed-wrap').innerHTML='<div class="empty">No closed calls yet — this is where Jarvis learns what actually works. The moment a call changes (BUY→HOLD, WATCH→AVOID, etc.) the old call\'s outcome lands here.</div>';if(sub)sub.textContent='the learning ledger — what happened when a call changed';return;}
  const withRet=l.filter(e=>e.ret_pct!=null);
  const avgRet=withRet.length?withRet.reduce((s,e)=>s+e.ret_pct,0)/withRet.length:null;
  const withAlpha=l.filter(e=>e.alpha!=null);
  const avgAlpha=withAlpha.length?withAlpha.reduce((s,e)=>s+e.alpha,0)/withAlpha.length:null;
  const hiConv=l.filter(e=>e.conviction==='high'&&e.ret_pct!=null);
  const hiAvg=hiConv.length?hiConv.reduce((s,e)=>s+e.ret_pct,0)/hiConv.length:null;
  if(sub)sub.textContent=`${l.length} closed`+(avgRet!=null?` · avg return ${pct(avgRet)}`:'')+(avgAlpha!=null?` · avg vs SPY ${pct(avgAlpha)}`:'')+(hiAvg!=null?` · high-conv avg ${pct(hiAvg)}`:'')+` · click a header to sort`;
  $('#closed-wrap').innerHTML=closedRows(l);sortable('#closed-wrap',l,closedRows,{k:'closed_date',d:-1});}

function earnDays(dstr){const t=new Date();t.setHours(0,0,0,0);const d=new Date(dstr+'T00:00:00');return Math.round((d-t)/86400000);}
function whenPill(n){if(isNaN(n))return '';if(n<0)return `<span class="when past">${-n}d ago</span>`;if(n===0)return '<span class="when soon">today</span>';if(n<=7)return `<span class="when soon">in ${n}d</span>`;return `<span class="when next">in ${n}d</span>`;}
// kind badge for the Events tab — macro catalysts (FOMC/CPI/JOBS...) get loud colors
function kindPill(r){const k=r.kind||'EARNINGS';
  if(k==='EARNINGS')return '<span class="call WATCH" style="opacity:.8">EARNINGS</span>';
  const hi=r.importance==='high';
  return `<span class="call ${hi?'EXIT':'TRIM'}" title="${r.note||''}">${k}</span>`;}
// Est/Act/Surprise render ONLY if something actually populates them. They were empty in 0 of 1327
// earnings_calendar rows — three columns of "—" across the whole tab. Conditional, not deleted:
// if the feed ever starts writing EPS, the columns come back on their own.
function earnRows(list){const eps=list.some(r=>r.est!=null||r.act!=null||r.surp!=null);
  const epsHead=eps?`<th data-k="est">Est EPS</th><th data-k="act">Act EPS</th><th data-k="surp">Surprise</th>`:'';
  return `<table><thead><tr><th class="l" data-k="kind">Event</th><th class="l" data-k="name">What</th><th data-k="grade">Grade</th><th class="l" data-k="date">When</th><th data-k="date">Date</th>${epsHead}</tr></thead><tbody>`+
  list.map(r=>{const nd=earnDays(r.date);const macro=r.kind&&r.kind!=='EARNINGS';const hi=macro&&r.importance==='high';
    const first=macro?`<td class="l">${kindPill(r)}</td><td class="l" style="${hi?'color:var(--text);font-weight:600':'color:var(--muted)'};font-size:12px">${r.name}${r.note?`<div style="color:var(--muted);font-weight:400;font-size:10.5px;margin-top:2px">${r.note}</div>`:''}</td>`
                     :`<td class="l">${kindPill(r)}</td><td class="l"><span class="tkr">${r.ticker}${r.owned?'<span class="own" title="you own this"></span>':''}</span><span class="sec">${(r.name||'').slice(0,26)}</span></td>`;
    const epsCells=eps?`<td class="num">${r.est!=null?fmt(r.est,2):'—'}</td><td class="num">${r.act!=null?fmt(r.act,2):'—'}</td><td class="num ${r.surp!=null?cls(r.surp):''}">${r.surp!=null?pct(r.surp):'—'}</td>`:'';
    return `<tr ${macro?'':`onclick="openModal('${r.ticker}')"`} style="${hi?'background:rgba(255,84,112,.05);border-left:2px solid var(--red)':''}">${first}<td>${r.grade!=null?pill(r.grade):'—'}</td><td class="l">${whenPill(nd)}</td><td class="num" style="color:var(--muted)">${r.date}</td>${epsCells}</tr>`;}).join('')+`</tbody></table>`;}
function renderMarketNews(){const el=$('#mktnews-wrap');if(!el)return;const n=DATA.market_news||[];
  if(!n.length){el.innerHTML='<div class="empty">No macro headlines cached yet — populates on the daily refresh.</div>';return;}
  el.innerHTML='<div class="news" style="margin-top:0">'+n.map(newsCard).join('')+'</div>';}
// Headlines come from outside (yfinance, Yahoo RSS): their text is ESCAPED, never trusted as HTML,
// and a link is kept only if it is http(s) - a javascript: URL in href would run on a page that
// carries his dollar figures (2026-11-13 review).
function escH(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function safeHref(u){u=String(u||'').trim();return /^https?:\/\//i.test(u)?escH(u):'';}
function newsCard(a){const h=safeHref(a.url);return `<a class="nart" ${h?`href="${h}" target="_blank" rel="noopener"`:''}><div class="nt">${escH(a.title)}</div>${a.summary?`<div class="ns">${escH(a.summary)}</div>`:''}<div class="nm">${escH([a.pub,a.date].filter(Boolean).join(' · '))}</div></a>`;}
function renderEarnings(){const e=(DATA.earnings||[]).map(r=>Object.assign({},r,{grade:r.grade!=null?r.grade:(DATA.details[r.ticker]||{}).grade}));
  if(!e.length){$('#earn-wrap').innerHTML='<div class="empty">No events loaded yet — they populate on the daily refresh.</div>';$('#earn-sub').textContent='';return;}
  const up=e.filter(r=>earnDays(r.date)>=0).length;const macro=e.filter(r=>r.kind&&r.kind!=='EARNINGS').length;
  $('#earn-sub').textContent=`${e.length} events · ${up} upcoming · ${macro} macro catalysts (red = market-moving) · earnings show big players (≥$100B) + your held/called names only · click a header to sort`;
  $('#earn-wrap').innerHTML=earnRows(e);sortable('#earn-wrap',e,earnRows,{k:'date',d:1});}

function sortable(sel,list,rend,st){st=st||{k:null,d:1};const w=$(sel);
  function mark(){w.querySelectorAll('th[data-k]').forEach(th=>{const o=th.querySelector('.sar');if(o)o.remove();if(th.dataset.k===st.k){const a=document.createElement('span');a.className='sar';a.style.color='var(--accent)';a.textContent=st.d>0?' ▲':' ▼';th.appendChild(a);}});}
  w.querySelectorAll('th[data-k]').forEach(th=>th.onclick=()=>{const k=th.dataset.k;st.d=(st.k===k)?-st.d:-1;st.k=k;
    const s=list.slice().sort((a,b)=>{let x=a[k],y=b[k];if(typeof x==='string'||typeof y==='string')return st.d*String(x==null?'':x).localeCompare(String(y==null?'':y));return st.d*(((x==null?-1e9:x))-((y==null?-1e9:y)));});
    w.innerHTML=rend(s);sortable(sel,list,rend,st);});
  mark();}
function nav(sec){document.querySelectorAll('#nav a').forEach(a=>a.classList.toggle('active',a.dataset.sec===sec));
  document.querySelectorAll('.section').forEach(s=>s.classList.toggle('active',s.id==='sec-'+sec));
  const T={dashboard:['Dashboard',`Your book and the market, ${DATA.scored_date||''}`],brief:['Market Brief','The tape, the internals, and the health of all 11 sectors — laid against what you actually own'],regime:['Macro & Regime','Cycle phase + risk-on/cash signal + the economic tape'],book:['My Book','Live holdings + options'],risk:['Risk','Concentration, correlation & stress — the sanity check'],build:['Build','A model portfolio to pick from + reshape your book'],calls:['Jarvis Calls','Researched BUY / HOLD / EXIT / SHORT calls, tracked vs price-at-call (AVOID just suppresses a trap — not shown here)'],ideas:['Top Longs','Grade is the screen · badge is the verdict: green BUY = Jarvis-vetted, gray UNVETTED = not researched (don\'t buy on score alone), amber = not now'],puts:['Top Puts','Weakest-graded names'],themes:['Themes','Thematic ideas'],earnings:['Events & Catalysts','Earnings dates + macro catalysts (FOMC, CPI, jobs) — red rows are market-moving']};
  $('#ttl').textContent=T[sec][0];$('#sub').textContent=T[sec][1];}
function render(){
  const bs=DATA.book_sync||{},bd=bs.days_ago;
  const bstale=(bd!=null&&bd>=3);
  const bsTxt=bd==null?'—':(bd===0?'today':(bd===1?'1d ago':bd+'d ago'));
  const bsBadge=`<div class="badge" title="Your Robinhood positions only update on a manual sync — market data auto-refreshes daily. If you've traded since, ask Claude to re-sync.">Book synced <b style="color:${bstale?'var(--amber)':'inherit'}">${bsTxt}${bstale?' ⚠':''}</b></div>`;
  $('#badges').innerHTML=`<div class="badge">Regime <b>${(DATA.regime&&DATA.regime.label)||'—'}</b></div><div class="badge">Scored <b>${DATA.scored_count}</b></div><div class="badge">As of <b>${DATA.scored_date||'—'}</b></div>${bsBadge}`;
  $('#foot').innerHTML=`<span class="dot"></span>Live from local DB<br>Built ${DATA.generated_at}`
    +` <a href="#" onclick="TABS.reload();return false" title="Re-read the file from disk — the daily refresh rewrites it every evening, and an open tab does not notice on its own" style="color:var(--accent);text-decoration:none">↻ reload</a>`
    +`<br>Ask <b style="color:var(--accent)">/jarvis</b> to act`;
  renderKPIs();renderPerf(false);renderDonut();
  $('#book-wrap').innerHTML=holdRows(DATA.holdings);sortable('#book-wrap',DATA.holdings,holdRows,{k:'value',d:-1});
  $('#opt-wrap').innerHTML=optRows(DATA.options);
  $('#longs-wrap').innerHTML=ideaRows(DATA.top_longs);sortable('#longs-wrap',DATA.top_longs,ideaRows,{k:'grade',d:-1});
  $('#puts-wrap').innerHTML=ideaRows(DATA.top_puts);sortable('#puts-wrap',DATA.top_puts,ideaRows,{k:'grade',d:1});
  renderThemes();renderEarnings();renderCalls();renderClosedCalls();renderRisk();renderActions();renderRegimeHero();renderRegime();renderBuild();renderMarketNews();renderBrief();updateCallCount();
  if($('#rg-label')&&DATA.regime&&DATA.regime.ok){const e=$('#rg-label');e.textContent=DATA.regime.score;e.style.color=rgColor(DATA.regime.label);}
  document.querySelectorAll('#nav a').forEach(a=>a.onclick=()=>nav(a.dataset.sec));nav('dashboard');}
/* ------------------------------------------------------- FRESHNESS + ONE-TAB (2026-08-11)
   The owner: "i have too many jarvis terminal tabs at once ... i opened up my computer and its still
   showing data from yesterday ... this staleness and sluggishness and tendency to leave behind old
   husks."

   THOSE ARE ONE BUG, NOT THREE. This is a file:// document: it renders once when opened and then
   never looks at the file again — while run_daily rewrites that same file every evening. So a tab
   left open silently freezes at the build it was opened with, and the only way to see today's
   numbers was to open the file AGAIN, which spawns another tab. The husks were the symptom; the
   frozen tab was the disease. Diagnosed 2026-08-11: his data was fine (DB had that day's 1,559
   rows, HTML rebuilt 23:35, task exit 0) — only the open tab was old.

   1. IT RELOADS ITSELF when he comes back to it. This is the part that stops husks being created,
      because he no longer needs to re-open the file to get fresh numbers.
   2. NEWEST TAB WINS — and the old tab CLOSES ITSELF, silently, adding nothing to the page. The
      first version put a full-screen "this is an old tab" panel here on the folklore that Chrome
      forbids window.close(); he rejected it as exactly the bloat we strip out of the dashboard,
      and he was right on both counts — see becomeHusk() for what Chrome actually allows.
   3. IT NEVER LIES ABOUT ITS AGE. An old build says so, in colour. Same house rule as the rest of
      the terminal: stale must never look identical to fresh. */
const TABS=(function(){
  const KEY='jarvis_tab_claim', ID=Math.random().toString(36).slice(2)+Date.now().toString(36);
  const OPENED=Date.now();
  let husk=false, hiddenAt=0;
  // "YYYY-MM-DD HH:MM" (local, from DATA.generated_at) -> Date. Null if unparseable, and null
  // means UNKNOWN age — we then say nothing rather than invent a reassuring "fresh".
  function builtAt(){const m=String(DATA.generated_at||'').match(/(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    return m?new Date(+m[1],+m[2]-1,+m[3],+m[4],+m[5]):null;}
  function buildAgeH(){const b=builtAt();return b?(Date.now()-b.getTime())/36e5:null;}
  function openAgeH(){return (Date.now()-OPENED)/36e5;}
  function fmtH(h){return h==null?'unknown':(h<1?Math.round(h*60)+'m':(h<48?h.toFixed(1)+'h':Math.round(h/24)+'d'));}
  // Re-read the file from disk. A bare location.reload() can be served from cache for file:// URLs,
  // which would "refresh" to the very same stale bytes and look like the fix had failed — so the
  // URL carries a throwaway query. file:// ignores it for path resolution.
  function hardReload(){try{location.replace(location.href.split('?')[0]+'?t='+Date.now());}
    catch(e){location.reload();}}
  function claim(){try{localStorage.setItem(KEY,JSON.stringify({id:ID,opened:OPENED,built:DATA.generated_at}));}catch(e){}}
  function banner(){
    const el=document.getElementById('freshbar'); if(!el) return;
    const a=buildAgeH();
    // 18h is the honest line: the daily task runs ~5pm, so anything older than one cycle means a
    // refresh was missed or the market has moved on since this page was written.
    if(a==null||a<18){el.style.display='none';return;}
    const bad=a>=40;
    el.style.display='block';
    el.style.background=bad?'rgba(255,64,64,.12)':'rgba(255,193,7,.12)';
    el.style.borderColor=bad?'var(--red)':'var(--amber)';
    el.innerHTML='<b style="color:'+(bad?'var(--red)':'var(--amber)')+'">This page was built '+fmtH(a)+' ago.</b> '
      +'The numbers below are from that build, not from right now. '
      +'<button onclick="TABS.reload()" style="margin-left:8px;padding:2px 10px;border-radius:4px;border:1px solid currentColor;background:transparent;color:inherit;cursor:pointer">Reload from disk</button>'
      +(bad?' <span style="opacity:.8">If reloading does not change the date, the daily refresh has not run — ask Claude to run it.</span>':'');
  }
  // An old tab just LEAVES. No panel, no buttons, no explanation — the owner, 2026-08-12: "why cant
  // old tabs just delete themselves ... thats exactly the unnecessary bloat we are trying to avoid".
  // He was right and the first version was wrong: it shipped a full-screen paragraph because of the
  // folklore that Chrome forbids window.close() on tabs the user opened. The real rule is narrower
  // — a tab may close itself while it has a single history entry — and this page qualifies, because
  // nothing here pushes state and hardReload() uses location.replace(). Measured history.length===1
  // and a successful self-close in BOTH headed and headless Chrome (scratch_verify_tabs.py).
  function becomeHusk(){
    if(husk) return; husk=true;
    window.close();
    // If some future Chrome ever refuses, the tab must not sit there impersonating a live one.
    // The signal then goes in the TAB TITLE — the tab strip is where he closes tabs anyway, so it
    // costs the page itself zero pixels. Never fires when close() succeeds: the tab is already gone.
    setTimeout(function(){document.title='⚠ old tab — close me';},400);
  }
  window.addEventListener('storage',function(e){
    if(e.key!==KEY||!e.newValue) return;
    var o; try{o=JSON.parse(e.newValue);}catch(_){return;}
    if(!o||o.id===ID) return;
    // strictly-newer wins; identical timestamps break the tie on id so two tabs opened in the same
    // millisecond cannot both declare themselves the husk and leave him with no live tab.
    if(o.opened>OPENED||(o.opened===OPENED&&o.id>ID)) becomeHusk(o);
  });
  document.addEventListener('visibilitychange',function(){
    if(document.hidden){hiddenAt=Date.now();return;}
    if(husk) return;
    // Only ever reloads on RETURNING to the tab — never while he is using it, so a refresh can
    // never eat a scroll position, an open drill-down, or something half-typed. Coming back from
    // a closed laptop is exactly the moment the page is most likely to be a day behind.
    var awayMin=(Date.now()-(hiddenAt||OPENED))/6e4;
    if(awayMin>=3){hardReload();return;}
    banner();
  });
  claim(); setInterval(banner,60000);
  return {reload:hardReload,banner:banner,buildAgeH:buildAgeH,openAgeH:openAgeH,fmtH:fmtH,
          isHusk:function(){return husk;},id:ID};
})();
render();TABS.banner();
</script>
</body></html>"""


if __name__ == "__main__":
    main()
