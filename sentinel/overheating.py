"""Overheating / profit-taking detector — the SELL-side mirror of accumulation, aimed squarely at
The owner's #1 documented leak: riding winners up then giving the gains back (no
systematic exit rules). This does NOT scream SELL (overbought stays overbought in uptrends, and a
sell-signal on every RSI>70 would yank him out of his best winners early). It flags EXTREME
overextension + attaches the historical base rate, so the action is 'protect the gain / tighten the
stop', not 'dump it'.

Per-ticker overextension signals from OHLCV (higher = more stretched/overheated). None on thin data.
"""
from __future__ import annotations

import statistics

from .signals import _i, _sma, _ret, _clip


def rsi(panel, tk, d, n=14):
    """Wilder-ish RSI. >70 overbought, >80 extreme. The classic (and classically premature) gauge."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < n + 1:
        return None
    gains, losses = [], []
    for k in range(i - n + 1, i + 1):
        if s["close"][k] is None or s["close"][k - 1] is None:
            continue
        ch = s["close"][k] - s["close"][k - 1]
        gains.append(max(ch, 0)); losses.append(max(-ch, 0))
    if len(gains) < n * 0.7:
        return None
    ag, al = statistics.mean(gains), statistics.mean(losses)
    if al == 0:
        r = 100.0
    else:
        r = 100 - 100 / (1 + ag / al)
    # score: RSI 60->0, 70->40, 80->75, 90+->100
    return _clip((r - 60) * 3.3), f"RSI {r:.0f}"


def extension(panel, tk, d):
    """How far above its 20- and 50-day averages — the 'rubber band' stretch. Far above = due to snap."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or not s["close"][i]:
        return None
    m20, m50 = _sma(s["close"], i, 20), _sma(s["close"], i, 50)
    if m20 is None:
        return None
    c = s["close"][i]
    ext20 = c / m20 - 1
    ext50 = (c / m50 - 1) if m50 else ext20
    # +8% above 20d = stretched, +20% = extreme
    score = _clip((ext20 - 0.05) / 0.20 * 100 * 0.6 + (ext50 - 0.08) / 0.30 * 100 * 0.4)
    return score, f"{ext20:+.0%} vs 20d, {ext50:+.0%} vs 50d"


def velocity(panel, tk, d):
    """Parabolic move — big % gain in a short window. The faster it ran, the harder it tends to snap."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None:
        return None
    r10, r20 = _ret(s["close"], i, 10), _ret(s["close"], i, 20)
    if r10 is None:
        return None
    # +15% in 10d = hot, +35% = parabolic
    score = _clip((r10 - 0.08) / 0.27 * 100)
    detail = f"+{r10:.0%} 10d" + (f", +{r20:.0%} 20d" if r20 is not None else "")
    return score, detail


def consec_up(panel, tk, d):
    """Streak of up days + share of up days in last 10 — exhaustion builds as buyers get used up."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 11:
        return None
    streak = 0
    for k in range(i, i - 8, -1):
        if s["close"][k] is not None and s["close"][k - 1] is not None and s["close"][k] > s["close"][k - 1]:
            streak += 1
        else:
            break
    ups = sum(1 for k in range(i - 9, i + 1)
              if s["close"][k] is not None and s["close"][k - 1] is not None and s["close"][k] > s["close"][k - 1])
    score = _clip(streak * 14 + (ups - 5) * 6)
    return score, f"{streak}-day up streak, {ups}/10 up"


def volume_climax(panel, tk, d):
    """Blow-off top tell: a big up day on huge volume (>1.8x avg) AFTER a run = buyers exhausting
    into a crescendo. The classic exhaustion signature."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or i < 21:
        return None
    best = 0
    detail = "no climax"
    for k in range(i - 2, i + 1):
        va = _sma(s["volume"], k, 20)
        if not va or not s["volume"][k] or s["close"][k] is None or s["close"][k - 1] is None:
            continue
        volr = s["volume"][k] / va
        up = s["close"][k] > s["close"][k - 1]
        r20 = _ret(s["close"], k, 20) or 0
        if up and volr >= 1.8 and r20 > 0.10:
            sc = _clip((volr - 1.5) * 60)
            if sc > best:
                best, detail = sc, f"{volr:.1f}x avg volume up-day after +{r20:.0%} run"
    return (best, detail) if best else (0.0, "no climax")


OVERHEAT_WEIGHTS = {"rsi": .22, "extension": .26, "velocity": .22, "consec_up": .12, "volume_climax": .18}


def overheat_score(panel, tk, d):
    subs = {"rsi": rsi(panel, tk, d), "extension": extension(panel, tk, d),
            "velocity": velocity(panel, tk, d), "consec_up": consec_up(panel, tk, d),
            "volume_climax": volume_climax(panel, tk, d)}
    avail = {k: v for k, v in subs.items() if v is not None}
    if not avail or sum(OVERHEAT_WEIGHTS[k] for k in avail) < 0.5:
        return None
    tot = sum(OVERHEAT_WEIGHTS[k] for k in avail)
    score = round(sum(v[0] * OVERHEAT_WEIGHTS[k] for k, v in avail.items()) / tot, 1)
    return {"score": score,
            "subs": {k: {"score": round(v[0], 1), "detail": v[1]} for k, v in avail.items()}}


def suggested_stop(panel, tk, d):
    """A gain-locking trailing stop: recent swing low (10d), or ~8% below current, whichever is
    higher (tighter). The 'let it run but don't give it all back' level — fits his let-winners-run
    binary style far better than a sell command."""
    s = panel.get(tk)
    if not s or (i := _i(s, d)) is None or not s["close"][i]:
        return None
    low10 = min(c for c in s["close"][max(0, i - 9):i + 1] if c is not None)
    price = s["close"][i]
    stop = max(low10, price * 0.92)
    return {"price": round(price, 2), "stop": round(stop, 2), "give_back_pct": round((stop / price - 1) * 100, 1)}
