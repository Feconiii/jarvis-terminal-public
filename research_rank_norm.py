"""RANK NORMALISATION — restore resolution at the top without buying beta.

research_resolution.py established the defect: `factors/momentum.py::_to_score` maps a raw value
onto 0-100 with a CLIPPED LINEAR ramp, so 20.3% of the universe is pinned at 100 on the 12-1 sub,
rank 20 sits 0.180 points above rank 21, and only 20% of the top 20 survive a month. The ranking
as a whole is stable (rho +0.80); it is only the top slice -- the slice that becomes the book --
that is decided by rounding.

The obvious fix, widening the caps, was TESTED AND REJECTED on 2026-08-12: it lifted return but
took beta 1.30 -> 2.03 and maxDD -11.9% -> -19.4%, because a wider ramp pays MORE for extreme
returns and extreme returns are volatility. CLAUDE.md records the open question exactly:
"a rank-preserving fix that does not raise beta is untested." This is that test.

THE CHANGE: replace the clipped linear ramp with the name's CROSS-SECTIONAL PERCENTILE among
everything scored that month. Same six sub-factors, same equal average, same universe, same
dates. The only difference is the value -> score map.

Why this should not buy beta, stated before measuring so it can be wrong: a percentile cares
only about ORDER. The name that returned +689% and the name that returned +51% are still ranked
1 and 2 -- but they now score 100 and 99.9 instead of 100 and 100. Widening the caps pays more
for being extreme; ranking pays nothing for it. If beta rises anyway, the hypothesis is dead.

    python research_rank_norm.py            # top 20
    python research_rank_norm.py 10 20 50
"""
from __future__ import annotations

import statistics
import sys

from backtest_factor_quintiles import etf_for, to_score
from backtest_lowvol import TRADING_DAYS, idx, quintile_stats
from research_construction import COST, START, load, run, sel_raw, w_equal

TOP_N = 20


def raw_subs(cc, i, etf_closes, ei):
    """The six momentum inputs, UNSCORED. Mirrors factors/momentum.py::score exactly."""
    if i < 62:
        return None

    def ret(a, b=0):
        try:
            x = cc[i - b] if b <= i else cc[0]
            y = cc[i - a] if a <= i else cc[0]
            return (x / y - 1) if y and y > 0 else None
        except Exception:
            return None

    r12_1 = ret(252, 21) if i >= 252 else ret(i, 21)
    r6, r3, r3p = ret(126), ret(63), ret(126, 63)
    accel = (r3 - r3p) if (r3 is not None and r3p is not None) else None
    win = [c for c in cc[max(0, i - 251): i + 1] if c]
    hi52 = max(win) if win else None
    prox = (cc[i] / hi52) if (hi52 and hi52 > 0 and cc[i]) else None
    rel = None
    if etf_closes is not None and ei is not None and ei >= 126 and r6 is not None:
        a, b = etf_closes[ei], etf_closes[ei - 126]
        if b and b > 0:
            rel = r6 - (a / b - 1)
    return {"r12_1": r12_1, "r6": r6, "r3": r3, "accel": accel, "prox": prox, "rel": rel}


SUBS = (("r12_1", -.30, .50), ("r6", -.20, .40), ("r3", -.15, .30),
        ("accel", -.15, .20), ("prox", .70, 1.0), ("rel", -.15, .20))


def build_panel_both(sectors, series, fh):
    """Same panel as research_construction, but carrying BOTH score maps for momentum."""
    spy_ds, spy_cs = series["SPY"]
    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= START]

    panel = []
    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        raws = []
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            es = series.get(etf_for(sectors.get(tk, "")))
            s = raw_subs(cc, i, es[1] if es else None, idx(es[0], d0) if es else None)
            if s is None:
                continue
            raws.append({"tk": tk, "sector": sectors.get(tk, "Unknown"), "subs": s,
                         "fwd": cc[j] / cc[i] - 1, "vol": None})
        if len(raws) < 200:
            continue
        # percentile of each sub across THIS month's cross-section (ties share the mean rank)
        pct = {}
        for nm, _lo, _hi in SUBS:
            vals = sorted((r["subs"][nm], r["tk"]) for r in raws if r["subs"][nm] is not None)
            m = len(vals)
            for k, (_v, tk) in enumerate(vals):
                pct.setdefault(tk, {})[nm] = (k + 0.5) / m * 100
        for r in raws:
            clipped = [to_score(r["subs"][nm], lo, hi) for nm, lo, hi in SUBS]
            ranked = [pct.get(r["tk"], {}).get(nm, 50.0) for nm, _lo, _hi in SUBS]
            r["mom"] = sum(clipped) / len(clipped)          # as shipped
            r["momR"] = sum(ranked) / len(ranked)           # rank-normalised
        panel.append({"d0": d0, "d1": d1, "rows": raws,
                      "spy": spy_cs[idx(spy_ds, d1)] / spy_cs[idx(spy_ds, d0)] - 1})
    return panel


def beta_of(book, spy):
    k = min(len(book), len(spy))
    b, s = book[:k], spy[:k]
    ms = statistics.mean(s)
    var = sum((x - ms) ** 2 for x in s)
    if not var:
        return float("nan")
    mb = statistics.mean(b)
    return sum((x - mb) * (y - ms) for x, y in zip(b, s)) / var


def resolution(panel, key):
    g, drift = [], []
    for per in panel:
        v = sorted((r[key] for r in per["rows"]), reverse=True)
        if len(v) > 60:
            g.append(v[19] - v[39])
    for a, b in zip(panel, panel[1:]):
        pa = {r["tk"]: r[key] for r in a["rows"]}
        pb = {r["tk"]: r[key] for r in b["rows"]}
        drift += [abs(pb[t] - pa[t]) for t in set(pa) & set(pb)]
    return statistics.mean(g), statistics.mean(drift)


def persistence(panel, key, n):
    keep = []
    for a, b in zip(panel, panel[1:]):
        pa = {r["tk"]: r[key] for r in a["rows"]}
        pb = {r["tk"]: r[key] for r in b["rows"]}
        ta = [t for t, _ in sorted(pa.items(), key=lambda x: -x[1])[:n]]
        b20 = {t for t, _ in sorted(pb.items(), key=lambda x: -x[1])[:n]}
        live = [t for t in ta if t in pb]
        if live:
            keep.append(sum(1 for t in live if t in b20) / len(live))
    return statistics.mean(keep)


def main(n):
    sectors, series, fh = load()
    panel = build_panel_both(sectors, series, fh)
    spy = [p["spy"] for p in panel]
    spy_mean = statistics.mean(spy)
    print(f"\n{'#'*112}")
    print(f"####  TOP-{n}   {panel[0]['d0']} -> {panel[-1]['d1']}   {len(panel)} months   "
          f"SPY {spy_mean*100:+.2f}%/mo   cost {COST}bp/side")
    print(f"{'#'*112}")

    print(f"\nDOES RANKING RESTORE RESOLUTION?")
    print("=" * 112)
    print(f"{'score map':<26}{'gap r20-r40':>13}{'monthly drift':>15}{'drift/gap':>11}"
          f"{'top-N survives':>16}")
    for key, kn in (("mom", "clipped (as shipped)"), ("momR", "rank-normalised")):
        g, d = resolution(panel, key)
        print(f"{kn:<26}{g:13.3f}{d:15.2f}{d/g:11.1f}x{persistence(panel, key, n)*100:15.0f}%")
    print("\n  drift/gap under 1.0 means a month of ordinary score movement is SMALLER than the")
    print("  distance between rank 20 and rank 40 — i.e. the book's membership is decided by the")
    print("  signal rather than by noise. Above 1.0 it is decided by noise.")

    print(f"\n\nWHAT IT DOES TO THE BOOK")
    print("=" * 112)
    hdr = (f"{'variant':<34}{'gross':>7}{'net':>8}{'maxDD':>8}{'sd/mo':>8}{'beta':>7}"
           f"{'Shrp':>7}{'nShrp':>7}{'vs SPY':>9}{'turn':>7}")
    print(hdr)
    books = {}
    for key, kn in (("mom", "clipped (as shipped)"), ("momR", "rank-normalised")):
        for bm, bn in ((None, ""), (2.0, " + buffer 2N")):
            r, t, c = run(panel, sel_raw, w_equal, n, key=key, buffer_mult=bm)
            books[kn + bn] = r
            mean, sd, wst, dd, cum, shp = quintile_stats(r)
            to = statistics.mean(t)
            net = mean - 2 * to * COST / 10000
            print(f"{kn+bn:<34}{mean*100:6.2f}%{net*100:7.2f}%{dd*100:7.1f}%{sd*100:7.1f}%"
                  f"{beta_of(r, spy):7.2f}{shp:7.2f}{net/(sd or 1e-9)*(12**0.5):7.2f}"
                  f"{(net-spy_mean)*100:+8.2f}%{to*100:6.0f}%")
    mean, sd, *_ = quintile_stats(spy)
    print(f"{'SPY':<34}{spy_mean*100:6.2f}%{spy_mean*100:7.2f}%"
          f"{quintile_stats(spy)[3]*100:7.1f}%{sd*100:7.1f}%{1.00:7.2f}"
          f"{quintile_stats(spy)[5]:7.2f}{quintile_stats(spy)[5]:7.2f}{0.0:+8.2f}%{0:6.0f}%")

    print("\n  paired t, same months (the tape cancels out):")
    base = books["clipped (as shipped)"]
    for k in ("rank-normalised", "clipped (as shipped) + buffer 2N", "rank-normalised + buffer 2N"):
        d = [x - y for x, y in zip(books[k], base)]
        m, s = statistics.mean(d), statistics.pstdev(d) or 1e-9
        t = m / (s / len(d) ** 0.5)
        tag = "BETTER" if t >= 2 else ("WORSE" if t <= -2 else "indistinguishable")
        print(f"    {k:<36} vs as-shipped  {m*100:+7.2f}%/mo  t={t:+5.2f}  {tag}")

    print("\n  THE BETA TEST (the 2026-08-12 rejection widened the caps and took beta 1.30 -> 2.03):")
    print(f"    as-shipped beta      {beta_of(books['clipped (as shipped)'], spy):.2f}")
    print(f"    rank-normalised beta {beta_of(books['rank-normalised'], spy):.2f}")


if __name__ == "__main__":
    for _n in ([int(x) for x in sys.argv[1:] if x.isdigit()] or [TOP_N]):
        main(_n)
