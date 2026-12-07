"""Every factor the stored data can actually test — quintile backtest, point-in-time, no lookahead.

The owner, 2026-07-28: "test on all factors whats the point of using only 3." Correct instinct. This
tests everything testable and — just as important — states plainly which factors CANNOT be tested
and why, because that gap is itself a finding.

DATA REALITY (audited 2026-07-28, not assumed):
  factor         weight  stored history                              testable?
  momentum        .30    daily_prices, 1,638 tkr x 3.2yr             YES — EXACT replication
  growth          .20    fundamental_history (ANNUAL, 2008-2026)     PARTIAL — 3 of 5 sub-factors
  quality         .15    fundamental_history (ANNUAL)                PARTIAL — 3 of 8 sub-factors
  value           .05    needs historical market cap / share count   NO
  revisions       .15    estimate_revisions: 7 dates, ALL 2026-06/07 NO
  institutional   .05    institutional_holdings: 4 report dates      NO
  short           .05    short_volume: 1 date; short_interest: EMPTY NO
  sentiment       .04    news_sentiment: 9 dates, 2026-06/07         NO
  insider         .01    insider_transactions: 7 months              NO (too thin)

So ~.65 of the composite is testable and ~.35 is not, because those five feeds are SNAPSHOT-ONLY
and were never persisted with history. That is worth fixing regardless of what this backtest says:
the terminal has been unable to ever validate a third of its own composite.

FIDELITY: momentum is reconstructed EXACTLY (same 6 subs, same bounds, same mean). Growth and
quality use this file's own sub-factor bounds copied VERBATIM from factors/growth.py and
factors/quality.py, but only for the subs the annual data supports — so they are FAITHFUL ON THE
SUBS TESTED and PARTIAL overall. They are not a literal audit of those factor modules.

NO-LOOKAHEAD: fundamentals are usable only 90 calendar days after fiscal period end (10-Ks land
~60-90d later). fiscal_end is a PERIOD end, not a filing date, so the lag is mandatory.

    python backtest_all_factors.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path

from backtest_factor_quintiles import DB, etf_for, momentum_at

FILING_LAG_DAYS = 90


def s(val, lo, hi, invert=False):
    """Verbatim from factors/quality.py::s — None -> 50 (neutral), never 0."""
    if val is None:
        return 50.0
    norm = max(0.0, min(1.0, (val - lo) / max(hi - lo, 0.001)))
    return (1 - norm) * 100 if invert else norm * 100


def fundamentals_asof(hist: list, d0: str):
    """Most recent TWO annual periods filed on/before d0 (fiscal_end + 90d)."""
    cutoff = (date.fromisoformat(d0) - timedelta(days=FILING_LAG_DAYS)).isoformat()
    usable = [h for h in hist if h["fiscal_end"] <= cutoff]
    if len(usable) < 2:
        return None, None
    return usable[-1], usable[-2]


def growth_at(hist, d0):
    """factors/growth.py subs that ANNUAL data supports: revenue_yoy, earnings_yoy, + an FCF
    margin proxy standing in for fcf_yield (no market cap history). rev_qoq and rd_intensity
    are not reconstructable. Bounds copied verbatim where the sub exists."""
    cur, prv = fundamentals_asof(hist, d0)
    if not cur:
        return None
    rev, prev_rev = cur["revenue"], prv["revenue"]
    ni, prev_ni = cur["net_income"], prv["net_income"]
    rev_yoy = (rev / prev_rev - 1) if (rev and prev_rev and prev_rev > 0) else None
    ni_yoy = (ni / abs(prev_ni) - 1) if (ni is not None and prev_ni and prev_ni != 0) else None
    fcf = (cur["cfo"] - cur["capex"]) if (cur["cfo"] is not None and cur["capex"] is not None) else None
    fcf_margin = (fcf / rev) if (fcf is not None and rev and rev > 0) else None
    subs = [s(rev_yoy, -0.10, 0.40),        # verbatim bounds
            s(ni_yoy, -0.20, 0.60),         # verbatim bounds
            s(fcf_margin, 0, 0.20)]         # proxy for fcf_yield
    return sum(subs) / len(subs)


def quality_at(hist, d0):
    """factors/quality.py subs that ANNUAL data supports: gross_margin, cfo_to_ni, accruals.
    ROE / debt-to-equity / Piotroski / Altman / current_ratio all need a balance sheet, which
    fundamental_history does not store. Bounds copied verbatim."""
    cur, _ = fundamentals_asof(hist, d0)
    if not cur:
        return None
    rev, gp, ni, cfo = cur["revenue"], cur["gross_profit"], cur["net_income"], cur["cfo"]
    gross_m = (gp / rev) if (gp is not None and rev and rev > 0) else None
    cfo_ni = (cfo / ni) if (cfo is not None and ni and ni != 0) else None
    accruals = ((ni - cfo) / rev) if (ni is not None and cfo is not None and rev and rev > 0) else None
    subs = [s(gross_m, 0, 0.60),                    # verbatim
            s(cfo_ni, 0, 3.0),                      # verbatim
            s(accruals, -0.10, 0.10, invert=True)]  # verbatim
    return sum(subs) / len(subs)


def idx(ds, d):
    k = bisect_right(ds, d) - 1
    return k if k >= 0 else None


def report(name, weight, spreads, q_rets, uni_rets, rows, note=""):
    if not spreads:
        print(f"\n{name:14s} (w {weight:.2f})  — insufficient data\n")
        return
    mean_s = statistics.mean(spreads)
    sd = statistics.pstdev(spreads) or 1e-9
    t = mean_s / (sd / len(spreads) ** 0.5)
    wins = sum(1 for x in spreads if x > 0)
    h = len(spreads) // 2
    up = [p for p in rows if p["spy"] > 0]
    dn = [p for p in rows if p["spy"] <= 0]
    xs = [p["spy"] for p in rows]
    mx = statistics.mean(xs)

    def beta(ys):
        my = statistics.mean(ys)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        return (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs) / var) if var else 0.0
    b1, b5 = beta([p["q1"] for p in rows]), beta([p["q5"] for p in rows])
    a1 = statistics.mean([p["q1"] for p in rows]) - b1 * mx
    a5 = statistics.mean([p["q5"] for p in rows]) - b5 * mx
    verdict = ("EDGE (significant)" if t >= 2 else
               ("suggestive, underpowered" if mean_s > 0 and t >= 1 else
                ("no measurable edge" if mean_s > 0 else "WRONG-SIGNED")))
    print(f"\n{name:14s} (w {weight:.2f})   {verdict}")
    print(f"   quintiles %/mo: " + " ".join(f"Q{i+1} {statistics.mean(q_rets[i])*100:5.2f}"
                                            for i in range(5))
          + f"  | universe {statistics.mean(uni_rets)*100:5.2f}")
    print(f"   Q5-Q1 {mean_s*100:+.2f}%/mo · {wins}/{len(spreads)} pos · t={t:.2f}"
          f" · halves {statistics.mean(spreads[:h])*100:+.2f} / {statistics.mean(spreads[h:])*100:+.2f}")
    print(f"   beta Q1 {b1:.2f} Q5 {b5:.2f} · beta-adj alpha Q5 {a5*100:+.2f}%/mo "
          f"(Q1 {a1*100:+.2f}) · UP {statistics.mean([p['spread'] for p in up])*100:+.2f}"
          f" DOWN {statistics.mean([p['spread'] for p in dn])*100:+.2f}" if dn else "")
    if note:
        print(f"   NOTE: {note}")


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
        ds.append(r["date"])
        cs.append(r["close"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs)

    fh: dict[str, list] = {}
    for r in conn.execute("SELECT * FROM fundamental_history ORDER BY ticker, fiscal_end"):
        fh.setdefault(r["ticker"], []).append(dict(r))

    spy_ds, spy_cs = series["SPY"]
    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]
    print(f"Universe {len(series):,} tickers · {len(rebal)} monthly rebalances "
          f"{rebal[0]} -> {rebal[-1]} · fundamentals for {len(fh):,} tickers "
          f"(filing lag {FILING_LAG_DAYS}d)")

    FACTORS = {
        "momentum": (0.30, lambda tk, cc, i, d0: momentum_at(
            cc, i, series.get(etf_for(sectors.get(tk, "")), (None, None))[1],
            idx(series[etf_for(sectors.get(tk, ""))][0], d0) if etf_for(sectors.get(tk, "")) in series else None)),
        "growth*": (0.20, lambda tk, cc, i, d0: growth_at(fh.get(tk, []), d0)),
        "quality*": (0.15, lambda tk, cc, i, d0: quality_at(fh.get(tk, []), d0)),
    }
    acc = {k: {"spreads": [], "q": {i: [] for i in range(5)}, "uni": [], "rows": []}
           for k in list(FACTORS) + ["COMPOSITE*"]}

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        spy_ret = spy_cs[b] / spy_cs[a] - 1
        scored: dict[str, list] = {k: [] for k in acc}
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < 252 or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            fwd = cc[j] / cc[i] - 1
            vals = {}
            for k, (_, fn) in FACTORS.items():
                try:
                    v = fn(tk, cc, i, d0)
                except Exception:
                    v = None
                if v is not None:
                    vals[k] = v
                    scored[k].append((v, fwd))
            if len(vals) == len(FACTORS):
                w = sum(FACTORS[k][0] for k in vals)
                scored["COMPOSITE*"].append((sum(vals[k] * FACTORS[k][0] for k in vals) / w, fwd))
        for k, lst in scored.items():
            if len(lst) < 200:
                continue
            lst.sort(key=lambda x: x[0])
            nq = len(lst) // 5
            qs = []
            for q in range(5):
                lo, hi = q * nq, ((q + 1) * nq if q < 4 else len(lst))
                m = statistics.mean([r for _, r in lst[lo:hi]])
                acc[k]["q"][q].append(m)
                qs.append(m)
            acc[k]["uni"].append(statistics.mean([r for _, r in lst]))
            acc[k]["spreads"].append(qs[4] - qs[0])
            acc[k]["rows"].append({"q1": qs[0], "q5": qs[4], "spread": qs[4] - qs[0], "spy": spy_ret})

    print("\n" + "=" * 92)
    print("PER-FACTOR QUINTILE RESULTS  (* = partial reconstruction, see header)")
    print("=" * 92)
    notes = {"growth*": "3 of 5 sub-factors (rev_qoq, rd_intensity not reconstructable)",
             "quality*": "3 of 8 sub-factors (ROE/D-E/Piotroski/Altman/current_ratio need a balance sheet)",
             "COMPOSITE*": "momentum+growth+quality reweighted to 1.0 — covers .65 of the real composite"}
    for k in list(FACTORS) + ["COMPOSITE*"]:
        w = FACTORS[k][0] if k in FACTORS else 0.65
        report(k, w, acc[k]["spreads"], acc[k]["q"], acc[k]["uni"], acc[k]["rows"], notes.get(k, ""))

    print("\n" + "=" * 92)
    print("NOT TESTABLE — no stored history (this is the real finding):")
    print("  revisions (.15) · institutional (.05) · short (.05) · sentiment (.04) · insider (.01)")
    print("  = .30 of the composite has never been persisted in a form that could EVER validate it.")
    print("  revisions is the second-heaviest factor and one of the two claimed information edges.")
    print("=" * 92)


if __name__ == "__main__":
    main()
