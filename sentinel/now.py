"""    python -m sentinel.now

"What do I do right now?" — one command, answered against YOUR actual book, your stops and your
own prior calls. Runs the same engine the droplet runs, on the terminal's latest daily data.

It will often say "nothing". That is the correct answer most days and it is deliberately not
dressed up as insight.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import crossasset as CA
from . import overheating as OH
from . import signals as S
from . import whatnow as WN
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .sectors import SECTORS
from .state import StateMachine

ROOT = Path(__file__).resolve().parent.parent


def main():
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row

    pj = ROOT / "cache" / "portfolio.json"
    vj = ROOT / "cache" / "verdicts.json"
    if not pj.exists():
        print("no cache/portfolio.json — re-sync the book first (/jarvis-portfolio)")
        return
    pf = json.loads(pj.read_text(encoding="utf-8"))
    holdings = pf.get("stocks", [])
    calls = (json.loads(vj.read_text(encoding="utf-8")).get("verdicts", {})) if vj.exists() else {}
    book = [h["ticker"] for h in holdings]

    cross = [CA.YEN_PAIR, CA.YEN_ETF, CA.NIKKEI, CA.JAPAN_ETF, CA.DOLLAR,
             CA.GOLD, CA.EM, CA.BANKS, CA.CRYPTO]
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + book + cross + list(SECTORS.values()))))
    if "SPY" not in panel:
        print("no SPY history — cannot read state")
        return
    universe = sorted(set(TAPE + SEMIS + book) - {"^VIX", "^VIX3M", "TLT", "HYG"})

    dates = panel["SPY"]["dates"][-90:]
    sm, reading = StateMachine(persist=1, cooldown=2), None
    for d in dates:
        reading = S.compute(panel, d, book, SEMIS, universe)
        sm.step(reading)
    if reading is None:
        print("no reading available")
        return
    asof = dates[-1]

    hot = []
    for tk in book:
        r = OH.overheat_score(panel, tk, asof)
        if r and r["score"] >= 50:
            hot.append({"ticker": tk, "score": r["score"], "stop": OH.suggested_stop(panel, tk, asof)})
    lit = [c["channel"] for c in CA.cross_asset_report(panel, asof) if c["read"] == "LIT"]
    stressed = set(SEMIS) if (reading.get("fragility") or 0) >= 55 else set()

    # FRESH closes beat the snapshot's prices — the book is synced manually so its prices go stale,
    # and a stale price under-reports stop breaches (2026-07-26: a 13d-old snapshot hid four).
    fresh = {}
    for tk in book:
        s = panel.get(tk)
        if s and (i := S._i(s, asof)) is not None and s["close"][i]:
            fresh[tk] = s["close"][i]

    plan = WN.build(sm.state, holdings, calls, tactical=reading["tactical"],
                    fragility=reading["fragility"], healing=reading["healing"],
                    hot=hot, stressed=stressed, cross_lit=lit, prices=fresh)

    print(f"\n{'='*74}")
    print(f"  WHAT DO I DO NOW    state {sm.state}   tactical {reading['tactical']}/100   "
          f"fragility {reading['fragility']}/100")
    print(f"  as of {asof} close · book ${plan['total']:,.0f} across {len(holdings)} names")
    print("=" * 74)
    print()
    print(WN.to_text(plan))
    print()

    stale = S.stale_tickers(panel, asof)
    if stale:
        print("  (!) stale feeds excluded: " + ", ".join(sorted(stale)))
        print()

    print("-" * 74)
    print("  CUT ORDER IF IT ESCALATES (whole positions, worst first — never trims)")
    print(f"  {'#':<3}{'ticker':<8}{'call':<7}{'conv':<6}{'value':>10}  {'to stop':>8}  why")
    for i, r in enumerate(plan["ranked"], 1):
        ts = "n/a" if r["to_stop_pct"] is None else f"{r['to_stop_pct']:+.1f}%"
        mark = "  " if r["tier"] == WN.TIER_PROTECTED else "->"
        print(f"{mark}{i:<3}{r['ticker']:<8}{r['call']:<7}{r['conviction']:<6}"
              f"{r['value']:>10,.0f}  {ts:>8}  {r['why']}")
    print()
    print("  This does NOT invent opinions. Every line above replays a decision you already made")
    print("  (your stop, your call, your conviction) — surfaced at the moment it starts to matter.")
    print("  Not financial advice; you execute manually on Robinhood, as always.")


if __name__ == "__main__":
    main()
