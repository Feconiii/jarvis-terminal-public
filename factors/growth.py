"""factors/growth.py — Growth factor: 5 sub-factors."""
import numpy as np

def score(fin: dict) -> dict:
    def s(val, lo, hi):
        if val is None:
            return 50.0
        return float(np.clip((val - lo) / max(hi - lo, 0.001) * 100, 0, 100))

    # No `or 0` coercion: None must reach s() so missing data scores neutral 50, not
    # "0% growth" (which s() maps to a bearish 20-33).
    rev_yoy   = fin.get("revenue_growth_yoy")
    earn_yoy  = fin.get("earnings_growth_yoy")
    rev_qoq   = fin.get("revenue_growth_qoq")   # acceleration
    rd_exp    = fin.get("rd_expense")
    mc        = fin.get("market_cap")
    ps        = fin.get("ps_ratio")
    revenue   = (mc / ps) if (mc and ps and ps > 0) else None
    rd_int    = (rd_exp / revenue) if (rd_exp is not None and revenue and revenue > 0) else None
    fcf_y     = fin.get("fcf_yield")

    # COVERAGE (2026-09-08) — see factors/quality.py for why.
    _inputs = [rev_yoy, earn_yoy, rev_qoq, rd_int, fcf_y]
    _cov = sum(1 for v in _inputs if v is not None) / len(_inputs)

    sub = {
        "revenue_yoy":        s(rev_yoy,  -0.10, 0.40),
        "earnings_yoy":       s(earn_yoy, -0.20, 0.60),
        "rev_acceleration":   s(rev_qoq,  -0.10, 0.20),
        "rd_intensity":       s(rd_int,    0,    0.20),
        "fcf_growth":         s(fcf_y,     0,    0.08),
    }
    # Average over the REAL sub-scores only. A missing input scores 50, so including
    # it dragged every partially-covered name toward the median and made "unknown"
    # indistinguishable from "average". (2026-09-08)
    _real = [sc for sc, v in zip(sub.values(), _inputs) if v is not None]
    _score = float(np.mean(_real)) if _real else 50.0
    return {"score": _score, "coverage": _cov, **sub}
