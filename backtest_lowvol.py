"""Does LOW VOLATILITY / smoothness actually pay in this universe? — and does it help the composite?

Why (the owner, 2026-07-29): "if a factor sucks then might as well replace it with the volatility
factor, i like that, smooth stocks do perform better." That is a testable claim, and unlike every
other proposed change it is testable TODAY — vol is reconstructable from the same stored daily
prices that let momentum be graded, so this gets a real answer now instead of in a year.

WHAT IS TESTED — six candidate definitions of "smooth", because the word means several things:
  vol_252     annualised sd of daily returns, 1yr        (the textbook low-vol anomaly)
  vol_63      annualised sd of daily returns, 3mo        (faster, more reactive)
  idio_vol    sd of residuals vs SPY, 1yr                (stock-specific noise only)
  beta        Blume-adjusted beta vs SPY, 1yr            (market sensitivity, matches beta.py)
  maxdd_252   worst peak-to-trough over 1yr              (pain, not wiggle)
  trend_r2    R-squared of log price on time, 6mo        ("smooth" in the plain-English sense)
All are scored so HIGHER = SMOOTHER, i.e. Q5 = the smoothest names, matching every other factor's
convention (Q5 should be the good end).

WHY THE RISK COLUMNS MATTER MORE THAN THE RETURN COLUMN HERE: the low-vol anomaly's documented
claim is not "smooth stocks return more", it is "smooth stocks return about the same with far less
drawdown" — a Sharpe/Calmar story. On a leveraged book that is worth MORE than raw return,
because drawdown is what forces a margin sale at the bottom. So this reports per-quintile monthly
sd, worst month, and cumulative max drawdown alongside the mean.

Then it tests whether adding it to the SCORE helps: momentum-only vs momentum+lowvol at several
weights, judged on spread, t-stat, AND drawdown of the Q5 sleeve.

Same no-lookahead discipline as backtest_factor_quintiles.py: SPY trading calendar, a real bar
required on both endpoints, 252 sessions of history before a name is scored, monthly rebalance.
Same caveats too — survivorship only partially mitigated (bias FLATTERS), no costs, ~2yr is one
regime not a cycle.

    python backtest_lowvol.py
"""
from __future__ import annotations

import sqlite3
import statistics
from bisect import bisect_right

from backtest_factor_quintiles import DB, etf_for, momentum_at, to_score

TRADING_DAYS = 252


def idx(ds, d):
    k = bisect_right(ds, d) - 1
    return k if k >= 0 else None


def rets_at(closes, i, n):
    """The last n daily simple returns ending at index i. None if not enough clean bars."""
    if i < n:
        return None
    out = []
    for k in range(i - n + 1, i + 1):
        a, b = closes[k - 1], closes[k]
        if not a or not b or a <= 0:
            return None
        out.append(b / a - 1)
    return out


def ann_vol(rs):
    if not rs or len(rs) < 20:
        return None
    return statistics.pstdev(rs) * (TRADING_DAYS ** 0.5)


def maxdd(closes, i, n):
    """Worst peak-to-trough drawdown over the last n bars ending at i (a positive fraction)."""
    if i < n:
        return None
    w = [c for c in closes[i - n + 1: i + 1] if c]
    if len(w) < n // 2:
        return None
    peak, worst = w[0], 0.0
    for c in w:
        peak = max(peak, c)
        worst = min(worst, c / peak - 1)
    return -worst


def trend_r2(closes, i, n=126):
    """R^2 of log(price) regressed on time over the last n bars — how much of the move is a clean
    trend versus chop. This is 'smooth' the way a human means it. Sign-blind on purpose: a smooth
    DOWNtrend also scores high here, which is why it is tested separately from momentum rather
    than folded into it."""
    if i < n:
        return None
    import math
    ys = []
    for c in closes[i - n + 1: i + 1]:
        if not c or c <= 0:
            return None
        ys.append(math.log(c))
    m = len(ys)
    xs = list(range(m))
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return (sxy * sxy) / (sxx * syy)


def beta_idio(closes, i, dates, spy_ret_by_date, n=TRADING_DAYS):
    """(Blume-adjusted beta, idiosyncratic annualised vol) vs SPY over the last n bars.
    Blume adjustment 0.67*raw + 0.33 matches the terminal's own beta convention."""
    if i < n:
        return None, None
    ys, xs = [], []
    for k in range(i - n + 1, i + 1):
        a, b = closes[k - 1], closes[k]
        if not a or not b or a <= 0:
            continue
        sr = spy_ret_by_date.get(dates[k])
        if sr is None:
            continue
        ys.append(b / a - 1)
        xs.append(sr)
    if len(ys) < 120:
        return None, None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None, None
    raw = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    blume = 0.67 * raw + 0.33
    resid = [y - (my + raw * (x - mx)) for x, y in zip(xs, ys)]
    return blume, statistics.pstdev(resid) * (TRADING_DAYS ** 0.5)


# scoring bounds — chosen from the observed cross-sectional spread of this universe, then frozen.
# invert=True means "low raw value is good" (the smooth end scores high).
def sc(val, lo, hi, invert):
    if val is None:
        return None
    n = max(0.0, min(1.0, (val - lo) / max(hi - lo, 1e-9)))
    return (1 - n) * 100 if invert else n * 100


def quintile_stats(rets):
    """mean / sd / worst / cumulative maxDD of a monthly return series."""
    mean = statistics.mean(rets)
    sd = statistics.pstdev(rets)
    cum, peak, dd = 1.0, 1.0, 0.0
    for r in rets:
        cum *= (1 + r)
        peak = max(peak, cum)
        dd = min(dd, cum / peak - 1)
    sharpe = (mean / sd * (12 ** 0.5)) if sd else 0.0
    return mean, sd, min(rets), -dd, cum - 1, sharpe


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: r["sector"] or "" for r in conn.execute("SELECT ticker,sector FROM universe")}

    series: dict[str, tuple[list, list]] = {}
    cur, ds, cs = None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > 60:
                series[cur] = (ds, cs)
            cur, ds, cs = r["ticker"], [], []
        ds.append(r["date"])
        cs.append(r["close"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs)

    spy_ds, spy_cs = series["SPY"]
    spy_ret_by_date = {}
    for k in range(1, len(spy_ds)):
        a, b = spy_cs[k - 1], spy_cs[k]
        if a and b and a > 0:
            spy_ret_by_date[spy_ds[k]] = b / a - 1

    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= "2024-07-01"]
    print(f"Universe {len(series):,} tickers · {len(rebal)} monthly rebalances "
          f"{rebal[0]} -> {rebal[-1]}\n")

    DEFS = ["vol_252", "vol_63", "idio_vol", "beta", "maxdd_252", "trend_r2"]
    BLENDS = ["momentum", "mom+lv_15", "mom+lv_30", "mom+lv_50", "lowvol_only"]
    keys = DEFS + BLENDS
    acc = {k: {"q": {i: [] for i in range(5)}, "spread": [], "uni": [], "rows": []} for k in keys}
    raw_dump = {k: [] for k in DEFS}

    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        a, b = idx(spy_ds, d0), idx(spy_ds, d1)
        spy_ret = spy_cs[b] / spy_cs[a] - 1
        scored = {k: [] for k in keys}
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            fwd = cc[j] / cc[i] - 1

            r252, r63 = rets_at(cc, i, TRADING_DAYS), rets_at(cc, i, 63)
            v252, v63 = ann_vol(r252), ann_vol(r63)
            bta, ivol = beta_idio(cc, i, dd, spy_ret_by_date)
            mdd = maxdd(cc, i, TRADING_DAYS)
            r2 = trend_r2(cc, i)
            for nm, v in (("vol_252", v252), ("vol_63", v63), ("idio_vol", ivol),
                          ("beta", bta), ("maxdd_252", mdd), ("trend_r2", r2)):
                if v is not None:
                    raw_dump[nm].append(v)

            vals = {
                "vol_252":   sc(v252, 0.15, 0.75, True),
                "vol_63":    sc(v63, 0.15, 0.75, True),
                "idio_vol":  sc(ivol, 0.12, 0.70, True),
                "beta":      sc(bta, 0.50, 2.00, True),
                "maxdd_252": sc(mdd, 0.10, 0.60, True),
                "trend_r2":  sc(r2, 0.0, 0.85, False),
            }
            for nm, v in vals.items():
                if v is not None:
                    scored[nm].append((v, fwd))

            etf = etf_for(sectors.get(tk, ""))
            es = series.get(etf)
            mom = momentum_at(cc, i, es[1] if es else None, idx(es[0], d0) if es else None)
            lv = vals["vol_252"]
            if mom is not None:
                scored["momentum"].append((mom, fwd))
                if lv is not None:
                    scored["mom+lv_15"].append((0.85 * mom + 0.15 * lv, fwd))
                    scored["mom+lv_30"].append((0.70 * mom + 0.30 * lv, fwd))
                    scored["mom+lv_50"].append((0.50 * mom + 0.50 * lv, fwd))
            if lv is not None:
                scored["lowvol_only"].append((lv, fwd))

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
            acc[k]["spread"].append(qs[4] - qs[0])
            acc[k]["rows"].append({"q1": qs[0], "q5": qs[4], "spread": qs[4] - qs[0], "spy": spy_ret})

    print("RAW CROSS-SECTIONAL SPREAD (are the scoring bounds sane, or is everyone pinned?)")
    print(f"{'definition':<12}{'p10':>9}{'median':>9}{'p90':>9}{'n':>9}")
    for k in DEFS:
        v = sorted(raw_dump[k])
        if not v:
            continue
        print(f"{k:<12}{v[len(v)//10]:9.3f}{v[len(v)//2]:9.3f}{v[len(v)*9//10]:9.3f}{len(v):9,}")

    def show(title, ks, note=""):
        print("\n" + "=" * 104)
        print(title)
        print("=" * 104)
        print(f"{'':<13}{'Q1':>8}{'Q2':>8}{'Q3':>8}{'Q4':>8}{'Q5':>8}{'uni':>8}"
              f"{'Q5-Q1':>9}{'t':>6}{'Q5 sd':>8}{'Q5 wst':>8}{'Q5 DD':>8}{'Q5 Shp':>8}")
        for k in ks:
            A = acc[k]
            if not A["spread"]:
                print(f"{k:<13}  — insufficient data")
                continue
            sp = A["spread"]
            t = statistics.mean(sp) / ((statistics.pstdev(sp) or 1e-9) / len(sp) ** 0.5)
            mean5, sd5, wst5, dd5, _, shp5 = quintile_stats(A["q"][4])
            row = "".join(f"{statistics.mean(A['q'][q])*100:7.2f}%" for q in range(5))
            print(f"{k:<13}{row}{statistics.mean(A['uni'])*100:7.2f}%"
                  f"{statistics.mean(sp)*100:+8.2f}%{t:6.2f}"
                  f"{sd5*100:7.1f}%{wst5*100:7.1f}%{dd5*100:7.1f}%{shp5:8.2f}")
        if note:
            print("  " + note)

    show("SIX DEFINITIONS OF 'SMOOTH' — Q5 = smoothest. %/mo, equal-weighted, monthly rebalance",
         DEFS,
         "Q5 sd/wst/DD describe the SMOOTH sleeve's own ride. Low-vol's claim lives in those "
         "three columns,\n  not in Q5-Q1.")

    show("DOES ADDING IT TO THE SCORE HELP? — momentum alone vs momentum blended with low-vol",
         BLENDS,
         "momentum is the only component with a previously measured edge. The question is whether "
         "blending\n  helps the picks or just dilutes the one thing that works.")

    print("\nUP vs DOWN months — where each definition's spread actually comes from")
    print(f"{'':<13}{'n up':>6}{'up spr':>9}{'n dn':>6}{'dn spr':>9}{'beta Q5':>9}{'alpha Q5':>10}")
    for k in keys:
        rows = acc[k]["rows"]
        if not rows:
            continue
        up = [p for p in rows if p["spy"] > 0]
        dn = [p for p in rows if p["spy"] <= 0]
        xs = [p["spy"] for p in rows]
        ys = [p["q5"] for p in rows]
        mx, my = statistics.mean(xs), statistics.mean(ys)
        var = sum((x - mx) ** 2 for x in xs) / len(xs)
        b5 = (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs) / var) if var else 0.0
        print(f"{k:<13}{len(up):6}{statistics.mean([p['spread'] for p in up])*100:+8.2f}%"
              f"{len(dn):6}"
              f"{(statistics.mean([p['spread'] for p in dn])*100 if dn else 0):+8.2f}%"
              f"{b5:9.2f}{(my - b5*mx)*100:+9.2f}%")

    print("\nCAVEATS: survivorship only partially mitigated (residual bias FLATTERS); delisted names "
          "excluded\nat the horizon rather than assigned a delisting return; no costs/slippage; "
          f"{len(rebal)-1} months is one\nregime (a semis/AI bull with two drawdowns), not a cycle. "
          "t below ~2.0 = not distinguishable\nfrom luck at this sample size.")


if __name__ == "__main__":
    main()
