"""factors/institutional.py — Superinvestor Ownership factor (13F cloning).

Reads institutional_holdings (populated by data/superinvestors.py from 13F filings of a
curated set of proven investors). Rewards stocks that proven funds OWN and are ADDING to;
penalizes ones they're dumping. Three sub-signals:
  - breadth: how many superinvestors hold it (6+ = elite conviction)
  - flow:    net adding vs trimming this quarter
  - fresh:   brand-new conviction positions this quarter
No superinvestor owns it → NEUTRAL 50 (absence of smart money ≠ a negative).
"""
import numpy as np
from database import get_conn


def score(ticker: str) -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT fund_name, shares_held, prev_shares, change_shares "
            "FROM institutional_holdings WHERE ticker=?", (ticker,)
        ).fetchall()

    if not rows:
        return {"score": 50.0, "coverage": 0.0, "num_funds": 0, "adds": 0,
                "trims": 0, "new": 0}

    rows = [dict(r) for r in rows]
    n_funds = len(set(r["fund_name"] for r in rows))
    n_adds = sum(1 for r in rows if (r.get("change_shares") or 0) > 0)
    n_trims = sum(1 for r in rows if (r.get("change_shares") or 0) < 0)
    n_new = sum(1 for r in rows if (r.get("prev_shares") or 0) == 0 and (r.get("change_shares") or 0) > 0)

    # Recentred at 50 so ANY superinvestor holding flat scores ABOVE the unheld neutral.
    # The old weighted-average formula scored a stock held by 1-2 funds ~23-32 — i.e.
    # appearing in Buffett's book made the composite WORSE than being invisible, until
    # ~4 funds piled in. Being held is a positive; the flow term handles the dumping case.
    breadth_bonus = 25.0 * min(n_funds / 6, 1.0)                 # 6+ superinvestors = max
    flow_delta    = 30.0 * (n_adds - n_trims) / max(n_funds, 1)  # net add/trim tilt
    fresh_bonus   = 15.0 * min(n_new / 2, 1.0)                   # 2+ fresh buys = max

    composite = float(np.clip(50.0 + breadth_bonus + flow_delta + fresh_bonus, 0, 100))
    return {"score": composite, "coverage": 1.0, "num_funds": n_funds, "adds": n_adds,
            "trims": n_trims, "new": n_new}
