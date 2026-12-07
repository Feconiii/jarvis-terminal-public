"""Sentinel-timed vs Buy&Hold vs Regime-timed — head to head on SPY and QQQ.

Runs the Sentinel state machine DAILY over deep history, maps each state to an equity weight
(staged, per the playbook), and applies last-close's state to the NEXT day's index return (no
lookahead; cash earns the 3-mo T-bill). Compares to buy&hold and to the terminal's regime engine
(reused from backtest_regime.py) over the SAME window and cadence.

HONESTY (read before believing any number):
- Sentinel's weights were tuned on 2023-26 SMH data. It is a SEMICONDUCTOR-concentration risk
  tool, NOT designed to time SPY/QQQ. Running it as a broad-index timer is a generality stress
  test — expect it to look WORSE here than on semis, by design.
- The tuning window (2023-26) overlaps this test, so those years are in-sample. 2012-2022 is the
  closest thing to out-of-sample here.
- No transaction costs. Sentinel trades far more often than the monthly regime — turnover cost
  would hurt Sentinel more. Daily granularity, single path.

    python3 -m sentinel.strategy_backtest
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sentinel import signals as S
from sentinel.state import StateMachine, LEVELS

# state -> equity weight (%). Staged de-risking, matches the playbook's "reduce in stages".
STATE_WEIGHT = {"NORMAL": 100, "WATCH": 90, "FRAGILE": 60, "DEFENSIVE": 30,
                "HIGH_RISK": 0, "RECOVERY_WATCH": 40, "RECOVERY_CONFIRMED": 75}

SEMIS = ["SMH", "NVDA", "AMD", "AVGO", "MU", "AMAT", "LRCX", "KLAC", "MRVL", "INTC", "TXN", "ON", "MPWR"]
TAPE = ["SPY", "RSP", "TLT", "HYG", "^VIX", "^VIX3M", "XLU", "XLP", "XLV"]
ALL = sorted(set(SEMIS + TAPE + ["QQQ"]))
START = "2011-06-01"

CRASHES = [("2018 Q4", "2018-09-20", "2018-12-26"),
           ("COVID", "2020-02-19", "2020-03-23"),
           ("2022 bear", "2022-01-03", "2022-10-13"),
           ("2025 spring", "2025-02-19", "2025-04-08")]


def build_panel(px_dict):
    panel = {}
    for tk, df in px_dict.items():
        df = df.dropna(subset=["Close"])
        if df.empty:
            continue
        panel[tk] = {"dates": [d.strftime("%Y-%m-%d") for d in df.index],
                     "open": df["Open"].tolist(), "high": df["High"].tolist(),
                     "low": df["Low"].tolist(), "close": df["Close"].tolist(),
                     "volume": df["Volume"].tolist()}
    return panel


def sentinel_weights(panel, dates):
    """Daily Sentinel state → equity weight, over `dates` (index dates as YYYY-MM-DD strings)."""
    book = SEMIS                              # semis basket = the concentration Sentinel is built for
    semis = SEMIS
    uni = sorted(set(SEMIS) | {"SPY"})
    sm = StateMachine(persist=2, cooldown=5)  # daily cadence: 2-day persist, ~week cooldown/step
    w = {}
    for d in dates:
        r = S.compute(panel, d, book, semis, uni)
        sm.step(r)
        w[d] = STATE_WEIGHT.get(sm.state, 100)
    return pd.Series(w)


def stats(curve, rf_daily, start=10000):
    yrs = (curve.index[-1] - curve.index[0]).days / 365.25
    ret = curve.pct_change().dropna()
    dd = ((curve / curve.cummax()) - 1).min() * 100
    vol = ret.std() * np.sqrt(252) * 100
    excess = ret - rf_daily.reindex(ret.index).fillna(0)
    sharpe = (excess.mean() / ret.std() * np.sqrt(252)) if ret.std() else 0
    return {"final": start * curve.iloc[-1] / curve.iloc[0], "total": (curve.iloc[-1] / curve.iloc[0] - 1) * 100,
            "cagr": ((curve.iloc[-1] / curve.iloc[0]) ** (1 / yrs) - 1) * 100, "maxdd": dd,
            "vol": vol, "sharpe": sharpe}


def curve_from_weights(weight_pct, asset_ret, rf_daily):
    e = (weight_pct / 100.0).reindex(asset_ret.index, method="ffill").shift(1).clip(0, 1).fillna(1.0)
    r = e * asset_ret + (1 - e) * rf_daily
    return (1 + r).cumprod(), e


def main():
    import yfinance as yf
    print("Loading deep history (yfinance + FRED)…", flush=True)
    raw = yf.download(ALL, start=START, auto_adjust=True, progress=False, group_by="ticker")
    px = {tk: raw[tk] for tk in ALL if tk in raw.columns.get_level_values(0)}
    panel = build_panel(px)

    import backtest_regime as BR
    fred3mo = BR._fred("DGS3MO")

    # common daily index from SPY
    spy = px["SPY"]["Close"].dropna()
    idx = spy.index[spy.index >= pd.Timestamp("2012-01-01")]
    rf_daily = (fred3mo.reindex(idx, method="ffill").fillna(0) / 100.0) / 252.0

    dates = [d.strftime("%Y-%m-%d") for d in idx]
    print(f"Running Sentinel state machine daily over {dates[0]} → {dates[-1]} ({len(dates)} days)…", flush=True)
    sw = sentinel_weights(panel, dates)
    sw.index = pd.to_datetime(sw.index)

    # regime path (monthly) reused from backtest_regime, forward-filled + 2mo smoothed
    print("Reconstructing regime path…", flush=True)
    rpx, rfred, rnl = BR.load()
    reg = BR.regime_path(rpx, rfred, rnl)
    reg_sm = reg["score"].rolling(2).mean().fillna(reg["score"])
    reg_eq_monthly = reg_sm.apply(lambda s: BR._band(s)[1])
    reg_eq = reg_eq_monthly.reindex(idx, method="ffill")

    for asset in ("SPY", "QQQ"):
        aret = px[asset]["Close"].reindex(idx).pct_change().fillna(0)
        hold = pd.Series(100.0, index=idx)
        c_hold, _ = curve_from_weights(hold, aret, rf_daily)
        c_sent, e_sent = curve_from_weights(sw.reindex(idx, method="ffill").fillna(100), aret, rf_daily)
        c_reg, e_reg = curve_from_weights(reg_eq.fillna(100), aret, rf_daily)

        print(f"\n=== {asset}: SENTINEL vs BUY&HOLD vs REGIME  ($10k · {idx[0].date()}→{idx[-1].date()} · T-bill cash · no lookahead) ===")
        print(f"  {'Strategy':26}{'Final $':>12}{'Total':>9}{'CAGR':>8}{'MaxDD':>8}{'Vol':>7}{'Sharpe':>8}{'%inMkt':>8}")
        for name, curve, ew in [(f"Buy & hold {asset}", c_hold, hold / 100),
                                ("Sentinel-timed (tactical)", c_sent, e_sent),
                                ("Regime-timed (strategic)", c_reg, e_reg)]:
            s = stats(curve, rf_daily)
            inmkt = ew.reindex(idx, method="ffill").mean() * 100
            print(f"  {name:26}{('$'+format(int(s['final']),',')):>12}{s['total']:>8.0f}%{s['cagr']:>7.1f}%{s['maxdd']:>7.1f}%{s['vol']:>6.0f}%{s['sharpe']:>8.2f}{inmkt:>7.0f}%")
        print(f"  Drawdown through each crash (buy&hold → Sentinel → regime):")
        for nm, a, b in CRASHES:
            a, b = pd.Timestamp(a), pd.Timestamp(b)
            if a < idx[0]:
                continue
            wd = lambda cur: ((cur[(cur.index >= a - pd.Timedelta(days=30)) & (cur.index <= b + pd.Timedelta(days=90))]).pipe(lambda w: ((w / w.cummax()) - 1).min() * 100) if len(cur[(cur.index >= a) & (cur.index <= b)]) else float('nan'))
            print(f"    {nm:16} {wd(c_hold):6.0f}%  →  {wd(c_sent):6.0f}%  →  {wd(c_reg):6.0f}%")


if __name__ == "__main__":
    main()
