"""
Scoring entry point — computes the 0-100 composite for the universe ($0/keyless, no AI).
Usage: python run_scoring.py [--puts] [--no-ai]

  --puts  : also print the bottom-10 put candidates
  --no-ai : accepted for backward-compat (the paid-AI step was removed; scoring is always
            free now). The advisor lives in the Claude Code /jarvis skills.
"""

import sys
import time
import logging
from datetime import date

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

RUN_PUTS = "--puts" in sys.argv
SKIP_AI  = "--no-ai" in sys.argv

# A factor sitting at exactly 50.0 for this share of the universe is a dead feed, not a view.
_PLACEHOLDER_ALARM = 0.90

# Only factors whose feeds cover the WHOLE universe can be judged this way. institutional
# (16-20 funds' 13Fs), insider (Form 4s) and sentiment (news coverage) are sparse BY DESIGN
# — institutional sits ~90% neutral on a healthy day. Alarming on those every run would
# train the warning to be ignored, which is how the 08-07 breakage stayed invisible.
_DENSE_FACTORS = ("momentum", "value", "quality", "growth", "revisions", "short")


def _placeholder_audit(today):
    """Which factors are at the neutral-50 placeholder for ~the whole universe?

    Returns [(factor, pct_at_neutral, weight), ...] for the offenders, worst first.
    A factor legitimately lands on 50 for a handful of names (missing input -> neutral);
    landing there for >90% of 1,500 names means the feed behind it is empty.
    """
    from database import get_conn
    from factors.composite import get_weights

    weights, _ = get_weights()
    offenders = []
    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM factor_scores WHERE date=?", (today.isoformat(),)
        ).fetchone()[0]
        if not total:
            return []
        for factor in _DENSE_FACTORS:
            col = f"f_{factor}"
            n_neutral = conn.execute(
                f"SELECT COUNT(*) FROM factor_scores "
                f"WHERE date=? AND {col} IS NOT NULL AND ABS({col} - 50.0) < 0.001",
                (today.isoformat(),),
            ).fetchone()[0]
            frac = n_neutral / total
            if frac >= _PLACEHOLDER_ALARM:
                offenders.append((factor, frac * 100, float(weights.get(factor, 0.0))))
    return sorted(offenders, key=lambda x: -x[2])


def scoring_tickers() -> list[str]:
    """What gets graded: the universe + his holdings + /jarvis-themes discoveries, minus names that
    no longer price (data/price_health.py). A dead discovery used to be added back here and graded
    nightly on a frozen price series (2026-11-13 review). A name he HOLDS is always graded."""
    from data.universe import get_universe_tickers as get_universe, drop_dead
    tickers = get_universe()
    if not tickers:
        return []
    # Always grade your current holdings too, even if outside the S&P 500.
    from data.portfolio_loader import get_held_tickers
    _held = [t for t in get_held_tickers() if t not in set(tickers)]
    if _held:
        tickers = tickers + _held
        log.info(f"  + {len(_held)} held non-S&P names added to scoring: {', '.join(_held)}")
    try:
        from themes_lib import all_tickers as _theme_tks
        _disc = drop_dead([t for t in _theme_tks() if t not in set(tickers)])
        if _disc:
            tickers = tickers + _disc
            log.info(f"  + {len(_disc)} discovered theme names added to scoring")
    except Exception:
        pass
    return tickers


def main():
    start = time.time()
    today = date.today()
    log.info(f"=== Jarvis Scoring Run  {today} ===")

    import database
    database.init_db()

    from data.universe import get_universe_tickers as get_universe
    from data.providers import get_vix
    from factors.composite import score_universe
    from factors.regime_weights import get_weights

    tickers = scoring_tickers()
    if not tickers:
        log.error("Universe is empty — run `python run_data.py` first.")
        return

    log.info(f"Scoring {len(tickers)} tickers...")
    _, regime = get_weights()
    _vix = get_vix()
    log.info(f"  Regime: {regime}  VIX: {_vix:.1f}" if _vix is not None else f"  Regime: {regime}  VIX: n/a")

    # A refresh must reflect CURRENT data: clear today's cached scores so score_universe
    # recomputes on the latest prices/factors (run_data refreshes those just before this).
    # Without this, a 2nd run on the same day would silently reuse the morning's scores.
    from database import get_conn
    with get_conn() as _c:
        _c.execute("DELETE FROM factor_scores WHERE date=?", (today.isoformat(),))

    total = len(tickers)
    log.info(f"Scoring: 0/{total} done")
    def _progress(i, n, tk):
        if i % 50 == 0:
            log.info(f"Scoring: {i}/{n} done")
    scored = score_universe(tickers, progress_cb=_progress)
    log.info(f"Scoring: {total}/{total} done")

    # Integrity check — a factor that is at the neutral-50 placeholder for nearly the whole
    # universe is MEASURING NOTHING, and its weight has silently collapsed to a constant.
    # On 2026-08-08 an emptied fundamentals table put value+quality+growth (.40 of the
    # composite) at 50 for 1,538 of 1,540 names and this run still recorded status='ok'.
    # A degraded run must say so, loudly, rather than ship a ranking built on placeholders.
    degraded = _placeholder_audit(today)
    status = "degraded" if degraded else "ok"
    notes = f"Regime: {regime}" + (" +puts" if RUN_PUTS else "")
    if degraded:
        dead_w = sum(w for _, _, w in degraded)
        detail = ", ".join(f"{f} {pct:.0f}%" for f, pct, _ in degraded)
        notes += f" | DEGRADED: {detail} at neutral-50 ({dead_w:.0%} of composite weight is dead)"
        log.warning("=" * 72)
        log.warning("SCORES ARE DEGRADED — do not trade this ranking.")
        for f, pct, w in degraded:
            log.warning("  %-14s %5.1f%% of the universe at the neutral-50 placeholder (weight %.2f)",
                        f, pct, w)
        log.warning("  %.0f%% of the composite weight is a constant. Likely an empty upstream feed;", dead_w * 100)
        log.warning("  check the fundamentals table, then re-run:  python run_data.py --full")
        log.warning("=" * 72)

    # Log the run
    from database import get_conn
    elapsed = time.time() - start
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO run_log (run_type, started_at, finished_at, tickers_updated, status, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "scoring",
                str(today),
                str(today),
                len(scored),
                status,
                notes,
            ),
        )

    log.info(f"=== Scoring complete in {elapsed:.0f}s ===")

    top10 = sorted(scored, key=lambda x: x["composite_score"], reverse=True)[:10]
    log.info("\n  TOP 10 LONGS:")
    for i, s in enumerate(top10, 1):
        log.info(f"    {i:2d}. {s['ticker']:6s}  {s['composite_score']:.1f}  {s.get('sector','')}")

    if RUN_PUTS:
        bot10 = sorted(scored, key=lambda x: x["composite_score"])[:10]
        log.info("\n  TOP 10 PUT CANDIDATES:")
        for i, s in enumerate(bot10, 1):
            log.info(f"    {i:2d}. {s['ticker']:6s}  {s['composite_score']:.1f}  {s.get('sector','')}")


if __name__ == "__main__":
    main()
