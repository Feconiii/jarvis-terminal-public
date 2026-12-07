"""Entry AND exit, together — the dimension every prior study in this project left out.

Why (2026-08-13): if not multibaggers, then compounders and winners in general, taking entry
and exit timing into account. That is right and the previous
studies had a blind spot worth naming:

    every result so far assumed BUY AND SIT BLIND FOR 36 MONTHS.

That is not a strategy, it is a measurement convenience. And it is a particularly bad one here,
because the problem those studies FOUND was entirely about path — 22% of deep-drawdown names hit
-50% before they hit 3x. An exit rule is the direct answer to a path problem, and it was never
tested. So the honest conclusion was never "nothing works"; it was "one narrow objective, held
blind, does not work."

WHAT CHANGES HERE
  - The objective drops from "find a 3x" (a lottery) to "compound and survive" (the actual job).
  - Positions are simulated month by month with real EXIT rules: fixed stops, trailing stops,
    time limits, and combinations.
  - Every entry signal is crossed with every exit rule, so the question becomes which PAIR works
    rather than which signal works.
  - Reported on the axes that decide whether he can actually run it: annualised return, worst
    outcome, how often it goes wrong, and how much of the upside tail survives the stop.

ENTRY SIGNALS (cross-sectional, recomputed every month, backward-looking only)
  ALL         every eligible name — the benchmark to beat
  MOM         top-quintile 12-month return (our one measured edge)
  MOM_LOWVOL  top-quintile momentum AND below-median volatility
  DEEP        at least 32% below the 3-year high
  QUALITY     top-quintile gross profitability (the compounder proxy)
  QUAL_MOM    quality AND momentum together
  DEEP_FCF    deep drawdown AND positive free cash flow (needs SEC data, smaller sample)

EXIT RULES
  HOLD12/24/36    time only
  STOP20/STOP30   fixed stop from entry price
  TRAIL25/TRAIL30 trailing stop from the highest close since entry
  TRAIL30_H36     trailing 30% with a 36-month time limit (the realistic one)

Monthly closes, so a stop fills at the month-end close that breached it — real fills would be
worse in a fast tape and better in a drifting one. Stated, not modelled.

    python research_entry_exit.py
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from bisect import bisect_left
from pathlib import Path

from research_multibaggers import LOOKBACK, features, load_panel
from research_discriminators import fundamentals_at, load_fundamentals, safe_div

ROOT = Path(__file__).resolve().parent
PRICE_FLOOR = 5.0
STEP = 3                 # new positions considered quarterly
MAX_HOLD = 36


# ── exit engine ──────────────────────────────────────────────────────────────────────────────

def simulate(cs, i, rule):
    """Returns (total_return, months_held). Walks forward month by month from entry index i."""
    entry = cs[i]
    peak = entry
    horizon = {"HOLD12": 12, "HOLD24": 24}.get(rule, MAX_HOLD)
    for k in range(1, horizon + 1):
        j = i + k
        if j >= len(cs) or not cs[j] or cs[j] <= 0:
            return (cs[j - 1] / entry - 1, k - 1) if j - 1 > i else None
        p = cs[j]
        peak = max(peak, p)
        if rule == "STOP20" and p / entry - 1 <= -0.20:
            return p / entry - 1, k
        if rule == "STOP30" and p / entry - 1 <= -0.30:
            return p / entry - 1, k
        if rule == "TRAIL25" and p / peak - 1 <= -0.25:
            return p / entry - 1, k
        if rule in ("TRAIL30", "TRAIL30_H36") and p / peak - 1 <= -0.30:
            return p / entry - 1, k
    j = min(i + horizon, len(cs) - 1)
    return cs[j] / entry - 1, horizon


EXITS = ["HOLD12", "HOLD24", "HOLD36", "STOP20", "STOP30", "TRAIL25", "TRAIL30", "TRAIL30_H36"]


# ── stats ────────────────────────────────────────────────────────────────────────────────────

def summarise(trades):
    """trades = [(ret, months)]. Annualised uses the average realised holding period, which is
    the honest way to compare a 6-month stop-out against a 36-month hold."""
    if len(trades) < 100:
        return None
    rets = [r for r, _ in trades]
    mons = [m for _, m in trades if m > 0]
    avg_m = statistics.mean(mons) if mons else MAX_HOLD
    mean = statistics.mean(rets)
    ann = (1 + mean) ** (12 / avg_m) - 1 if avg_m > 0 and mean > -1 else float("nan")
    srt = sorted(rets)
    return {
        "n": len(trades),
        "mean": mean,
        "median": statistics.median(rets),
        "ann": ann,
        "hold": avg_m,
        "win": sum(1 for r in rets if r > 0) / len(rets),
        "big": sum(1 for r in rets if r >= 1.0) / len(rets),      # doubled or better
        "ruin": sum(1 for r in rets if r <= -0.50) / len(rets),   # halved
        "p05": srt[int(len(srt) * 0.05)],                          # worst 5% outcome
    }


def main():
    series = load_panel()
    funds = load_fundamentals()
    spy_d, spy_c = series["SPY"]

    # ── build a per-month cross-section so ranking is point-in-time ──────────────────────
    months: dict = {}
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - 12, STEP):
            if not cs[i] or cs[i] < PRICE_FLOOR:
                continue
            f = features(cs, i)
            if f is None:
                continue
            gp = None
            hist = funds.get(tk)
            fcf = None
            if hist:
                cur, _prev = fundamentals_at(hist, ds[i])
                if cur and cur.get("revenue"):
                    gp = safe_div(cur.get("gross_profit"), cur["revenue"])
                    if cur.get("cfo") is not None and cur.get("capex") is not None:
                        fcf = cur["cfo"] - abs(cur["capex"])
            months.setdefault(ds[i], []).append(
                {"tk": tk, "i": i, "cs": cs, "r12": f["ret_12m"], "dd": f["dd_from_hi"],
                 "vol": f["vol_12m"], "gp": gp, "fcf": fcf})

    def pick(rows, name):
        if not rows:
            return []
        if name == "ALL":
            return rows
        if name == "DEEP":
            return [r for r in rows if r["dd"] <= -0.32]
        r12 = sorted(x["r12"] for x in rows)
        hi_mom = r12[int(len(r12) * 0.80)]
        if name == "MOM":
            return [r for r in rows if r["r12"] >= hi_mom]
        if name == "MOM_LOWVOL":
            v = sorted(x["vol"] for x in rows)
            med_v = v[len(v) // 2]
            return [r for r in rows if r["r12"] >= hi_mom and r["vol"] <= med_v]
        g = sorted(x["gp"] for x in rows if x["gp"] is not None)
        if len(g) < 30:
            return []
        hi_gp = g[int(len(g) * 0.80)]
        if name == "QUALITY":
            return [r for r in rows if r["gp"] is not None and r["gp"] >= hi_gp]
        if name == "QUAL_MOM":
            return [r for r in rows if r["gp"] is not None and r["gp"] >= hi_gp
                    and r["r12"] >= hi_mom]
        if name == "DEEP_FCF":
            return [r for r in rows if r["dd"] <= -0.32 and r["fcf"] is not None and r["fcf"] > 0]
        return []

    ENTRIES = ["ALL", "MOM", "MOM_LOWVOL", "DEEP", "QUALITY", "QUAL_MOM", "DEEP_FCF"]
    results: dict = {}
    for ent in ENTRIES:
        for ex in EXITS:
            results[(ent, ex)] = []

    for d, rows in months.items():
        for ent in ENTRIES:
            sel = pick(rows, ent)
            if not sel:
                continue
            for r in sel:
                for ex in EXITS:
                    out = simulate(r["cs"], r["i"], ex)
                    if out is not None:
                        results[(ent, ex)].append(out)

    # SPY benchmark over the same style of window
    spy_tr = []
    for k in range(LOOKBACK, len(spy_c) - 12, STEP):
        j = min(k + MAX_HOLD, len(spy_c) - 1)
        if spy_c[k] and spy_c[j]:
            spy_tr.append((spy_c[j] / spy_c[k] - 1, j - k))
    spy = summarise(spy_tr)

    print("=" * 100)
    print("ENTRY x EXIT — every pair, position-level, monthly closes, 1962-2026")
    print("=" * 100)
    print("  ann     = annualised return using the AVERAGE REALISED holding period")
    print("  ruin    = share of positions that ended down 50% or worse")
    print("  double  = share that ended up 100% or better (does the stop kill the tail?)")
    print("  worst5% = the 5th-percentile outcome — what a bad one actually costs\n")
    if spy:
        print(f"  SPY, same 36-month windows: ann {spy['ann']*100:+.1f}% · "
              f"mean {spy['mean']*100:+.1f}% · worst5% {spy['p05']*100:+.1f}%\n")

    hdr = (f"{'entry':<11}{'exit':<13}{'n':>7}{'ann':>8}{'mean':>8}{'median':>8}"
           f"{'hold':>6}{'win%':>7}{'double':>8}{'ruin':>7}{'worst5%':>9}")
    best = []
    for ent in ENTRIES:
        print(hdr if ent == ENTRIES[0] else "")
        print("-" * 100)
        for ex in EXITS:
            s = summarise(results[(ent, ex)])
            if s is None:
                continue
            print(f"{ent:<11}{ex:<13}{s['n']:>7}{s['ann']*100:>7.1f}%{s['mean']*100:>7.1f}%"
                  f"{s['median']*100:>7.1f}%{s['hold']:>6.1f}{s['win']*100:>6.0f}%"
                  f"{s['big']*100:>7.0f}%{s['ruin']*100:>6.0f}%{s['p05']*100:>8.0f}%")
            best.append((s["ann"], s["ruin"], ent, ex, s))

    print()
    print("=" * 100)
    print("RANKED — the trade-off he actually faces")
    print("=" * 100)
    print("  Sorted by annualised return. Read the ruin column beside it, always.\n")
    print(f"  {'entry + exit':<26}{'ann':>8}{'ruin':>8}{'double':>9}{'worst5%':>10}{'n':>8}")
    for ann, ruin, ent, ex, s in sorted(best, reverse=True)[:14]:
        print(f"  {ent + ' + ' + ex:<26}{ann*100:>7.1f}%{ruin*100:>7.0f}%"
              f"{s['big']*100:>8.0f}%{s['p05']*100:>9.0f}%{s['n']:>8}")

    print("\n  LOWEST RUIN at decent return:")
    print(f"  {'entry + exit':<26}{'ann':>8}{'ruin':>8}{'double':>9}{'worst5%':>10}{'n':>8}")
    ok = [b for b in best if b[0] > 0.08]
    for ann, ruin, ent, ex, s in sorted(ok, key=lambda b: b[1])[:10]:
        print(f"  {ent + ' + ' + ex:<26}{ann*100:>7.1f}%{ruin*100:>7.0f}%"
              f"{s['big']*100:>8.0f}%{s['p05']*100:>9.0f}%{s['n']:>8}")

    print("\n  CAVEATS: position-level, not a portfolio — no rebalancing, sizing or correlation.")
    print("  Monthly closes mean stops fill at month-end, not intramonth (optimistic in a crash,")
    print("  pessimistic in a whipsaw). Survivorship still flatters everything. No costs; trailing")
    print("  stops trade more, so the fast-exit rows are the most cost-sensitive.")


if __name__ == "__main__":
    main()
