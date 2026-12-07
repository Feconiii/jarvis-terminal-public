"""THE 1000-IDEA SEARCH — and the null that tells you how many of them are real.

The owner, 2026-09-08: "go test 1000 ideas on how to score and identify a stock as a future
outperformer."

Doing that literally is easy and almost always produces a lie. With 1,000 independent tests at
the usual t>2 bar, **about 50 will look significant on pure noise.** Every one of them will have
a story. This is the single most common way a backtest kills an account, and it is exactly the
mechanism McLean & Pontiff measured: published anomalies decay 26% out-of-sample and 58% after
publication, roughly half of it data mining.

So this harness does three things, and the third is the one that matters:

  1  GENERATE a large, systematic grid of candidate signals from price, volume, and the
     fundamental panel -- families x lookbacks x transforms, not hand-picked hunches.
  2  EVALUATE each one identically: quintile spread and rank IC on forward returns, t-stats
     computed ACROSS MONTHS so earnings-season clustering cannot inflate N.
  3  CALIBRATE THE BAR WITH A NULL. The whole search is re-run against SHUFFLED forward
     returns, where by construction nothing predicts anything. Whatever the best t-stat is in
     that world is the score a lucky-nonsense signal earns here. **A real finding has to beat
     its own noise twin, not beat 2.0.**

Harvey, Liu & Zhu (2016) argue a newly proposed factor needs t > 3.0 given how many have been
tried; the empirical null below is the same idea measured on OUR search rather than assumed.

    python research_search.py build      # build + cache the feature panel (slow, once)
    python research_search.py eval       # evaluate every signal + the null
    python research_search.py            # both
"""
from __future__ import annotations

import math
import pickle
import random
import statistics
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
CACHE = ROOT / "cache" / "search_panel.pkl"
START = "2024-07-01"
MINLEN = 252
N_NULL = 5            # independent shuffles; each re-runs the ENTIRE grid


# ------------------------------------------------------------------ feature grid
def feature_spec():
    """(name, kind, params) for every candidate. Kept declarative so the grid is auditable."""
    spec = []
    # 1 momentum / reversal: return over L, skipping the most recent S days
    for L in (5, 10, 21, 42, 63, 84, 126, 168, 189, 252):
        for S in (0, 5, 10, 21, 42):
            if S < L:
                spec.append((f"ret_L{L}_S{S}", "ret", (L, S)))
    # 2 distance from a moving average
    for L in (5, 10, 20, 50, 100, 150, 200):
        spec.append((f"px_over_ma{L}", "ma", (L,)))
    # 3 moving-average crossovers
    for a, b in ((5, 20), (5, 50), (10, 21), (10, 50), (20, 50), (20, 100),
                 (21, 200), (50, 100), (50, 150), (50, 200), (100, 200), (150, 200)):
        spec.append((f"ma{a}_over_ma{b}", "macross", (a, b)))
    # 4 realised volatility, and short-vs-long vol (a regime, not a level)
    for L in (5, 10, 21, 42, 63, 126, 252):
        spec.append((f"vol{L}", "vol", (L,)))
    for a, b in ((5, 63), (10, 63), (10, 126), (21, 63), (21, 126), (21, 252),
                 (42, 252), (63, 252)):
        spec.append((f"volratio{a}_{b}", "volratio", (a, b)))
    # 5 where the price sits inside its own recent range
    for L in (21, 63, 126, 252):
        spec.append((f"dd_from_high{L}", "dd", (L,)))
        spec.append((f"prox_high{L}", "proxhigh", (L,)))
        spec.append((f"prox_low{L}", "proxlow", (L,)))
    # 6 volume: level, trend, and Amihud illiquidity
    for L in (10, 21, 63, 126):
        spec.append((f"dollarvol{L}", "dvol", (L,)))
        spec.append((f"illiq{L}", "illiq", (L,)))
    for a, b in ((5, 63), (10, 63), (21, 126), (5, 21), (21, 252)):
        spec.append((f"volume_trend{a}_{b}", "vtrend", (a, b)))
    # 7 shape of the return distribution (MAX effect, crash risk, hit rate)
    for L in (21, 63, 126, 252):
        spec.append((f"skew{L}", "skew", (L,)))
        spec.append((f"kurt{L}", "kurt", (L,)))
        spec.append((f"maxret{L}", "maxret", (L,)))
        spec.append((f"minret{L}", "minret", (L,)))
        spec.append((f"pct_up{L}", "pctup", (L,)))
        spec.append((f"own_sharpe{L}", "ownsharpe", (L,)))
    # 8 trend quality: R-squared and slope of a log-price regression
    for L in (21, 63, 126, 252):
        spec.append((f"trend_r2_{L}", "r2", (L,)))
        spec.append((f"trend_slope{L}", "slope", (L,)))
    # 9 acceleration: recent return minus the prior equal-length window
    for L in (10, 21, 42, 63, 126):
        spec.append((f"accel{L}", "accel", (L,)))
    # 10 market-relative: beta, residual vol, residual momentum
    for L in (63, 126, 252):
        spec.append((f"beta{L}", "beta", (L,)))
        spec.append((f"idiovol{L}", "idiovol", (L,)))
        spec.append((f"residmom{L}", "residmom", (L,)))
    # 11 hand-built interactions (Gu/Kelly/Xiu: ML's gains come from interactions)
    for L in (21, 63, 126, 252):
        spec.append((f"mom{L}_x_vtrend", "mom_x_vol", (L,)))
        spec.append((f"mom{L}_div_vol", "mom_div_vol", (L,)))
        spec.append((f"mom{L}_x_r2", "mom_x_r2", (L,)))
    return spec


SPEC = feature_spec()
NAMES = [s[0] for s in SPEC]


def compute(closes, vols, i, spyr, rets):
    """All features for one name at one date, using ONLY data at or before index i."""
    out = np.full(len(SPEC), np.nan, dtype=np.float64)
    c_i = closes[i]
    if not c_i or c_i <= 0:
        return out

    def r(L, S=0):
        a, b = i - S, i - L
        if b < 0 or a < 0:
            return np.nan
        x, y = closes[a], closes[b]
        return (x / y - 1) if (y and y > 0) else np.nan

    for k, (nm, kind, p) in enumerate(SPEC):
        try:
            if kind == "ret":
                out[k] = r(p[0], p[1])
            elif kind == "ma":
                L = p[0]
                w = closes[max(0, i - L + 1):i + 1]
                m = w.mean() if len(w) == L else np.nan
                out[k] = (c_i / m - 1) if m and m > 0 else np.nan
            elif kind == "macross":
                a, b = p
                wa = closes[max(0, i - a + 1):i + 1]
                wb = closes[max(0, i - b + 1):i + 1]
                if len(wa) == a and len(wb) == b and wb.mean() > 0:
                    out[k] = wa.mean() / wb.mean() - 1
            elif kind == "vol":
                w = rets[max(0, i - p[0]):i]
                out[k] = w.std() * math.sqrt(252) if len(w) >= p[0] // 2 else np.nan
            elif kind == "volratio":
                a, b = p
                wa, wb = rets[max(0, i - a):i], rets[max(0, i - b):i]
                if len(wa) >= a // 2 and len(wb) >= b // 2 and wb.std() > 0:
                    out[k] = wa.std() / wb.std()
            elif kind in ("dd", "proxhigh"):
                L = p[0]
                w = closes[max(0, i - L + 1):i + 1]
                hi = w.max() if len(w) else np.nan
                if hi and hi > 0:
                    out[k] = (c_i / hi - 1) if kind == "dd" else c_i / hi
            elif kind == "proxlow":
                w = closes[max(0, i - p[0] + 1):i + 1]
                lo = w.min() if len(w) else np.nan
                if lo and lo > 0:
                    out[k] = c_i / lo
            elif kind == "dvol":
                L = p[0]
                w = closes[max(0, i - L + 1):i + 1] * vols[max(0, i - L + 1):i + 1]
                out[k] = math.log(max(w.mean(), 1e-9)) if len(w) == L else np.nan
            elif kind == "illiq":
                L = p[0]
                rr = np.abs(rets[max(0, i - L):i])
                dv = (closes[max(0, i - L):i] * vols[max(0, i - L):i])
                m = min(len(rr), len(dv))
                if m >= L // 2:
                    ok = dv[:m] > 0
                    if ok.sum() > 5:
                        out[k] = np.mean(rr[:m][ok] / dv[:m][ok]) * 1e9
            elif kind == "vtrend":
                a, b = p
                wa, wb = vols[max(0, i - a + 1):i + 1], vols[max(0, i - b + 1):i + 1]
                if len(wa) == a and len(wb) == b and wb.mean() > 0:
                    out[k] = wa.mean() / wb.mean()
            elif kind in ("skew", "kurt", "maxret", "minret", "pctup", "ownsharpe"):
                w = rets[max(0, i - p[0]):i]
                if len(w) >= p[0] // 2 and w.std() > 0:
                    if kind == "skew":
                        out[k] = float(((w - w.mean()) ** 3).mean() / w.std() ** 3)
                    elif kind == "kurt":
                        out[k] = float(((w - w.mean()) ** 4).mean() / w.std() ** 4)
                    elif kind == "maxret":
                        out[k] = float(w.max())
                    elif kind == "minret":
                        out[k] = float(w.min())
                    elif kind == "pctup":
                        out[k] = float((w > 0).mean())
                    else:
                        out[k] = float(w.mean() / w.std() * math.sqrt(252))
            elif kind in ("r2", "slope"):
                L = p[0]
                w = closes[max(0, i - L + 1):i + 1]
                if len(w) == L and w.min() > 0:
                    y = np.log(w)
                    x = np.arange(L, dtype=np.float64)
                    xm, ym = x.mean(), y.mean()
                    sxx = ((x - xm) ** 2).sum()
                    sxy = ((x - xm) * (y - ym)).sum()
                    if sxx > 0:
                        b1 = sxy / sxx
                        if kind == "slope":
                            out[k] = b1 * 252
                        else:
                            pred = ym + b1 * (x - xm)
                            ss_t = ((y - ym) ** 2).sum()
                            out[k] = 1 - ((y - pred) ** 2).sum() / ss_t if ss_t > 0 else np.nan
            elif kind == "accel":
                L = p[0]
                a, b = r(L), r(2 * L, L)
                out[k] = (a - b) if (a == a and b == b) else np.nan
            elif kind in ("beta", "idiovol", "residmom"):
                L = p[0]
                w = rets[max(0, i - L):i]
                s = spyr[max(0, i - L):i]
                m = min(len(w), len(s))
                if m >= L // 2 and s[:m].std() > 0:
                    ww, ss = w[:m], s[:m]
                    bta = np.cov(ww, ss)[0][1] / ss.var()
                    if kind == "beta":
                        out[k] = bta
                    else:
                        res = ww - bta * ss
                        out[k] = (res.std() * math.sqrt(252) if kind == "idiovol"
                                  else float(res[:-21].sum()) if m > 21 else np.nan)
            elif kind in ("mom_x_vol", "mom_div_vol", "mom_x_r2"):
                L = p[0]
                mom = r(L, 21)
                if mom != mom:
                    continue
                if kind == "mom_x_vol":
                    wa, wb = vols[max(0, i - 20):i + 1], vols[max(0, i - 62):i + 1]
                    if len(wb) == 63 and wb.mean() > 0:
                        out[k] = mom * (wa.mean() / wb.mean())
                elif kind == "mom_div_vol":
                    w = rets[max(0, i - L):i]
                    if len(w) >= L // 2 and w.std() > 0:
                        out[k] = mom / (w.std() * math.sqrt(252))
                else:
                    w = closes[max(0, i - L + 1):i + 1]
                    if len(w) == L and w.min() > 0:
                        y = np.log(w)
                        x = np.arange(L, dtype=np.float64)
                        xm, ym = x.mean(), y.mean()
                        sxx = ((x - xm) ** 2).sum()
                        if sxx > 0:
                            b1 = ((x - xm) * (y - ym)).sum() / sxx
                            pred = ym + b1 * (x - xm)
                            sst = ((y - ym) ** 2).sum()
                            if sst > 0:
                                out[k] = mom * (1 - ((y - pred) ** 2).sum() / sst)
        except Exception:
            pass
    return out


# ------------------------------------------------------------------ panel build
def build():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: (r["sector"] or "Unknown")
               for r in conn.execute("SELECT ticker,sector FROM universe")}
    series = {}
    cur, ds, cs, vs = None, [], [], []
    for r in conn.execute("SELECT ticker,date,close,volume FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > MINLEN:
                series[cur] = (ds, np.array(cs, dtype=np.float64),
                               np.array(vs, dtype=np.float64))
            cur, ds, cs, vs = r["ticker"], [], [], []
        ds.append(r["date"])
        cs.append(r["close"] or np.nan)
        vs.append(r["volume"] or 0.0)
    if cur and len(ds) > MINLEN:
        series[cur] = (ds, np.array(cs, dtype=np.float64), np.array(vs, dtype=np.float64))
    print(f"{len(series)} tickers with >{MINLEN} bars")

    spy_ds, spy_cs, _ = series["SPY"]
    spy_ret_by_date = {}
    for k in range(1, len(spy_ds)):
        a, b = spy_cs[k - 1], spy_cs[k]
        if a and b and a > 0:
            spy_ret_by_date[spy_ds[k]] = b / a - 1

    months, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            months.append(d)
    months = [d for d in months if d >= START]
    print(f"{len(months)} rebalance dates {months[0]} -> {months[-1]}")

    panel = []
    for n, d0 in enumerate(months[:-1]):
        d1 = months[n + 1]
        d3 = months[min(n + 3, len(months) - 1)]
        tks, feats, f1, f3, secs = [], [], [], [], []
        for tk, (dd, cc, vv) in series.items():
            try:
                i = dd.index(d0)
            except ValueError:
                continue
            if i < MINLEN or not (cc[i] > 0):
                continue
            try:
                j = dd.index(d1)
            except ValueError:
                continue
            if not (cc[j] > 0):
                continue
            k3 = dd.index(d3) if d3 in dd else None
            rets = np.diff(cc[:i + 1]) / np.clip(cc[:i], 1e-9, None)
            spyr = np.array([spy_ret_by_date.get(x, 0.0) for x in dd[1:i + 1]])
            tks.append(tk)
            secs.append(sectors.get(tk, "Unknown"))
            feats.append(compute(cc, vv, i, spyr, rets))
            f1.append(cc[j] / cc[i] - 1)
            f3.append(cc[k3] / cc[i] - 1 if (k3 is not None and cc[k3] > 0) else np.nan)
        if len(tks) < 200:
            continue
        panel.append({"d0": d0, "d1": d1, "tk": tks, "sector": secs,
                      "X": np.array(feats, dtype=np.float32),
                      "fwd1": np.array(f1, dtype=np.float64),
                      "fwd3": np.array(f3, dtype=np.float64)})
        print(f"  {d0}  {len(tks):5d} names")
    CACHE.parent.mkdir(exist_ok=True)
    with open(CACHE, "wb") as fh:
        pickle.dump({"names": NAMES, "panel": panel}, fh)
    print(f"\ncached -> {CACHE}  ({CACHE.stat().st_size/1e6:.1f} MB)")
    return panel


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("build", "all"):
        build()
    if cmd in ("eval", "all"):
        import research_search_eval  # noqa: F401
        research_search_eval.main()
