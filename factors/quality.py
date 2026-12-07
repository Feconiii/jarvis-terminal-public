"""factors/quality.py — Quality factor: 8 sub-factors including Piotroski & Altman."""
import numpy as np

def score(fin: dict) -> dict:
    def s(val, lo, hi, invert=False):
        if val is None:
            return 50.0
        norm = np.clip((val - lo) / max(hi - lo, 0.001), 0, 1)
        return float((1 - norm) * 100 if invert else norm * 100)

    # No `or <default>` coercion: None must REACH s() so missing data scores neutral 50.
    # (The old `or 0` made a missing debt_to_equity score 100/100; `or 1.81` fabricated
    # a distress-threshold Altman-Z out of thin air.)
    roe       = fin.get("roe")
    gross_m   = fin.get("gross_margin")
    de        = fin.get("debt_to_equity")
    cfo_ni    = fin.get("cfo_to_ni")
    accruals  = fin.get("accruals_ratio")
    piotroski = fin.get("piotroski_score")
    altman_z  = fin.get("altman_z")
    cr        = fin.get("current_ratio")

    # ROE stability (use ROE level as proxy — ideally need 12Q history)
    roe_score      = s(roe, -0.05, 0.35)
    gross_m_score  = s(gross_m, 0, 0.60)
    de_score       = s(de, 0, 200, invert=True)
    cfo_ni_score   = s(cfo_ni, 0, 3.0)
    accruals_score = s(accruals, -0.10, 0.10, invert=True)  # lower accruals = better
    piotroski_sc   = s(piotroski, 0, 9)
    altman_sc      = s(altman_z, 1.0, 4.0)
    cr_score       = s(cr, 0.5, 3.0)

    # COVERAGE (2026-09-08): how many of the 8 inputs were real. A missing input still
    # scores neutral 50 and is averaged in, so without this the composite cannot tell a
    # fully-measured quality score from one that is six-eighths the number 50.
    _inputs = [roe, gross_m, de, cfo_ni, accruals, piotroski, altman_z, cr]
    _cov = sum(1 for v in _inputs if v is not None) / len(_inputs)

    sub = {
        "roe_stability":  roe_score,
        "gross_margin":   gross_m_score,
        "debt_equity":    de_score,
        "cfo_to_ni":      cfo_ni_score,
        "accruals":       accruals_score,
        "piotroski":      piotroski_sc,
        "altman_z":       altman_sc,
        "current_ratio":  cr_score,
    }
    # Average over the REAL sub-scores only. A missing input scores 50, so including
    # it dragged every partially-covered name toward the median and made "unknown"
    # indistinguishable from "average". (2026-09-08)
    _real = [sc for sc, v in zip(sub.values(), _inputs) if v is not None]
    _score = float(np.mean(_real)) if _real else 50.0
    return {"score": _score, "coverage": _cov, **sub}
