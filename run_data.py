"""
Data refresh entry point.
Usage: python run_data.py [--full]

Default (daily) run is SMART/incremental: prices always refresh (fast), but the
heavy steps — SEC fundamentals, insider filings, analyst estimates, earnings
calendar — are SKIPPED while they're still fresh (they change quarterly, not
daily). So a normal daily run is ~1 min; the heavy pulls happen automatically
about once a week.

  --full  : Force every step to run, ignoring the freshness windows.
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

# How often each heavy step is allowed to re-run (days). Prices + scoring always run.
FRESH_DAYS = {"fundamentals": 5, "insider": 7, "estimates": 5, "earnings": 5, "institutional": 7, "short": 7, "sentiment": 3, "surprise": 7}


def _last_run(step: str):
    from database import get_conn
    try:
        with get_conn() as c:
            r = c.execute("SELECT value FROM risk_state WHERE key=?", (f"last_run:{step}",)).fetchone()
        return r["value"] if r else None
    except Exception:
        return None


# A cheap fingerprint of the data each heavy step owns. A step may only stamp itself
# complete if this CHANGED, or if the data it owns is already inside its freshness window.
#
# 2026-08-07: every Yahoo-backed step failed upstream, called _mark_run() anyway, and _due()
# then suppressed re-runs for days — estimate_revisions/short_volume/insider sat at 07-31 and
# news_sentiment at 08-01 while risk_state claimed all four ran on 08-07. Marking a step done
# without evidence it wrote anything is how stale data masquerades as fresh.
_STEP_WITNESS = {
    "fundamentals":  "SELECT COUNT(*), MAX(updated_at) FROM fundamentals WHERE pe_ratio IS NOT NULL",
    "estimates":     "SELECT COUNT(*), MAX(date) FROM estimate_revisions",
    "sentiment":     "SELECT COUNT(*), MAX(date) FROM news_sentiment",
    "short":         "SELECT COUNT(*), MAX(date) FROM short_volume",
    "insider":       "SELECT COUNT(*), MAX(filing_date) FROM insider_transactions",
    "earnings":      "SELECT COUNT(*), MAX(earnings_date) FROM earnings_calendar",
    # Accumulating table: row count is the honest freshness signal (a quiet week still adds
    # rows as more names get their first fetch), paired with the newest print seen.
    "surprise":      "SELECT COUNT(*), MAX(earnings_date) FROM earnings_surprise",
    # 13Fs are QUARTERLY: report_date is the right freshness signal. Counting rows alone
    # would make this step re-run every day, since a quiet quarter adds nothing.
    "institutional": "SELECT COUNT(*), MAX(report_date) FROM institutional_holdings",
}


def _witness(step: str):
    """Fingerprint of the data `step` is responsible for — (row_count, max_date)."""
    from database import get_conn
    sql = _STEP_WITNESS.get(step)
    if not sql:
        return None
    try:
        with get_conn() as c:
            return tuple(c.execute(sql).fetchone())
    except Exception:
        return None


# How old the DATA ITSELF may legitimately be before an unchanged witness means the step
# FAILED rather than "there was simply nothing new upstream". Distinct from FRESH_DAYS,
# which is how often we bother to RE-CHECK. 13Fs and SEC fundamentals are quarterly, so an
# unchanged read is the normal state for months; sentiment/short/estimates should move weekly.
# institutional: a quarter-end plus the SEC's 45-day 13F filing deadline means report_date
# legitimately lags by up to ~135 days (Q1 ends Mar 31, Q2 filings land ~Aug 14).
_DATA_MAX_AGE = {"institutional": 150, "fundamentals": 120, "earnings": 120}


def _witness_is_fresh(step: str, w) -> bool:
    """True if the step's own data is already inside its freshness window — the legitimate
    'nothing new upstream, but what we hold is current' case (quiet week, weekend)."""
    if not w or len(w) < 2 or not w[1]:
        return False
    try:
        stamp = str(w[1])[:10]
        max_age = _DATA_MAX_AGE.get(step, FRESH_DAYS.get(step, 5))
        return (date.today() - date.fromisoformat(stamp)).days < max_age
    except Exception:
        return False


def _mark_run(step: str, before=None):
    """Stamp `step` complete — ONLY if it actually landed data.

    Pass the `_witness(step)` taken before the step ran. If the fingerprint did not move
    and the stored data is not already fresh, the step did nothing: leave last_run alone so
    it retries on the next run instead of going quietly stale.
    """
    from database import get_conn
    after = _witness(step)
    if before is not None and after is not None:
        if after == before and not _witness_is_fresh(step, after):
            log.warning(
                "%s: produced no new data and what's stored is stale — NOT marking it "
                "complete, so it retries next run (witness unchanged: %s)", step, after,
            )
            return
    try:
        with get_conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO risk_state (key, value, updated_at) VALUES (?, ?, datetime('now'))",
                (f"last_run:{step}", date.today().isoformat()),
            )
    except Exception:
        pass


def _due(step: str, full: bool) -> bool:
    """True if the step should run now (forced, never run, or older than its window)."""
    if full:
        return True
    last = _last_run(step)
    if not last:
        return True
    try:
        return (date.today() - date.fromisoformat(last)).days >= FRESH_DAYS.get(step, 5)
    except Exception:
        return True


def assemble_tickers() -> list[str]:
    """Every name this refresh fetches: the index universe + what he holds + /jarvis-themes
    discoveries + every name with a researched call, minus the names that no longer price
    (data/price_health.py: 5 market days in a row without a price). Its own function so the wiring is testable."""
    from data.universe import get_universe_tickers as get_universe, drop_dead
    from data.portfolio_loader import get_held_tickers
    tickers = get_universe()
    # Always include whatever you currently hold, even if it's outside the S&P 500,
    # so your real positions get data fetched (and then scored).
    _held = [t for t in get_held_tickers() if t not in set(tickers)]
    if _held:
        tickers = tickers + _held
        log.info(f"  + {len(_held)} held non-S&P names added: {', '.join(_held)}")
    # Names discovered by /jarvis-themes — graded + kept across refreshes (the discovery loop).
    try:
        from themes_lib import all_tickers as _theme_tks
        _disc = [t for t in _theme_tks() if t not in set(tickers)]
        if _disc:
            tickers = tickers + _disc
            log.info(f"  + {len(_disc)} discovered theme names added")
    except Exception:
        pass
    # Any name we've made a researched CALL on — keep pricing it so the Jarvis Calls scorecard's
    # since-call return stays LIVE even after the name leaves your book/the index (else it freezes
    # at its last in-universe close and the scorecard silently goes stale, e.g. an exited ETF).
    try:
        import verdicts as _V
        _vtks = [t for t in _V.all_verdicts() if t not in set(tickers)]
        if _vtks:
            tickers = tickers + _vtks
            log.info(f"  + {len(_vtks)} verdict names added (keep scorecard prices live)")
    except Exception:
        pass
    # Names that no longer price (data/price_health.py) — e.g. an AVOID verdict on a company
    # since taken private would otherwise be re-requested from Yahoo every run.
    # A name he HOLDS is never dropped: if it is halted, he needs the first price the day it returns.
    _n = len(tickers)
    _keep = set(get_held_tickers())
    _live = set(drop_dead(tickers))
    tickers = [t for t in tickers if t in _live or t in _keep]
    if len(tickers) < _n:
        log.info(f"  - {_n - len(tickers)} names skipped (no price for 5+ market days; see price_health)")
    log.info(f"  → {len(tickers)} tickers")
    return tickers


def record_price_health(tickers: list[str], probe: list[str]) -> list[str]:
    """Update the dead-ticker streaks after the price step and return the run's ticker list with
    any name the weekly probe just REVIVED added back. Without that, a revived name skipped this
    Saturday's heavy steps (fundamentals, estimates, insider, short, sentiment) and their
    FRESH_DAYS windows kept it on placeholder factors for most of a week (2026-11-13 review)."""
    from data import price_health
    try:
        out = price_health.record(tickers + probe)   # universe names only, not the macro extras
    except Exception as e:
        log.warning("price_health: streak update failed (prices are still current): %s", e)
        return tickers
    back = [t for t in out.get("revived", []) if t not in set(tickers)]
    if back:
        log.info(f"  + {len(back)} revived name(s) rejoin this run: {', '.join(back)}")
    return tickers + back


SENTIMENT_MAX_MISSED = 0.10     # > this share of names with no headlines = the step is not done


SENTIMENT_RETRY_ROUNDS = 3


def run_sentiment(tickers: list[str], store, workers: int = 8, sleep=time.sleep,
                  rounds: int = SENTIMENT_RETRY_ROUNDS) -> int:
    """Score news sentiment for every ticker; returns how many still got no request at all.

    The news RSS fallback has a breaker (data/yf_client.py). Names that arrive while it is open get
    no request. After the pool they are retried in up to `rounds` rounds, each one WAITING until the
    breaker's cool-down has really passed (the breaker keeps its state - no reset, which would just
    hit a feed that is still throttling). A round that fetches nothing successfully means the feed is
    down: stop there instead of burning more cool-downs. (2026-11-13 review: a throttle burst used to
    blank the rest of the run while the step was stamped done for 3 days.)"""
    from concurrent.futures import ThreadPoolExecutor
    from data import yf_client as Y
    Y.take_rss_skipped()                                 # start clean
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(store, tickers))
    skipped = sorted(Y.take_rss_skipped())
    for n in range(1, rounds + 1):
        if not skipped:
            return 0
        wait = Y.rss_wait_s()
        log.warning("Sentiment: %d name(s) skipped while the news feed was throttled - retry %d/%d "
                    "in %.0fs", len(skipped), n, rounds, wait)
        if wait > 0:
            sleep(wait + 0.5)
        ok_before = Y.rss_ok_count()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(store, skipped))
        skipped = sorted(Y.take_rss_skipped())
        if skipped and Y.rss_ok_count() == ok_before:
            log.warning("Sentiment: retry %d fetched nothing - news feed looks down; stopping", n)
            break
    if skipped:
        log.warning("Sentiment: %d name(s) still without fresh headlines after the retries", len(skipped))
    return len(skipped)


def main():
    full_refresh = "--full" in sys.argv
    start = time.time()
    today = date.today()
    log.info(f"=== Jarvis Data Refresh  {today}  {'(FULL)' if full_refresh else '(daily/incremental)'} ===")

    # 1. Database init
    log.info("Initialising database…")
    import database
    database.init_db()

    # 2. Universe
    log.info("Refreshing S&P 500 universe…")
    from data.universe import refresh_universe
    refresh_universe()
    from data.portfolio_loader import get_held_tickers     # also used by the earnings step
    tickers = assemble_tickers()

    # 3. Market data (prices) — ALWAYS (fast). Also refresh the sector ETFs + SPY so
    #    the momentum factor's relative-strength read finds them in the DB.
    from data.universe import SECTOR_ETF_MAP
    from data.market_data import bulk_refresh, backfill_history, repair_splits
    from regime_engine import MACRO_TICKERS
    extras = list(SECTOR_ETF_MAP) + ["SPY"] + MACRO_TICKERS
    price_tickers = tickers + [e for e in extras if e not in set(tickers)]
    log.info("Prices: 0/{0} done".format(len(price_tickers)))
    # The weekly full refresh also probes the dropped names, so one that prices again comes back.
    from data import price_health
    probe = sorted(price_health.dropped() - set(price_tickers)) if full_refresh else []
    bulk_refresh(price_tickers + probe)
    log.info("Prices: {0}/{0} done".format(len(price_tickers) + len(probe)))
    tickers = record_price_health(tickers, probe)

    # 3b. Repair truncated price histories — ALWAYS (cheap: ~50 candidates, 1-2 batched calls).
    #     bulk_refresh only ever fetches FORWARD, so a series that first landed partial stays
    #     partial forever. That silently mis-scored momentum on held names because
    #     the factor scales a short-window return on the 12-month scale rather than saying
    #     "not enough history". See data/market_data.backfill_history.
    try:
        bf = backfill_history(price_tickers)
        if bf["repaired"]:
            log.info("Backfill: repaired %d series (+%d bars); %d confirmed genuinely young",
                     len(bf["repaired"]), sum(bf["repaired"].values()), len(bf["already_full"]))
    except Exception as e:
        log.warning("Backfill pass failed (prices are still current): %s", e)

    # 3c. Re-adjust split histories — ALWAYS (cheap: one SQL pass, then a batched call for the
    #     handful of names with a one-day jump). Prices are stored adjusted; after a split Yahoo
    #     re-adjusts the whole history but the forward-only fetch keeps our old-scale rows, so the
    #     series shows a crash that never happened and momentum scores the name a LOSER (MTUM 4:1
    #     on 2026-11-05 read "-76.5%"). Only rewritten when Yahoo's own series lacks the jump.
    try:
        sp = repair_splits(price_tickers)
        log.info("Split check: %d suspect series, %d re-adjusted, %d real moves left alone, "
                 "%d unconfirmed (jump dates not in Yahoo's frame), %d refused, %d asked twice",
                 sp["suspects"], len(sp["repaired"]), len(sp["real"]), len(sp["unconfirmed"]),
                 len(sp["no_data"]), len(sp["asked_again"]))
        if sp["no_data"]:   # never a silent skip: say which names stayed unrepaired and why
            log.warning("Split check: %d name(s) left unrepaired this run (re-checked next run): %s",
                        len(sp["no_data"]), "; ".join(f"{t} ({sp['reasons'].get(t, '?')})"
                                                      for t in sp["no_data"][:20]))
    except Exception as e:
        log.warning("Split repair pass failed (prices are still current): %s", e)

    # 4. Fundamentals (SEC + light yfinance) — WEEKLY (quarterly data; skip if fresh)
    if _due("fundamentals", full_refresh):
        _w = _witness("fundamentals")
        log.info("Fetching fundamentals…")
        from data.fundamentals import fetch_fundamentals_hybrid as fetch_fundamentals
        from concurrent.futures import ThreadPoolExecutor, as_completed
        total_t = len(tickers)
        errors = done = 0

        def _fetch_one(tk):
            try:
                fetch_fundamentals(tk)
                return True
            except Exception:
                return False

        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = {ex.submit(_fetch_one, tk): tk for tk in tickers}
            for fut in as_completed(futures):
                done += 1
                if not fut.result():
                    errors += 1
                if done % 50 == 0:
                    log.info(f"Fundamentals: {done}/{total_t} done")
        log.info(f"Fundamentals: {total_t}/{total_t} done ({errors} errors)")
        _mark_run("fundamentals", _w)
    else:
        log.info(f"Fundamentals: cached (last {_last_run('fundamentals')}) — skipping. Use --full to force.")

    # 5. Insider transactions (SEC Form 4) — WEEKLY (skip if fresh). 300 most liquid:
    # affordable since 2026-07-09 (CIK map cached + incremental fetch — a re-run costs
    # ~1 request per name with no new filings; only first-ever names pay the full window).
    INSIDER_N = 300
    if _due("insider", full_refresh):
        _w = _witness("insider")
        log.info(f"Insider: 0/{INSIDER_N} done")
        from data.sec_data import fetch_insider_transactions
        # Genuinely the most liquid (avg $-volume, last ~30d) — `tickers` is
        # ALPHABETICAL, so slicing it covered only A/B-names and left the insider
        # factor structurally dead for ~93% of the universe.
        from database import get_conn as _gc
        with _gc() as _c:
            _dv = _c.execute(
                "SELECT ticker, AVG(close*volume) AS dv FROM daily_prices "
                "WHERE date >= date((SELECT MAX(date) FROM daily_prices), '-30 day') "
                "GROUP BY ticker").fetchall()
        _uni = set(tickers)
        liquid = [r["ticker"] for r in sorted(_dv, key=lambda r: r["dv"] or 0, reverse=True)
                  if r["ticker"] in _uni][:INSIDER_N] or tickers[:INSIDER_N]
        for i, ticker in enumerate(liquid):
            try:
                fetch_insider_transactions(ticker)
            except Exception:
                pass
            if (i + 1) % 50 == 0:
                log.info(f"Insider: {i+1}/{INSIDER_N} done")
        _mark_run("insider", _w)
    else:
        log.info(f"Insider: cached (last {_last_run('insider')}) — skipping. Use --full to force.")

    # 6. Analyst estimate REVISIONS (Zacks-style up/down + consensus drift) — WEEKLY
    if _due("estimates", full_refresh):
        _w = _witness("estimates")
        log.info("Revisions: 0/{0} done".format(len(tickers)))
        from data.estimates import store_revision_signal
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(store_revision_signal, tickers))
        log.info("Revisions: {0}/{0} done".format(len(tickers)))
        _mark_run("estimates", _w)
    else:
        log.info(f"Estimates: cached (last {_last_run('estimates')}) — skipping. Use --full to force.")

    # 6b. Security type (stock vs ETF) — cheap, cached, only classifies names not already labelled.
    #     Added 2026-08-01: ETFs were being factor-scored as companies (DRAM 57.7, POW 46.2 with
    #     growth/quality/revisions all at the neutral 50 placeholder) and were warned about as
    #     "no earnings data" when a fund simply has no earnings.
    try:
        from data.security_type import refresh as _sec_refresh
        _sec_refresh(tickers)
    except Exception as e:
        log.warning(f"Security-type classification failed: {e}")

    # 7. Earnings calendar — WEEKLY for the universe, but ALWAYS for things he is exposed to.
    #    (2026-07-31) the BTSG surprise happened because nothing surfaced its date; the calendar is now the
    #    input to a phone alert, so a 5-day-stale date on a name he OWNS is a missed warning. The
    #    universe sweep stays weekly (it is slow); his exposures re-fetch every run because that is
    #    ~40 tickers, and a shifted date on those is the only kind that can actually hurt him.
    from data.earnings_calendar import fetch_earnings_calendar, purge_past
    n_purged = purge_past()
    if n_purged:
        log.info(f"Earnings calendar: purged {n_purged} past row(s)")
    try:
        # Build this from the SOURCES, not from the "_held"/"_vtks" leftovers above — those hold
        # only names OUTSIDE the universe, so held S&P members would have been excluded from the very refresh meant to fix
        # them.
        _exposed = set(get_held_tickers())
        try:
            import verdicts as _V2
            _exposed |= {t for t, v in _V2.all_verdicts().items()
                         if v.get("call") in ("BUY", "HOLD", "SHORT", "WATCH")}
        except Exception:
            pass
        try:
            import model_track as _MT
            _exposed |= {p["ticker"] for p in (_MT.load_snapshot() or {}).get("positions", [])}
        except Exception:
            pass
        _exposed = sorted(t for t in _exposed if t)
        if _exposed:
            fetch_earnings_calendar(_exposed)
            log.info(f"Earnings calendar: refreshed {len(_exposed)} exposure ticker(s)")
    except Exception as e:
        log.warning(f"Earnings calendar (exposures) failed: {e}")
    # How violently each held name reacts to its OWN prints (earnings_reaction.py, 2026-08-01).
    # Cached ~3-weekly; a company's reaction character changes over quarters, not days.
    try:
        import earnings_reaction
        earnings_reaction.refresh(_exposed if "_exposed" in dir() else get_held_tickers())
    except Exception as e:
        log.warning(f"Earnings reaction profiling failed: {e}")
    if _due("earnings", full_refresh):
        _w = _witness("earnings")
        log.info("Refreshing earnings calendar (full universe)…")
        fetch_earnings_calendar(tickers)
        _mark_run("earnings", _w)
    else:
        log.info(f"Earnings calendar: cached (last {_last_run('earnings')}) — skipping. Use --full to force.")

    # 7b. Historical earnings SURPRISES — WEEKLY, INCREMENTAL (data/earnings_surprise.py).
    # Pure data collection: nothing reads this into a score. It exists so post-earnings drift can
    # be GRADED in this universe (backtest_surprise.py) before anyone gives it a weight — the
    # low-volatility lesson, where a textbook-solid factor measured backwards here.
    # Incremental by design: a full 1500-name sweep is ~10 minutes of Yahoo calls, so each run
    # only refreshes names whose stored history is over a month old. Coverage deepens weekly.
    if _due("surprise", full_refresh):
        _w = _witness("surprise")
        try:
            from data.earnings_surprise import fetch_surprises, stale_tickers
            _stale = stale_tickers(tickers, days=30)[:400]
            if _stale:
                log.info("Refreshing earnings surprises (%d stale name(s))…", len(_stale))
                fetch_surprises(_stale)
            _mark_run("surprise", _w)
        except Exception as e:
            log.warning(f"Earnings surprise refresh failed: {e}")
    else:
        log.info(f"Earnings surprises: cached (last {_last_run('surprise')}) — skipping.")

    # 8. Superinvestor 13F holdings — WEEKLY (13F is quarterly; weekly catch is plenty)
    if _due("institutional", full_refresh):
        _w = _witness("institutional")
        log.info("Refreshing superinvestor 13F holdings…")
        try:
            from data.superinvestors import refresh_superinvestors
            refresh_superinvestors()
        except Exception as e:
            log.warning(f"Superinvestors refresh failed: {e}")
        _mark_run("institutional", _w)
    else:
        log.info(f"Superinvestors: cached (last {_last_run('institutional')}) — skipping. Use --full to force.")

    # 8b. FINRA short-volume — WEEKLY (free, no signup)
    if _due("short", full_refresh):
        _w = _witness("short")
        log.info("Refreshing FINRA short volume…")
        try:
            from data.short_finra import refresh_short_volume
            refresh_short_volume(tickers)
        except Exception as e:
            log.warning(f"Short-volume refresh failed: {e}")
        _mark_run("short", _w)
    else:
        log.info(f"Short volume: cached (last {_last_run('short')}) — skipping. Use --full to force.")

    # 8c. News sentiment (VADER + finance lexicon on recent headlines) — every 3 days
    if _due("sentiment", full_refresh):
        _w = _witness("sentiment")
        log.info("Sentiment: 0/{0} done".format(len(tickers)))
        from data.sentiment import store_sentiment_signal
        missed = run_sentiment(tickers, store_sentiment_signal)
        log.info("Sentiment: {0}/{0} done".format(len(tickers)))
        if missed > SENTIMENT_MAX_MISSED * len(tickers):
            # most of the run got no headlines: do NOT stamp it done for 3 days - retry next refresh
            log.warning("Sentiment: %d of %d names got no headlines (news feed throttled/down) - "
                        "step left due so the next refresh retries", missed, len(tickers))
        else:
            _mark_run("sentiment", _w)
    else:
        log.info(f"Sentiment: cached (last {_last_run('sentiment')}) — skipping. Use --full to force.")

    # 9. Market regime — ALWAYS (cheap; needs the fresh prices computed above) + phone alerts
    try:
        from regime_engine import regime_summary
        r = regime_summary()
        if r.get("ok"):
            log.info(f"Regime: {r['label']} ({r['score']}/100, raw {r.get('raw_score')}) — lean {r['equity_pct']}% long")
            try:
                import alerts
                fired = alerts.check_and_alert(r)
                if fired:
                    log.info(f"Alerts sent: {', '.join(fired)}")
            except Exception as e:
                log.warning(f"Alert check failed: {e}")
    except Exception as e:
        log.warning(f"Regime compute failed: {e}")

    # 9b. Institutional flow (DIX/GEX, free daily CSV) + rotation early-warning — ALWAYS
    #     (cheap). Warning fires (phone push, once/month) only when the book is crowded
    #     momentum AND the trade is extended AND the calendar window is hostile.
    try:
        from data.dix_gex import refresh as dg_refresh
        n = dg_refresh()
        log.info(f"DIX/GEX: {n} rows" if n else "DIX/GEX: fetch failed (showing n/a)")
    except Exception as e:
        log.warning(f"DIX/GEX refresh failed: {e}")
    try:
        import rotation_monitor
        ra = rotation_monitor.check_and_push()
        log.info(f"Rotation monitor: {ra['level']} (tilt {ra['tilt']}, MTUM-SPY 3mo "
                 f"{ra['spread']}%, hostile={ra['hostile']})")
    except Exception as e:
        log.warning(f"Rotation monitor failed: {e}")

    # 10. Level monitoring — compare closes against each call's stop/target/buy_below and
    #     phone-push + dashboard-banner on breach/hit/entry. Never a bare pass: log a WARNING
    #     if this step fails so a broken monitor doesn't silently stop watching your stops.
    try:
        import monitor
        active, fired = monitor.check_levels()
        # Always log SOMETHING — silence here would be ambiguous between "ran fine, zero
        # events" and "silently never ran", exactly the fake-calm gap this terminal avoids.
        log.info(f"Level monitoring: {len(active)} active event(s)"
                 + (f", {len(fired)} newly fired ({', '.join(fired)})" if fired else ""))
    except Exception as e:
        log.warning(f"Level monitoring failed: {e}")

    # 11. Model-portfolio tracker — one NAV point per day for the frozen Jarvis model
    #     (model_track.py; the owner 2026-07-11: "how would this portfolio perform over time").
    try:
        import model_track
        r = model_track.update()
        log.info(f"Model tracker: {r if r else 'skipped (no snapshot or stale prices)'}")
    except Exception as e:
        log.warning(f"Model tracker failed: {e}")

    # 11b. The FLAGSHIP FUND (fund.py, 2026-11-15) — the managed successor of the frozen model book:
    #      processes every new session in order (cash at the T-bill rate, fills decided earlier,
    #      thesis-check lines, the 20% cap) and pushes only when something needs attention.
    #      Rules: FUND_RULES.md. A mirror refuses; this only writes on the host.
    try:
        import fund
        r = fund.update()
        log.info(f"Flagship fund: {r if r else 'no fund yet (fund.py init on the host)'}")
    except Exception as e:
        log.warning(f"Flagship fund failed: {e}")

    # 12. Reversal noticeboard — record any NEW rare-reversal setups (reversal_watch.py; the owner
    #     2026-07-30: "sometimes you need a reversal play or two, like my legendary axon play...
    #     keep it separate so its sth to take note of"). Deliberately a separate ledger, not part
    #     of the model book: the setup is rare, so this is expected to add nothing most days.
    #     Each new setup banks its price + the SPY level so a forward record accumulates.
    try:
        import reversal_watch
        added = reversal_watch.record()
        log.info(f"Reversal watch: {('new setup(s): ' + ', '.join(added)) if added else 'nothing new'}")
    except Exception as e:
        log.warning(f"Reversal watch failed: {e}")

    # 13. Earnings-exposure push — one alert per print, for positions he OWNS reporting TOMORROW
    #     (earnings_risk.py). Added 2026-07-31 after BTSG beat, raised guidance and fell 18% on a
    #     green tape with no warning. The date was in earnings_calendar and on the Events tab
    #     the whole time — a date nobody sees is the same as no date. De-duped per (ticker, date) so
    #     this cannot become the next FRAGILE.
    try:
        import earnings_risk
        r = earnings_risk.notify_due()
        log.info(f"Earnings push: {r if r else 'nothing due'}")
    except Exception as e:
        log.warning(f"Earnings push failed: {e}")

    # 14. Market Brief — the newsletter's data layer (market_brief.py). Written to disk each run
    #     so the brief exists whether he opens the dashboard, reads the text file, or asks
    #     /jarvis-brief for the researched version. Two jobs here beyond rendering:
    #       - backfill sectors for OFF-INDEX holdings/calls, because without it off-index names are
    #         invisible to every sector read (his non-S&P names carry no sector in `universe`);
    #       - persist the text so a refresh that happened while the PC was asleep still leaves a
    #         dated brief behind.
    #     The dashboard bakes its own copy at build time; this step is what keeps the inputs honest.
    try:
        import market_brief
        filled, skipped = market_brief.backfill_sectors()
        if filled:
            log.info(f"Market brief: backfilled {filled} sector(s)")
        import pathlib
        d = market_brief.full()
        out = pathlib.Path(__file__).parent / "output" / f"market_brief_{d['as_of']}.txt"
        out.parent.mkdir(exist_ok=True)
        out.write_text(market_brief.to_text(d), encoding="utf-8")
        bl = d.get("bottom_line") or {}
        log.info(f"Market brief: {out.name} · move today = {bl.get('move', 'n/a')}")
    except Exception as e:
        log.warning(f"Market brief failed: {e}")

    # Account-equity curve. portfolio_history had NO writer at all — seeded once in June by a
    # throwaway script, then abandoned, so the dashboard's account curve froze on 2026-06-22
    # and kept rendering as if complete. One row per sync date, net equity, idempotent.
    try:
        from data.portfolio_loader import record_equity_snapshot
        snap = record_equity_snapshot()
        if snap:
            log.info("Equity curve: recorded %s = $%s", snap[0], f"{snap[1]:,.2f}")
        else:
            log.info("Equity curve: nothing to record (no synced account value)")
    except Exception as e:
        log.warning("Equity snapshot failed: %s", e)

    # LAST STEP — the refresh checks its own work. Everything above can "succeed" while
    # writing nothing (that is precisely how 2026-08-07 happened), so the only trustworthy
    # signal is the DATA's age, not any step's return. Pushes one ntfy alert naming the
    # single command that repairs it; de-duped, so a known problem does not nag daily.
    try:
        import data_health
        rows = data_health.check()
        not_ok = [r for r in rows if r["status"] != "OK"]
        if not_ok:
            log.warning("DATA HEALTH: %d feed(s) not fresh — %s",
                        len(not_ok), ", ".join(f"{r['feed']} {r['status']}" for r in not_ok))
            for line in data_health.report(rows).splitlines():
                log.warning("  %s", line)
        else:
            log.info("Data health: all %d feeds inside their freshness window", len(rows))
        data_health.alert(rows)
    except Exception as e:
        # A failed health check must be LOUD — a silent one is the all-clear this prevents.
        log.error("DATA HEALTH CHECK ITSELF FAILED: %s — treat freshness as UNKNOWN, not OK", e)

    elapsed = time.time() - start
    mode = "FULL" if full_refresh else "daily"
    log.info(f"=== Data refresh complete ({mode}) in {elapsed:.0f}s ===")


if __name__ == "__main__":
    main()
