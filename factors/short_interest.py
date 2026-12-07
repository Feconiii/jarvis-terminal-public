"""factors/short_interest.py — Short Interest factor: 3 sub-factors.
For LONGS: declining short interest scores higher.
For SHORTS/PUTS: increasing short interest scores higher.
"""
import numpy as np
from database import get_conn
from datetime import datetime, timedelta

def score(fin: dict, for_short: bool = False) -> dict:
    si_pct   = fin.get("short_pct_float") or 0
    si_ratio = fin.get("short_ratio") or 0
    ticker   = fin.get("ticker","")

    # PRIMARY: FINRA short-volume ratio (free, fresh, no crumb). Centered on the universe
    # MEDIAN (≈0.55, not a hardcoded guess) so an average name scores ~50; only a genuinely
    # ELEVATED ratio reads bearish. For longs low ratio is good; for shorts high ratio is good.
    try:
        from data.short_finra import get_short_ratio, get_short_baseline
        fr = get_short_ratio(ticker)
    except Exception:
        fr = None
    if fr is not None:
        dev = fr - get_short_baseline()
        s = (50.0 - dev * 300) if not for_short else (50.0 + dev * 300)
        return {"score": float(np.clip(s, 5, 95)), "coverage": 1.0,
                "finra_ratio": round(fr, 3), "source": "finra"}

    # Missing short data -> NEUTRAL, not falsely favorable. Yahoo .info often returns
    # nothing (the "Invalid Crumb" errors); treating "no data" as "no short interest =
    # bullish" was silently inflating longs that simply had no data.
    if not si_pct and not si_ratio:
        return {"score": 50.0, "coverage": 0.0, "si_pct": 50, "days_cover": 50,
                "si_change": 50, "no_data": True}

    # Get trend from DB snapshots
    si_change = _get_si_change(ticker)

    # Sub-factor 1: Short % of float
    # For longs: low SI is good. For shorts: high SI is good.
    si_pct_score = float(np.clip(si_pct / 0.30 * 100, 0, 100))
    if not for_short:
        si_pct_score = 100 - si_pct_score

    # Sub-factor 2: Days to cover (short ratio)
    dtc_score = float(np.clip(si_ratio / 10 * 100, 0, 100))
    if not for_short:
        dtc_score = 100 - dtc_score

    # Sub-factor 3: Change in short interest
    change_score = 50 + (si_change * 200) if si_change else 50
    if not for_short:
        change_score = 100 - change_score
    change_score = float(np.clip(change_score, 0, 100))

    sub = {
        "si_pct":    si_pct_score,
        "days_cover": dtc_score,
        "si_change": change_score,
    }
    return {"score": np.mean(list(sub.values())), "coverage": 1.0, **sub}

def _get_si_change(ticker: str) -> float | None:
    if not ticker:
        return None
    cutoff = (datetime.now() - timedelta(days=30)).date().isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT short_pct_float, date FROM short_interest WHERE ticker=? AND date >= ? ORDER BY date DESC LIMIT 5",
            (ticker, cutoff)
        ).fetchall()
    if len(rows) < 2:
        return None
    newest = rows[0]["short_pct_float"] or 0
    oldest = rows[-1]["short_pct_float"] or 0
    if oldest == 0:
        return None
    return (newest - oldest) / oldest
