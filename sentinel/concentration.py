"""HOW MANY BETS DOES THE BOOK ACTUALLY HAVE, RIGHT NOW.

    Many positions can be only a few independent bets.

That gap is the most expensive fact about a concentrated book. Several measurements in
2026-07/08 landed on the same cause, from different angles: the
failure mode is not stock selection, it is correlation. A book of ~19 names can, on a bad
day, be roughly two bets.

WHY THIS IS NOT AN ALERT, which is the important part of this file.

The owner asked for a correlation watch (2026-08-10). It was graded before anything was built
(`python -m sentinel.grade_correlation`) and it came back NOT PREDICTIVE:

    horizon   after high correlation   otherwise   verdict
        10d   +4.72% (worst -4.81%)    +3.34% (worst -3.30%)   just more volatile
        21d  +12.92% (worst -6.29%)    +6.58% (worst -4.77%)   just more volatile

High correlation produces deeper dips AND higher returns. That is a VOLATILITY state, not a
direction — and grading it on drawdown alone (the first attempt) scored a vol spike as a danger
signal, which is precisely how FRAGILE got shipped and then had to be silenced at 93% false.

Worse for the warning case: the eight highest-correlation readings on record are all April 2025 —
the tariff-crash bottom — and the book rose 9-22% over the next ten sessions from every one of
them. An alarm on this signal would have buzzed at the exact moment to do nothing — it would have
told him to sell the low. That is the most expensive possible false positive, so this measure gets
NO phone push, in any state. It is reported, never pushed.

What it IS good for is the coincident read, which needs no forecasting skill: when rho is high his
diversification is genuinely gone, and the trailing 21-day book return on those days is -1.61%
against +8.67% on every other day. So the honest product is a STATEMENT ABOUT TODAY — the same
family as "a stop you set was crossed" and "you report tomorrow" — worded so it cannot be mistaken
for a forecast.

Coverage caveat, stated because it bounds every number above: only part of the book had enough
shared price history to grade. The live reading uses whatever the droplet actually has, and says
how many names went into it rather than implying it covered the book.
"""
from __future__ import annotations

import statistics

WINDOW = 21          # ~1 month of sessions
MIN_NAMES = 4        # below this an "average pairwise correlation" is not a statistic


def _corr(a, b):
    n = len(a)
    if n < 5:
        return None
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return None
    return sum((a[i] - ma) * (b[i] - mb) for i in range(n)) / (va ** 0.5 * vb ** 0.5)


def read(panel: dict, book: list[str], window: int = WINDOW) -> dict | None:
    """Average pairwise correlation of the book and the effective-bet count it implies.

    Returns None when too few names have usable history — an unmeasurable book is UNKNOWN, and a
    made-up "looks fine" here would be the worst kind of comfort. `covered` is always reported so
    a partial read can never be mistaken for a whole-book read (the same partial-sum honesty rule
    the earnings card follows).
    """
    rets = {}
    for tk in book:
        s = (panel or {}).get(tk) or {}
        cl = [c for c in (s.get("close") or []) if c]
        if len(cl) < window + 2:
            continue
        r = [cl[i] / cl[i - 1] - 1 for i in range(len(cl) - window, len(cl))]
        if len(r) >= window - 1:
            rets[tk] = r
    if len(rets) < MIN_NAMES:
        return None

    tks = sorted(rets)
    n = len(tks)
    cs = []
    for x in range(n):
        for y in range(x + 1, n):
            c = _corr(rets[tks[x]], rets[tks[y]])
            if c is not None:
                cs.append(c)
    if not cs:
        return None
    rho = statistics.fmean(cs)
    # n names at correlation rho behave like this many independent positions. At rho=0 it is n;
    # at rho=1 it is 1. This is the number he actually holds.
    eff = n / (1 + (n - 1) * rho) if rho > -1 / (n - 1) else float(n)
    return {"rho": round(rho, 3), "eff_bets": round(eff, 1),
            "n_names": n, "covered": n, "book_size": len(book), "window": window}


def to_line(r: dict | None) -> str:
    """One plain-English line for the daily brief. Never a warning — see the module docstring."""
    if not r:
        return "Book concentration: not measurable today (too little shared price history)."
    part = ("" if r["covered"] >= r["book_size"]
            else f" (measured on {r['covered']} of {r['book_size']} names)")
    return (f"Book concentration: your {r['book_size']} positions are behaving like "
            f"{r['eff_bets']:.1f} independent bets (average correlation {r['rho']:.2f}){part}. "
            f"This is a description of today, not a forecast - it does not predict a drop.")
