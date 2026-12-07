"""
dipbuy.py — the GOLDEN DIP screen: a good business sold off hard, without the value trap.

WHY THIS EXISTS
---------------
The ask (2026-08-09): a great company sold off for no good reason is a buying opportunity,
as long as it is not a bull trap or a value trap.

Correct instinct — but the filters everyone reaches for to avoid the "trap" were MEASURED on
this book's own data and most of them are backwards. This module encodes what actually
discriminated, not what sounds prudent.

WHAT WAS MEASURED (2026-08-09)
------------------------------
Cohorts: every scored name >=12% off its own 60-day high, taken on 2026-06-14, 2026-06-21
and 2026-07-11, each held to 2026-08-07 (3.5 to 7.5 weeks). Pooled n=1043.
Alpha = the name's forward return minus SPY's over the SAME window.

    ALL dips                   median alpha  +2.38 pts   beat SPY 56%   <- dip buying worked
    trend INTACT (above 200d)  median alpha  -6.44 pts   beat SPY 34%   <- BACKWARDS
    trend BROKEN (below 200d)  median alpha  +4.11 pts   beat SPY 64%
    estimates RISING (>=60)    median alpha  +0.02 pts   beat SPY 50%   <- NO EDGE
    estimates FALLING (<40)    median alpha  +3.11 pts   beat SPY 56%
    Piotroski >= 7             median alpha  +4.00 pts   beat SPY 61%   <- THE ONE THAT WORKS
    Piotroski <= 5             median alpha  +0.35 pts   beat SPY 51%

So the two "obvious" trap filters — only buy dips whose TREND IS STILL INTACT, only buy
dips whose ESTIMATES ARE RISING — would have made him poorer. "Intact trend + rising
estimates", the textbook quality-dip profile, was the WORST bucket in the study at
-5.33 pts / 34% hit rate. The textbook value-trap profile (broken trend + falling
estimates) returned +3.39 pts / 60%.

QUALITY IS NOT A PROXY FOR DEPTH. Holding the size of the fall fixed, Piotroski still
separates, in every bucket:
    fell 30-40%:  Piotroski>=7 +5.29 pts  vs  <=5 +0.55 pts   (spread +4.74)
    fell 20-30%:  Piotroski>=7 +4.56 pts  vs  <=5 +2.11 pts   (spread +2.45)
    fell 12-20%:  Piotroski>=7 +3.03 pts  vs  <=5 -0.54 pts   (spread +3.57)

And depth is NOT monotonic — the sweet spot is 20-30% off the high (+3.26 pts), not the
deepest wreckage (40%+ gave only +1.85). Maximum damage is not maximum opportunity.

So his sentence translates to: "great company" = Piotroski >= 7 (real, measured, independent
of depth). "Sold off" = 12-35% off the 60-day high, best around 20-30%. The part that does
NOT survive contact with the data is "for no good reason" — estimate direction, the natural
proxy for "nothing actually broke", did not discriminate at all.

THE LIMITATION THAT MATTERS MOST
--------------------------------
All three cohorts sit inside ONE market episode: the July 2026 selloff and its August
recovery. They overlap heavily, so n=1043 is far fewer independent observations than it
looks. This measures WHAT BOUNCES IN A V-SHAPED RECOVERY. In a selloff that does not
recover, broken-trend high-beta names keep falling — which is exactly what the longer
2026-08-01 study found (12-month losers -1.39%/mo) and what `drawdown_depth` turned out to
be (correlation 0.726 with volatility: a high-vol bet re-dressed).

Read plainly: buying beaten-down names is a BET ON THE BOUNCE. It paid in August. It is the
same exposure behind the July 2026 drawdown. One trade, two faces — so this screen governs
SELECTION, and position size still governs survival.

NOT VALIDATED as a repeatable edge. A research queue, not calls.

Usage:
    python dipbuy.py                  # ranked candidates
    python dipbuy.py --min-drop 20    # only deeper sell-offs
    python dipbuy.py --ticker ANIP    # explain one name
"""

from __future__ import annotations

import sys
from datetime import date

LOOKBACK = 60          # the window whose high defines "the dip"
MIN_DROP = 12.0        # below this it is noise, not a sell-off
MAX_DROP = 45.0        # past this it is usually a broken business, not a dip
SWEET_LO, SWEET_HI = 20.0, 30.0    # measured sweet spot
MIN_PIOTROSKI = 7      # the only discriminator that survived the study


def _series(c, ticker, n=LOOKBACK):
    return [r[0] for r in c.execute(
        "SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
        (ticker, n)).fetchall()]


def metrics(c, ticker):
    s = _series(c, ticker)
    if len(s) < 40:
        return None
    px, hi = s[0], max(s)
    drop = 100 * (px / hi - 1)
    row = c.execute("""SELECT composite,f_momentum,f_value,f_quality,f_growth,f_revisions,
                              piotroski,altman_z,sector
                       FROM factor_scores WHERE ticker=?
                       ORDER BY date DESC LIMIT 1""", (ticker,)).fetchone()
    if not row:
        return None
    f = c.execute("SELECT market_cap,beta,pe_ratio,current_ratio,debt_to_equity "
                  "FROM fundamentals WHERE ticker=? AND period='latest'", (ticker,)).fetchone()
    return {"ticker": ticker, "price": px, "high60": hi, "drop": drop,
            **{k: row[k] for k in row.keys()},
            "market_cap": f["market_cap"] if f else None,
            "beta": f["beta"] if f else None,
            "debt_to_equity": f["debt_to_equity"] if f else None}


def score(m):
    """0-100, weighted ONLY by what the study actually separated on.

    Deliberately does NOT reward an intact trend or rising estimates — both measured
    negative-to-flat. Deliberately does not reward maximum depth either.
    """
    if not m or m["piotroski"] is None:
        return None
    s = 0.0
    # quality — the one validated discriminator (+2.45 to +4.74 pts within every depth bucket)
    s += min(45.0, 45.0 * (m["piotroski"] - 4) / 5.0) if m["piotroski"] > 4 else 0.0
    # depth, scored toward the MEASURED sweet spot rather than "more is better"
    d = abs(m["drop"])
    if SWEET_LO <= d <= SWEET_HI:
        s += 30.0
    elif d < SWEET_LO:
        s += 30.0 * (d - MIN_DROP) / (SWEET_LO - MIN_DROP)
    else:
        s += max(0.0, 30.0 * (MAX_DROP - d) / (MAX_DROP - SWEET_HI))
    # the composite still carries the only factor with independent evidence (momentum .34)
    if m["composite"] is not None:
        s += min(15.0, 15.0 * (m["composite"] - 40) / 35.0) if m["composite"] > 40 else 0.0
    # solvency: a dip is only an opportunity if the company survives to re-rate
    z = m["altman_z"]
    if z is not None:
        s += 10.0 if z >= 3.0 else (6.0 if z >= 1.8 else 0.0)
    return round(s, 1)


def rank(min_drop=MIN_DROP, limit=25):
    from database import get_conn
    from data.portfolio_loader import get_held_tickers
    skip = set(get_held_tickers())
    try:
        import verdicts as V
        skip |= {t for t, v in V.all_verdicts().items() if v.get("call") == "AVOID"}
    except Exception:
        pass
    out = []
    with get_conn() as c:
        tickers = [r[0] for r in c.execute(
            "SELECT DISTINCT ticker FROM factor_scores WHERE date=(SELECT MAX(date) FROM factor_scores)")]
        for t in tickers:
            if t in skip:
                continue
            m = metrics(c, t)
            if not m:
                continue
            d = abs(m["drop"])
            if not (min_drop <= d <= MAX_DROP):
                continue
            if (m["piotroski"] or 0) < MIN_PIOTROSKI:      # the measured gate
                continue
            m["score"] = score(m)
            if m["score"] is not None:
                out.append(m)
    out.sort(key=lambda r: -r["score"])
    return out[:limit]


def explain(m):
    d = abs(m["drop"])
    zone = ("SWEET SPOT (20-30%: +3.26 pts in the study)" if SWEET_LO <= d <= SWEET_HI
            else "shallow (12-20%: +1.46 pts)" if d < SWEET_LO else "deep (40%+ gave only +1.85 pts)")
    print("\n%s — dip score %s" % (m["ticker"], m.get("score")))
    print("  price / 60d high      $%.2f  vs  $%.2f" % (m["price"], m["high60"]))
    print("  off the 60d high      %.1f%%   [%s]" % (m["drop"], zone))
    print("  Piotroski             %s   [the ONE validated filter: >=7 added +2.45 to +4.74 pts]"
          % m["piotroski"])
    print("  Altman Z              %s   [does it survive to re-rate?]" % m["altman_z"])
    print("  composite / momentum  %s / %s" % (m["composite"], m["f_momentum"]))
    print("  revisions             %s   [NOT scored - estimate direction did not discriminate]"
          % m["f_revisions"])
    print("  beta                  %s   [this screen is a bounce bet; size accordingly]" % m["beta"])
    print("  sector                %s" % m["sector"])


def main():
    args = sys.argv[1:]
    from database import get_conn
    if "--ticker" in args:
        t = args[args.index("--ticker") + 1].upper()
        with get_conn() as c:
            m = metrics(c, t)
        if not m:
            print("%s: not enough price history or no score row" % t)
            return 1
        m["score"] = score(m)
        explain(m)
        return 0
    md = float(args[args.index("--min-drop") + 1]) if "--min-drop" in args else MIN_DROP
    rows = rank(min_drop=md)
    print("GOLDEN DIPS — %s   (>=%.0f%% off the 60d high, Piotroski >=%d)"
          % (date.today().isoformat(), md, MIN_PIOTROSKI))
    print("=" * 96)
    print("%-6s %5s %8s %6s %6s %6s %6s %7s %s" % (
        "TICK", "SCORE", "OFF HIGH", "PIO", "ALTZ", "COMP", "MOM", "BETA", "SECTOR"))
    for m in rows:
        print("%-6s %5.1f %7.1f%% %6s %6s %6s %6s %7s %s" % (
            m["ticker"], m["score"], m["drop"], m["piotroski"],
            ("%.1f" % m["altman_z"]) if m["altman_z"] is not None else "n/a",
            ("%.0f" % m["composite"]) if m["composite"] is not None else "—",
            ("%.0f" % m["f_momentum"]) if m["f_momentum"] is not None else "—",
            ("%.2f" % m["beta"]) if m["beta"] is not None else "n/a",
            (m["sector"] or "")[:22]))
    print("\nMeasured on ONE episode (Jul-2026 selloff -> Aug recovery). This is a BET ON THE")
    print("BOUNCE, the same exposure behind the July 2026 drawdown. Selection here; size still decides.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
