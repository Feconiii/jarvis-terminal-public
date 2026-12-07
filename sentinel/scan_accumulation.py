"""Accumulation scanner + grader.

  python3 -m sentinel.scan_accumulation grade   # DOES a high accum score predict forward gains?
  python3 -m sentinel.scan_accumulation          # scan: who is being scooped up RIGHT NOW

Grade FIRST, always. The distribution signals taught us theory-plausible != predictive; an
accumulation score we haven't graded is a horoscope. Grading pools MANY tickers (book + semis +
a liquid cross-sector watchlist) for a real sample, forward 21d.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from . import accumulation as A
from .replay import TERMINAL_DB, SEMIS, load_panel
from .signals import _i

# universe = the book + semis + liquid cross-sector names (so we can find NON-semis melt-up setups
# too — the diversification-entry goal). Only names with local history are used.
WATCH = ["AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "NFLX", "CRM", "ORCL", "ADBE",
         "VRT", "ETN", "PWR", "ANET", "DELL", "CLS", "CEG", "VST", "NRG", "GEV",
         "CCJ", "OKLO", "SMR", "RKLB", "ASTS", "PLTR", "NBIS", "COIN", "HOOD", "SOFI",
         "XLU", "XLP", "XLV", "XLE", "XLF", "XLI", "GLD", "SLV", "URA", "TAN"]


def scan_universe(conn):
    pj = Path(TERMINAL_DB).parent / "portfolio.json"
    import json
    book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []
    tickers = sorted(set(book + SEMIS + WATCH + ["SPY"]))
    have = {r[0] for r in conn.execute("SELECT DISTINCT ticker FROM daily_prices")}
    tickers = [t for t in tickers if t in have]
    return tickers, book


def grade(conn, horizon=21):
    tickers, _ = scan_universe(conn)
    panel = load_panel(conn, tickers)
    names = [t for t in tickers if t != "SPY"]
    # pool (score, fwd_return) across all tickers & dates
    pairs = []
    for tk in names:
        s = panel.get(tk)
        if not s:
            continue
        dates = [d for d in s["dates"] if d >= "2023-11-01"]
        for d in dates:
            i = _i(s, d)
            if i is None or i + horizon >= len(s["close"]):
                continue
            r = A.accumulation_score(panel, tk, d)
            if r is None:
                continue
            a, b = s["close"][i], s["close"][i + horizon]
            if a and b:
                pairs.append((r["score"], b / a - 1))
    if len(pairs) < 100:
        print(f"insufficient sample ({len(pairs)})"); return
    buckets = [("0-40 (no accum)", 0, 40), ("40-55", 40, 55), ("55-65", 55, 65),
               ("65-75 (accum)", 65, 75), ("75-100 (strong)", 75, 101)]
    print(f"ACCUMULATION GRADE — forward {horizon}d return by accum-score bucket "
          f"({len(pairs):,} ticker-days, {len(names)} names)\n")
    print(f"{'bucket':22s} {'n':>6s} {'avg fwd':>8s} {'median':>8s} {'%up':>6s} {'%up 10+':>8s}")
    base = sum(f for _, f in pairs) / len(pairs)
    for label, lo, hi in buckets:
        g = [f for sc, f in pairs if lo <= sc < hi]
        if not g:
            continue
        g.sort()
        med = g[len(g) // 2]
        pu = sum(1 for f in g if f > 0) / len(g)
        p10 = sum(1 for f in g if f >= 0.10) / len(g)
        print(f"{label:22s} {len(g):>6d} {sum(g)/len(g)*100:>+7.1f}% {med*100:>+7.1f}% "
              f"{pu*100:>5.0f}% {p10*100:>7.0f}%")
    print(f"\nbaseline avg fwd return (all days, all names): {base*100:+.1f}%")
    print("EDGE = does the top bucket beat the baseline & the bottom bucket? If avg fwd return")
    print("RISES with the accum score, the footprint predicts gains — the melt-up radar works.")


def scan(conn):
    tickers, book = scan_universe(conn)
    panel = load_panel(conn, tickers)
    d = panel["SPY"]["dates"][-1]
    rows = []
    for tk in tickers:
        if tk == "SPY":
            continue
        r = A.accumulation_score(panel, tk, d)
        if r is not None:
            rows.append((tk, r, tk in book))
    rows.sort(key=lambda x: -x[1]["score"])
    print(f"ACCUMULATION SCAN — {d} — who's being scooped up (higher = stronger footprint)\n")
    print(f"{'ticker':8s} {'score':>6s} {'phase':22s} own?  top footprint")
    for tk, r, held in rows[:18]:
        top = max(r["subs"].items(), key=lambda kv: kv[1]["score"])
        print(f"{tk:8s} {r['score']:>6.1f} {r['phase']:22s} {'YES ' if held else '    '}  "
              f"{top[0]}: {top[1]['detail']}")
    print("\nHigh score + 'accumulating' = a base being built (watch for breakout). 'breaking out")
    print("(markup)' = the move may be starting. GRADE-gated: only trust if the grade showed edge.")


def main():
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    if len(sys.argv) > 1 and sys.argv[1] == "grade":
        grade(conn, int(sys.argv[2]) if len(sys.argv) > 2 else 21)
    else:
        scan(conn)


if __name__ == "__main__":
    main()
