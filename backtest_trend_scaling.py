"""Does momentum's SCALING throw away the big trends? — A/B, point-in-time, no lookahead.

Why (the owner, 2026-08-12): "the engine should trend-follow — imagine picking Nebius or SanDisk a
few months ago." Momentum already IS .30 of the composite and is the one factor that measured
real (+1.11%/mo Q5-Q1, 4/4 monotonic). So the question is not "add trend" — it is whether the
way momentum is SCALED discards exactly the names he means. Three suspects, all in
factors/momentum.py:

  1. SATURATION. `_to_score(ret_12m_1m, -0.30, 0.50)` clips at +50%. 320 names (21% of the
     universe) sit pinned at 100 today; MU at +689% scores identically to a name at +51%.
  2. ACCELERATION penalises violent trends. accel = recent-3M minus prior-3M, so a name that
     went +182% then "only" +45% scores 0. NBIS, SNDK, RKLB and MU all score 0 on it right now.
  3. PROXIMITY-52W spans 0.70..1.0, so a routine 30% breather in a high-vol mover scores 0.

VARIANTS TESTED (each reconstructed exactly like backtest_factor_quintiles.py, same 6 raw
sub-values, only the value->score mapping differs):
  CURRENT   as shipped
  WIDE      return ceilings widened (12-1: +150%, 6M: +100%, 3M: +60%, rel: +50%)
  NOACCEL   acceleration sub dropped (mean of the other 5)
  WIDEPROX  52w-high proximity spans 0.50..1.0 instead of 0.70..1.0
  COMBO     WIDE + NOACCEL + WIDEPROX together
  RANK      every sub replaced by its cross-sectional percentile that day (saturation-free by
            construction; the standard fix). Note this abandons the "absolute 0-100" design.
  RANK5     RANK without the acceleration sub

MEASURED TWO WAYS, because they answer different questions:
  - Q5-Q1 quintile spread: does the factor rank the whole cross-section better?
  - TOP-20 concentrated book: what he actually trades. Includes max drawdown, because after
    July the binding constraint is survival, not selection.

CAVEATS INHERITED FROM THE PARENT HARNESS: survivorship only partly mitigated (residual bias
FLATTERS every variant equally, so the A/B comparison is far more trustworthy than the levels);
delisted names excluded at the horizon; no costs or slippage; 2024-26 is one regime, not a cycle.

    python backtest_trend_scaling.py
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

TOP_N = 20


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


def raw_subs(closes, i, etf_closes, ei):
    """The 6 RAW sub-values as of index i (uses ONLY data <= i). Scaling happens later so every
    variant sees identical inputs."""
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
    return {"r12_1": r12_1, "r6": r6, "r3": r3, "accel": accel, "prox": prox, "rel": rel}


# ---- fixed-bound variants -------------------------------------------------------------------
BOUNDS_CURRENT = {"r12_1": (-0.30, 0.50), "r6": (-0.20, 0.40), "r3": (-0.15, 0.30),
                  "accel": (-0.15, 0.20), "prox": (0.70, 1.00), "rel": (-0.15, 0.20)}
BOUNDS_WIDE = {"r12_1": (-0.30, 1.50), "r6": (-0.20, 1.00), "r3": (-0.15, 0.60),
               "accel": (-0.15, 0.20), "prox": (0.70, 1.00), "rel": (-0.15, 0.50)}
BOUNDS_WIDEPROX = dict(BOUNDS_CURRENT, prox=(0.50, 1.00))
BOUNDS_COMBO = dict(BOUNDS_WIDE, prox=(0.50, 1.00))

FIXED_VARIANTS = {
    "CURRENT":  (BOUNDS_CURRENT,  ["r12_1", "r6", "r3", "accel", "prox", "rel"]),
    "WIDE":     (BOUNDS_WIDE,     ["r12_1", "r6", "r3", "accel", "prox", "rel"]),
    "NOACCEL":  (BOUNDS_CURRENT,  ["r12_1", "r6", "r3", "prox", "rel"]),
    "WIDEPROX": (BOUNDS_WIDEPROX, ["r12_1", "r6", "r3", "accel", "prox", "rel"]),
    "COMBO":    (BOUNDS_COMBO,    ["r12_1", "r6", "r3", "prox", "rel"]),
}
RANK_VARIANTS = {
    "RANK":  ["r12_1", "r6", "r3", "accel", "prox", "rel"],
    "RANK5": ["r12_1", "r6", "r3", "prox", "rel"],
}
ALL_VARIANTS = list(FIXED_VARIANTS) + list(RANK_VARIANTS)


def pct_rank(vals):
    """Cross-sectional percentile 0-100 for a list with Nones. None -> 50 (explicit no-view,
    same convention as _to_score)."""
    present = sorted(v for v in vals if v is not None)
    n = len(present)
    if n < 2:
        return [50.0] * len(vals)
    out = []
    for v in vals:
        if v is None:
            out.append(50.0)
        else:
            out.append(100.0 * bisect_right(present, v) / n)
    return out


def max_drawdown(monthly):
    peak, cum, mdd = 1.0, 1.0, 0.0
    for r in monthly:
        cum *= (1 + r)
        peak = max(peak, cum)
        mdd = min(mdd, cum / peak - 1)
    return mdd


def summarise(monthly):
    if not monthly:
        return None
    m = statistics.mean(monthly)
    sd = statistics.pstdev(monthly) or 1e-9
    cum = 1.0
    for r in monthly:
        cum *= (1 + r)
    return {"mean": m, "ann": (1 + m) ** 12 - 1, "cum": cum - 1,
            "sharpe": (m / sd) * (12 ** 0.5), "mdd": max_drawdown(monthly)}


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

    if "SPY" not in series:
        raise SystemExit("no SPY history — cannot establish a trading calendar")
    all_dates = series["SPY"][0]
    rebal, seen = [], set()
    for d in all_dates:
        ym = d[:7]
        if ym not in seen:
            seen.add(ym)
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]

    print(f"Universe {len(series):,} tickers · {len(rebal)} monthly rebalances "
          f"{rebal[0]} -> {rebal[-1]}\n")

    def idx(ds_, d):
        k = bisect_right(ds_, d) - 1
        return k if k >= 0 else None

    q_rets = {v: {q: [] for q in range(5)} for v in ALL_VARIANTS}
    spreads = {v: [] for v in ALL_VARIANTS}
    top_rets = {v: [] for v in ALL_VARIANTS}
    top_names = {v: [] for v in ALL_VARIANTS}
    uni_rets, spy_rets = [], []

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        rows = []
        for tk, (dsx, csx) in series.items():
            i = idx(dsx, d0)
            if i is None or i < 252 or dsx[i] != d0 or not csx[i]:
                continue
            j = idx(dsx, d1)
            if j is None or j <= i or not csx[j] or dsx[j] != d1:
                continue
            etf = etf_for(sectors.get(tk, ""))
            es = series.get(etf)
            ei = idx(es[0], d0) if es else None
            sub = raw_subs(csx, i, es[1] if es else None, ei)
            if sub is None:
                continue
            rows.append({"tk": tk, "sub": sub, "fwd": csx[j] / csx[i] - 1})
        if len(rows) < 200:
            continue

        scores = {v: [] for v in ALL_VARIANTS}
        for name, (bounds, keys) in FIXED_VARIANTS.items():
            for r_ in rows:
                vals = [to_score(r_["sub"][k], *bounds[k]) for k in keys]
                scores[name].append(sum(vals) / len(vals))
        ranked = {k: pct_rank([r_["sub"][k] for r_ in rows])
                  for k in ["r12_1", "r6", "r3", "accel", "prox", "rel"]}
        for name, keys in RANK_VARIANTS.items():
            for ii in range(len(rows)):
                vals = [ranked[k][ii] for k in keys]
                scores[name].append(sum(vals) / len(vals))

        fwd = [r_["fwd"] for r_ in rows]
        uni_rets.append(statistics.mean(fwd))
        sa, sb = idx(series["SPY"][0], d0), idx(series["SPY"][0], d1)
        spy_rets.append(series["SPY"][1][sb] / series["SPY"][1][sa] - 1)

        for v in ALL_VARIANTS:
            order = sorted(range(len(rows)), key=lambda ii: scores[v][ii])
            n_q = len(order) // 5
            qr = []
            for q in range(5):
                lo = q * n_q
                hi = (q + 1) * n_q if q < 4 else len(order)
                m_ = statistics.mean([fwd[ii] for ii in order[lo:hi]])
                q_rets[v][q].append(m_)
                qr.append(m_)
            spreads[v].append(qr[4] - qr[0])
            top = order[-TOP_N:]
            top_rets[v].append(statistics.mean([fwd[ii] for ii in top]))
            top_names[v].append((d0, [rows[ii]["tk"] for ii in reversed(top)]))

    n_per = len(uni_rets)
    print(f"{n_per} usable monthly periods\n")

    print("=" * 78)
    print("A. FULL CROSS-SECTION — quintile spread (does it rank the whole market better?)")
    print("=" * 78)
    print(f"{'variant':<10}{'Q1':>8}{'Q2':>8}{'Q3':>8}{'Q4':>8}{'Q5':>8}"
          f"{'Q5-Q1':>9}{'t':>7}{'mono':>7}")
    for v in ALL_VARIANTS:
        qm = [statistics.mean(q_rets[v][q]) for q in range(5)]
        s = spreads[v]
        mean_s = statistics.mean(s)
        sd = statistics.pstdev(s) or 1e-9
        t = mean_s / (sd / (len(s) ** 0.5))
        mono = sum(1 for k in range(4) if qm[k + 1] > qm[k])
        print(f"{v:<10}" + "".join(f"{x*100:7.2f}%" for x in qm) +
              f"{mean_s*100:+8.2f}%{t:7.2f}{mono:>5}/4")
    print(f"\n  universe mean {statistics.mean(uni_rets)*100:+.2f}%/mo · "
          f"SPY {statistics.mean(spy_rets)*100:+.2f}%/mo")
    print("  mono = how many of the 4 quintile steps go the right way. 4/4 is the credible shape.")

    print()
    print("=" * 78)
    print(f"B. WHAT HE ACTUALLY TRADES — top-{TOP_N} concentrated book, monthly rebalance")
    print("=" * 78)
    print(f"{'variant':<10}{'avg/mo':>9}{'annual':>9}{'cumul':>10}{'Sharpe':>9}{'maxDD':>9}")
    base = None
    for v in ALL_VARIANTS:
        st = summarise(top_rets[v])
        if v == "CURRENT":
            base = st
        print(f"{v:<10}{st['mean']*100:8.2f}%{st['ann']*100:8.1f}%{st['cum']*100:9.1f}%"
              f"{st['sharpe']:9.2f}{st['mdd']*100:8.1f}%")
    st_spy = summarise(spy_rets)
    print(f"{'SPY':<10}{st_spy['mean']*100:8.2f}%{st_spy['ann']*100:8.1f}%"
          f"{st_spy['cum']*100:9.1f}%{st_spy['sharpe']:9.2f}{st_spy['mdd']*100:8.1f}%")

    print("\n  paired test vs CURRENT (same months, so the market is differenced out):")
    for v in ALL_VARIANTS:
        if v == "CURRENT":
            continue
        d = [a - b for a, b in zip(top_rets[v], top_rets["CURRENT"])]
        md = statistics.mean(d)
        sd = statistics.pstdev(d) or 1e-9
        t = md / (sd / (len(d) ** 0.5))
        wins = sum(1 for x in d if x > 0)
        verdict = "BETTER" if t > 2 else ("worse" if t < -2 else "not distinguishable")
        print(f"    {v:<10}{md*100:+7.2f}%/mo  t={t:+5.2f}  {wins:>2}/{len(d)} months  {verdict}")
    print("  t below ~2.0 = indistinguishable from luck at this sample size.")

    print("\n  most recent top-10 picks:")
    for v in ALL_VARIANTS:
        d0, names = top_names[v][-1]
        print(f"    {v:<10}{d0}  {', '.join(names[:10])}")

    print("\n  CAVEATS: survivorship partly mitigated only (FLATTERS every variant equally — the")
    print("  A/B comparison is trustworthy, the absolute levels are not); delisted names excluded")
    print("  at the horizon; no costs or slippage; 2024-26 is ONE regime, not a cycle.")


if __name__ == "__main__":
    main()
