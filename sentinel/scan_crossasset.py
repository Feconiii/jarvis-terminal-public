"""Plain-English cross-asset / carry read — the surface the owner actually looks at.

    python3 -m sentinel.scan_crossasset            # latest read
    python3 -m sentinel.scan_crossasset 2024-08-02 # any historical date (the Aug-2024 unwind)

Shows every channel, what it means in words, and — critically — an honest note that these are
REPORTED but carry no weight in the danger score (they graded unweighted; see grade_crossasset).
"""
from __future__ import annotations

import sqlite3
import sys

from . import crossasset as CA
from .glossary import SIGNAL_PLAIN
from .grade_crossasset import EXTRA
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .signals import stale_tickers

BAR = 34


def _bar(score):
    if score is None:
        return "n/a"
    n = int(round(score / 100 * BAR))
    return "#" * n + "." * (BAR - n)


def main():
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + EXTRA + ["SPY", "SMH"])))
    if "SPY" not in panel:
        print("no SPY history — nothing to read")
        return
    d = sys.argv[1] if len(sys.argv) > 1 else panel["SPY"]["dates"][-1]

    rows = CA.cross_asset_report(panel, d)
    sim = CA.simultaneity(panel, d)
    stale = stale_tickers(panel, d)

    print(f"\nCROSS-ASSET / CARRY READ — {d}")
    print("=" * 78)
    lit = [r for r in rows if r["read"] == "LIT"]
    warm = [r for r in rows if r["read"] == "warm"]
    missing = [r for r in rows if r["score"] is None]

    if lit:
        head = f"{len(lit)} CHANNEL(S) LIT: " + ", ".join(r["channel"] for r in lit)
    elif warm:
        head = f"no channel lit; {len(warm)} warming: " + ", ".join(r["channel"] for r in warm)
    else:
        head = "all channels calm"
    print(f"  {head}")
    if sim:
        print(f"  cluster check: {sim[1]}  (score {sim[0]:.0f}/100)")
    else:
        print("  cluster check: n/a — too few channels have data")
    print()

    for r in rows:
        name, plain = SIGNAL_PLAIN.get(r["channel"], (r["channel"], ""))
        sc = "n/a " if r["score"] is None else f"{r['score']:4.0f}"
        flag = {"LIT": "<<< LIT", "warm": "<  warm", "calm": "", "n/a": "   n/a"}[r["read"]]
        print(f"  {name:26s} {sc} |{_bar(r['score'])}| {flag}")
        print(f"      {r['detail']}")
        if r["read"] in ("LIT", "warm") and plain:
            print(f"      -> {plain}")
    print()

    if missing:
        print("  MISSING DATA (reported, not silently skipped):")
        for r in missing:
            print(f"    - {r['channel']}: {r['detail']}")
        print()
    if stale:
        print("  STALE FEEDS (excluded from the composites):")
        for tk, info in sorted(stale.items()):
            ms = info.get("missed_sessions")
            print(f"    - {tk}: last bar {info['last_bar']}"
                  + (f", {ms} sessions behind the tape" if ms else ""))
        print()

    print("  HONEST FRAMING: these channels are CONTEXT — they are reported but carry NO weight")
    print("  in the tactical/fragility danger scores. Only dollar_stress and em_stress graded")
    print("  correct-signed, and adding them as weights left the 683-session scorecard identical,")
    print("  so no weight was taken. carry_unwind fires ~2% of days: too rare to grade either way.")
    print("  Read them as 'what else is going on', not as a verdict.  (sentinel.grade_crossasset)")


if __name__ == "__main__":
    main()
