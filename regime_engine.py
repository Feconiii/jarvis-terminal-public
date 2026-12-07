"""
regime_engine.py — the daily market-regime model (the macro answer, persisted).

The terminal grades stocks; THIS answers the question that actually drives returns:
"risk-on or raise cash, right now — and is the AI/semis leadership still healthy?"

Signal-driven, not date-driven (nobody can date the top). Every day it reads ~7 free
indicators, each voting risk-on→risk-off (0–100), and blends them into one regime score
→ AGGRESSIVE / CONSTRUCTIVE / NEUTRAL / DEFENSIVE / RISK-OFF, a suggested equity/cash
split, the regime's duration, and the exact triggers that would flip it.

Indicators (all free; most from data already in the DB):
  trend       SPY vs its 50/200-day moving averages
  breadth     % of the 1,500-stock universe above their own 200-day  (true breadth)
  volatility  VIX level
  curve       10y–3m Treasury spread (^TNX–^IRX)        — recession gauge
  credit      high-yield bonds (HYG) vs 50-day          — risk appetite
  rotation    offensive vs defensive sector leadership
  ai_lead     semis (SMH) relative strength vs SPY       — the bubble-health gauge

Persists daily to regime_history. Used by build_dashboard (the regime hero + Regime tab)
and /jarvis-regime (as its quantitative backbone). Runnable: python regime_engine.py
"""
import sys
import json
import logging
from datetime import datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from database import get_conn

log = logging.getLogger(__name__)
FRED_CACHE = ROOT / "cache" / "fred_cache.json"


def _fred_series(sid):
    """A FRED economic series via the keyless public CSV endpoint, cached daily.
    Returns [[date, value], ...]. The macro data (credit spread, Fed liquidity) the
    ETF prices can't give us — free, no API key, no registration."""
    cache = {}
    try:
        cache = json.loads(FRED_CACHE.read_text(encoding="utf-8"))
    except Exception:
        pass
    today = datetime.now().strftime("%Y-%m-%d")
    ent = cache.get(sid)
    if not (ent and ent.get("fetched") == today and ent.get("data")):
        try:
            import requests
            # the library's default User-Agent: generic, nothing personal (owner's call 2026-11-15:
            # no email to FRED, which needs no contact). FRED's edge also resets a custom
            # "jarvis-terminal" name from the droplet — measured 2026-11-15, see fund._tbill_series.
            r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", timeout=30)
            if r.status_code == 200:
                data = []
                for line in r.text.strip().splitlines()[1:]:
                    p = line.split(",")
                    if len(p) == 2 and p[1] not in (".", ""):
                        try:
                            data.append([p[0], float(p[1])])
                        except Exception:
                            pass
                if data:
                    cache[sid] = {"fetched": today, "data": data}
                    FRED_CACHE.parent.mkdir(parents=True, exist_ok=True)
                    FRED_CACHE.write_text(json.dumps(cache), encoding="utf-8")
                    ent = cache[sid]
        except Exception as e:
            log.debug("fred %s: %s", sid, e)
    return (ent or {}).get("data", [])

# extra market series the engine needs (added to the daily price fetch in run_data)
MACRO_TICKERS = ["^VIX", "^TNX", "^IRX", "HYG", "TLT", "SMH", "GLD", "UUP",
                 "RSP",   # equal-weight S&P — cap-vs-equal divergence read (megacap story vs market story)
                 "MTUM",  # momentum-factor ETF — rotation_monitor's "is the momentum trade extended" read
                 "QQQ"]   # Nasdaq-100 — the brief's tested 200-day trend gate (tested_signals.py)

OFFENSE = ["XLK", "XLY", "XLF", "XLI"]
DEFENSE = ["XLU", "XLP", "XLV"]

_HIST_DDL = """CREATE TABLE IF NOT EXISTS regime_history(
    date TEXT PRIMARY KEY, raw_score REAL, score REAL, label TEXT, equity_pct INTEGER,
    trend REAL, breadth REAL, volatility REAL, curve REAL,
    credit REAL, rotation REAL, ai_lead REAL, liquidity REAL, cycle REAL)"""

# ~2 months of trading days. Backtest: smoothing the score over this window cut whipsaw
# label-flips ~50% with no cost to drawdown protection or return — and no lookahead (it's
# a trailing average of PAST readings). The displayed label runs off the smoothed score.
SMOOTH_WINDOW = 42

# weights reflect the evidence: trend + credit + breadth + liquidity are the durable
# regime drivers; VIX (coincident) and the yield curve (12–24mo lag) are slow context.
WEIGHTS = {"trend": 0.20, "credit": 0.16, "breadth": 0.16, "liquidity": 0.12, "cycle": 0.10,
           "rotation": 0.08, "ai_lead": 0.08, "volatility": 0.05, "curve": 0.05}


def _prices(ticker, n=260):
    with get_conn() as c:
        rows = c.execute("SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
                         (ticker, n)).fetchall()
    return [float(r["close"]) for r in reversed(rows) if r["close"]]


def _ret(vals, n):
    return (vals[-1] / vals[-n] - 1.0) if (len(vals) > n and vals[-n]) else None


def _clip(x, lo=5, hi=95):
    return float(np.clip(x, lo, hi))


def _ind_trend():
    p = _prices("SPY", 230)
    if len(p) < 60:
        return None
    last = p[-1]
    sma50 = np.mean(p[-50:])
    sma200 = np.mean(p[-200:]) if len(p) >= 200 else np.mean(p)
    score = 50 + (20 if last > sma200 else -25) + (15 if last > sma50 else -12) + (10 if sma50 > sma200 else -10)
    pos = "above" if last > sma200 else "below"
    return {"score": _clip(score), "note": f"SPY {pos} 200-day", "detail": f"{last:.0f} vs {sma200:.0f}"}


def _ind_breadth():
    """% of the universe trading above its own 200-day average — computed from our prices."""
    try:
        import pandas as pd
        with get_conn() as c:
            cutoff = c.execute("SELECT DISTINCT date FROM daily_prices ORDER BY date DESC LIMIT 1 OFFSET 200").fetchone()
            cut = cutoff["date"] if cutoff else "0"
            rows = c.execute("SELECT ticker, date, close FROM daily_prices WHERE date >= ? AND close > 0", (cut,)).fetchall()
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["ticker", "date", "close"])
        g = df.groupby("ticker")["close"]
        means = g.mean()
        last = g.last()
        counts = g.count()
        valid = counts[counts >= 100].index   # need enough history to be meaningful
        if len(valid) < 50:
            return None
        above = (last[valid] > means[valid]).mean() * 100
        return {"score": _clip(above, 5, 98), "note": f"{above:.0f}% of stocks above 200-day",
                "detail": f"{len(valid)} names"}
    except Exception as e:
        log.debug("breadth: %s", e)
        return None


def _ind_volatility():
    vix = None
    p = _prices("^VIX", 5)
    if p:
        vix = p[-1]
    else:
        try:
            from data.providers import get_vix
            vix = get_vix()
        except Exception:
            pass
    if not vix:
        return None
    # cap the low-VIX benefit — ultra-low VIX is complacency, not max bullish (it's coincident)
    score = _clip(min(70, 80 - max(0, vix - 13) * 2.4))
    return {"score": score, "note": f"VIX {vix:.1f}", "detail": "calm" if vix < 17 else ("elevated" if vix < 25 else "stressed")}


def _ind_curve():
    tnx = _prices("^TNX", 3)
    irx = _prices("^IRX", 3)
    if not tnx or not irx:
        return None
    t = tnx[-1] / (10 if tnx[-1] > 20 else 1)   # ^TNX sometimes quoted ×10
    i = irx[-1] / (10 if irx[-1] > 20 else 1)
    spread = t - i
    score = _clip(60 + spread * 35)   # +1% → 95, flat → 60, −1% inverted → 25
    state = "inverted" if spread < 0 else "normal"
    return {"score": score, "note": f"10y–3m {spread:+.2f}% ({state})", "detail": f"10y {t:.2f}%"}


def _ind_credit_etf():
    p = _prices("HYG", 60)
    if len(p) < 50:
        return None
    sma50 = np.mean(p[-50:])
    pct = p[-1] / sma50 - 1.0
    return {"score": _clip(50 + pct * 900), "note": "High-yield credit " + ("firm" if pct > 0 else "soft"),
            "detail": f"{pct*100:+.1f}% vs 50-day (proxy)"}


def _ind_credit():
    """Real high-yield credit spread (ICE BofA HY OAS, FRED) — the most reliable regime
    signal. Tight = risk-on; the WIDENING is the early warning, so penalize a recent blowout."""
    s = _fred_series("BAMLH0A0HYM2")
    if len(s) < 25:
        return _ind_credit_etf()
    vals = [v for _, v in s]
    oas = vals[-1]
    chg20 = oas - vals[-21]
    level = 90 - (oas - 3.0) * 10          # 3%→90, 5%→70, 7%→50, 9%→30
    pen = 18 if chg20 > 0.5 else (8 if chg20 > 0.2 else 0)
    state = "tight" if oas < 3.5 else ("normal" if oas < 5 else "wide")
    note = f"HY spread {oas:.2f}% ({state})" + (", widening" if chg20 > 0.2 else "")
    return {"score": _clip(level - pen), "note": note, "detail": f"{chg20:+.2f}% in 20d"}


def _ind_liquidity():
    """Fed net liquidity = balance sheet − Treasury cash − reverse repo (Bravos/Howell's
    primary driver of risk assets). Rising = tailwind. WALCL/TGA in $mn, RRP in $bn."""
    walcl = _fred_series("WALCL")
    tga = _fred_series("WTREGEN")
    rrp = dict(_fred_series("RRPONTSYD"))
    if len(walcl) < 16 or not tga:
        return None
    wd, td = dict(walcl), dict(tga)
    dates = sorted(d for d, _ in walcl if d in td)
    if len(dates) < 16:
        return None
    net = [(d, wd[d] / 1000 - td[d] / 1000 - rrp.get(d, 0.0)) for d in dates]   # $bn
    cur, past = net[-1][1], net[-14][1]    # ~13 weeks (weekly series)
    pct = (cur - past) / abs(past) * 100 if past else 0
    score = _clip(55 + pct * 8)            # +3%/qtr → 79, −3% → 31
    return {"score": score, "note": "Fed net liquidity " + ("expanding" if pct >= 0 else "draining"),
            "detail": f"{pct:+.1f}% / 13wk · ${cur/1000:.2f}T"}


def _ind_rotation():
    offs = [r for r in (_ret(_prices(t, 80), 63) for t in OFFENSE) if r is not None]
    defs = [r for r in (_ret(_prices(t, 80), 63) for t in DEFENSE) if r is not None]
    if not offs or not defs:
        return None
    diff = np.mean(offs) - np.mean(defs)
    score = _clip(58 + diff * 300)
    lead = "offense leading" if diff > 0 else "defense leading"
    return {"score": score, "note": lead + " (3-mo)", "detail": f"{diff*100:+.1f}% spread"}


def _ind_ai_lead():
    smh = _prices("SMH", 80)
    spy = _prices("SPY", 80)
    rs = _ret(smh, 63)
    rb = _ret(spy, 63)
    if rs is None or rb is None:
        return None
    diff = rs - rb
    score = _clip(58 + diff * 300)
    lead = "leading" if diff > 0 else "lagging"
    return {"score": score, "note": f"Semis {lead} market", "detail": f"{diff*100:+.1f}% vs SPY (3-mo)"}


def _ind_cycle():
    """Business-cycle growth direction (from FRED, via macro_data) — a slow, leading read
    of whether the economy itself is accelerating or rolling over. Lazy import avoids a cycle."""
    try:
        from data.macro_data import _fred_dir3
    except Exception:
        return None
    g = (_fred_dir3("INDPRO") + _fred_dir3("RSAFS") + _fred_dir3("UMCSENT")
         - _fred_dir3("UNRATE") - _fred_dir3("ICSA"))
    state = "economy accelerating" if g > 0 else ("economy decelerating" if g < 0 else "economy flat")
    return {"score": _clip(50 + g * 8), "note": state, "detail": f"growth breadth {g:+d}"}


INDICATORS = {"trend": _ind_trend, "breadth": _ind_breadth, "credit": _ind_credit,
              "liquidity": _ind_liquidity, "cycle": _ind_cycle, "volatility": _ind_volatility,
              "curve": _ind_curve, "rotation": _ind_rotation, "ai_lead": _ind_ai_lead}

LABELS = [(68, "AGGRESSIVE", 90), (56, "CONSTRUCTIVE", 75), (45, "NEUTRAL", 55),
          (33, "DEFENSIVE", 35), (0, "RISK-OFF", 15)]


def _band(score):
    for thr, label, eq in LABELS:
        if score >= thr:
            return label, eq
    return "RISK-OFF", 15


def _bands(score):
    """Label, suggested equity %, and points to the next up / down band edge."""
    label, eq = _band(score)
    edges = sorted({t for t, _, _ in LABELS if t > 0})
    nxt = min((e for e in edges if e > score), default=None)
    prv = max((e for e in edges if e <= score), default=None)
    return label, eq, (round(nxt - score, 1) if nxt else None), (round(score - prv, 1) if prv else None)


def analyze():
    inds = {}
    for k, fn in INDICATORS.items():
        try:
            r = fn()
        except Exception as e:
            log.debug("indicator %s: %s", k, e)
            r = None
        if r:
            inds[k] = r
    if not inds:
        return {"ok": False, "note": "No market data — run a refresh first."}

    wsum = sum(WEIGHTS[k] for k in inds)
    score = round(sum(inds[k]["score"] * WEIGHTS[k] for k in inds) / wsum, 1)
    label, equity, to_up, to_dn = _bands(score)
    weak = sorted(inds.items(), key=lambda kv: kv[1]["score"])[:2]
    strong = sorted(inds.items(), key=lambda kv: -kv[1]["score"])[:1]

    return {
        "ok": True, "score": score, "label": label, "equity_pct": equity, "cash_pct": 100 - equity,
        "indicators": {k: {"score": round(v["score"], 1), "note": v["note"], "detail": v.get("detail", "")} for k, v in inds.items()},
        "weakest": [{"k": k, **{"score": round(v["score"], 1), "note": v["note"]}} for k, v in weak],
        "strongest": [{"k": k, **{"score": round(v["score"], 1), "note": v["note"]}} for k, v in strong],
        "to_upgrade": to_up, "to_downgrade": to_dn,
        "n_indicators": len(inds),
    }


def compute_and_store():
    r = analyze()
    if not r.get("ok"):
        return r
    today = datetime.now().strftime("%Y-%m-%d")
    raw = r["score"]
    # smooth over the trailing window (past raw scores only → no lookahead) and drive the
    # displayed label off the smoothed score; keep raw as "today's reading".
    with get_conn() as c:
        c.execute(_HIST_DDL)
        prev = [row[0] for row in c.execute(
            "SELECT raw_score FROM regime_history WHERE date<? AND raw_score IS NOT NULL "
            "ORDER BY date DESC LIMIT ?", (today, SMOOTH_WINDOW - 1)).fetchall()]
    smoothed = round((raw + sum(prev)) / (1 + len(prev)), 1)
    label, equity, to_up, to_dn = _bands(smoothed)
    r.update({"raw_score": raw, "score": smoothed, "label": label, "equity_pct": equity,
              "cash_pct": 100 - equity, "to_upgrade": to_up, "to_downgrade": to_dn,
              "smoothed_over": 1 + len(prev)})
    ind = r["indicators"]
    with get_conn() as c:
        c.execute(_HIST_DDL)
        try:  # migrate older tables that predate the cycle column
            c.execute("ALTER TABLE regime_history ADD COLUMN cycle REAL")
        except Exception:
            pass
        c.execute(
            "INSERT OR REPLACE INTO regime_history "
            "(date,raw_score,score,label,equity_pct,trend,breadth,volatility,curve,credit,rotation,ai_lead,liquidity,cycle) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (today, raw, smoothed, label, equity,
             *(ind.get(k, {}).get("score") for k in ["trend", "breadth", "volatility", "curve", "credit", "rotation", "ai_lead", "liquidity", "cycle"])),
        )
    return r


def get_history(n=180):
    try:
        with get_conn() as c:
            c.execute(_HIST_DDL)
            rows = c.execute("SELECT date,raw_score,score,label,equity_pct FROM regime_history ORDER BY date DESC LIMIT ?",
                             (n,)).fetchall()
        return [dict(r) for r in reversed(rows)]
    except Exception:
        return []


def regime_summary():
    """Full payload for the dashboard + skill: current read + duration + history."""
    r = compute_and_store()
    if not r.get("ok"):
        return r
    hist = get_history(180)
    dur = 1
    for h in reversed(hist[:-1]):
        if h["label"] == r["label"]:
            dur += 1
        else:
            break
    r["duration_days"] = dur
    r["history"] = hist
    prev = hist[-2]["label"] if len(hist) >= 2 else None
    r["flipped"] = bool(prev and prev != r["label"])
    r["prev_label"] = prev

    # the business-cycle phase (where we are) + a plain-English bottom line tying it to the
    # regime (what to do) — the whole point of merging macro and regime
    try:
        from data.macro_data import cycle_phase
        cyc = cycle_phase()
    except Exception:
        cyc = None
    r["cycle"] = cyc
    if cyc:
        r["bottom_line"] = (f"The economy is in {cyc['phase'].upper()} — {cyc['growth']} growth, "
                            f"{cyc['inflation']} inflation. The market regime is {r['label']} "
                            f"({r['score']}/100), so lean ~{r['equity_pct']}% long / {r['cash_pct']}% cash. "
                            f"{cyc['meaning']}")
    return r


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    r = regime_summary()
    if not r.get("ok"):
        print(r.get("note")); sys.exit(0)
    print(f"\n  MARKET REGIME: {r['label']}  ({r['score']}/100)  ·  lean ~{r['equity_pct']}% long / {r['cash_pct']}% cash")
    print(f"  in this regime ~{r['duration_days']} day(s)" + (f"  (flipped from {r['prev_label']})" if r['flipped'] else ""))
    if r["to_downgrade"] is not None:
        print(f"  {r['to_downgrade']} pts from a downgrade · {r['to_upgrade']} pts from an upgrade\n")
    for k, v in sorted(r["indicators"].items(), key=lambda kv: -kv[1]["score"]):
        bar = "#" * int(v["score"] / 5)
        print(f"  {k:11} {v['score']:5.1f}  {bar:20}  {v['note']}  ({v['detail']})")
