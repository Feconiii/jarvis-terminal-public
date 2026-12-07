"""
factors/composite.py — Composite scorer: runs all 8 factors, sector percentile ranks.
Outputs 0-100 score per stock.
"""
import numpy as np
import pandas as pd
from datetime import date
from database import get_conn
from data.fundamentals import get_fundamentals
from factors import momentum, value, quality, growth, revisions, short_interest, insider, institutional, sentiment
from factors.regime_weights import get_weights
from config import SCORING_CFG
import logging, time

log = logging.getLogger(__name__)

# A factor needs at least this share of its own inputs before the composite will use
# it at all; below this its weight is redistributed. A name needs at least
# MIN_GRADED_WEIGHT of the 1.00 vector backed by real data or it is flagged
# low_coverage. (2026-09-08 -- see the renormalisation note in score_ticker.)
MIN_FACTOR_COVERAGE = 0.34
MIN_GRADED_WEIGHT = 0.50


def score_ticker(ticker: str, sector: str = "Unknown") -> dict:
    """Score a single ticker across all 8 factors. Returns score dict."""
    try:
        fin = get_fundamentals(ticker)
        fin["ticker"] = ticker

        weights, regime = get_weights()

        f_mom  = momentum.score(ticker, sector)
        f_val  = value.score(fin)
        f_qual = quality.score(fin)
        f_grow = growth.score(fin)
        f_rev  = revisions.score(ticker)
        f_si   = short_interest.score(fin)
        f_ins  = insider.score(ticker)
        f_inst = institutional.score(ticker)
        f_sent = sentiment.score(ticker)

        results = {
            "momentum": f_mom, "value": f_val, "quality": f_qual, "growth": f_grow,
            "revisions": f_rev, "short": f_si, "insider": f_ins,
            "institutional": f_inst, "sentiment": f_sent,
        }
        factors = {k: (v.get("score") if v.get("score") is not None else 50.0)
                   for k, v in results.items()}

        # RENORMALISE OVER THE FACTORS THAT ACTUALLY HAVE DATA (2026-09-08).
        #
        # This used to be `sum(score * weight)` with a missing factor contributing the
        # literal 50 at FULL weight. Measured on 2026-09-05: institutional was a placeholder
        # for 90.1% of the universe, insider 85.4%, sentiment 71.3% -- so ~0.10 of the weight
        # vector was a constant, every score was shrunk ~8% toward the middle, and a name's
        # grade depended partly on how much data it happened to have rather than what the
        # data said. It also meant the SHIPPED formula was not the one any backtest in this
        # repo has ever graded: every harness renormalises (`num/den`). See
        # `research_coverage_bias.py` and RESEARCH_STOCKPICKING.md section 10.
        #
        # A factor below MIN_FACTOR_COVERAGE is dropped rather than trusted: renormalising
        # the sub-averages means one real input out of five now produces a confident-looking
        # extreme (growth 80.0 on 20% coverage), which would be a worse bug than the one
        # being fixed. Its weight is redistributed across the factors that do have data.
        num = den = 0.0
        used = {}
        for k, v in factors.items():
            cov = results[k].get("coverage")
            cov = 1.0 if cov is None else float(cov)
            if cov < MIN_FACTOR_COVERAGE:
                continue
            w = weights.get(k, 1 / 8)
            num += v * w
            den += w
            used[k] = round(cov, 3)

        # den is the share of the weight vector backed by real data. Below the floor the
        # name is still scored (nothing downstream can take a None) but is flagged so the
        # idea surfaces can refuse to act on it -- "missing = n/a, never a plausible default".
        graded_weight = round(den, 3)
        raw_composite = (num / den) if den > 0 else 50.0
        low_coverage = den < MIN_GRADED_WEIGHT
        ticker_sector = fin.get("sector") or sector or "Unknown"

        return {
            "ticker":          ticker,
            "sector":          ticker_sector,
            "raw_composite":   round(raw_composite, 2),
            "composite":       round(raw_composite, 2),
            "composite_score": round(raw_composite, 2),  # alias for run_scoring.py
            "regime":          regime,
            "graded_weight":   graded_weight,
            "low_coverage":    low_coverage,
            "factor_coverage": used,
            "f_momentum":      round(factors["momentum"], 1),
            "f_value":         round(factors["value"], 1),
            "f_quality":       round(factors["quality"], 1),
            "f_growth":        round(factors["growth"], 1),
            "f_revisions":     round(factors["revisions"], 1),
            "f_short":         round(factors["short"], 1),
            "f_insider":       round(factors["insider"], 1),
            "f_institutional": round(factors["institutional"], 1),
            "f_sentiment":     round(factors["sentiment"], 1),
            "sent_polarity":   f_sent.get("polarity"),
            "sent_buzz":       f_sent.get("buzz", 0),
            "piotroski":       fin.get("piotroski_score", 0),
            "altman_z":        fin.get("altman_z", 0),
            "pe_ratio":        fin.get("pe_ratio", 0),
            "short_pct":       fin.get("short_pct_float", 0),
            "insider_flow":    f_ins.get("net_flow", 0),
            "cluster_buy":     f_ins.get("cluster_buy", False),
            "ceo_cfo_buys":    f_ins.get("ceo_cfo_buys", 0),
            "analyst_target":  fin.get("target_price", 0),
        }
    except Exception as e:
        log.warning(f"Score failed for {ticker}: {e}")
        return {
            "ticker": ticker, "sector": "Unknown",
            "composite": 50.0, "composite_score": 50.0,
            "raw_composite": 50.0, "graded_weight": 0.0,
            "low_coverage": True, "factor_coverage": {}, "error": str(e)
        }


def sector_percentile_rank(df: pd.DataFrame) -> pd.DataFrame:
    """
    Finalise scores. The composite GRADE is the absolute weighted-average of the 8 factor
    sub-scores (0-100). Same formula for every stock — in the S&P 500 or not — and it can
    never exceed the sub-scores, so no more "composite 100 while the factors are lower."

    A SEPARATE `sector_rank` field holds the universe-wide percentile (relative standing),
    and the long/short flag keys off that percentile (top/bottom quintile of the universe).
    """
    df = df.copy()
    if "sector" not in df.columns or df["sector"].isna().all():
        df["sector"] = "Unknown"
    df["sector"] = df["sector"].fillna("Unknown")

    if "raw_composite" not in df.columns or df["raw_composite"].isna().all():
        df["raw_composite"] = df.get("composite", 50.0)

    # GRADE = absolute weighted-average factor score (index-independent, bounded by the factors).
    df["composite"] = df["raw_composite"].round(2)
    df["composite_score"] = df["composite"]

    # Relative standing = percentile of that absolute grade across the WHOLE universe, so
    # off-index names are ranked against the same yardstick (not a tiny per-sector bucket).
    df["sector_rank"] = (df["raw_composite"].rank(pct=True) * 100).round(1)

    long_q  = SCORING_CFG.get("long_quintile", 80)
    short_q = SCORING_CFG.get("short_quintile", 20)
    df["long_short_flag"] = df["sector_rank"].apply(
        lambda x: "LONG" if x >= long_q else ("SHORT" if x <= short_q else "NEUTRAL")
    )
    df["rank"] = df["composite"].rank(ascending=False, method="min").astype(int)
    return df


def score_universe(tickers: list, progress_cb=None) -> list:
    """
    Score all tickers. Uses DB cache (today's scores), re-scores stale ones.
    Returns list of dicts (one per ticker).
    """
    today = date.today().isoformat()

    # Load today's cached scores
    try:
        with get_conn() as conn:
            cached = conn.execute(
                "SELECT * FROM factor_scores WHERE date=?", (today,)
            ).fetchall()
        cached_tickers = {r["ticker"] for r in cached}
        cached_rows    = {r["ticker"]: dict(r) for r in cached}
        # Ensure composite_score alias exists on cached rows
        for r in cached_rows.values():
            if "composite_score" not in r:
                r["composite_score"] = r.get("composite", 50.0)
    except Exception:
        cached_tickers = set()
        cached_rows = {}

    to_score = [t for t in tickers if t not in cached_tickers]
    new_results = []

    # Ticker→sector map from the universe table, so ranking is sector-NEUTRAL
    # (each name graded against its GICS peers, not the whole market). Fundamentals
    # carry no sector, so without this every name ranks in one "Unknown" bucket.
    try:
        with get_conn() as conn:
            sec_map = {r["ticker"]: (r["sector"] or "Unknown")
                       for r in conn.execute("SELECT ticker, sector FROM universe").fetchall()}
    except Exception:
        sec_map = {}

    log.info(f"  {len(cached_tickers)} cached, scoring {len(to_score)} new tickers...")

    for i, ticker in enumerate(to_score):
        row = score_ticker(ticker, sector=sec_map.get(ticker, "Unknown"))
        new_results.append(row)
        if progress_cb:
            progress_cb(i + 1, len(to_score), ticker)
        if (i + 1) % 10 == 0:
            log.info(f"  {i+1}/{len(to_score)} scored")

    all_results = list(cached_rows.values()) + new_results

    if not all_results:
        return []

    # Sector percentile ranking across full universe
    df = pd.DataFrame(all_results)
    df = sector_percentile_rank(df)

    # Persist new scores to DB
    for _, row in df.iterrows():
        if row.get("ticker") in {r["ticker"] for r in new_results}:
            try:
                with get_conn() as conn:
                    conn.execute("""
                        INSERT OR REPLACE INTO factor_scores
                        (ticker, date, f_momentum, f_value, f_quality, f_growth,
                         f_revisions, f_short, f_insider, f_institutional, f_sentiment,
                         composite, raw_composite, sector_rank, long_short_flag,
                         piotroski, altman_z, sector, graded_weight, low_coverage)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (
                        row["ticker"], today,
                        row.get("f_momentum"), row.get("f_value"),
                        row.get("f_quality"), row.get("f_growth"),
                        row.get("f_revisions"), row.get("f_short"),
                        row.get("f_insider"), row.get("f_institutional"),
                        row.get("f_sentiment"),
                        row.get("composite"), row.get("raw_composite"),
                        row.get("sector_rank"),
                        row.get("long_short_flag"),
                        row.get("piotroski"), row.get("altman_z"),
                        row.get("sector", "Unknown"),
                        row.get("graded_weight"),
                        1 if row.get("low_coverage") else 0,
                    ))
            except Exception as e:
                log.debug(f"DB persist failed for {row.get('ticker')}: {e}")

    # Return as list of dicts (sorted best to worst)
    df = df.sort_values("composite", ascending=False).reset_index(drop=True)
    return df.to_dict("records")
