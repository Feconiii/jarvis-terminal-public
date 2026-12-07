"""Replay the signal engine over local daily history — THE exam (ARCHITECTURE.md §8.3):
would Sentinel have escalated BEFORE the July 2026 semis selloff hurt, without crying wolf in
normal months? Runs on the laptop against cache/jarvis.db (never on the droplet).

    python3 -m sentinel.replay                 # default: 2025-09-01 → latest
    python3 -m sentinel.replay 2026-04-01      # custom start
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from . import signals
from .state import StateMachine

TERMINAL_DB = Path(__file__).resolve().parent.parent / "cache" / "jarvis.db"

SEMIS = ["SMH", "NVDA", "AMD", "AVGO", "MU", "AMAT", "LRCX", "KLAC", "MRVL", "INTC", "TXN", "ON", "MPWR"]
TAPE = ["SPY", "RSP", "TLT", "HYG", "^VIX", "^VIX3M", "XLU", "XLP", "XLV"]


def load_panel(conn, tickers):
    panel = {}
    for tk in tickers:
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume FROM daily_prices WHERE ticker=? ORDER BY date",
            (tk,)).fetchall()
        if rows:
            panel[tk] = {"dates": [r["date"] for r in rows],
                         "open": [r["open"] for r in rows], "high": [r["high"] for r in rows],
                         "low": [r["low"] for r in rows], "close": [r["close"] for r in rows],
                         "volume": [r["volume"] for r in rows]}
    return panel


def book_return(panel, book, d0, d1):
    from .signals import _i
    rets = []
    for tk in book:
        s = panel.get(tk)
        if not s:
            continue
        i0, i1 = _i(s, d0), _i(s, d1)
        if i0 is None or i1 is None or s["close"][i0] in (None, 0) or s["close"][i1] is None:
            continue
        rets.append(s["close"][i1] / s["close"][i0] - 1)
    import statistics
    return statistics.mean(rets) if rets else None


def main():
    start = sys.argv[1] if len(sys.argv) > 1 else "2025-09-01"
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row

    # the LIVE synced book (portfolio_positions is a stale 5-name table — caught 2026-07-19
    # when the first replay silently ran on a fifth of the real portfolio)
    import json
    pj = TERMINAL_DB.parent / "portfolio.json"
    book = []
    if pj.exists():
        d = json.loads(pj.read_text(encoding="utf-8"))
        book = [p["ticker"] for p in d.get("stocks", [])]
        print(f"(book = {len(book)} names from portfolio.json, synced {d.get('synced_at', '?')[:10]})")
    if not book:
        # Do NOT fall back to portfolio_positions: it is a stale 5-name table, and silently
        # replaying a fifth of the real book produces a confident, wrong answer (caught
        # 2026-07-19). No book = no replay.
        raise SystemExit(
            f"No book to replay: {pj} is missing or has no 'stocks'.\n"
            f"Re-sync first (/jarvis-portfolio), then re-run. Refusing to replay on the "
            f"stale portfolio_positions table."
        )
    universe = sorted(set(TAPE + SEMIS + book) - {"^VIX", "TLT", "HYG"})
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + book)))
    missing = sorted(set(TAPE + SEMIS + book) - set(panel))
    if missing:
        print(f"(no local history for: {', '.join(missing)} — excluded honestly)\n")

    dates = [d for d in panel["SPY"]["dates"] if d >= start]
    # persist=1: one full elevated DAY ≥ 2 live 10-min cycles; cooldown=2 days on daily bars
    sm = StateMachine(persist=1, cooldown=2)
    transitions, timeline = [], []
    for d in dates:
        reading = signals.compute(panel, d, book, SEMIS, universe)
        tr = sm.step(reading)
        timeline.append((d, reading["tactical"], reading["fragility"], sm.state))
        if tr:
            transitions.append(tr)

    print(f"REPLAY {dates[0]} → {dates[-1]}  (book={len(book)} names, semis={len(SEMIS)}, "
          f"universe={len(universe)})\n")
    print(f"{'date':11s} {'tact':>5s} {'frag':>5s}  state")
    prev_state = None
    for d, t, f, st in timeline:
        if st != prev_state:
            print(f"{d:11s} {t if t is not None else '  n/a':>5} {f if f is not None else '  n/a':>5}  ► {st}")
            prev_state = st
    print(f"\n{len(transitions)} transitions in {len(dates)} sessions:")
    for tr in transitions:
        print(f"\n  {tr['date']}  {tr['prev']} → {tr['new']}   (tact {tr['tactical']}, frag {tr['fragility']}, "
              f"{tr['elevated_subs']} signals elevated)")
        for k, v in tr["evidence"].items():
            print(f"      {k}: {v}")

    # grade the July episode: book damage before vs after first escalation to FRAGILE+
    esc = next((tr for tr in transitions
                if tr["new"] in ("FRAGILE", "DEFENSIVE", "HIGH_RISK") and tr["date"] >= "2026-06-15"), None)
    if esc:
        d_esc, d_end = esc["date"], dates[-1]
        after = book_return(panel, book, d_esc, d_end)
        print(f"\nJULY EXAM: first escalation to {esc['new']} on {d_esc}.")
        if after is not None:
            print(f"  Book move from that day to {d_end}: {after:+.1%} — "
                  f"{'damage the warning PRECEDED' if after < 0 else 'tape recovered after the warning'}")
    else:
        print("\nJULY EXAM: engine never escalated to FRAGILE+ after 2026-06-15 — FAILED, tune before trusting.")


if __name__ == "__main__":
    main()
