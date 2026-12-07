"""BRAVOS SIGNALS — six ideas from Bravos Research's videos, graded against their own noise.

The pass bar is in research/bravos-signals-2026-11-14.md section 0 and was committed before this
script first ran. Every test here is one of the pre-registered ones; nothing was added after the
results were seen except where the research file says so.

  A  yield curve -> business cycle, ~18 months ahead
  B  net liquidity -> core inflation, ~12 months ahead
  C  KOSPI / memory canary
  D  corporate credit widening while stocks rise
  E  midterm-year base rate vs ordinary drift
  F  200-day-line in/out rule

Free data only: FRED keyless CSVs + Yahoo via yfinance.

    python research_bravos.py [--fred-dir DIR] [--yahoo-cache FILE] [--json OUT]

--fred-dir reads <SERIES>.csv files fetched elsewhere (FRED refused this laptop's connections on
2026-11-14, so the CSVs were pulled on the droplet). Without it, the script fetches them itself
with a generic client name.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).parent
RNG = np.random.default_rng(20261114)
N_NULL = 2000

FRED_IDS = ["GS10", "TB3MS", "GACDFSA066MSFRBPHI", "INDPRO", "CFNAI", "USREC",
            "WALCL", "WTREGEN", "RRPONTSYD", "PCEPILFE", "BAA10Y", "BAA"]
YAHOO_IDS = ["^GSPC", "^NDX", "^KS11", "^SOX"]


# ------------------------------------------------------------------ data

def load_fred(sid, fred_dir=None):
    if fred_dir:
        text = (Path(fred_dir) / f"{sid}.csv").read_text(encoding="utf-8")
    else:
        import requests
        r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}",
                         headers={"User-Agent": "research-client"}, timeout=60)
        r.raise_for_status()
        text = r.text
    df = pd.read_csv(io.StringIO(text))
    df.columns = ["date", "v"]
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    df = df.dropna()
    return pd.Series(df["v"].values, index=pd.to_datetime(df["date"]), name=sid)


def load_yahoo(tickers, cache_file=None):
    if cache_file and Path(cache_file).exists():
        return pickle.loads(Path(cache_file).read_bytes())
    import yfinance as yf
    out = {}
    for t in tickers:
        h = yf.Ticker(t).history(period="max", auto_adjust=False)
        s = h["Close"].dropna()
        s.index = pd.to_datetime(s.index.date)
        out[t] = s
    if cache_file:
        Path(cache_file).write_bytes(pickle.dumps(out))
    return out


def monthly(s, how="mean"):
    m = s.resample("MS")
    return (m.mean() if how == "mean" else m.last()).dropna()


# ------------------------------------------------------------------ statistics

def nw_ols(y, x, lags):
    """OLS y = a + b x with a Newey-West (Bartlett) standard error on b. Returns (b, t, n)."""
    y, x = np.asarray(y, float), np.asarray(x, float)
    ok = np.isfinite(y) & np.isfinite(x)
    y, x = y[ok], x[ok]
    n = len(y)
    if n < 30:
        return None, None, n
    X = np.column_stack([np.ones(n), x])
    XtX_inv = np.linalg.inv(X.T @ X)
    beta = XtX_inv @ X.T @ y
    u = y - X @ beta
    Xu = X * u[:, None]
    S = Xu.T @ Xu
    for L in range(1, min(lags, n - 1) + 1):
        w = 1 - L / (lags + 1)
        G = Xu[L:].T @ Xu[:-L]
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv
    se = math.sqrt(max(V[1, 1], 1e-300))
    return float(beta[1]), float(beta[1] / se), n


def corr(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 30:
        return np.nan
    return float(np.corrcoef(a[ok], b[ok])[0, 1])


def lagged_corr(x, y, lag):
    """corr(x[t-lag], y[t]) on a shared monthly index (x, y aligned numpy arrays)."""
    if lag == 0:
        return corr(x, y)
    return corr(x[:-lag], y[lag:])


def circ_null(x, y, stat, min_shift):
    """Distribution of stat(x_shifted, y) where x is circularly shifted by a random offset.
    Keeps each series' own persistence; destroys the alignment between them."""
    n = len(x)
    out = np.empty(N_NULL)
    for i in range(N_NULL):
        k = int(RNG.integers(min_shift, n - min_shift))
        out[i] = stat(np.roll(x, k), y)
    return out


def pval_upper(real, null):
    null = null[np.isfinite(null)]
    return float((np.sum(null >= real) + 1) / (len(null) + 1))


def fwd_ret(s, n):
    return s.shift(-n) / s - 1.0


def fwd_maxdd(s, n):
    """Worst close-to-later-close fall over the next n days, measured from each day's close."""
    v = s.values
    out = np.full(len(v), np.nan)
    for i in range(len(v) - n):
        w = v[i + 1:i + 1 + n]
        out[i] = w.min() / v[i] - 1.0
    return pd.Series(out, index=s.index)


def decluster(dates_bool, gap):
    """First True day, then the next True at least `gap` rows later."""
    idx = np.flatnonzero(dates_bool)
    keep, last = [], -10**9
    for i in idx:
        if i - last >= gap:
            keep.append(i)
            last = i
    return keep


def event_vs_random(series_fwd, event_idx, pool_idx, n_draw=N_NULL):
    """Mean forward value at events vs the same number of random dates from the pool.
    Returns (event_mean, pool_mean, p_lower, p_upper)."""
    ev = series_fwd.iloc[event_idx].dropna().values
    pool = series_fwd.iloc[pool_idx].dropna().values
    if len(ev) == 0 or len(pool) == 0:
        return None
    k = len(ev)
    draws = np.array([RNG.choice(pool, k, replace=False).mean() for _ in range(n_draw)])
    m = ev.mean()
    return {"n": int(k), "event_mean": float(m), "pool_mean": float(pool.mean()),
            "p_lower": float((np.sum(draws <= m) + 1) / (n_draw + 1)),
            "p_upper": float((np.sum(draws >= m) + 1) / (n_draw + 1))}


# ------------------------------------------------------------------ A: curve -> cycle

def test_a(F, Y):
    curve = (monthly(F["GS10"]) - monthly(F["TB3MS"])).dropna().rename("curve")
    gauges = {
        "philly_mfg": monthly(F["GACDFSA066MSFRBPHI"]),
        "indpro_yoy": (monthly(F["INDPRO"]).pct_change(12) * 100),
        "cfnai_3m": monthly(F["CFNAI"]).rolling(3).mean(),
    }
    res = {"gauges": {}}
    for name, g in gauges.items():
        df = pd.concat([curve, g.rename("g")], axis=1).dropna()
        x_lvl = df["curve"].values
        x_chg = (df["curve"] - df["curve"].shift(12)).values
        y = df["g"].values
        row = {"start": str(df.index[0].date()), "end": str(df.index[-1].date()), "n_months": len(df)}
        for form, x in (("level", x_lvl), ("chg12", x_chg)):
            L = 18
            b, t, n = nw_ols(y[L:], x[:-L], lags=24)
            r18 = lagged_corr(x, y, L)
            xs = np.nan_to_num(x, nan=np.nanmean(x))
            null18 = circ_null(xs, y, lambda a, bb: lagged_corr(a, bb, L), min_shift=60)
            lags = list(range(0, 37))
            scan = [lagged_corr(x, y, k) for k in lags]
            best = int(np.nanargmax(scan))
            null_max = circ_null(xs, y, lambda a, bb: np.nanmax([lagged_corr(a, bb, k) for k in lags[::3]]),
                                 min_shift=60) if form == "level" else None
            # out of sample: fit the best lag on the first half, score it on the second
            h = len(y) // 2
            scan1 = [lagged_corr(x[:h], y[:h], k) for k in lags]
            best1 = int(np.nanargmax(scan1))
            r1_at18 = lagged_corr(x[:h], y[:h], 18)
            r2_at18 = lagged_corr(x[h:], y[h:], 18)
            r2_atbest1 = lagged_corr(x[h:], y[h:], best1)
            row[form] = {
                "corr_at_18": round(r18, 3), "nw_t_at_18": round(t, 2) if t is not None else None,
                "twin_p_at_18": round(pval_upper(r18, null18), 4),
                "best_lag": best, "corr_best": round(scan[best], 3),
                "twin_p_best_over_lags": round(pval_upper(np.nanmax(scan[::3]), null_max), 4) if null_max is not None else None,
                "corr_by_lag": {k: round(scan[k], 3) for k in (0, 6, 12, 18, 24, 30, 36)},
                "oos": {"split": str(df.index[h].date()), "first_half_best_lag": best1,
                        "first_half_corr_at_18": round(r1_at18, 3), "second_half_corr_at_18": round(r2_at18, 3),
                        "second_half_corr_at_first_half_lag": round(r2_atbest1, 3)},
            }
        res["gauges"][name] = row

    # recessions: months from the first inversion (curve < 0) to each NBER recession start
    rec = monthly(F["USREC"], "last")
    starts = rec[(rec == 1) & (rec.shift(1) == 0)].index
    starts = [d for d in starts if d >= curve.index[0] + pd.DateOffset(months=36)]
    leads = []
    for d in starts:
        win = curve[(curve.index >= d - pd.DateOffset(months=36)) & (curve.index < d)]
        inv = win[win < 0]
        leads.append({"recession": str(d.date()),
                      "months_since_first_inversion": (None if inv.empty else
                                                       int((d.year - inv.index[0].year) * 12 + d.month - inv.index[0].month))})
    # inversion episodes with no recession within 24 months
    inv = (curve < 0).astype(int)
    ep_starts = inv[(inv == 1) & (inv.shift(1) == 0)].index
    false_alarms = []
    last_ep = None
    for d in ep_starts:
        if last_ep is not None and (d - last_ep).days < 365 * 2:
            continue
        last_ep = d
        hit = any(0 <= (s - d).days <= 730 for s in rec[(rec == 1) & (rec.shift(1) == 0)].index)
        if not hit:
            false_alarms.append(str(d.date()))
    res["recessions"] = {"leads": leads, "false_alarms": false_alarms,
                         "inversion_episodes": len([1 for _ in ep_starts])}

    # market relevance: does the curve today (or 18 months ago) say anything about the S&P next 12m?
    spx = monthly(Y["^GSPC"], "last")
    f12 = (spx.shift(-12) / spx - 1) * 100
    df = pd.concat([curve, f12.rename("f12")], axis=1).dropna()
    b0, t0, n0 = nw_ols(df["f12"].values, df["curve"].values, lags=18)
    df18 = pd.concat([curve.shift(18).rename("c18"), f12.rename("f12")], axis=1).dropna()
    b18, t18, n18 = nw_ols(df18["f12"].values, df18["c18"].values, lags=18)
    res["spx_next12m"] = {"curve_now": {"b_pct_per_pp": round(b0, 2), "nw_t": round(t0, 2), "n": n0},
                          "curve_18m_ago": {"b_pct_per_pp": round(b18, 2), "nw_t": round(t18, 2), "n": n18}}
    last = curve.dropna()
    res["now"] = {"curve_latest": [str(last.index[-1].date()), round(float(last.iloc[-1]), 2)],
                  "curve_18m_ago": [str(last.index[-19].date()), round(float(last.iloc[-19]), 2)],
                  "curve_chg12_18m_ago": round(float(last.iloc[-19] - last.iloc[-31]), 2)}
    return res


# ------------------------------------------------------------------ B: net liquidity -> core inflation

def test_b(F):
    walcl = monthly(F["WALCL"]) / 1000.0          # $mn -> $bn
    tga = monthly(F["WTREGEN"]) / 1000.0
    rrp = monthly(F["RRPONTSYD"]).reindex(walcl.index).fillna(0.0)   # $bn
    net = (walcl - tga - rrp).dropna()
    net_yoy = net.pct_change(12) * 100
    core = monthly(F["PCEPILFE"], "last").pct_change(12) * 100
    df = pd.concat([net_yoy.rename("x"), core.rename("y")], axis=1).dropna()
    x, y = df["x"].values, df["y"].values
    L = 12
    b, t, n = nw_ols(y[L:], x[:-L], lags=18)
    r12 = lagged_corr(x, y, L)
    null12 = circ_null(x, y, lambda a, bb: lagged_corr(a, bb, L), min_shift=36)
    lags = list(range(0, 25))
    scan = [lagged_corr(x, y, k) for k in lags]
    best = int(np.nanargmax(scan))
    null_max = circ_null(x, y, lambda a, bb: np.nanmax([lagged_corr(a, bb, k) for k in lags[::2]]), min_shift=36)
    h = len(y) // 2
    # change in inflation over the next 12 months (the "preview" form)
    dy = pd.Series(y, index=df.index).shift(-12) - pd.Series(y, index=df.index)
    b2, t2, n2 = nw_ols(dy.values, x, lags=18)
    # episodes: core PCE YoY upswings of >= 1 point (trough to peak)
    cs = core.dropna()
    ups = []
    lo_i = 0
    for i in range(1, len(cs)):
        if cs.iloc[i] < cs.iloc[lo_i]:
            lo_i = i
        elif cs.iloc[i] - cs.iloc[lo_i] >= 1.0:
            ups.append(str(cs.index[lo_i].date()))
            lo_i = i
    ups_in = [u for u in ups if u >= str(df.index[0].date())]
    return {"start": str(df.index[0].date()), "end": str(df.index[-1].date()), "n_months": len(df),
            "corr_at_12": round(r12, 3), "nw_t_at_12": round(t, 2), "twin_p_at_12": round(pval_upper(r12, null12), 4),
            "best_lag": best, "corr_best": round(scan[best], 3),
            "twin_p_best_over_lags": round(pval_upper(np.nanmax(scan[::2]), null_max), 4),
            "corr_by_lag": {k: round(scan[k], 3) for k in (0, 3, 6, 9, 12, 18, 24)},
            "oos": {"split": str(df.index[h].date()), "first_half_corr_at_12": round(lagged_corr(x[:h], y[:h], 12), 3),
                    "second_half_corr_at_12": round(lagged_corr(x[h:], y[h:], 12), 3)},
            "change_form": {"b": round(b2, 4) if b2 is not None else None,
                            "nw_t": round(t2, 2) if t2 is not None else None, "n": n2},
            "inflation_upswings_ge_1pt_in_sample": ups_in,
            "now": {"net_liq_bn": round(float(net.iloc[-1]), 0), "net_liq_yoy": round(float(net_yoy.dropna().iloc[-1]), 1),
                    "core_pce_yoy": round(float(core.dropna().iloc[-1]), 2), "as_of": str(net.index[-1].date())}}


# ------------------------------------------------------------------ C: KOSPI canary

def test_c(Y):
    spx = Y["^GSPC"]
    ks = Y["^KS11"].reindex(spx.index).ffill()
    sox = Y["^SOX"].reindex(spx.index).ffill()
    start = Y["^KS11"].index[0] + pd.Timedelta(days=380)
    spx, ks, sox = spx[spx.index >= start], ks[ks.index >= start], sox[sox.index >= start]
    hi = ks.rolling(252, min_periods=200).max()
    dd = ks / hi - 1
    trig = (dd <= -0.20) & (dd.shift(1) > -0.20)
    ev = decluster(trig.values, 252)
    out = {"events": [], "n_events": len(ev)}
    fw = {n: fwd_ret(spx, n) for n in (63, 126, 252)}
    fws = {n: fwd_ret(sox, n) for n in (63, 126, 252)}
    mdd = fwd_maxdd(spx, 252)
    mdds = fwd_maxdd(sox, 252)
    for i in ev:
        out["events"].append({"date": str(spx.index[i].date()),
                              "spx_6m": _r(fw[126].iloc[i]), "spx_12m": _r(fw[252].iloc[i]),
                              "spx_maxdd_12m": _r(mdd.iloc[i]), "sox_12m": _r(fws[252].iloc[i]),
                              "sox_maxdd_12m": _r(mdds.iloc[i])})
    pool = list(range(len(spx)))
    out["vs_random"] = {}
    for nm, s in (("spx_3m", fw[63]), ("spx_6m", fw[126]), ("spx_12m", fw[252]), ("spx_maxdd_12m", mdd),
                  ("sox_6m", fws[126]), ("sox_12m", fws[252]), ("sox_maxdd_12m", mdds)):
        out["vs_random"][nm] = event_vs_random(s, ev, pool)
    # hit rate: an S&P fall of >= 15% within 12 months, events vs all days
    hit = (mdd <= -0.15)
    ev_hit = [bool(hit.iloc[i]) for i in ev if np.isfinite(mdd.iloc[i])]
    out["spx_fall15_within_12m"] = {"events": f"{sum(ev_hit)}/{len(ev_hit)}",
                                    "all_days": round(float(hit[np.isfinite(mdd)].mean()), 3)}
    # Bravos' form: at each S&P bear-market peak, how far ahead was KOSPI's own peak?
    spx_full = Y["^GSPC"]
    peaks = _bear_peaks(spx_full[spx_full.index >= "1997-06-01"], 0.20)
    ks_full = Y["^KS11"]
    leads = []
    for p in peaks:
        w = ks_full[(ks_full.index >= p - pd.DateOffset(months=18)) & (ks_full.index <= p)]
        kp = w.idxmax()
        leads.append({"spx_peak": str(p.date()), "kospi_peak": str(kp.date()),
                      "kospi_lead_months": round((p - kp).days / 30.44, 1)})
    out["bear_peaks"] = leads
    k_last = Y["^KS11"]
    k_hi = k_last[k_last.index >= k_last.index[-1] - pd.Timedelta(days=365)].max()
    out["now"] = {"kospi": round(float(k_last.iloc[-1]), 2), "from_1y_high": _r(k_last.iloc[-1] / k_hi - 1),
                  "as_of": str(k_last.index[-1].date())}
    return out


def _bear_peaks(s, depth):
    """Peaks of every peak-to-trough fall >= depth (close basis)."""
    peaks, peak_v, peak_d, in_bear = [], s.iloc[0], s.index[0], False
    for d, v in s.items():
        if v > peak_v:
            if in_bear:
                in_bear = False
            peak_v, peak_d = v, d
        elif not in_bear and v <= peak_v * (1 - depth):
            peaks.append(peak_d)
            in_bear = True
    return peaks


def _r(v, k=4):
    return None if v is None or not np.isfinite(v) else round(float(v), k)


# ------------------------------------------------------------------ D: credit widening while stocks rise

def test_d(F, Y):
    out = {}
    spx = Y["^GSPC"]
    # daily: Baa - 10y (1986+)
    sp = F["BAA10Y"].reindex(spx.index).ffill()
    s = spx[spx.index >= F["BAA10Y"].index[0]]
    sp = sp.reindex(s.index)
    d63 = sp - sp.shift(63)
    up63 = s / s.shift(63) - 1
    cond = (d63 >= 0.25) & (up63 > 0)
    ctrl = (up63 > 0) & ~(d63 >= 0.25)
    ev = decluster(cond.values, 63)
    pool = list(np.flatnonzero(ctrl.values))
    fw = {n: fwd_ret(s, n) for n in (63, 126, 252)}
    mdd = fwd_maxdd(s, 252)
    out["daily_baa10y"] = _credit_block(s, ev, pool, fw, mdd)
    # monthly: Baa - GS10 (1953+)
    m_sp = (monthly(F["BAA"]) - monthly(F["GS10"])).dropna()
    m_spx = monthly(spx, "last")
    df = pd.concat([m_sp.rename("sp"), m_spx.rename("px")], axis=1).dropna()
    d3 = df["sp"] - df["sp"].shift(3)
    u3 = df["px"] / df["px"].shift(3) - 1
    condm = (d3 >= 0.25) & (u3 > 0)
    ctrlm = (u3 > 0) & ~(d3 >= 0.25)
    evm = decluster(condm.values, 3)
    poolm = list(np.flatnonzero(ctrlm.values))
    fwm = {n: fwd_ret(df["px"], n) for n in (3, 6, 12)}
    mddm = fwd_maxdd(df["px"], 12)
    out["monthly_baa_gs10"] = _credit_block(df["px"], evm, poolm, {63: fwm[3], 126: fwm[6], 252: fwm[12]}, mddm)
    out["now"] = {"baa10y": round(float(sp.dropna().iloc[-1]), 2), "chg_63d_pp": _r(d63.dropna().iloc[-1], 2),
                  "spx_63d": _r(up63.dropna().iloc[-1]), "as_of": str(sp.dropna().index[-1].date())}
    return out


def _credit_block(px, ev, pool, fw, mdd):
    blk = {"n_events": len(ev), "dates": [str(px.index[i].date()) for i in ev]}
    for nm, sr in (("3m", fw[63]), ("6m", fw[126]), ("12m", fw[252]), ("maxdd_12m", mdd)):
        blk[nm] = event_vs_random(sr, ev, pool)
    # out of sample: halves by event order
    h = len(px) // 2
    e1, e2 = [i for i in ev if i < h], [i for i in ev if i >= h]
    p1, p2 = [i for i in pool if i < h], [i for i in pool if i >= h]
    blk["first_half"] = {"split": str(px.index[h].date()), "12m": event_vs_random(fw[252], e1, p1),
                         "maxdd_12m": event_vs_random(mdd, e1, p1)}
    blk["second_half"] = {"12m": event_vs_random(fw[252], e2, p2), "maxdd_12m": event_vs_random(mdd, e2, p2)}
    return blk


# ------------------------------------------------------------------ E: midterms

def _election_day(year):
    d = pd.Timestamp(year=year, month=11, day=1)
    first_mon = d + pd.Timedelta(days=(0 - d.weekday()) % 7)
    return first_mon + pd.Timedelta(days=1)


def test_e(Y):
    spx = Y["^GSPC"]
    idx = spx.index

    def at_or_before(d):
        pos = idx.searchsorted(d, side="right") - 1
        return pos

    f6, f12 = fwd_ret(spx, 126), fwd_ret(spx, 252)

    def block(years):
        rows = []
        for y in years:
            p = at_or_before(_election_day(y))
            if p < 0 or p + 252 >= len(spx):
                continue
            rows.append({"year": y, "date": str(idx[p].date()), "6m": _r(f6.iloc[p]), "12m": _r(f12.iloc[p])})
        return rows

    mid = block(range(1946, 2023, 4))
    oos = block(range(1930, 1943, 4))
    other = block([y for y in range(1946, 2026) if (y - 1946) % 4 != 0])
    all_mask = (idx >= "1946-01-01") & (idx <= "2025-11-14")
    base6, base12 = f6[all_mask].dropna(), f12[all_mask].dropna()

    def summ(rows, k):
        v = np.array([r[k] for r in rows if r[k] is not None])
        return {"n": len(v), "mean": _r(v.mean()), "median": _r(np.median(v)), "pct_up": _r((v > 0).mean(), 3),
                "min": _r(v.min())}

    def perm_p(rows, k, pool_rows):
        v = np.array([r[k] for r in rows if r[k] is not None])
        pool = np.array([r[k] for r in pool_rows if r[k] is not None])
        both = np.concatenate([v, pool])
        m = v.mean() - pool.mean()
        cnt = 0
        for _ in range(N_NULL):
            RNG.shuffle(both)
            a, b = both[:len(v)], both[len(v):]
            if a.mean() - b.mean() >= m:
                cnt += 1
        return round((cnt + 1) / (N_NULL + 1), 4)

    oos_ctrl = block([y for y in range(1929, 1946) if (y - 1930) % 4 != 0])
    h1, h2 = mid[:len(mid) // 2], mid[len(mid) // 2:]
    o1 = [r for r in other if r["year"] < int(h2[0]["year"])]
    o2 = [r for r in other if r["year"] >= int(h2[0]["year"])]
    return {"midterms_1946_2022": {"6m": summ(mid, "6m"), "12m": summ(mid, "12m"), "rows": mid},
            "split_halves": {"first": {"years": f"{h1[0]['year']}-{h1[-1]['year']}", "mid_6m": summ(h1, "6m"),
                                       "other_6m": summ(o1, "6m"), "mid_12m": summ(h1, "12m"), "other_12m": summ(o1, "12m")},
                             "second": {"years": f"{h2[0]['year']}-{h2[-1]['year']}", "mid_6m": summ(h2, "6m"),
                                        "other_6m": summ(o2, "6m"), "mid_12m": summ(h2, "12m"), "other_12m": summ(o2, "12m")}},
            "post_publication_1974_2022": {"6m": summ([r for r in mid if r["year"] >= 1974], "6m"),
                                           "12m": summ([r for r in mid if r["year"] >= 1974], "12m"),
                                           "other_6m": summ([r for r in other if r["year"] >= 1974], "6m"),
                                           "other_12m": summ([r for r in other if r["year"] >= 1974], "12m")},
            "oos_control_1929_1945": {"6m": summ(oos_ctrl, "6m"), "12m": summ(oos_ctrl, "12m")},
            "same_date_other_years": {"6m": summ(other, "6m"), "12m": summ(other, "12m")},
            "every_day_1946_2025": {"6m_mean": _r(base6.mean()), "6m_pct_up": _r((base6 > 0).mean(), 3),
                                    "12m_mean": _r(base12.mean()), "12m_pct_up": _r((base12 > 0).mean(), 3)},
            "perm_p_vs_other_years": {"6m": perm_p(mid, "6m", other), "12m": perm_p(mid, "12m", other)},
            "oos_1930_1942": {"6m": summ(oos, "6m"), "12m": summ(oos, "12m"), "rows": oos}}


# ------------------------------------------------------------------ F: 200-day rule

def _bt(px, tbill_m, band=0.0, cost=0.001):
    sma = px.rolling(200).mean()
    above, below = px > sma * (1 + band), px < sma * (1 - band)
    state = pd.Series(np.nan, index=px.index)
    state[above] = 1.0
    state[below] = 0.0
    state = state.ffill().fillna(0.0)
    pos = state.shift(1).fillna(0.0)                 # decided at today's close, held from tomorrow
    r = px.pct_change().fillna(0.0)
    cash_d = (tbill_m.reindex(px.index, method="ffill").fillna(0.0) / 100.0) / 252.0
    switches = pos.diff().abs().fillna(0.0)
    strat = pos * r + (1 - pos) * cash_d - switches * cost
    valid = sma.notna()
    return strat[valid], r[valid], pos[valid], switches[valid]


def _stats(r):
    if len(r) < 252:
        return None
    eq = (1 + r).cumprod()
    yrs = len(r) / 252.0
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    vol = r.std() * math.sqrt(252)
    dd = (eq / eq.cummax() - 1).min()
    return {"cagr": _r(cagr), "vol": _r(vol), "sharpe_raw": _r(r.mean() * 252 / vol if vol else None, 2),
            "maxdd": _r(dd), "years": round(yrs, 1)}


def test_f(F, Y):
    tb = monthly(F["TB3MS"], "last")
    out = {}
    for tk in ("^GSPC", "^NDX"):
        px = Y[tk]
        res = {}
        for band in (0.0, 0.02):
            strat, bh, pos, sw = _bt(px, tb, band)
            h = len(strat) // 2
            res[f"band_{int(band*100)}pct"] = {
                "full": {"start": str(strat.index[0].date()), "rule": _stats(strat), "buy_hold": _stats(bh),
                         "pct_time_in": _r(pos.mean(), 3), "switches_per_year": round(float(sw.sum() / (len(sw) / 252)), 2)},
                "first_half": {"split": str(strat.index[h].date()), "rule": _stats(strat[:h]), "buy_hold": _stats(bh[:h])},
                "second_half": {"rule": _stats(strat[h:]), "buy_hold": _stats(bh[h:])},
            }
        # noise twin: the plain rule's own in/out pattern, circularly shifted against the prices.
        # Same time in, same number of switches; the timing is destroyed.
        strat, bh, pos, sw = _bt(px, tb, 0.0)
        r_ = bh.values
        cash_d = ((tb.reindex(bh.index, method="ffill").fillna(0.0) / 100.0) / 252.0).values
        pv, swv = pos.values, sw.values
        real = _stats(strat)
        tw_dd, tw_sh = [], []
        for _ in range(500):
            k = int(RNG.integers(252 * 3, len(pv) - 252 * 3))
            p2, s2 = np.roll(pv, k), np.roll(swv, k)
            ss = _stats(pd.Series(p2 * r_ + (1 - p2) * cash_d - s2 * 0.001))
            tw_dd.append(ss["maxdd"])
            tw_sh.append(ss["sharpe_raw"])
        tw_dd, tw_sh = np.array(tw_dd), np.array(tw_sh)
        res["twin"] = {"rule_maxdd": real["maxdd"], "twin_maxdd_median": _r(np.median(tw_dd)),
                       "p_twin_dd_as_shallow": round(float((np.sum(tw_dd >= real["maxdd"]) + 1) / (len(tw_dd) + 1)), 4),
                       "rule_sharpe": real["sharpe_raw"], "twin_sharpe_median": _r(np.median(tw_sh), 2),
                       "p_twin_sharpe_as_high": round(float((np.sum(tw_sh >= real["sharpe_raw"]) + 1) / (len(tw_sh) + 1)), 4)}
        # the 2026 crossings (what the rule has said this year)
        sma = px.rolling(200).mean()
        above = (px > sma).astype(int)
        cross = above.diff()
        c26 = cross[(cross != 0) & (cross.index >= "2026-01-01")].dropna()
        res["crossings_2026"] = [[str(d.date()), "above" if v > 0 else "below"] for d, v in c26.items()]
        res["now"] = {"close": round(float(px.iloc[-1]), 2), "sma200": round(float(sma.iloc[-1]), 2),
                      "pct_vs_sma200": _r(px.iloc[-1] / sma.iloc[-1] - 1), "as_of": str(px.index[-1].date())}
        out[tk] = res
    return out


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fred-dir")
    ap.add_argument("--yahoo-cache")
    ap.add_argument("--json")
    ap.add_argument("--only", default="ABCDEF")
    ap.add_argument("--write-evidence", help="write the slim evidence file the Market Brief reads "
                                             "(normally research/bravos_evidence.json)")
    a = ap.parse_args()
    F = {sid: load_fred(sid, a.fred_dir) for sid in FRED_IDS}
    Y = load_yahoo(YAHOO_IDS, a.yahoo_cache)
    tests = {"A": lambda: test_a(F, Y), "B": lambda: test_b(F), "C": lambda: test_c(Y),
             "D": lambda: test_d(F, Y), "E": lambda: test_e(Y), "F": lambda: test_f(F, Y)}
    out = {}
    for k in a.only:
        out[k] = tests[k]()
        print(f"===== {k}")
        print(json.dumps(out[k], indent=1, default=str))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    if a.write_evidence:
        if not ("E" in out and "F" in out):
            raise SystemExit("--write-evidence needs tests E and F in --only")
        ev = evidence(out)
        Path(a.write_evidence).write_text(json.dumps(ev, indent=1), encoding="utf-8")
        print(f"evidence written: {a.write_evidence}")


def evidence(out):
    """The slim, measured numbers the Market Brief prints (tested_signals.py reads this file).
    Only the two signals that passed the bar in research/bravos-signals-2026-11-14.md."""
    import datetime
    gate = {}
    for idx, etf in (("^GSPC", "SPY"), ("^NDX", "QQQ")):
        b = out["F"][idx]["band_2pct"]
        gate[etf] = {"index": idx, "since": b["full"]["start"][:4],
                     "band": 0.02,
                     "rule_maxdd": b["full"]["rule"]["maxdd"], "hold_maxdd": b["full"]["buy_hold"]["maxdd"],
                     "rule_cagr": b["full"]["rule"]["cagr"], "hold_cagr": b["full"]["buy_hold"]["cagr"],
                     "recent_rule_maxdd": b["second_half"]["rule"]["maxdd"],
                     "recent_hold_maxdd": b["second_half"]["buy_hold"]["maxdd"],
                     "recent_rule_cagr": b["second_half"]["rule"]["cagr"],
                     "recent_hold_cagr": b["second_half"]["buy_hold"]["cagr"],
                     "recent_since": b["first_half"]["split"][:4],
                     "switches_per_year": b["full"]["switches_per_year"],
                     "twin_p_maxdd": out["F"][idx]["twin"]["p_twin_dd_as_shallow"]}
    e = out["E"]
    m, o = e["midterms_1946_2022"], e["same_date_other_years"]
    oos = e["oos_1930_1942"]
    mid = {"years": "1946-2022", "n": m["6m"]["n"],
           "up_6m": int(round(m["6m"]["pct_up"] * m["6m"]["n"])), "mean_6m": m["6m"]["mean"],
           "other_mean_6m": o["6m"]["mean"], "p_6m": e["perm_p_vs_other_years"]["6m"],
           "up_12m": int(round(m["12m"]["pct_up"] * m["12m"]["n"])), "mean_12m": m["12m"]["mean"],
           "other_mean_12m": o["12m"]["mean"], "p_12m": e["perm_p_vs_other_years"]["12m"],
           "oos_years": "1930-1942", "oos_n": oos["6m"]["n"],
           "oos_up_6m": int(round(oos["6m"]["pct_up"] * oos["6m"]["n"])), "oos_mean_6m": oos["6m"]["mean"]}
    return {"generated": datetime.date.today().isoformat(),
            "source": "research/bravos-signals-2026-11-14.md (research_bravos.py)",
            "note": "price index only (no dividends); the 200-day rule earns T-bills when out and pays 10bp a switch",
            "trend_gate": gate, "midterm": mid}


if __name__ == "__main__":
    main()
