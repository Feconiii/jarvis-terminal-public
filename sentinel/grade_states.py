"""Per-STATE alert grader — which states have earned the right to buzz his phone.

Why this exists. `grade_signals.py` grades the individual sub-signals and `scorecard.py` grades
the engine end-to-end, but the question that actually decides what reaches him is narrower:
**when the machine reaches state X and no further, what happens next?** That is what the
2026-07-26 audit measured by hand to silence FRAGILE (46 episodes, 93% false alarm). Doing it by
hand meant the number could not be re-checked as data accumulated — so this makes it a command.

METHOD. Replay the live state machine over deep history (2012->, same loader the tuner uses, so
2012-2023 is genuinely out-of-sample for weights graded on 2023-11 onward). Cut the state series
into defensive EPISODES — contiguous runs of non-calm states — and label each episode by the
DEEPEST level it reached. That labelling is the whole point: an episode that touched HIGH_RISK is
not evidence about FRAGILE, even though it passed through FRAGILE on the way. Grading every
FRAGILE reading including the ones that escalated is how a noisy state borrows the credibility of
a good one.

Then, per depth bucket: how often did a real drop follow, how bad was the worst case, and how much
warning did it actually buy.

HONESTY. An episode still open at the end of history is EXCLUDED from the false-alarm rate (its
outcome is not known yet) and reported separately. Counting an unfinished episode as a success or
a failure would be inventing the answer.

    python3 -m sentinel.grade_states            # SMH, the concentration proxy it was built for
    python3 -m sentinel.grade_states QQQ 5      # instrument, and the drop that counts as "real"
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sentinel import state as ST
from sentinel.tune_state import load_readings, run_machine

CALM = {"NORMAL", "WATCH"}
LIVE_THRESHOLDS = (75, 65, 55, 45)     # the shipped target_level() cutoffs, level 4 -> 1
LIVE_PERSIST, LIVE_COOLDOWN = 1, 2     # daily replay: a full elevated day counts as persistence
DEPTHS = ["FRAGILE", "DEFENSIVE", "HIGH_RISK"]


def episodes(states, dates, closes, real_drop=0.05, fwd=10):
    """Cut the state series into defensive episodes, each labelled by its deepest level.

    Returns one dict per episode: start, end, depth, trough (worst close-to-close drawdown from
    the episode's first close, measured through the episode AND `fwd` sessions after it, because a
    warning that lands days early is still a warning), real (did it drop >= real_drop), open.
    """
    out, i, n = [], 0, len(states)
    while i < n:
        if states[i] in CALM:
            i += 1
            continue
        j = i
        deepest = 0
        while j < n and states[j] not in CALM:
            lvl = ST.LEVELS.index(states[j]) if states[j] in ST.LEVELS else 0
            deepest = max(deepest, lvl)
            j += 1
        # `j` is the first calm session (or the end of history -> the episode is still open)
        is_open = j >= n
        end_idx = min(n - 1, j - 1 + fwd)
        p0 = closes[i]
        window = [c for c in closes[i:end_idx + 1] if c]

        # TWO measures, deliberately both reported — they answer different questions and the
        # 2026-07-26 audit's much kinder numbers come from the second one.
        #   from_alert : worst drawdown measured from the FIRST close of the episode. This is the
        #                decision-relevant one — "the phone buzzed; what happened to my money from
        #                THAT MOMENT?" A warning that arrives after the fall is not a warning.
        #   in_window  : deepest peak-to-trough INSIDE the window, i.e. how violent the episode was
        #                overall. Flattering, because entering HIGH_RISK usually means the decline
        #                is already underway — it credits the alert for damage that preceded it.
        trough = (min(window) / p0 - 1) if (p0 and window) else None
        peak, in_window = None, None
        for c in window:
            peak = c if (peak is None or c > peak) else peak
            if peak:
                dd = c / peak - 1
                in_window = dd if (in_window is None or dd < in_window) else in_window
        out.append({
            "start": dates[i], "end": dates[min(j - 1, n - 1)],
            "sessions": j - i,
            "depth": ST.LEVELS[deepest] if deepest < len(ST.LEVELS) else "?",
            "trough": trough,
            "in_window": in_window,
            "real": (trough is not None and trough <= -real_drop),
            "real_window": (in_window is not None and in_window <= -real_drop),
            "open": is_open,
        })
        i = j
    return out


def grade(instrument="SMH", real_drop=0.05):
    panel, dates, readings = load_readings(instrument)
    states = run_machine(readings, LIVE_THRESHOLDS, ST.ELEVATED_SUBS, LIVE_PERSIST, LIVE_COOLDOWN)
    closes = panel[instrument]["close"]
    eps = episodes(states, dates, closes, real_drop=real_drop)

    buckets = {}
    for e in eps:
        buckets.setdefault(e["depth"], []).append(e)

    rows = []
    for depth in DEPTHS:
        b = buckets.get(depth, [])
        closed = [e for e in b if not e["open"]]
        if not closed:
            rows.append({"depth": depth, "n": len(b), "n_open": len(b), "fa": None,
                         "avg_trough": None, "worst": None})
            continue
        fa = sum(1 for e in closed if not e["real"]) / len(closed) * 100
        faw = sum(1 for e in closed if not e["real_window"]) / len(closed) * 100
        tr = [e["trough"] for e in closed if e["trough"] is not None]
        tw = [e["in_window"] for e in closed if e["in_window"] is not None]
        rows.append({
            "depth": depth, "n": len(closed), "n_open": len(b) - len(closed),
            "fa": round(fa, 0), "fa_window": round(faw, 0),
            "avg_trough": round(sum(tr) / len(tr) * 100, 1) if tr else None,
            "avg_window": round(sum(tw) / len(tw) * 100, 1) if tw else None,
            "worst": round(min(tr) * 100, 1) if tr else None,
        })
    return {"instrument": instrument, "real_drop": real_drop, "n_sessions": len(dates),
            "span": (dates[0], dates[-1]), "episodes": eps, "rows": rows,
            "total": len([e for e in eps if not e["open"]])}


def main():
    inst = sys.argv[1] if len(sys.argv) > 1 else "SMH"
    drop = float(sys.argv[2]) / 100 if len(sys.argv) > 2 else 0.05
    r = grade(inst, drop)
    print(f"\nSTATE GRADE — {r['instrument']} {r['span'][0]} -> {r['span'][1]} "
          f"({r['n_sessions']} sessions) · 'real' = a drop >= {r['real_drop']:.0%}\n")
    print("  FROM ALERT = measured from the moment it fired (the decision-relevant question).")
    print("  IN WINDOW  = deepest peak-to-trough inside the episode (flatters the alert: it gets")
    print("               credit for damage that had already happened before it fired).\n")
    print(f"{'deepest state reached':22s}{'eps':>5s}{'FROM ALERT':>22s}{'IN WINDOW':>22s}   verdict")
    print(f"{'':22s}{'':>5s}{'false alarm':>12s}{'avg':>10s}{'false alarm':>12s}{'avg':>10s}")
    for row in r["rows"]:
        if row["fa"] is None:
            print(f"{row['depth']:22s}{row['n']:>5d}{'no closed episodes':>22s}")
            continue
        v = ("EXCELLENT — earns a push" if row["fa"] <= 30 else
             "NOISE — should not buzz" if row["fa"] >= 60 else "marginal")
        print(f"{row['depth']:22s}{row['n']:>5d}{row['fa']:>11.0f}%{row['avg_trough']:>9.1f}%"
              f"{row['fa_window']:>11.0f}%{row['avg_window']:>9.1f}%   {v}")
    share = {row["depth"]: row["n"] for row in r["rows"]}
    tot = sum(share.values()) or 1
    print(f"\n  share of all alert traffic: " +
          " · ".join(f"{k} {v / tot * 100:.0f}%" for k, v in share.items()))
    op = [e for e in r["episodes"] if e["open"]]
    if op:
        e = op[0]
        print(f"  EXCLUDED — 1 episode still open ({e['start']} -> now, depth {e['depth']}, "
              f"{e['sessions']} sessions): its outcome is not known yet, so it is not graded.")


if __name__ == "__main__":
    main()
