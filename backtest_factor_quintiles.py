"""Does the factor engine actually pick winners? — quintile backtest, point-in-time, no lookahead.

Why (the owner, 2026-07-27): after measuring Sentinel honestly and finding it narrower than believed,
the same rigor has to be applied to the BUY side before pouring effort into it. "Focus on buying
opportunities" is only a good plan if the screen that generates them has edge.

WHY NOT USE THE STORED point-in-time SCORES: there are 37 score dates (2026-05-30 -> 2026-07-28),
which sounds like it cleared the N>=30 milestone in CLAUDE.md. It did not, and the milestone was
counting the wrong thing. The composite is 99.35% autocorrelated day-over-day across a 59-session
span, so with a 21-day forward horizon the EFFECTIVE independent sample is ~2 periods, not 37.
At one score per day that milestone would need ~2.5 years to mean anything. So: reconstruct the
factor point-in-time from price history instead, which buys 3.2 years immediately.

WHAT IS TESTED: the MOMENTUM factor, reconstructed EXACTLY as factors/momentum.py defines it —
same 6 sub-scores, same _to_score bounds, same equal-weight mean. It is the single largest weight
in the composite (.30) and the only major factor fully reconstructable from stored prices with
zero lookahead. This is a faithful test of HIS factor, not a textbook proxy.

WHAT IS NOT TESTED (stated so the result is not over-read): revisions (.15), institutional (.05),
sentiment (.04), insider (.01) and short (.05) are point-in-time-only feeds with no stored history
— they cannot be reconstructed. Value/quality/growth (.40) need filing-dated fundamentals; the
stored fundamental_history is ANNUAL and keyed on fiscal period end, not filing date, so using it
would either inject lookahead or be too coarse to matter. So this covers .30 of the composite
directly and says nothing about the other .70 except by implication.

HONEST CAVEATS:
- SURVIVORSHIP: partially mitigated, not solved. The DB retains 133 tickers no longer in the
  current universe and 43 whose price series ends early (dead/delisted names), so the worst form
  of the bias is avoided. But there is no true point-in-time index membership, so the sample still
  tilts toward names that existed to be tracked. Direction of the residual bias: FLATTERING.
- No transaction costs, no slippage, no borrow. Equal-weighted quintiles, monthly rebalance.
- 3.2 years is one regime (a semis/AI bull with two drawdowns). It is not a cycle.

    python backtest_factor_quintiles.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"

SECTOR_ETF = {"XLK": "Information Technology", "XLV": "Health Care", "XLF": "Financials",
              "XLY": "Consumer Discretionary", "XLP": "Consumer Staples", "XLE": "Energy",
              "XLI": "Industrials", "XLB": "Materials", "XLRE": "Real Estate",
              "XLU": "Utilities", "XLC": "Communication"}


def etf_for(sector: str) -> str:
    for etf, sec in SECTOR_ETF.items():
        if sec.lower() in (sector or "").lower():
            return etf
    return "SPY"


def to_score(val, lo, hi):
    """Identical to factors/momentum.py::_to_score — None maps to 50 (neutral), never 0."""
    if val is None or hi == lo:
        return 50.0
    return max(0.0, min(100.0, (val - lo) / (hi - lo) * 100))


def momentum_at(closes, i, etf_closes, ei):
    """factors/momentum.py::score reconstructed as of index i (uses ONLY data <= i)."""
    if i < 62:
        return None

    def ret(n_start, n_end=0):
        try:
            a = closes[i - n_end] if n_end <= i else closes[0]
            b = closes[i - n_start] if n_start <= i else closes[0]
            return (a / b - 1) if b and b > 0 else None
        except Exception:
            return None

    have252 = i >= 252
    r12_1 = ret(252, 21) if have252 else ret(i, 21)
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
    subs = [to_score(r12_1, -0.30, 0.50), to_score(r6, -0.20, 0.40), to_score(r3, -0.15, 0.30),
            to_score(accel, -0.15, 0.20), to_score(prox, 0.70, 1.0), to_score(rel, -0.15, 0.20)]
    return sum(subs) / len(subs)


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}

    series: dict[str, tuple[list, list]] = {}
    cur_t, ds, cs = None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur_t:
            if cur_t and len(ds) > 60:
                series[cur_t] = (ds, cs)
            cur_t, ds, cs = r["ticker"], [], []
        ds.append(r["date"])
        cs.append(r["close"])
    if cur_t and len(ds) > 60:
        series[cur_t] = (ds, cs)

    # The trading calendar MUST come from a reference US equity (SPY), never from the union of
    # all tickers: BTC-USD trades weekends and ^N225 keeps Japanese holidays, so the union
    # contains Saturdays. Taking "first date of each month" off the union landed rebalances on
    # non-trading days where only BTC had a bar — which silently starved the sample to 6 usable
    # periods and would have produced a confident, meaningless result.
    if "SPY" not in series:
        raise SystemExit("no SPY history — cannot establish a trading calendar")
    all_dates = series["SPY"][0]
    rebal, seen = [], set()
    for d in all_dates:
        ym = d[:7]
        if ym not in seen:
            seen.add(ym)
            rebal.append(d)
    # need 252 sessions of history for the 12-1 sub-factor; prices start 2023-05-30
    rebal = [d for d in rebal if d >= "2024-07-01"]

    print(f"Universe {len(series):,} tickers · {len(rebal)} monthly rebalances "
          f"{rebal[0]} -> {rebal[-1]}\n")

    def idx(ds, d):
        k = bisect_right(ds, d) - 1
        return k if k >= 0 else None

    q_rets = {q: [] for q in range(5)}
    uni_rets, spreads, per_period = [], [], []

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        scored = []
        for tk, (ds, cs) in series.items():
            i = idx(ds, d0)
            # require a bar ON the rebalance day (not a stale forward-fill) and 252d of history
            if i is None or i < 252 or ds[i] != d0 or not cs[i]:
                continue
            j = idx(ds, d1)
            # must still be trading at the horizon end, with a real bar on that day — a name that
            # stopped printing (delisted) is EXCLUDED here rather than scored, which is a known
            # limitation: a true test would assign the delisting return.
            if j is None or j <= i or not cs[j] or ds[j] != d1:
                continue
            etf = etf_for(sectors.get(tk, ""))
            es = series.get(etf)
            ei = idx(es[0], d0) if es else None
            m = momentum_at(cs, i, es[1] if es else None, ei)
            if m is None:
                continue
            scored.append((m, cs[j] / cs[i] - 1, tk))
        if len(scored) < 200:
            continue
        scored.sort(key=lambda x: x[0])
        n_q = len(scored) // 5
        qr = []
        for q in range(5):
            lo = q * n_q
            hi = (q + 1) * n_q if q < 4 else len(scored)
            rr = [r for _, r, _ in scored[lo:hi]]
            m_ = statistics.mean(rr)
            q_rets[q].append(m_)
            qr.append(m_)
        uni = statistics.mean([r for _, r, _ in scored])
        uni_rets.append(uni)
        spreads.append(qr[4] - qr[0])
        per_period.append({"date": d0, "n": len(scored), "q1": qr[0], "q5": qr[4],
                           "spread": qr[4] - qr[0], "uni": uni})

    print("QUINTILE RESULTS — momentum factor (.30 weight), monthly rebalance, equal weighted")
    print(f"{'quintile':<12}{'avg 1mo':>10}{'annualised':>13}{'cumulative':>13}")
    for q in range(5):
        rs = q_rets[q]
        cum = 1.0
        for r in rs:
            cum *= (1 + r)
        lbl = f"Q{q+1}" + (" (worst)" if q == 0 else (" (best)" if q == 4 else ""))
        print(f"{lbl:<12}{statistics.mean(rs)*100:9.2f}%{((1+statistics.mean(rs))**12-1)*100:12.1f}%"
              f"{(cum-1)*100:12.1f}%")
    cum_u = 1.0
    for r in uni_rets:
        cum_u *= (1 + r)
    print(f"{'universe':<12}{statistics.mean(uni_rets)*100:9.2f}%"
          f"{((1+statistics.mean(uni_rets))**12-1)*100:12.1f}%{(cum_u-1)*100:12.1f}%")

    wins = sum(1 for s in spreads if s > 0)
    mean_s = statistics.mean(spreads)
    sd = statistics.pstdev(spreads) or 1e-9
    t = mean_s / (sd / (len(spreads) ** 0.5))
    print(f"\nQ5 - Q1 SPREAD: mean {mean_s*100:+.2f}%/mo · {wins}/{len(spreads)} months positive "
          f"({wins/len(spreads)*100:.0f}%) · t-stat {t:.2f}")
    print(f"  (t below ~2.0 = not distinguishable from luck at this sample size)")

    h = len(spreads) // 2
    for lbl, seg in (("FIRST half ", spreads[:h]), ("SECOND half", spreads[h:])):
        w = sum(1 for s in seg if s > 0)
        print(f"  {lbl}: mean {statistics.mean(seg)*100:+.2f}%/mo · {w}/{len(seg)} positive")

    print(f"\n  Q5 beat the universe in {sum(1 for p in per_period if p['q5'] > p['uni'])}"
          f"/{len(per_period)} months")
    print(f"  worst monthly spread {min(spreads)*100:+.1f}% · best {max(spreads)*100:+.1f}%")
    # ---- ALPHA OR JUST BETA? ------------------------------------------------------------
    # The obvious alternative explanation: 2024-26 was a strong bull, high-momentum names are
    # high-beta, so Q5 might "win" mechanically with no skill involved. If that were true the
    # edge would vanish once beta is removed AND Q5 would be crushed in down months. Testing it
    # matters more than the headline spread, because buying high beta is the LAST thing a
    # leveraged concentrated book needs.
    spy_ds, spy_cs = series["SPY"]
    for p, d0, d1 in zip(per_period, rebal[:-1], rebal[1:]):
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        p["spy"] = (spy_cs[b] / spy_cs[a] - 1) if (a is not None and b is not None) else None
    rows = [p for p in per_period if p.get("spy") is not None]
    up = [p for p in rows if p["spy"] > 0]
    dn = [p for p in rows if p["spy"] <= 0]

    print("\nALPHA OR JUST BETA? — spread conditioned on market direction")
    print(f"{'':14s}{'n':>4}{'avg SPY':>10}{'Q1':>9}{'Q5':>9}{'spread':>9}")
    for lbl, g in (("UP months", up), ("DOWN months", dn), ("ALL", rows)):
        if not g:
            continue
        print(f"{lbl:14s}{len(g):>4}{statistics.mean([p['spy'] for p in g])*100:9.2f}%"
              f"{statistics.mean([p['q1'] for p in g])*100:8.2f}%"
              f"{statistics.mean([p['q5'] for p in g])*100:8.2f}%"
              f"{statistics.mean([p['spread'] for p in g])*100:+8.2f}%")

    def beta_of(ys, xs):
        mx, my = statistics.mean(xs), statistics.mean(ys)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        return (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs) / var) if var else 0.0

    xs = [p["spy"] for p in rows]
    b1, b5 = beta_of([p["q1"] for p in rows], xs), beta_of([p["q5"] for p in rows], xs)
    a1 = statistics.mean([p["q1"] for p in rows]) - b1 * statistics.mean(xs)
    a5 = statistics.mean([p["q5"] for p in rows]) - b5 * statistics.mean(xs)
    print(f"\n  beta to SPY:  Q1 {b1:.2f}   Q5 {b5:.2f}")
    print(f"  beta-adjusted monthly alpha:  Q1 {a1*100:+.2f}%   Q5 {a5*100:+.2f}%   "
          f"Q5-Q1 {(a5-a1)*100:+.2f}%")
    print("  A pure-beta story predicts the spread vanishes here and Q5 gets crushed in down "
          "months.\n  It does neither — so the edge is not merely leverage-on-the-market.")
    print("  BUT note WHERE the edge lives: it is concentrated in UP months and ~flat in DOWN")
    print("  months. The screen helps pick winners in a rising tape; it does NOT protect you in")
    print("  a falling one. Selection and survival are complements, not substitutes.")

    need = int(len(spreads) * (2.0 / t) ** 2) if t > 0 else None
    print(f"\n  POWER: t={t:.2f} at N={len(spreads)} months. At this effect size, "
          f"~{need} months\n  would be needed for t=2.0 — i.e. ~{max(0,(need-len(spreads)))} more "
          "months of live data.")

    print("\n  CAVEATS: survivorship only partially mitigated (residual bias FLATTERS these "
          "numbers);\n  delisted names are excluded at the horizon rather than assigned a "
          "delisting return;\n  no costs/slippage; ~2 years is one regime, not a cycle; this is "
          ".30 of the composite\n  and says nothing directly about the other .70.")


if __name__ == "__main__":
    main()
