"""Two diagnostics that decide whether the low-vol result above can be believed and used.

backtest_lowvol.py found the OPPOSITE of the low-vol anomaly in this sample: the most volatile
quintile returned +3.65%/mo vs +0.94% for the smoothest, t=-2.25. Before acting on that, two things
have to be checked, because either one would change the decision:

DIAGNOSTIC 1 — SURVIVORSHIP LEAK BY VOLATILITY.
  The quintile test excludes any name that has no price bar at the horizon end (delisted, acquired,
  blown up). If those exclusions concentrate in the HIGH-vol bucket — which is exactly what theory
  predicts, since volatile companies are the ones that die — then Q1's +3.65% is the return of
  high-vol names THAT SURVIVED, which is not an investable number. This counts the dropouts per
  bucket instead of assuming.

DIAGNOSTIC 2 — THE 20-NAME TEST (what he actually holds).
  Quintiles of ~325 names each are not his portfolio; he runs 10-15 concentrated positions. A factor
  can have a real quintile spread and still be useless at N=20, and a factor with no spread can
  still be a useful FILTER on someone else's picks. So: build the actual 20-name book each month
  under several rules and compare return AND drawdown. This is the test whose answer he can act on.

    python backtest_lowvol_diag.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right

from backtest_factor_quintiles import DB, etf_for, momentum_at
from backtest_lowvol import TRADING_DAYS, ann_vol, idx, quintile_stats, rets_at

TOP_N = 20


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}

    series: dict[str, tuple[list, list]] = {}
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

    spy_ds, spy_cs = series["SPY"]
    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]

    # ---------------- DIAGNOSTIC 1: who disappears, and were they volatile? ----------------
    drop_by_q = {q: 0 for q in range(5)}
    live_by_q = {q: 0 for q in range(5)}
    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        pool = []   # (vol, survived) for every name scoreable at d0
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            v = ann_vol(rets_at(cc, i, TRADING_DAYS))
            if v is None:
                continue
            j = idx(dd, d1)
            survived = bool(j is not None and j > i and cc[j] and dd[j] == d1)
            pool.append((v, survived))
        if len(pool) < 200:
            continue
        pool.sort(key=lambda x: -x[0])   # Q1 = MOST volatile, matching the quintile table's Q1
        nq = len(pool) // 5
        for q in range(5):
            lo, hi = q * nq, ((q + 1) * nq if q < 4 else len(pool))
            for _, sv in pool[lo:hi]:
                if sv:
                    live_by_q[q] += 1
                else:
                    drop_by_q[q] += 1

    print("=" * 92)
    print("DIAGNOSTIC 1 — SURVIVORSHIP LEAK BY VOLATILITY  (Q1 = most volatile)")
    print("=" * 92)
    print(f"{'bucket':<22}{'scoreable':>11}{'no bar at horizon':>20}{'dropout rate':>15}")
    for q in range(5):
        tot = live_by_q[q] + drop_by_q[q]
        lbl = f"Q{q+1}" + (" (most volatile)" if q == 0 else (" (smoothest)" if q == 4 else ""))
        print(f"{lbl:<22}{tot:11,}{drop_by_q[q]:20,}{(drop_by_q[q]/tot*100 if tot else 0):14.2f}%")
    tot_d = sum(drop_by_q.values())
    tot_a = tot_d + sum(live_by_q.values())
    print(f"\n  overall dropout {tot_d:,}/{tot_a:,} = {tot_d/tot_a*100:.2f}% of name-months.")
    print("  If the high-vol bucket's dropout rate is materially higher, its return is overstated —")
    print("  the names that died are missing from it, and they died BECAUSE they were volatile.")

    # ---------------- DIAGNOSTIC 2: the 20-name book he actually runs ----------------
    # Each month, pick 20 names under each rule, equal-weight, hold one month.
    RULES = ["mom top20", "mom top20, vol<median", "mom top20, vol<p33",
             "mom top20, vol>p67", "lowest-vol 20", "highest-vol 20", "universe"]
    books = {k: [] for k in RULES}
    names_kept = {k: [] for k in RULES}

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        rows = []
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            v = ann_vol(rets_at(cc, i, TRADING_DAYS))
            etf = etf_for(sectors.get(tk, ""))
            es = series.get(etf)
            m = momentum_at(cc, i, es[1] if es else None, idx(es[0], d0) if es else None)
            if v is None or m is None:
                continue
            rows.append({"tk": tk, "mom": m, "vol": v, "fwd": cc[j] / cc[i] - 1})
        if len(rows) < 200:
            continue
        vols = sorted(r["vol"] for r in rows)
        med = vols[len(vols) // 2]
        p33, p67 = vols[len(vols) // 3], vols[len(vols) * 2 // 3]

        def pick(pool, key, rev=True):
            p = sorted(pool, key=lambda r: r[key], reverse=rev)[:TOP_N]
            return p

        sets = {
            "mom top20": pick(rows, "mom"),
            "mom top20, vol<median": pick([r for r in rows if r["vol"] < med], "mom"),
            "mom top20, vol<p33": pick([r for r in rows if r["vol"] < p33], "mom"),
            "mom top20, vol>p67": pick([r for r in rows if r["vol"] > p67], "mom"),
            "lowest-vol 20": pick(rows, "vol", rev=False),
            "highest-vol 20": pick(rows, "vol"),
            "universe": rows,
        }
        for k, p in sets.items():
            if not p:
                continue
            books[k].append(statistics.mean([r["fwd"] for r in p]))
            names_kept[k].append(len(p))

    print("\n" + "=" * 100)
    print(f"DIAGNOSTIC 2 — THE {TOP_N}-NAME BOOK (his actual concentration), equal-weight, monthly rebalance")
    print("=" * 100)
    print(f"{'rule':<24}{'%/mo':>8}{'ann':>8}{'cum':>9}{'sd/mo':>8}{'worst':>8}{'maxDD':>8}{'Sharpe':>8}{'n':>5}")
    for k in RULES:
        if not books[k]:
            continue
        mean, sd, wst, dd, cum, shp = quintile_stats(books[k])
        print(f"{k:<24}{mean*100:7.2f}%{((1+mean)**12-1)*100:7.1f}%{cum*100:8.1f}%"
              f"{sd*100:7.1f}%{wst*100:7.1f}%{dd*100:7.1f}%{shp:8.2f}{len(books[k]):5}")

    print("\n  'vol<median' / 'vol<p33' = momentum's top 20 AFTER removing the most volatile names —")
    print("  i.e. volatility used as a FILTER on the proven factor, not as a competing score.")
    print("  Compare Sharpe and maxDD, not just %/mo: a smaller drawdown at similar return is worth")
    print("  more on a leveraged book than extra return, because drawdown is what forces a sale.")


if __name__ == "__main__":
    main()
