"""REGIME WEIGHTS — the engine ships the one thing this project measured and refused.

RESEARCH_STOCKPICKING section 1.5 and 5:
    "Regime-timed factor switch: +0.03%/mo over static. Noise. Rejected."
    AQR (Asness et al.): timing factors is harder than timing the market.

And yet `factors/regime_weights.py` is live and wired into every score: `get_weights()` reads
the CURRENT VIX and rewrites the weight vector. So the terminal refuses factor timing in its
research and performs it in production.

Four separate problems, measured here rather than argued:

  W1 SIZE      how far do the weights actually move? Momentum is the only factor with measured
               evidence (+1.11%/mo, 4/4 monotone). What happens to it when VIX moves?

  W2 CHURN     flipping the VIX regime changes the score with NO change in any underlying data.
               How many names enter and leave the top 20 purely because the VIX crossed a line?

  W3 SPILLOVER config only names momentum/value/quality, but the code renormalises the whole
               vector afterwards, so every UNTOUCHED factor is silently rescaled too.

  W4 SILENT FALLBACK  `except Exception: _weights_cache["val"] = ({}, "Normal")` returns an
               EMPTY dict; `composite.py` then falls back to `weights.get(k, 1/8)`, i.e. EQUAL
               weights for all nine factors. One exception anywhere in the VIX path silently
               replaces the researched weight vector with a flat one, and nothing logs it.

  W5 TIME-INCONSISTENCY  stored `factor_scores` were computed under whatever VIX prevailed that
               day, so a name's grade can move because the market got nervous, not because the
               name changed. That contaminates every month-over-month comparison, including
               `ic_tracker.py` and the 12.79-point monthly drift measured in section 10.

    python research_regime_weights.py
"""
from __future__ import annotations

import copy
import sqlite3
import statistics
from pathlib import Path

from config import SCORING_CFG

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
FACTORS = ["momentum", "value", "quality", "growth", "revisions",
           "short", "insider", "institutional", "sentiment"]
TOP_N = 20


def vector(regime_key=None):
    w = copy.deepcopy(SCORING_CFG["weights"])
    if regime_key:
        for f, v in SCORING_CFG["regime_weights"][regime_key].items():
            w[f] = v
    tot = sum(w.values())
    return {k: v / tot for k, v in w.items()}


def score_with(rows, w):
    """Recompute each name's composite under weight vector w, renormalised over real data."""
    out = {}
    for r in rows:
        num = den = 0.0
        for f in FACTORS:
            v = r.get(f"f_{f}")
            if v is None or abs(v - 50.0) < 1e-6:
                continue
            num += v * w[f]
            den += w[f]
        if den > 0.25:
            out[r["ticker"]] = num / den
    return out


def main():
    base, lo, hi = vector(), vector("low_vol"), vector("high_vol")

    print("=" * 96)
    print("W1  HOW FAR DO THE WEIGHTS MOVE?")
    print("=" * 96)
    print(f"{'factor':<16}{'NORMAL':>10}{'LOW VOL':>10}{'HIGH VOL':>11}{'swing':>10}{'note':>22}")
    for f in FACTORS:
        sw = max(base[f], lo[f], hi[f]) - min(base[f], lo[f], hi[f])
        note = ""
        if f == "momentum":
            note = "the ONLY graded factor"
        elif f == "quality":
            note = "corr +0.25, weak"
        print(f"{f:<16}{base[f]:10.3f}{lo[f]:10.3f}{hi[f]:11.3f}{sw:10.3f}{note:>22}")
    print(f"\n  momentum runs from {hi['momentum']:.3f} (VIX>25) to {lo['momentum']:.3f} "
          f"(VIX<15) — it MORE THAN HALVES.")
    print(f"  quality runs the other way, {lo['quality']:.3f} -> {hi['quality']:.3f}.")
    print(f"  So the engine leans hardest on its ONE evidenced factor exactly when calm, and")
    print(f"  cuts it when the tape is stressed — a bet on factor timing, not on evidence.")

    print("\n" + "=" * 96)
    print("W3  SPILLOVER — factors the config never mentions are rescaled anyway")
    print("=" * 96)
    for lab, key, vec in (("low_vol", "low_vol", lo), ("high_vol", "high_vol", hi)):
        named = set(SCORING_CFG["regime_weights"][key])
        print(f"  {lab}: config names {sorted(named)}")
        for f in FACTORS:
            if f not in named:
                d = (vec[f] / base[f] - 1) * 100
                print(f"      {f:<16}{base[f]:.3f} -> {vec[f]:.3f}  ({d:+.1f}% silently)")

    print("\n" + "=" * 96)
    print("W4  THE SILENT FALLBACK")
    print("=" * 96)
    flat = {f: 1 / 8 for f in FACTORS}
    print("  On ANY exception in the VIX path get_weights() returns ({}, 'Normal'), and")
    print("  composite.py's `weights.get(k, 1/8)` then gives every factor 0.125:")
    print(f"      momentum {base['momentum']:.3f} -> {flat['momentum']:.3f}   "
          f"insider {base['insider']:.3f} -> {flat['insider']:.3f}  (a 12.5x promotion)")
    print("  Nothing logs it. The regime label still reads 'Normal', so the dashboard shows")
    print("  a normal-looking score built from a weight vector nobody chose.")

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    # the LAST FULL universe date -- MAX(date) can be a partial re-score of a few names
    # (an ad-hoc `score_universe(['AAPL',...])` writes a date with 3 rows in it)
    d = conn.execute("""SELECT date FROM factor_scores GROUP BY date
                        HAVING COUNT(*) > 1000 ORDER BY date DESC LIMIT 1""").fetchone()[0]
    rows = [dict(r) for r in conn.execute("SELECT * FROM factor_scores WHERE date=?", (d,))]

    print("\n" + "=" * 96)
    print(f"W2  CHURN — what the VIX alone does to the book ({len(rows)} names, {d})")
    print("=" * 96)
    books = {}
    for lab, w in (("NORMAL", base), ("LOW VOL", lo), ("HIGH VOL", hi), ("FALLBACK 1/8", flat)):
        s = score_with(rows, w)
        books[lab] = [t for t, _ in sorted(s.items(), key=lambda x: -x[1])[:TOP_N]]
    print(f"  {'comparison':<34}{'shared top 20':>16}{'names swapped':>16}")
    for a, b in (("NORMAL", "LOW VOL"), ("NORMAL", "HIGH VOL"), ("LOW VOL", "HIGH VOL"),
                 ("NORMAL", "FALLBACK 1/8")):
        sh = len(set(books[a]) & set(books[b]))
        print(f"  {a + ' vs ' + b:<34}{sh:>13}/20{TOP_N - sh:>16}")
    print(f"\n  LOW VOL -> HIGH VOL swaps "
          f"{TOP_N - len(set(books['LOW VOL']) & set(books['HIGH VOL']))} of 20 names with "
          f"ZERO change in any company's data.")
    print(f"  in: {sorted(set(books['HIGH VOL']) - set(books['LOW VOL']))}")
    print(f"  out: {sorted(set(books['LOW VOL']) - set(books['HIGH VOL']))}")

    print("\n" + "=" * 96)
    print("W5  DID THE VIX ACTUALLY CROSS THE LINES WHILE SCORES WERE BEING STORED?")
    print("=" * 96)
    vix = {r["date"]: r["close"] for r in conn.execute(
        "SELECT date, close FROM daily_prices WHERE ticker='^VIX' ORDER BY date")}
    sdates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM factor_scores ORDER BY date")]
    have = [(d_, vix[d_]) for d_ in sdates if d_ in vix]
    if not have:
        print("  no ^VIX bars aligned with score dates — cannot tell (which is its own problem)")
    else:
        lows = [d_ for d_, v in have if v < 15]
        highs = [d_ for d_, v in have if v > 25]
        norm = [d_ for d_, v in have if 15 <= v <= 25]
        print(f"  {len(have)} score dates with a VIX bar: "
              f"{len(lows)} LOW (<15) · {len(norm)} NORMAL · {len(highs)} HIGH (>25)")
        print(f"  VIX range over the score history: {min(v for _, v in have):.1f} "
              f"to {max(v for _, v in have):.1f}")
        flips = sum(1 for (d1, v1), (d2, v2) in zip(have, have[1:])
                    if (v1 < 15) != (v2 < 15) or (v1 > 25) != (v2 > 25))
        print(f"  regime CHANGED between consecutive score dates {flips} times")
        if flips:
            print(f"  -> the stored score series is NOT computed by one function. Comparing a")
            print(f"     name's grade across those dates compares two different formulas, which")
            print(f"     contaminates ic_tracker.py and part of the 12.79-pt drift in section 10.")
        else:
            print(f"  -> no crossing in this window, so stored history happens to be consistent")
            print(f"     TODAY. It is one VIX print away from not being, and nothing would say so.")


if __name__ == "__main__":
    main()
