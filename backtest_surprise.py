"""Does earnings SURPRISE predict anything in the owner's universe? — event study, no lookahead.

Why this test exists
--------------------
Post-earnings-announcement drift (beats keep drifting up for weeks) is one of the most durable
anomalies in the literature and is NOT among the nine factors. Before it becomes a tenth, it gets
measured here — because low-volatility was equally plausible, equally well-documented, and
measured BACKWARDS in this universe (Q5-Q1 -2.71%/mo, t=-2.25, 0/4 monotonic). Plausible is not
evidence. Four proposed factors have already been graded and refused; this is the fifth candidate
and it gets the same bar.

TWO studies, because the second is the one that is actually HIS problem
----------------------------------------------------------------------
  [1] DRIFT — sort events into quintiles by surprise %, measure forward alpha vs SPY.
      The textbook question: do beats keep working?

  [2] BEAT-BUT-FELL — split events into (beat & rose) vs (beat & FELL on the print).
      The BTSG question. BTSG beat on both lines by +13.0%, RAISED full-year guidance, and closed
      -18.1% on a green tape. The
      terminal's stated job on a red name is separating "thesis broken -> EXIT" from "price dipped
      -> HOLD". If a good print sold off, does it keep falling (broken) or recover (dipped)?
      Nothing in the current engine answers that, and no textbook factor does either.

Point-in-time discipline
------------------------
- ENTRY is the close of the first trading day AFTER the earnings date. Most names report after the
  close; some report pre-market. Entering at t+1's close is safe under BOTH conventions — the
  information is public either way — at the cost of giving up the initial gap, which is the honest
  trade for a study that must not peek.
- The REACTION spans close[t-1] -> close[t+1], so it captures the move whether the print landed
  after hours or before the open.
- Forward returns run from the ENTRY close, never from the pre-print price.
- Alpha is the event's return minus SPY's over the SAME calendar window.

Statistics
----------
Events cluster into earnings seasons, so treating each event as independent would badly overstate
N. Spreads are therefore computed WITHIN each entry month, and the t-stat runs across those monthly
spreads — the same convention as backtest_all_factors.py, and the reason its numbers are trustable.

HONEST CAVEATS
- Yahoo's history is ~3 years/name, so this is one regime (a semis/AI bull with two drawdowns).
- SURVIVORSHIP: same partial mitigation as the other backtests (dead tickers are retained), but
  there is no true point-in-time index membership. Residual bias direction: FLATTERING.
- No costs, no slippage. Equal-weighted buckets.
- Yahoo's Surprise(%) is computed off ITS consensus, which is not necessarily the number the tape
  traded against. Small surprises are within that noise; the quintile sort is what carries meaning.

    python backtest_surprise.py [--horizon 21]
"""
from __future__ import annotations

import argparse
import sqlite3
import statistics
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"

MIN_EVENTS_PER_MONTH = 20     # below this a month's quintile spread is noise, not a reading
MIN_MONTHS = 8                # below this there is no t-stat worth printing


def load_prices(conn):
    px = defaultdict(lambda: ([], []))
    for tk, d, c in conn.execute(
            "SELECT ticker, date, close FROM daily_prices WHERE close IS NOT NULL ORDER BY ticker, date"):
        ds, cs = px[tk]
        ds.append(d)
        cs.append(float(c))
    return px


def load_events(conn):
    return conn.execute(
        "SELECT ticker, earnings_date, surprise_pct FROM earnings_surprise "
        "WHERE surprise_pct IS NOT NULL ORDER BY earnings_date").fetchall()


def build(conn, horizon: int):
    """One record per usable event: surprise, print reaction, forward alpha."""
    px = load_prices(conn)
    if "SPY" not in px:
        raise SystemExit("no SPY price history — cannot compute alpha")
    sds, scs = px["SPY"]
    out = []
    for tk, ed, sur in load_events(conn):
        if tk not in px:
            continue
        ds, cs = px[tk]
        # first trading day STRICTLY after the earnings date -> our entry bar
        t1 = bisect_right(ds, ed)
        if t1 < 1 or t1 + horizon >= len(ds):
            continue                      # no pre-bar, or not enough forward history
        entry = cs[t1]
        prev = cs[t1 - 1]
        if not entry or not prev:
            continue
        reaction = entry / prev - 1.0     # spans the print under either reporting convention
        fwd = cs[t1 + horizon] / entry - 1.0
        # SPY over the SAME calendar window, so alpha is not a market-timing artifact
        si = bisect_right(sds, ds[t1]) - 1
        if si < 0 or si + horizon >= len(scs):
            continue
        spy = scs[si + horizon] / scs[si] - 1.0
        out.append({"ticker": tk, "date": ds[t1], "month": ds[t1][:7],
                    "surprise": float(sur), "reaction": reaction,
                    "fwd": fwd, "spy": spy, "alpha": fwd - spy})
    return out


def _t(xs):
    if len(xs) < 2:
        return 0.0
    sd = statistics.pstdev(xs) or 1e-9
    return statistics.mean(xs) / (sd / len(xs) ** 0.5)


def study_drift(events, horizon):
    """[1] Quintiles by surprise %, spread measured within each month."""
    by_month = defaultdict(list)
    for e in events:
        by_month[e["month"]].append(e)
    spreads, qa = [], [[] for _ in range(5)]
    for m, evs in sorted(by_month.items()):
        if len(evs) < MIN_EVENTS_PER_MONTH:
            continue
        evs = sorted(evs, key=lambda x: x["surprise"])
        n = len(evs) // 5
        if n < 2:
            continue
        qs = [evs[i * n:(i + 1) * n] for i in range(5)]
        means = [statistics.mean([x["alpha"] for x in q_]) for q_ in qs]
        for i in range(5):
            qa[i].append(means[i])
        spreads.append(means[4] - means[0])

    print(f"\n{'='*74}\n[1] DRIFT — do bigger beats drift further?   horizon {horizon} trading days")
    if len(spreads) < MIN_MONTHS:
        print(f"   INSUFFICIENT: {len(spreads)} usable month(s), need {MIN_MONTHS}. No reading.")
        return None
    mean_s = statistics.mean(spreads)
    t = _t(spreads)
    mono = sum(1 for i in range(4) if statistics.mean(qa[i + 1]) > statistics.mean(qa[i]))
    verdict = ("EDGE (significant)" if t >= 2 else
               ("suggestive, underpowered" if mean_s > 0 and t >= 1 else
                ("no measurable edge" if mean_s > 0 else "WRONG-SIGNED")))
    print(f"   {verdict}")
    print("   alpha by surprise quintile (Q1 = biggest miss, Q5 = biggest beat):")
    print("     " + "  ".join(f"Q{i+1} {statistics.mean(qa[i])*100:+5.2f}%" for i in range(5)))
    print(f"   Q5-Q1 {mean_s*100:+.2f}% · t={t:.2f} · {mono}/4 monotonic · "
          f"{sum(1 for x in spreads if x > 0)}/{len(spreads)} months positive")
    return {"spread": mean_s, "t": t, "mono": mono, "months": len(spreads)}


def study_beat_but_fell(events, horizon):
    """[2] The BTSG question: a BEAT that sold off — broken, or just dipped?"""
    beats = [e for e in events if e["surprise"] > 0]
    rose = [e for e in beats if e["reaction"] > 0]
    fell = [e for e in beats if e["reaction"] <= 0]
    hard = [e for e in beats if e["reaction"] <= -0.05]
    misses_rose = [e for e in events if e["surprise"] <= 0 and e["reaction"] > 0]

    print(f"\n{'='*74}\n[2] BEAT-BUT-FELL — the BTSG case   horizon {horizon} trading days")
    print(f"   {len(beats)} beats: {len(rose)} rose on the print, {len(fell)} fell "
          f"({len(hard)} fell 5%+)")
    if len(fell) < 40 or len(rose) < 40:
        print("   INSUFFICIENT sample in one leg. No reading.")
        return None

    def line(label, rows):
        if len(rows) < 20:
            print(f"   {label:34} n={len(rows):<5} — too few, no reading")
            return None
        a = [r["alpha"] for r in rows]
        m = statistics.mean(a)
        win = sum(1 for x in a if x > 0) / len(a) * 100
        # t across MONTHS, not events, so earnings-season clustering can't inflate it
        bym = defaultdict(list)
        for r in rows:
            bym[r["month"]].append(r["alpha"])
        mm = [statistics.mean(v) for _, v in sorted(bym.items()) if len(v) >= 5]
        tt = _t(mm) if len(mm) >= MIN_MONTHS else float("nan")
        print(f"   {label:34} n={len(rows):<5} alpha {m*100:+6.2f}%  "
              f"win {win:4.1f}%  median {statistics.median(a)*100:+6.2f}%  t={tt:.2f}")
        return m

    a_rose = line("BEAT and rose on the print", rose)
    a_fell = line("BEAT but FELL on the print", fell)
    a_hard = line("BEAT but fell 5%+ (the BTSG shape)", hard)
    line("MISSED but rose on the print", misses_rose)
    if a_rose is not None and a_fell is not None:
        gap = a_rose - a_fell
        print(f"\n   -> rose-minus-fell gap: {gap*100:+.2f}% over the next {horizon} days.")
        # Only make a directional claim when the gap is big enough to be worth acting on. A
        # sub-1% monthly gap between two buckets whose own t-stats are near zero is noise, and
        # narrating it as "thesis broken" would be exactly the kind of confident-sounding
        # nonsense this file exists to prevent. Say "no signal" when there is no signal.
        MATERIAL = 0.01     # 1%/mo — below this, not actionable at his position sizes
        if abs(gap) < MATERIAL:
            print("      NO SIGNAL: the print's reaction does not separate the forward outcome.")
            print("      Whether a beat rose or fell tells you nothing measurable about the next "
                  f"{horizon} days here.")
        elif gap > 0:
            print("      Sold-off beats keep underperforming -> the reaction leans THESIS BROKEN.")
        else:
            print("      Sold-off beats out-perform from here -> the reaction leans PRICE DIPPED.")
    return {"rose": a_rose, "fell": a_fell, "hard": a_hard,
            "gap": (a_rose - a_fell) if (a_rose is not None and a_fell is not None) else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=21, help="forward trading days (default 21 ~ 1mo)")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    n_ev, n_tk = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT ticker) FROM earnings_surprise "
        "WHERE surprise_pct IS NOT NULL").fetchone()
    print(f"stored surprises: {n_ev} across {n_tk} tickers")
    events = build(conn, args.horizon)
    conn.close()
    if not events:
        raise SystemExit("no usable events — run the earnings_surprise backfill first")
    ds = sorted(e["date"] for e in events)
    print(f"usable events: {len(events)}  ({ds[0]} -> {ds[-1]})")

    d = study_drift(events, args.horizon)
    b = study_beat_but_fell(events, args.horizon)

    print(f"\n{'='*74}\nWHAT THIS DOES NOT SAY")
    print("  One regime (~3yr, semis/AI bull). Survivorship partially mitigated, bias FLATTERING.")
    print("  No costs or slippage. Yahoo's consensus is not necessarily the tape's consensus.")
    print("  Nothing here changes the composite. A weight has to be earned separately.")
    if d and d["t"] < 2:
        print(f"  Drift t={d['t']:.2f} is under the significance bar — do NOT weight it on this.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
