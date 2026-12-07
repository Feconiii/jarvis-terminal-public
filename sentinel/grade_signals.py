"""Per-signal predictive-power grader — the anti-data-snooping discipline (RESEARCH_INDICATORS.md
meta-lesson #1). For every sub-signal, over all local history, measure whether a HIGH reading
(more danger) actually preceded LOWER forward returns / real drawdowns in SMH. A danger signal
that doesn't predict danger gets zero weight, no matter how good the theory.

Metrics per signal (grading instrument = SMH, the semis-concentration proxy):
  - rank_corr : Spearman rank correlation of signal score vs forward N-day return.
                For a DANGER signal we WANT this negative (high score -> low return).
  - edge      : avg fwd return when signal >=60  MINUS  avg fwd return when signal <40.
                Negative = the signal separated bad outcomes from good. This is the money metric.
  - dd_capture: of all >=5% forward drawdowns, what fraction had this signal >=60 beforehand (recall)
  - fire_rate : fraction of days the signal was >=60 (a signal that's always on predicts nothing)

    python3 -m sentinel.grade_signals            # N=10 forward days (default)
    python3 -m sentinel.grade_signals 21         # custom horizon
"""
from __future__ import annotations

import sqlite3
import sys

from . import signals
from .replay import TERMINAL_DB, SEMIS, TAPE, load_panel
from .signals import _i


def spearman(xs, ys):
    n = len(xs)
    if n < 20:
        return None
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = sum((rx[i] - mx) ** 2 for i in range(n)) ** 0.5
    dy = sum((ry[i] - my) ** 2 for i in range(n)) ** 0.5
    return num / (dx * dy) if dx and dy else None


def main():
    horizon = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    conn = sqlite3.connect(TERMINAL_DB)
    conn.row_factory = sqlite3.Row
    import json
    from pathlib import Path
    pj = Path(TERMINAL_DB).parent / "portfolio.json"
    book = [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])] if pj.exists() else []
    from . import sectors as _SEC
    sect = list(_SEC.SECTORS.values())
    universe = sorted(set(TAPE + SEMIS + book) - {"^VIX", "^VIX3M", "TLT", "HYG", "XLU", "XLP", "XLV"})
    panel = load_panel(conn, sorted(set(TAPE + SEMIS + book + sect)))
    smh = panel["SMH"]

    dates = [d for d in panel["SPY"]["dates"] if d >= "2023-11-01"]
    # collect per-signal score series + aligned forward SMH return
    series = {}   # name -> list[(score, fwd_ret)]
    fwd_by_date = {}
    for d in dates:
        i = _i(smh, d)
        if i is None or i + horizon >= len(smh["close"]):
            continue
        a, b = smh["close"][i], smh["close"][i + horizon]
        if not a or not b:
            continue
        fwd = b / a - 1
        fwd_by_date[d] = fwd
        r = signals.compute(panel, d, book, SEMIS, universe)
        for name, sub in r["subs"].items():
            series.setdefault(name, []).append((sub["score"], fwd))

    # drawdown episodes for recall: dates where a >=5% SMH drop STARTED within horizon
    dd_dates = set()
    for d in dates:
        i = _i(smh, d)
        if i is None or i + horizon >= len(smh["close"]):
            continue
        window = [c for c in smh["close"][i + 1:i + horizon + 1] if c]
        if window and smh["close"][i] and min(window) / smh["close"][i] - 1 <= -0.05:
            dd_dates.add(d)

    rows = []
    for name, pairs in series.items():
        if len(pairs) < 40:
            continue
        scores = [p[0] for p in pairs]
        fwds = [p[1] for p in pairs]
        rc = spearman(scores, fwds)
        hi = [f for s, f in pairs if s >= 60]
        lo = [f for s, f in pairs if s < 40]
        edge = (sum(hi) / len(hi) - sum(lo) / len(lo)) if hi and lo else None
        fire = len(hi) / len(pairs)
        # recall: of dd_dates, how many had this signal >=60
        elevated_dates = {d for d, _ in zip([d for d in dates if d in fwd_by_date], pairs) }  # placeholder
        rows.append({"name": name, "n": len(pairs), "rank_corr": rc, "edge": edge,
                     "fire_rate": fire, "hi_n": len(hi)})

    # recall computed separately (needs date alignment)
    date_list = [d for d in dates if d in fwd_by_date]
    sig_elevated = {}
    for d in date_list:
        r = signals.compute(panel, d, book, SEMIS, universe)
        for name, sub in r["subs"].items():
            if sub["score"] >= 60:
                sig_elevated.setdefault(name, set()).add(d)
    for row in rows:
        el = sig_elevated.get(row["name"], set())
        hits = len(el & dd_dates)
        row["dd_capture"] = hits / len(dd_dates) if dd_dates else None

    # rank by edge (most negative = best danger separator)
    rows.sort(key=lambda r: (r["edge"] if r["edge"] is not None else 0))
    print(f"SIGNAL GRADE — horizon {horizon}d, grading on SMH, {len(date_list)} obs, "
          f"{len(dd_dates)} forward >=5% drawdowns\n")
    print(f"{'signal':18s} {'edge%':>7s} {'rankcorr':>9s} {'dd_capt':>8s} {'fire%':>6s}  read")
    for r in rows:
        edge = f"{r['edge']*100:+.1f}" if r["edge"] is not None else "  n/a"
        rc = f"{r['rank_corr']:+.3f}" if r["rank_corr"] is not None else "   n/a"
        cap = f"{r['dd_capture']*100:.0f}%" if r["dd_capture"] is not None else " n/a"
        # a good danger signal: negative edge, negative rankcorr, decent capture, not always-on
        good = (r["edge"] is not None and r["edge"] < -0.01) and (r["rank_corr"] is not None and r["rank_corr"] < -0.05)
        weak = (r["edge"] is not None and r["edge"] > 0) or (r["fire_rate"] > 0.6)
        read = "STRONG" if good else ("weak/inverted" if weak else "modest")
        print(f"{r['name']:18s} {edge:>7s} {rc:>9s} {cap:>8s} {r['fire_rate']*100:5.0f}%  {read}")
    print("\nRead: 'edge%' = avg SMH fwd return when signal HIGH minus when LOW. For a DANGER")
    print("signal we want it NEGATIVE (high reading -> worse forward return). Positive edge means")
    print("the signal is inverted or noise — candidates for zero weight. 'dd_capt' = % of real")
    print("drawdowns it flagged. 'fire%' >60 = too trigger-happy to mean much.")


if __name__ == "__main__":
    main()
