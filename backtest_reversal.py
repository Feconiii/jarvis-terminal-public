"""Do BEATEN-DOWN names pay? — long-horizon reversal, drawdown depth, and sector mean-reversion.

Why (the owner, 2026-07-29): *"i do feel like we lowkey missing out on beaten down mispriced stocks
ngl, in semis themselves or rebound value stock, even if not semi."* Correct observation about the
book — every name in `jarvis-hc-2026-07-29` is above its 50dma, which is momentum by construction.
The question is whether the missing side actually pays, and that is measurable.

WHAT WE ALREADY KNEW, AND WHY IT DOES NOT SETTLE THIS: `backtest_revamp.py` graded SHORT-TERM
(21-day) reversal and found it significantly WRONG-signed (Q5-Q1 -1.47%/mo, t=-2.10) — names that
just fell kept falling. But 1-month reversal and deep value are different effects with different
literatures. De Bondt & Thaler (1985) documented LONG-horizon reversal at 3-5 years; the momentum
literature puts continuation at 3-12 months. Those coexist: continuation short, reversion long. So
testing 21-day reversal says nothing about a 12-month loser, and dismissing his point on that basis
would be wrong.

WHAT IS TESTED HERE (all reconstructable from stored prices, no lookahead):
  rev_12m         12-month return, INVERTED — the classic long-horizon loser
  off_52w_high    how far below the 52-week high (deeper = higher score) — "on sale"
  drawdown_depth  worst peak-to-trough over 1yr (deeper = higher score)
  fallen_basing   beaten down 20%+ from its 52w high BUT back above its own 20dma — the
                  "wait until the knife stops falling" version. This is the one a human actually
                  wants: not catching the fall, buying the base.
  fallen_quality  beaten down AND high gross-margin/cash-conversion (value trap defence — the
                  documented failure mode of buying cheap is buying cheap AND broken)

PLUS the question he actually asked about semis: a SECTOR MEAN-REVERSION test — does buying the
worst-performing sub-industry of the last 3 / 6 / 12 months beat the universe over the next month?
That is the "buy semis now because they got crushed" thesis, stated as something falsifiable.

Same discipline as the other harnesses: SPY trading calendar, a real bar required on both endpoints,
252 sessions of history, monthly rebalance, 24 periods. Same caveats: survivorship residual
FLATTERS (dead names are excluded, which hurts THIS test's honesty most — beaten-down names are the
ones that go to zero, so a positive result here should be read with real suspicion), no costs, and
24 months is one regime.

    python backtest_reversal.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right

from backtest_all_factors import quality_at
from backtest_factor_quintiles import DB
from backtest_lowvol import TRADING_DAYS, idx, maxdd, quintile_stats, sc

TOP_N = 20


def ret_over(closes, i, n):
    if i < n:
        return None
    a, b = closes[i - n], closes[i]
    return (b / a - 1) if (a and b and a > 0) else None


def off_high(closes, i, n=TRADING_DAYS):
    if i < 60:
        return None
    w = [c for c in closes[max(0, i - n + 1): i + 1] if c]
    hi = max(w) if w else None
    return ((hi - closes[i]) / hi) if (hi and hi > 0 and closes[i]) else None


def above_ma(closes, i, n=20):
    if i < n:
        return None
    w = [c for c in closes[i - n + 1: i + 1] if c]
    if len(w) < n // 2 or not closes[i]:
        return None
    return closes[i] / statistics.mean(w) - 1


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    subind = {r["ticker"]: (r["sub_industry"] or "?") for r in
              conn.execute("SELECT ticker, sub_industry FROM universe")}

    series = {}
    cur, ds, cs = None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > 60:
                series[cur] = (ds, cs)
            cur, ds, cs = r["ticker"], [], []
        ds.append(r["date"])
        cs.append(r["close"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs)

    fh = {}
    for r in conn.execute("SELECT * FROM fundamental_history ORDER BY ticker, fiscal_end"):
        fh.setdefault(r["ticker"], []).append(dict(r))

    spy_ds, spy_cs = series["SPY"]
    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]
    print(f"Universe {len(series):,} tickers · {len(rebal)-1} monthly holding periods "
          f"{rebal[0]} -> {rebal[-1]}\n")

    FACTORS = ["rev_12m", "off_52w_high", "drawdown_depth", "fallen_basing", "fallen_quality"]
    acc = {k: {"q": {i: [] for i in range(5)}, "spread": [], "uni": [], "rows": []}
           for k in FACTORS}
    books = {k: [] for k in ["fallen_basing top20", "deepest-fallen 20", "12m-loser 20", "universe"]}
    # sector mean reversion
    sect = {h: {"worst": [], "best": [], "uni": []} for h in (63, 126, 252)}

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        spy_ret = spy_cs[b] / spy_cs[a] - 1
        rows = []
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            fwd = cc[j] / cc[i] - 1
            r12 = ret_over(cc, i, TRADING_DAYS)
            oh = off_high(cc, i)
            dd1 = maxdd(cc, i, TRADING_DAYS)
            ma20 = above_ma(cc, i, 20)
            q = quality_at(fh.get(tk, []), d0)
            rows.append({"tk": tk, "fwd": fwd, "r12": r12, "oh": oh, "dd": dd1,
                         "ma20": ma20, "q": q, "si": subind.get(tk, "?"),
                         "r3": ret_over(cc, i, 63), "r6": ret_over(cc, i, 126)})
        if len(rows) < 200:
            continue

        for r in rows:
            r["s_rev_12m"] = sc(r["r12"], -0.60, 0.80, True)          # inverted: loser scores high
            r["s_off_52w_high"] = sc(r["oh"], 0.0, 0.60, False)        # deeper = higher
            r["s_drawdown_depth"] = sc(r["dd"], 0.10, 0.60, False)
            # fallen_basing: only names >=20% off the high qualify at all; among them, rank by how
            # decisively price has reclaimed its 20dma (the base, not the fall).
            r["s_fallen_basing"] = (sc(r["ma20"], -0.05, 0.10, False)
                                    if (r["oh"] is not None and r["oh"] >= 0.20
                                        and r["ma20"] is not None) else None)
            # fallen_quality: >=20% off the high AND ranked by quality (value-trap defence)
            r["s_fallen_quality"] = (r["q"] if (r["oh"] is not None and r["oh"] >= 0.20
                                               and r["q"] is not None) else None)

        for k in FACTORS:
            lst = [(r["s_" + k], r["fwd"]) for r in rows if r.get("s_" + k) is not None]
            if len(lst) < 150:
                continue
            lst.sort(key=lambda x: x[0])
            nq = len(lst) // 5
            qs = []
            for qi in range(5):
                lo, hi = qi * nq, ((qi + 1) * nq if qi < 4 else len(lst))
                m = statistics.mean([x for _, x in lst[lo:hi]])
                acc[k]["q"][qi].append(m)
                qs.append(m)
            acc[k]["uni"].append(statistics.mean([x for _, x in lst]))
            acc[k]["spread"].append(qs[4] - qs[0])
            acc[k]["rows"].append({"q5": qs[4], "q1": qs[0], "spread": qs[4] - qs[0], "spy": spy_ret})

        def top(pool, key):
            p = [r for r in pool if r.get(key) is not None]
            return sorted(p, key=lambda r: -r[key])[:TOP_N]

        for label, key in (("fallen_basing top20", "s_fallen_basing"),
                           ("deepest-fallen 20", "s_off_52w_high"),
                           ("12m-loser 20", "s_rev_12m")):
            p = top(rows, key)
            if p:
                books[label].append(statistics.mean([r["fwd"] for r in p]))
        books["universe"].append(statistics.mean([r["fwd"] for r in rows]))

        # ---- SECTOR MEAN REVERSION: buy the worst sub-industry of the trailing window ----
        for h, key in ((63, "r3"), (126, "r6"), (252, "r12")):
            by = {}
            for r in rows:
                if r[key] is not None and r["si"] != "?":
                    by.setdefault(r["si"], []).append(r)
            groups = {s: v for s, v in by.items() if len(v) >= 4}     # need a real cohort
            if len(groups) < 10:
                continue
            ranked = sorted(groups.items(), key=lambda kv: statistics.mean([x[key] for x in kv[1]]))
            worst, best = ranked[0][1], ranked[-1][1]
            sect[h]["worst"].append(statistics.mean([x["fwd"] for x in worst]))
            sect[h]["best"].append(statistics.mean([x["fwd"] for x in best]))
            sect[h]["uni"].append(statistics.mean([x["fwd"] for x in rows]))

    print("=" * 104)
    print("BEATEN-DOWN QUINTILES — Q5 = the MOST beaten down / most 'on sale'. %/mo, equal-weight")
    print("=" * 104)
    print(f"{'':<17}{'Q1':>8}{'Q2':>8}{'Q3':>8}{'Q4':>8}{'Q5':>8}{'uni':>8}{'Q5-Q1':>9}{'t':>6}"
          f"{'Q5 DD':>8}{'Q5 Shp':>8}")
    for k in FACTORS:
        A = acc[k]
        if not A["spread"]:
            print(f"{k:<17}  — insufficient data")
            continue
        sp = A["spread"]
        t = statistics.mean(sp) / ((statistics.pstdev(sp) or 1e-9) / len(sp) ** 0.5)
        _, _, _, dd5, _, shp5 = quintile_stats(A["q"][4])
        print(f"{k:<17}" + "".join(f"{statistics.mean(A['q'][q])*100:7.2f}%" for q in range(5))
              + f"{statistics.mean(A['uni'])*100:7.2f}%{statistics.mean(sp)*100:+8.2f}%{t:6.2f}"
                f"{dd5*100:7.1f}%{shp5:8.2f}")

    print("\n" + "=" * 104)
    print(f"THE {TOP_N}-NAME BOOK — buying the beaten down at his concentration")
    print("=" * 104)
    print(f"{'rule':<24}{'%/mo':>8}{'ann':>8}{'cum':>9}{'sd/mo':>8}{'worst':>8}{'maxDD':>8}{'Sharpe':>8}")
    for k, v in books.items():
        if not v:
            continue
        mean, sd, wst, dd, cum, shp = quintile_stats(v)
        print(f"{k:<24}{mean*100:7.2f}%{((1+mean)**12-1)*100:7.1f}%{cum*100:8.1f}%"
              f"{sd*100:7.1f}%{wst*100:7.1f}%{dd*100:7.1f}%{shp:8.2f}")

    print("\n" + "=" * 104)
    print("SECTOR MEAN REVERSION — 'buy the sub-industry that just got crushed' (the semis question)")
    print("=" * 104)
    print(f"{'lookback':<12}{'n':>4}{'worst sector next mo':>22}{'best sector next mo':>21}"
          f"{'universe':>10}{'worst-uni':>11}{'t':>6}")
    for h in (63, 126, 252):
        S = sect[h]
        if not S["worst"]:
            continue
        d = [w - u for w, u in zip(S["worst"], S["uni"])]
        t = statistics.mean(d) / ((statistics.pstdev(d) or 1e-9) / len(d) ** 0.5)
        print(f"{str(h)+'d':<12}{len(S['worst']):>4}{statistics.mean(S['worst'])*100:21.2f}%"
              f"{statistics.mean(S['best'])*100:20.2f}%{statistics.mean(S['uni'])*100:9.2f}%"
              f"{statistics.mean(d)*100:+10.2f}%{t:6.2f}")
    print("  'worst-uni' positive => buying the crushed sector beat the average stock next month.")
    print("  Negative => the crushed sector kept losing, i.e. sector momentum, not reversion.")

    print("\nCAVEATS — read these harder here than anywhere else. Survivorship residual FLATTERS every")
    print("row, and it flatters THIS test most: beaten-down names are precisely the ones that delist")
    print("or go to zero, and dead names are excluded at the horizon rather than assigned their loss.")
    print("So a positive beaten-down result is suspect by construction; a NEGATIVE one is the more")
    print("trustworthy read. No costs. 24 months is one regime, and long-horizon reversal is a 3-5")
    print("YEAR effect (De Bondt/Thaler) that 24 months structurally cannot confirm or refute.")


if __name__ == "__main__":
    main()
