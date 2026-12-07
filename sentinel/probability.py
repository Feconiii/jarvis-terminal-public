"""The honest crystal ball — conditional forward-outcome distributions.

Not "the market will drop" (nobody can say that). Instead: "from conditions like TODAY'S, here is
the DISTRIBUTION of what happened next" — calibrated from history, showing the full cone, not a
fake point prediction. This is how a real desk quant talks: probabilities and ranges, never
certainty.

Method (deliberately simple + interpretable, per RESEARCH_INDICATORS.md — no black box): walk all
local history, tag each day with Sentinel's state + a composite danger score, then record SMH's
forward return over N days and whether a >=5% drawdown occurred. Group by state → empirical
P(drop), P(gain), median, and the 10-90 cone. Descriptive base rates, honestly in-sample; as live
data accrues these get re-derived. NOT a fitted model claiming to see the future.

    python3 -m sentinel.probability          # calibration table + today's read (10d horizon)
    python3 -m sentinel.probability 21
"""
from __future__ import annotations

import sqlite3
import sys

from . import signals
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .signals import _i
from .state import StateMachine, LEVELS


def _pct(sorted_vals, q):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def build_history(panel, book, horizon):
    smh = panel["SMH"]
    uni = sorted(set(SEMIS) | {"SPY"})
    dates = [d for d in panel["SPY"]["dates"] if d >= "2023-11-01"]
    sm = StateMachine(persist=1, cooldown=2)
    rows = []
    for d in dates:
        r = signals.compute(panel, d, book, SEMIS, uni)
        sm.step(r)
        i = _i(smh, d)
        if i is None or i + horizon >= len(smh["close"]):
            rows.append({"date": d, "state": sm.state, "tactical": r["tactical"],
                         "fragility": r["fragility"], "fwd": None, "dd": None, "healing": r["healing"]})
            continue
        a, b = smh["close"][i], smh["close"][i + horizon]
        window = [c for c in smh["close"][i + 1:i + horizon + 1] if c]
        fwd = (b / a - 1) if a and b else None
        dd = (min(window) / a - 1) if window and a else None
        rows.append({"date": d, "state": sm.state, "tactical": r["tactical"],
                     "fragility": r["fragility"], "fwd": fwd, "dd": dd, "healing": r["healing"]})
    return rows


def distribution(rows, key_fn):
    """Group rows by key_fn -> outcome stats over rows that have a forward outcome."""
    groups = {}
    for r in rows:
        if r["fwd"] is None:
            continue
        groups.setdefault(key_fn(r), []).append(r)
    out = {}
    for k, g in groups.items():
        fwds = sorted(r["fwd"] for r in g)
        dds = [r["dd"] for r in g if r["dd"] is not None]
        n = len(g)
        out[k] = {"n": n,
                  "p_drop5": sum(1 for r in g if r["dd"] is not None and r["dd"] <= -0.05) / n,
                  "p_gain5": sum(1 for r in fwds if r >= 0.05) / n,
                  "p_up": sum(1 for r in fwds if r > 0) / n,
                  "median": _pct(fwds, 0.5), "p10": _pct(fwds, 0.10), "p90": _pct(fwds, 0.90)}
    return out


def forecast_line(state, dist, horizon):
    d = dist.get(state)
    if not d or d["n"] < 8:
        return f"(not enough historical analogs for {state} to quote odds — n={d['n'] if d else 0})"
    return (f"From {state}, next {horizon} trading days (n={d['n']} historical analogs):\n"
            f"  - {d['p_drop5']*100:.0f}% chance of a 5%+ semis drawdown\n"
            f"  - {d['p_up']*100:.0f}% chance semis are UP · {d['p_gain5']*100:.0f}% chance up 5%+\n"
            f"  - typical (median) move {d['median']*100:+.1f}%, "
            f"likely range {d['p10']*100:+.0f}% to {d['p90']*100:+.0f}% (80% cone)")


def main():
    horizon = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    import json
    from pathlib import Path
    pj = Path(TERMINAL_DB).parent / "portfolio.json"
    book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else SEMIS
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + book)))
    rows = build_history(panel, book, horizon)
    by_state = distribution(rows, lambda r: r["state"])

    print(f"THE CRYSTAL BALL (honest) — SMH forward {horizon}d outcomes by Sentinel state\n"
          f"(base rates from {rows[0]['date']}, in-sample/descriptive — a distribution, not a prophecy)\n")
    order = ["NORMAL", "WATCH", "FRAGILE", "DEFENSIVE", "HIGH_RISK", "RECOVERY_WATCH", "RECOVERY_CONFIRMED"]
    print(f"{'state':20s} {'n':>4s} {'P(-5%)':>7s} {'P(up)':>6s} {'P(+5%)':>7s} {'median':>7s} {'80% cone':>16s}")
    for st in order:
        d = by_state.get(st)
        if not d:
            continue
        cone = f"{d['p10']*100:+.0f}%..{d['p90']*100:+.0f}%"
        print(f"{st:20s} {d['n']:>4d} {d['p_drop5']*100:>6.0f}% {d['p_up']*100:>5.0f}% "
              f"{d['p_gain5']*100:>6.0f}% {d['median']*100:>+6.1f}% {cone:>16s}")

    # today's read = the most recent state in history
    cur = rows[-1]
    print(f"\n>>> TODAY ({cur['date']}): state {cur['state']}, "
          f"tactical {cur['tactical']}, fragility {cur['fragility']}, healing {cur['healing']}/6")
    print(forecast_line(cur["state"], by_state, horizon))
    print("\nRead it like a weather forecast: '30% chance of rain' means carry an umbrella, not")
    print("'it will rain'. The cone is the honest part — the range of what actually happened from here.")


if __name__ == "__main__":
    main()
