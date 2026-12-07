"""EARNINGS INTO A LEVERAGED BOOK — the fact-based alert that has no forecast in it.

Why this exists (2026-08-10). Two audits established
that Sentinel's PREDICTIONS are near-random: 8 real breakdowns caught against 18 missed, HIGH_RISK
54% wrong from the moment it fires. What is not random is a date. A company reports on a schedule
published weeks ahead, and the single largest one-day move in a stock is often not a market event at
all — it is a print:

  - BTSG beat on both lines AND raised full-year guidance on 2026-07-31, and closed -18%.

The droplet could watch a stop tick all day and had no idea the position was walking into a
print that night, because the verified calendar lives in the terminal's gitignored SQLite. Schema
v3 ships it. This module turns it into at most one message per session.

WHAT MAKES THIS DIFFERENT FROM THE FORECAST ALERTS. It asserts three things, all checkable:
a date, a dollar amount, and how that name has historically moved on its own prints. It does not
say the print will go badly, does not say to sell, and cannot be graded for accuracy because it
makes no claim about the future. That is the whole point — a false-alarm rate needs a prediction
to attach to, and there isn't one.

WHAT IT DELIBERATELY DOES NOT DO. It never says "trim before the print". He does not trim (binary
conviction, per CLAUDE.md), he cannot add capital, and telling him to act on a coin-flip event
would be inventing a view. The action is: decide before, not after. A position you consciously
carried into a print is a decision; one you forgot about is an accident.

ANTI-NOISE RULES, because an earnings alert could trivially become the new FRAGILE:
  1. ONE consolidated message per session. Five prints tomorrow is one alert, never five.
  2. Fires once per (ticker, date). A date that shifts re-arms it — that is new information.
  3. Only fires the session BEFORE the print. Two weeks of warning is a calendar, not an alert,
     and it would buzz every day for a fortnight.
  4. Only for HELD names. An earnings date on a watchlist name is not an exposure.
  5. Materiality gate — see `thresholds()`. A 1%-of-equity position printing is not news.
  6. Stale book never fires. Same rule the action alerts use: a position size from a two-week-old
     sync is not a fact about today.
"""
from __future__ import annotations

import datetime as _dt

from . import sessions as SES

# ---------------------------------------------------------------- MATERIALITY
# Gated on DOLLARS AT RISK, not position size — because the two
# turn out to disagree badly:
#
#     a large position in a calm reactor   ->  little equity at risk
#     a smaller position in a violent one  ->  more equity at risk
#
# A size gate would have buzzed for A and stayed silent for B, which is backwards. What
# matters on a print night is how much money can move, and that is size TIMES the name's own
# reaction character.
#
# "At risk" = 2x worst-ever reaction, the TAIL_MULTIPLE convention the rest of the codebase already
# uses (earnings_reaction.py, and the dashboard's earnings card). Worst-SEEN is explicitly not a
# ceiling: BTSG delivered 2.1x its worst prior print. Gating on worst-seen alone would understate
# every name by half.
#
# All shares are of NET EQUITY (his money), never gross — on margin a "7% position" of gross is a much
# larger share of equity, so the gross figure would understate every exposure.
TAIL_MULTIPLE = 2.0            # keep in step with earnings_reaction.TAIL_MULTIPLE
SINGLE_TAIL_PCT = 3.0          # one name that could move this much of his equity → worth a buzz
CLUSTER_TAIL_PCT = 5.0         # several the same session, this much in total → worth a buzz

# A name with NO reaction history cannot be sized at all, so the damage gate can never fire for it.
# Falling through to silence would be the exact "unknown read as calm" failure this project keeps
# auditing out — and the uncharacterised names are young listings, which move MOST, not least. They
# get a plain size gate instead, deliberately set low.
UNKNOWN_PCT_EQUITY = 5.0

# In a confirmed breakdown the same print matters more: liquidity is worse, gaps are larger, and a
# bad reaction lands on a book that is already down. This is where HIGH_RISK's vote went when it
# stopped buzzing (see alert.PUSH_STATES) — the tape conditions the alarm, it never IS the alarm.
DANGER_MULTIPLIER = 0.5


def thresholds(state: str | None) -> tuple[float, float, float]:
    """(single-name tail %, same-session cluster tail %, unknown-name size %) of equity that earns
    a push, given the tape."""
    from .alert import DANGER_STATES
    m = DANGER_MULTIPLIER if state in DANGER_STATES else 1.0
    return SINGLE_TAIL_PCT * m, CLUSTER_TAIL_PCT * m, UNKNOWN_PCT_EQUITY * m


def _value(stock: dict, prices: dict | None) -> float | None:
    """Position value, preferring a FRESH close over the snapshot's price. Same reasoning as
    whatnow.rank_positions: a stale price silently mis-sizes the exposure, and mis-sizing is how a
    material print slips under the materiality gate."""
    prices = prices or {}
    sh = stock.get("shares")
    px = prices.get(stock.get("ticker")) or stock.get("current_price")
    if sh and px:
        return sh * px
    return stock.get("market_value")


def upcoming(stocks: list[dict], earnings: dict, equity: float | None,
             *, today: _dt.date | None = None, prices: dict | None = None,
             horizon_days: int = 14) -> list[dict]:
    """Held positions with a print inside `horizon_days`, sized. Sorted soonest-and-biggest first.

    `pct_equity` is None when equity is unknown — dollars still report, percentages do not get
    invented. Same house rule as everywhere else: missing is missing.
    """
    t0 = today or _dt.date.today()
    held = {s.get("ticker"): s for s in (stocks or []) if s.get("ticker")}
    rows = []
    for tk, stock in held.items():
        e = earnings.get(tk) or {}
        ds = sorted(set(e.get("dates") or []))
        if not ds:
            continue
        try:
            d0 = _dt.date.fromisoformat(ds[0])
        except (ValueError, TypeError):
            continue
        days_out = (d0 - t0).days
        if not (0 <= days_out <= horizon_days):
            continue
        val = _value(stock, prices)
        # Yahoo often gives several candidate dates for one quarter. Take the earliest — the one
        # that can surprise him first — and carry the spread rather than implying a precision the
        # source does not have.
        spread = (_dt.date.fromisoformat(ds[-1]) - d0).days if len(ds) > 1 else 0
        rx = e.get("reaction")
        # Dollars that could move: 2x the worst reaction this name has ever printed. None whenever
        # we cannot characterise it — never a comforting zero, which would read as "harmless".
        tail = (val * abs(rx["worst"]) / 100.0 * TAIL_MULTIPLE
                if (val and rx and rx.get("worst") is not None) else None)
        # Due = the print trades on the NEXT SESSION (a weekend/holiday date trades on the session
        # after it). Calendar "+1 day" never fired for a Monday print on the Friday, nor for
        # Fri 2026-11-27 on the Wednesday before Thanksgiving (2026-11-13 review, M4).
        nxt = SES.next_session(t0)
        due = 0 < days_out and d0 <= nxt
        rows.append({
            "ticker": tk, "date": ds[0], "days_out": days_out,
            "next_session": due,
            "when": (("TOMORROW" if days_out == 1 else f"on {nxt:%a %d %b}") if due else None),
            "date_uncertain": ds[-1] if spread >= 1 else None,
            "value": val,
            "pct_equity": (round(val / equity * 100, 1) if (val and equity) else None),
            "reaction": rx,
            "tail_dollars": (round(tail) if tail is not None else None),
            "tail_pct_equity": (round(tail / equity * 100, 1)
                                if (tail is not None and equity) else None),
        })
    rows.sort(key=lambda r: (r["days_out"], -(r.get("value") or 0)))
    return rows


def due_next_session(rows: list[dict]) -> list[dict]:
    """The prints that trade on the next SESSION (trading days, not calendar days — see
    `upcoming`). Rule 3: this is the only slice that earns an interruption."""
    return [r for r in rows if r.get("next_session", r["days_out"] == 1)]


def material(rows: list[dict], state: str | None) -> tuple[list[dict], str | None]:
    """Does tomorrow's batch clear the materiality gate? Returns (rows, reason) or ([], None).

    Three independent ways to qualify — any one is enough, because they are different risks:
      1. ONE name that can move a meaningful slice of his equity.
      2. SEVERAL the same night summing to one. This is the correlated version and the one that
         actually hurts: a concentrated book is a few independent bets wearing many tickers, so "three
         different companies report tonight" is frequently one bet reporting three times.
      3. A name we CANNOT size, held at size. Unknown is not calm.
    """
    if not rows:
        return [], None
    single_pct, cluster_pct, unknown_pct = thresholds(state)

    tails = [r["tail_pct_equity"] for r in rows if r["tail_pct_equity"] is not None]
    biggest = max(tails) if tails else None
    total = sum(tails) if tails else None

    if biggest is not None and biggest >= single_pct:
        return rows, f"up to {biggest:.0f}% of your equity can move on one print"
    if total is not None and total >= cluster_pct:
        return rows, (f"up to {total:.0f}% of your equity across {len(rows)} names "
                      f"reporting the same night")
    unknown = [r for r in rows
               if r["tail_pct_equity"] is None and (r["pct_equity"] or 0) >= unknown_pct]
    if unknown:
        return rows, (f"{', '.join(r['ticker'] for r in unknown)} "
                      f"{'has' if len(unknown) == 1 else 'have'} no reaction history at "
                      f"{max(r['pct_equity'] for r in unknown):.0f}% of equity — unsizeable, not safe")
    # Equity unknown → percentages are impossible, so fall back to a raw dollar floor. Reporting is
    # the lesser error here; a silent night reads as "nothing scheduled".
    if not rows[0].get("pct_equity") and not tails:
        dollars = sum(r["value"] or 0 for r in rows)
        if dollars >= 2000:
            return rows, f"${dollars:,.0f} at stake (equity unknown — cannot express as a %)"
    return [], None


def to_text(rows: list[dict], reason: str, equity: float | None, ahead: list[dict]) -> str:
    """The phone message. Dollars first, then how the name usually moves, then the one action."""
    lines = []
    for r in rows:
        who = f"- {r['ticker']}"
        if r["value"]:
            who += f" ${r['value']:,.0f}"
        if r["pct_equity"] is not None:
            who += f" ({r['pct_equity']:.0f}% of equity)"
        rx = r.get("reaction")
        if rx and rx.get("median_abs") is not None:
            who += (f" - typically moves {rx['median_abs']:.0f}%, worst ever {rx['worst']:.0f}% "
                    f"(n={rx['n']})")
            if r.get("tail_dollars"):
                who += f" -> about ${r['tail_dollars']:,.0f} if it goes badly"
        else:
            # An uncharacterised name is the DANGEROUS unknown, not the safe one. A young listing
            # with no history can move most of all — saying nothing here would read as "calm".
            who += " - no reaction history: cannot size this one. Unknown, NOT calm"
        if r.get("date_uncertain"):
            who += f" [date not confirmed: {r['date']} or {r['date_uncertain']}]"
        lines.append(who)

    later = [r for r in ahead if r["days_out"] >= 1 and not r.get("next_session", r["days_out"] == 1)]
    tail = ""
    if later:
        lp = [r["pct_equity"] for r in later if r["pct_equity"] is not None]
        tail = (f"\n\nAlso within two weeks: {', '.join(r['ticker'] for r in later[:8])}"
                + (f" - another {sum(lp):.0f}% of equity." if lp else "."))

    # Say the actual day: "tomorrow" is wrong on a Friday for a Monday print.
    when = (rows[0].get("when") if rows else None) or "TOMORROW"
    by = "TONIGHT" if when == "TOMORROW" else "before then"
    return (f"Reporting {when} - {reason}.\n\n" + "\n".join(lines) + tail +
            "\n\nThis is a date, not a forecast. Nobody knows which way it goes, and a beat is no "
            "guarantee: BTSG beat on both lines AND raised guidance, and closed -18%.\n\n"
            f"The one thing to do: decide {by} whether you are carrying this through the print. "
            "Carrying it on purpose is a position. Carrying it because you forgot is an accident.")
