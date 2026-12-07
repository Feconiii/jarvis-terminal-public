"""factors/momentum.py — Momentum factor: 6 sub-factors."""
import numpy as np
import pandas as pd
from data.market_data import get_price_history
from data.universe import get_sector_etf

def score(ticker: str, sector: str = "Unknown") -> dict:
    prices = get_price_history(ticker)
    if prices.empty or len(prices) < 63:
        return _neutral()

    close = prices["close"].dropna() if "close" in prices.columns else prices["adj_close"].dropna()
    if len(close) < 63:
        return _neutral()

    def safe_ret(n_ago_start, n_ago_end=0):
        # None on failure — a fabricated "0% return" is not neutral (it scores 33-43),
        # it silently tilts the .30-weight factor bearish. _to_score maps None -> 50.
        try:
            p_end   = close.iloc[-1-n_ago_end]  if n_ago_end  < len(close) else close.iloc[0]
            p_start = close.iloc[-1-n_ago_start] if n_ago_start < len(close) else close.iloc[0]
            return (p_end / p_start - 1) if p_start > 0 else None
        except Exception:
            return None

    # Sub-factor 1: 12M-1M return (skip last month — George & Hwang 2004)
    # Under a year of history this ABSTAINS (None -> 50) rather than measuring whatever window
    # exists and scoring it on the annual scale. The old fallback read a 4-month move as if it
    # were a 12-month trend, so a young name up 40% since listing scored like a year-long
    # compounder — a plausible default in place of missing data, which is banned everywhere else
    # in this codebase. Graded before changing (backtest_young_names.py): performance-neutral
    # (ABSTAIN vs FALLBACK -0.02%/mo, t=-0.16) because momentum inside the young cohort is noise
    # anyway (-2.04%/mo, t=-0.69, N=276 name-months). It is a correctness fix, not an edge claim.
    ret_12m_1m = safe_ret(252, 21) if len(close) >= 252 else None
    # Sub-factor 2: 6M return
    ret_6m = safe_ret(126)
    # Sub-factor 3: 3M return
    ret_3m = safe_ret(63)
    # Sub-factor 4: Acceleration (recent 3M minus older 3M)
    ret_3m_prior = safe_ret(126, 63)
    acceleration = (ret_3m - ret_3m_prior) if (ret_3m is not None and ret_3m_prior is not None) else None
    # Sub-factor 5: 52-week high proximity
    high_52w = close.iloc[-252:].max() if len(close) >= 252 else close.max()
    proximity_52w = close.iloc[-1] / high_52w if high_52w > 0 else None
    # Sub-factor 6: Relative strength vs sector ETF (missing ETF history -> unknown, not
    # "0% ETF return" — that once gave every stock in a sector a silent haircut whenever
    # that sector ETF's fetch failed)
    sector_etf = get_sector_etf(sector)
    rel_strength = None
    try:
        etf_prices = get_price_history(sector_etf)
        if not etf_prices.empty and ret_6m is not None:
            etf_close = etf_prices["close"].dropna() if "close" in etf_prices.columns else etf_prices["adj_close"].dropna()
            if len(etf_close) >= 5:
                etf_6m = etf_close.iloc[-1] / etf_close.iloc[max(-126, -len(etf_close))] - 1
                rel_strength = ret_6m - etf_6m
    except Exception:
        pass

    # COVERAGE (2026-09-08): _to_score() maps None -> 50, so a name with two real
    # return windows and four gaps scores identically to a fully-measured one.
    _inputs = [ret_12m_1m, ret_6m, ret_3m, acceleration, proximity_52w, rel_strength]
    _cov = sum(1 for v in _inputs if v is not None) / len(_inputs)

    sub = {
        "ret_12m_1m":   _to_score(ret_12m_1m, -0.30, 0.50),
        "ret_6m":        _to_score(ret_6m,     -0.20, 0.40),
        "ret_3m":        _to_score(ret_3m,     -0.15, 0.30),
        "acceleration":  _to_score(acceleration,-0.15,0.20),
        "proximity_52w": _to_score(proximity_52w, 0.70, 1.0),
        "rel_strength":  _to_score(rel_strength, -0.15, 0.20),
    }
    # Average over the REAL sub-scores only. A missing input scores 50, so including
    # it dragged every partially-covered name toward the median and made "unknown"
    # indistinguishable from "average". (2026-09-08)
    _real = [sc for sc, v in zip(sub.values(), _inputs) if v is not None]
    _score = float(np.mean(_real)) if _real else 50.0
    return {"score": _score, "coverage": _cov, **sub}

def _to_score(val, lo, hi):
    if val is None or hi == lo:
        return 50.0
    return float(np.clip((val - lo) / (hi - lo) * 100, 0, 100))

def _neutral():
    return {"score": 50.0, "coverage": 0.0, "ret_12m_1m": 50, "ret_6m": 50, "ret_3m": 50,
            "acceleration": 50, "proximity_52w": 50, "rel_strength": 50}
