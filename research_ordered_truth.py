"""The correction: does buying the wreckage survive ORDERING the outcomes? And does Piotroski?

Why (2026-08-13): research_multibaggers.py reported that deeply-fallen stocks tripled 20% of the
time vs 4.7% for stocks at their highs, and I wrote that up as the headline finding. Then
research_discriminators.py ordered the events — asking which came FIRST, the triple or the 50%
loss — and inside that same fallen cohort the split was 11.8% tripled-first against 22.2%
halved-first. An edge of MINUS 10 points.

That raises a question I have to answer before the earlier report can stand: "ever tripled"
credits names that first fell 60%, wiped out anyone on margin, and recovered years later. If
ordering flips the sign, then the earlier headline was measuring something no leveraged investor
could ever have collected, and I need to say so plainly.

THIS FILE TESTS TWO THINGS
  1. Ordered outcomes across the WHOLE universe by drawdown bucket — is buying the fallen still
     better once "who got there first" is respected, or was that entirely an artifact?
  2. A point-in-time PIOTROSKI-style score rebuilt from SEC annual data. Piotroski (2000) is the
     single most-cited answer to exactly our question — separating winners from losers INSIDE the
     cheap/fallen cohort — and he reported high-score minus low-score of ~23%/yr. If anything
     works in the wreckage, it should be this.

    python research_ordered_truth.py
"""
from __future__ import annotations

import statistics
from pathlib import Path

from research_multibaggers import LOOKBACK, features, load_panel
from research_discriminators import (FORWARD, PRICE_FLOOR, STEP, fundamentals_at,
                                     load_fundamentals, ordered_outcome, rate, safe_div)

ROOT = Path(__file__).resolve().parent


def piotroski_like(cur, prev):
    """A 6-signal Piotroski proxy from what SEC XBRL gives us (he used 9; we lack the balance
    sheet items for leverage/liquidity/dilution). Each is a clean binary the way his are."""
    if not cur or not prev:
        return None
    rev, prev_rev = cur.get("revenue"), prev.get("revenue")
    if not rev or not prev_rev:
        return None
    ni, cfo = cur.get("net_income"), cur.get("cfo")
    score = 0
    score += 1 if (ni or 0) > 0 else 0                                  # profitability
    score += 1 if (cfo or 0) > 0 else 0                                 # cash generation
    score += 1 if (cfo is not None and ni is not None and cfo > ni) else 0   # accrual quality
    om, pom = safe_div(cur.get("op_income"), rev), safe_div(prev.get("op_income"), prev_rev)
    score += 1 if (om is not None and pom is not None and om > pom) else 0   # margin improving
    gm, pgm = safe_div(cur.get("gross_profit"), rev), safe_div(prev.get("gross_profit"), prev_rev)
    score += 1 if (gm is not None and pgm is not None and gm > pgm) else 0   # gross margin improving
    score += 1 if rev > prev_rev else 0                                 # top line growing
    return score


def main():
    series = load_panel()
    funds = load_fundamentals()

    # ── 1. ordered outcomes across the WHOLE universe ────────────────────────────────────
    rows = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - FORWARD, STEP):
            if not cs[i] or cs[i] < PRICE_FLOOR:
                continue
            f = features(cs, i)
            if f is None:
                continue
            lab, months = ordered_outcome(cs, i)
            if lab is None:
                continue
            rows.append({"tk": tk, "date": ds[i], "label": lab,
                         "dd": f["dd_from_hi"], "vol": f["vol_12m"], "r12": f["ret_12m"]})

    n = len(rows)
    w, l = rate(rows, "TRIPLE_FIRST"), rate(rows, "HALVE_FIRST")
    print("=" * 82)
    print("1. THE CORRECTION — ordered outcomes across the whole investable universe")
    print("=" * 82)
    print(f"  {n:,} observations · price >= ${PRICE_FLOOR:.0f} · 36-month windows")
    print(f"  universe baseline: tripled-first {w*100:.1f}% · halved-first {l*100:.1f}% "
          f"· edge {(w-l)*100:+.1f}\n")
    print(f"  {'drawdown bucket':<26}{'n':>8}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    s = sorted(rows, key=lambda o: o["dd"])
    q = len(s) // 5
    for b in range(5):
        lo, hi = b * q, ((b + 1) * q if b < 4 else len(s))
        g = s[lo:hi]
        a, c = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        print(f"  {f'{g[0]['dd']:+.2f} to {g[-1]['dd']:+.2f}':<26}{len(g):>8}"
              f"{a*100:9.1f}%{c*100:11.1f}%{(a-c)*100:+7.1f}")
    print("\n  Compare against the FIRST study, which used 'ever tripled' and reported the")
    print("  deepest bucket at 20.0% vs 4.7% for names at their high.")

    print(f"\n  {'volatility bucket':<26}{'n':>8}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    s = sorted(rows, key=lambda o: o["vol"])
    for b in range(5):
        lo, hi = b * q, ((b + 1) * q if b < 4 else len(s))
        g = s[lo:hi]
        a, c = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        print(f"  {f'{g[0]['vol']:.2f} to {g[-1]['vol']:.2f}':<26}{len(g):>8}"
              f"{a*100:9.1f}%{c*100:11.1f}%{(a-c)*100:+7.1f}")

    print(f"\n  {'12-month return bucket':<26}{'n':>8}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    s = sorted(rows, key=lambda o: o["r12"])
    for b in range(5):
        lo, hi = b * q, ((b + 1) * q if b < 4 else len(s))
        g = s[lo:hi]
        a, c = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        print(f"  {f'{g[0]['r12']:+.2f} to {g[-1]['r12']:+.2f}':<26}{len(g):>8}"
              f"{a*100:9.1f}%{c*100:11.1f}%{(a-c)*100:+7.1f}")

    # ── 2. Piotroski inside the fallen cohort ────────────────────────────────────────────
    print()
    print("=" * 82)
    print("2. PIOTROSKI — the most-cited answer to 'which cheap stock is not a trap'")
    print("=" * 82)
    ph = []
    for tk, (ds, cs) in series.items():
        hist = funds.get(tk)
        if not hist or tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - FORWARD, STEP):
            if not cs[i] or cs[i] < PRICE_FLOOR:
                continue
            f = features(cs, i)
            if f is None:
                continue
            cur, prev = fundamentals_at(hist, ds[i])
            sc = piotroski_like(cur, prev)
            if sc is None:
                continue
            lab, _ = ordered_outcome(cs, i)
            if lab is None:
                continue
            ph.append({"tk": tk, "date": ds[i], "label": lab, "score": sc, "dd": f["dd_from_hi"]})

    if len(ph) < 500:
        print(f"  only {len(ph)} scored observations — too thin.")
        return
    d = sorted(o["date"] for o in ph)
    print(f"  {len(ph):,} observations scored 0-6, point-in-time ({d[0]} -> {d[-1]})\n")
    print(f"  ALL NAMES{'':<18}{'n':>8}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    for sc in range(7):
        g = [o for o in ph if o["score"] == sc]
        if len(g) < 60:
            continue
        a, c = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        print(f"  score {sc}{'':<21}{len(g):>8}{a*100:9.1f}%{c*100:11.1f}%{(a-c)*100:+7.1f}")

    fallen = [o for o in ph if o["dd"] <= -0.32]
    print(f"\n  INSIDE THE FALLEN COHORT (Piotroski's actual use case){'':<1}")
    print(f"  {'':<27}{'n':>8}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    for lo, hi, nm in ((0, 2, "weak (0-2)"), (3, 4, "middling (3-4)"), (5, 6, "strong (5-6)")):
        g = [o for o in fallen if lo <= o["score"] <= hi]
        if len(g) < 60:
            print(f"  {nm:<27}{len(g):>8}   too thin")
            continue
        a, c = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        print(f"  {nm:<27}{len(g):>8}{a*100:9.1f}%{c*100:11.1f}%{(a-c)*100:+7.1f}")

    strong = [o for o in fallen if o["score"] >= 5]
    weak = [o for o in fallen if o["score"] <= 2]
    if len(strong) >= 60 and len(weak) >= 60:
        ds_, dw = (rate(strong, "TRIPLE_FIRST") - rate(strong, "HALVE_FIRST")), \
                  (rate(weak, "TRIPLE_FIRST") - rate(weak, "HALVE_FIRST"))
        print(f"\n  strong minus weak, inside the fallen: {(ds_-dw)*100:+.1f} points of edge")
        print(f"  Piotroski (2000) reported ~23%/yr for high-minus-low on annual returns; this is")
        print(f"  a DIFFERENT statistic (ordered 3x vs -50% over 36m), so it is not a replication")
        print(f"  test — it asks whether his signal helps with the specific risk that ruins HIM.")

    print("\n  CAVEATS: fundamentals only reach ~2019, so this is one regime. 6 of Piotroski's 9")
    print("  signals (we lack balance-sheet leverage, liquidity and dilution). Survivorship still")
    print("  flatters the win side. Annual data hides within-year inflections.")


if __name__ == "__main__":
    main()
