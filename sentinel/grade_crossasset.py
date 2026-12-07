"""Grader for the cross-asset / carry channels (crossasset.py) — same discipline and the same
metrics as grade_signals.py, run BEFORE any of these channels gets a danger weight. Project rule:
NEVER re-weight without a grade. Theory that hasn't graded is a hypothesis, not a signal.

Two grading instruments, because a carry unwind is NOT a semis-specific event:
  SMH  — the established instrument (his concentration proxy), comparable to grade_signals output
  SPY  — the broad tape, which is what a cross-asset deleveraging actually hits

    python3 -m sentinel.grade_crossasset          # 10d horizon
    python3 -m sentinel.grade_crossasset 21       # custom horizon
"""
from __future__ import annotations

import sqlite3
import sys

from . import crossasset as CA
from .grade_signals import spearman
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .signals import _i

EXTRA = [CA.YEN_PAIR, CA.YEN_ETF, CA.NIKKEI, CA.JAPAN_ETF,
         CA.DOLLAR, CA.GOLD, CA.EM, CA.BANKS, CA.CRYPTO, "TLT"]


def grade(panel, dates, instrument: str, horizon: int):
    inst = panel.get(instrument)
    if not inst:
        return None, 0, 0
    series, dd_dates, obs = {}, set(), []
    for d in dates:
        i = _i(inst, d)
        if i is None or i + horizon >= len(inst["close"]):
            continue
        a, b = inst["close"][i], inst["close"][i + horizon]
        if not a or not b:
            continue
        fwd = b / a - 1
        obs.append(d)
        window = [c for c in inst["close"][i + 1:i + horizon + 1] if c]
        if window and min(window) / a - 1 <= -0.05:
            dd_dates.add(d)
        for name, fn in CA.CHANNELS.items():
            try:
                r = fn(panel, d)
            except Exception:
                r = None
            if r is not None:
                series.setdefault(name, []).append((r[0], fwd, d))
        try:
            sim = CA.simultaneity(panel, d)
        except Exception:
            sim = None
        if sim is not None:
            series.setdefault("simultaneity", []).append((sim[0], fwd, d))

    rows = []
    for name, triples in series.items():
        if len(triples) < 40:
            continue
        scores = [t[0] for t in triples]
        fwds = [t[1] for t in triples]
        hi = [f for s, f, _ in triples if s >= 60]
        lo = [f for s, f, _ in triples if s < 40]
        elevated = {d for s, _, d in triples if s >= 60}
        rows.append({
            "name": name, "n": len(triples),
            "rank_corr": spearman(scores, fwds),
            "edge": (sum(hi) / len(hi) - sum(lo) / len(lo)) if hi and lo else None,
            "fire_rate": len(hi) / len(triples),
            "dd_capture": (len(elevated & dd_dates) / len(dd_dates)) if dd_dates else None,
        })
    rows.sort(key=lambda r: (r["edge"] if r["edge"] is not None else 0))
    return rows, len(obs), len(dd_dates)


def _verdict(r):
    """Same bar the sector work was held to: a danger signal must separate outcomes (negative
    edge) AND rank correctly (negative corr) AND not be permanently on."""
    e, rc, fire = r["edge"], r["rank_corr"], r["fire_rate"]
    if e is None or rc is None:
        return "n/a"
    if fire > 0.60:
        return "too trigger-happy"
    if e < -0.01 and rc < -0.05:
        return "STRONG -> weight candidate"
    if e > 0.005 or rc > 0.05:
        return "weak/inverted -> CONTEXT ONLY"
    return "modest -> context, low weight at most"


def main():
    horizon = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + EXTRA + ["SPY", "SMH"])))
    if "SPY" not in panel:
        print("no SPY history — cannot grade")
        return
    dates = [d for d in panel["SPY"]["dates"] if d >= "2023-11-01"]

    for instrument in ("SMH", "SPY"):
        rows, n_obs, n_dd = grade(panel, dates, instrument, horizon)
        if not rows:
            print(f"\n=== {instrument}: insufficient data to grade ===")
            continue
        print(f"\n=== CROSS-ASSET GRADE — instrument {instrument}, horizon {horizon}d, "
              f"{n_obs} obs, {n_dd} forward >=5% drawdowns ===")
        print(f"{'channel':18s} {'edge%':>7s} {'rankcorr':>9s} {'dd_capt':>8s} {'fire%':>6s}  verdict")
        for r in rows:
            edge = f"{r['edge']*100:+.1f}" if r["edge"] is not None else "  n/a"
            rc = f"{r['rank_corr']:+.3f}" if r["rank_corr"] is not None else "   n/a"
            cap = f"{r['dd_capture']*100:.0f}%" if r["dd_capture"] is not None else " n/a"
            print(f"{r['name']:18s} {edge:>7s} {rc:>9s} {cap:>8s} "
                  f"{r['fire_rate']*100:5.0f}%  {_verdict(r)}")
    print("\nRead: 'edge%' = avg forward return when the channel is HIGH minus when LOW. For a")
    print("DANGER signal we want it NEGATIVE. Positive edge = inverted or noise -> no danger")
    print("weight, context only. This grade decides the weights; theory does not.")
    print("CAVEAT: in-sample over ~2.7yr containing ONE true carry unwind (Aug 2024). A channel")
    print("built to catch that episode will grade well on it by construction — treat a STRONG")
    print("verdict here as 'not disqualified', not as proven.")


if __name__ == "__main__":
    main()
