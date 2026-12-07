"""Should the engine score YOUNG names — and is the way it currently does it honest?

Why (the owner, 2026-08-12): he asked whether the engine would have found Nebius/CoreWeave/SanDisk.
Two things turned out to be true, and only one was the story I first told him:

  1. NOT a blindness bug. `factors/momentum.py` scores anything with 63+ sessions; the 252-bar
     gate lives in backtest_factor_quintiles.py, not in the product. NBIS WAS scoreable a year ago.
  2. A REAL data hole, since repaired: 12 series were truncated because bulk_refresh only ever
     fetches forward (see data/market_data.backfill_history). CRWV and SNDK were missing 175 and
     205 bars, so the engine's blindness to them was self-inflicted, not structural.

What remains untested is the TREATMENT. Under 252 bars momentum does this:

    ret_12m_1m = safe_ret(252, 21) if len(close) >= 252 else safe_ret(len(close)-1, 21)

i.e. it computes whatever window exists — 4 months, say — and scores it on a scale calibrated
for twelve (-30%..+50%). A young name up 40% in four months reads as a strong ANNUAL trend. That
is precisely the "missing = a plausible default" pattern this project bans everywhere else, and
nobody has ever measured which way it errs.

TESTED (all point-in-time, no lookahead, same reconstruction as backtest_factor_quintiles.py):
  A. Do young names' momentum scores predict forward returns AT ALL, in their own cohort?
  B. MATURE-ONLY vs INCLUDE-YOUNG top-20 book — does letting them compete help or hurt?
  C. FALLBACK (shipped) vs ABSTAIN (12-1 returns None -> 50 under 252 bars) — is scaling a short
     window on the annual axis better or worse than admitting we do not know?

    python backtest_young_names.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right
from pathlib import Path

from backtest_trend_scaling import BOUNDS_CURRENT, etf_for, to_score, max_drawdown

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
TOP_N = 20
MIN_BARS = 63       # factors/momentum.py's real floor
MATURE = 252


def subs_at(closes, i, etf_closes, ei, abstain: bool):
    """momentum.py's 6 raw sub-values as of index i. abstain=True withholds the 12-1 sub when
    there is under a year of history instead of rescaling a shorter window onto the annual axis."""
    if i < MIN_BARS - 1:
        return None

    def ret(n_start, n_end=0):
        try:
            a = closes[i - n_end] if n_end <= i else closes[0]
            b = closes[i - n_start] if n_start <= i else closes[0]
            return (a / b - 1) if b and b > 0 else None
        except Exception:
            return None

    have252 = i >= MATURE
    if have252:
        r12_1 = ret(252, 21)
    else:
        r12_1 = None if abstain else ret(i, 21)
    r6 = ret(126)
    r3 = ret(63)
    r3p = ret(126, 63)
    accel = (r3 - r3p) if (r3 is not None and r3p is not None) else None
    window = closes[max(0, i - 251): i + 1]
    hi52 = max([c for c in window if c], default=None)
    prox = (closes[i] / hi52) if (hi52 and hi52 > 0 and closes[i]) else None
    rel = None
    if etf_closes is not None and ei is not None and ei >= 126 and r6 is not None:
        e_now, e_then = etf_closes[ei], etf_closes[ei - 126]
        if e_then and e_then > 0:
            rel = r6 - (e_now / e_then - 1)
    return {"r12_1": r12_1, "r6": r6, "r3": r3, "accel": accel, "prox": prox, "rel": rel}


KEYS = ["r12_1", "r6", "r3", "accel", "prox", "rel"]


def score_of(sub):
    return sum(to_score(sub[k], *BOUNDS_CURRENT[k]) for k in KEYS) / len(KEYS)


def summarise(monthly):
    m = statistics.mean(monthly)
    sd = statistics.pstdev(monthly) or 1e-9
    return {"mean": m, "sharpe": (m / sd) * (12 ** 0.5), "mdd": max_drawdown(monthly)}


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}
    series, cur, ds, cs = {}, None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > 60:
                series[cur] = (ds, cs)
            cur, ds, cs = r["ticker"], [], []
        ds.append(r["date"]); cs.append(r["close"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs)

    all_dates = series["SPY"][0]
    rebal, seen = [], set()
    for d in all_dates:
        if d[:7] not in seen:
            seen.add(d[:7]); rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]

    def idx(dsx, d):
        k = bisect_right(dsx, d) - 1
        return k if k >= 0 else None

    young_n, young_spread, young_scores_all = [], [], []
    books = {"MATURE_ONLY": [], "INCLUDE_YOUNG": [], "INCLUDE_YOUNG_ABSTAIN": []}
    young_slots = {"INCLUDE_YOUNG": 0, "INCLUDE_YOUNG_ABSTAIN": 0}
    spy_r = []

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        rows = []
        for tk, (dsx, csx) in series.items():
            i = idx(dsx, d0)
            if i is None or i < MIN_BARS - 1 or dsx[i] != d0 or not csx[i]:
                continue
            j = idx(dsx, d1)
            if j is None or j <= i or not csx[j] or dsx[j] != d1:
                continue
            es = series.get(etf_for(sectors.get(tk, "")))
            ei = idx(es[0], d0) if es else None
            sub_f = subs_at(csx, i, es[1] if es else None, ei, abstain=False)
            sub_a = subs_at(csx, i, es[1] if es else None, ei, abstain=True)
            if sub_f is None:
                continue
            rows.append({"tk": tk, "young": i < MATURE, "fwd": csx[j] / csx[i] - 1,
                         "sf": score_of(sub_f), "sa": score_of(sub_a)})
        if len(rows) < 200:
            continue
        sa_, sb_ = idx(series["SPY"][0], d0), idx(series["SPY"][0], d1)
        spy_r.append(series["SPY"][1][sb_] / series["SPY"][1][sa_] - 1)

        yng = [r for r in rows if r["young"]]
        young_n.append(len(yng))
        if len(yng) >= 8:
            yng.sort(key=lambda r: r["sf"])
            h = len(yng) // 2
            young_spread.append(statistics.mean([r["fwd"] for r in yng[h:]]) -
                                statistics.mean([r["fwd"] for r in yng[:h]]))
            young_scores_all.extend((r["sf"], r["fwd"]) for r in yng)

        mature = [r for r in rows if not r["young"]]
        for name, pool, key in (("MATURE_ONLY", mature, "sf"),
                                ("INCLUDE_YOUNG", rows, "sf"),
                                ("INCLUDE_YOUNG_ABSTAIN", rows, "sa")):
            top = sorted(pool, key=lambda r: -r[key])[:TOP_N]
            books[name].append(statistics.mean([r["fwd"] for r in top]))
            if name in young_slots:
                young_slots[name] += sum(1 for r in top if r["young"])

    n_per = len(spy_r)
    print(f"{n_per} monthly periods · young names available per period: "
          f"min {min(young_n)}, median {int(statistics.median(young_n))}, max {max(young_n)}\n")

    print("=" * 74)
    print("A. DO YOUNG NAMES' SCORES PREDICT ANYTHING, INSIDE THEIR OWN COHORT?")
    print("=" * 74)
    if len(young_spread) < 5:
        print(f"  Only {len(young_spread)} periods had 8+ young names — too thin to say. NOT MEASURED.")
    else:
        m = statistics.mean(young_spread)
        sd = statistics.pstdev(young_spread) or 1e-9
        t = m / (sd / (len(young_spread) ** 0.5))
        w = sum(1 for x in young_spread if x > 0)
        print(f"  top-half minus bottom-half, within young names only:")
        print(f"    {m*100:+.2f}%/mo · t={t:+.2f} · {w}/{len(young_spread)} periods positive "
              f"· N={len(young_scores_all)} name-months")
        print(f"  VERDICT: {'predictive' if t > 2 else ('INVERTED' if t < -2 else 'indistinguishable from noise')}")

    print()
    print("=" * 74)
    print(f"B+C. TOP-{TOP_N} BOOK — does letting young names compete help, and which treatment?")
    print("=" * 74)
    print(f"{'variant':<24}{'avg/mo':>9}{'Sharpe':>9}{'maxDD':>9}{'young slots':>13}")
    for name in ("MATURE_ONLY", "INCLUDE_YOUNG", "INCLUDE_YOUNG_ABSTAIN"):
        st = summarise(books[name])
        slots = young_slots.get(name)
        sl = f"{slots}/{n_per*TOP_N}" if slots is not None else "—"
        print(f"{name:<24}{st['mean']*100:8.2f}%{st['sharpe']:9.2f}{st['mdd']*100:8.1f}%{sl:>13}")
    st = summarise(spy_r)
    print(f"{'SPY':<24}{st['mean']*100:8.2f}%{st['sharpe']:9.2f}{st['mdd']*100:8.1f}%")

    print("\n  paired vs MATURE_ONLY (same months):")
    for name in ("INCLUDE_YOUNG", "INCLUDE_YOUNG_ABSTAIN"):
        d = [a - b for a, b in zip(books[name], books["MATURE_ONLY"])]
        m = statistics.mean(d)
        sd = statistics.pstdev(d) or 1e-9
        t = m / (sd / (len(d) ** 0.5))
        print(f"    {name:<24}{m*100:+7.2f}%/mo  t={t:+5.2f}  "
              f"{'BETTER' if t > 2 else ('WORSE' if t < -2 else 'not distinguishable')}")
    d = [a - b for a, b in zip(books["INCLUDE_YOUNG_ABSTAIN"], books["INCLUDE_YOUNG"])]
    m = statistics.mean(d)
    sd = statistics.pstdev(d) or 1e-9
    t = m / (sd / (len(d) ** 0.5))
    print(f"    {'ABSTAIN vs FALLBACK':<24}{m*100:+7.2f}%/mo  t={t:+5.2f}  "
          f"{'ABSTAIN BETTER' if t > 2 else ('FALLBACK BETTER' if t < -2 else 'not distinguishable')}")

    print("\n  CAVEATS: young cohort is small and its membership churns, so these are the thinnest")
    print("  numbers in the project — read the N. Survivorship still FLATTERS all rows equally.")


if __name__ == "__main__":
    main()
