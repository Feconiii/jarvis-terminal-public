"""Stress-test the WIDE momentum scaling before believing it — and answer the direct question:
what did the engine think of MU / NBIS / CRWV / SNDK a YEAR ago, and would it have found them?

Why (the owner, 2026-08-12): backtest_trend_scaling.py found WIDE beats CURRENT by +1.97%/mo at
t=+2.14 on a top-20 book. That is the first proposed change here to clear t=2.0, so it gets the
same adversarial treatment that killed low-vol, reversal, regime-switching and beaten-down:

  1. MULTIPLE COMPARISONS. 7 variants were tried. One clearing t=2.0 out of 7 is roughly what
     luck produces. Bonferroni threshold at k=7 is ~t=2.9, not 2.0.
  2. SPLIT-HALF. An edge that lives entirely in one half of the sample is a story, not a signal.
  3. WHAT IS IT ACTUALLY BUYING. The top-20 under WIDE looked like a semiconductor-equipment
     list. If the "edge" is just re-entering the correlated bloc behind the July 2026 drawdown, on
     margin, a higher mean return is not an improvement — it is the same bet, louder.
  4. DRAWDOWN AND BETA. Sharpe vs SPY is the honest bar, not return vs CURRENT.

PART 2 answers the discovery question directly: on 2025-08-01, for each name, was it even
SCOREABLE (the engine requires 252 sessions of history), what percentile did it rank, would a
top-20 book have held it, and what did it do over the following 12 months.

    python backtest_trend_stress.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right
from pathlib import Path

from backtest_trend_scaling import (BOUNDS_CURRENT, BOUNDS_WIDE, SECTOR_ETF, etf_for,
                                    raw_subs, to_score, max_drawdown)

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
TOP_N = 20
ASOF = "2025-08-01"
WATCH = ["MU", "NBIS", "CRWV", "SNDK", "RKLB", "PLTR", "APP", "HOOD", "AVGO", "WDC"]


def score_with(sub, bounds, keys):
    return sum(to_score(sub[k], *bounds[k]) for k in keys) / len(keys)


KEYS = ["r12_1", "r6", "r3", "accel", "prox", "rel"]


def load():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}
    series = {}
    cur_t, ds, cs = None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur_t:
            if cur_t and len(ds) > 60:
                series[cur_t] = (ds, cs)
            cur_t, ds, cs = r["ticker"], [], []
        ds.append(r["date"])
        cs.append(r["close"])
    if cur_t and len(ds) > 60:
        series[cur_t] = (ds, cs)
    return sectors, series


def idx(ds_, d):
    k = bisect_right(ds_, d) - 1
    return k if k >= 0 else None


def main():
    sectors, series = load()
    all_dates = series["SPY"][0]
    rebal, seen = [], set()
    for d in all_dates:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]

    top_r = {"CURRENT": [], "WIDE": []}
    top_sec = {"CURRENT": [], "WIDE": []}
    spy_r = []

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        rows = []
        for tk, (dsx, csx) in series.items():
            i = idx(dsx, d0)
            if i is None or i < 252 or dsx[i] != d0 or not csx[i]:
                continue
            j = idx(dsx, d1)
            if j is None or j <= i or not csx[j] or dsx[j] != d1:
                continue
            es = series.get(etf_for(sectors.get(tk, "")))
            ei = idx(es[0], d0) if es else None
            sub = raw_subs(csx, i, es[1] if es else None, ei)
            if sub is None:
                continue
            rows.append({"tk": tk, "sub": sub, "fwd": csx[j] / csx[i] - 1,
                         "sec": sectors.get(tk, "") or "Unknown"})
        if len(rows) < 200:
            continue
        sa, sb = idx(series["SPY"][0], d0), idx(series["SPY"][0], d1)
        spy_r.append(series["SPY"][1][sb] / series["SPY"][1][sa] - 1)
        for v, bounds in (("CURRENT", BOUNDS_CURRENT), ("WIDE", BOUNDS_WIDE)):
            sc = [score_with(r_["sub"], bounds, KEYS) for r_ in rows]
            order = sorted(range(len(rows)), key=lambda ii: sc[ii])[-TOP_N:]
            top_r[v].append(statistics.mean([rows[ii]["fwd"] for ii in order]))
            top_sec[v].append([rows[ii]["sec"] for ii in order])

    print("=" * 78)
    print("1. MULTIPLE COMPARISONS — 7 variants were tested, so t=2.0 is the wrong bar")
    print("=" * 78)
    d = [a - b for a, b in zip(top_r["WIDE"], top_r["CURRENT"])]
    md, sd = statistics.mean(d), statistics.pstdev(d) or 1e-9
    t = md / (sd / (len(d) ** 0.5))
    print(f"  WIDE - CURRENT: {md*100:+.2f}%/mo · t={t:+.2f} · N={len(d)} months")
    print(f"  Bonferroni-corrected bar for k=7 variants: t >= 2.91")
    print(f"  VERDICT: {'SURVIVES' if t >= 2.91 else 'DOES NOT CLEAR THE CORRECTED BAR'}")

    print()
    print("=" * 78)
    print("2. SPLIT-HALF — does the edge exist in both halves, or only one?")
    print("=" * 78)
    h = len(d) // 2
    for lbl, seg in (("FIRST  half", d[:h]), ("SECOND half", d[h:])):
        m2 = statistics.mean(seg)
        s2 = statistics.pstdev(seg) or 1e-9
        t2 = m2 / (s2 / (len(seg) ** 0.5))
        w = sum(1 for x in seg if x > 0)
        print(f"  {lbl}: {m2*100:+.2f}%/mo · t={t2:+.2f} · {w}/{len(seg)} months positive")

    print()
    print("=" * 78)
    print("3. WHAT IS IT ACTUALLY BUYING — sector concentration of the top-20")
    print("=" * 78)
    for v in ("CURRENT", "WIDE"):
        cnt = {}
        for month in top_sec[v]:
            for s in month:
                cnt[s] = cnt.get(s, 0) + 1
        tot = sum(cnt.values())
        top3 = sorted(cnt.items(), key=lambda kv: -kv[1])[:3]
        share = sum(c for _, c in top3) / tot * 100
        biggest = max(cnt.values()) / tot * 100
        print(f"  {v:<9} top-3 sectors = {share:.0f}% of all slots · biggest single = {biggest:.0f}%")
        for s, c in top3:
            print(f"              {s:<26}{c/tot*100:5.1f}%")

    print()
    print("=" * 78)
    print("4. DRAWDOWN AND BETA — the bar is SPY, not CURRENT")
    print("=" * 78)

    def beta_of(ys, xs):
        mx, my = statistics.mean(xs), statistics.mean(ys)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        return (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs) / var) if var else 0.0

    print(f"{'':<10}{'avg/mo':>9}{'Sharpe':>9}{'maxDD':>9}{'beta':>8}{'alpha/mo':>10}")
    for v in ("CURRENT", "WIDE"):
        rs = top_r[v]
        m = statistics.mean(rs)
        sh = (m / (statistics.pstdev(rs) or 1e-9)) * (12 ** 0.5)
        b = beta_of(rs, spy_r)
        a = m - b * statistics.mean(spy_r)
        print(f"{v:<10}{m*100:8.2f}%{sh:9.2f}{max_drawdown(rs)*100:8.1f}%{b:8.2f}{a*100:+9.2f}%")
    m = statistics.mean(spy_r)
    print(f"{'SPY':<10}{m*100:8.2f}%{(m/(statistics.pstdev(spy_r) or 1e-9))*(12**0.5):9.2f}"
          f"{max_drawdown(spy_r)*100:8.1f}%{1.0:8.2f}{0.0:+9.2f}%")

    print()
    print("=" * 78)
    print(f"5. THE DISCOVERY QUESTION — what the engine saw on {ASOF}")
    print("=" * 78)
    rows = []
    for tk, (dsx, csx) in series.items():
        i = idx(dsx, ASOF)
        if i is None or not csx[i]:
            continue
        es = series.get(etf_for(sectors.get(tk, "")))
        ei = idx(es[0], ASOF) if es else None
        sub = raw_subs(csx, i, es[1] if es else None, ei) if i >= 252 else None
        fwd = None
        j = idx(dsx, "2026-08-01")
        if j is not None and j > i and csx[j] and csx[i]:
            fwd = csx[j] / csx[i] - 1
        rows.append({"tk": tk, "i": i, "bars": i + 1, "sub": sub, "fwd": fwd})

    scoreable = [r for r in rows if r["sub"] is not None]
    for v, bounds in (("CURRENT", BOUNDS_CURRENT), ("WIDE", BOUNDS_WIDE)):
        for r_ in scoreable:
            r_[v] = score_with(r_["sub"], bounds, KEYS)
    for v in ("CURRENT", "WIDE"):
        scoreable.sort(key=lambda r_: r_[v])
        for rank, r_ in enumerate(scoreable):
            r_[v + "_pct"] = 100.0 * (rank + 1) / len(scoreable)
            r_[v + "_rank"] = len(scoreable) - rank

    print(f"  {len(scoreable):,} of {len(rows):,} tickers had the 252 sessions of history the")
    print(f"  engine requires. The rest were INVISIBLE to it — not scored low, not scored at all.\n")
    print(f"  {'name':<7}{'bars':>6}{'scoreable':>11}{'CURRENT':>9}{'rank':>7}"
          f"{'WIDE':>8}{'rank':>7}{'next 12M':>10}")
    by_tk = {r_["tk"]: r_ for r_ in rows}
    for tk in WATCH:
        r_ = by_tk.get(tk)
        if r_ is None:
            print(f"  {tk:<7}{'—':>6}{'NO PRICES':>11}")
            continue
        fwd = "  n/a" if r_["fwd"] is None else f"{r_['fwd']*100:+.0f}%"
        if r_["sub"] is None:
            print(f"  {tk:<7}{r_['bars']:>6}{'NO — <252':>11}{'':>9}{'':>7}{'':>8}{'':>7}{fwd:>10}")
        else:
            print(f"  {tk:<7}{r_['bars']:>6}{'yes':>11}{r_['CURRENT']:>9.1f}"
                  f"{r_['CURRENT_rank']:>7}{r_['WIDE']:>8.1f}{r_['WIDE_rank']:>7}{fwd:>10}")

    print(f"\n  For reference, the actual top-{TOP_N} the engine would have bought on {ASOF}:")
    for v in ("CURRENT", "WIDE"):
        scoreable.sort(key=lambda r_: -r_[v])
        picks = scoreable[:TOP_N]
        got = [p["fwd"] for p in picks if p["fwd"] is not None]
        print(f"    {v:<8} {', '.join(p['tk'] for p in picks[:12])}")
        if got:
            print(f"    {'':<8} -> next 12M: avg {statistics.mean(got)*100:+.0f}% · "
                  f"median {statistics.median(got)*100:+.0f}% · "
                  f"{sum(1 for g in got if g > 0)}/{len(got)} positive")
    spy = by_tk.get("SPY")
    if spy and spy["fwd"] is not None:
        print(f"    {'SPY':<8} -> next 12M: {spy['fwd']*100:+.0f}%")


if __name__ == "__main__":
    main()
