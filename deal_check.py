"""
deal_check.py — is this name PINNED to a takeover price? (a price-based trap detector)

WHY (2026-07-29). ROKU went into the model book at 10% with a BUY and a $185 target while a
DEFINITIVE Fox agreement at $160.00/share was live (announced 2026-06-15, targeting H1-2027 close).
The target was arithmetically impossible and the "momentum 98" that surfaced it was the deal-pop
itself. The AVOID tag that had caught it was silently overwritten (see verdicts.py:_archive rules)
and nothing re-checked.

Relying on remembering is not a control. A stock under an agreed acquisition has a PRICE SIGNATURE
that can be measured from data we already store, no news feed required:

  1. REALIZED VOL COLLAPSES. Once terms are fixed the stock stops trading on its business and
     starts trading on deal risk, so 20-day vol falls far below its own 1-year vol.
  2. THE PRICE PINS UNDER A CEILING. It sits just below the deal value and stops making new highs
     — distance-from-60-day-high goes small and STAYS small.
  3. A GAP PRECEDES IT. Announcement day leaves one large one-day jump in the recent history.

None of these is conclusive alone — a calm mega-cap also has low vol; a name at a 52-week high is
also near its high. The score requires the COMBINATION, and the output is deliberately a FLAG FOR
REVIEW, never an automatic AVOID: the confirming step is reading the news, which a human or a
/jarvis research pass does. This exists so the question gets ASKED on every name in a book, rather
than depending on whether someone happens to recall a press release.

    python deal_check.py                  # every name in the frozen model book
    python deal_check.py ROKU RAMP AVNS   # specific names
"""
from __future__ import annotations

import logging
import statistics
import sys

log = logging.getLogger(__name__)

VOL_RATIO_FLAG = 0.55      # 20d vol below 55% of 1yr vol = unusually quiet
NEAR_HIGH_FLAG = 0.04      # sitting within 4% of its 60d high...
PIN_DAYS = 15              # ...for this many sessions without exceeding it
GAP_FLAG = 0.12            # a one-day move this big in the last 60d = an event
VOL_COLLAPSE_HARD = 0.40   # vol this far below normal is not "quiet", it is TETHERED (see fresh_pin)


def _ann_vol(rets):
    if len(rets) < 10:
        return None
    return statistics.pstdev(rets) * (252 ** 0.5)


def analyse(ticker, closes):
    """closes = oldest->newest list. Returns a dict of measurements + a 0-4 suspicion score."""
    px = [c for c in closes if c]
    if len(px) < 120:
        return {"ticker": ticker, "ok": False, "note": "insufficient history"}
    rets = [px[i] / px[i - 1] - 1 for i in range(1, len(px)) if px[i - 1]]
    v20, v250 = _ann_vol(rets[-20:]), _ann_vol(rets[-250:])
    ratio = (v20 / v250) if (v20 and v250) else None

    hi60 = max(px[-60:])
    last = px[-1]
    dist_hi = (hi60 - last) / hi60 if hi60 else None
    # how many of the last PIN_DAYS sessions sat within NEAR_HIGH_FLAG of the 60d high
    pinned = sum(1 for c in px[-PIN_DAYS:] if hi60 and (hi60 - c) / hi60 <= NEAR_HIGH_FLAG)
    biggest_gap = max((abs(r) for r in rets[-60:]), default=0.0)

    flags = []
    if ratio is not None and ratio <= VOL_RATIO_FLAG:
        flags.append(f"vol collapsed to {ratio*100:.0f}% of its 1yr level")
    if dist_hi is not None and dist_hi <= NEAR_HIGH_FLAG and pinned >= PIN_DAYS * 0.6:
        flags.append(f"pinned within {dist_hi*100:.1f}% of its 60d high for "
                     f"{pinned}/{PIN_DAYS} sessions")
    if biggest_gap >= GAP_FLAG:
        flags.append(f"a {biggest_gap*100:.0f}% one-day move in the last 60d (an event)")
    # the specific deal signature: quiet AND pinned. Either alone is common and means little.
    quiet_and_pinned = (ratio is not None and ratio <= VOL_RATIO_FLAG
                        and dist_hi is not None and dist_hi <= NEAR_HIGH_FLAG
                        and pinned >= PIN_DAYS * 0.6)

    # FRESH PIN — the first ~9 sessions after an announcement, which the rule above cannot see.
    # `pinned` needs 9 of the last 15 sessions near the 60d high, and the announcement gap ITSELF
    # resets that high, so a just-announced deal is invisible for ~2 weeks. That is precisely the
    # window that matters: the name still looks like a clean momentum breakout to the screen, and
    # it is when he would buy it. Caught 2026-08-08 with ROKU (Fox at $160) reading not-suspect
    # on vol at 29% of normal while sitting exactly AT its high.
    #
    # Mechanism, not curve fit: a takeover announcement is a big one-day gap, after which the
    # price stops moving because it is tethered to the offer. VOL_COLLAPSE_HARD sits in a wide
    # EMPTY band — the deal names measured 0.04-0.29 and every non-deal control 0.82-1.17 — so
    # anything from ~0.35 to ~0.70 gives the same answer. It is not balanced on an edge.
    fresh_pin = (ratio is not None and ratio <= VOL_COLLAPSE_HARD
                 and dist_hi is not None and dist_hi <= NEAR_HIGH_FLAG
                 and biggest_gap >= GAP_FLAG)
    if fresh_pin and not quiet_and_pinned:
        flags.append(f"gapped {biggest_gap*100:.0f}% then went quiet AT its high — the signature "
                     f"of a just-announced deal, too recent to look 'pinned' yet")
    return {"ticker": ticker, "ok": True, "vol20": v20, "vol250": v250, "ratio": ratio,
            "dist_hi": dist_hi, "pinned": pinned, "gap": biggest_gap, "flags": flags,
            "suspect": quiet_and_pinned or fresh_pin, "score": len(flags)}


def check(tickers):
    """Screen one ticker or a list of them for the deal-pinned signature.

    A bare string is accepted and treated as ONE ticker. It used to be iterated as a sequence of
    CHARACTERS: `check("ROKU")` silently screened R, O, K and U — four unrelated real tickers —
    and returned four confident, clean-looking reads for a name that is pinned under a live Fox
    takeover. Exactly the class of failure this module exists to catch: an answer that looks fine
    and is about something else entirely.
    """
    import sqlite3
    from pathlib import Path

    if isinstance(tickers, str):
        tickers = [tickers]
    db = Path(__file__).parent / "cache" / "jarvis.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    out = []
    for t in tickers:
        px = [r["close"] for r in conn.execute(
            "SELECT close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
            "ORDER BY date DESC LIMIT 260", (t,))][::-1]
        out.append(analyse(t, px))
    return out


def _cli():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = [a.upper() for a in sys.argv[1:]]
    if not args:
        import model_track as MT
        snap = MT.load_snapshot()
        if not snap:
            print("No frozen model book. Pass tickers instead.")
            return
        args = [p["ticker"] for p in snap["positions"]]
        print(f"checking the frozen model book '{snap['model_id']}' ({len(args)} names)\n")
    rows = check(args)
    print(f"{'tkr':<6}{'20d vol':>9}{'1yr vol':>9}{'ratio':>7}{'off 60d hi':>11}"
          f"{'pinned':>8}{'max gap':>9}  verdict")
    for r in sorted(rows, key=lambda x: -(x.get("score") or 0)):
        if not r["ok"]:
            print(f"{r['ticker']:<6}  {r['note']}")
            continue
        v = ("SUSPECT — check for a deal" if r["suspect"]
             else ("worth a glance" if r["score"] >= 2 else "clean"))
        print(f"{r['ticker']:<6}{r['vol20']*100:8.1f}%{r['vol250']*100:8.1f}%"
              f"{r['ratio']:7.2f}{r['dist_hi']*100:10.1f}%{r['pinned']:5}/{PIN_DAYS}"
              f"{r['gap']*100:8.1f}%  {v}")
    sus = [r for r in rows if r.get("suspect")]
    print()
    if sus:
        print("FLAGGED FOR REVIEW (price says quiet AND capped — read the news before holding):")
        for r in sus:
            print(f"  {r['ticker']}: " + "; ".join(r["flags"]))
        print("\nThis is a PROMPT TO CHECK, not a verdict. Confirm with news, then AVOID if it is")
        print("a real deal (capped upside = dead money) or clear it if the quiet is coincidental.")
    else:
        print("Nothing shows the quiet-and-capped signature. Not proof no deal exists — a freshly")
        print("announced deal needs ~3 weeks before the vol collapse is measurable.")


if __name__ == "__main__":
    _cli()
