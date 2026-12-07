"""What actually precedes a 3x? — reverse-engineering multibaggers from our own data.

Why (the owner, 2026-08-13): *"how do you discover 2x 3x baggers like Nebius, SanDisk, Rocket Lab,
CoreWeave — go back in time, see who was paying attention, reverse-engineer it."*

Stories about winners are free and worthless: every one of those names is remembered BECAUSE it
worked. This measures the thing a story cannot — the **base rate**, and the **conditional** base
rate given what was observable BEFORE the move. Two numbers matter and they must be shown
together, because the book runs 10-15 names on margin:

    P(tripled within 36 months | setup)      the prize
    P(halved within 36 months | same setup)  the price of admission

A setup that doubles your 3x odds while tripling your 50%-drawdown odds is not an edge for him;
it is a faster way to a margin call. That asymmetry is the whole output of this file.

METHOD
  - Monthly panel from cache/research_history.db (research_history_fetch.py), decades deep.
  - Every feature is computed from data STRICTLY at or before the observation month.
  - Outcomes look 36 months forward. PEAK-based ("did it ever triple") is reported next to
    END-based ("was it still tripled at month 36") — the gap between them IS round-trip risk.
  - Observations are sampled QUARTERLY to cut the overlap that makes rolling windows look far
    more significant than they are. Overlap remains; treat t-stats as generous.

THE CAVEAT THAT GOVERNS EVERY NUMBER HERE
  SURVIVORSHIP. The panel is built from tickers that EXIST TODAY. Companies that went to zero,
  got acquired at a loss, or were delisted are simply absent. So every P(3x) here is too high and
  every P(halve) too low, in unknown measure. What survives this bias is the COMPARISON BETWEEN
  BUCKETS — all buckets are drawn from the same survivor pool. Read the columns against each
  other, never as absolute odds on a real trade.

    python research_multibaggers.py
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RDB = ROOT / "cache" / "research_history.db"
LIVE = ROOT / "cache" / "jarvis.db"

LOOKBACK = 36        # months of history required before an observation
FORWARD = 36         # months of forward window
STEP = 3             # sample quarterly to reduce overlapping-window inflation
TRIPLE = 3.0
HALVE = 0.5


# ── panel ────────────────────────────────────────────────────────────────────────────────────

def load_panel():
    conn = sqlite3.connect(RDB)
    series, cur, ds, cs = {}, None, [], []
    for tk, d, c in conn.execute("SELECT ticker,date,close FROM monthly_prices ORDER BY ticker,date"):
        if tk != cur:
            if cur and len(ds) >= LOOKBACK + FORWARD:
                series[cur] = (ds, cs)
            cur, ds, cs = tk, [], []
        ds.append(d); cs.append(c)
    if cur and len(ds) >= LOOKBACK + FORWARD:
        series[cur] = (ds, cs)
    conn.close()
    return series


def features(cs, i):
    """Backward-looking only. Returns None if anything needed is missing."""
    p = cs[i]
    if not p or p <= 0:
        return None
    win36 = [x for x in cs[i - LOOKBACK:i + 1] if x and x > 0]
    win12 = [x for x in cs[i - 12:i + 1] if x and x > 0]
    if len(win36) < LOOKBACK - 2 or len(win12) < 11:
        return None
    p12, p36 = cs[i - 12], cs[i - LOOKBACK]
    if not p12 or not p36 or p12 <= 0 or p36 <= 0:
        return None
    rets = []
    for k in range(i - 11, i + 1):
        a, b = cs[k], cs[k - 1]
        if a and b and a > 0 and b > 0:
            rets.append(math.log(a / b))
    if len(rets) < 8:
        return None
    hi36, lo12, hi12 = max(win36), min(win12), max(win12)
    return {
        "ret_12m":     p / p12 - 1,
        "ret_36m":     p / p36 - 1,
        "dd_from_hi":  p / hi36 - 1,                       # 0 = at 3y high, -0.6 = 60% below it
        "above_12m_lo": p / lo12 - 1,                      # how far off the 12m low
        "vol_12m":     statistics.pstdev(rets) * math.sqrt(12),
        "range_12m":   hi12 / lo12 - 1,                    # low = tight base / consolidation
    }


def outcomes(cs, i):
    fwd = [x for x in cs[i + 1:i + 1 + FORWARD] if x and x > 0]
    if len(fwd) < FORWARD - 3:
        return None
    p = cs[i]
    end = cs[i + FORWARD] if (i + FORWARD) < len(cs) else fwd[-1]
    if not end or end <= 0:
        return None
    return {
        "peak_3x": max(fwd) / p >= TRIPLE,
        "end_3x":  end / p >= TRIPLE,
        "peak_2x": max(fwd) / p >= 2.0,
        "halved":  min(fwd) / p <= HALVE,
        "fwd":     end / p - 1,
    }


def build_observations(series):
    obs = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - FORWARD, STEP):
            f = features(cs, i)
            if f is None:
                continue
            o = outcomes(cs, i)
            if o is None:
                continue
            obs.append({"tk": tk, "date": ds[i], **f, **o})
    return obs


# ── reporting ────────────────────────────────────────────────────────────────────────────────

def pct(x):
    return f"{x*100:5.1f}%"


def bucket_table(obs, key, label, n_buckets=5, reverse=False):
    vals = sorted(obs, key=lambda o: o[key], reverse=reverse)
    n = len(vals) // n_buckets
    print(f"\n  {label}")
    print(f"    {'bucket':<26}{'n':>7}{'P(3x)':>8}{'P(2x)':>8}{'P(-50%)':>9}"
          f"{'3x:halve':>10}{'med fwd':>9}")
    rows = []
    for b in range(n_buckets):
        lo = b * n
        hi = (b + 1) * n if b < n_buckets - 1 else len(vals)
        g = vals[lo:hi]
        if not g:
            continue
        p3 = sum(1 for o in g if o["peak_3x"]) / len(g)
        p2 = sum(1 for o in g if o["peak_2x"]) / len(g)
        ph = sum(1 for o in g if o["halved"]) / len(g)
        med = statistics.median(o["fwd"] for o in g)
        rng = f"{g[0][key]:+.2f} to {g[-1][key]:+.2f}"
        ratio = (p3 / ph) if ph > 0 else float("inf")
        print(f"    {rng:<26}{len(g):>7}{pct(p3):>8}{pct(p2):>8}{pct(ph):>9}"
              f"{ratio:>10.2f}{pct(med):>9}")
        rows.append((rng, p3, ph, ratio))
    return rows


def main():
    if not RDB.exists():
        raise SystemExit("run research_history_fetch.py first")
    series = load_panel()
    obs = build_observations(series)
    if not obs:
        raise SystemExit("no observations built — is the panel populated?")

    dates = sorted(o["date"] for o in obs)
    p3 = sum(1 for o in obs if o["peak_3x"]) / len(obs)
    pe3 = sum(1 for o in obs if o["end_3x"]) / len(obs)
    p2 = sum(1 for o in obs if o["peak_2x"]) / len(obs)
    ph = sum(1 for o in obs if o["halved"]) / len(obs)

    print("=" * 86)
    print("0. THE BASE RATE — what a dart throw gets you over 36 months")
    print("=" * 86)
    print(f"  {len(obs):,} quarterly observations · {len(set(o['tk'] for o in obs)):,} tickers "
          f"· {dates[0]} -> {dates[-1]}")
    print(f"\n  P(EVER tripled within 36m)          {pct(p3)}")
    print(f"  P(still tripled AT month 36)        {pct(pe3)}   <-- the gap is round-trip risk")
    print(f"  P(EVER doubled within 36m)          {pct(p2)}")
    print(f"  P(EVER halved within 36m)           {pct(ph)}")
    print(f"\n  So the average name tripled about 1 time in {1/p3:.0f} — and of those that got")
    print(f"  there, {(1-pe3/p3)*100:.0f}% had given it back by month 36. Finding it is not the hard part.")

    print()
    print("=" * 86)
    print("1. WHAT PRECEDES A 3x — each feature bucketed, prize AND price shown together")
    print("=" * 86)
    print("  Read across: a bucket is only interesting if P(3x) rises FASTER than P(-50%).")
    bucket_table(obs, "ret_12m", "TRAILING 12-MONTH RETURN (his hypothesis: winners keep winning)")
    bucket_table(obs, "dd_from_hi", "DEPTH BELOW THE 3-YEAR HIGH (the literature's claim)")
    bucket_table(obs, "vol_12m", "REALISED VOLATILITY (12m, annualised)")
    bucket_table(obs, "range_12m", "12-MONTH PRICE RANGE (low = a tight base / long consolidation)")
    bucket_table(obs, "ret_36m", "TRAILING 36-MONTH RETURN (long-term reversal)")
    bucket_table(obs, "above_12m_lo", "DISTANCE ABOVE THE 12-MONTH LOW")

    # ── stability across eras: a finding that lives in one decade is a story ──────────────
    print()
    print("=" * 86)
    print("2. DOES IT HOLD IN EVERY ERA? (a result that lives in one decade is a story)")
    print("=" * 86)
    eras = [("pre-2000", "0000", "2000"), ("2000-2009", "2000", "2010"),
            ("2010-2019", "2010", "2020"), ("2020+", "2020", "9999")]
    print(f"    {'era':<12}{'n':>8}{'base P(3x)':>12}{'deep-dd P(3x)':>15}{'hi-mom P(3x)':>14}")
    for lbl, a, b in eras:
        g = [o for o in obs if a <= o["date"][:4] < b]
        if len(g) < 200:
            print(f"    {lbl:<12}{len(g):>8}   too thin to report")
            continue
        base = sum(1 for o in g if o["peak_3x"]) / len(g)
        deep = sorted(g, key=lambda o: o["dd_from_hi"])[:max(1, len(g) // 5)]
        himo = sorted(g, key=lambda o: -o["ret_12m"])[:max(1, len(g) // 5)]
        pd_ = sum(1 for o in deep if o["peak_3x"]) / len(deep)
        pm_ = sum(1 for o in himo if o["peak_3x"]) / len(himo)
        print(f"    {lbl:<12}{len(g):>8}{pct(base):>12}{pct(pd_):>15}{pct(pm_):>14}")

    # ── the combination he actually needs: 3x odds per unit of halving risk ───────────────
    print()
    print("=" * 86)
    print("3. COMBINED SETUPS — ranked by 3x-per-unit-of-halving-risk, not by 3x alone")
    print("=" * 86)
    med_vol = statistics.median(o["vol_12m"] for o in obs)
    setups = {
        "his hypothesis: top-20% 12m momentum":
            lambda o: o["ret_12m"] >= q(obs, "ret_12m", 0.80),
        "deep drawdown (bottom-20% vs 3y high)":
            lambda o: o["dd_from_hi"] <= q(obs, "dd_from_hi", 0.20),
        "tight base (bottom-20% 12m range)":
            lambda o: o["range_12m"] <= q(obs, "range_12m", 0.20),
        "deep drawdown + tight base":
            lambda o: (o["dd_from_hi"] <= q(obs, "dd_from_hi", 0.20)
                       and o["range_12m"] <= q(obs, "range_12m", 0.40)),
        "deep drawdown + BELOW-median volatility":
            lambda o: (o["dd_from_hi"] <= q(obs, "dd_from_hi", 0.20)
                       and o["vol_12m"] <= med_vol),
        "high momentum + high volatility (the lottery trade)":
            lambda o: (o["ret_12m"] >= q(obs, "ret_12m", 0.80)
                       and o["vol_12m"] >= q(obs, "vol_12m", 0.80)),
        "recovering: 12m return positive BUT still 40%+ below 3y high":
            lambda o: o["ret_12m"] > 0 and o["dd_from_hi"] <= -0.40,
    }
    print(f"    {'setup':<52}{'n':>7}{'P(3x)':>8}{'P(-50%)':>9}{'ratio':>7}")
    scored = []
    for name, fn in setups.items():
        g = [o for o in obs if fn(o)]
        if len(g) < 100:
            print(f"    {name:<52}{len(g):>7}   too thin")
            continue
        a = sum(1 for o in g if o["peak_3x"]) / len(g)
        b = sum(1 for o in g if o["halved"]) / len(g)
        r = a / b if b else float("inf")
        scored.append((r, name, len(g), a, b))
    for r, name, n, a, b in sorted(scored, reverse=True):
        print(f"    {name:<52}{n:>7}{pct(a):>8}{pct(b):>9}{r:>7.2f}")
    print(f"\n    baseline for comparison{'':<29}{len(obs):>7}{pct(p3):>8}{pct(ph):>9}"
          f"{p3/ph:>7.2f}")

    print()
    print("  CAVEATS: survivorship inflates every P(3x) and deflates every P(-50%) — compare")
    print("  buckets to each other, never treat a level as real odds. Overlapping 36m windows")
    print("  remain despite quarterly sampling. Monthly closes miss intra-month extremes.")


_QCACHE: dict = {}


def q(obs, key, pctl):
    ck = (key, pctl)
    if ck not in _QCACHE:
        v = sorted(o[key] for o in obs)
        _QCACHE[ck] = v[min(len(v) - 1, int(len(v) * pctl))]
    return _QCACHE[ck]


if __name__ == "__main__":
    main()
