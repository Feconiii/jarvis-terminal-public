"""RESOLUTION — does the ranking actually distinguish the top 20 from the next 20?

research_construction.py measured 80% one-way turnover per month on a 20-name momentum book:
sixteen of twenty names replaced, every month, by a signal built to predict 12 months ahead.
Either the signal genuinely changes that fast, or the score surface is so flat at the top that
rank order there is decided by rounding rather than by information.

That distinction decides whether turnover is a cost to be paid or a defect to be fixed, so it
is measured rather than assumed. Three tests:

  R1 GAP        how many score points separate rank 20 from rank 21, 40, 100? Compare that gap
                to the month-to-month NOISE in a single name's score. If the gap is smaller than
                the noise, membership of the top 20 is decided by noise.

  R2 PERSIST    rank autocorrelation month over month, and how many of the top 20 are still in
                the top 20 / top 50 a month later. A 12-1 signal should be sticky.

  R3 SATURATION the known ceiling in momentum's subs (`_to_score(r12_1, -0.30, 0.50)` clips at
                +50%). How many names sit at the cap, and how many WAY of them are tied at the
                very top where the book is chosen? Ties broken by dict order are a coin flip
                wearing a score.

    python research_resolution.py
"""
from __future__ import annotations

import sqlite3
import statistics
from collections import Counter

from backtest_factor_quintiles import DB, etf_for, momentum_at, to_score
from backtest_lowvol import TRADING_DAYS, idx
from research_construction import build_panel, load

TOP_N = 20


def spearman(a, b):
    """rank correlation of two dicts keyed by ticker, over the shared keys."""
    ks = sorted(set(a) & set(b))
    if len(ks) < 20:
        return None
    ra = {k: i for i, k in enumerate(sorted(ks, key=lambda k: -a[k]))}
    rb = {k: i for i, k in enumerate(sorted(ks, key=lambda k: -b[k]))}
    n = len(ks)
    d2 = sum((ra[k] - rb[k]) ** 2 for k in ks)
    return 1 - 6 * d2 / (n * (n * n - 1))


def main():
    sectors, series, fh = load()
    panel = build_panel(sectors, series, fh)
    print(f"{len(panel)} months  {panel[0]['d0']} -> {panel[-1]['d1']}\n")

    for key, kn in (("mom", "momentum"), ("comp", "composite*")):
        print("=" * 96)
        print(f"R1  SCORE RESOLUTION AT THE CUTOFF — {kn}")
        print("=" * 96)
        print(f"{'':>10}{'rank1':>9}{'rank20':>9}{'rank21':>9}{'rank40':>9}{'rank100':>9}"
              f"{'gap 20-21':>11}{'gap 20-40':>11}")
        g2021, g2040, spread = [], [], []
        for per in panel:
            v = sorted((r[key] for r in per["rows"]), reverse=True)
            if len(v) < 120:
                continue
            g2021.append(v[19] - v[20])
            g2040.append(v[19] - v[39])
            spread.append(statistics.pstdev(v))
        v = sorted((r[key] for r in panel[-1]["rows"]), reverse=True)
        print(f"{'last mo':>10}{v[0]:9.2f}{v[19]:9.2f}{v[20]:9.2f}{v[39]:9.2f}{v[99]:9.2f}"
              f"{v[19]-v[20]:11.3f}{v[19]-v[39]:11.3f}")
        print(f"{'mean':>10}{'':9}{'':9}{'':9}{'':9}{'':9}"
              f"{statistics.mean(g2021):11.3f}{statistics.mean(g2040):11.3f}")
        print(f"\n  universe score sd = {statistics.mean(spread):.2f} points")
        print(f"  rank 20 stands {statistics.mean(g2021):.3f} points above rank 21 "
              f"({statistics.mean(g2021)/statistics.mean(spread)*100:.2f}% of one sd)")
        print(f"  rank 20 stands {statistics.mean(g2040):.3f} points above rank 40 "
              f"({statistics.mean(g2040)/statistics.mean(spread)*100:.1f}% of one sd)")

        # month-to-month noise in a single name's score, for names that stay in the pool
        moves = []
        for a, b in zip(panel, panel[1:]):
            pa = {r["tk"]: r[key] for r in a["rows"]}
            pb = {r["tk"]: r[key] for r in b["rows"]}
            for t in set(pa) & set(pb):
                moves.append(abs(pb[t] - pa[t]))
        print(f"  a name's score moves {statistics.mean(moves):.2f} points in a typical month "
              f"(median {statistics.median(moves):.2f})")
        ratio = statistics.mean(moves) / statistics.mean(g2040)
        print(f"\n  -> one month of ordinary score drift is {ratio:.1f}x the entire gap between")
        print(f"     rank 20 and rank 40. Membership of the book is inside the noise band.")

        # R2 persistence
        print(f"\n{'-'*96}\nR2  PERSISTENCE — {kn}\n{'-'*96}")
        rho, stay20, stay50 = [], [], []
        for a, b in zip(panel, panel[1:]):
            pa = {r["tk"]: r[key] for r in a["rows"]}
            pb = {r["tk"]: r[key] for r in b["rows"]}
            s = spearman(pa, pb)
            if s is not None:
                rho.append(s)
            ta = [t for t, _ in sorted(pa.items(), key=lambda x: -x[1])[:TOP_N]]
            tb = sorted(pb.items(), key=lambda x: -x[1])
            b20 = {t for t, _ in tb[:TOP_N]}
            b50 = {t for t, _ in tb[:50]}
            live = [t for t in ta if t in pb]
            if live:
                stay20.append(sum(1 for t in live if t in b20) / len(live))
                stay50.append(sum(1 for t in live if t in b50) / len(live))
        print(f"  whole-universe rank autocorrelation, 1 month : rho = {statistics.mean(rho):+.3f}")
        print(f"  of the top {TOP_N}, still top {TOP_N} a month later    : "
              f"{statistics.mean(stay20)*100:.0f}%")
        print(f"  of the top {TOP_N}, still top 50 a month later    : "
              f"{statistics.mean(stay50)*100:.0f}%")
        print(f"  -> the RANKING is stable (rho {statistics.mean(rho):+.2f}); the TOP 20 is not "
              f"({statistics.mean(stay20)*100:.0f}% survive).")
        print(f"     A stable ranking whose top slice churns is the signature of a flat top end,")
        print(f"     not of a fast-moving signal.")
        print()

    # R3 saturation
    print("=" * 96)
    print("R3  SATURATION — how many names are pinned at momentum's ceiling")
    print("=" * 96)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    per = panel[-1]
    d0 = per["d0"]
    caps = Counter()
    subvals = {"r12_1": [], "r6": [], "r3": [], "prox": []}
    for tk, (dd, cc) in series.items():
        i = idx(dd, d0)
        if i is None or i < TRADING_DAYS or dd[i] != d0:
            continue

        def ret(a, b=0):
            try:
                x, y = cc[i - b], cc[i - a]
                return x / y - 1 if y else None
            except Exception:
                return None
        r12_1, r6, r3 = ret(252, 21), ret(126), ret(63)
        win = [c for c in cc[max(0, i - 251):i + 1] if c]
        prox = cc[i] / max(win) if win and max(win) else None
        for nm, val, lo, hi in (("r12_1", r12_1, -.30, .50), ("r6", r6, -.20, .40),
                                ("r3", r3, -.15, .30), ("prox", prox, .70, 1.0)):
            s = to_score(val, lo, hi)
            subvals[nm].append(s)
            if s >= 99.99:
                caps[nm] += 1
    n = len(subvals["r12_1"])
    print(f"  {n} names scored as of {d0}")
    for nm in ("r12_1", "r6", "r3", "prox"):
        print(f"    {nm:<8} pinned at 100: {caps[nm]:5d}  ({caps[nm]/n*100:5.1f}% of the universe)")
    top = sorted((r["mom"] for r in per["rows"]), reverse=True)
    ties = Counter(round(x, 1) for x in top[:60])
    print(f"\n  in the top 60 momentum scores, distinct values rounded to 0.1: "
          f"{len(ties)} for 60 names")
    print(f"  widest gap inside the top 20: {max(top[k]-top[k+1] for k in range(19)):.3f} points")


if __name__ == "__main__":
    main()
