"""Evaluate every candidate in research_search.py's grid — and the same grid on pure noise.

The report is built to make ONE comparison easy: the distribution of t-stats from the real
search against the distribution from an identical search on shuffled returns. If the two look
alike, the search found nothing, however good its best row looks in isolation.

Tests = (157 base features + 91 pairwise interactions) x {raw, sector-neutral} x {1mo, 3mo}.
"""
from __future__ import annotations

import itertools
import math
import pickle
import statistics

import numpy as np

from research_search import CACHE, N_NULL

CORE = ["ret_L252_S21", "ret_L21_S0", "vol63", "volratio21_252", "dd_from_high252",
        "prox_high252", "illiq63", "dollarvol63", "skew126", "maxret21",
        "pct_up126", "trend_r2_126", "beta252", "volume_trend21_126"]
NQ = 5


def zs(v):
    """Cross-sectional standardisation, NaN-safe — so a product of two features is scale-free."""
    m = np.isfinite(v)
    if m.sum() < 20:
        return np.full_like(v, np.nan)
    mu, sd = v[m].mean(), v[m].std()
    if not sd:
        return np.full_like(v, np.nan)
    out = np.full_like(v, np.nan)
    out[m] = (v[m] - mu) / sd
    return out


def prepare(panel, names):
    """Attach interaction columns and the sector-neutral variant of every column, per month."""
    idx = {n: i for i, n in enumerate(names)}
    pairs = list(itertools.combinations([c for c in CORE if c in idx], 2))
    all_names = list(names) + [f"{a}*{b}" for a, b in pairs]
    prepped = []
    for per in panel:
        X = per["X"].astype(np.float64)
        extra = np.column_stack([zs(X[:, idx[a]]) * zs(X[:, idx[b]]) for a, b in pairs]) \
            if pairs else np.empty((X.shape[0], 0))
        Xa = np.hstack([X, extra])
        # sector-neutral: subtract the name's own sector mean that month (Asness/Porter/Stevens)
        secs = np.array(per["sector"])
        Xn = Xa.copy()
        for s in set(secs):
            m = secs == s
            if m.sum() >= 8:
                col_mu = np.nanmean(np.where(np.isfinite(Xa[m]), Xa[m], np.nan), axis=0)
                Xn[m] = Xa[m] - col_mu
        prepped.append({"raw": Xa, "neu": Xn,
                        "fwd1": per["fwd1"], "fwd3": per["fwd3"], "d0": per["d0"]})
    return prepped, all_names


def spreads(prepped, col, transform, horizon):
    """Monthly Q5-Q1 and rank IC for one signal."""
    sp, ics, qmeans = [], [], []
    for per in prepped:
        x = per[transform][:, col]
        y = per[horizon]
        m = np.isfinite(x) & np.isfinite(y)
        if m.sum() < 100:
            continue
        xv, yv = x[m], y[m]
        order = np.argsort(xv)
        n = len(order)
        edges = [int(round(k * n / NQ)) for k in range(NQ + 1)]
        qs = [yv[order[edges[k]:edges[k + 1]]].mean() for k in range(NQ)]
        sp.append(qs[-1] - qs[0])
        qmeans.append(qs)
        rx = np.argsort(np.argsort(xv)).astype(np.float64)
        ry = np.argsort(np.argsort(yv)).astype(np.float64)
        sx, sy = rx.std(), ry.std()
        ics.append(float(((rx - rx.mean()) * (ry - ry.mean())).mean() / (sx * sy))
                   if sx and sy else 0.0)
    if len(sp) < 8:
        return None
    mu = statistics.mean(sp)
    n = len(sp)

    # NEWEY-WEST. A 3-month forward return measured every month OVERLAPS its neighbours by
    # two months, so consecutive observations are mechanically correlated and the plain
    # t-stat is inflated by roughly sqrt(3). Shuffling returns within a month (the null)
    # destroys that correlation, so an uncorrected comparison would hold the real search to
    # a bar built in a world with less autocorrelation than the real one has. Lag = h - 1.
    lag = 2 if horizon == "fwd3" else 0
    a = np.array(sp, dtype=np.float64) - mu
    var = float((a * a).mean())
    for j in range(1, lag + 1):
        if n > j:
            var += 2.0 * (1.0 - j / (lag + 1)) * float((a[j:] * a[:-j]).mean())
    var = max(var, 1e-18)
    t = mu / math.sqrt(var / n)

    qm = np.array(qmeans).mean(axis=0)
    # monotonicity counted IN THE DIRECTION OF THE SPREAD: a perfectly DECREASING ladder is
    # 4/4 consistent, not 0/4. The first draft printed 0/4 for the strongest rows in the
    # table, which reads as "no structure" when it means the opposite.
    up = sum(1 for k in range(NQ - 1) if qm[k + 1] > qm[k])
    mono = up if mu >= 0 else (NQ - 1 - up)
    return {"mean": mu, "t": t, "n": n, "ic": statistics.mean(ics),
            "mono": mono, "q": qm}


def run_grid(prepped, all_names):
    out = []
    for c, nm in enumerate(all_names):
        for tr in ("raw", "neu"):
            for hz in ("fwd1", "fwd3"):
                r = spreads(prepped, c, tr, hz)
                if r:
                    r.update({"name": nm, "transform": tr, "horizon": hz})
                    out.append(r)
    return out


def shuffled(prepped, seed):
    """Same panel, forward returns permuted WITHIN each month: signal destroyed, structure kept."""
    rng = np.random.default_rng(seed)
    out = []
    for per in prepped:
        p = dict(per)
        for h in ("fwd1", "fwd3"):
            v = per[h].copy()
            rng.shuffle(v)
            p[h] = v
        out.append(p)
    return out


def bh_fdr(ts, q=0.10):
    """Benjamini-Hochberg: how many discoveries survive at a 10% false-discovery rate."""
    from math import erfc, sqrt
    ps = sorted((erfc(abs(t) / sqrt(2)), i) for i, t in enumerate(ts))
    m = len(ps)
    k = 0
    for rank, (p, _i) in enumerate(ps, start=1):
        if p <= q * rank / m:
            k = rank
    return k, (ps[k - 1][0] if k else None)


def main():
    with open(CACHE, "rb") as fh:
        blob = pickle.load(fh)
    panel, names = blob["panel"], blob["names"]
    prepped, all_names = prepare(panel, names)
    print(f"panel: {len(panel)} months {panel[0]['d0']} -> {panel[-1]['d0']}, "
          f"{len(all_names)} features")

    real = run_grid(prepped, all_names)
    print(f"TESTS RUN: {len(real)}\n")

    ts = [abs(r["t"]) for r in real]
    print("=" * 100)
    print("THE NULL — the identical search on shuffled returns, where nothing can predict")
    print("=" * 100)
    null_max, null_all, null_over2 = [], [], []
    for s in range(N_NULL):
        nr = run_grid(shuffled(prepped, 1234 + s), all_names)
        nt = [abs(r["t"]) for r in nr]
        null_max.append(max(nt))
        null_over2.append(sum(1 for t in nt if t > 2))
        null_all += nt
        print(f"  shuffle {s+1}: {len(nr)} tests, best |t| = {max(nt):.2f}, "
              f"{sum(1 for t in nt if t > 2)} of them over 2.0")

    bar = float(np.percentile(null_max, 95)) if len(null_max) > 1 else max(null_max)
    print(f"\n  best |t| on noise: mean {statistics.mean(null_max):.2f}, "
          f"max {max(null_max):.2f}")
    print(f"  |t| > 2.0 on noise: {statistics.mean(null_over2):.0f} tests per run "
          f"({statistics.mean(null_over2)/len(real)*100:.1f}%)")
    print(f"  ** EMPIRICAL BAR (95th pct of the best-on-noise): |t| > {bar:.2f} **")

    print("\n" + "=" * 100)
    print("THE REAL SEARCH, AGAINST THAT BAR")
    print("=" * 100)
    over2 = sum(1 for t in ts if t > 2)
    print(f"  {len(real)} tests | |t|>2.0: {over2} real vs "
          f"{statistics.mean(null_over2):.0f} expected on noise "
          f"({over2/max(statistics.mean(null_over2),1e-9):.2f}x)")
    print(f"  best |t| real: {max(ts):.2f}   vs best on noise {max(null_max):.2f}")
    k, pcut = bh_fdr([r["t"] for r in real])
    print(f"  Benjamini-Hochberg at FDR 10%: {k} discoveries"
          + (f" (p <= {pcut:.4f})" if pcut else ""))
    surv = [r for r in real if abs(r["t"]) > bar]
    print(f"  signals clearing the empirical bar: {len(surv)}")

    print(f"\n{'signal':<34}{'trf':>5}{'hz':>6}{'%/mo':>8}{'t':>7}{'IC':>7}{'mono':>6}{'n':>4}")
    print("-" * 100)
    for r in sorted(real, key=lambda r: -abs(r["t"]))[:25]:
        star = "  <-- clears bar" if abs(r["t"]) > bar else ""
        print(f"{r['name']:<34}{r['transform']:>5}{r['horizon']:>6}{r['mean']*100:7.2f}%"
              f"{r['t']:7.2f}{r['ic']:7.3f}{r['mono']:5d}/4{r['n']:4d}{star}")

    print("\n  SANITY CHECK — the incumbent, 12-1 momentum, must appear and behave:")
    for r in real:
        if r["name"] == "ret_L252_S21":
            print(f"    {r['transform']:>4} {r['horizon']:>5}  {r['mean']*100:+6.2f}%/mo  "
                  f"t={r['t']:+5.2f}  IC {r['ic']:+.3f}  mono {r['mono']}/4")

    print("\n  distribution of |t| — real vs noise (if these match, the search found nothing):")
    print(f"    {'pctile':<10}{'real':>9}{'noise':>9}")
    for q in (50, 75, 90, 95, 99, 100):
        print(f"    {q:<10}{np.percentile(ts, q):9.2f}{np.percentile(null_all, q):9.2f}")

    with open("cache/search_results.pkl", "wb") as fh:
        pickle.dump({"real": real, "bar": bar, "null_max": null_max}, fh)
    print("\n  full results -> cache/search_results.pkl")
    return real, bar


if __name__ == "__main__":
    main()
