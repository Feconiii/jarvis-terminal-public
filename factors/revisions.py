"""factors/revisions.py — Estimate Revisions factor (the Zacks-style signal).

Reads the real revision signal stored by data/estimates.store_revision_signal:
  - breadth: net analysts revising EPS up vs down last 30d, (up-down)/(up+down) in [-1,1]
  - drift:   how far the consensus EPS estimate itself moved (current vs 90d / 30d ago)

Up-revisions + a rising consensus = the single most reliable analyst signal there is. Thin
coverage (small caps, off-index discoveries) → NEUTRAL 50, never a faked signal.
"""
import numpy as np
from data.estimates import get_revision_signal


def score(ticker: str) -> dict:
    s = get_revision_signal(ticker)
    if not s or (s.get("n_analysts") or 0) < 1:
        return {"score": 50.0, "coverage": 0.0, "degenerate": True,
                "breadth": None, "drift": None}

    breadth = s.get("breadth_y")
    if breadth is None:
        breadth = s.get("breadth_q")
    drift = s.get("drift_90d")
    if drift is None:
        drift = s.get("drift_30d")

    parts, weights = [], []
    if breadth is not None:
        parts.append(float(np.clip(50 + 50 * breadth, 0, 100)))   # +1 → 100, -1 → 0
        weights.append(0.6)
    if drift is not None:
        parts.append(float(np.clip(50 + drift * 500, 5, 95)))     # +9% → 95, -9% → 5
        weights.append(0.4)
    if not parts:
        return {"score": 50.0, "coverage": 0.0, "degenerate": True,
                "breadth": None, "drift": None}

    composite = float(np.average(parts, weights=weights))
    return {"score": composite, "coverage": len(parts) / 2.0, "degenerate": False,
            "breadth": round(breadth, 3) if breadth is not None else None,
            "drift": round(drift, 4) if drift is not None else None,
            "up30": s.get("up30"), "down30": s.get("down30")}
