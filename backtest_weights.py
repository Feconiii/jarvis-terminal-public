"""WEIGHT SWEEP — does any reweighting of the composite beat momentum at 20 names?

Why (the owner, 2026-07-29): "we really need to revamp the scoring system." Before rewriting weights
this measures whether ANY weighting of the testable factors picks a better 20-name book than the
single factor that already has evidence. Quintile spreads over 325-name buckets already said the
composite is weaker than momentum alone; this asks the question at the concentration he trades,
where it actually decides what he owns.

WHAT'S IN THE SWEEP: momentum (exact), resid_mom (market-adjusted momentum), growth* and quality*
(partial reconstructions, 3 subs each — see backtest_all_factors.py), lowvol (annualised 1yr vol,
inverted). Only .65 of the real composite is testable at all, so every vector below is normalised
across the factors it actually uses. Vectors marked "(as-shipped ratio)" hold the LIVE config.yaml
relative weights among the testable factors so the current engine is in the comparison, not assumed.

READ maxDD AND Sharpe, NOT %/mo ALONE. On a leveraged book a 20% book drawdown is a far larger
equity drawdown and a forced sale at the bottom — the exact failure of July 2026.
A vector that adds 0.3%/mo and 8 points of drawdown is a worse vector for this account.

    python backtest_weights.py
"""
from __future__ import annotations

import sqlite3
import statistics

from backtest_all_factors import growth_at, quality_at
from backtest_factor_quintiles import DB, etf_for, momentum_at
from backtest_lowvol import TRADING_DAYS, ann_vol, idx, quintile_stats, rets_at, sc
from backtest_revamp import resid_mom

TOP_N = 20

# factor -> weight. Normalised at scoring time over whichever factors a name actually has.
VECTORS = {
    "as-shipped ratio":      {"momentum": .30, "growth": .20, "quality": .15},
    "pure momentum":         {"momentum": 1.0},
    "pure resid_mom":        {"resid_mom": 1.0},
    "momentum-heavy":        {"momentum": .60, "growth": .20, "quality": .20},
    "mom+resid, no fundies": {"momentum": .50, "resid_mom": .50},
    "mom+resid+fundies":     {"momentum": .35, "resid_mom": .30, "growth": .20, "quality": .15},
    "as-shipped + lowvol15": {"momentum": .30, "growth": .20, "quality": .15, "lowvol": .15},
    "momentum + lowvol15":   {"momentum": .85, "lowvol": .15},
    "fundies only":          {"growth": .20, "quality": .15},
}


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}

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

    books = {k: [] for k in VECTORS}
    books["SPY"] = []
    books["universe"] = []
    overlap = {k: [] for k in VECTORS}     # names shared with pure-momentum's top 20
    covered = []

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        books["SPY"].append(spy_cs[b] / spy_cs[a] - 1)
        rows = []
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            es = series.get(etf_for(sectors.get(tk, "")))
            f = {
                "momentum": momentum_at(cc, i, es[1] if es else None,
                                        idx(es[0], d0) if es else None),
                "resid_mom": sc(resid_mom(cc, i, dd, spy_ret), -2.5, 2.5, False),
                "growth": growth_at(fh.get(tk, []), d0),
                "quality": quality_at(fh.get(tk, []), d0),
                "lowvol": sc(ann_vol(rets_at(cc, i, TRADING_DAYS)), 0.15, 0.75, True),
            }
            rows.append({"tk": tk, "fwd": cc[j] / cc[i] - 1, "f": f})
        if len(rows) < 200:
            continue
        books["universe"].append(statistics.mean([r["fwd"] for r in rows]))
        covered.append(sum(1 for r in rows if r["f"]["growth"] is not None) / len(rows))

        picks = {}
        for name, wv in VECTORS.items():
            scored = []
            for r in rows:
                num = den = 0.0
                for fk, w in wv.items():
                    v = r["f"].get(fk)
                    if v is not None:
                        num += v * w
                        den += w
                if den > 0:
                    scored.append((num / den, r))
            if len(scored) < 100:
                continue
            scored.sort(key=lambda x: -x[0])
            top = scored[:TOP_N]
            picks[name] = {r["tk"] for _, r in top}
            books[name].append(statistics.mean([r["fwd"] for _, r in top]))
        base = picks.get("pure momentum")
        if base:
            for name, s in picks.items():
                overlap[name].append(len(s & base))

    print(f"Universe -> {len(books['universe'])} monthly holding periods {rebal[0]} -> {rebal[-1]}")
    print(f"fundamental coverage of the scoreable pool: {statistics.mean(covered)*100:.0f}% of names "
          f"have usable 90d-lagged annuals\n")
    print("=" * 108)
    print(f"TOP-{TOP_N} BOOK BY WEIGHT VECTOR — equal-weight, monthly rebalance, no costs")
    print("=" * 108)
    print(f"{'weight vector':<24}{'%/mo':>8}{'ann':>8}{'cum':>9}{'sd/mo':>8}{'worst':>8}"
          f"{'maxDD':>8}{'Sharpe':>8}{'vs SPY':>9}{'∩mom':>7}")
    spy_mean = statistics.mean(books["SPY"])
    order = sorted([k for k in VECTORS if books[k]],
                   key=lambda k: -quintile_stats(books[k])[5])
    for k in order + ["universe", "SPY"]:
        if not books[k]:
            continue
        mean, sd, wst, dd, cum, shp = quintile_stats(books[k])
        ov = (f"{statistics.mean(overlap[k]):5.1f}" if k in overlap and overlap[k] else "    -")
        print(f"{k:<24}{mean*100:7.2f}%{((1+mean)**12-1)*100:7.1f}%{cum*100:8.1f}%"
              f"{sd*100:7.1f}%{wst*100:7.1f}%{dd*100:7.1f}%{shp:8.2f}"
              f"{(mean-spy_mean)*100:+8.2f}%{ov:>7}")

    print("\n  sorted by Sharpe. '∩mom' = how many of the 20 names this vector shares with pure")
    print(f"  momentum's 20 — low overlap means the extra factors are genuinely overriding it.")
    print("\n  Paired t-test vs pure momentum (same months, so the tape cancels out):")
    if books.get("pure momentum"):
        pm = books["pure momentum"]
        for k in order:
            if k == "pure momentum" or len(books[k]) != len(pm):
                continue
            d = [x - y for x, y in zip(books[k], pm)]
            m = statistics.mean(d)
            sdd = statistics.pstdev(d) or 1e-9
            t = m / (sdd / len(d) ** 0.5)
            tag = ("BETTER" if t >= 2 else ("WORSE" if t <= -2 else "indistinguishable"))
            print(f"    {k:<24}{m*100:+7.2f}%/mo  t={t:+5.2f}   {tag}")

    print("\nCAVEATS: growth*/quality* are 3-sub partial reconstructions, so a vector's fundamental")
    print("legs are weaker here than in the live engine. Survivorship residual FLATTERS all rows.")
    print("No costs. 24 months is one regime — a semis/AI bull, which structurally favours momentum.")
    print("Anything that wins here wins in THAT tape; it is not proof it wins in the next one.")


if __name__ == "__main__":
    # `python backtest_weights.py 10 20 50` sweeps concentration too. A factor's edge is not
    # concentration-invariant: the composite looked WEAKER than momentum on 325-name quintiles but
    # STRONGER on a 20-name book, which is the number that decides what he owns. Checking several
    # N tells you whether that is a real property of the top of the ranking or an artifact of one
    # arbitrary cutoff.
    import sys
    ns = [int(x) for x in sys.argv[1:] if x.isdigit()] or [TOP_N]
    for _n in ns:
        TOP_N = _n
        print(f"\n############  TOP-{_n}  ############")
        main()
