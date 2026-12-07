"""Overheating grader + scanner.
  python3 -m sentinel.scan_overheating grade   # DOES overheating predict a pullback? (the honesty gate)
  python3 -m sentinel.scan_overheating          # scan HIS holdings for overheated names now
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from . import overheating as O
from .replay import TERMINAL_DB, SEMIS, load_panel
from .signals import _i

MOMO = ["NVDA", "AMD", "AVGO", "MU", "SMCI", "PLTR", "COIN", "HOOD", "VRT", "ANET", "CLS",
        "CEG", "VST", "OKLO", "SMR", "RKLB", "ASTS", "APP", "NBIS", "CRWV", "TSLA", "META"]


def _book(conn):
    pj = Path(TERMINAL_DB).parent / "portfolio.json"
    return [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []


def grade(conn, horizon=15):
    names = sorted(set(_book(conn) + SEMIS + MOMO))
    have = {r[0] for r in conn.execute("SELECT DISTINCT ticker FROM daily_prices")}
    names = [t for t in names if t in have]
    panel = load_panel(conn, names)
    pairs = []      # (overheat_score, fwd_ret, fwd_maxdrawdown)
    for tk in names:
        s = panel.get(tk)
        if not s:
            continue
        for d in [x for x in s["dates"] if x >= "2023-11-01"]:
            i = _i(s, d)
            if i is None or i + horizon >= len(s["close"]):
                continue
            r = O.overheat_score(panel, tk, d)
            if r is None:
                continue
            a = s["close"][i]
            window = [c for c in s["close"][i + 1:i + horizon + 1] if c]
            if not a or not window:
                continue
            fwd = window[-1] / a - 1
            dd = min(window) / a - 1
            pairs.append((r["score"], fwd, dd))
    if len(pairs) < 200:
        print(f"insufficient sample ({len(pairs)})"); return
    print(f"OVERHEATING GRADE — forward {horizon}d by overheat-score bucket ({len(pairs):,} ticker-days, {len(names)} names)\n")
    print(f"{'bucket':20s} {'n':>6s} {'avg fwd':>8s} {'median':>7s} {'%up':>5s} {'avg maxDD':>10s} {'%dropped 8+':>12s}")
    buckets = [("cool 0-40", 0, 40), ("warm 40-60", 40, 60), ("hot 60-75", 60, 75),
               ("very hot 75-85", 75, 85), ("extreme 85+", 85, 101)]
    base_fwd = sum(p[1] for p in pairs) / len(pairs)
    for label, lo, hi in buckets:
        g = [p for p in pairs if lo <= p[0] < hi]
        if not g:
            continue
        g_fwd = sorted(p[1] for p in g)
        med = g_fwd[len(g_fwd) // 2]
        pu = sum(1 for p in g if p[1] > 0) / len(g)
        add = sum(p[2] for p in g) / len(g)
        drop8 = sum(1 for p in g if p[2] <= -0.08) / len(g)
        print(f"{label:20s} {len(g):>6d} {sum(p[1] for p in g)/len(g)*100:>+7.1f}% {med*100:>+6.1f}% "
              f"{pu*100:>4.0f}% {add*100:>+9.1f}% {drop8*100:>11.0f}%")
    print(f"\nbaseline avg fwd return: {base_fwd*100:+.1f}%")
    print("The honest question: does forward return FALL and pullback-frequency RISE as overheating")
    print("climbs? If the extreme bucket still goes UP on average, 'overbought stays overbought' wins")
    print("and this is a stop-tightening prompt, NOT a sell signal.")


def scan(conn):
    book = _book(conn)
    have = {r[0] for r in conn.execute("SELECT DISTINCT ticker FROM daily_prices")}
    names = [t for t in book if t in have]
    panel = load_panel(conn, names + ["SPY"])
    d = panel[names[0]]["dates"][-1] if names and names[0] in panel else None
    d = max((panel[t]["dates"][-1] for t in names if t in panel), default=None)
    rows = []
    for tk in names:
        r = O.overheat_score(panel, tk, d)
        if r is not None:
            rows.append((tk, r, O.suggested_stop(panel, tk, d)))
    rows.sort(key=lambda x: -x[1]["score"])
    print(f"OVERHEATING SCAN — YOUR HOLDINGS — {d} (higher = more stretched; protect the gain)\n")
    print(f"{'ticker':8s} {'heat':>5s}  top signal                         suggested stop (lock gain)")
    for tk, r, st in rows:
        top = max(r["subs"].items(), key=lambda kv: kv[1]["score"])
        stop_txt = f"stop ${st['stop']} ({st['give_back_pct']:+.0f}% from ${st['price']})" if st else ""
        flag = "  <== HOT, protect it" if r["score"] >= 70 else ("  warm" if r["score"] >= 55 else "")
        print(f"{tk:8s} {r['score']:>5.1f}  {top[0]+': '+top[1]['detail']:34s} {stop_txt}{flag}")
    print("\nHOT (>=70) = extremely stretched; the play is TIGHTEN THE STOP to lock the gain (not")
    print("dump it) - a winner that keeps running stays yours, one that rolls over sells with profit.")


def main():
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    if len(sys.argv) > 1 and sys.argv[1] == "grade":
        grade(conn, int(sys.argv[2]) if len(sys.argv) > 2 else 15)
    else:
        scan(conn)


if __name__ == "__main__":
    main()
