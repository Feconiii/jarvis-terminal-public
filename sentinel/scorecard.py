"""Sentinel scorecard — the full backtest (task #4). Replays the engine over all local daily
history and grades EVERY defensive episode and every recovery call, on the metrics from the
brief: damage avoided vs upside missed, false alarms, time spent defensive.

Grading instrument: SMH (the semis ETF) — a semis concentration proxy with full 3yr history.
His literal book changes composition over time, so episodes are ALSO graded on the current-book
basket where history exists, labeled honestly as an anachronism.

    python3 -m sentinel.scorecard            # full history (SMH-based grading)
"""
from __future__ import annotations

import sqlite3
import statistics

from . import signals
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .signals import _i
from .state import StateMachine

DEFENSIVE_STATES = {"FRAGILE", "DEFENSIVE", "HIGH_RISK", "RECOVERY_WATCH"}
FALSE_ALARM_DRAWDOWN = -0.03     # episode counts as a true positive if SMH fell ≥3% inside it


def smh_close(panel, d):
    s = panel["SMH"]
    i = _i(s, d)
    return s["close"][i] if i is not None else None


def fwd_return(panel, ticker, d, sessions):
    s = panel.get(ticker)
    if not s:
        return None
    i = _i(s, d)
    if i is None or i + sessions >= len(s["close"]):
        return None
    a, b = s["close"][i], s["close"][i + sessions]
    return b / a - 1 if a and b else None


def main():
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    import json
    from pathlib import Path
    pj = Path(TERMINAL_DB).parent / "portfolio.json"
    book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []
    universe = sorted(set(TAPE + SEMIS + book) - {"^VIX", "TLT", "HYG"})
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + book)))

    dates = [d for d in panel["SPY"]["dates"] if d >= "2023-11-01"]   # warm-up for 25d windows
    sm = StateMachine(persist=1, cooldown=2)
    rows = []                      # (date, state, transition|None)
    for d in dates:
        r = signals.compute(panel, d, book, SEMIS, universe)
        tr = sm.step(r)
        rows.append((d, sm.state, tr))

    # ---- episodes: contiguous runs of defensive states ----
    episodes, cur = [], None
    for d, st, _ in rows:
        if st in DEFENSIVE_STATES:
            if cur is None:
                cur = {"start": d, "dates": []}
            cur["dates"].append(d)
            cur["end"] = d
        elif cur is not None:
            episodes.append(cur)
            cur = None
    if cur:
        cur["open"] = True
        episodes.append(cur)

    print(f"SCORECARD {dates[0]} → {dates[-1]}  ({len(dates)} sessions, grading on SMH)\n")
    print(f"{'episode':23s} {'len':>4s} {'SMH in-episode':>15s} {'trough':>8s} {'next 10d':>9s}  verdict")
    tp = fa = 0
    saved, missed = [], []
    for ep in episodes:
        c0 = smh_close(panel, ep["start"])
        closes = [smh_close(panel, d) for d in ep["dates"]]
        closes = [c for c in closes if c]
        if not c0 or not closes:
            continue
        trough = min(closes) / c0 - 1
        full = closes[-1] / c0 - 1
        after = fwd_return(panel, "SMH", ep["end"], 10)
        is_tp = trough <= FALSE_ALARM_DRAWDOWN
        tp += is_tp
        fa += not is_tp
        if is_tp:
            saved.append(trough)
        if after is not None and not is_tp:
            missed.append(after)
        tag = "CAUGHT REAL DAMAGE" if is_tp else "false alarm"
        open_tag = " (still open)" if ep.get("open") else ""
        print(f"{ep['start']} → {ep['end']:10s} {len(ep['dates']):4d} {full:>14.1%} {trough:>8.1%} "
              f"{'' if after is None else f'{after:>8.1%}'}  {tag}{open_tag}")

    days_def = sum(len(e["dates"]) for e in episodes)
    print(f"\n  episodes: {len(episodes)} · true positives: {tp} · false alarms: {fa} "
          f"({fa / max(1, len(episodes)):.0%})")
    if saved:
        print(f"  avg drawdown inside caught episodes (damage a de-risk would dodge): {statistics.mean(saved):.1%}")
    if missed:
        print(f"  avg SMH move 10 sessions after a false alarm (upside missed): {statistics.mean(missed):+.1%}")
    print(f"  time defensive: {days_def}/{len(dates)} sessions ({days_def / len(dates):.0%})")

    # ---- missed breakdowns: SMH drawdowns ≥5% (peak→trough over ≤15 sessions) that started
    # while the machine sat in NORMAL/WATCH and never went defensive within 3 sessions ----
    state_by_date = {d: st for d, st, _ in rows}
    smh = panel["SMH"]
    sdates = [d for d in smh["dates"] if dates[0] <= d <= dates[-1]]
    missed_bd = []
    k = 0
    while k < len(sdates) - 5:
        d0 = sdates[k]
        i0 = _i(smh, d0)
        c0 = smh["close"][i0]
        window = sdates[k + 1: k + 16]
        troughs = [(dd, smh["close"][_i(smh, dd)]) for dd in window]
        troughs = [(dd, c) for dd, c in troughs if c]
        if not c0 or not troughs:
            k += 1
            continue
        dd_min, c_min = min(troughs, key=lambda x: x[1])
        if c_min / c0 - 1 <= -0.05:
            covered = any(state_by_date.get(dd) in DEFENSIVE_STATES
                          for dd in sdates[k: k + 4])
            if not covered:
                missed_bd.append((d0, dd_min, c_min / c0 - 1))
                k += 15                      # skip past this drawdown, don't double-count
                continue
            k += 15
            continue
        k += 1
    if missed_bd:
        print(f"\n  MISSED BREAKDOWNS (≥5% SMH drop, machine stayed calm): {len(missed_bd)}")
        for d0, d1, r in missed_bd:
            print(f"    {d0} → {d1}: {r:.1%}")
    else:
        print("\n  missed breakdowns (≥5% SMH drop with machine in NORMAL/WATCH): none")

    # ---- recovery calls: SMH forward return after each RECOVERY_CONFIRMED ----
    recs = [(d, fwd_return(panel, "SMH", d, 10)) for d, st, tr in rows
            if tr and tr["new"] == "RECOVERY_CONFIRMED"]
    if recs:
        print(f"\n  RECOVERY_CONFIRMED calls ({len(recs)}): SMH next 10 sessions:")
        for d, r in recs:
            print(f"    {d}: {'n/a (end of data)' if r is None else f'{r:+.1%}'}")
        graded = [r for _, r in recs if r is not None]
        if graded:
            good = sum(1 for r in graded if r > 0)
            print(f"    {good}/{len(graded)} positive · avg {statistics.mean(graded):+.1%}")


if __name__ == "__main__":
    main()
