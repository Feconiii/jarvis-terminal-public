"""How many alerts actually reach his phone, and how many of those were noise.

Why this exists. "im concerned that we have so many false alarms, how to fix this issue" is the
right question and the tempting answer — tune the signals — is the one that has already failed
three separate times (RESEARCH_INDICATORS.md; tune_state.py's walk-forward sweep, where the
train-selected config got WORSE out of sample). Three waves of signal work left the scorecard
byte-identical. So the lever is not detection quality, it is DELIVERY POLICY: which states are
allowed to interrupt him at all.

This measures that directly. Replay history once, then count — for each candidate policy — how
many phone pushes it generates per year and what share of them were noise. That converts "are we
still crying wolf?" from an opinion into a number, and it lets a proposed policy be rejected
before it ships rather than after he stops trusting the phone.

A FALSE ALARM here means: the alert fired and no >=5% drawdown followed FROM THAT MOMENT. Same
definition grade_states.py uses, and deliberately the strict one — an alert graded on damage that
had already happened before it fired is grading the messenger on the weather.

    python3 -m sentinel.alert_budget
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sentinel import state as ST
from sentinel.grade_states import LIVE_COOLDOWN, LIVE_PERSIST, LIVE_THRESHOLDS
from sentinel.tune_state import load_readings, run_machine

# The policies worth comparing. A policy is just "which states earn a buzz".
POLICIES = {
    "BEFORE 2026-07-26 (everything)": {"FRAGILE", "DEFENSIVE", "HIGH_RISK",
                                       "RECOVERY_WATCH", "RECOVERY_CONFIRMED"},
    "after FRAGILE silenced (07-26)": {"DEFENSIVE", "HIGH_RISK", "RECOVERY_CONFIRMED"},
    "NOW — DEFENSIVE silenced (08-08)": {"HIGH_RISK", "RECOVERY_CONFIRMED"},
    "proposed: danger only": {"HIGH_RISK"},
}


def transitions(states, dates):
    """Every state CHANGE — one push per change, which is what the droplet actually sends."""
    out = []
    for i in range(1, len(states)):
        if states[i] != states[i - 1]:
            out.append((i, dates[i], states[i - 1], states[i]))
    return out


def followed_by_drop(closes, i, drop=0.05, horizon=21):
    """Did the instrument fall `drop` from close[i] within `horizon` sessions? None if unknown."""
    p0 = closes[i]
    if not p0:
        return None
    window = [c for c in closes[i:i + horizon + 1] if c]
    if len(window) < 3:
        return None
    return (min(window) / p0 - 1) <= -drop


def main():
    inst = sys.argv[1] if len(sys.argv) > 1 else "SMH"
    panel, dates, readings = load_readings(inst)
    states = run_machine(readings, LIVE_THRESHOLDS, ST.ELEVATED_SUBS, LIVE_PERSIST, LIVE_COOLDOWN)
    closes = panel[inst]["close"]
    trs = transitions(states, dates)
    years = len(dates) / 252

    print(f"\nALERT BUDGET — {inst} {dates[0]} -> {dates[-1]}  ({years:.1f} years)")
    print("  A 'false alarm' = it fired and no >=5% drop followed within a month, from that moment.\n")
    print(f"{'policy':34s}{'pushes':>8s}{'per yr':>8s}{'false':>8s}{'FA rate':>9s}   what he learns")
    for name, allowed in POLICIES.items():
        fired = [(i, d, a, b) for (i, d, a, b) in trs if b in allowed]
        graded = [(i, b) for (i, d, a, b) in fired if followed_by_drop(closes, i) is not None]
        # RECOVERY_CONFIRMED is an ALL-CLEAR, not a warning: it is "wrong" when a drop DOES
        # follow. Grading it like a danger alert would score it backwards.
        bad = 0
        for i, b in graded:
            hit = followed_by_drop(closes, i)
            bad += (not hit) if b != "RECOVERY_CONFIRMED" else bool(hit)
        rate = (bad / len(graded) * 100) if graded else None
        lesson = ("ignore the phone" if (rate or 0) >= 60 else
                  "coin flip" if (rate or 0) >= 45 else "worth reading")
        r = f"{rate:.0f}%" if rate is not None else "n/a"
        print(f"{name:34s}{len(fired):>8d}{len(fired)/years:>8.1f}{bad:>8d}{r:>9s}   {lesson}")

    # Per-state contribution under the CURRENT policy, so the remaining noise has a name.
    print("\n  what still reaches him, broken out:")
    for st in sorted(POLICIES["NOW — DEFENSIVE silenced (08-08)"]):
        fired = [i for (i, d, a, b) in trs if b == st]
        graded = [i for i in fired if followed_by_drop(closes, i) is not None]
        if not graded:
            continue
        if st == "RECOVERY_CONFIRMED":
            bad = sum(1 for i in graded if followed_by_drop(closes, i))
            note = "all-clear that was followed by a drop anyway"
        else:
            bad = sum(1 for i in graded if not followed_by_drop(closes, i))
            note = "warning with no drop after it"
        print(f"    {st:22s} {len(fired):>3d} pushes  ({len(fired)/years:.1f}/yr)  "
              f"{bad/len(graded)*100:>3.0f}% wrong — {note}")

    print("\n  NOTE: action alerts (a stop YOU set, crossed) are not in this table. They cannot")
    print("  appear in it — they make no prediction, so they have no false-alarm rate to measure.")


if __name__ == "__main__":
    main()
