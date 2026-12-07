"""factors/sentiment.py — News-sentiment factor (recent-coverage tone).

Reads the signal stored by data/sentiment.store_sentiment_signal:
  - polarity : recency-weighted mean tone of recent headlines, in [-1, 1]
  - buzz     : how many headlines we scored (attention proxy)

News tone is a SOFT, somewhat-noisy signal — real, but weaker than momentum/revisions/13F.
So the polarity → score map is deliberately compressed and clipped (never a runaway ±score).
No coverage / thin coverage → NEUTRAL 50, never a faked signal (house rule).
"""
import numpy as np
from data.sentiment import get_sentiment_signal


def score(ticker: str) -> dict:
    s = get_sentiment_signal(ticker)
    if not s or (s.get("buzz") or 0) < 1:
        return {"score": 50.0, "coverage": 0.0, "degenerate": True,
                "polarity": None, "buzz": 0}

    polarity = s.get("polarity")
    if polarity is None:
        return {"score": 50.0, "coverage": 0.0, "degenerate": True,
                "polarity": None, "buzz": s.get("buzz", 0)}

    # polarity in [-1,1] → score. Compressed (×40) and clipped to [12,88] so an unproven,
    # noisy signal nudges the grade rather than dominating it. A real-world weighted mean of
    # ~+0.4 (clearly upbeat coverage) → ~66; ~-0.4 (clearly bearish) → ~34.
    sc = float(np.clip(50 + polarity * 40, 12, 88))
    return {"score": sc, "coverage": 1.0, "degenerate": False,
            "polarity": round(float(polarity), 3), "buzz": s.get("buzz", 0),
            "pos": s.get("pos", 0), "neg": s.get("neg", 0)}
