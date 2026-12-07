"""Does his book's own correlation tell him anything — and if so, WHICH kind of thing?

    python -m sentinel.grade_correlation

WHY THIS FILE EXISTS BEFORE THE ALERT DOES. The owner asked for a correlation watch (2026-08-10):
a concentrated book can be many names but few independent bets, and every measurement of 2026-07/08 landed on
correlation as the thing that actually lost money. That makes it a good IDEA. It does not yet
make it a good ALERT, and this project has a rule — nothing new reaches his phone unmeasured —
that exists precisely because FRAGILE felt obviously right too and turned out 93% false.

So this grades the signal first, along the only axis that decides what it may become:

  1. PREDICTIVE — does correlation RISING today precede damage tomorrow? If yes, it can warn.
     Prior: probably not. The desk playbook says correlation-to-1 is what a selloff IS, not what
     precedes one, and the whole of this codebase's history says the predictive layers are weak.

  2. DESCRIPTIVE — does correlation rising COINCIDE with his diversification actually being gone?
     That needs no forecasting skill at all. "Your 19 positions are currently 1 position" (an example) is a
     fact about today, in the same family as "a stop you set was crossed" and "you report
     tomorrow" — the two alert types that measurably work.

If (1) grades as noise and (2) is strong, the honest product is a STATEMENT OF FACT, not a warning
— and it must be worded so it cannot be mistaken for a forecast.

METHOD, and its one real limitation stated up front: this runs his CURRENT book backwards through
history. He did not hold these names in 2024, so this is "would this measure have been informative
on this book", not a live track record. That is the standard way to evaluate a portfolio measure
and it is honest as long as nobody later quotes it as a track record. It is not one.
"""
from __future__ import annotations

import sqlite3
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
TERMINAL_DB = ROOT / "cache" / "jarvis.db"

WINDOW = 21          # ~1 month of sessions — long enough to be a regime, short enough to move
MIN_NAMES = 6        # below this, "average pairwise correlation" is not a meaningful statistic
HORIZONS = (5, 10, 21)


def _returns(conn, tickers):
    """Aligned daily returns per ticker, on the dates where ALL of them traded."""
    px = {}
    for tk in tickers:
        rows = conn.execute(
            "SELECT date, close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
            "ORDER BY date", (tk,)).fetchall()
        if len(rows) > 250:
            px[tk] = {r[0]: r[1] for r in rows}
    if len(px) < MIN_NAMES:
        return [], {}
    dates = sorted(set.intersection(*(set(v) for v in px.values())))
    rets = {}
    for tk, series in px.items():
        rets[tk] = [None] + [series[dates[i]] / series[dates[i - 1]] - 1
                             for i in range(1, len(dates))]
    return dates, rets


def _corr(a, b):
    n = len(a)
    if n < 5:
        return None
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return None
    cov = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    return cov / (va ** 0.5 * vb ** 0.5)


def rolling_correlation(dates, rets, window=WINDOW):
    """Average pairwise correlation of the book, per date. Also the effective-bets count it
    implies: n / (1 + (n-1)*rho) — 19 names at rho=0.8 is 1.9 bets, which is the whole point."""
    tks = sorted(rets)
    n = len(tks)
    out = []
    for i in range(window, len(dates)):
        cs = []
        for x in range(n):
            for y in range(x + 1, n):
                a = rets[tks[x]][i - window + 1:i + 1]
                b = rets[tks[y]][i - window + 1:i + 1]
                if None in a or None in b:
                    continue
                c = _corr(a, b)
                if c is not None:
                    cs.append(c)
        if not cs:
            continue
        rho = statistics.fmean(cs)
        eff = n / (1 + (n - 1) * rho) if rho > -1 / (n - 1) else float(n)
        out.append({"date": dates[i], "i": i, "rho": rho, "eff_bets": eff})
    return out


def _book_curve(dates, rets):
    """Equal-weight daily return of the book — the thing whose damage we are trying to explain."""
    tks = sorted(rets)
    curve = [None]
    for i in range(1, len(dates)):
        vals = [rets[tk][i] for tk in tks if rets[tk][i] is not None]
        curve.append(statistics.fmean(vals) if vals else None)
    return curve


def _fwd(curve, i, h):
    """Cumulative book return over the next h sessions, and the worst drawdown inside them."""
    seg = [x for x in curve[i + 1:i + 1 + h] if x is not None]
    if len(seg) < max(3, h // 2):
        return None, None
    cum, lo, run = 1.0, 1.0, 1.0
    for x in seg:
        run *= (1 + x)
        cum = run
        lo = min(lo, run)
    return (cum - 1) * 100, (lo - 1) * 100


def main():
    import json
    conn = sqlite3.connect(str(TERMINAL_DB))
    pj = ROOT / "cache" / "portfolio.json"
    book = [s["ticker"] for s in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])]
    dates, rets = _returns(conn, book)
    if not dates:
        print("not enough shared price history to measure the book's correlation")
        return
    print(f"\nBOOK CORRELATION — {len(rets)} of {len(book)} names with usable history "
          f"({dates[0]} -> {dates[-1]}, {len(dates)} sessions, {WINDOW}-day window)")
    print(f"  missing: {', '.join(sorted(set(book) - set(rets))) or 'none'}\n")

    series = rolling_correlation(dates, rets)
    curve = _book_curve(dates, rets)
    rhos = sorted(s["rho"] for s in series)
    p = lambda q: rhos[int(q * (len(rhos) - 1))]
    print(f"  rho: min {rhos[0]:.2f} · p25 {p(.25):.2f} · median {p(.5):.2f} · "
          f"p75 {p(.75):.2f} · p90 {p(.90):.2f} · max {rhos[-1]:.2f}")
    n = len(rets)
    print(f"  that is {n / (1 + (n-1)*p(.5)):.1f} effective bets at the median, "
          f"{n / (1 + (n-1)*p(.90)):.1f} at the 90th percentile\n")

    hi = p(0.90)
    # ---- TEST 1: PREDICTIVE. Does a high-correlation reading precede damage?
    print("  TEST 1 - PREDICTIVE: is forward damage worse after a high-correlation reading?")
    print(f"  {'horizon':>9s}{'n hi':>7s}{'hi fwd':>9s}{'base fwd':>10s}"
          f"{'hi worst':>10s}{'base worst':>12s}   verdict")
    predictive = False
    for h in HORIZONS:
        a_f, a_w, b_f, b_w = [], [], [], []
        for s in series:
            f, w = _fwd(curve, s["i"], h)
            if f is None:
                continue
            (a_f if s["rho"] >= hi else b_f).append(f)
            (a_w if s["rho"] >= hi else b_w).append(w)
        if not a_f or not b_f:
            continue
        dd_gap = statistics.fmean(a_w) - statistics.fmean(b_w)
        ret_gap = statistics.fmean(a_f) - statistics.fmean(b_f)
        # A signal that LEADS DAMAGE must show a worse forward RETURN. Testing the drawdown alone
        # was the first version of this file and it was wrong: high correlation reliably produces a
        # deeper drawdown AND a higher return, because it is a volatility state, not a direction.
        # Grading on drawdown only, a pure vol spike scores as a danger signal — which is how you
        # end up shipping another FRAGILE. Both must point the same way to count.
        ok = dd_gap <= -1.0 and ret_gap < 0
        predictive |= ok
        verdict = ("leads damage" if ok else
                   "just MORE VOLATILE (deeper dips, higher returns)" if dd_gap <= -1.0
                   else "no edge")
        print(f"  {h:>7d}d{len(a_f):>7d}{statistics.fmean(a_f):>8.2f}%"
              f"{statistics.fmean(b_f):>9.2f}%{statistics.fmean(a_w):>9.2f}%"
              f"{statistics.fmean(b_w):>11.2f}%   {verdict}")

    # ---- TEST 2: DESCRIPTIVE. Does high correlation coincide with damage happening NOW?
    print("\n  TEST 2 - DESCRIPTIVE: is the book actually behaving as ONE position when rho is high?")
    same = {"hi": [], "base": []}
    for s in series:
        seg = [x for x in curve[max(0, s["i"] - WINDOW + 1):s["i"] + 1] if x is not None]
        if not seg:
            continue
        run = 1.0
        for x in seg:
            run *= (1 + x)
        same["hi" if s["rho"] >= hi else "base"].append((run - 1) * 100)
    if same["hi"] and same["base"]:
        print(f"    trailing {WINDOW}d book return when rho >= p90: "
              f"{statistics.fmean(same['hi']):+.2f}%   (all other days "
              f"{statistics.fmean(same['base']):+.2f}%)")

    # what a spike would have said, on the dates it fired
    print("\n  the 8 highest-correlation readings on record:")
    for s in sorted(series, key=lambda s: -s["rho"])[:8]:
        f, w = _fwd(curve, s["i"], 10)
        print(f"    {s['date']}  rho {s['rho']:.2f}  ->  {s['eff_bets']:.1f} effective bets"
              + (f"  ·  next 10d {f:+.1f}% (worst {w:+.1f}%)" if f is not None else ""))

    print(f"\n  VERDICT: {'PREDICTIVE - may warn' if predictive else 'NOT PREDICTIVE'}. "
          f"{'' if predictive else 'It cannot forecast damage, so it must never be worded as a warning - '}"
          f"{'' if predictive else 'only as a statement about the book RIGHT NOW.'}")
    print(f"  COVERAGE: {len(rets)}/{len(book)} names had enough shared history. Anything under")
    print("  most of the book is a weak base for a conclusion — say so rather than rounding up.")
    print("  NOTE: current book replayed through history — informative, NOT a track record.\n")


if __name__ == "__main__":
    main()
