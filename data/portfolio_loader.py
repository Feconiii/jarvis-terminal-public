"""
data/portfolio_loader.py — Shared portfolio data accessor.
Single source of truth for reading portfolio.json.
Used by pg_jarvis and any other module that needs portfolio data.
Keeps page modules from importing each other.
"""
import json
from pathlib import Path

_PORTFOLIO_FILE = Path(__file__).parent.parent / "cache" / "portfolio.json"


def get_portfolio_for_jarvis() -> dict:
    """Return portfolio data structured for Jarvis context."""
    try:
        if not _PORTFOLIO_FILE.exists():
            return {}
        data = json.loads(_PORTFOLIO_FILE.read_text(encoding="utf-8"))
        stocks  = data.get("stocks", data) if isinstance(data, dict) else data
        options = data.get("options", []) if isinstance(data, dict) else []
        if not stocks and not options:
            return {}
        total = sum(p.get("market_value", 0) for p in stocks)
        return {
            "summary": {
                "total_equity": total,
                "num_positions": len(stocks),
                "num_options": len(options),
            },
            "holdings": stocks,
            "options": options,
        }
    except Exception:
        return {}


def account_equity(gross_now=None):
    """NET equity (what is his: account.total_value) from the last sync, or None when unknown.

    With `gross_now` (the book re-marked to today's closes) it is re-marked too: the margin loan
    is fixed, so every dollar the stock book moved since the sync is his dollar
    (net_now = total_value + gross_now - equity_value). Used for the Risk tab's leverage-aware
    stress (2026-11-13 review, M5). Missing equity_value with gross_now -> None, not a guess."""
    try:
        if not _PORTFOLIO_FILE.exists():
            return None
        acct = (json.loads(_PORTFOLIO_FILE.read_text(encoding="utf-8")) or {}).get("account") or {}
        net, gross_sync = acct.get("total_value"), acct.get("equity_value")
        if net is None:
            return None
        net = float(net)
        if gross_now is not None:
            if gross_sync is None:
                return None
            net += float(gross_now) - float(gross_sync)
        return round(net, 2) if net > 0 else None
    except Exception:
        return None


def record_equity_snapshot(conn=None):
    """Persist ONE point on the real account-equity curve, from the synced book.

    Nothing in this pipeline had ever written portfolio_history. The table was seeded once
    on 2026-06-02 by cache/_seed_history.py and then abandoned, so build_dashboard's "All"
    account curve silently stopped at 2026-06-22 and stayed there for seven weeks while
    looking like a finished chart. Discovered 2026-08-09.

    Records NET equity (account.total_value) — what he actually owns. NOT gross long, which
    on margin is partly borrowed money and would flatter every drawdown.

    Idempotent: one row per synced_at date, so re-running a refresh never double-counts.
    Returns (date, equity) on write, None when there is nothing trustworthy to record.
    """
    try:
        if not _PORTFOLIO_FILE.exists():
            return None
        data = json.loads(_PORTFOLIO_FILE.read_text(encoding="utf-8"))
        acct = (data or {}).get("account") or {}
        equity = acct.get("total_value")
        stamp = (data or {}).get("synced_at")
        # No equity or no date -> record nothing. A fabricated point on an equity curve is
        # worse than a gap, because a gap is visible and a fabrication is not.
        if equity is None or not stamp:
            return None
        stamp = str(stamp)[:10]
        equity = float(equity)
        if equity <= 0:
            return None

        own = conn is None
        if own:
            from database import get_conn
            ctx = get_conn()
            conn = ctx.__enter__()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO portfolio_history (date, total_equity) VALUES (?, ?)",
                (stamp, round(equity, 2)),
            )
        finally:
            if own:
                ctx.__exit__(None, None, None)
        return (stamp, round(equity, 2))
    except Exception:
        return None


def get_held_tickers() -> list[str]:
    """Tickers you currently hold (stocks + option underlyings), from portfolio.json.
    Used to always score your real positions even if they sit outside the S&P 500."""
    try:
        if not _PORTFOLIO_FILE.exists():
            return []
        data = json.loads(_PORTFOLIO_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"stocks": data, "options": []}
        tickers = set()
        for p in data.get("stocks", []):
            t = (p.get("ticker") or "").strip().upper()
            if t:
                tickers.add(t)
        for o in data.get("options", []):
            t = (o.get("ticker") or "").strip().upper()
            if t:
                tickers.add(t)
        return sorted(tickers)
    except Exception:
        return []
