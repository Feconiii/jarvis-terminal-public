"""factors/insider.py — Insider Activity factor: 3 sub-factors.
Net dollar flow, CEO/CFO weighting 3x, cluster buy bonus.
"""
import numpy as np
from data.sec_data import get_insider_summary

def score(ticker: str) -> dict:
    summary = get_insider_summary(ticker, days=90)

    net_flow    = summary.get("net_flow", 0)       # positive = net buying
    ceo_cfo     = summary.get("ceo_cfo_buys", 0)
    cluster     = summary.get("cluster_buy", False)
    buy_count   = summary.get("buy_count", 0)
    sell_count  = summary.get("sell_count", 0)

    if buy_count == 0 and sell_count == 0:
        # No data — use sector median
        return {"score": 50.0, "coverage": 0.0, "net_flow_score": 50,
                "ceo_cfo_score": 50, "cluster_score": 50, "no_data": True}

    # Sub-factor 1: Net dollar flow (CEO/CFO buys weighted 3x)
    weighted_flow = net_flow * (3 if ceo_cfo > 0 else 1)
    flow_score = float(np.clip(50 + weighted_flow / 500_000 * 30, 0, 100))

    # Sub-factor 2: CEO/CFO open-market purchase count
    ceo_score = float(np.clip(50 + ceo_cfo * 15, 0, 100))

    # Sub-factor 3: Cluster buy bonus
    cluster_score = 85.0 if cluster else (60.0 if buy_count >= 2 else 45.0)

    sub = {"net_flow_score": flow_score, "ceo_cfo_score": ceo_score, "cluster_score": cluster_score}
    return {"score": np.mean(list(sub.values())), "coverage": 1.0, **sub,
            "net_flow": net_flow, "ceo_cfo_buys": ceo_cfo, "cluster_buy": cluster}
