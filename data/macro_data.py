"""
data/macro_data.py — the macro & internals depth layer (free, keyless).

Two free data sources, no signup:
  • FRED economic series (fredgraph.csv) — the business cycle, inflation, policy, financial
    conditions, sentiment. Bravos's home turf, now in the terminal.
  • Market internals computed from our OWN 1,500-name price DB — breadth (% above 50/200-day),
    52-week new highs/lows, advance/decline. The stuff that tells you if a rally is healthy.

Powers the dashboard Macro tab. Snapshot is cached daily via regime_engine._fred_series.
"""
import logging
from datetime import datetime

import numpy as np

from regime_engine import _fred_series   # keyless FRED CSV fetch, cached daily
from database import get_conn

log = logging.getLogger(__name__)

# group, FRED id, label, kind, good_when (what's bullish for risk assets)
SERIES = [
    ("Growth & cycle", "INDPRO", "Industrial production", "idx", "up"),
    ("Growth & cycle", "RSAFS", "Retail sales", "bil", "up"),
    ("Growth & cycle", "HOUST", "Housing starts (k)", "int", "up"),
    ("Labor", "UNRATE", "Unemployment rate", "pct", "down"),
    ("Labor", "ICSA", "Jobless claims", "kint", "down"),
    ("Inflation", "CPIAUCSL", "CPI (YoY)", "yoy", "down"),
    ("Inflation", "PCEPILFE", "Core PCE (YoY)", "yoy", "down"),
    ("Rates & policy", "FEDFUNDS", "Fed funds rate", "pct", "neutral"),
    ("Rates & policy", "T10Y2Y", "Yield curve 10y–2y", "pp", "up"),
    ("Conditions", "NFCI", "Financial conditions", "nfci", "down"),
    ("Conditions", "DTWEXBGS", "US dollar (broad)", "idx", "down"),
    ("Sentiment", "UMCSENT", "Consumer sentiment", "idx", "up"),
]


# plain-English "so what" per series, by direction — for a non-expert reader
MEANINGS = {
    "INDPRO": {"up": "Factories busier — the economy is expanding", "down": "Factory output slipping — growth is cooling"},
    "RSAFS": {"up": "Shoppers spending more — demand is healthy", "down": "Retail spending easing — demand softening"},
    "HOUST": {"up": "More homebuilding — rate-sensitive growth picking up", "down": "Homebuilding slowing — higher rates biting"},
    "UNRATE": {"up": "Joblessness rising — labor market weakening (recession risk)", "down": "Joblessness falling — labor market strong", "flat": "Jobs steady — no recession signal yet"},
    "ICSA": {"down": "Few layoffs — labor market solid", "up": "Layoffs ticking up — an early crack in jobs"},
    "CPIAUCSL": {"up": "Inflation heating up — keeps the Fed tight (headwind for stocks)", "down": "Inflation cooling — opens the door to rate cuts (tailwind)"},
    "PCEPILFE": {"up": "The Fed's favorite inflation gauge is rising — rate-cut hopes fade", "down": "Core inflation easing — supportive for stocks"},
    "FEDFUNDS": {"up": "Fed hiking — tighter money", "down": "Fed cutting — easier money (tailwind)", "flat": "Fed on hold for now"},
    "T10Y2Y": {"up": "Yield curve steepening/positive — not flashing recession", "down": "Curve flattening toward inversion — slow recession warning"},
    "NFCI": {"down": "Financial conditions loosening — supportive for risk assets", "up": "Financial conditions tightening — a headwind"},
    "DTWEXBGS": {"up": "Strong dollar — headwind for multinationals & commodities", "down": "Weaker dollar — tailwind for big-cap earnings & commodities"},
    "UMCSENT": {"up": "Consumers feeling better — supports spending", "down": "Consumers gloomier — spending at risk"},
}


def _fred_dir3(sid, yoy=False):
    """Direction of a series over ~3 MONTHS (smooths noise). +1 up / -1 down / 0 flat.
    Frequency-aware: a MONTHLY series looks back 3 observations, but a WEEKLY one (e.g. ICSA
    jobless claims) looks back ~13 — otherwise "3 months" would really be only ~3 weeks."""
    s = _fred_series(sid)
    if len(s) < 16:
        return 0
    v = [x for _, x in s]
    if yoy:
        if not v[-13] or not v[-16]:
            return 0
        cur, past = v[-1] / v[-13] - 1, v[-4] / v[-16] - 1
    else:
        lag = 3
        try:
            from datetime import date as _d
            gap = (_d.fromisoformat(str(s[-1][0])[:10]) - _d.fromisoformat(str(s[-2][0])[:10])).days
            if gap <= 10:          # weekly cadence → ~13 weeks ≈ 3 months
                lag = 13
        except Exception:
            pass
        if len(v) <= lag:
            return 0
        cur, past = v[-1], v[-1 - lag]
    if past == 0:
        return 0
    return 1 if cur > past * 1.001 else (-1 if cur < past * 0.999 else 0)


def cycle_phase():
    """Where are we in the business cycle? Growth axis × inflation axis → one of 4 phases,
    in plain English. This is the 'what period are we in' read, derived from the FRED data."""
    growth = _fred_dir3("INDPRO") + _fred_dir3("RSAFS") + _fred_dir3("UMCSENT") - _fred_dir3("UNRATE") - _fred_dir3("ICSA")
    infl = _fred_dir3("CPIAUCSL", yoy=True) + _fred_dir3("PCEPILFE", yoy=True)
    g_up, i_up = growth > 0, infl > 0
    if g_up and not i_up:
        phase, mean, favors, read = ("Recovery / Goldilocks",
            "Growth is rising while inflation cools — the sweet spot for stocks. Early-cycle: lean in.",
            "Growth & cyclical names, smaller caps", "ok")
    elif g_up and i_up:
        phase, mean, favors, read = ("Late expansion / overheating",
            "Growth is still rising but inflation is heating up — the late innings. Stocks can keep running, but the Fed stays tight and risk quietly builds. Enjoy it, stay alert for the turn.",
            "Quality growth, real assets, energy/materials", "warn")
    elif (not g_up) and i_up:
        phase, mean, favors, read = ("Slowdown / stagflation risk",
            "Growth is slowing while inflation stays hot — the hardest backdrop for stocks. Time to get more defensive and raise cash.",
            "Cash, energy, defensives, real assets", "alert")
    else:
        phase, mean, favors, read = ("Contraction / disinflation",
            "Growth and inflation are both falling — recessionary, risk-off. But Fed easing usually follows, so this is where the next recovery is seeded. Defense now; watch for the turn.",
            "Cash, bonds, defensives; prep a buy list", "alert")
    return {"phase": phase, "meaning": mean, "favors": favors, "read": read,
            "growth": "accelerating" if g_up else "decelerating",
            "inflation": "rising" if i_up else "cooling",
            "growth_score": int(growth), "infl_score": int(infl)}


def _fmt(kind, v):
    if v is None:
        return "—"
    if kind == "pct" or kind == "pp" or kind == "yoy":
        return f"{v:+.2f}%" if kind == "pp" else f"{v:.1f}%"
    if kind == "nfci":
        return f"{v:+.2f}"
    if kind == "kint":
        return f"{v/1000:.0f}k"
    if kind == "int":
        return f"{v:,.0f}"
    if kind == "bil":
        return f"${v/1000:.0f}B"
    return f"{v:,.1f}"


def snapshot():
    """Grouped macro reading: each series with latest value, change, and a risk read."""
    out = {}
    for group, sid, label, kind, good in SERIES:
        s = _fred_series(sid)
        if len(s) < 14:
            continue
        vals = [v for _, v in s]
        if kind == "yoy":   # inflation: convert index → year-over-year %
            if len(vals) < 13 or not vals[-13]:
                continue
            cur = (vals[-1] / vals[-13] - 1) * 100
            prev = (vals[-2] / vals[-14] - 1) * 100 if len(vals) > 14 and vals[-14] else cur
        else:
            cur, prev = vals[-1], vals[-2]
        chg = cur - prev
        direction = "up" if chg > 1e-9 else ("down" if chg < -1e-9 else "flat")
        # risk read: is the move risk-supportive?
        if good == "neutral":
            read = "neutral"
        else:
            helps = (direction == "up" and good == "up") or (direction == "down" and good == "down")
            hurts = (direction == "up" and good == "down") or (direction == "down" and good == "up")
            read = "ok" if helps else ("alert" if hurts else "neutral")
        mn = MEANINGS.get(sid, {})
        meaning = mn.get(direction) or mn.get("flat") or mn.get("up") or ""
        out.setdefault(group, []).append({
            "label": label, "value": _fmt(kind, cur),
            "chg": ("+" if chg >= 0 else "") + _fmt(kind, chg).lstrip("+") if kind not in ("pp",) else f"{chg:+.2f}pp",
            "dir": direction, "read": read, "date": s[-1][0], "meaning": meaning,
        })
    return out


def internals():
    """Market breadth from our own price DB — is participation healthy?"""
    try:
        import pandas as pd
        with get_conn() as c:
            cut = c.execute("SELECT DISTINCT date FROM daily_prices ORDER BY date DESC LIMIT 1 OFFSET 252").fetchone()
            cutd = cut["date"] if cut else "0"
            rows = c.execute("SELECT ticker,date,close FROM daily_prices WHERE date>=? AND close>0", (cutd,)).fetchall()
        if not rows:
            return {}
        df = pd.DataFrame(rows, columns=["ticker", "date", "close"]).sort_values(["ticker", "date"])
        g = df.groupby("ticker")["close"]
        last = g.last()
        cnt = g.count()
        # proper trailing means (sorted per ticker); 50d and 200d are genuinely different windows
        sma50 = g.apply(lambda s: s.tail(50).mean())
        sma200 = g.apply(lambda s: s.tail(200).mean())
        hi = g.apply(lambda s: s.tail(252).max())
        lo = g.apply(lambda s: s.tail(252).min())
        v50 = cnt[cnt >= 50].index            # enough history for a 50-day read
        v200 = cnt[cnt >= 150].index          # enough for a (near) 200-day read
        a50 = (last[v50] > sma50[v50]).mean() * 100
        a200 = (last[v200] > sma200[v200]).mean() * 100
        valid = v200
        newhi = int((last[v200] >= hi[v200] * 0.999).sum())
        newlo = int((last[v200] <= lo[v200] * 1.001).sum())
        # advance/decline on the latest day
        dates = sorted(df["date"].unique())
        if len(dates) >= 2:
            piv = df[df["date"].isin(dates[-2:])].pivot_table(index="ticker", columns="date", values="close")
            piv = piv.dropna()
            chg = piv[dates[-1]] - piv[dates[-2]]
            adv, dec = int((chg > 0).sum()), int((chg < 0).sum())
        else:
            adv = dec = 0
        # Cap-weight vs equal-weight (SPY vs RSP, ~1mo): who is carrying the tape?
        # SPY falling while RSP holds = a megacap/AI story, not a market story; RSP lagging
        # a rising SPY = narrow leadership. None until RSP has DB history (never faked).
        cap_vs_eq = spy_1mo = rsp_1mo = None
        try:
            piv2 = df[df["ticker"].isin(["SPY", "RSP"])].pivot_table(
                index="date", columns="ticker", values="close").dropna().tail(21)
            if len(piv2) >= 15 and {"SPY", "RSP"} <= set(piv2.columns):
                # plain floats — np.float64 would reach json.dumps(default=str) as a STRING
                spy_1mo = round(float(piv2["SPY"].iloc[-1] / piv2["SPY"].iloc[0] - 1) * 100, 1)
                rsp_1mo = round(float(piv2["RSP"].iloc[-1] / piv2["RSP"].iloc[0] - 1) * 100, 1)
                cap_vs_eq = round(spy_1mo - rsp_1mo, 1)
        except Exception as e:
            log.debug("cap_vs_eq: %s", e)
        # --- Market-price reads (valuation / vol / rates / credit / haven / leadership) ---
        # Each is real-or-None (house rule: missing = n/a, never a plausible default).
        def _last_chg(tk, lag=63):
            """Latest close + % change over ~`lag` trading days, from the loaded window."""
            s = df[df["ticker"] == tk].sort_values("date")["close"].tolist()
            if not s:
                return None, None
            base = s[-1 - lag] if len(s) > lag else None
            return round(float(s[-1]), 1), (round(float(s[-1] / base - 1) * 100, 1) if base else None)

        # Median trailing P/E across the universe — the "typical stock", robust to megacap skew
        market_pe = None
        try:
            with get_conn() as c2:
                pes = [r[0] for r in c2.execute(
                    "SELECT pe_ratio FROM fundamentals WHERE pe_ratio IS NOT NULL "
                    "AND pe_ratio>0 AND pe_ratio<150").fetchall()]
            if len(pes) >= 100:
                pes.sort()
                market_pe = round(float(pes[len(pes) // 2]), 1)
        except Exception as e:
            log.debug("market_pe: %s", e)

        vix, _ = _last_chg("^VIX")
        tnx_s = df[df["ticker"] == "^TNX"].sort_values("date")["close"].tolist()
        tnx_raw = float(tnx_s[-1]) if tnx_s else None
        tnx10y = round(tnx_raw / (10 if tnx_raw and tnx_raw > 20 else 1), 2) if tnx_raw else None
        gold, gold_3mo = _last_chg("GLD")
        smh, smh_3mo = _last_chg("SMH")
        hy_spread = None
        try:
            hy = _fred_series("BAMLH0A0HYM2")
            from datetime import date as _dd
            if hy and (_dd.today() - _dd.fromisoformat(str(hy[-1][0])[:10])).days <= 10:
                hy_spread = round(float(hy[-1][1]), 2)
        except Exception as e:
            log.debug("hy_spread: %s", e)

        return {"n": int(len(valid)), "above50": round(a50), "above200": round(a200),
                "new_highs": newhi, "new_lows": newlo, "adv": adv, "dec": dec,
                "ad_ratio": round(adv / dec, 2) if dec else None,
                "spy_1mo": spy_1mo, "rsp_1mo": rsp_1mo, "cap_vs_eq": cap_vs_eq,
                "market_pe": market_pe, "vix": vix, "tnx10y": tnx10y, "hy_spread": hy_spread,
                "gold": gold, "gold_3mo": gold_3mo, "smh": smh, "smh_3mo": smh_3mo}
    except Exception as e:
        log.debug("internals: %s", e)
        return {}


def oil_shock():
    """Oil-shock recession-risk read (WTI via FRED `DCOILWTICO`, keyless daily).
    History: an oil SURGE (>35% above its trailing-12mo average) has preceded most US
    recessions with a ~6-month lag; a subsequent SHARP DROP is often demand destruction in
    an already-slowing economy. BUT the discriminator is the labor market / activity: in the
    recessionary cases activity was ALREADY rolling over first. We can't use ISM PMI (licensed,
    not on FRED), so we use the Chicago Fed's own recession construction — CFNAI 3-month
    average (`CFNAI`), where MA3 <= -0.7 flags a recession onset. So: oil shock + activity
    contracting = the classic recessionary combo; oil shock while activity holds = the benign
    2022-style case (oil drop is a tailwind, not a warning). Context read, NOT a regime vote.
    Missing/stale data → {} (n/a, never a plausible default)."""
    try:
        from datetime import date as _d
        oil = _fred_series("DCOILWTICO")
        oil = [(x, v) for x, v in oil if v]
        if len(oil) < 260:
            return {}
        if (_d.today() - _d.fromisoformat(str(oil[-1][0])[:10])).days > 20:
            return {}   # stale oil feed
        cur = oil[-1][1]
        avg12 = sum(v for _, v in oil[-252:]) / 252
        above_avg = (cur / avg12 - 1) * 100
        chg_3mo = (cur / oil[-64][1] - 1) * 100 if oil[-64][1] else 0.0
        # did a shock (>35% above the trailing-12mo avg) fire in the last ~6 months?
        shock_peak = 0.0
        for i in range(max(252, len(oil) - 126), len(oil)):
            a = (oil[i][1] / (sum(v for _, v in oil[i - 252:i]) / 252) - 1) * 100
            shock_peak = max(shock_peak, a)
        shock_fired = shock_peak >= 35
        # discriminator: CFNAI 3-month average (activity above/below trend)
        cf = _fred_series("CFNAI")
        cfnai_ma3 = None
        if len(cf) >= 3 and (_d.today() - _d.fromisoformat(str(cf[-1][0])[:10])).days <= 90:
            cfnai_ma3 = round(sum(v for _, v in cf[-3:]) / 3, 2)
        contracting = cfnai_ma3 is not None and cfnai_ma3 <= -0.7

        if shock_fired and contracting:
            status, read = "recession warning", "alert"
            meaning = ("An oil shock fired earlier this year AND broad activity (Chicago Fed CFNAI) "
                       "is already contracting — this is the combination that preceded past recessions. "
                       "Treat the oil decline as a warning, not a tailwind; lean defensive.")
        elif shock_fired and cfnai_ma3 is not None:
            status, read = "shock fired, activity holding", "warn"
            meaning = ("An oil shock fired earlier this year, but broad activity (Chicago Fed CFNAI) is "
                       "still at/above trend — not rolling over. This looks like the benign 2022-style "
                       "case: oil falling back without a recession, historically a tailwind for stocks.")
        elif shock_fired:
            status, read = "shock fired, activity read n/a", "warn"
            meaning = ("An oil shock fired earlier this year; the activity discriminator (CFNAI) is "
                       "stale, so recession-vs-benign can't be judged yet. Watch the labor data.")
        else:
            status, read = "no shock", "ok"
            meaning = ("No recent oil shock (oil hasn't run >35% above its 12-month average). "
                       "The historical oil-shock recession precursor is not currently flashing.")
        return {"wti": round(float(cur), 1), "above_avg": round(float(above_avg), 1),
                "chg_3mo": round(float(chg_3mo), 1), "shock_peak": round(float(shock_peak), 1),
                "shock_fired": bool(shock_fired), "cfnai_ma3": cfnai_ma3,
                "date": str(oil[-1][0])[:10], "status": status, "read": read, "meaning": meaning}
    except Exception as e:
        log.debug("oil_shock: %s", e)
        return {}


def semis_cycle():
    """AI-builder cycle gauge: the computers & electronics inventory-to-shipment ratio
    (Census M3 via FRED, keyless: A34STI inventories / A34SVS shipments, monthly).
    A falling ratio YoY = shortage (demand outstripping supply — the fuel under the semis
    melt-up since 2023); historically, flips from shortage to OVERSUPPLY preceded prolonged
    semiconductor declines. Context read only, NOT a regime vote. Data missing or stale
    (>120d — M3 publishes ~5wks after month-end) → {} — n/a, never a plausible default."""
    try:
        inv = dict(_fred_series("A34STI"))
        shp = dict(_fred_series("A34SVS"))
        dates = sorted(set(inv) & set(shp))
        if len(dates) < 16:
            return {}
        from datetime import date as _d
        if (_d.today() - _d.fromisoformat(str(dates[-1])[:10])).days > 120:
            return {}   # stale feed — say nothing rather than something wrong
        ratio = [inv[d] / shp[d] for d in dates if shp[d]]
        if len(ratio) < 16:
            return {}
        yoy = (ratio[-1] / ratio[-13] - 1) * 100          # YoY change in the ratio
        yoy_3mo_ago = (ratio[-4] / ratio[-16] - 1) * 100  # for flip detection
        if yoy <= -2:
            status, read = "shortage", "ok"
            meaning = ("Chip/equipment demand is outstripping supply — inventories are lean and "
                       "shrinking vs shipments. This shortage is the fuel under the semis/AI-builder "
                       "trade; the melt-up has cover while it lasts.")
        elif yoy >= 2:
            status, read = "oversupply", "alert"
            meaning = ("Inventories are now building FASTER than shipments — the chip shortage is "
                       "over. Historically this flip preceded prolonged semiconductor declines. "
                       "Treat semis/AI-builder positions as on notice: re-check every thesis.")
        else:
            status, read = "normalizing", "warn"
            meaning = ("The chip shortage is easing — inventories and shipments are converging. "
                       "Not oversupply yet, but the direction matters: a sustained flip positive "
                       "is the historical sell signal for the semis cycle.")
        flipped = yoy_3mo_ago <= 0 < yoy
        return {"ratio": round(float(ratio[-1]), 2), "yoy": round(float(yoy), 1),
                "date": str(dates[-1])[:10], "status": status, "read": read,
                "meaning": meaning, "flipped": bool(flipped)}
    except Exception as e:
        log.debug("semis_cycle: %s", e)
        return {}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    snap = snapshot()
    print("\n  MACRO SNAPSHOT (FRED, free):")
    for grp, items in snap.items():
        print(f"  {grp}:")
        for it in items:
            mark = {"ok": "[+]", "alert": "[-]", "neutral": "[ ]"}[it["read"]]
            print(f"    {mark} {it['label']:26} {it['value']:>9}  ({it['chg']} vs prior, {it['date']})")
    iz = internals()
    if iz:
        print(f"\n  MARKET INTERNALS ({iz['n']} names):")
        print(f"    above 50-day: {iz['above50']}%  ·  above 200-day: {iz['above200']}%")
        print(f"    52wk new highs: {iz['new_highs']}  ·  new lows: {iz['new_lows']}")
        print(f"    advancers {iz['adv']} / decliners {iz['dec']}  (A/D {iz['ad_ratio']})")
