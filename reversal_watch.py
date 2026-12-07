"""
reversal_watch.py — the RARE, high-conviction reversal setup. Tracked separately, on purpose.

The ask (2026-07-30): a rare, separate note of convincing reversal setups, kept apart from the
factor engine.

So this is deliberately NOT a factor and NOT a portfolio sleeve. It is a NOTICEBOARD with a very
high bar that is expected to be EMPTY most of the time. Scarcity is the design, not a shortcoming:
a screen that always has ten "perfect storm reversals" on it is not describing a rare setup.

CALIBRATED ON A REAL REVERSAL (AXON, mid-2026), not on invented thresholds. At the setup AXON was:
    51% BELOW its 52-week high (870.97)
    vs 20dma -4.6%   <-- BELOW its 20dma
    vs 50dma +2.5%   <-- but holding its 50dma
    momentum 36.5, quality 68.3, growth 57.9, sentiment 75.5, composite 47.8
His own thesis said it outright: *"grade lag is momentum math."* The engine scored it badly ONLY
because momentum (.30 of the weight) had collapsed, while the business was accelerating.

Two things that calibration killed:
  1. The `fallen_basing` rule from backtest_reversal.py required price ABOVE its 20dma. AXON was
     4.6% below it. That rule WOULD HAVE MISSED THE BEST EXAMPLE. The 50dma is the right anchor —
     it tolerates the shakeout without tolerating a free-fall.
  2. "Beaten down + cheap" is not the signature. AXON's value score is 3.0 — it was never cheap.
     The signature is beaten down + a BUSINESS THAT IS STILL WORKING.

THE SIGNATURE — every condition must hold:
  A. DEEP SETBACK      >=30% off the 52-week high. The market has repriced it hard.
  B. MOMENTUM CRUSHED  momentum <= 45. The crowd has given up; this is why the composite is wrong.
  C. BUSINESS INTACT   quality >= 65 AND growth >= 60. Genuinely good, not merely adequate — the
                       only thing separating a reversal from a falling knife is that the company
                       is fine.
  D. ANALYSTS TURNING  revisions >= 70. THE key filter. A first pass at this bar without it
                       returned 43 names, and the extra 36 were mostly names with revisions of
                       2/8/20 — i.e. estimates being CUT. Those are falling knives wearing a
                       reversal costume. Requiring analysts to be actively RAISING is what makes
                       "the storm is clearing" a measurement instead of a hope.
  E. TURN CONFIRMED    price ABOVE its 50dma. Not "near" it — above it. Buy the base, not the fall.
  F. DIVERGENCE        (quality+growth+revisions)/3 - momentum >= 15. The gap IS the mispricing:
                       fundamentals read better than the price does.
  G. CLEAN             not AVOID-tagged and not takeover-pinned (deal_check.py). A stock capped by
                       a deal is not a reversal, it is dead money — see the ROKU episode.

HOW THE BAR WAS SET, AND THE HONEST GAP: each condition narrows 78 -> 37 -> 16 -> 7 names, and each
was added for a stated reason, not to hit a target count. But note what that costs: **AXON itself
does not clear this bar today**, because its revisions score is 49 — analysts are not raising it.
Whether AXON would have cleared on 2026-06-21 is UNKNOWABLE: estimate_revisions holds 7 dates
starting 2026-06-24, three days after the call. So this detector captures ONE kind of perfect storm
— fundamentals visibly inflecting up — and AXON's was arguably a different kind: a monopoly whose
multiple compressed while revenue accelerated (his thesis said "AI rev +700%"), which shows up in
growth, not in revisions. The bar is not tuned to force AXON through, because fitting thresholds to
a single beloved example is how backtests lie.

WHY IT IS TRACKED AND NOT BACKTESTED: the divergence needs point-in-time revisions, and
estimate_revisions holds SEVEN dates (the feed only started persisting history on 2026-07-28). So
this CANNOT be graded yet and is not presented as proven. It records every setup it flags with the
price and SPY level at flag time, so in ~12 months there is a real record instead of an argument.
Same rule as everything else here: it proves or disproves itself.

    python reversal_watch.py scan     # what qualifies today (usually nothing)
    python reversal_watch.py record   # scan + persist any NEW setups to the ledger
    python reversal_watch.py status   # the ledger and how each flagged setup has done vs SPY
"""
from __future__ import annotations

import logging
import statistics
import sys

log = logging.getLogger(__name__)

OFF_HIGH_MIN = 0.30        # A: at least 30% below the 52-week high
MOM_MAX = 45.0             # B: momentum this weak or weaker
QUALITY_MIN = 65.0         # C: genuinely good business, not merely adequate
GROWTH_MIN = 60.0
REVISIONS_MIN = 70.0       # D: analysts actively RAISING — the falling-knife filter
DIVERGENCE_MIN = 15.0      # F: fundamentals-minus-momentum gap

_DDL = """CREATE TABLE IF NOT EXISTS reversal_watch(
    ticker TEXT PRIMARY KEY,
    first_flagged TEXT, price_at_flag REAL, spy_at_flag REAL,
    off_high REAL, momentum REAL, divergence REAL, note TEXT,
    last_seen TEXT)"""


def _conn():
    from database import get_conn
    return get_conn()


def scan():
    """Return the setups qualifying on the latest score date. Usually an empty list."""
    from database import get_conn, get_latest_score_date
    import verdicts as V
    d = get_latest_score_date()
    if not d:
        return [], None
    try:
        avoid = {t for t, v in V.all_verdicts().items() if v.get("call") == "AVOID"}
    except Exception:
        avoid = set()

    out = []
    with get_conn() as c:
        rows = c.execute(
            "SELECT ticker, composite, f_momentum, f_quality, f_growth, f_revisions, f_sentiment "
            "FROM factor_scores WHERE date=? AND f_momentum IS NOT NULL "
            "AND f_quality IS NOT NULL AND f_growth IS NOT NULL", (d,)).fetchall()
        for r in rows:
            tk = r["ticker"]
            if tk in avoid:
                continue
            mom, qual, grow = r["f_momentum"], r["f_quality"], r["f_growth"]
            if mom > MOM_MAX or qual < QUALITY_MIN or grow < GROWTH_MIN:
                continue                                            # B + C
            # revisions MISSING is not "neutral 50" here — the whole claim of this screen is that
            # analysts are turning UP, and we cannot assert that from an absent feed. No data =
            # does not qualify. (House rule: missing is never a plausible default.)
            rev = r["f_revisions"]
            if rev is None or rev < REVISIONS_MIN:
                continue                                            # D
            div = (qual + grow + rev) / 3.0 - mom
            if div < DIVERGENCE_MIN:
                continue                                            # F
            px = [x["close"] for x in c.execute(
                "SELECT close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
                "ORDER BY date DESC LIMIT 252", (tk,))]
            if len(px) < 252:
                continue
            last = px[0]
            hi52 = max(px)
            off = (hi52 - last) / hi52 if hi52 else None
            if off is None or off < OFF_HIGH_MIN:
                continue                                            # A
            ma50 = statistics.mean(px[:50])
            vs50 = last / ma50 - 1 if ma50 else None
            if vs50 is None or vs50 <= 0:
                continue                                            # E: above the 50dma, not near
            out.append({"ticker": tk, "price": last, "off_high": off, "vs50": vs50,
                        "momentum": mom, "quality": qual, "growth": grow, "revisions": rev,
                        "divergence": div, "composite": r["composite"],
                        "sentiment": r["f_sentiment"]})

    # F: drop anything pinned to a takeover — capped upside is not a reversal
    if out:
        try:
            import deal_check
            flags = {x["ticker"]: x for x in deal_check.check([o["ticker"] for o in out])}
            kept = []
            for o in out:
                if flags.get(o["ticker"], {}).get("suspect"):
                    log.info("reversal_watch: %s dropped — takeover-pinned (deal_check)", o["ticker"])
                    continue
                kept.append(o)
            out = kept
        except Exception as e:
            log.warning("reversal_watch: deal_check unavailable (%s) — setups NOT deal-screened", e)
    out.sort(key=lambda o: -o["divergence"])
    return out, d


def record():
    """Persist any NEW setups. Existing rows keep their ORIGINAL flag price and SPY level, so the
    forward record stays honest even if a name re-qualifies later."""
    setups, d = scan()
    if d is None:
        return []
    added = []
    with _conn() as c:
        c.execute(_DDL)
        spy = c.execute("SELECT close FROM daily_prices WHERE ticker='SPY' "
                        "ORDER BY date DESC LIMIT 1").fetchone()
        spy_px = spy["close"] if spy else None
        for o in setups:
            ex = c.execute("SELECT ticker FROM reversal_watch WHERE ticker=?",
                           (o["ticker"],)).fetchone()
            if ex:
                c.execute("UPDATE reversal_watch SET last_seen=? WHERE ticker=?", (d, o["ticker"]))
                continue
            c.execute("INSERT INTO reversal_watch(ticker,first_flagged,price_at_flag,spy_at_flag,"
                      "off_high,momentum,divergence,note,last_seen) VALUES(?,?,?,?,?,?,?,?,?)",
                      (o["ticker"], d, o["price"], spy_px, round(o["off_high"], 4),
                       round(o["momentum"], 1), round(o["divergence"], 1),
                       f"{o['off_high']*100:.0f}% off high, momentum {o['momentum']:.0f} vs "
                       f"quality {o['quality']:.0f}/growth {o['growth']:.0f}", d))
            added.append(o["ticker"])
    return added


def status():
    """The ledger with forward performance vs SPY from each flag date."""
    with _conn() as c:
        c.execute(_DDL)
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM reversal_watch ORDER BY first_flagged DESC")]
        spy = c.execute("SELECT close FROM daily_prices WHERE ticker='SPY' "
                        "ORDER BY date DESC LIMIT 1").fetchone()
        spy_now = spy["close"] if spy else None
        for r in rows:
            p = c.execute("SELECT close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
                          "ORDER BY date DESC LIMIT 1", (r["ticker"],)).fetchone()
            now = p["close"] if p else None
            r["price_now"] = now
            r["ret"] = ((now / r["price_at_flag"] - 1) * 100
                        if (now and r["price_at_flag"]) else None)
            r["spy_ret"] = ((spy_now / r["spy_at_flag"] - 1) * 100
                            if (spy_now and r.get("spy_at_flag")) else None)
            r["alpha"] = (round(r["ret"] - r["spy_ret"], 2)
                          if (r["ret"] is not None and r["spy_ret"] is not None) else None)
    return rows


def _cli():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    if cmd == "scan":
        setups, d = scan()
        print(f"REVERSAL WATCH — score date {d}")
        print(f"bar: >={OFF_HIGH_MIN*100:.0f}% off the 52w high · momentum <={MOM_MAX:.0f} · "
              f"quality >={QUALITY_MIN:.0f} · growth >={GROWTH_MIN:.0f} · "
              f"revisions >={REVISIONS_MIN:.0f} (analysts raising) · ABOVE its 50dma · "
              f"divergence >={DIVERGENCE_MIN:.0f}\n")
        if not setups:
            print("  NOTHING QUALIFIES. That is the expected answer most days — the setup is rare")
            print("  by construction. An empty board is information, not a failure.")
            return
        print(f"{'tkr':<6}{'price':>9}{'off hi':>8}{'vs50':>7}{'mom':>6}{'qual':>6}{'grow':>6}"
              f"{'rev':>6}{'diverg':>8}{'grade':>7}")
        for o in setups:
            print(f"{o['ticker']:<6}{o['price']:9.2f}{o['off_high']*100:7.0f}%{o['vs50']*100:+6.1f}%"
                  f"{o['momentum']:6.0f}{o['quality']:6.0f}{o['growth']:6.0f}{o['revisions']:6.0f}"
                  f"{o['divergence']:+8.1f}{o['composite'] or 0:7.1f}")
        # A rare setup that fires on several names at once usually means ONE thing got crushed, not
        # that several independent opportunities appeared. Say so — same lesson as the semis bloc.
        try:
            import blocs
            import portfolio_builder as PB
            tks = [o["ticker"] for o in setups]
            w = {t: 1.0 / len(tks) for t in tks}
            rep = blocs.report(w, {t: PB._returns(t) for t in tks}, PB._returns("SPY"))
            print(f"\n  IS THIS ONE BET? {rep['n_blocs']} independent theme(s) across "
                  f"{len(tks)} names:")
            for b in rep["blocs"][:5]:
                print(f"     {b['weight']*100:4.0f}% of the list  {b['label'][:34]:34s} "
                      f"{', '.join(b['tickers'])}")
            if rep["n_blocs"] <= max(2, len(tks) // 3):
                print("     -> These are largely THE SAME setback. Treat the list as one idea to "
                      "research,\n        and pick the best name in it rather than buying several.")
        except Exception as e:
            log.debug("reversal_watch bloc read: %s", e)
        print("\n  'diverg' = (quality+growth+revisions)/3 - momentum. The gap IS the claim: the")
        print("  business reads better than the price does. RESEARCH before acting — this is a")
        print("  noticeboard, not a call, and it has NO track record yet (see the module docstring).")
    elif cmd == "record":
        added = record()
        print(f"new setups recorded: {', '.join(added) if added else 'none'}")
    elif cmd == "status":
        rows = status()
        if not rows:
            print("Reversal ledger empty — nothing has qualified yet.")
            return
        def pc(v, w=8):
            # missing stays "n/a" — never a fabricated 0.0 (house rule)
            return f"{v:+{w}.1f}%" if v is not None else "n/a".rjust(w + 1)

        print(f"{'tkr':<6}{'flagged':>12}{'at':>9}{'now':>9}{'return':>9}{'SPY':>9}{'alpha':>9}"
              f"{'last seen':>12}")
        for r in rows:
            print(f"{r['ticker']:<6}{r['first_flagged']:>12}{r['price_at_flag']:9.2f}"
                  f"{(r['price_now'] if r['price_now'] is not None else float('nan')):9.2f}"
                  f"{pc(r['ret'])}{pc(r['spy_ret'])}{pc(r['alpha'])}{r['last_seen']:>12}")
        # Only score setups that have actually had TIME. A row flagged today shows +0.0% by
        # definition, and reporting "0/7 beating SPY" off that reads as a result when it is just
        # zero elapsed days.
        ok = [r for r in rows if r["alpha"] is not None and r["first_flagged"] < r["last_seen"]]
        fresh = len(rows) - len(ok)
        print()
        if ok:
            print(f"  {sum(1 for r in ok if r['alpha'] > 0)}/{len(ok)} beating SPY since flagged · "
                  f"avg alpha {statistics.mean([r['alpha'] for r in ok]):+.1f}%")
            print("  Tiny sample. This is an accumulating record, not evidence yet.")
        if fresh:
            print(f"  {fresh} setup(s) flagged today — no elapsed time, so not scored yet.")
    else:
        print(__doc__)


if __name__ == "__main__":
    _cli()
