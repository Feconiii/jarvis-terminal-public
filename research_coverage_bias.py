"""COVERAGE BIAS — is the composite partly ranking on DATA AVAILABILITY, not on data?

`factors/composite.py` builds the score as

    factors[k]   = f_k.get("score", 50)          # missing -> the literal number 50
    raw_composite = sum(factors[k] * weights[k])  # weights ALWAYS sum to 1.0

so a factor with no data for a name is not skipped, it VOTES 50. Meanwhile every backtest
harness in this repo renormalises (`num/den`) over the factors a name actually has. The thing
that has been graded is therefore not the thing that ships.

That matters because RESEARCH_STOCKPICKING §2.1 measured insider (sd 6.2), institutional (9.2)
and sentiment (9.3) as near-inert: they sit at 50 for most of the universe. Whenever a factor
is 50 for name A and real for name B, the two names are being scored by DIFFERENT formulas.

Three questions, in order of how damning a yes would be:
  Q1 how much of the universe is actually scored on placeholders?
  Q2 does the placeholder count correlate with the composite -> is coverage a hidden factor?
  Q3 does renormalising change WHO IS IN THE TOP 20 -- the only 20 numbers that matter here?

    python research_coverage_bias.py
"""
from __future__ import annotations

import sqlite3
import statistics
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"

FACTORS = ["momentum", "value", "quality", "growth", "revisions",
           "short", "insider", "institutional", "sentiment"]
TOP_N = 20


def corr(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    return num / (dx * dy) if dx and dy else None


def main():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    W = cfg["scoring"]["weights"] if "scoring" in cfg and "weights" in cfg.get("scoring", {}) else cfg["weights"]
    print("live weights:", {k: W.get(k) for k in FACTORS}, "\n")

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    d = conn.execute("SELECT MAX(date) FROM factor_scores").fetchone()[0]
    rows = [dict(r) for r in conn.execute("SELECT * FROM factor_scores WHERE date=?", (d,))]
    print(f"score date {d} — {len(rows)} names\n")

    # ---- Q1: how much of the score is a placeholder? -------------------------------------
    print("=" * 92)
    print("Q1  HOW MUCH OF THE UNIVERSE IS SCORED ON A PLACEHOLDER (factor == exactly 50.0)")
    print("=" * 92)
    print(f"{'factor':<16}{'weight':>8}{'at 50.0':>10}{'% of names':>12}{'sd':>8}{'dead weight':>14}")
    pinned = {}
    dead = 0.0
    for f in FACTORS:
        vals = [r.get(f"f_{f}") for r in rows]
        vals = [v for v in vals if v is not None]
        at50 = sum(1 for v in vals if abs(v - 50.0) < 1e-6)
        pct = at50 / len(vals) if vals else 0
        pinned[f] = pct
        w = W.get(f, 0)
        dead += w * pct
        print(f"{f:<16}{w:8.2f}{at50:10d}{pct*100:11.1f}%{statistics.pstdev(vals):8.1f}"
              f"{w*pct:13.3f}")
    print(f"\n  -> {dead:.3f} of the 1.00 weight vector is, on average per name, a CONSTANT 50.")
    print(f"     That fraction of the score carries no information but still shrinks every")
    print(f"     name toward the middle, compressing the spread of the factors that do work.")

    # ---- Q2: is coverage itself acting as a factor? --------------------------------------
    print("\n" + "=" * 92)
    print("Q2  DOES COVERAGE CORRELATE WITH THE SCORE?  (coverage = weight NOT on a placeholder)")
    print("=" * 92)
    cov, comp, renorm = [], [], []
    for r in rows:
        num = den = 0.0
        for f in FACTORS:
            v = r.get(f"f_{f}")
            w = W.get(f, 0)
            if v is None or abs(v - 50.0) < 1e-6:
                continue                      # treat placeholder as "no data"
            num += v * w
            den += w
        c = r.get("composite")
        if c is None:
            continue
        cov.append(den)
        comp.append(c)
        renorm.append((num / den) if den > 0.25 else None)
    print(f"  corr(coverage, composite)      = {corr(cov, comp):+.3f}")
    print(f"  mean coverage                  = {statistics.mean(cov):.3f} of 1.00 weight")
    print(f"  composite sd (as shipped)      = {statistics.pstdev(comp):.2f}")
    rn = [x for x in renorm if x is not None]
    print(f"  composite sd (renormalised)    = {statistics.pstdev(rn):.2f}"
          f"   <- spread recovered: {statistics.pstdev(rn)/statistics.pstdev(comp)-1:+.1%}")

    # ---- Q3: does it change the top 20? --------------------------------------------------
    print("\n" + "=" * 92)
    print(f"Q3  DOES RENORMALISING CHANGE THE TOP {TOP_N}?")
    print("=" * 92)
    scored = []
    for r in rows:
        num = den = 0.0
        for f in FACTORS:
            v = r.get(f"f_{f}")
            w = W.get(f, 0)
            if v is None or abs(v - 50.0) < 1e-6:
                continue
            num += v * w
            den += w
        if den > 0.25 and r.get("composite") is not None:
            scored.append((r["ticker"], r["composite"], num / den, den))
    shipped = sorted(scored, key=lambda x: -x[1])[:TOP_N]
    fixed = sorted(scored, key=lambda x: -x[2])[:TOP_N]
    s_set, f_set = {x[0] for x in shipped}, {x[0] for x in fixed}
    print(f"  overlap: {len(s_set & f_set)} / {TOP_N}")
    print(f"  dropped by the fix : {sorted(s_set - f_set)}")
    print(f"  added   by the fix : {sorted(f_set - s_set)}")
    print(f"\n  {'SHIPPED top 20':<34}{'RENORMALISED top 20':<34}")
    print(f"  {'tkr':<8}{'score':>7}{'cov':>7}   {'':4}{'tkr':<8}{'score':>7}{'cov':>7}")
    for a, b in zip(shipped, fixed):
        print(f"  {a[0]:<8}{a[1]:7.1f}{a[3]:7.2f}   {'':4}{b[0]:<8}{b[2]:7.1f}{b[3]:7.2f}")
    print(f"\n  mean coverage of the SHIPPED top 20      : {statistics.mean([x[3] for x in shipped]):.3f}")
    print(f"  mean coverage of the RENORMALISED top 20 : {statistics.mean([x[3] for x in fixed]):.3f}")
    print(f"  mean coverage of the whole universe      : {statistics.mean(cov):.3f}")


if __name__ == "__main__":
    main()
