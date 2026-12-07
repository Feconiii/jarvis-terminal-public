"""
database.py — SQLite database initialization and connection management.
Single source of truth for all persistent data in Jarvis.
"""
import sqlite3
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(__file__).parent / "cache" / "jarvis.db"
DB_PATH.parent.mkdir(exist_ok=True)


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    """Create all tables if they don't exist."""
    with get_conn() as conn:
        conn.executescript("""
        -- Universe
        CREATE TABLE IF NOT EXISTS universe (
            ticker TEXT PRIMARY KEY,
            name TEXT, sector TEXT, sub_industry TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- Daily prices
        CREATE TABLE IF NOT EXISTS daily_prices (
            ticker TEXT, date TEXT, open REAL, high REAL,
            low REAL, close REAL, volume INTEGER, adj_close REAL,
            PRIMARY KEY (ticker, date)
        );

        -- Fundamentals (24 derived ratios)
        CREATE TABLE IF NOT EXISTS fundamentals (
            ticker TEXT, period TEXT,
            roe REAL, roa REAL, gross_margin REAL, operating_margin REAL,
            net_margin REAL, revenue_growth_yoy REAL, revenue_growth_qoq REAL,
            earnings_growth_yoy REAL, earnings_growth_qoq REAL,
            debt_to_equity REAL, fcf_yield REAL, current_ratio REAL,
            ar_to_revenue REAL, cfo_to_ni REAL, accruals_ratio REAL,
            retained_earnings REAL, working_capital REAL, total_liabilities REAL,
            ebit REAL, rd_expense REAL, shares_outstanding REAL,
            dividends_paid REAL, buybacks REAL, asset_turnover REAL,
            pe_ratio REAL, pb_ratio REAL, ps_ratio REAL, ev_ebitda REAL,
            market_cap REAL, enterprise_value REAL, beta REAL,
            short_pct_float REAL, short_ratio REAL, shares_short REAL,
            current_price REAL, target_price REAL, analyst_rating REAL,
            forward_eps REAL, trailing_eps REAL,
            piotroski_score INTEGER, altman_z REAL,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (ticker, period)
        );

        -- Annual fundamental history (SEC XBRL, ~6yr) — the trend behind the snapshot:
        -- is growth durable or a one-quarter pop? Stored as a by-product of the weekly
        -- SEC fundamentals fetch (same companyfacts payload, zero extra requests).
        CREATE TABLE IF NOT EXISTS fundamental_history (
            ticker TEXT, fiscal_end TEXT,
            revenue REAL, gross_profit REAL, op_income REAL, net_income REAL,
            cfo REAL, capex REAL,
            PRIMARY KEY (ticker, fiscal_end)
        );

        -- Short interest snapshots
        CREATE TABLE IF NOT EXISTS short_interest (
            ticker TEXT, date TEXT,
            short_pct_float REAL, short_ratio REAL, shares_short INTEGER,
            PRIMARY KEY (ticker, date)
        );

        -- Analyst estimate REVISIONS (Zacks-style: up/down breadth + consensus drift)
        CREATE TABLE IF NOT EXISTS estimate_revisions (
            ticker TEXT PRIMARY KEY, date TEXT,
            breadth_y REAL, breadth_q REAL, drift_90d REAL, drift_30d REAL,
            up30 INTEGER, down30 INTEGER, n_analysts INTEGER
        );

        -- Insider transactions (Form 4)
        CREATE TABLE IF NOT EXISTS insider_transactions (
            ticker TEXT, filing_date TEXT, insider_name TEXT,
            insider_title TEXT, transaction_type TEXT, transaction_code TEXT,
            shares REAL, price REAL, value REAL, ownership_type TEXT,
            is_ceo_cfo INTEGER DEFAULT 0,
            PRIMARY KEY (ticker, filing_date, insider_name, transaction_code)
        );

        -- Institutional holdings (13-F)
        CREATE TABLE IF NOT EXISTS institutional_holdings (
            fund_name TEXT, ticker TEXT, report_date TEXT,
            shares_held INTEGER, market_value REAL, pct_portfolio REAL,
            prev_shares INTEGER, change_shares INTEGER,
            PRIMARY KEY (fund_name, ticker, report_date)
        );

        -- Earnings calendar
        CREATE TABLE IF NOT EXISTS earnings_calendar (
            ticker TEXT, earnings_date TEXT, estimate_eps REAL,
            actual_eps REAL, surprise_pct REAL,
            PRIMARY KEY (ticker, earnings_date)
        );

        -- Historical earnings SURPRISES. Deliberately NOT stored in earnings_calendar: that table
        -- is the forward calendar and its refresh DELETEs a ticker's rows on every successful
        -- fetch (so a reported quarter can't masquerade as coverage — the AVGO bug). Anything
        -- historical written there is destroyed on the next run, which is why estimate_eps /
        -- actual_eps / surprise_pct sat empty in 0 of 1327 rows since the schema was written.
        -- This table ACCUMULATES and is never wiped: it is the record a drift study needs.
        CREATE TABLE IF NOT EXISTS earnings_surprise (
            ticker TEXT, earnings_date TEXT,
            estimate_eps REAL, actual_eps REAL, surprise_pct REAL,
            updated_at TEXT,
            PRIMARY KEY (ticker, earnings_date)
        );

        -- Factor scores
        CREATE TABLE IF NOT EXISTS factor_scores (
            ticker TEXT, date TEXT,
            f_momentum REAL, f_value REAL, f_quality REAL, f_growth REAL,
            f_revisions REAL, f_short REAL, f_insider REAL, f_institutional REAL,
            f_sentiment REAL,
            composite REAL, raw_composite REAL, sector_rank REAL, long_short_flag TEXT,
            piotroski INTEGER, altman_z REAL, sector TEXT,
            -- share of the 1.00 weight vector backed by real data, and the flag for
            -- "too little of it to act on" (2026-09-08 coverage fix)
            graded_weight REAL, low_coverage INTEGER,
            PRIMARY KEY (ticker, date)
        );

        -- Portfolio state
        CREATE TABLE IF NOT EXISTS portfolio_positions (
            ticker TEXT PRIMARY KEY,
            side TEXT, shares REAL, entry_price REAL, entry_date TEXT,
            current_price REAL, unrealized_pnl REAL, unrealized_pnl_pct REAL,
            sector TEXT, composite_at_entry REAL, weight_pct REAL,
            is_put INTEGER DEFAULT 0, put_expiry TEXT, put_strike REAL,
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- Portfolio history
        CREATE TABLE IF NOT EXISTS portfolio_history (
            date TEXT PRIMARY KEY,
            total_equity REAL, daily_return REAL,
            beta_return REAL, sector_return REAL,
            factor_return REAL, alpha_return REAL
        );

        -- AI analysis cache
        CREATE TABLE IF NOT EXISTS analysis_results (
            analyzer TEXT, ticker TEXT, artifact_id TEXT,
            result TEXT, cost_usd REAL,
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (analyzer, ticker, artifact_id)
        );

        -- Risk state
        CREATE TABLE IF NOT EXISTS risk_state (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT DEFAULT (datetime('now'))
        );

        -- Run log
        CREATE TABLE IF NOT EXISTS run_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_type TEXT, started_at TEXT, finished_at TEXT,
            tickers_updated INTEGER, status TEXT, notes TEXT
        );
        """)
    # Migrate: add raw_composite column if missing (safe, idempotent)
    with get_conn() as conn:
        try:
            conn.execute("ALTER TABLE factor_scores ADD COLUMN raw_composite REAL")
        except Exception:
            pass  # Column already exists
        # Migrate: add f_sentiment column if missing (safe, idempotent)
        try:
            conn.execute("ALTER TABLE factor_scores ADD COLUMN f_sentiment REAL")
        except Exception:
            pass
        # One try block PER column: sharing one means that if graded_weight already exists,
        # its ALTER raises and low_coverage is never added -- and the 20-column INSERT in
        # factors/composite.py would then fail on every score. (2026-09-08)
        try:
            conn.execute("ALTER TABLE factor_scores ADD COLUMN graded_weight REAL")
        except Exception:
            pass  # Column already exists
        try:
            conn.execute("ALTER TABLE factor_scores ADD COLUMN low_coverage INTEGER")
        except Exception:
            pass  # Column already exists
    print("Database initialized")


if __name__ == "__main__":
    init_db()


def get_latest_score_date() -> str | None:
    """
    Single source of truth for the latest VALID scoring date.
    Requires >= 50 distinct tickers to exclude dates poisoned by
    portfolio-only re-scores. All modules MUST use this instead of
    SELECT MAX(date) FROM factor_scores.
    """
    try:
        with get_conn() as conn:
            row = conn.execute(
                """SELECT date FROM factor_scores
                   GROUP BY date
                   HAVING COUNT(DISTINCT ticker) >= 50
                   ORDER BY date DESC
                   LIMIT 1"""
            ).fetchone()
        return row["date"] if row else None
    except Exception:
        return None


def get_latest_market_date() -> str | None:
    """
    Single source of truth for the latest REAL market date in daily_prices.
    Same >=50-ticker rule as get_latest_score_date: a mid-market refresh can write an
    intraday row for a stray index (e.g. ^VIX) dated TODAY while the other ~1,500 names
    sit at yesterday's close — a naive MAX(date) then flags the ENTIRE book "stale",
    blanking the since-call scorecard and silently disabling the level monitor.
    Staleness checks MUST compare against this, never SELECT MAX(date) FROM daily_prices.
    """
    try:
        with get_conn() as conn:
            row = conn.execute(
                """SELECT date FROM daily_prices
                   GROUP BY date
                   HAVING COUNT(DISTINCT ticker) >= 50
                   ORDER BY date DESC
                   LIMIT 1"""
            ).fetchone()
        return row["date"] if row else None
    except Exception:
        return None
