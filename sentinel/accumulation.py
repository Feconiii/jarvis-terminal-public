"""Accumulation detection — the UPSIDE mirror of the distribution engine. Spots the footprint of
big money quietly scooping up a name and coiling it for a markup, from OHLCV alone (no paid
order-flow needed — institutions can't hide size, they can only spread it out, and that spreading
IS the signal; DESK_PLAYBOOK §1).

The melt-up-preparation pattern we're hunting (Wyckoff accumulation → markup):
  - price REFUSES to fall — dips get bought, closes firm (buyers absorbing supply)
  - volume flows in on UP days, dries up on DOWN days (effort vs result)
  - On-Balance Volume rises while price is flat/basing (stealth buying before the move)
  - range contracts + higher lows = coiling, a spring compressing
  - relative strength vs the market quietly turns up
Each sub-signal 0-100 (higher = more accumulation). accumulation_score blends them; None when data
is thin (never a fake read). GRADE before trusting (grade_accum.py) — the distribution signals
taught us theory-plausible ≠ predictive.
"""
from __future__ import annotations

import statistics

from .signals import _i, _sma, _ret, _clip


def accumulation_days(panel, tk, d):
    """Net (accumulation - distribution) days over 25 sessions: up>=0.3% on rising volume is
    accumulation, down<=-0.3% on rising volume is distribution. Net positive = buyers in control."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 26:
        return None
    acc = dist = 0
    for k in range(i - 24, i + 1):
        c0, c1, v0, v1 = s["close"][k - 1], s["close"][k], s["volume"][k - 1], s["volume"][k]
        if None in (c0, c1) or not v0 or not v1:
            continue
        chg = c1 / c0 - 1
        if v1 > v0 and chg >= 0.003:
            acc += 1
        elif v1 > v0 and chg <= -0.003:
            dist += 1
    net = acc - dist
    return _clip(50 + net * 8), f"{acc} accum vs {dist} distrib days (net {net:+d})"


def obv_accumulation(panel, tk, d):
    """On-Balance Volume rising while price is NOT = stealth buying. Compares 20d OBV change
    (normalized by avg volume) to 20d price change. OBV up + price flat/down = the tell."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 21:
        return None
    obv = 0.0
    vols = []
    for k in range(i - 19, i + 1):
        c0, c1, v = s["close"][k - 1], s["close"][k], s["volume"][k]
        if None in (c0, c1) or not v:
            continue
        vols.append(v)
        obv += v if c1 > c0 else (-v if c1 < c0 else 0)
    if len(vols) < 12:
        return None
    obv_norm = obv / (statistics.mean(vols) * len(vols))     # -1..+1-ish
    pret = _ret(s["close"], i, 20) or 0
    # accumulation = OBV strongly positive AND outpacing price (buying not yet reflected in price)
    div = obv_norm - pret * 3
    return _clip(50 + div * 120), f"OBV {obv_norm:+.2f} vs price {pret:+.1%} (div {div:+.2f})"


def ad_line(panel, tk, d):
    """Chaikin Accumulation/Distribution line slope over 20d: money-flow multiplier
    [(close-low)-(high-close)]/(high-low) × volume, cumulative. Rising = buying into the close."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 21:
        return None
    ad = []
    run = 0.0
    for k in range(i - 19, i + 1):
        h, lo, c, v = s["high"][k], s["low"][k], s["close"][k], s["volume"][k]
        if None in (h, lo, c) or not v or h == lo:
            continue
        run += ((c - lo) - (h - c)) / (h - lo) * v
        ad.append(run)
    if len(ad) < 12:
        return None
    # slope sign & magnitude, normalized by its own range
    slope = ad[-1] - ad[0]
    rng = max(ad) - min(ad) or 1
    return _clip(50 + slope / rng * 50), f"A/D line slope {'+' if slope>0 else ''}{slope/rng:.2f}"


def effort_result(panel, tk, d):
    """Volume on UP days vs DOWN days over 10 sessions. >55% of volume on up days = demand
    overwhelming supply (the buy-side mirror of our distribution up/down-volume signal)."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 11:
        return None
    up = tot = 0.0
    for k in range(i - 9, i + 1):
        c0, c1, v = s["close"][k - 1], s["close"][k], s["volume"][k]
        if None in (c0, c1) or not v:
            continue
        tot += v
        if c1 > c0:
            up += v
    if tot == 0:
        return None
    share = up / tot
    return _clip((share - 0.45) / 0.30 * 100), f"up-volume share {share:.0%} (10d)"


def coiling(panel, tk, d):
    """The spring compressing: range CONTRACTING (recent 10d range < prior 20d) AND higher lows
    (recent low > prior low). Tight base + rising floor = accumulation preparing a breakout."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 30:
        return None
    recent = [c for c in s["close"][i - 9:i + 1] if c]
    prior = [c for c in s["close"][i - 29:i - 9] if c]
    if len(recent) < 6 or len(prior) < 12:
        return None
    r_rng = (max(recent) - min(recent)) / statistics.mean(recent)
    p_rng = (max(prior) - min(prior)) / statistics.mean(prior)
    contracting = p_rng > 0 and r_rng < p_rng * 0.8
    higher_low = min(recent) > min(prior)
    score = (55 if contracting else 20) + (30 if higher_low else 0)
    return _clip(score), f"range {r_rng:.1%} vs {p_rng:.1%}{' , higher lows' if higher_low else ''}"


def rs_turn(panel, tk, d, bench="SPY"):
    """Relative strength vs the market turning UP — 5d RS better than 20d RS = the name starting
    to lead. Quiet outperformance is the earliest accumulation tell."""
    s, b = panel.get(tk), panel.get(bench)
    if not s or not b:
        return None
    i, j = _i(s, d), _i(b, d)
    if i is None or j is None:
        return None
    r5, r20 = _ret(s["close"], i, 5), _ret(s["close"], i, 20)
    b5, b20 = _ret(b["close"], j, 5), _ret(b["close"], j, 20)
    if None in (r5, r20, b5, b20):
        return None
    rs_now, rs_then = r5 - b5, r20 - b20
    turn = rs_now - rs_then / 4     # short-term RS accelerating vs the 20d pace
    return _clip(50 + turn * 800), f"RS 5d {rs_now:+.1%} vs 20d {rs_then:+.1%}"


ACCUM_WEIGHTS = {"obv": .24, "accum_days": .20, "effort_result": .18, "ad_line": .14,
                 "coiling": .14, "rs_turn": .10}


def accumulation_score(panel, tk, d):
    subs = {"obv": obv_accumulation(panel, tk, d), "accum_days": accumulation_days(panel, tk, d),
            "effort_result": effort_result(panel, tk, d), "ad_line": ad_line(panel, tk, d),
            "coiling": coiling(panel, tk, d), "rs_turn": rs_turn(panel, tk, d)}
    avail = {k: v for k, v in subs.items() if v is not None}
    if not avail or sum(ACCUM_WEIGHTS[k] for k in avail) < 0.5:
        return None
    tot = sum(ACCUM_WEIGHTS[k] for k in avail)
    score = round(sum(v[0] * ACCUM_WEIGHTS[k] for k, v in avail.items()) / tot, 1)
    # phase read: coiling base vs already breaking out
    s = panel.get(tk)
    i = _i(s, d)
    phase = "accumulating"
    if i is not None and i >= 20 and s["close"][i]:
        hi20 = max(c for c in s["close"][i - 19:i + 1] if c)
        if s["close"][i] >= hi20 * 0.99 and score >= 60:
            phase = "breaking out (markup)"
    return {"score": score, "phase": phase,
            "subs": {k: {"score": round(v[0], 1), "detail": v[1]} for k, v in avail.items()}}
