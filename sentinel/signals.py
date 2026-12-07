"""Sentinel signal engine v1 — pure functions, daily resolution (intraday refinements layer on
later; same formulas). Two composites 0-100 (higher = more danger): tactical_market_risk and
semis_fragility. Every sub-signal returns (score, detail) or None when data is insufficient —
a None is EXCLUDED and weights renormalize; missing never fakes neutral (house rule).

Input panel: {ticker: {"dates": [...asc...], "close": [...], "high": [...], "low": [...],
"volume": [...]}} — source-agnostic; replay feeds it daily bars, live feeds it the same shape.
"""
from __future__ import annotations

import statistics
from bisect import bisect_right
from datetime import date

# ---- staleness guard (2026-07-26) --------------------------------------------------
# THE BUG THIS FIXES: _i() returned "last bar on or before d" with NO age limit, so a
# ticker that stopped updating upstream was silently forward-filled forever and read as
# CURRENT. Live case: Yahoo froze ^VIX3M (and ^MOVE) on 2026-07-17; through the week the
# book fell -6.6%, vix_term_structure scored 0-7/100 ("deep contango = calm") against a
# week-old VIX3M. A panic detector pinned to calm by dead data.
#
# House rule (module docstring): missing never fakes neutral. A stale bar IS missing.
# Too old -> None -> the sub-signal is excluded and the composite renormalizes, and the
# ticker is RECORDED in _STALE so the staleness is visible rather than merely absent.
#
# 5 calendar days: tolerates every legitimate gap (weekend = 2-3d, holiday weekend = 4d)
# while catching a real freeze. Exact-date matches (replay/graders) short-circuit at age 0.
MAX_STALE_DAYS = 5

_DATE_CACHE: dict[str, date] = {}


def _d(s: str) -> date:
    v = _DATE_CACHE.get(s)
    if v is None:
        v = _DATE_CACHE[s] = date.fromisoformat(s)
    return v


def _age(series: dict, d: str) -> int | None:
    """Calendar days between d and the last bar at/before it. None if d precedes the series."""
    k = bisect_right(series["dates"], d) - 1
    return None if k < 0 else (_d(d) - _d(series["dates"][k])).days


def _i(series: dict, d: str, max_stale_days: int | None = MAX_STALE_DAYS) -> int | None:
    """Index of the last date <= d, or None if before series start OR staler than
    max_stale_days (pass None to disable the age check for genuine history lookups)."""
    dates = series["dates"]
    k = bisect_right(dates, d) - 1
    if k < 0:
        return None
    bar = dates[k]
    if max_stale_days is None or bar == d:      # fast path: exact bar, age 0
        return k
    return k if (_d(d) - _d(bar)).days <= max_stale_days else None


MAX_MISSED_SESSIONS = 1     # missing 2+ consecutive sessions = a dark feed, not a holiday


def stale_tickers(panel: dict, d: str, reference: str = "SPY") -> dict[str, dict]:
    """Every panel ticker running behind the tape as of d. Scans the WHOLE panel (not just
    tickers a signal happened to touch) so a dark feed is REPORTED, not merely absent.

    Staleness is measured in MISSED TRADING SESSIONS against the reference ticker's calendar,
    not calendar days: a weekend inflates a day-count while no session was actually missed, and
    holidays would otherwise need endless tuning. Sessions are exact and self-calibrating —
    ^VIX3M was 4 sessions dark by 2026-07-24 but only 4 calendar days, which a day-based guard
    waves through. The reference itself has no calendar to compare against, so it falls back to
    the day guard (a stale SPY means the whole feed is down)."""
    ref = panel.get(reference)
    ref_dates = [x for x in ref["dates"] if x <= d] if ref and ref.get("dates") else []
    out = {}
    for tk, s in panel.items():
        if not s.get("dates"):
            continue
        k = bisect_right(s["dates"], d) - 1
        if k < 0:
            continue
        last, age = s["dates"][k], _age(s, d)
        if tk == reference or not ref_dates:
            if age is not None and age > MAX_STALE_DAYS:
                out[tk] = {"last_bar": last, "missed_sessions": None, "age_days": age}
            continue
        missed = sum(1 for x in ref_dates if x > last)      # sessions the tape printed, this didn't
        if missed > MAX_MISSED_SESSIONS:
            out[tk] = {"last_bar": last, "missed_sessions": missed, "age_days": age}
    return out


def _sma(vals: list, i: int, n: int) -> float | None:
    if i + 1 < n:
        return None
    window = [v for v in vals[i - n + 1: i + 1] if v is not None]
    return statistics.mean(window) if len(window) >= n * 0.8 else None


def _ret(vals: list, i: int, n: int) -> float | None:
    if i < n or vals[i] is None or vals[i - n] in (None, 0):
        return None
    return vals[i] / vals[i - n] - 1


def _clip(x: float) -> float:
    return max(0.0, min(100.0, x))


# ---------- sub-signals (score 0-100, higher = worse) ----------

def spy_trend(panel, d):
    s = panel.get("SPY")
    if not s or (i := _i(s, d)) is None:
        return None
    c, m5, m20 = s["close"][i], _sma(s["close"], i, 5), _sma(s["close"], i, 20)
    if m5 is None or m20 is None:
        return None
    score = (40 if c < m5 else 0) + (40 if c < m20 else 0)
    m20_prev = _sma(s["close"], i - 3, 20) if i >= 3 else None
    if m20_prev and m20 < m20_prev:
        score += 20
    return _clip(score), f"SPY {c:.0f} vs 5d {m5:.0f} / 20d {m20:.0f}"


def spy_weak_close(panel, d):
    """Where in the day's range has SPY been closing? Bottom of range = distribution."""
    s = panel.get("SPY")
    if not s or (i := _i(s, d)) is None or i < 2:
        return None
    pos = []
    for k in (i - 2, i - 1, i):
        h, lo, c = s["high"][k], s["low"][k], s["close"][k]
        if None in (h, lo, c) or h == lo:
            continue
        pos.append((c - lo) / (h - lo))
    if not pos:
        return None
    avg = statistics.mean(pos)
    return _clip((0.6 - avg) / 0.6 * 100), f"3d avg close position {avg:.0%} of day range"


def vix_signal(panel, d):
    s = panel.get("^VIX")
    if not s or (i := _i(s, d)) is None:
        return None
    v = s["close"][i]
    score = _clip((v - 14) * 4)                       # 14→0, 39→100
    chg = _ret(s["close"], i, 1)
    if chg is not None and chg > 0.15:
        score = _clip(score + 25)                     # expansion day bonus
    return score, f"VIX {v:.1f}" + (f" (+{chg:.0%} 1d)" if chg and chg > 0.15 else "")


def breadth(panel, d, tickers):
    above = tot = 0
    for tk in tickers:
        s = panel.get(tk)
        if not s or (i := _i(s, d)) is None:
            continue
        m20 = _sma(s["close"], i, 20)
        if m20 is None or s["close"][i] is None:
            continue
        tot += 1
        above += s["close"][i] > m20
    if tot < max(5, len(tickers) * 0.4):
        return None
    pct = above / tot
    return _clip((1 - pct) * 100), f"{above}/{tot} above 20d MA"


def credit(panel, d):
    """HYG vs TLT 5-day: junk bonds underperforming treasuries = risk appetite draining."""
    h, t = panel.get("HYG"), panel.get("TLT")
    if not h or not t:
        return None
    ih, it = _i(h, d), _i(t, d)
    if ih is None or it is None:
        return None
    rh, rt = _ret(h["close"], ih, 5), _ret(t["close"], it, 5)
    if rh is None or rt is None:
        return None
    spread = rh - rt
    return _clip(-spread * 3000), f"HYG-TLT 5d spread {spread:+.2%}"


def semis_rs(panel, d):
    """SMH vs SPY relative strength, 5d + 20d — leadership cracks before price does."""
    m, s = panel.get("SMH"), panel.get("SPY")
    if not m or not s:
        return None
    im, is_ = _i(m, d), _i(s, d)
    if im is None or is_ is None:
        return None
    parts, details = [], []
    for n, w in ((5, 0.6), (20, 0.4)):
        rm, rs_ = _ret(m["close"], im, n), _ret(s["close"], is_, n)
        if rm is None or rs_ is None:
            continue
        rel = rm - rs_
        parts.append((_clip(-rel * (2000 if n == 5 else 800)), w))
        details.append(f"{n}d {rel:+.1%}")
    if not parts:
        return None
    score = sum(p * w for p, w in parts) / sum(w for _, w in parts)
    return score, "SMH vs SPY " + ", ".join(details)


def semis_breadth(panel, d, semis):
    r = breadth(panel, d, semis)
    if r is None:
        return None
    return r[0], "semis " + r[1]


def semis_lows(panel, d, semis):
    """Leaders breaking TOGETHER: % of semis making a fresh 10-day low today."""
    lows = tot = 0
    for tk in semis:
        s = panel.get(tk)
        if not s or (i := _i(s, d)) is None or i < 10 or s["close"][i] is None:
            continue
        window = [v for v in s["close"][i - 10: i] if v is not None]
        if not window:
            continue
        tot += 1
        lows += s["close"][i] <= min(window)
    if tot < 5:
        return None
    return _clip(lows / tot * 160), f"{lows}/{tot} semis at 10d lows"


def correlation(panel, d, book):
    """Avg pairwise correlation of book names' 10d returns — rising toward 1 = one trade."""
    rets = {}
    for tk in book:
        s = panel.get(tk)
        if not s or (i := _i(s, d)) is None or i < 11:
            continue
        r = [_ret(s["close"], k, 1) for k in range(i - 9, i + 1)]
        if all(v is not None for v in r):
            rets[tk] = r
    names = list(rets)
    if len(names) < 5:
        return None
    cors = []
    for a in range(len(names)):
        for b in range(a + 1, len(names)):
            try:
                cors.append(statistics.correlation(rets[names[a]], rets[names[b]]))
            except statistics.StatisticsError:
                continue
    if not cors:
        return None
    avg = statistics.mean(cors)
    return _clip((avg - 0.25) / 0.55 * 100), f"avg pairwise corr {avg:.2f} ({len(names)} names)"


def book_accel(panel, d, book):
    """Is the book's bleeding accelerating? 3d return vs 10d pace."""
    r3s, r10s = [], []
    for tk in book:
        s = panel.get(tk)
        if not s or (i := _i(s, d)) is None:
            continue
        r3, r10 = _ret(s["close"], i, 3), _ret(s["close"], i, 10)
        if r3 is not None:
            r3s.append(r3)
        if r10 is not None:
            r10s.append(r10)
    if len(r3s) < 5 or len(r10s) < 5:
        return None
    a3, a10 = statistics.mean(r3s), statistics.mean(r10s)
    daily3, daily10 = a3 / 3, a10 / 10
    score = _clip(-daily3 * 4000) if daily3 < daily10 and daily3 < 0 else _clip(-daily3 * 2000)
    return score, f"book 3d {a3:+.1%} vs 10d {a10:+.1%}"


# ---------- volume / flow footprints (institutions leave tracks in volume before price) ----------

def distribution_days(panel, d, ticker="SPY"):
    """IBD-style: down ≥0.2% on volume higher than the prior day = institutions selling.
    Count in trailing 25 sessions. 0-3 normal · 4-5 caution · 6+ the door is crowded."""
    s = panel.get(ticker)
    if not s or (i := _i(s, d)) is None or i < 26:
        return None
    n = 0
    for k in range(i - 24, i + 1):
        c0, c1, v0, v1 = s["close"][k - 1], s["close"][k], s["volume"][k - 1], s["volume"][k]
        if None in (c0, c1) or not v0 or not v1:
            continue
        if c1 / c0 - 1 <= -0.002 and v1 > v0:
            n += 1
    score = {0: 0, 1: 5, 2: 15, 3: 30, 4: 55, 5: 70}.get(n, 90)
    return score, f"{ticker} {n} distribution days / 25 sessions"


def updown_volume(panel, d, tickers, label):
    """Where is the basket's volume going? Share of total volume traded on UP days over 10
    sessions. <40% = supply overwhelming demand (distribution); >60% = accumulation."""
    up = tot = 0.0
    used = 0
    for tk in tickers:
        s = panel.get(tk)
        if not s or (i := _i(s, d)) is None or i < 11:
            continue
        ok = False
        for k in range(i - 9, i + 1):
            c0, c1, v = s["close"][k - 1], s["close"][k], s["volume"][k]
            if None in (c0, c1) or not v:
                continue
            tot += v
            ok = True
            if c1 > c0:
                up += v
        used += ok
    if used < 5 or tot == 0:
        return None
    share = up / tot
    return _clip((0.55 - share) / 0.30 * 100), f"{label} up-volume share {share:.0%} (10d, {used} names)"


def heavy_weak_closes(panel, d, ticker="SMH"):
    """Selling into liquidity: sessions in the last 5 with volume ≥1.3× its 20d average AND a
    close in the bottom 30% of the day's range — big players using strength/liquidity to exit."""
    s = panel.get(ticker)
    if not s or (i := _i(s, d)) is None or i < 25:
        return None
    n = 0
    for k in range(i - 4, i + 1):
        h, lo, c, v = s["high"][k], s["low"][k], s["close"][k], s["volume"][k]
        va = _sma(s["volume"], k, 20)
        if None in (h, lo, c) or not v or not va or h == lo:
            continue
        if v >= 1.3 * va and (c - lo) / (h - lo) <= 0.30:
            n += 1
    return _clip(n * 30), f"{ticker} {n}/5 heavy-volume weak closes"


# ---------- research-backed additions (2026-07-20: indicator review + desk playbook) ----------

def vix_term_structure(panel, d):
    """VIX / VIX3M. Contango (ratio <1) = calm, the normal state. Backwardation (>1) = panic:
    near-term fear priced above medium-term — historically preceded ~all major drawdowns and
    fires rarely (low false-alarm cost). Its RESOLUTION back to contango is a strong buy-relief
    signal, so this feeds Trigger AND Recovery (Bollerslev-adjacent / VIX-term-structure lit)."""
    v, v3 = panel.get("^VIX"), panel.get("^VIX3M")
    if not v or not v3:
        return None
    iv, i3 = _i(v, d), _i(v3, d)
    if iv is None or i3 is None or not v["close"][iv] or not v3["close"][i3]:
        return None
    ratio = v["close"][iv] / v3["close"][i3]
    # 0.90 (deep contango) -> 0 ; 1.00 (flat) -> ~67 ; >1.05 (backwardation) -> ~100
    return _clip((ratio - 0.90) / 0.15 * 100), f"VIX/VIX3M {ratio:.3f} ({'BACKWARDATION' if ratio>=1 else 'contango'})"


def variance_risk_premium(panel, d):
    """VRP = implied variance (VIX^2) - realized variance (SPY, 21d annualized). Bollerslev,
    Tauchen & Zhou (2009). Normally POSITIVE (you're paid to hold risk). When it COMPRESSES or
    goes negative, realized vol is outrunning what's priced — the cushion is gone, stress is
    real not just feared. We score the danger as low/negative VRP."""
    v, s = panel.get("^VIX"), panel.get("SPY")
    if not v or not s:
        return None
    iv, is_ = _i(v, d), _i(s, d)
    if iv is None or is_ is None or is_ < 21 or not v["close"][iv]:
        return None
    rets = []
    for k in range(is_ - 20, is_ + 1):
        r = _ret(s["close"], k, 1)
        if r is not None:
            rets.append(r)
    if len(rets) < 15:
        return None
    import math
    realized_var = statistics.pvariance(rets) * 252 * 10000     # annualized, in "vol points^2"
    implied_var = v["close"][iv] ** 2
    vrp = implied_var - realized_var
    # healthy VRP ~ +100..+300; compressing toward 0 or negative = danger
    return _clip((150 - vrp) / 250 * 100), f"VRP {vrp:.0f} (impl {implied_var:.0f} - real {realized_var:.0f})"


def defensive_leadership(panel, d):
    """Utilities/Staples/Healthcare (XLU/XLP/XLV) outperforming SPY = quiet risk-off vote the
    tape flashes BEFORE price confirms (intermarket / sector-rotation lit). Defensives leading
    while the index still holds is a classic late-cycle / pre-top tell."""
    s = panel.get("SPY")
    if not s or (is_ := _i(s, d)) is None:
        return None
    rs = []
    for tk in ("XLU", "XLP", "XLV"):
        dsec = panel.get(tk)
        if not dsec or (i := _i(dsec, d)) is None:
            continue
        rsec, rspy = _ret(dsec["close"], i, 10), _ret(s["close"], is_, 10)
        if rsec is not None and rspy is not None:
            rs.append(rsec - rspy)
    if len(rs) < 2:
        return None
    lead = statistics.mean(rs)
    return _clip(lead * 1500), f"defensives vs SPY 10d {lead:+.1%}"


def breadth_divergence(panel, d, tickers):
    """The purest topping tell: index holding near its highs WHILE participation rots underneath.
    SPY within 3% of its 20d high but universe breadth weak = the 'generals leading, troops
    retreating' divergence that precedes real tops (Dow theory / distribution)."""
    s = panel.get("SPY")
    if not s or (i := _i(s, d)) is None or i < 20:
        return None
    hi20 = max(c for c in s["close"][i - 19:i + 1] if c is not None)
    if not s["close"][i] or not hi20:
        return None
    near_high = s["close"][i] / hi20 >= 0.97
    br = breadth(panel, d, tickers)
    if br is None:
        return None
    breadth_weak = br[0]        # already 0-100, higher = weaker
    if not near_high:
        return 0.0, f"SPY {100*(s['close'][i]/hi20-1):.1f}% from 20d high (no divergence)"
    # index near highs + weak breadth = dangerous divergence
    return _clip(breadth_weak), f"SPY near 20d high BUT {br[1]} — divergence"


# ---------- composites ----------

# Weights EVIDENCE-CALIBRATED 2026-07-20 by grade_signals.py (in-sample, SMH, 2.7yr) + theory.
# The grader's verdict: quiet STRUCTURAL signals (defensive-sector leadership, breadth
# divergence, semis-breadth/RS deterioration, credit) carry the real directional edge; LOUD
# panic signals (raw VIX level, distribution days, weak closes, up/down volume) are largely
# CONTRARIAN at 10-42d horizons — when they scream, price usually bounces. So the loud signals
# are demoted to CONFIRMATION weight (they still matter inside a persistent cluster, which is
# what the state machine requires), and the structural signals lead. Not curve-fit: the reweight
# matches the desk-playbook theory AND the grade, the strongest combination. Needs walk-forward.
TACTICAL_WEIGHTS = {"spy_trend": .14, "breadth": .12, "credit": .12, "defensive_lead": .14,
                    "breadth_diverge": .08, "correlation": .06, "book_accel": .06,
                    "vix": .05, "spy_weak_close": .04, "spy_dist_days": .06,
                    "book_updown_vol": .06, "vix_term": .04, "vrp": .03}
# Cross-asset channels (crossasset.py) deliberately carry NO danger weight — evidence, not theory:
#   grade_crossasset (3/5/10d, on SMH and SPY): only dollar_stress (rankcorr -.117, edge -1.8%)
#   and em_stress (-.079, -1.7%) graded correct-signed at all. carry_unwind graded INVERTED
#   (edge +3.7% at 10d) and fires ~2% of days (~13 firings in 673) — too rare for the grade to
#   resolve either way. Then the decisive test: adding dollar_stress .06 + em_stress .04 here left
#   the 683-session scorecard BYTE-IDENTICAL — same 8 catches, 7 false alarms, same time-defensive.
#   A weight that changes no outcome is theater, so it was reverted. The channels are REPORTED on
#   every surface (visible, not hidden) and re-gradeable when a second carry episode exists.
# tech_weakness added 2026-07-25 — the multi-sector fix. It caught the 7/23 tech-rotation
# breakdown (tech-wide strength -> 0) that the semis-only view missed; graded correct-signed
# (rank -0.110, 32% drawdown capture). market_breadth/contagion graded weak/wrong-signed so they
# are computed for CONTEXT (the sector heatmap) but carry no danger weight.
FRAGILITY_WEIGHTS = {"semis_rs": .18, "semis_breadth": .16, "semis_lows": .10,
                     "tech_weakness": .12, "defensive_lead": .10, "breadth_diverge": .06,
                     "correlation": .05, "book_accel": .04, "smh_dist_days": .05,
                     "semis_updown_vol": .04, "smh_weak_closes": .02, "vix_term": .04, "vrp": .02}


def compute(panel: dict, d: str, book: list[str], semis: list[str], universe: list[str]) -> dict:
    # Drop dark feeds BEFORE signalling. Exclusion is driven by the session count (exact) rather
    # than _i()'s calendar-day backstop (which waves through a 4-session freeze that spans only
    # 4 days — the real ^VIX3M case on 2026-07-24). A dropped ticker makes its sub-signals return
    # None, which the blend excludes and renormalizes: missing never fakes neutral (house rule).
    stale = stale_tickers(panel, d)
    if stale:
        panel = {tk: s for tk, s in panel.items() if tk not in stale}

    subs = {
        "spy_trend": spy_trend(panel, d),
        "spy_weak_close": spy_weak_close(panel, d),
        "vix": vix_signal(panel, d),
        "breadth": breadth(panel, d, universe),
        "credit": credit(panel, d),
        "semis_rs": semis_rs(panel, d),
        "semis_breadth": semis_breadth(panel, d, semis),
        "semis_lows": semis_lows(panel, d, semis),
        "correlation": correlation(panel, d, book),
        "book_accel": book_accel(panel, d, book),
        "spy_dist_days": distribution_days(panel, d, "SPY"),
        "smh_dist_days": distribution_days(panel, d, "SMH"),
        "book_updown_vol": updown_volume(panel, d, book, "book"),
        "semis_updown_vol": updown_volume(panel, d, semis, "semis"),
        "smh_weak_closes": heavy_weak_closes(panel, d, "SMH"),
        "vix_term": vix_term_structure(panel, d),
        "vrp": variance_risk_premium(panel, d),
        "defensive_lead": defensive_leadership(panel, d),
        "breadth_diverge": breadth_divergence(panel, d, universe),
    }
    # multi-sector engine (2026-07-24 fix — was semis-blind). Import lazily to avoid a cycle.
    try:
        from . import sectors as _SEC
        subs["market_breadth"] = _SEC.market_breadth(panel, d)
        subs["tech_weakness"] = _SEC.tech_weakness(panel, d)
        subs["contagion_sectors"] = _SEC.contagion(panel, d)
    except Exception:
        pass
    # cross-asset / carry channels (2026-07-26) — closes the FX/dollar/Japan/EM blind spot.
    # GRADED by grade_crossasset.py before any weighting: only dollar_stress and em_stress
    # graded correct-signed across 3/5/10d horizons. carry_unwind fires ~2% of days (~13
    # firings in 673) — too rare for the grade to resolve either way, so it is REPORTED, never
    # weighted. Reporting an ungraded channel is honest; weighting one is not.
    try:
        from . import crossasset as _CA
        for _name, _fn in _CA.CHANNELS.items():
            subs[_name] = _fn(panel, d)
        subs["simultaneity"] = _CA.simultaneity(panel, d)
    except Exception:
        pass

    def blend(weights):
        avail = {k: subs[k] for k in weights if subs[k] is not None}
        if not avail or sum(weights[k] for k in avail) < 0.5:
            return None          # majority of the composite missing → no honest score
        tot = sum(weights[k] for k in avail)
        return round(sum(subs[k][0] * weights[k] for k in avail) / tot, 1)

    # positive healing evidence — required to CONFIRM a recovery (a falling danger score is
    # merely the absence of bad news; confirmation needs presence of good news)
    healing = sum(1 for k in ("breadth", "semis_breadth", "semis_rs", "spy_trend",
                              "semis_updown_vol", "smh_dist_days")
                  if subs.get(k) is not None and subs[k][0] < 40)

    return {
        "date": d,
        "tactical": blend(TACTICAL_WEIGHTS),
        "fragility": blend(FRAGILITY_WEIGHTS),
        "healing": healing,
        "stale": stale,
        "subs": {k: {"score": round(v[0], 1), "detail": v[1]} for k, v in subs.items() if v is not None},
    }
