"""Multi-sector strength/weakness engine — the 2026-07-24 fix. Fragility was semis-ONLY, so the
Thursday cross-asset warning (VIX +12%, QQQ -1.9%, broad weakness) barely registered while the
semis basket held. This reads EVERY sector's strength, then rolls up to whole-market breadth,
tech-wide health, and contagion (weakness spreading beyond tech). Feeds the broad TACTICAL read
so it can't be blind to a market that's rolling over just because semis lag a day.

All free (SPDR sector ETFs). Per-sector strength 0-100 (higher=stronger); the danger signals
invert it (higher=more dangerous) to match the engine's convention.
"""
from __future__ import annotations

from .signals import _i, _sma, _ret, _clip


def _c(x, lo, hi):
    return max(lo, min(hi, x))

SECTORS = {"Tech": "XLK", "Semis": "SMH", "Comm": "XLC", "Discretionary": "XLY",
           "Financials": "XLF", "Industrials": "XLI", "Energy": "XLE", "Materials": "XLB",
           "Healthcare": "XLV", "Staples": "XLP", "Utilities": "XLU", "RealEstate": "XLRE"}
CYCLICAL = ["XLK", "SMH", "XLC", "XLY", "XLF", "XLI", "XLB"]
DEFENSIVE = ["XLP", "XLU", "XLV"]
TECH = ["XLK", "SMH", "XLC"]      # the tech zone, broader than the semis basket alone


def sector_strength(panel, tk, d):
    """0-100 strength for one sector ETF (higher = stronger). Trend vs 20/50d + RS vs SPY + momo."""
    s, spy = panel.get(tk), panel.get("SPY")
    if not s or (i := _i(s, d)) is None or not s["close"][i]:
        return None
    c = s["close"][i]
    m20, m50 = _sma(s["close"], i, 20), _sma(s["close"], i, 50)
    if m20 is None:
        return None
    sc = 50.0
    sc += 18 if c > m20 else -18
    sc += 12 if (m50 and c > m50) else (-12 if m50 else 0)
    r10 = _ret(s["close"], i, 10)
    if r10 is not None:
        sc += _c(r10 * 400, -20, 20)
    if spy and (j := _i(spy, d)) is not None:
        rs = (_ret(s["close"], i, 20) or 0) - (_ret(spy["close"], j, 20) or 0)
        sc += _c(rs * 300, -15, 15)
    return _clip(sc)


def sector_report(panel, d):
    """Per-sector strength for display (dashboard/brief): the heatmap of who's leading/lagging."""
    out = []
    for name, tk in SECTORS.items():
        st = sector_strength(panel, tk, d)
        if st is not None:
            out.append({"sector": name, "ticker": tk, "strength": round(st, 1),
                        "read": "strong" if st >= 60 else ("weak" if st <= 40 else "neutral")})
    out.sort(key=lambda x: -x["strength"])
    return out


def market_breadth(panel, d):
    """Whole-market participation: how many of the 12 sectors are WEAK. Broad weakness = danger the
    semis-only view misses. This is the signal that would have lit up Thursday 7/23."""
    strengths = [sector_strength(panel, t, d) for t in SECTORS.values()]
    strengths = [s for s in strengths if s is not None]
    if len(strengths) < 8:
        return None
    weak = sum(1 for s in strengths if s < 45)
    frac_weak = weak / len(strengths)
    return _clip(frac_weak * 110), f"{weak}/{len(strengths)} sectors weak"


def tech_weakness(panel, d):
    """Tech-WIDE health (XLK+semis+comm), not just the semis basket — catches his zone rolling over
    even on a day the specific chip names hold. Danger = tech sectors weak."""
    st = [sector_strength(panel, t, d) for t in TECH]
    st = [s for s in st if s is not None]
    if not st:
        return None
    avg = sum(st) / len(st)
    return _clip(100 - avg), f"tech-wide strength {avg:.0f}/100 (XLK/SMH/XLC)"


def contagion(panel, d):
    """'Nowhere to hide' — weakness spreading into DEFENSIVES too. When even utilities/staples/
    healthcare roll over alongside cyclicals, it's a market event, not a rotation. Worst-case tell."""
    defs = [sector_strength(panel, t, d) for t in DEFENSIVE]
    cyc = [sector_strength(panel, t, d) for t in CYCLICAL]
    defs = [s for s in defs if s is not None]
    cyc = [s for s in cyc if s is not None]
    if len(defs) < 2 or len(cyc) < 4:
        return None
    def_avg, cyc_avg = sum(defs) / len(defs), sum(cyc) / len(cyc)
    # danger high when BOTH cyclicals AND defensives are weak (broad, no shelter)
    both_weak = 100 - min(def_avg, cyc_avg + 10)
    return _clip(both_weak), f"cyclicals {cyc_avg:.0f} / defensives {def_avg:.0f}"
