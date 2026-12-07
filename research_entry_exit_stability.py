"""Does the entry+exit result hold in every era, or is it one decade wearing a framework?

research_entry_exit.py found that adding a hard stop to a fallen-stock entry collapses the ruin
rate (positions ending -50% or worse) from 5-8% to 0-1% while giving up little of the upside tail.
That is the first genuinely promising result in three days of studies, which is exactly why it
gets the same adversarial treatment that killed the other four.

Three ways it could be fake:
  1. ONE ERA. The headline pair (DEEP_FCF + STOP20, 24.8%/yr) rests on fundamentals that only
     reach ~2019 — one regime, n=3,624. The price-only pair (DEEP + STOP20, n=24,499) spans 1962
     to 2026 and is the one that can actually be era-tested.
  2. THE BASELINE. The whole survivor-biased universe returned ~14%/yr in this panel. An edge is
     only an edge against THAT, never against SPY.
  3. THE MEDIAN. Mean returns carried by a small tail are a psychological trap: if most positions
     lose money, the strategy is unrunnable by a human even when the arithmetic works.

    python research_entry_exit_stability.py
"""
from __future__ import annotations

import statistics
from pathlib import Path

from research_multibaggers import LOOKBACK, features, load_panel
from research_entry_exit import PRICE_FLOOR, STEP, simulate, summarise

ERAS = [("pre-1990", "0000", "1990"), ("1990-1999", "1990", "2000"),
        ("2000-2009", "2000", "2010"), ("2010-2019", "2010", "2020"),
        ("2020+", "2020", "9999")]


def main():
    series = load_panel()

    rows = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - 12, STEP):
            if not cs[i] or cs[i] < PRICE_FLOOR:
                continue
            f = features(cs, i)
            if f is None:
                continue
            rows.append({"date": ds[i], "cs": cs, "i": i,
                         "dd": f["dd_from_hi"], "r12": f["ret_12m"]})

    print("=" * 96)
    print("1. ERA STABILITY — the price-only pair, which is the one with 60 years behind it")
    print("=" * 96)
    print("  DEEP = at least 32% below the 3-year high. Compared against the SAME-ERA baseline")
    print("  (every eligible name), which is how survivorship is held roughly constant.\n")
    print(f"  {'era':<12}{'n':>7} | {'BASELINE hold36':>17} | {'DEEP hold36':>20} | "
          f"{'DEEP + STOP20':>22}")
    print(f"  {'':<12}{'':>7} | {'ann':>8}{'ruin':>9} | {'ann':>8}{'ruin':>6}{'dbl':>6} | "
          f"{'ann':>8}{'ruin':>6}{'dbl':>8}")
    for lbl, a, b in ERAS:
        g = [r for r in rows if a <= r["date"][:4] < b]
        if len(g) < 800:
            print(f"  {lbl:<12}{len(g):>7}   too thin")
            continue
        base = summarise([simulate(r["cs"], r["i"], "HOLD36") for r in g
                          if simulate(r["cs"], r["i"], "HOLD36")])
        deep_rows = [r for r in g if r["dd"] <= -0.32]
        if len(deep_rows) < 200:
            print(f"  {lbl:<12}{len(g):>7}   deep cohort too thin ({len(deep_rows)})")
            continue
        dh = summarise([simulate(r["cs"], r["i"], "HOLD36") for r in deep_rows
                        if simulate(r["cs"], r["i"], "HOLD36")])
        dstop = summarise([simulate(r["cs"], r["i"], "STOP20") for r in deep_rows
                           if simulate(r["cs"], r["i"], "STOP20")])
        if not (base and dh and dstop):
            print(f"  {lbl:<12}{len(g):>7}   too thin after simulation")
            continue
        print(f"  {lbl:<12}{len(g):>7} | {base['ann']*100:7.1f}%{base['ruin']*100:8.0f}% | "
              f"{dh['ann']*100:7.1f}%{dh['ruin']*100:5.0f}%{dh['big']*100:5.0f}% | "
              f"{dstop['ann']*100:7.1f}%{dstop['ruin']*100:5.0f}%{dstop['big']*100:7.0f}%")

    print()
    print("=" * 96)
    print("2. THE PSYCHOLOGICAL PROFILE — what running it actually feels like")
    print("=" * 96)
    deep = [r for r in rows if r["dd"] <= -0.32]
    for rule in ("HOLD36", "STOP20", "STOP30", "TRAIL25"):
        tr = [simulate(r["cs"], r["i"], rule) for r in deep]
        tr = [t for t in tr if t]
        s = summarise(tr)
        if not s:
            continue
        rets = sorted(r for r, _ in tr)
        losers = [r for r in rets if r <= 0]
        winners = [r for r in rets if r > 0]
        print(f"\n  DEEP + {rule}")
        print(f"    win rate {s['win']*100:.0f}%  ·  median outcome {s['median']*100:+.0f}%  "
              f"·  mean {s['mean']*100:+.0f}%")
        print(f"    average loser {statistics.mean(losers)*100:+.0f}%  ·  "
              f"average winner {statistics.mean(winners)*100:+.0f}%  ·  "
              f"ratio {abs(statistics.mean(winners)/statistics.mean(losers)):.2f}x")
        print(f"    share of total profit from the best 10% of positions: "
              f"{sum(rets[-len(rets)//10:])/sum(r for r in rets if r>0)*100:.0f}%")

    print()
    print("=" * 96)
    print("3. WHAT A STOP COSTS YOU ON THE UPSIDE — the fear, quantified")
    print("=" * 96)
    print("  Of positions that WOULD have doubled under a 36-month hold, how many does each")
    print("  stop rule cut short before they got there?\n")
    would_double = []
    for r in deep:
        t = simulate(r["cs"], r["i"], "HOLD36")
        if t and t[0] >= 1.0:
            would_double.append(r)
    print(f"  {len(would_double):,} of {len(deep):,} deep-drawdown positions doubled on a blind hold")
    print(f"  {'stop rule':<14}{'kept the double':>18}{'avg outcome on those':>24}")
    for rule in ("STOP20", "STOP30", "TRAIL25", "TRAIL30"):
        outs = [simulate(r["cs"], r["i"], rule) for r in would_double]
        outs = [o for o in outs if o]
        kept = sum(1 for o in outs if o[0] >= 1.0) / len(outs)
        print(f"  {rule:<14}{kept*100:17.0f}%{statistics.mean(o[0] for o in outs)*100:23.0f}%")

    print("\n  CAVEATS: monthly closes, so stops fill at month-end — a real gap-down fills worse.")
    print("  No costs, and stop rules trade more. Position-level only: if positions are")
    print("  CORRELATED they stop out together, which is precisely what happened in July.")


if __name__ == "__main__":
    main()
