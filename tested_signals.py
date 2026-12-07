"""
tested_signals.py — outside ideas that passed this terminal's own test, as Market Brief lines.

WHY (2026-11-14). The owner asked whether the terminal can use anything from Bravos Research's videos.
Six of their signals were graded against their own noise (research/bravos-signals-2026-11-14.md,
script research_bravos.py, pass bar committed before any test ran). Four failed and are NOT here:
the yield curve as a dated 18-month window, net liquidity leading core inflation, the KOSPI
canary, and corporate credit widening while stocks rise. Two held up, and only as what they are:

  TREND GATE   the index vs its 200-day line, with a 2% buffer (in above +2%, out below -2%).
               Measured: it roughly halves the worst fall and costs return on the Nasdaq. A
               survival tool for a margined book, not a return edge. Read, not an instruction.
  MIDTERM      the six months after a US midterm election have been unusually good (19 of 20
               since 1946). Arithmetic about the past, not a forecast, and never a reason to hold
               margin through a breakdown. Shown only inside the 12 months after a midterm.

The measured numbers live in research/bravos_evidence.json (written by research_bravos.py
--write-evidence). The live state is computed here from the terminal's own prices.

HONESTY RULES: fewer than 200 closes, a stale series or a missing evidence file reads "n/a" with
the reason. Nothing here feeds the regime score, Sentinel, or any order.
"""
from __future__ import annotations

import datetime
import json
import logging
import pathlib

log = logging.getLogger(__name__)
ROOT = pathlib.Path(__file__).parent
EVIDENCE_FILE = ROOT / "research" / "bravos_evidence.json"
SOURCE = "research/bravos-signals-2026-11-14.md"

GATE = [("SPY", "S&P 500"), ("QQQ", "Nasdaq-100")]
SMA_N = 200
BAND = 0.02
TICKERS = [t for t, _ in GATE]          # what market_brief must fetch for this module


def load_evidence(path=None):
    try:
        return json.loads(pathlib.Path(path or EVIDENCE_FILE).read_text(encoding="utf-8"))
    except Exception as e:
        log.debug("tested_signals evidence: %s", e)
        return None


# ---------------------------------------------------------------- trend gate

def band_state(series, n=SMA_N, band=BAND):
    """Walk the closes and return the 200-day rule's state today.

    series: [(date, close), ...] oldest -> newest.
    Returns None when there are fewer than n closes. Otherwise a dict with the plain side of the
    line, the % distance, the buffered rule's state (IN / OUT / None if it has never left the
    buffer inside the window), when that state began, and the plain-line crossings over the last
    252 sessions (the whipsaw count)."""
    if not series or len(series) < n:
        return None
    closes = [c for _, c in series]
    dates = [d for d, _ in series]
    run = sum(closes[:n])
    state, since = None, None
    sides = []                      # +1 above / -1 below the plain line, per day with an average
    switch_days = []                # index into sides of every IN<->OUT flip of the buffered rule
    sma = None
    for i in range(n - 1, len(closes)):
        if i >= n:
            run += closes[i] - closes[i - n]
        sma = run / n
        c = closes[i]
        sides.append(1 if c > sma else -1)
        new = "IN" if c > sma * (1 + band) else ("OUT" if c < sma * (1 - band) else state)
        if new != state:
            if state is not None:   # the first decisive reading is not a switch
                switch_days.append(len(sides) - 1)
            state, since = new, dates[i]
    window = min(252, len(sides) - 1)
    last = sides[-(window + 1):]
    crossings = sum(1 for a, b in zip(last, last[1:]) if a != b)
    switches = sum(1 for k in switch_days if k >= len(sides) - window)
    c = closes[-1]
    return {"close": round(c, 2), "sma200": round(sma, 2),
            "pct_vs_line": round((c / sma - 1) * 100, 2),
            "side": "above" if c > sma else "below",
            "state": state, "state_since": since,
            "crossings_12m": crossings, "rule_switches": switches, "sessions": window}


def trend_gate(px, latest, evidence):
    rows = []
    ev_all = (evidence or {}).get("trend_gate") or {}
    for tk, label in GATE:
        s = px.get(tk) or []
        ev = ev_all.get(tk)
        row = {"ticker": tk, "label": label, "evidence": ev}
        if not s:
            row.update(state=None, reason="no prices on file")
        elif s[-1][0] != latest:
            row.update(state=None, reason=f"stale (last close {s[-1][0]}, market {latest})")
        else:
            st = band_state(s)
            if st is None:
                row.update(state=None, reason=f"only {len(s)} closes; the rule needs {SMA_N}")
            else:
                row.update(st)
                row["reason"] = None
        row["line"] = _gate_line(row)
        rows.append(row)
    return rows


def _gate_line(r):
    if r.get("state") is None and r.get("reason"):
        return f"{r['label']} ({r['ticker']}): n/a — {r['reason']}."
    side = (f"{abs(r['pct_vs_line']):.1f}% {r['side']} its 200-day line")
    if r["state"] is None:
        rule = "the 2%-buffer rule has not left the buffer in the data on file"
    else:
        rule = f"the 2%-buffer rule reads {r['state']} since {r['state_since']}"
    whip = (f"it switched {r['rule_switches']} time(s) in the last {r['sessions']} sessions "
            f"(the plain line was crossed {r['crossings_12m']} times)")
    ev = r.get("evidence")
    if ev:
        hist = (f"Measured on the {r['label']} since {ev['since']}: following it cut the worst fall from "
                f"{ev['hold_maxdd']*100:.0f}% to {ev['rule_maxdd']*100:.0f}% (since {ev['recent_since']}: "
                f"{ev['recent_hold_maxdd']*100:.0f}% to {ev['recent_rule_maxdd']*100:.0f}%), at "
                f"{ev['recent_rule_cagr']*100:.1f}%/yr vs {ev['recent_hold_cagr']*100:.1f}%/yr for holding "
                f"since {ev['recent_since']}, switching ~{ev['switches_per_year']:.1f}x a year.")
    else:
        hist = "Measured history: n/a (evidence file missing)."
    return f"{r['label']} ({r['ticker']}): {side}; {rule}; {whip}. {hist}"


# ---------------------------------------------------------------- midterm base rate

def election_day(year):
    """US federal election day: the Tuesday after the first Monday in November."""
    d = datetime.date(year, 11, 1)
    first_monday = d + datetime.timedelta(days=(0 - d.weekday()) % 7)
    return first_monday + datetime.timedelta(days=1)


def last_midterm(today):
    """The most recent midterm election day on or before today (midterm years are 2 mod 4)."""
    y = today.year
    while True:
        if y % 4 == 2 and election_day(y) <= today:
            return election_day(y)
        y -= 1


def midterm(today, px, latest, evidence):
    """The base-rate line, only inside the 12 months after a midterm election. None outside."""
    eday = last_midterm(today)
    done = (today.year - eday.year) * 12 + today.month - eday.month - (1 if today.day < eday.day else 0)
    if done >= 12:              # completed calendar months since election day
        return None
    ev = (evidence or {}).get("midterm")
    spy = px.get("SPY") or []
    base = [c for d, c in spy if d <= eday.isoformat()]
    since = None
    if base and spy and spy[-1][0] == latest and spy[0][0] <= eday.isoformat():
        since = round((spy[-1][1] / base[-1] - 1) * 100, 2)
    month = done + 1
    out = {"election_day": eday.isoformat(), "month": month, "spy_since_pct": since, "evidence": ev}
    move = (f"The S&P is {since:+.1f}% since this one ({eday.isoformat()}), month {month} of 12."
            if since is not None else
            f"S&P move since this one ({eday.isoformat()}): n/a, no fresh SPY close for that date.")
    if ev:
        head = (f"Midterm-year base rate (arithmetic about the past, not a forecast): in the 6 months after "
                f"the {ev['n']} midterm elections {ev['years']} the S&P rose {ev['up_6m']} times, "
                f"avg {ev['mean_6m']*100:+.1f}%, vs {ev['other_mean_6m']*100:+.1f}% for the same months of "
                f"other years. {ev['oos_years']}: up {ev['oos_up_6m']} of {ev['oos_n']}.")
    else:
        head = "Midterm-year base rate: n/a (evidence file missing)."
    p12 = f" (12-month p={ev['p_12m']:.2f})" if ev and ev.get("p_12m") is not None else ""
    tail = (" The measured edge is in the first 6 months." if month <= 6 else
            f" Past month 6 the measured edge is weak{p12}.")
    out["line"] = (f"{head} {move}{tail} It never overrides a breakdown, a breached stop or your margin "
                   f"cushion.")
    return out


# ---------------------------------------------------------------- entry point

def analyze(px, latest, today=None, evidence_path=None):
    """{"trend_gate": [...], "midterm": {...} | None, "source": ..., "evidence_ok": bool}"""
    today = today or datetime.date.today()
    ev = load_evidence(evidence_path)
    return {"trend_gate": trend_gate(px, latest, ev),
            "midterm": midterm(today, px, latest, ev),
            "source": SOURCE,
            "evidence_ok": ev is not None,
            "evidence_generated": (ev or {}).get("generated")}
