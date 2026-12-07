"""CONSTRUCTION — the untested half of the engine.

Six candidate improvements have been graded and refused in this project (RESEARCH_STOCKPICKING
sections 5, 7, 8). Every one of them was a change to the SCORE. Nothing has ever been graded
about what happens AFTER the score: which of the ranked names you take, how long you hold them,
how much you put in each. That is the half a real fund spends most of its effort on -- the alpha
model ranks, a separate risk model constrains, an optimiser sizes -- and here the three steps are
collapsed into "take the top 20, equal weight, re-pick every month".

Four questions, all on the SAME monthly loop so the tape cancels out:

  S2 SELECTION  does industry-adjusting the signal, or simply capping names per sector, beat
                taking the top 20 outright? (Asness/Porter/Stevens 2000.) This is the treatment
                that speaks to the measured failure -- 20 tickers, one bet -- WITHOUT making
                correlation a factor, which the owner refused on 2026-07-29 and was right to.
                A cap is a constraint on the BOOK; the stock is still judged only by itself.

  S3 HORIZON    a 12-1 momentum signal is re-picked every month. Is monthly right? Graded at
                1/2/3/6-month rebalances, and with a BUFFER (hold until the name falls out of
                the top 2N), which the rebalancing literature says captures most of the premium
                at a fraction of the turnover.

  S4 COST       every backtest in this repo is gross. Turnover is measured here and charged at
                10/25/50/100 bp per side, because a 20-name book re-picked monthly turns over a
                lot and he trades small/mid names where the spread IS the cost.

  S5 SIZING     equal weight vs inverse-volatility vs signal weight, on the IDENTICAL book, so
                construction is isolated from selection. On a leveraged book, a change that only moves
                drawdown is worth more to this account than one that only moves return.

    python research_construction.py            # top 20
    python research_construction.py 10 20      # sweep concentration
"""
from __future__ import annotations

import statistics
import sqlite3
import sys
from collections import Counter

from backtest_all_factors import growth_at, quality_at
from backtest_factor_quintiles import DB, etf_for, momentum_at
from backtest_lowvol import TRADING_DAYS, ann_vol, idx, quintile_stats, rets_at

TOP_N = 20
START = "2024-07-01"
COST = 25          # bp per side: small/mid spread + impact, not commission (Robinhood is free)


def load():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sectors = {r["ticker"]: (r["sector"] or "Unknown")
               for r in conn.execute("SELECT ticker,sector FROM universe")}
    series = {}
    cur, ds, cs = None, [], []
    for r in conn.execute("SELECT ticker,date,close FROM daily_prices ORDER BY ticker,date"):
        if r["ticker"] != cur:
            if cur and len(ds) > 60:
                series[cur] = (ds, cs)
            cur, ds, cs = r["ticker"], [], []
        ds.append(r["date"])
        cs.append(r["close"])
    if cur and len(ds) > 60:
        series[cur] = (ds, cs)
    fh = {}
    for r in conn.execute("SELECT * FROM fundamental_history ORDER BY ticker, fiscal_end"):
        fh.setdefault(r["ticker"], []).append(dict(r))
    return sectors, series, fh


def build_panel(sectors, series, fh):
    """month -> [{tk, sector, mom, comp, vol, fwd}] using ONLY data as of the rebalance date."""
    spy_ds, spy_cs = series["SPY"]
    rebal, seen = [], set()
    for d in spy_ds:
        if d[:7] not in seen:
            seen.add(d[:7])
            rebal.append(d)
    rebal = [d for d in rebal if d >= START]

    panel = []
    for n, d0 in enumerate(rebal[:-1]):
        d1 = rebal[n + 1]
        rows = []
        for tk, (dd, cc) in series.items():
            i = idx(dd, d0)
            if i is None or i < TRADING_DAYS or dd[i] != d0 or not cc[i]:
                continue
            j = idx(dd, d1)
            if j is None or j <= i or not cc[j] or dd[j] != d1:
                continue
            es = series.get(etf_for(sectors.get(tk, "")))
            mom = momentum_at(cc, i, es[1] if es else None, idx(es[0], d0) if es else None)
            if mom is None:
                continue
            g, q = growth_at(fh.get(tk, []), d0), quality_at(fh.get(tk, []), d0)
            num, den = mom * .30, .30
            if g is not None:
                num, den = num + g * .20, den + .20
            if q is not None:
                num, den = num + q * .15, den + .15
            v = ann_vol(rets_at(cc, i, 63))
            rows.append({"tk": tk, "sector": sectors.get(tk, "Unknown"), "mom": mom,
                         "comp": num / den, "vol": v if v and v > 0.02 else None,
                         "fwd": cc[j] / cc[i] - 1})
        if len(rows) >= 200:
            panel.append({"d0": d0, "d1": d1, "rows": rows,
                          "spy": spy_cs[idx(spy_ds, d1)] / spy_cs[idx(spy_ds, d0)] - 1})
    return panel


# ---------------------------------------------------------------- selection treatments
def sel_raw(rows, key, n):
    return sorted(rows, key=lambda r: -r[key])[:n]


def sel_indadj(rows, key, n):
    """Industry-adjusted: signal minus its own sector's mean (Asness/Porter/Stevens 2000)."""
    by = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r[key])
    allmu = statistics.mean([x[key] for x in rows])
    mu = {s: statistics.mean(v) for s, v in by.items() if len(v) >= 8}
    adj = [(r[key] - mu.get(r["sector"], allmu), r) for r in rows]
    adj.sort(key=lambda x: -x[0])
    return [r for _, r in adj[:n]]


def sel_cap(rows, key, n, k):
    """Rank on the raw signal; refuse more than k names from any one sector."""
    out, cnt = [], Counter()
    for r in sorted(rows, key=lambda r: -r[key]):
        if cnt[r["sector"]] >= k:
            continue
        out.append(r)
        cnt[r["sector"]] += 1
        if len(out) >= n:
            break
    return out


# ---------------------------------------------------------------- sizing
def w_equal(book):
    return [1 / len(book)] * len(book)


def w_invvol(book):
    """Inverse-volatility: each name contributes the same risk, not the same dollars."""
    vs = [r["vol"] for r in book if r["vol"]]
    med = statistics.median(vs) if vs else 0.4
    ws = [1 / (r["vol"] or med) for r in book]
    t = sum(ws)
    return [w / t for w in ws] if t else w_equal(book)


def w_signal(book, key):
    lo = min(r[key] for r in book)
    ws = [max(r[key] - lo, 0) + 1e-6 for r in book]
    t = sum(ws)
    return [w / t for w in ws] if t else w_equal(book)


def run(panel, pick, size, n, every=1, buffer_mult=None, key="mom"):
    """Returns (monthly rets, monthly one-way turnover, monthly top-sector concentration)."""
    rets, turns, conc = [], [], []
    held, prev = [], set()
    for m, per in enumerate(panel):
        rows = per["rows"]
        have = {r["tk"]: r for r in rows}
        if buffer_mult:                                  # hysteresis: only replace dropouts
            keep = {r["tk"] for r in pick(rows, key, int(n * buffer_mult))}
            held = [have[h["tk"]] for h in held if h["tk"] in have and h["tk"] in keep]
            cur_tk = {h["tk"] for h in held}
            for r in pick(rows, key, n * 4):
                if len(held) >= n:
                    break
                if r["tk"] not in cur_tk:
                    held.append(r)
                    cur_tk.add(r["tk"])
        elif m % every == 0 or not held:                 # periodic full re-pick
            held = pick(rows, key, n)
        else:                                            # hold through
            held = [have[h["tk"]] for h in held if h["tk"] in have]
            if len(held) < n // 2:
                held = pick(rows, key, n)
        if not held:
            continue
        cur = {r["tk"] for r in held}
        turns.append(len(cur - prev) / n)
        prev = cur
        ws = size(held)
        rets.append(sum(w * r["fwd"] for w, r in zip(ws, held)))
        conc.append(Counter(r["sector"] for r in held).most_common(1)[0][1] / len(held))
    return rets, turns, conc


HDR = (f"{'variant':<30}{'gross':>7}{'net':>8}{'maxDD':>8}{'Shrp':>8}{'nShrp':>8}"
       f"{'vs SPY':>10}{'turn/mo':>8}{'top sec':>8}")


def line(name, rets, turns, conc, spy_mean, cost_bp=COST):
    mean, sd, wst, dd, cum, shp = quintile_stats(rets)
    to = statistics.mean(turns) if turns else 0
    net = mean - 2 * to * cost_bp / 10000
    nshp = net / (sd or 1e-9) * (12 ** 0.5)
    print(f"{name:<30}{mean*100:7.2f}%{net*100:8.2f}%{dd*100:8.1f}%{shp:8.2f}{nshp:8.2f}"
          f"{(net-spy_mean)*100:+9.2f}%{to*100:8.0f}%{statistics.mean(conc)*100:8.0f}%")


def paired(a, b, label_a, label_b):
    k = min(len(a), len(b))
    d = [x - y for x, y in zip(a[:k], b[:k])]
    m = statistics.mean(d)
    sd = statistics.pstdev(d) or 1e-9
    t = m / (sd / k ** 0.5)
    tag = "BETTER" if t >= 2 else ("WORSE" if t <= -2 else "indistinguishable")
    print(f"    {label_a:<30} vs {label_b:<18}{m*100:+7.2f}%/mo  t={t:+5.2f}  {tag}")


def main(n):
    sectors, series, fh = load()
    panel = build_panel(sectors, series, fh)
    spy = [p["spy"] for p in panel]
    spy_mean = statistics.mean(spy)
    print(f"\n{'#'*104}")
    print(f"####  TOP-{n}   {panel[0]['d0']} -> {panel[-1]['d1']}   {len(panel)} monthly holding "
          f"periods   SPY {spy_mean*100:+.2f}%/mo")
    print(f"{'#'*104}")

    books = {}
    print(f"\nS2  SELECTION — same signal, different rule for WHICH {n} you take  (net of {COST}bp/side)")
    print("=" * 104)
    print(HDR)
    for key, kn in (("mom", "momentum"), ("comp", "composite*")):
        r, t, c = run(panel, sel_raw, w_equal, n, key=key)
        books[f"{kn} top-N"] = r
        line(f"{kn} top-N", r, t, c, spy_mean)
        r, t, c = run(panel, sel_indadj, w_equal, n, key=key)
        books[f"{kn} industry-adj"] = r
        line(f"{kn} industry-adj", r, t, c, spy_mean)
        for k in (3, 4):
            r, t, c = run(panel, lambda rw, kk, nn, _k=k: sel_cap(rw, kk, nn, _k),
                          w_equal, n, key=key)
            books[f"{kn} cap{k}/sector"] = r
            line(f"{kn} cap{k}/sector", r, t, c, spy_mean)
    print("\n  paired t vs the same signal's plain top-N (same months, so the tape cancels):")
    for kn in ("momentum", "composite*"):
        for v in ("industry-adj", "cap3/sector", "cap4/sector"):
            paired(books[f"{kn} {v}"], books[f"{kn} top-N"], f"{kn} {v}", f"{kn} top-N")

    print(f"\n\nS3+S4  HORIZON & COST — how often to re-pick, and what turnover costs")
    print("=" * 104)
    print(HDR)
    hz = {}
    for every in (1, 2, 3, 6):
        r, t, c = run(panel, sel_raw, w_equal, n, every=every)
        hz[f"rebalance {every}mo"] = r
        line(f"momentum, rebalance {every}mo", r, t, c, spy_mean)
    for bm in (2.0, 3.0):
        r, t, c = run(panel, sel_raw, w_equal, n, buffer_mult=bm)
        hz[f"buffer top-{bm:g}N"] = r
        line(f"momentum, buffer top-{bm:g}N", r, t, c, spy_mean)
    print("\n  paired t vs monthly re-pick:")
    for k in list(hz)[1:]:
        paired(hz[k], hz["rebalance 1mo"], f"momentum {k}", "monthly")

    r, t, c = run(panel, sel_raw, w_equal, n)
    to = statistics.mean(t)
    print(f"\n  cost sensitivity of the monthly book ({to*100:.0f}% one-way turnover/mo):")
    for bp in (0, 10, 25, 50, 100):
        print(f"    {bp:3d}bp/side -> net {statistics.mean(r)*100 - 2*to*bp/100:6.2f}%/mo"
              f"   (drag {2*to*bp/100:.2f}%/mo = {((1+2*to*bp/10000)**12-1)*100:.1f}%/yr)")

    print(f"\n\nS5  SIZING — IDENTICAL book, different weights")
    print("=" * 104)
    print(HDR)
    for sname, sz in (("equal weight", w_equal),
                      ("inverse-vol", w_invvol),
                      ("signal weight", lambda b: w_signal(b, "mom"))):
        r, t, c = run(panel, sel_raw, sz, n)
        books[f"size {sname}"] = r
        line(f"momentum top-N, {sname}", r, t, c, spy_mean)
    print("\n  paired t vs equal weight:")
    for s in ("inverse-vol", "signal weight"):
        paired(books[f"size {s}"], books["size equal weight"], s, "equal weight")

    print("\nCAVEATS: composite* is momentum + partial growth/quality (.65 of the live vector,")
    print("renormalised) — the same reconstruction every prior harness here uses. Survivorship")
    print("flatters every row. ~26 months is ONE regime. A name with no bar at month-end is dropped")
    print("from the book that month rather than marked to a stale price.")


if __name__ == "__main__":
    ns = [int(x) for x in sys.argv[1:] if x.isdigit()] or [TOP_N]
    for _n in ns:
        main(_n)
