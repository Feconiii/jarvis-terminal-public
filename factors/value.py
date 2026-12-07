"""factors/value.py — Value factor: 6 sub-factors."""
import numpy as np

def score(fin: dict) -> dict:
    def inv_score(val, lo, hi):
        if val is None or val <= 0:
            return 50.0
        return float(np.clip((1 - (val - lo) / max(hi - lo, 0.001)) * 100, 0, 100))

    def pos_score(val, lo, hi):
        if val is None:
            return 50.0
        return float(np.clip((val - lo) / max(hi - lo, 0.001) * 100, 0, 100))

    # No `or <default>` coercion: None reaches the scorers -> neutral 50. The old
    # `mc or 1` / `revenue or 1` fabricated one-dollar companies that drove fake extremes.
    pe    = fin.get("pe_ratio")
    pb    = fin.get("pb_ratio")
    ev_eb = fin.get("ev_ebitda")
    fcf_y = fin.get("fcf_yield")
    ps    = fin.get("ps_ratio")
    mc    = fin.get("market_cap")
    ev    = fin.get("enterprise_value") or mc
    # buybacks/dividends: absent in filings genuinely means "none paid" -> 0 is honest here
    buybacks = fin.get("buybacks") or 0
    divs     = fin.get("dividends_paid") or 0
    revenue  = (mc / ps) if (mc and ps and ps > 0) else None

    # Shareholder yield = (buybacks + dividends) / market cap
    sh_yield = (buybacks + divs) / mc if mc else None
    # Sales to EV
    sales_to_ev = (revenue / ev) if (revenue is not None and ev and ev > 0) else None
    # Earnings yield = 1 / PE (PE is None when EPS is missing OR negative -> neutral)
    earn_yield = (1 / pe) if (pe and pe > 0) else (None if pe is None else 0)

    # COVERAGE (2026-09-08) — see factors/quality.py for why.
    _inputs = [earn_yield, pb, fcf_y, ev_eb, sh_yield, sales_to_ev]
    _cov = sum(1 for v in _inputs if v is not None) / len(_inputs)

    sub = {
        "earnings_yield": pos_score(earn_yield, 0, 0.12),
        "book_to_price":  inv_score(pb,   0, 10),
        "fcf_yield":      pos_score(fcf_y, 0, 0.08),
        "ev_ebitda_inv":  inv_score(ev_eb, 0, 30),
        "sh_yield":       pos_score(sh_yield, 0, 0.05),
        "sales_to_ev":    pos_score(sales_to_ev, 0, 0.5),
    }
    # Average over the REAL sub-scores only. A missing input scores 50, so including
    # it dragged every partially-covered name toward the median and made "unknown"
    # indistinguishable from "average". (2026-09-08)
    _real = [sc for sc, v in zip(sub.values(), _inputs) if v is not None]
    _score = float(np.mean(_real)) if _real else 50.0
    return {"score": _score, "coverage": _cov, **sub}
