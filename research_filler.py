"""FILLER — how much of each factor score is real data, and how much is the number 50?

research_coverage_bias.py found the composite substituting a literal 50 for a MISSING FACTOR.
This looks one level deeper, at the SUB-FACTORS, where the same substitution happens with no
flag at all:

    factors/quality.py   def s(val, lo, hi): if val is None: return 50.0
    factors/growth.py    def s(val, lo, hi): if val is None: return 50.0
    factors/value.py     (same shape)

    return {"score": np.mean(list(sub.values())), ...}      # <- no coverage, no no_data

So a name with 2 of 8 real quality inputs gets a quality score that is six-eighths filler, and
`composite.py` receives a plain float it cannot distinguish from a fully-measured one. That is
.40 of the live weight vector (growth .20 + quality .15 + value .05).

THE REASONING FLAW, stated separately from the bug: "missing = neutral 50" is presented as making
no claim, but in a RANKING it makes a strong one. Pushing an unknown to the median does not leave
it unranked -- it places it ahead of every name genuinely measured as bad, and behind every name
measured as good. That is only unbiased if missingness is random. It is not: thin data tracks
small caps, recent listings and odd filers. So the placeholder systematically lifts the weakest-
covered names out of the bottom of the ranking.

    python research_filler.py
"""
from __future__ import annotations

import statistics
import sys
from collections import Counter

from data.fundamentals import get_fundamentals
from database import get_conn

QUALITY_INPUTS = ["roe", "gross_margin", "debt_to_equity", "cfo_to_ni",
                  "accruals_ratio", "piotroski_score", "altman_z", "current_ratio"]
GROWTH_INPUTS = ["revenue_growth_yoy", "earnings_growth_yoy", "revenue_growth_qoq",
                 "rd_expense", "fcf_yield"]
VALUE_INPUTS = ["pe_ratio", "pb_ratio", "ps_ratio", "ev_ebitda", "fcf_yield", "peg_ratio"]


def main(limit=None):
    with get_conn() as conn:
        tickers = [r["ticker"] for r in conn.execute(
            "SELECT ticker FROM universe ORDER BY ticker").fetchall()]
        held = {r["ticker"] for r in conn.execute(
            "SELECT ticker FROM portfolio_positions").fetchall()}
    if limit:
        tickers = tickers[:limit]

    print(f"reading stored fundamentals for {len(tickers)} names "
          f"({len(held)} of them held)\n")

    stats = {"quality": [], "growth": [], "value": []}
    per_input = {k: Counter() for k in ("quality", "growth", "value")}
    rows = []
    for tk in tickers:
        try:
            fin = get_fundamentals(tk)
        except Exception:
            continue
        if not fin:
            continue
        rec = {"ticker": tk}
        for name, inputs in (("quality", QUALITY_INPUTS), ("growth", GROWTH_INPUTS),
                             ("value", VALUE_INPUTS)):
            have = 0
            for k in inputs:
                v = fin.get(k)
                if v is not None:
                    have += 1
                    per_input[name][k] += 1
            cov = have / len(inputs)
            stats[name].append(cov)
            rec[name] = cov
        rows.append(rec)

    n = len(rows)
    print("=" * 92)
    print("HOW MUCH OF EACH FACTOR IS REAL DATA?")
    print("=" * 92)
    print(f"{'factor':<12}{'weight':>8}{'mean cov':>10}{'median':>9}{'0% real':>10}"
          f"{'<50% real':>11}{'100% real':>11}")
    for name, w in (("growth", .20), ("quality", .15), ("value", .05)):
        v = stats[name]
        print(f"{name:<12}{w:8.2f}{statistics.mean(v)*100:9.1f}%{statistics.median(v)*100:8.1f}%"
              f"{sum(1 for x in v if x == 0)/n*100:9.1f}%"
              f"{sum(1 for x in v if x < 0.5)/n*100:10.1f}%"
              f"{sum(1 for x in v if x == 1)/n*100:10.1f}%")

    print("\n  per-input availability (how many of the {} names have each field):".format(n))
    for name, inputs in (("quality", QUALITY_INPUTS), ("growth", GROWTH_INPUTS),
                         ("value", VALUE_INPUTS)):
        print(f"    {name}:")
        for k in inputs:
            c = per_input[name][k]
            bar = "#" * int(c / n * 40)
            print(f"      {k:<22}{c/n*100:6.1f}%  {bar}")

    print("\n" + "=" * 92)
    print("WHAT THAT MEANS FOR THE SCORE")
    print("=" * 92)
    filler = sum(w * (1 - statistics.mean(stats[nm]))
                 for nm, w in (("growth", .20), ("quality", .15), ("value", .05)))
    print(f"  filler inside growth+quality+value alone: {filler:.3f} of the 1.00 weight vector")
    print(f"  plus the whole-factor placeholders measured by research_coverage_bias: 0.097")
    print(f"  -> roughly {filler+0.097:.2f} of every composite score is the number 50 "
          f"standing in for data.")

    print("\n  the worst-covered names (these are being graded on almost nothing):")
    rows.sort(key=lambda r: (r["quality"] + r["growth"] + r["value"]))
    for r in rows[:15]:
        mark = "  <- HELD" if r["ticker"] in held else ""
        print(f"    {r['ticker']:<8} quality {r['quality']*100:5.1f}%  "
              f"growth {r['growth']*100:5.1f}%  value {r['value']*100:5.1f}%{mark}")

    if held:
        print("\n  HIS BOOK:")
        for r in sorted([x for x in rows if x["ticker"] in held],
                        key=lambda r: (r["quality"] + r["growth"] + r["value"])):
            print(f"    {r['ticker']:<8} quality {r['quality']*100:5.1f}%  "
                  f"growth {r['growth']*100:5.1f}%  value {r['value']*100:5.1f}%")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else None)
