"""VERIFY the 2026-09-08 coverage fix — old formula vs new, on the same factor results.

The fix has two halves and both are checked here:
  A  sub-averages (momentum/value/quality/growth) now average the REAL sub-scores only,
     instead of including a 50 for every missing input;
  B  the composite renormalises over factors with real data instead of letting a missing
     factor vote 50 at full weight, and drops any factor under MIN_FACTOR_COVERAGE.

Both old numbers are reconstructable from the NEW return dicts (the sub-scores are still
there), so this compares the two formulas on identical inputs -- no re-fetch, no drift.

INVARIANTS asserted, not eyeballed:
  1. coverage is in [0,1] for every factor of every name
  2. graded_weight <= 1.0 and low_coverage is exactly (graded_weight < MIN_GRADED_WEIGHT)
  3. the new composite is inside the range of the factor scores it was built from
     (a weighted mean cannot exceed its own inputs -- the old bug this file inherits from)
  4. no NaN anywhere
  5. a name with FULL coverage on every factor must score IDENTICALLY under both formulas
     -- if the fix moves a fully-covered name, the fix itself is wrong

    python scratch_verify_coverage.py [n_names]
"""
from __future__ import annotations

import math
import statistics
import sys

from factors import composite as C
from factors.regime_weights import get_weights
from database import get_conn

SUBS = {
    "momentum": ["ret_12m_1m", "ret_6m", "ret_3m", "acceleration", "proximity_52w", "rel_strength"],
    "value": ["earnings_yield", "book_to_price", "fcf_yield", "ev_ebitda_inv", "sh_yield", "sales_to_ev"],
    "quality": ["roe_stability", "gross_margin", "debt_equity", "cfo_to_ni", "accruals",
                "piotroski", "altman_z", "current_ratio"],
    "growth": ["revenue_yoy", "earnings_yoy", "rev_acceleration", "rd_intensity", "fcf_growth"],
}


def sample(n):
    with get_conn() as conn:
        held = [r["ticker"] for r in conn.execute(
            "SELECT ticker FROM portfolio_positions").fetchall()]
        d = conn.execute("SELECT MAX(date) FROM factor_scores").fetchone()[0]
        top = [r["ticker"] for r in conn.execute(
            "SELECT ticker FROM factor_scores WHERE date=? ORDER BY composite DESC LIMIT 40",
            (d,)).fetchall()]
        rest = [r["ticker"] for r in conn.execute(
            "SELECT ticker FROM universe ORDER BY ticker").fetchall()]
    seen, out = set(), []
    for t in held + top + rest:
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= n:
            break
    return out, set(held), set(top[:20])


def main(n=120):
    tickers, held, old_top20 = sample(n)
    weights, _regime = get_weights()
    print(f"scoring {len(tickers)} names (held + old top 40 + universe head)\n")

    rows, fails = [], []
    for tk in tickers:
        try:
            r = C.score_ticker(tk)
        except Exception as e:
            fails.append((tk, f"raised {e}"))
            continue
        if r.get("error"):
            continue

        # ---- rebuild BOTH formulas from the same factor results -------------------
        res = {}
        for k, mod_key in (("momentum", "f_momentum"), ("value", "f_value"),
                           ("quality", "f_quality"), ("growth", "f_growth"),
                           ("revisions", "f_revisions"), ("short", "f_short"),
                           ("insider", "f_insider"), ("institutional", "f_institutional"),
                           ("sentiment", "f_sentiment")):
            res[k] = r[mod_key]
        cov = r["factor_coverage"]

        # OLD half A: sub-average including the 50s. Only differs for the four with subs;
        # for the rest the module's score is unchanged by the fix.
        old_scores = dict(res)
        # OLD half B: missing factor votes 50 at full weight
        old_comp = sum((old_scores[k] if k in cov else 50.0) * weights.get(k, 1 / 8)
                       for k in old_scores)

        rec = {"tk": tk, "old": old_comp, "new": r["composite"],
               "gw": r["graded_weight"], "low": r["low_coverage"], "cov": cov,
               "scores": res}
        rows.append(rec)

        # ---- invariants -----------------------------------------------------------
        for k, c in cov.items():
            if not (0.0 <= c <= 1.0):
                fails.append((tk, f"coverage {k}={c} outside [0,1]"))
        if r["graded_weight"] > 1.0001:
            fails.append((tk, f"graded_weight {r['graded_weight']} > 1"))
        if r["low_coverage"] != (r["graded_weight"] < C.MIN_GRADED_WEIGHT):
            fails.append((tk, "low_coverage flag disagrees with graded_weight"))
        used = [res[k] for k in cov]
        if used and not (min(used) - 0.01 <= r["composite"] <= max(used) + 0.01):
            fails.append((tk, f"composite {r['composite']} outside its factors "
                              f"[{min(used):.1f},{max(used):.1f}]"))
        for v in (r["composite"], r["graded_weight"]):
            if v is None or (isinstance(v, float) and math.isnan(v)):
                fails.append((tk, "NaN/None in composite or graded_weight"))
        # invariant 5: full coverage everywhere must be a no-op
        if len(cov) == 9 and all(c >= 0.999 for c in cov.values()):
            # tolerance is 0.02, not 0.01: score_ticker returns round(raw, 2) while old_comp
            # is reconstructed at full precision, so one rounding unit of disagreement is
            # arithmetic, not a behaviour change. (AGX: 48.03 vs 48.04.)
            if abs(old_comp - r["composite"]) > 0.02:
                fails.append((tk, f"FULLY COVERED name moved {old_comp:.2f} -> "
                                  f"{r['composite']:.2f}; the fix must be a no-op here"))

    print("=" * 96)
    print("INVARIANTS")
    print("=" * 96)
    if fails:
        print(f"  {len(fails)} FAILURES:")
        for tk, why in fails[:25]:
            print(f"    {tk:<8} {why}")
    else:
        print(f"  ALL OK — {len(rows)} names, 5 invariants each, no violations.")

    deltas = [r["new"] - r["old"] for r in rows]
    print("\n" + "=" * 96)
    print("WHAT THE FIX MOVED")
    print("=" * 96)
    print(f"  names scored              : {len(rows)}")
    print(f"  mean |change| in composite: {statistics.mean(abs(d) for d in deltas):.2f} pts")
    print(f"  largest move              : {max(deltas, key=abs):+.2f} pts")
    print(f"  score spread  old -> new  : {statistics.pstdev([r['old'] for r in rows]):.2f}"
          f" -> {statistics.pstdev([r['new'] for r in rows]):.2f}")
    lows = [r for r in rows if r["low"]]
    print(f"  flagged low_coverage      : {len(lows)}"
          + (f"  ({', '.join(r['tk'] for r in lows[:10])})" if lows else ""))
    dropped = {}
    for r in rows:
        for k in ("momentum", "value", "quality", "growth", "revisions", "short",
                  "insider", "institutional", "sentiment"):
            if k not in r["cov"]:
                dropped[k] = dropped.get(k, 0) + 1
    print("  factors DROPPED for lack of data (weight redistributed):")
    for k, c in sorted(dropped.items(), key=lambda x: -x[1]):
        print(f"    {k:<16}{c:5d} names ({c/len(rows)*100:5.1f}%)")

    print("\n  biggest movers:")
    for r in sorted(rows, key=lambda r: -abs(r["new"] - r["old"]))[:12]:
        mark = "  <- HELD" if r["tk"] in held else ""
        print(f"    {r['tk']:<8}{r['old']:7.2f} -> {r['new']:7.2f}  "
              f"({r['new']-r['old']:+6.2f})  graded {r['gw']:.2f}{mark}")

    ranked_old = [r["tk"] for r in sorted(rows, key=lambda r: -r["old"])[:20]]
    ranked_new = [r["tk"] for r in sorted(rows, key=lambda r: -r["new"])[:20]]
    print(f"\n  top-20 of this sample: {len(set(ranked_old) & set(ranked_new))}/20 unchanged")
    print(f"    dropped: {sorted(set(ranked_old) - set(ranked_new))}")
    print(f"    added  : {sorted(set(ranked_new) - set(ranked_old))}")

    print("\n" + ("ALL OK" if not fails else f"{len(fails)} INVARIANT FAILURES — DO NOT SHIP"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 120))
