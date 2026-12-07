"""Cross-asset / carry-unwind engine (2026-07-26). Closes Sentinel's biggest blind spot: the
universe was US equities + credit ETFs + VIX + sectors — no FX, no dollar, no Japan, no EM, no
24/7 read. A yen-carry unwind is a *deleveraging* event: it hits leveraged, crowded, high-beta
books FIRST, which is a precise description of this book. Arriving only once it shows in US
equity prices means arriving late — the exact failure mode of 2026-07-24.

THE TEMPLATE (Aug 2024, verified against our own stored data):
    BoJ hiked 2024-07-31; by 2024-08-05 VIX spiked 180% to 65 — the largest one-day jump on
    record. But USD/JPY had ALREADY rolled from 161.33 (07-10) to 152.67 (07-31) — the yen was
    strengthening for three weeks BEFORE the hike and before equities broke. N225 -25% and
    SMH -24% off their July highs by 08-05. That early FX turn is the warning; the equity crash
    is the confirmation. Per BIS/post-mortems the trigger is FX REVERSAL, ESPECIALLY WHEN FAST.

SIGN CONVENTION (the trap in this module — get it wrong and the signal is inverted):
    JPY=X is USD/JPY. It FALLING means fewer yen per dollar = the yen STRENGTHENING = carry
    unwinding = DANGER. Verified against Aug 2024 above. Every signal here is rate-of-change
    based, not level based: the yen sitting at a 40-year LOW (163.8 in July 2026) means carry is
    still ON and funding risk assets — that is the loaded setup, NOT the all-clear.

All tickers free/keyless on the Yahoo pipe already in use. Scores are 0-100 DANGER (higher =
worse) to match the engine's convention; None when data is insufficient (never a faked neutral).
Weights are decided by grade_signals.py, never by theory alone — see WEIGHTS note at the bottom.
"""
from __future__ import annotations

from .signals import _i, _sma, _ret, _clip

# Yahoo symbols. FXY (yen ETF) is the fallback if the FX pair is unavailable — note FXY moves
# INVERSELY to JPY=X (FXY up = yen stronger), handled explicitly in yen_move().
YEN_PAIR, YEN_ETF = "JPY=X", "FXY"
NIKKEI, JAPAN_ETF = "^N225", "EWJ"
DOLLAR, GOLD, EM, BANKS, CRYPTO = "UUP", "GLD", "EEM", "KRE", "BTC-USD"


def yen_move(panel, d, n=5):
    """Yen appreciation over n sessions as a POSITIVE percentage (yen getting stronger).
    Returns (pct, source) or None. Prefers the FX pair; falls back to the ETF with the sign
    flipped. This is the primitive every carry signal is built on, isolated so the sign
    convention lives in exactly one place."""
    p = panel.get(YEN_PAIR)
    if p and (i := _i(p, d)) is not None:
        r = _ret(p["close"], i, n)
        if r is not None:
            return -r, YEN_PAIR          # USD/JPY down => yen up
    e = panel.get(YEN_ETF)
    if e and (i := _i(e, d)) is not None:
        r = _ret(e["close"], i, n)
        if r is not None:
            return r, YEN_ETF            # FXY up => yen up
    return None


def carry_unwind(panel, d):
    """THE headline cross-asset signal. Fast yen appreciation is the kill switch; Japanese equity
    weakness confirms that leveraged positions are actually being liquidated rather than the yen
    merely drifting. Scored on SPEED (5d + 10d), never on level.

    Calibration from the 2024 episode: by 08-02, 5d yen appreciation was ~+2.3% and 10d ~+4.3%
    with N225 already -8% over 10d. ~+1.5%/5d is a real move, ~+4%/5d is violent."""
    ym5 = yen_move(panel, d, 5)
    ym10 = yen_move(panel, d, 10)
    if ym5 is None and ym10 is None:
        return None
    parts, bits = [], []
    if ym5 is not None:
        parts.append((_clip(ym5[0] * 100 / 4.0 * 100), 0.60))     # +4% over 5d -> 100
        bits.append(f"yen {ym5[0]:+.1%} 5d")
    if ym10 is not None:
        parts.append((_clip(ym10[0] * 100 / 7.0 * 100), 0.40))    # +7% over 10d -> 100
        bits.append(f"{ym10[0]:+.1%} 10d")
    fx = sum(p * w for p, w in parts) / sum(w for _, w in parts)

    # Japanese equity confirmation — leveraged unwinds show up in Tokyo first.
    jp = None
    for tk in (NIKKEI, JAPAN_ETF):
        s = panel.get(tk)
        if s and (i := _i(s, d)) is not None:
            r10 = _ret(s["close"], i, 10)
            if r10 is not None:
                jp = r10
                bits.append(f"{tk} {r10:+.1%} 10d")
                break
    if jp is None:
        return _clip(fx), "carry: " + ", ".join(bits) + " (no Japan confirm)"
    # A fast yen WITH Tokyo falling is the real thing; a fast yen alone is a warning, not an event.
    confirm = _clip(-jp * 100 / 8.0 * 100)                        # -8% over 10d -> 100
    return _clip(fx * 0.70 + confirm * 0.30), "carry: " + ", ".join(bits)


def dollar_stress(panel, d):
    """A fast-RISING dollar is global funding stress — dollar liabilities get more expensive and
    risk assets de-rate. Distinct from the yen channel: the yen is the funding leg, the dollar is
    the scarcity leg. Both can bite at once."""
    s = panel.get(DOLLAR)
    if not s or (i := _i(s, d)) is None:
        return None
    r10 = _ret(s["close"], i, 10)
    m50 = _sma(s["close"], i, 50)
    if r10 is None:
        return None
    sc = _clip(r10 * 100 / 2.5 * 100)                             # +2.5% in 10d = a real squeeze
    if m50 and s["close"][i] and s["close"][i] > m50:
        sc = _clip(sc + 10)
    return sc, f"USD {r10:+.1%} 10d"


def flight_to_safety(panel, d):
    """Gold AND treasuries bid while equities fall = money leaving risk wholesale, not rotating
    within it. Requires equities actually falling, so a gold bull market on its own doesn't
    masquerade as fear."""
    spy = panel.get("SPY")
    if not spy or (i := _i(spy, d)) is None:
        return None
    rs = _ret(spy["close"], i, 10)
    if rs is None or rs >= 0:
        return 0.0, f"SPY {rs:+.1%} 10d (no flight)"
    havens, bits = [], []
    for tk in (GOLD, "TLT"):
        s = panel.get(tk)
        if s and (j := _i(s, d)) is not None:
            r = _ret(s["close"], j, 10)
            if r is not None:
                havens.append(r)
                bits.append(f"{tk} {r:+.1%}")
    if not havens:
        return None
    avg = sum(havens) / len(havens)
    if avg <= 0:
        return 0.0, f"havens flat/down ({', '.join(bits)}) — no flight"
    return _clip(avg * 100 / 4.0 * 100), f"SPY {rs:+.1%} while " + ", ".join(bits)


def em_stress(panel, d):
    """Emerging markets are the other end of the carry trade — cheap yen/dollar funding flows
    there for yield. EM breaking down relative to SPY is one of the three channels the unwind
    literature says move TOGETHER (with HY spreads and the yen)."""
    e, spy = panel.get(EM), panel.get("SPY")
    if not e or not spy:
        return None
    i, j = _i(e, d), _i(spy, d)
    if i is None or j is None:
        return None
    re_, rs = _ret(e["close"], i, 10), _ret(spy["close"], j, 10)
    if re_ is None or rs is None:
        return None
    rel = re_ - rs
    return _clip(-rel * 100 / 4.0 * 100), f"EEM vs SPY {rel:+.1%} 10d"


def funding_stress(panel, d):
    """Regional banks (KRE) are the domestic funding/credit canary — they broke first in March
    2023 and lead when credit tightens. Complements the HY-vs-treasuries credit signal with an
    equity-market read on the same worry."""
    k, spy = panel.get(BANKS), panel.get("SPY")
    if not k or not spy:
        return None
    i, j = _i(k, d), _i(spy, d)
    if i is None or j is None:
        return None
    rk, rs = _ret(k["close"], i, 10), _ret(spy["close"], j, 10)
    if rk is None or rs is None:
        return None
    rel = rk - rs
    return _clip(-rel * 100 / 5.0 * 100), f"KRE vs SPY {rel:+.1%} 10d"


def crypto_canary(panel, d):
    """BTC is the only thing here that trades 24/7 — its unique value is the WEEKEND and overnight
    read, when every other feed is dark and the state machine is otherwise flying blind. As the
    most liquid pure-risk asset it de-risks early in a liquidity event. Treated as a liquidity
    proxy, NOT a view on crypto."""
    b = panel.get(CRYPTO)
    if not b or (i := _i(b, d)) is None or i < 20:
        return None
    c = b["close"][i]
    r5 = _ret(b["close"], i, 5)
    if c is None or r5 is None:
        return None
    window = [v for v in b["close"][i - 19:i + 1] if v]
    if not window:
        return None
    dd = c / max(window) - 1                                      # drawdown off the 20d high
    sc = _clip(max(-r5 * 100 / 10.0, -dd * 100 / 15.0) * 100)     # -10%/5d or -15% off high -> 100
    return sc, f"BTC {r5:+.1%} 5d, {dd:+.1%} off 20d high"


# ---------- rollups for reporting + the simultaneity check ----------

CHANNELS = {"carry_unwind": carry_unwind, "dollar_stress": dollar_stress,
            "flight_to_safety": flight_to_safety, "em_stress": em_stress,
            "funding_stress": funding_stress, "crypto_canary": crypto_canary}

# A channel is "lit" at 55: comfortably above noise but below the 70 the state machine treats as
# severe, so the simultaneity count can rise BEFORE any single channel screams.
LIT = 55.0


def cross_asset_report(panel, d):
    """Per-channel read for display (dashboard/brief/snapshot) — the cross-asset equivalent of
    the sector heatmap. Always returns a row per channel so a MISSING channel is visibly missing
    rather than silently absent (house rule)."""
    out = []
    for name, fn in CHANNELS.items():
        try:
            r = fn(panel, d)
        except Exception:
            r = None
        if r is None:
            out.append({"channel": name, "score": None, "detail": "n/a — data unavailable",
                        "read": "n/a"})
        else:
            sc = round(r[0], 1)
            out.append({"channel": name, "score": sc, "detail": r[1],
                        "read": "LIT" if sc >= LIT else ("warm" if sc >= 35 else "calm")})
    out.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0)))
    return out


def simultaneity(panel, d):
    """The unwind literature's central pattern: high-yield spreads, EM stress and yen strength all
    move TOGETHER, within DAYS (2008, 2011, 2020, Aug-2024) — three channels at once is a
    different animal from any one alone. Counts lit channels and scores the CLUSTER, which is why
    it can register before a single channel is extreme."""
    lit, total, names = 0, 0, []
    for name, fn in CHANNELS.items():
        try:
            r = fn(panel, d)
        except Exception:
            r = None
        if r is None:
            continue
        total += 1
        if r[0] >= LIT:
            lit += 1
            names.append(name)
    if total < 3:
        return None
    frac = lit / total
    return _clip(frac * 130), (f"{lit}/{total} cross-asset channels lit"
                               + (f" ({', '.join(names)})" if names else ""))


# WEIGHTS: deliberately NOT wired into TACTICAL_WEIGHTS/FRAGILITY_WEIGHTS here. The project rule
# is "NEVER re-weight without a grade" (grade_signals.py) — the 2026-07-25 sector work shipped
# tech_weakness at .12 only after it graded correct-signed, and kept market_breadth/contagion as
# CONTEXT ONLY because they graded weak/wrong-signed. These channels are computed and REPORTED
# from day one so they are visible; any danger weight comes only after `sentinel.grade_crossasset`.
