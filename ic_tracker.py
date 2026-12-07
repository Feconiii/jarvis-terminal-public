"""
ic_tracker.py — does each factor actually PREDICT forward returns? (the evidence layer)

For every stored point-in-time score date D and horizon H (trading days), computes the
cross-sectional Spearman rank IC: corr(factor score on D, forward return D -> D+H) across
all scored tickers. A factor with a persistently positive IC genuinely ranks winners above
losers; one hugging 0 is decoration. This is the harness that lets weight changes be
justified with evidence instead of intuition (JARVIS_ROADMAP P1).

Honesty rules:
  - Uses ONLY stored point-in-time scores (no back-casting today's scores onto old prices).
  - A score date without enough forward price history is skipped, never extrapolated.
  - N (number of usable dates) is always shown — at small N this is NOISE and says so.
  - Composite IC is included so the blend can be compared against its own ingredients.

CLI:  python ic_tracker.py            (5d + 21d horizons)
      python ic_tracker.py --h 10     (custom horizon, trading days)

Rule of thumb (cross-sectional equity ICs): |mean IC| >= 0.05 with enough dates (30+) is a
real edge; 0.02-0.05 weak; below that, indistinguishable from luck. Sign matters: negative
means the factor ranks LOSERS on top.
"""
import sys
import logging

log = logging.getLogger(__name__)

FACTOR_COLS = ["composite", "f_momentum", "f_value", "f_quality", "f_growth",
               "f_revisions", "f_short", "f_insider", "f_institutional", "f_sentiment"]


def _price_panel(min_date):
    """dates x tickers close pivot from our own price DB, from min_date onward."""
    import pandas as pd
    from database import get_conn
    with get_conn() as c:
        rows = c.execute("SELECT ticker, date, close FROM daily_prices "
                         "WHERE date >= ? AND close > 0", (min_date,)).fetchall()
    df = pd.DataFrame(rows, columns=["ticker", "date", "close"])
    if df.empty:
        return None
    return df.pivot_table(index="date", columns="ticker", values="close").sort_index()


def compute_ic(horizons=(5, 21)):
    """Per-factor mean rank IC per horizon.
    Returns {"n_score_dates": int, "horizons": {H: {"n_dates": int,
             "ic": {factor: {"mean": float, "pct_positive": float}}}}}."""
    import pandas as pd
    from database import get_conn

    with get_conn() as c:
        sd = [r["date"] for r in c.execute(
            "SELECT DISTINCT date FROM factor_scores ORDER BY date").fetchall()]
        if not sd:
            return {"n_score_dates": 0, "horizons": {}}
        cols = ",".join(FACTOR_COLS)
        srows = c.execute(f"SELECT date, ticker, {cols} FROM factor_scores").fetchall()

    scores = pd.DataFrame([dict(r) for r in srows])
    px = _price_panel(sd[0])
    if px is None:
        return {"n_score_dates": len(sd), "horizons": {}}
    pdates = list(px.index)

    out = {"n_score_dates": len(sd), "horizons": {}}
    for H in horizons:
        per_date = {f: [] for f in FACTOR_COLS}
        n_used = 0
        for d in sd:
            # entry row = first trading date >= score date; exit = H trading days later
            future = [i for i, pd_ in enumerate(pdates) if pd_ >= d]
            if not future or future[0] + H >= len(pdates):
                continue   # not enough forward history yet — skip, never extrapolate
            i0 = future[0]
            fwd = (px.iloc[i0 + H] / px.iloc[i0] - 1).dropna()
            day = scores[scores["date"] == d].set_index("ticker")
            common = day.index.intersection(fwd.index)
            if len(common) < 100:      # too thin a cross-section to mean anything
                continue
            n_used += 1
            fr = fwd.loc[common]
            for f in FACTOR_COLS:
                s = day.loc[common, f].astype(float)
                valid = s.notna() & (s != 50)   # 50 = our explicit "no data -> neutral"; not a view
                ic = s[valid].corr(fr[valid], method="spearman") if valid.sum() >= 100 else None
                if ic is not None and ic == ic:   # NaN-guard
                    per_date[f].append(float(ic))
        out["horizons"][H] = {
            "n_dates": n_used,
            "ic": {f.replace("f_", ""): {
                       "mean": round(sum(v) / len(v), 4) if v else None,
                       "pct_positive": round(100 * sum(1 for x in v if x > 0) / len(v)) if v else None,
                   } for f, v in per_date.items()},
        }
    return out


def composite_quintiles(horizon=21):
    """The full-composite backtest seed (point-in-time, no lookahead): on each stored
    score date, split the scored universe into composite quintiles and measure each
    bucket's forward return. If the 9-factor blend works, Q5 (top) should beat Q1 and
    the universe mean persistently. Same NOISE caveat as the ICs until ~30 dates."""
    import pandas as pd
    from database import get_conn

    with get_conn() as c:
        sd = [r["date"] for r in c.execute(
            "SELECT DISTINCT date FROM factor_scores ORDER BY date").fetchall()]
        if not sd:
            return {"n_dates": 0}
        srows = c.execute("SELECT date, ticker, composite FROM factor_scores").fetchall()
    scores = pd.DataFrame([dict(r) for r in srows])
    px = _price_panel(sd[0])
    if px is None:
        return {"n_dates": 0}
    pdates = list(px.index)

    spreads, q_means = [], {q: [] for q in range(1, 6)}
    for d in sd:
        future = [i for i, pd_ in enumerate(pdates) if pd_ >= d]
        if not future or future[0] + horizon >= len(pdates):
            continue
        i0 = future[0]
        fwd = (px.iloc[i0 + horizon] / px.iloc[i0] - 1).dropna()
        day = scores[scores["date"] == d].dropna(subset=["composite"]).set_index("ticker")
        common = day.index.intersection(fwd.index)
        if len(common) < 250:
            continue
        s, fr = day.loc[common, "composite"].astype(float), fwd.loc[common]
        try:
            q = pd.qcut(s, 5, labels=False, duplicates="drop") + 1
        except Exception:
            continue
        for qi in range(1, 6):
            if (q == qi).any():
                q_means[qi].append(float(fr[q == qi].mean()))
        if (q == 5).any() and (q == 1).any():
            spreads.append(float(fr[q == 5].mean() - fr[q == 1].mean()))
    return {
        "n_dates": len(spreads), "horizon": horizon,
        "q_mean_fwd_pct": {q: round(100 * sum(v) / len(v), 2) if v else None
                           for q, v in q_means.items()},
        "mean_q5_q1_spread_pct": round(100 * sum(spreads) / len(spreads), 2) if spreads else None,
        "pct_dates_q5_beats_q1": round(100 * sum(1 for x in spreads if x > 0) / len(spreads)) if spreads else None,
    }


def _cli():
    if len(sys.argv) > 1 and sys.argv[1] == "quintiles":
        r = composite_quintiles()
        print(f"Composite quintiles, {r.get('horizon')}d forward ({r['n_dates']} usable date(s)):")
        if r["n_dates"] < 30:
            print(f"   !! N={r['n_dates']} — NOISE until ~30 dates; accumulates with each daily refresh.")
        for q, v in (r.get("q_mean_fwd_pct") or {}).items():
            print(f"   Q{q}{' (top)' if q == 5 else ' (bottom)' if q == 1 else ''}: "
                  f"{v:+.2f}%" if v is not None else f"   Q{q}: n/a")
        print(f"   Q5-Q1 spread: {r['mean_q5_q1_spread_pct']:+.2f}%/period · Q5 beats Q1 on "
              f"{r['pct_dates_q5_beats_q1']}% of dates" if r["mean_q5_q1_spread_pct"] is not None
              else "   no usable dates yet")
        return
    hs = (5, 21)
    if len(sys.argv) > 2 and sys.argv[1] == "--h":
        hs = (int(sys.argv[2]),)
    r = compute_ic(hs)
    print(f"Point-in-time score dates stored: {r['n_score_dates']}")
    for H, block in r["horizons"].items():
        n = block["n_dates"]
        print(f"\n== {H}-day forward rank IC  ({n} usable score date(s)) ==")
        if n < 30:
            print(f"   !! N={n} is far below the ~30 dates needed to trust these numbers —")
            print(f"      treat as NOISE; the harness accumulates evidence with each daily refresh.")
        rows = sorted(block["ic"].items(), key=lambda kv: -(kv[1]["mean"] if kv[1]["mean"] is not None else -9))
        for f, v in rows:
            m = f"{v['mean']:+.4f}" if v["mean"] is not None else "  n/a "
            pp = f"{v['pct_positive']}% pos" if v["pct_positive"] is not None else ""
            print(f"   {f:14} {m}  {pp}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _cli()
