"""SMOOTHING — the fix the resolution diagnosis actually points at.

research_resolution.py: rank 20 stands 3.10 points above rank 40, and a name's score moves 12.79
points in an ordinary month. The book is chosen inside a noise band 4x wider than the distance it
is meant to measure. research_rank_norm.py tried to widen the gap and failed -- ranking barely
moved it (4.1x -> 3.5x) and took beta 1.30 -> 1.88, dying on the same rock as the 2026-08-12
widened-caps rejection.

Widening the gap was the wrong lever. The ratio has a numerator too: SHRINK THE DRIFT.

Averaging a name's score over the last k months attacks the noise directly, is rank-preserving,
and pays nothing extra for being extreme -- so unlike every previous attempt it has no mechanism
by which to raise beta. This project already has precedent that the lever works: regime_engine
smooths ~2 months explicitly "anti-whipsaw", and backtest_regime validated it as cutting whipsaw
~50% at no cost to return.

PRE-REGISTERED KILL CONDITIONS, stated before the numbers so the refusal can't be moved later:
  1. beta must not rise materially above the as-shipped 1.30  (the rock the last two died on)
  2. drift/gap must actually fall -- if smoothing does not reduce the noise band, it does nothing
  3. it must not flip sign across top-10/20/50 (the standard that ruled the composite UNDECIDED)

    python research_smoothing.py 10 20 50
"""
from __future__ import annotations

import statistics
import sys

from backtest_lowvol import quintile_stats
from research_construction import COST, load, run, sel_raw, w_equal
from research_rank_norm import beta_of, build_panel_both, persistence

TOP_N = 20
LAGS = (1, 2, 3, 6)


def add_smoothed(panel):
    """score_k(t) = mean of the name's momentum score over the last k months it appeared."""
    hist: dict[str, list[float]] = {}
    for per in panel:
        for r in per["rows"]:
            h = hist.setdefault(r["tk"], [])
            h.append(r["mom"])
            for k in LAGS:
                w = h[-k:]
                # require the full window: a name with 1 month of history is not "3mo smoothed"
                r[f"mom{k}"] = (sum(w) / len(w)) if len(w) >= k else None
    return panel


SENTINEL = -1e9


def resolution_clean(panel, key):
    """gap(r20,r40) and monthly drift, IGNORING names whose smoothing window isn't full yet.

    The first draft of this let the -1e9 selection sentinel into the drift average and printed a
    drift of 40,664,800 points. Sentinels must never reach a mean.
    """
    gaps, drift = [], []
    for per in panel:
        v = sorted((r[key] for r in per["rows"] if r[key] > SENTINEL / 2), reverse=True)
        if len(v) > 60:
            gaps.append(v[19] - v[39])
    for a, b in zip(panel, panel[1:]):
        pa = {r["tk"]: r[key] for r in a["rows"] if r[key] > SENTINEL / 2}
        pb = {r["tk"]: r[key] for r in b["rows"] if r[key] > SENTINEL / 2}
        drift += [abs(pb[t] - pa[t]) for t in set(pa) & set(pb)]
    return statistics.mean(gaps), statistics.mean(drift)


def main(n):
    sectors, series, fh = load()
    panel = add_smoothed(build_panel_both(sectors, series, fh))
    # a name whose window isn't full yet must not be silently ranked as None
    for per in panel:
        for r in per["rows"]:
            for k in LAGS:
                if r.get(f"mom{k}") is None:
                    r[f"mom{k}"] = -1e9
    spy = [p["spy"] for p in panel]
    spy_mean = statistics.mean(spy)
    base_beta = None

    print(f"\n{'#'*112}")
    print(f"####  TOP-{n}   {panel[0]['d0']} -> {panel[-1]['d1']}   {len(panel)} months   "
          f"SPY {spy_mean*100:+.2f}%/mo   cost {COST}bp/side")
    print(f"{'#'*112}")

    print(f"\nKILL CONDITION 2 — DOES SMOOTHING SHRINK THE NOISE BAND?")
    print("=" * 112)
    print(f"{'score':<24}{'gap r20-r40':>13}{'monthly drift':>15}{'drift/gap':>12}"
          f"{'top-N survives':>16}")
    for k in LAGS:
        g, d = resolution_clean(panel, f"mom{k}")
        print(f"{('momentum, ' + str(k) + 'mo mean'):<24}{g:13.3f}{d:15.2f}{d/g:11.1f}x"
              f"{persistence(panel, f'mom{k}', n)*100:15.0f}%")

    print(f"\n\nWHAT IT DOES TO THE BOOK")
    print("=" * 112)
    print(f"{'variant':<30}{'gross':>7}{'net':>8}{'maxDD':>8}{'sd/mo':>8}{'beta':>7}"
          f"{'Shrp':>7}{'nShrp':>7}{'vs SPY':>9}{'turn':>7}")
    books = {}
    for k in LAGS:
        for bm, bn in ((None, ""), (2.0, " +buf2N")):
            key = f"mom{k}"
            r, t, c = run(panel, sel_raw, w_equal, n, key=key, buffer_mult=bm)
            nm = f"{k}mo mean{bn}"
            books[nm] = r
            mean, sd, wst, dd, cum, shp = quintile_stats(r)
            to = statistics.mean(t)
            net = mean - 2 * to * COST / 10000
            b = beta_of(r, spy)
            if k == 1 and not bn:
                base_beta = b
            print(f"{nm:<30}{mean*100:6.2f}%{net*100:7.2f}%{dd*100:7.1f}%{sd*100:7.1f}%"
                  f"{b:7.2f}{shp:7.2f}{net/(sd or 1e-9)*(12**0.5):7.2f}"
                  f"{(net-spy_mean)*100:+8.2f}%{to*100:6.0f}%")
    sm, ssd, _w, sdd, _c, ssh = quintile_stats(spy)
    print(f"{'SPY':<30}{sm*100:6.2f}%{sm*100:7.2f}%{sdd*100:7.1f}%{ssd*100:7.1f}%"
          f"{1.00:7.2f}{ssh:7.2f}{ssh:7.2f}{0.0:+8.2f}%{0:6.0f}%")

    print(f"\n  paired t vs the as-shipped 1mo book (same months, tape cancels):")
    base = books["1mo mean"]
    for k, v in books.items():
        if k == "1mo mean":
            continue
        d = [x - y for x, y in zip(v, base)]
        m, s = statistics.mean(d), statistics.pstdev(d) or 1e-9
        t = m / (s / len(d) ** 0.5)
        tag = "BETTER" if t >= 2 else ("WORSE" if t <= -2 else "indistinguishable")
        print(f"    {k:<30} {m*100:+7.2f}%/mo  t={t:+5.2f}  {tag}")

    print(f"\n  KILL CONDITION 1 — beta vs the as-shipped {base_beta:.2f}:")
    for k in LAGS:
        b = beta_of(books[f"{k}mo mean"], spy)
        flag = "OK" if b <= base_beta + 0.15 else "FAILS (bought beta, like the last two)"
        print(f"    {k}mo mean beta {b:.2f}   {flag}")


if __name__ == "__main__":
    for _n in ([int(x) for x in sys.argv[1:] if x.isdigit()] or [TOP_N]):
        main(_n)
