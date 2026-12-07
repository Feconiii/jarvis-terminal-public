"""REVAMP CANDIDATES — every documented factor that stored prices+volume can grade TODAY.

Why (the owner, 2026-07-29): "we really need to revamp the scoring system... if the selected stocks are
actually mid, we can always replace it with some real indicators." Right instinct, and the honest
constraint is that a factor is only worth swapping IN if it can be graded, otherwise the swap is
just a different unproven guess. daily_prices has close AND volume (99.6% coverage), which turns out
to cover five well-documented effects the engine does not use at all:

  resid_mom    momentum stripped of market beta, scaled by residual vol.
               Blitz/Huij/Martens (2011): residual momentum earned ~2x the Sharpe of total momentum
               because total momentum's returns are contaminated by time-varying factor exposure.
               The engine's momentum factor is TOTAL momentum — this is the upgraded version.
  st_reversal  -1x the last 21 days' return. One of the most replicated effects in finance and
               DIRECTLY OPPOSED to the engine's 3M/acceleration sub-factors, so if it works the
               current momentum factor is fighting itself at the short end.
  illiq        Amihud (2002) illiquidity: mean(|daily return| / daily dollar volume). The
               illiquidity premium is one of the few effects McLean/Pontiff found does NOT decay
               post-publication, because institutions structurally cannot harvest it. He can.
  dollar_vol   log average dollar volume — a size/liquidity proxy (inverted: small = premium).
  vol_trend    volume expanding vs its own 6mo base — the "confirmation" a chartist looks for.

Also tested: WEIGHT SWEEPS at 20-name concentration, because that is his actual book and quintile
spreads over 325-name buckets do not translate to it.

Everything scored so HIGHER = the end theory says should win, so Q5 is always the claimed-good end.
Same no-lookahead rules as the other backtests (SPY calendar, real bar required both ends, 252
sessions of history, monthly rebalance). Same caveats (survivorship residual FLATTERS, no costs,
24 months is one regime).

    python backtest_revamp.py
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from bisect import bisect_right

from backtest_factor_quintiles import DB, etf_for, momentum_at
from backtest_lowvol import TRADING_DAYS, ann_vol, idx, quintile_stats, rets_at, sc

TOP_N = 20


def resid_mom(closes, i, dates, spy_ret, n=TRADING_DAYS, skip=21):
    """Residual momentum: cumulative market-adjusted return over [i-n, i-skip], divided by the
    residual standard deviation. Beta estimated on the SAME window (no future data)."""
    if i < n:
        return None
    ys, xs, dd = [], [], []
    for k in range(i - n + 1, i + 1):
        a, b = closes[k - 1], closes[k]
        sr = spy_ret.get(dates[k])
        if not a or not b or a <= 0 or sr is None:
            continue
        ys.append(b / a - 1)
        xs.append(sr)
        dd.append(k)
    if len(ys) < 150:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    beta = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    res = [y - beta * x for x, y in zip(xs, ys)]
    sd = statistics.pstdev(res)
    if sd <= 0:
        return None
    # sum residuals over the window EXCLUDING the last `skip` sessions (the 12-1 convention)
    keep = [r for r, k in zip(res, dd) if k <= i - skip]
    if len(keep) < 100:
        return None
    return sum(keep) / (sd * len(keep) ** 0.5)      # t-like standardisation


def st_reversal(closes, i, n=21):
    if i < n:
        return None
    a, b = closes[i - n], closes[i]
    if not a or not b or a <= 0:
        return None
    return -(b / a - 1)


def liquidity(closes, vols, i, n=21, base=126):
    """(Amihud illiquidity, log mean dollar volume, volume trend) over the last n sessions."""
    if i < max(n, base):
        return None, None, None
    dv, imp = [], []
    for k in range(i - n + 1, i + 1):
        a, b, v = closes[k - 1], closes[k], vols[k]
        if not a or not b or a <= 0 or not v or v <= 0:
            continue
        d = b * v
        dv.append(d)
        imp.append(abs(b / a - 1) / (d / 1e6))       # |ret| per $M traded
    if len(dv) < n // 2:
        return None, None, None
    mdv = statistics.mean(dv)
    illiq = statistics.mean(imp)
    bv = [v for v in vols[i - base + 1: i + 1] if v and v > 0]
    trend = (statistics.mean(dv[-n:]) / statistics.mean(
        [c * v for c, v in zip(closes[i - base + 1: i + 1], vols[i - base + 1: i + 1])
         if c and v and v > 0])) if len(bv) > base // 2 else None
    return illiq, math.log10(max(mdv, 1.0)), trend


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}

    series: dict[str, tuple[list, list, list]] = {}
    cur, ds, cs, vs = None, [], [], []
    for r in conn.execute("SELECT ticker,date,close,volume FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > 60:
                series[cur] = (ds, cs, vs)
            cur, ds, cs, vs = r["ticker"], [], [], []
        ds.append(r["date"])
        cs.append(r["close"])
        vs.append(r["volume"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs, vs)

    spy_ds, spy_cs, _ = series["SPY"]
    spy_ret = {}
    for k in range(1, len(spy_ds)):
        a, b = spy_cs[k - 1], spy_cs[k]
        if a and b and a > 0:
            spy_ret[spy_ds[k]] = b / a - 1

    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]
    print(f"Universe {len(series):,} tickers · {len(rebal)-1} monthly holding periods "
          f"{rebal[0]} -> {rebal[-1]}\n")

    FACTORS = ["momentum", "resid_mom", "st_reversal", "illiq", "dollar_vol", "vol_trend", "lowvol"]
    BOOKS = ["mom top20", "resid_mom top20", "mom+resid top20", "mom, illiq-tilt top20",
             "mom, no-reversal top20", "universe"]
    acc = {k: {"q": {i: [] for i in range(5)}, "spread": [], "uni": [], "rows": []} for k in FACTORS}
    books = {k: [] for k in BOOKS}
    raw = {k: [] for k in FACTORS}

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        spy_m = spy_cs[b] / spy_cs[a] - 1
        rows = []
        for tk, (dd, cc, vv) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            etf = etf_for(sectors.get(tk, ""))
            es = series.get(etf)
            r = {
                "tk": tk, "fwd": cc[j] / cc[i] - 1,
                "momentum": momentum_at(cc, i, es[1] if es else None,
                                        idx(es[0], d0) if es else None),
                "resid_mom": resid_mom(cc, i, dd, spy_ret),
                "st_reversal": st_reversal(cc, i),
                "lowvol": ann_vol(rets_at(cc, i, TRADING_DAYS)),
            }
            il, dv, vt = liquidity(cc, vv, i)
            r["illiq"], r["dollar_vol"], r["vol_trend"] = il, dv, vt
            rows.append(r)
        if len(rows) < 200:
            continue

        for k in FACTORS:
            for r in rows:
                if r.get(k) is not None:
                    raw[k].append(r[k])

        # scores: HIGHER = theory's good end
        for r in rows:
            r["s_momentum"] = r["momentum"]
            r["s_resid_mom"] = sc(r["resid_mom"], -2.5, 2.5, False)
            r["s_st_reversal"] = sc(r["st_reversal"], -0.20, 0.20, False)
            r["s_illiq"] = sc(r["illiq"], 0.0, 0.05, False)      # illiquid = premium
            r["s_dollar_vol"] = sc(r["dollar_vol"], 5.5, 9.5, True)   # small = premium
            r["s_vol_trend"] = sc(r["vol_trend"], 0.6, 1.8, False)
            r["s_lowvol"] = sc(r["lowvol"], 0.15, 0.75, True)

        for k in FACTORS:
            lst = [(r["s_" + k], r["fwd"]) for r in rows if r.get("s_" + k) is not None]
            if len(lst) < 200:
                continue
            lst.sort(key=lambda x: x[0])
            nq = len(lst) // 5
            qs = []
            for q in range(5):
                lo, hi = q * nq, ((q + 1) * nq if q < 4 else len(lst))
                m = statistics.mean([x for _, x in lst[lo:hi]])
                acc[k]["q"][q].append(m)
                qs.append(m)
            acc[k]["uni"].append(statistics.mean([x for _, x in lst]))
            acc[k]["spread"].append(qs[4] - qs[0])
            acc[k]["rows"].append({"q5": qs[4], "q1": qs[0], "spread": qs[4] - qs[0], "spy": spy_m})

        # ---- 20-name books ----
        def top(pool, keyf):
            p = [r for r in pool if keyf(r) is not None]
            return sorted(p, key=keyf, reverse=True)[:TOP_N]

        il_med = statistics.median([r["s_illiq"] for r in rows if r["s_illiq"] is not None])
        rev_med = statistics.median([r["s_st_reversal"] for r in rows
                                     if r["s_st_reversal"] is not None])
        sets = {
            "mom top20": top(rows, lambda r: r["s_momentum"]),
            "resid_mom top20": top(rows, lambda r: r["s_resid_mom"]),
            "mom+resid top20": top([r for r in rows if r["s_resid_mom"] is not None],
                                   lambda r: 0.5 * r["s_momentum"] + 0.5 * r["s_resid_mom"]),
            "mom, illiq-tilt top20": top([r for r in rows if (r["s_illiq"] or 0) >= il_med],
                                         lambda r: r["s_momentum"]),
            # drop names that just ran hard in the last month (short-term-reversal risk)
            "mom, no-reversal top20": top([r for r in rows if (r["s_st_reversal"] is not None
                                                              and r["s_st_reversal"] >= rev_med)],
                                          lambda r: r["s_momentum"]),
            "universe": rows,
        }
        for k, p in sets.items():
            if p:
                books[k].append(statistics.mean([r["fwd"] for r in p]))

    print("RAW SPREAD CHECK (bounds sane?)")
    print(f"{'factor':<13}{'p10':>11}{'median':>11}{'p90':>11}{'n':>9}")
    for k in FACTORS:
        v = sorted(raw[k])
        if not v:
            continue
        print(f"{k:<13}{v[len(v)//10]:11.4f}{v[len(v)//2]:11.4f}{v[len(v)*9//10]:11.4f}{len(v):9,}")

    print("\n" + "=" * 104)
    print("QUINTILES — Q5 = the end theory says should WIN. %/mo, equal-weight, monthly rebalance")
    print("=" * 104)
    print(f"{'':<13}{'Q1':>8}{'Q2':>8}{'Q3':>8}{'Q4':>8}{'Q5':>8}{'uni':>8}"
          f"{'Q5-Q1':>9}{'t':>6}{'Q5 DD':>8}{'Q5 Shp':>8}{'monot':>7}")
    for k in FACTORS:
        A = acc[k]
        if not A["spread"]:
            print(f"{k:<13}  — insufficient data")
            continue
        sp = A["spread"]
        t = statistics.mean(sp) / ((statistics.pstdev(sp) or 1e-9) / len(sp) ** 0.5)
        qm = [statistics.mean(A["q"][q]) for q in range(5)]
        mono = sum(1 for x in range(4) if qm[x + 1] > qm[x])
        _, _, _, dd5, _, shp5 = quintile_stats(A["q"][4])
        print(f"{k:<13}" + "".join(f"{x*100:7.2f}%" for x in qm)
              + f"{statistics.mean(A['uni'])*100:7.2f}%{statistics.mean(sp)*100:+8.2f}%"
                f"{t:6.2f}{dd5*100:7.1f}%{shp5:8.2f}{mono:5}/4")

    print("\n" + "=" * 104)
    print(f"THE {TOP_N}-NAME BOOK — what these actually do at his concentration")
    print("=" * 104)
    print(f"{'rule':<26}{'%/mo':>8}{'ann':>8}{'cum':>9}{'sd/mo':>8}{'worst':>8}{'maxDD':>8}{'Sharpe':>8}")
    for k in BOOKS:
        if not books[k]:
            continue
        mean, sd, wst, dd, cum, shp = quintile_stats(books[k])
        print(f"{k:<26}{mean*100:7.2f}%{((1+mean)**12-1)*100:7.1f}%{cum*100:8.1f}%"
              f"{sd*100:7.1f}%{wst*100:7.1f}%{dd*100:7.1f}%{shp:8.2f}")

    print("\n  'monot' = how many of the 4 quintile steps go the right way. 4/4 monotonic is much")
    print("  stronger evidence than a big Q5-Q1 alone, because a single lucky bucket can't fake it.")
    print("\nCAVEATS: survivorship residual FLATTERS; delisted names excluded at the horizon; no costs")
    print("or slippage (illiq/small-cap tilts would be hurt MOST by real costs — read that row with")
    print("suspicion); 24 months is one regime (semis/AI bull, two drawdowns), not a cycle.")


if __name__ == "__main__":
    main()
