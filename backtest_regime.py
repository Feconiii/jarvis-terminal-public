"""
backtest_regime.py — does the regime engine actually dodge the big crashes?

Reconstructs the regime score monthly from ~1999→today using the SAME scoring logic as
regime_engine, on deep free history (yfinance for SPY/VIX/sectors, FRED for the real HY
credit spread, yield curve, and Fed net liquidity). At each month-end it uses ONLY data up
to that date (no lookahead), then applies that month's suggested equity exposure to the
NEXT month's S&P return — and compares the regime-scaled equity curve to buy-and-hold.

Honest limits: Fed net liquidity only exists from ~2008, and true 1,500-stock breadth can't
be reconstructed that far, so older crashes run on fewer indicators (weights renormalized).
Thresholds were reasoned (some hindsight), and it's monthly granularity. Directional, not gospel.

Run:  python backtest_regime.py
"""
import sys
import logging
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
log = logging.getLogger(__name__)

OFFENSE = ["XLK", "XLY", "XLF", "XLI"]
DEFENSE = ["XLU", "XLP", "XLV"]
SECTORS = OFFENSE + DEFENSE
WEIGHTS = {"trend": 0.22, "credit": 0.18, "breadth": 0.18, "liquidity": 0.14,
           "rotation": 0.10, "volatility": 0.05, "curve": 0.05}
LABELS = [(68, "AGGRESSIVE", 90), (56, "CONSTRUCTIVE", 75), (45, "NEUTRAL", 55),
          (33, "DEFENSIVE", 35), (0, "RISK-OFF", 15)]
CRASHES = [
    ("Dot-com bust", "2000-03-01", "2002-10-01"),
    ("GFC", "2007-10-01", "2009-03-01"),
    ("2011 EU debt / US downgrade", "2011-05-01", "2011-10-01"),
    ("2018 Q4", "2018-09-01", "2018-12-31"),
    ("COVID crash", "2020-02-01", "2020-03-31"),
    ("2022 bear", "2022-01-01", "2022-10-01"),
]


def _clip(x, lo=5, hi=95):
    return float(np.clip(x, lo, hi))


def _fred(sid):
    import requests
    # library default User-Agent: nothing personal goes to FRED (see regime_engine._fred_series)
    r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}", timeout=30)
    rows = []
    for line in r.text.strip().splitlines()[1:]:
        p = line.split(",")
        if len(p) == 2 and p[1] not in (".", ""):
            try:
                rows.append((pd.Timestamp(p[0]), float(p[1])))
            except Exception:
                pass
    return pd.Series(dict(rows)).sort_index()


def _band(score):
    for thr, label, eq in LABELS:
        if score >= thr:
            return label, eq
    return "RISK-OFF", 15


def load():
    import yfinance as yf
    px = yf.download(["SPY", "QQQ", "^VIX"] + SECTORS, start="1998-06-01", auto_adjust=True, progress=False)["Close"]
    px = px.ffill()
    fred = {"oas": _fred("BAMLH0A0HYM2"), "dgs10": _fred("DGS10"), "dgs3mo": _fred("DGS3MO"),
            "walcl": _fred("WALCL"), "rrp": _fred("RRPONTSYD"), "tga": _fred("WTREGEN")}
    # Fed net liquidity ($bn), forward-filled to daily
    nl = (fred["walcl"] / 1000).reindex(px.index, method="ffill") \
        - (fred["tga"] / 1000).reindex(px.index, method="ffill") \
        - fred["rrp"].reindex(px.index, method="ffill").fillna(0)
    return px, fred, nl


def regime_path(px, fred, nl):
    spy = px["SPY"]
    sma50, sma200 = spy.rolling(50).mean(), spy.rolling(200).mean()
    vix = px["^VIX"]
    oas = fred["oas"].reindex(px.index, method="ffill")
    curve = (fred["dgs10"] - fred["dgs3mo"]).reindex(px.index, method="ffill")
    # sector relative-strength (63d) and breadth proxy (% of sectors above 200d)
    rets63 = {s: px[s].pct_change(63) for s in SECTORS}
    sec_above = pd.concat([(px[s] > px[s].rolling(200).mean()) for s in SECTORS], axis=1)
    breadth_pct = sec_above.mean(axis=1) * 100

    # last actual TRADING day of each month (avoids calendar month-ends on weekends)
    per = px.index.to_period("M")
    monthly = px.index[~per.duplicated(keep="last")]
    out = []
    for d in monthly:
        if pd.isna(sma200.loc[d]):
            continue
        ind = {}
        last, s50, s200 = spy.loc[d], sma50.loc[d], sma200.loc[d]
        ind["trend"] = _clip(50 + (20 if last > s200 else -25) + (15 if last > s50 else -12) + (10 if s50 > s200 else -10))
        v = vix.loc[d]
        if not np.isnan(v):
            ind["volatility"] = _clip(min(70, 80 - max(0, v - 13) * 2.4))
        o = oas.loc[d]
        if not np.isnan(o):
            idx = oas.index.get_loc(d)
            chg20 = o - oas.iloc[max(0, idx - 21)]
            pen = 18 if chg20 > 0.5 else (8 if chg20 > 0.2 else 0)
            ind["credit"] = _clip(90 - (o - 3.0) * 10 - pen)
        c = curve.loc[d]
        if not np.isnan(c):
            ind["curve"] = _clip(60 + c * 35)
        offs = [rets63[s].loc[d] for s in OFFENSE if not np.isnan(rets63[s].loc[d])]
        defs = [rets63[s].loc[d] for s in DEFENSE if not np.isnan(rets63[s].loc[d])]
        if offs and defs:
            ind["rotation"] = _clip(58 + (np.mean(offs) - np.mean(defs)) * 300)
        if not np.isnan(breadth_pct.loc[d]):
            ind["breadth"] = _clip(breadth_pct.loc[d], 5, 98)
        n = nl.loc[d] if d in nl.index else np.nan
        if not np.isnan(n):
            idx = nl.index.get_loc(d)
            if idx > 65:
                past = nl.iloc[idx - 65]
                if past and not np.isnan(past):
                    ind["liquidity"] = _clip(55 + (n - past) / abs(past) * 100 * 8)
        if not ind:
            continue
        wsum = sum(WEIGHTS[k] for k in ind)
        score = sum(ind[k] * WEIGHTS[k] for k in ind) / wsum
        label, eq = _band(score)
        out.append({"date": d, "score": round(score, 1), "label": label, "equity": eq})
    return pd.DataFrame(out).set_index("date")


def _stats(curve, start=10000):
    yrs = (curve.index[-1] - curve.index[0]).days / 365.25
    return {"final": start * curve.iloc[-1],
            "cagr": (curve.iloc[-1] ** (1 / yrs) - 1) * 100,
            "maxdd": ((curve / curve.cummax()) - 1).min() * 100,
            "total": (curve.iloc[-1] - 1) * 100}


def make_curves(px, reg, fred, asset="SPY"):
    """Returns a builder: given an equity-% series, the monthly equity curve for `asset`.
    Cash earns the real 3-mo T-bill (fair to a market-timing strategy). No lookahead —
    this month's return uses LAST month's signal."""
    mret = px[asset].reindex(reg.index).pct_change().fillna(0)
    rf = (fred["dgs3mo"].reindex(reg.index, method="ffill").fillna(0) / 100.0) / 12.0

    def build(equity_series):
        e = (equity_series / 100.0).shift(1).clip(0, 1).fillna(0)
        r = e * mret + (1 - e) * rf
        return (1 + r).cumprod()
    return build, mret


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print("Loading deep history (yfinance + FRED)…")
    px, fred, nl = load()
    reg = regime_path(px, fred, nl)
    print(f"Regime reconstructed: {reg.index[0].date()} → {reg.index[-1].date()}  ({len(reg)} months)\n")

    spx = px["SPY"]
    print("=== REGIME GOING INTO EACH CRASH ===")
    for name, a, b in CRASHES:
        a, b = pd.Timestamp(a), pd.Timestamp(b)
        pre = reg[(reg.index >= a - pd.Timedelta(days=120)) & (reg.index <= b)]
        if pre.empty:
            print(f"\n{name}: no data"); continue
        p0 = spx.asof(a); p1 = spx[(spx.index >= a) & (spx.index <= b)].min()
        dd = (p1 / p0 - 1) * 100 if p0 else float("nan")
        # min equity exposure the model recommended over the window = how defensive it got
        mineq = pre["equity"].min()
        # was it already defensive (<=55) at or before the start?
        at_start = reg.asof(a)
        print(f"\n{name}  (S&P ~{dd:.0f}% peak-to-trough)")
        print(f"  at onset {a.date()}: {at_start['label']} ({at_start['score']}) → {at_start['equity']}% equity")
        for _, row in pre.iterrows():
            bar = "#" * int(row["score"] / 5)
            print(f"    {row.name.date()}  {row['score']:5.1f} {row['label']:12} {row['equity']:3d}%  {bar}")
        print(f"  most defensive in window: {mineq}% equity")

    # === REGIME-TIMED vs BUY & HOLD, per asset ===
    # The regime is the broad-market gauge (computed above); we apply it to TIMING the asset.
    smoothed = reg["score"].rolling(2).mean().fillna(reg["score"])   # live engine uses ~2mo smoothing
    eq_smooth = smoothed.apply(lambda s: _band(s)[1])                # graded 90/75/55/35/15%
    eq_binary = smoothed.apply(lambda s: 100 if s >= 50 else 0)      # fully in vs fully cash
    eq_hold = pd.Series(100, index=reg.index)

    def report_asset(asset):
        build, _ = make_curves(px, reg, fred, asset)
        strategies = {f"Buy & hold {asset} (100%)": eq_hold,
                      "Regime-timed (graded)": eq_smooth,
                      "Regime in/out (100/0)": eq_binary}
        print(f"\n=== {asset}: REGIME-TIMED vs BUY & HOLD  ($10k · {reg.index[0].date()}→{reg.index[-1].date()} · T-bill cash · no lookahead) ===")
        print(f"  {'Strategy':24}{'Final $':>12}{'Total':>9}{'CAGR':>8}{'Max DD':>9}{'% in mkt':>10}")
        curves = {}
        for name, eq in strategies.items():
            c = build(eq); curves[name] = c; s = _stats(c)
            inmkt = (eq.shift(1).fillna(0) / 100.0).mean() * 100
            print(f"  {name:24}{('$'+format(int(s['final']),',')):>12}{s['total']:>8.0f}%{s['cagr']:>7.1f}%{s['maxdd']:>8.1f}%{inmkt:>9.0f}%")
        bh, timed = list(curves.values())[0], curves["Regime-timed (graded)"]
        print(f"  Drawdown through each crash (buy&hold → regime-timed):")
        for nm, a, b in CRASHES:
            a, b = pd.Timestamp(a), pd.Timestamp(b)
            wd = lambda cur: ((cur[(cur.index >= a - pd.Timedelta(days=60)) & (cur.index <= b + pd.Timedelta(days=120))]).pipe(lambda w: ((w / w.cummax()) - 1).min() * 100))
            print(f"    {nm:30} {wd(bh):6.0f}%  →  {wd(timed):6.0f}%")

    report_asset("SPY")
    report_asset("QQQ")


if __name__ == "__main__":
    main()
