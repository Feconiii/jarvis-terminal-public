"""
market_brief.py — the data layer behind the owner's MARKET BRIEF (the newsletter).

WHY (2026-08-03). He asked for "a newsletter basically... health of each sector and how the market
is treating it." The terminal already knew a great deal about individual NAMES (57 verdicts, 1,500
graded tickers) and about the MARKET AS A WHOLE (regime score, cycle phase) — and almost nothing
about the layer in between: **which parts of the market are being paid, and which are being sold.**

That gap is not academic. July 2026 hurt because most of the book sat in one sector while the
regime engine, correctly, said the market was fine. A market-level "AGGRESSIVE" and a stock-level
"MU scores 76" were both true, and both useless, because the thing that actually moved his money
was a SECTOR being repriced. This module reads that layer.

WHAT IT MEASURES, and why each one earns its place (structure borrowed from the letters that have
survived — Bespoke's Morning Lineup tape/sector/breadth spine, Hedgeye's "Big Picture -> Macro Grind
-> Risk Ranges" escalation, Variant Perception's leading-indicators-plus-tactical-divergence split,
and Julius de Kempenaer's RRG rotation quadrants):

  1. THE TAPE      — SPY, equal-weight RSP, semis, momentum factor, bonds, credit, gold, dollar,
                     VIX, 10yr. What every desk looks at before it forms an opinion.
  2. INTERNALS     — four divergences that matter more than the index level: cap-vs-equal-weight
                     (is the rally narrow?), credit appetite, semis leadership, and
                     defensives-vs-cyclicals (what is the market treating as SAFE?).
  2b. TESTED       — outside ideas that passed our own test (tested_signals.py, 2026-11-14): the
                     S&P / Nasdaq-100 200-day trend gate and, inside a midterm window, the
                     midterm base rate. Context lines with their sample sizes, never a call.
  3. SECTOR HEALTH — for all 11 GICS sectors: relative performance vs SPY, RRG quadrant
                     (LEADING / WEAKENING / LAGGING / IMPROVING), constituent breadth (% of the
                     sector's S&P 1500 names above their own 50d and 200d), median momentum grade,
                     and earnings-revisions breadth. Price tells you what happened; breadth and
                     revisions tell you whether it can continue.
  4. HIS OVERLAY   — his actual sector weights laid against those verdicts, so the brief can say
                     "you are 67% in the one sector the market is selling" instead of leaving him
                     to work it out.

HONESTY RULES (house rules, carried through):
  - Any input that is missing stays None and is REPORTED as unknown. There is no neutral-50 filler,
    no assumed benchmark weight, no forward-filled price. "Unknown, not calm."
  - Breadth is computed from the sector's actual constituents, not inferred from the ETF, so a
    sector that is being held up by two mega-caps reads as the narrow thing it is.
  - Stale series (last close older than the market's latest date) are flagged, never used silently.
  - Nothing here is a call. This module produces the FACTS a brief is written from; the verdict
    still requires research (Rule Zero).
"""
from __future__ import annotations

import datetime
import json
import logging
import pathlib

from database import get_conn, get_latest_market_date

log = logging.getLogger(__name__)
ROOT = pathlib.Path(__file__).parent

# ---------------------------------------------------------------- what we watch

BENCH = "SPY"

# The tape: (ticker, label, unit, plain-English "what it tells you").
# `unit` matters for honesty: a yield that moves 4.48 -> 4.69 is +21 BASIS POINTS, not "+4.6%".
# Quoting a rate change as a percent return is the kind of small lie that makes a brief untrustworthy.
TAPE = [
    ("SPY",   "S&P 500",          "pct", "the market itself"),
    ("RSP",   "S&P equal-weight", "pct", "the average stock, not the biggest ones"),
    ("SMH",   "Semiconductors",   "pct", "your book's dominant bet"),
    ("MTUM",  "Momentum factor",  "pct", "the only factor we can prove works"),
    ("TLT",   "20yr Treasuries",  "pct", "long-duration bonds — up = growth fear or easing"),
    ("HYG",   "High-yield credit","pct", "junk bonds — the first place trouble shows"),
    ("GLD",   "Gold",             "pct", "debasement / fear hedge"),
    ("UUP",   "US dollar",        "pct", "up = tightening financial conditions"),
    ("^TNX",  "10yr yield",       "bp",  "the discount rate on every long-duration story"),
    ("^VIX",  "VIX",              "pt",  "the price of protection"),
]

# 11 GICS sectors -> SPDR ETF, plus the plain-English handle the owner thinks in.
SECTORS = [
    ("XLK",  "Information Technology", "Tech"),
    ("XLC",  "Communication Services", "Comms / media"),
    ("XLY",  "Consumer Discretionary", "Discretionary"),
    ("XLI",  "Industrials",            "Industrials"),
    ("XLF",  "Financials",             "Financials"),
    ("XLV",  "Health Care",            "Healthcare"),
    ("XLE",  "Energy",                 "Energy"),
    ("XLB",  "Materials",              "Materials"),
    ("XLP",  "Consumer Staples",       "Staples"),
    ("XLU",  "Utilities",              "Utilities"),
    ("XLRE", "Real Estate",            "Real estate"),
]

DEFENSIVE = ["XLP", "XLU", "XLV"]
CYCLICAL = ["XLY", "XLI", "XLB", "XLF"]

WINDOWS = [("1d", 1), ("1w", 5), ("1m", 21), ("3m", 63), ("6m", 126)]


# ---------------------------------------------------------------- primitives

def _series(tickers, n=400):
    """{ticker: [(date, close), ...]} oldest->newest. Absent ticker simply absent."""
    out = {}
    if not tickers:
        return out
    with get_conn() as c:
        qs = ",".join("?" * len(tickers))
        rows = c.execute(
            f"SELECT ticker, date, close FROM daily_prices "
            f"WHERE ticker IN ({qs}) AND close IS NOT NULL ORDER BY ticker, date",
            list(tickers),
        ).fetchall()
    for tk, d, px in rows:
        out.setdefault(tk, []).append((d, float(px)))
    for tk in out:
        out[tk] = out[tk][-n:]
    return out


def _ret(s, n):
    """Percent return over the last n sessions. None if the history is short."""
    if not s or len(s) <= n:
        return None
    a, b = s[-1 - n][1], s[-1][1]
    if not a:
        return None
    return (b - a) / a * 100


def _chg(s, n, unit):
    """Change over n sessions in the unit that is TRUE for this series.

    pct = percent return · bp = basis points (yields) · pt = index points (VIX).
    """
    if not s or len(s) <= n:
        return None
    a, b = s[-1 - n][1], s[-1][1]
    if unit == "bp":
        return (b - a) * 100
    if unit == "pt":
        return b - a
    return None if not a else (b - a) / a * 100


def _sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def _pct_above_ma(s, n):
    """True/False/None — is the last close above its own n-day average?"""
    if len(s) < n:
        return None
    m = _sma([p for _, p in s], n)
    return None if m is None else s[-1][1] > m


def _rrg(s_etf, s_bench):
    """JdK-style Relative Rotation coordinates, simplified but faithful.

    RS-Ratio    = 100 * (relative strength / its own 63d average)  -> is it OUTperforming?
    RS-Momentum = 100 * (RS-Ratio / its own 10d average)           -> is that IMPROVING?

    Quadrants: >100/>100 LEADING · >100/<100 WEAKENING · <100/<100 LAGGING · <100/>100 IMPROVING.
    The point of the quadrant (over raw return) is that it separates "winning" from "still winning" —
    a sector can be the best 6-month performer and already be rolling over.
    """
    if not s_etf or not s_bench:
        return None
    bench = dict(s_bench)
    rel = [(d, p / bench[d]) for d, p in s_etf if d in bench and bench.get(d)]
    if len(rel) < 90:
        return None
    vals = [v for _, v in rel]
    ratio_series = []
    for i in range(63, len(vals)):
        m = sum(vals[i - 63:i]) / 63
        if m:
            ratio_series.append(100 * vals[i] / m)
    if len(ratio_series) < 15:
        return None
    ratio = ratio_series[-1]
    m10 = sum(ratio_series[-10:]) / 10
    mom = 100 * ratio / m10 if m10 else None
    if mom is None:
        return None
    if ratio >= 100:
        quad = "LEADING" if mom >= 100 else "WEAKENING"
    else:
        quad = "IMPROVING" if mom >= 100 else "LAGGING"
    return {"rs_ratio": round(ratio, 2), "rs_mom": round(mom, 2), "quadrant": quad}


# ---------------------------------------------------------------- constituent breadth

def _constituent_breadth(latest_date):
    """% of each sector's S&P 1500 constituents above their own 50d / 200d.

    This is the honest read the ETF cannot give you: XLK can be green because three names carry it
    while 70% of tech is below its 200-day. Only names with a fresh close are counted; the sample
    size rides along so a thin sector is never presented as a firm reading.
    """
    with get_conn() as c:
        sectors = dict(c.execute(
            "SELECT ticker, sector FROM universe WHERE sector IS NOT NULL"
        ).fetchall())
        etf = {t for (t,) in c.execute(
            "SELECT ticker FROM security_type WHERE sec_type='ETF'"
        ).fetchall()}
        rows = c.execute(
            "SELECT ticker, date, close FROM daily_prices WHERE date >= date(?, '-320 day') "
            "AND close IS NOT NULL ORDER BY ticker, date", (latest_date,)
        ).fetchall()

    by_tk = {}
    for tk, d, px in rows:
        if tk in sectors and tk not in etf:
            by_tk.setdefault(tk, []).append((d, float(px)))

    agg = {}
    for tk, s in by_tk.items():
        if s[-1][0] != latest_date:          # stale name — excluded, never forward-filled
            continue
        a50, a200 = _pct_above_ma(s, 50), _pct_above_ma(s, 200)
        r1m = _ret(s, 21)
        b = agg.setdefault(sectors[tk], {"n": 0, "a50": 0, "n50": 0, "a200": 0, "n200": 0, "r1m": []})
        b["n"] += 1
        if a50 is not None:
            b["n50"] += 1
            b["a50"] += 1 if a50 else 0
        if a200 is not None:
            b["n200"] += 1
            b["a200"] += 1 if a200 else 0
        if r1m is not None:
            b["r1m"].append(r1m)

    out = {}
    for sec, b in agg.items():
        med = None
        if b["r1m"]:
            v = sorted(b["r1m"])
            med = v[len(v) // 2]
        out[sec] = {
            "n": b["n"],
            "pct_above_50": round(100 * b["a50"] / b["n50"], 1) if b["n50"] >= 5 else None,
            "pct_above_200": round(100 * b["a200"] / b["n200"], 1) if b["n200"] >= 5 else None,
            "median_1m": round(med, 1) if med is not None else None,
        }
    return out


def _sector_grades():
    """Median composite + momentum grade, and revisions breadth, per sector — from OUR engine.

    Revisions breadth = share of analyst EPS revisions that were UP over 30 days. It is the closest
    thing we have to a forward look: price says what happened, revisions say what the sell side now
    thinks is coming. (.15 of the composite, second-largest weight, but note it only began
    persisting history on 2026-07-28 — it is not yet back-testable.)
    """
    with get_conn() as c:
        d = c.execute("SELECT MAX(date) FROM factor_scores").fetchone()[0]
        rows = c.execute(
            "SELECT sector, composite, f_momentum FROM factor_scores "
            "WHERE date=? AND sector IS NOT NULL", (d,)
        ).fetchall()
        rd = c.execute("SELECT MAX(date) FROM estimate_revisions").fetchone()[0]
        rev = c.execute(
            "SELECT u.sector, e.up30, e.down30 FROM estimate_revisions e "
            "JOIN universe u ON u.ticker=e.ticker WHERE e.date=? AND u.sector IS NOT NULL", (rd,)
        ).fetchall()

    grades = {}
    for sec, comp, mom in rows:
        g = grades.setdefault(sec, {"comp": [], "mom": []})
        if comp is not None:
            g["comp"].append(comp)
        if mom is not None:
            g["mom"].append(mom)
    revs = {}
    for sec, up, dn in rev:
        u, dd = (up or 0), (dn or 0)
        if u + dd > 0:
            r = revs.setdefault(sec, [0, 0])
            r[0] += u
            r[1] += dd

    def med(v):
        return round(sorted(v)[len(v) // 2], 1) if v else None

    out = {}
    for sec in set(list(grades) + list(revs)):
        g = grades.get(sec, {"comp": [], "mom": []})
        r = revs.get(sec)
        out[sec] = {
            "median_composite": med(g["comp"]),
            "median_momentum": med(g["mom"]),
            "rev_breadth": round(100 * r[0] / (r[0] + r[1]), 1) if r else None,
            "rev_n": (r[0] + r[1]) if r else 0,
            "score_date": d,
        }
    return out


# ---------------------------------------------------------------- sector backfill

# Yahoo's sector names -> GICS, so his non-index holdings land in the same buckets as the ETFs.
_YF_TO_GICS = {
    "technology": "Information Technology",
    "financial services": "Financials",
    "healthcare": "Health Care",
    "consumer cyclical": "Consumer Discretionary",
    "consumer defensive": "Consumer Staples",
    "basic materials": "Materials",
    "industrials": "Industrials",
    "energy": "Energy",
    "utilities": "Utilities",
    "real estate": "Real Estate",
    "communication services": "Communication Services",
}


def backfill_sectors(tickers=None):
    """Give his OFF-INDEX holdings a sector, so his own money is visible to sector analysis.

    Positions outside the S&P 1500 carry no sector in `universe`, so a large part of a book can be
    invisible to every sector read the terminal could produce. Yahoo already returns a sector for these names;
    we simply never stored it.

    ETFs are deliberately left alone: a thematic fund is not a GICS sector, and forcing DRAM into
    "Information Technology" would be exactly the plausible-default this project bans. They are
    reported separately as thematic exposure instead.
    """
    import yfinance as yf

    tickers = tickers if tickers is not None else _missing_sector_tickers()
    done, skipped = 0, []
    with get_conn() as c:
        etf = {t for (t,) in c.execute("SELECT ticker FROM security_type WHERE sec_type='ETF'")}
        for tk in tickers:
            if tk in etf:
                skipped.append(f"{tk} (ETF — not a GICS sector)")
                continue
            try:
                info = yf.Ticker(tk).info or {}
            except Exception as e:
                skipped.append(f"{tk} (lookup failed: {type(e).__name__})")
                continue
            gics = _YF_TO_GICS.get((info.get("sector") or "").strip().lower())
            if not gics:
                skipped.append(f"{tk} (no sector returned)")   # stated, never guessed
                continue
            c.execute(
                "INSERT INTO universe (ticker, name, sector, sub_industry, updated_at) "
                "VALUES (?,?,?,?,date('now')) ON CONFLICT(ticker) DO UPDATE SET "
                "sector=excluded.sector, sub_industry=excluded.sub_industry, "
                "updated_at=excluded.updated_at",
                (tk, info.get("shortName") or tk, gics, info.get("industry")),
            )
            done += 1
        c.commit()
    log.info("backfill_sectors: %d filled, %d skipped", done, len(skipped))
    return done, skipped


def _missing_sector_tickers():
    """Held names + open calls that have no sector on file."""
    tks = set()
    try:
        d = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8"))
        tks |= {h.get("ticker") or h.get("symbol") for h in (d.get("stocks") or [])
                if (h.get("market_value") or 0) > 0}
    except Exception:
        pass
    try:
        v = json.loads((ROOT / "cache" / "verdicts.json").read_text(encoding="utf-8"))
        tks |= set((v.get("verdicts") or v).keys())
    except Exception:
        pass
    tks = {t for t in tks if t and isinstance(t, str) and t.isupper()}
    if not tks:
        return []
    with get_conn() as c:
        qs = ",".join("?" * len(tks))
        have = {t for (t,) in c.execute(
            f"SELECT ticker FROM universe WHERE ticker IN ({qs}) AND sector IS NOT NULL",
            list(tks))}
    return sorted(tks - have)


# ---------------------------------------------------------------- his book

def _book_by_sector():
    """His live sector weights. Returns (weights, gross, synced_at, unmapped[], funds[]).
    (2026-11-14: the two early returns gave 4 values to a 5-name unpack, so a missing or empty
    book crashed the WHOLE brief instead of showing "no synced positions".)"""
    p = ROOT / "cache" / "portfolio.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}, None, None, [], []
    held = [(h.get("ticker") or h.get("symbol"), h.get("market_value") or 0)
            for h in (d.get("stocks") or [])]
    held = [(t, v) for t, v in held if t and v > 0]
    if not held:
        return {}, None, d.get("synced_at"), [], []
    with get_conn() as c:
        qs = ",".join("?" * len(held))
        sec = dict(c.execute(
            f"SELECT ticker, sector FROM universe WHERE ticker IN ({qs})",
            [t for t, _ in held]).fetchall())
        etf = {t for (t,) in c.execute(
            f"SELECT ticker FROM security_type WHERE sec_type='ETF' AND ticker IN ({qs})",
            [t for t, _ in held])}
    gross = sum(v for _, v in held)
    w, unmapped, funds = {}, [], []
    for t, v in held:
        if t in etf:
            # A thematic fund is not a GICS sector. Reported as its own line, never forced into one.
            funds.append({"ticker": t, "weight": round(100 * v / gross, 1)})
            continue
        s = sec.get(t)
        if not s:
            unmapped.append(t)                 # stated, never bucketed into a guess
            continue
        w[s] = w.get(s, 0) + v
    return ({k: round(100 * v / gross, 1) for k, v in w.items()},
            round(gross, 2), d.get("synced_at"), unmapped, funds)


# ---------------------------------------------------------------- the brief

def _health(sec_row):
    """A 0-100 sector health read, and the one-line verdict that goes in the brief.

    Four equally-weighted pillars, each scored only if present (missing shrinks the denominator
    rather than defaulting to neutral):
      TREND    relative 3-month performance vs SPY
      BREADTH  % of constituents above their own 200-day
      GRADE    median momentum score of the sector's names
      FORWARD  earnings-revisions breadth
    """
    parts, missing = [], []

    rel3 = sec_row.get("rel_3m")
    if rel3 is None:
        missing.append("trend")
    else:
        parts.append(max(0, min(100, 50 + rel3 * 2.5)))

    b = sec_row.get("pct_above_200")
    if b is None:
        missing.append("breadth")
    else:
        parts.append(b)

    m = sec_row.get("median_momentum")
    if m is None:
        missing.append("grade")
    else:
        parts.append(m)

    rb = sec_row.get("rev_breadth")
    if rb is None or sec_row.get("rev_n", 0) < 20:
        missing.append("revisions")
    else:
        parts.append(rb)

    if not parts:
        return None, "unknown — no usable data", missing, None
    score = round(sum(parts) / len(parts), 1)
    if score >= 65:
        v = "HEALTHY — being paid, and broadly"
    elif score >= 55:
        v = "OK — working, but not the leadership"
    elif score >= 45:
        v = "MIXED — index up, internals not confirming"
    elif score >= 35:
        v = "WEAK — the market is selling this"
    else:
        v = "BROKEN — trend, breadth and estimates all down"

    # The single most useful thing a sector table can surface is a sector ARGUING WITH ITSELF.
    # An average hides it; the disagreement is the trade. Two cases are worth naming:
    #   price falling while estimates rise  -> the market is de-rating, not downgrading (his MU case)
    #   price rising while breadth is thin  -> a few names are carrying an index that looks fine
    tension = None
    rel1 = sec_row.get("rel_1m")
    if rb is not None and sec_row.get("rev_n", 0) >= 20:
        # Take whichever window shows the bigger disagreement — a one-month de-rating against
        # rising estimates is exactly the MU/semis situation, and it does not show up at 3 months.
        cand = [x for x in (rel1, rel3) if x is not None]
        worst = min(cand) if cand else None
        best = max(cand) if cand else None
        if worst is not None and worst < -2 and rb >= 65:
            w = "month" if worst == rel1 else "quarter"
            tension = (f"price down {abs(worst):.1f}pp vs SPY this {w} while {rb:.0f}% of analyst "
                       f"revisions are UP — de-rating, not a downgrade in the business")
        elif best is not None and best > 2 and rb <= 45:
            w = "month" if best == rel1 else "quarter"
            tension = (f"price up {best:.1f}pp vs SPY this {w} while only {rb:.0f}% of revisions "
                       f"are up — the price is ahead of the earnings")
    if tension is None and b is not None and rel1 is not None and rel1 > 0 and b < 55:
        tension = (f"outperforming this month with only {b:.0f}% of its names above their own "
                   f"200-day — a few stocks are carrying it")
    a50 = sec_row.get("pct_above_50")
    if tension is None and a50 is not None and a50 <= 35:
        tension = (f"only {a50:.0f}% of its names are above even their 50-day — near-total "
                   f"internal breakdown regardless of what the ETF shows")
    return score, v, missing, tension


def analyze():
    """Everything the brief needs, as data. No prose, no calls."""
    latest = get_latest_market_date()
    if not latest:
        raise RuntimeError("no market date — refuse to write a brief on no data")

    import tested_signals
    tape_tk = [t for t, _, _, _ in TAPE]
    sec_tk = [t for t, _, _ in SECTORS]
    px = _series(sorted(set(tape_tk + sec_tk + [BENCH] + tested_signals.TICKERS)))
    bench = px.get(BENCH) or []

    def stale(tk):
        s = px.get(tk)
        return (not s) or s[-1][0] != latest

    # --- tape
    tape = []
    for tk, label, unit, why in TAPE:
        s = px.get(tk) or []
        row = {"ticker": tk, "label": label, "unit": unit, "why": why,
               "last": round(s[-1][1], 2) if s else None,
               "stale": stale(tk), "as_of": s[-1][0] if s else None}
        for name, n in WINDOWS:
            r = _chg(s, n, unit)
            row[name] = round(r, 2) if r is not None else None
        tape.append(row)

    # --- internals: the four divergences
    def spread(a, b, n):
        ra, rb = _ret(px.get(a) or [], n), _ret(px.get(b) or [], n)
        return None if (ra is None or rb is None) else round(ra - rb, 2)

    def basket(tks, n):
        v = [_ret(px.get(t) or [], n) for t in tks]
        v = [x for x in v if x is not None]
        return None if not v else sum(v) / len(v)

    def def_cyc(n):
        d, c = basket(DEFENSIVE, n), basket(CYCLICAL, n)
        return None if (d is None or c is None) else round(d - c, 2)

    internals = {
        "cap_vs_equal": {"1m": spread("SPY", "RSP", 21), "3m": spread("SPY", "RSP", 63),
                         "means": "positive = the rally is the mega-caps only; the average stock is not invited"},
        "credit_appetite": {"1m": spread("HYG", "TLT", 21), "3m": spread("HYG", "TLT", 63),
                            "means": "positive = investors still want risky debt; negative = they are hiding in government bonds"},
        "semis_leadership": {"1m": spread("SMH", "SPY", 21), "3m": spread("SMH", "SPY", 63),
                             "means": "your book's single biggest exposure, measured against the market"},
        "defensives_vs_cyclicals": {"1m": def_cyc(21), "3m": def_cyc(63),
                                    "means": "positive = money is paying for safety (staples/utilities/health) over growth"},
        "momentum_factor": {"1m": spread("MTUM", "SPY", 21), "3m": spread("MTUM", "SPY", 63),
                            "means": "the one factor we measured as real — is it being paid right now?"},
    }

    # --- sectors
    breadth = _constituent_breadth(latest)
    grades = _sector_grades()
    book_w, gross, synced, unmapped, funds = _book_by_sector()

    sectors = []
    for etf, gics, handle in SECTORS:
        s = px.get(etf) or []
        row = {"etf": etf, "sector": gics, "handle": handle, "stale": stale(etf)}
        for name, n in WINDOWS:
            r = _ret(s, n)
            row[name] = round(r, 2) if r is not None else None
            rb = _ret(bench, n)
            row["rel_" + name] = round(r - rb, 2) if (r is not None and rb is not None) else None
        row.update(_rrg(s, bench) or {"rs_ratio": None, "rs_mom": None, "quadrant": None})
        row.update(breadth.get(gics) or {"n": 0, "pct_above_50": None, "pct_above_200": None,
                                         "median_1m": None})
        row.update(grades.get(gics) or {"median_composite": None, "median_momentum": None,
                                        "rev_breadth": None, "rev_n": 0})
        row["book_weight"] = book_w.get(gics)
        row["health"], row["verdict"], row["missing"], row["tension"] = _health(row)
        sectors.append(row)

    ranked = sorted(sectors, key=lambda r: (r["health"] is None, -(r["health"] or 0)))

    # --- outside ideas that passed our own test (Bravos, 2026-11-14). Context lines, never a call.
    try:
        tested = tested_signals.analyze(px, latest)
    except Exception as e:      # a broken read is reported as missing, never as a calm reading
        log.warning("tested signals failed: %s", e)
        tested = None

    # --- his overlay: where his money sits vs what the market is paying
    overlay = []
    for r in ranked:
        w = r["book_weight"]
        if w:
            overlay.append({"sector": r["sector"], "weight": w, "health": r["health"],
                            "quadrant": r["quadrant"], "verdict": r["verdict"]})

    return {
        "as_of": latest,
        "generated": datetime.date.today().isoformat(),
        "tape": tape,
        "internals": internals,
        "tested": tested,
        "sectors": ranked,
        "book": {"weights": book_w, "gross": gross, "synced_at": synced,
                 "unmapped": unmapped, "funds": funds, "overlay": overlay,
                 "covered_pct": round(sum(book_w.values()), 1) if book_w else None},
        "stale_series": [t for t in sorted(set(tape_tk + sec_tk)) if stale(t)],
    }


def full():
    """analyze() plus the bottom line — what the dashboard and the /jarvis-brief skill consume."""
    d = analyze()
    d["bottom_line"] = bottom_line(d)
    return d


# ---------------------------------------------------------------- the bottom line

def _levels():
    """Live stop/target/buy-zone events from the monitor. Empty on failure — never a fake all-clear."""
    try:
        import monitor
        active, _fired = monitor.check_levels(dry_run=True)   # dry_run: read the levels, push nothing
        return active or []
    except Exception as e:
        log.debug("brief levels: %s", e)
        return None


def _earnings():
    """Dollars of his book walking into a print. None (stated) if it cannot be computed."""
    try:
        import earnings_risk
        rows, meta = earnings_risk.upcoming()
        return {"rows": rows, "meta": meta}
    except Exception as e:
        log.debug("brief earnings: %s", e)
        return None


_ORDINALS = {2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth",
             7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth", 11: "eleventh"}
_COUNTS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
           7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven"}


def _health_rank(n):
    """1 -> 'healthiest', 2 -> 'second-healthiest', 3 -> 'third-healthiest'. Rank is the
    sector's real index in the health-sorted list, so no two sectors can claim the same place."""
    return "healthiest" if n == 1 else f"{_ORDINALS.get(n, str(n) + 'th')}-healthiest"


def _count_word(n):
    return _COUNTS.get(n, str(n))


def _join_and(items):
    items = list(items)
    if len(items) <= 1:
        return items[0] if items else ""
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return f"{', '.join(items[:-1])} and {items[-1]}"


def bottom_line(d):
    """WHAT'S GOOD · WHAT'S BAD · WHAT THIS MEANS FOR YOU · YOUR MOVE TODAY.

    Every line is derived from a number computed above — this is a reading of the evidence, not a
    forecast. The "what this means" section is explicitly ARITHMETIC (if the last month's pace
    simply continued), never a prediction, because the honest answer to "what will happen" is that
    nobody knows and the only thing we can size is the exposure.
    """
    good, bad, means = [], [], []
    I, secs = d["internals"], d["sectors"]
    bk = d["book"]
    by_name = {s["sector"]: s for s in secs}
    lv = _levels()
    er = _earnings()

    # ---- what's good
    ca = I["credit_appetite"]["1m"]
    if ca is not None and ca > 0:
        good.append(f"**Credit is calm** — junk bonds are beating government bonds by {ca:.1f}pp "
                    f"this month. Credit cracks BEFORE equities do, every time. It hasn't.")
    cve = I["cap_vs_equal"]["3m"]
    if cve is not None and cve < 0:
        good.append(f"**The rally is broadening, not narrowing** — the average stock is beating the "
                    f"mega-caps by {abs(cve):.1f}pp over three months. Most people have this backwards.")
    dc = I["defensives_vs_cyclicals"]["1m"]
    if dc is not None and dc < 0:
        good.append(f"**No flight to safety** — cyclicals are still beating defensives by "
                    f"{abs(dc):.1f}pp. Nobody is hiding in utilities and toothpaste.")
    # ONE bullet for the healthy sectors he owns, not one per sector. Ranks come from the sector's
    # actual position in `secs` (health-sorted) — the old line called EVERY non-first sector
    # "second-healthiest", so #2 and #3 both claimed second place on the same page.
    owned_healthy = [(i, s) for i, s in enumerate(secs)
                     if s["book_weight"] and s["health"] is not None and s["health"] >= 65]
    if owned_healthy:
        parts = [f"{s['sector']} ({_health_rank(i + 1)}, {s['book_weight']:.1f}% of your "
                 f"book, {s['pct_above_200']:.0f}% of its names above their own 200-day)"
                 for i, s in owned_healthy]
        good.append(f"**You own {sum(s['book_weight'] for _, s in owned_healthy):.1f}% across the "
                    f"market's healthy sectors** — {'; '.join(parts)}.")
    for s in secs:
        if s["book_weight"] and s.get("tension") and "de-rating" in (s["tension"] or ""):
            good.append(f"**{s['sector']} is being de-rated, not downgraded** — {s['rev_breadth']:.0f}% "
                        f"of analyst revisions are UP while the price falls. Businesses fine, multiple "
                        f"compressing. That is the kind of drawdown you hold through, not panic out of.")

    # ---- what's bad
    # key= on the weight ONLY. Sorting raw (weight, dict) tuples falls through to comparing
    # the dicts whenever two sectors carry the SAME book weight -> TypeError, which took the
    # whole Market Brief (and with it the dashboard build) down on 2026-08-09.
    weights = sorted([(s["book_weight"], s) for s in secs if s["book_weight"]],
                     key=lambda t: t[0], reverse=True)
    if weights:
        w, s = weights[0]
        dollars = f" (~${bk['gross'] * w / 100:,.0f})" if bk.get("gross") else ""
        bad.append(f"**{w:.1f}% of your book is {s['sector']}**{dollars} — concentration is the "
                   f"failure mode that has actually cost you money, not stock picking.")
    hurt = [(s["book_weight"], s) for s in secs
            if s["book_weight"] and s["health"] is not None and s["health"] < 55]
    for w, s in sorted(hurt, key=lambda t: t[0], reverse=True):   # same tie bug as above
        dollars = f" ~${bk['gross'] * w / 100:,.0f}" if bk.get("gross") else ""
        bad.append(f"**{w:.1f}%{dollars} sits in {s['sector']}** — {s['verdict'].split('—')[1].strip()}.")
    mf = I["momentum_factor"]["1m"]
    if mf is not None and mf < -2:
        bad.append(f"**Momentum is being sold** — the momentum factor is {abs(mf):.1f}pp behind the "
                   f"market this month. It is the ONE factor we proved works, and it is a headwind "
                   f"on the whole engine right now, not just on single names.")
    sl = I["semis_leadership"]["1m"]
    if sl is not None and sl < -5:
        bad.append(f"**Semis are {abs(sl):.1f}pp behind the market this month** — your single "
                   f"largest exposure, being repriced.")
    if lv:
        br = [e for e in lv if e.get("event") == "stop_breach"]
        if br:
            bad.append(f"**{len(br)} stops are breached** ({', '.join(e['ticker'] for e in br[:6])}"
                       f"{'…' if len(br) > 6 else ''}) — each one is a call whose risk level has "
                       f"failed and needs a thesis-broken vs price-dipped answer.")
    elif lv is None:
        bad.append("**Level monitor unavailable** — stops could not be checked. Unknown, not clear.")
    if er and er["meta"].get("pct_at_risk_soon"):
        m = er["meta"]
        bad.append(f"**${m['at_risk_soon']:,.0f} — {m['pct_at_risk_soon']:.0f}% of your equity — "
                   f"reports earnings within 7 days** across {m['n_imminent']} position(s). At your "
                   f"leverage that is the largest single risk on this page.")
    age = (er or {}).get("meta", {}).get("sync_age_days")
    if age and age > 3:
        bad.append(f"**Your book was synced {age} days ago** — every dollar figure here is that old. "
                   f"Re-sync with /jarvis-portfolio before acting on a size.")

    # ---- what this means for you (arithmetic, explicitly not a forecast)
    if weights and bk.get("gross"):
        w, s = weights[0]
        r1 = s.get("rel_1m")
        if r1 is not None:
            drag = bk["gross"] * w / 100 * r1 / 100
            verb = "cost" if drag < 0 else "added"
            means.append(f"Your biggest sector ran {r1:+.1f}pp versus the market last month. On "
                         f"${bk['gross'] * w / 100:,.0f} that {verb} about **${abs(drag):,.0f}** "
                         f"relative to just owning the index. If the same pace simply continued for "
                         f"another month it would be another ${abs(drag):,.0f} — that is arithmetic, "
                         f"not a forecast.")
    # Name and sum the SAME sectors. The old line said "the two healthiest" but summed every
    # sector scoring >=65 — it named 2 and counted 3, printing 59.8% where the two it named
    # were 15.4%. Whatever the count is, it is stated and it matches the arithmetic.
    healthy = [s for s in secs if s["health"] is not None and s["health"] >= 65]
    if healthy:
        owned = sum(s["book_weight"] or 0 for s in healthy)
        names = _join_and(s["sector"] for s in healthy)
        lead = ("The healthiest sector right now is" if len(healthy) == 1
                else f"The {_count_word(len(healthy))} healthiest sectors right now are")
        means.append(f"{lead} {names}. You hold **{owned:.1f}%** there. Everything else you own "
                     f"is in a sector the market is currently repricing or ignoring.")
    if er and er["meta"].get("n_imminent"):
        means.append(f"This week is decided by earnings, not by macro: {er['meta']['n_imminent']} of "
                     f"your positions print. Those are binary events you are holding through by "
                     f"choice — there is no partial position in your style, so the only decision "
                     f"available is hold it or exit it before the date.")
    tens = [s for s in secs if s["book_weight"] and s.get("tension")]
    if tens:
        means.append("The signal to track is whether the estimate side keeps holding up. While "
                     "revisions stay high and price falls, you are being de-rated and patience is "
                     "correct. If revisions roll over, that becomes a downgrade and patience becomes "
                     "denial. That is the line to watch, and it is checkable every day.")

    # ---- your move today (priority order, ONE thing)
    move, why = None, None
    soon = []
    if er:
        soon = [r for r in er["rows"] if r.get("value") and (r.get("days_out") or 99) <= 3]
    breached = {e["ticker"] for e in (lv or []) if e.get("event") == "stop_breach"}
    both = [r for r in soon if r["ticker"] in breached]
    if both:
        r = sorted(both, key=lambda x: x.get("days_out", 99))[0]
        move = f"Decide {r['ticker']} before it reports ({r['date']})."
        why = (f"It is the only name that is both through its stop AND printing inside three days "
               f"(~${r['value']:,.0f}). Letting the print make the decision is the one outcome you "
               f"can still avoid today. Thesis broken → EXIT. Price dipped, thesis intact → HOLD "
               f"and say so out loud.")
    elif soon:
        r = sorted(soon, key=lambda x: x.get("days_out", 99))[0]
        move = f"Decide {r['ticker']} before it reports ({r['date']})."
        why = (f"~${r['value']:,.0f} into a binary event inside three days. Hold or exit — those "
               f"are the only two options in your style, and both are fine. Not choosing is not.")
    elif breached:
        move = f"Give a verdict on the {len(breached)} breached stop(s): {', '.join(sorted(breached))}."
        why = "A stop that is breached and unanswered is just a loss you have not looked at yet."
    else:
        move = "Nothing today."
        why = ("No position is through a stop into a print, and nothing in the buy zones is fundable. "
               "A brief that manufactures an action every day teaches you to ignore it.")

    return {"good": good, "bad": bad, "means": means,
            "move": move, "move_why": why,
            "levels": lv, "earnings": (er["meta"] if er else None)}


# ---------------------------------------------------------------- rendering

def _f(v, suffix="%", w=7):
    return ("n/a").rjust(w) if v is None else (f"{v:+.2f}{suffix}").rjust(w)


def to_text(d=None):
    d = d or analyze()
    L = []
    A = L.append
    A(f"MARKET BRIEF — data as of {d['as_of']}")
    A("=" * 78)

    A("")
    A("THE TAPE   (% moves, except yields in bp and VIX in points)")
    A(f"{'':22s}{'last':>10s}{'1d':>9s}{'1w':>9s}{'1m':>9s}{'3m':>9s}   unit")
    for r in d["tape"]:
        flag = "  (STALE)" if r["stale"] else ""
        last = f"{r['last']:,.2f}" if r["last"] is not None else "n/a"
        u = {"pct": "%", "bp": "bp", "pt": "pts"}[r["unit"]]
        A(f"{r['label'][:22]:22s}{last:>10s}"
          f"{_f(r['1d'],'',9)}{_f(r['1w'],'',9)}{_f(r['1m'],'',9)}{_f(r['3m'],'',9)}   {u}{flag}")

    A("")
    A("INTERNALS — the divergences that matter more than the index level")
    for k, v in d["internals"].items():
        A(f"  {k.replace('_',' '):26s} 1m {_f(v['1m'],'pp',9)}   3m {_f(v['3m'],'pp',9)}")
        A(f"  {'':26s} {v['means']}")

    A("")
    A(f"TESTED OUTSIDE SIGNALS — Bravos ideas that passed our own test (read, not a call; "
      f"{(d.get('tested') or {}).get('source', 'research/')})")
    t = d.get("tested")
    if not t:
        A("  n/a — the tested-signals read failed this run (nothing is being hidden)")
    else:
        for r in t["trend_gate"]:
            A(f"  {r['line']}")
        if t.get("midterm"):
            A(f"  {t['midterm']['line']}")
        A("  Tested and dropped: the yield curve as an 18-month clock, net liquidity -> inflation,")
        A(f"  the KOSPI canary, credit widening while stocks rise. Why: {t.get('source') or 'the research file'}.")

    A("")
    A("SECTOR HEALTH — ranked. (rel = vs SPY; brd = % of the sector's names above their own 200d)")
    A(f"{'sector':24s}{'health':>7s}{'quadrant':>11s}{'rel1m':>8s}{'rel3m':>8s}"
      f"{'brd50':>7s}{'brd200':>7s}{'rev':>6s}{'you':>6s}")
    for r in d["sectors"]:
        h = f"{r['health']:.0f}" if r["health"] is not None else "n/a"
        q = r["quadrant"] or "n/a"
        b50 = f"{r['pct_above_50']:.0f}%" if r["pct_above_50"] is not None else "n/a"
        b200 = f"{r['pct_above_200']:.0f}%" if r["pct_above_200"] is not None else "n/a"
        rev = f"{r['rev_breadth']:.0f}%" if r["rev_breadth"] is not None else "n/a"
        you = f"{r['book_weight']:.0f}%" if r["book_weight"] else "—"
        A(f"{r['sector'][:24]:24s}{h:>7s}{q:>11s}{_f(r['rel_1m'],'',8)}{_f(r['rel_3m'],'',8)}"
          f"{b50:>7s}{b200:>7s}{rev:>6s}{you:>6s}")
    A("")
    for r in d["sectors"]:
        miss = f"   [no {', '.join(r['missing'])}]" if r["missing"] else ""
        A(f"  {r['sector'][:24]:24s} {r['verdict']}{miss}")

    tensions = [r for r in d["sectors"] if r.get("tension")]
    if tensions:
        A("")
        A("SECTORS ARGUING WITH THEMSELVES — where the average hides the trade")
        for r in tensions:
            A(f"  {r['sector']}: {r['tension']}")

    bk = d["book"]
    A("")
    A(f"YOUR BOOK vs THAT — gross ${bk['gross']:,.0f}, synced {bk['synced_at']}"
      if bk["gross"] else "YOUR BOOK — no synced positions")
    for o in bk["overlay"]:
        A(f"  {o['weight']:5.1f}%  {o['sector'][:24]:24s} {o['verdict']}")
    if bk["funds"]:
        A("  thematic funds (no GICS sector by design):")
        for f in bk["funds"]:
            A(f"  {f['weight']:5.1f}%  {f['ticker']}")
    if bk["unmapped"]:
        A(f"  NO SECTOR ON FILE — invisible to this table: {', '.join(bk['unmapped'])}")
    if bk["covered_pct"] is not None:
        A(f"  sector view covers {bk['covered_pct']:.0f}% of gross")

    if d["stale_series"]:
        A("")
        A(f"STALE INPUTS (excluded from any claim): {', '.join(d['stale_series'])}")

    b = d.get("bottom_line") or bottom_line(d)
    plain = lambda s: s.replace("**", "")
    A("")
    A("=" * 78)
    A("THE BOTTOM LINE")
    A("")
    A("WHAT'S GOOD")
    for x in b["good"] or ["  (nothing in the data qualifies today — that is itself the read)"]:
        A(f"  + {plain(x)}")
    A("")
    A("WHAT'S BAD")
    for x in b["bad"] or ["  (nothing flagged)"]:
        A(f"  - {plain(x)}")
    A("")
    A("WHAT THIS MEANS FOR YOU")
    for x in b["means"]:
        A(f"  > {plain(x)}")
    A("")
    # Same rule as the tab: the Brief reports what the evidence points at, it does not issue a
    # rival verdict. The single ranked to-do list is the Dashboard's action panel (and
    # `python -m sentinel.now`), so the two surfaces cannot disagree the way they used to.
    A(f"WHAT THIS POINTS AT:  {plain(b['move_why'] or b['move'])}")
    A("  Your ranked to-do list is the Dashboard action panel (or: python -m sentinel.now).")
    return "\n".join(L)


def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Market brief data layer")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--backfill-sectors", action="store_true",
                    help="fill missing sectors for off-index holdings/calls (one light Yahoo call each)")
    a = ap.parse_args()
    if a.backfill_sectors:
        done, skipped = backfill_sectors()
        print(f"filled {done}")
        for s in skipped:
            print("  skipped:", s)
        return
    if a.json:
        print(json.dumps(full(), indent=2, default=str))
    else:
        print(to_text(full()))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    _cli()
