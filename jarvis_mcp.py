"""
jarvis_mcp.py — the "Connector" (an MCP server) that exposes the Jarvis terminal's
data to Claude (Desktop / Code), so Claude can read your book, scores, and themes
and act as your advisor — on your subscription, with no API cost.

READ-ONLY: it serves data your engine already computed. It never places trades.

Register it in Claude Desktop's config (claude_desktop_config.json) — see COCKPIT-PLAN.md.
Run standalone for a smoke test:  python jarvis_mcp.py
"""
import sys
import json
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))  # so imports resolve no matter where Desktop launches us

from database import get_conn, get_latest_score_date
from data.portfolio_loader import get_portfolio_for_jarvis

try:
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("jarvis-terminal")
except Exception:                       # no `mcp` package (a cloud sandbox, a bare venv) — the plain
    class _NoMCP:                       # data functions below must still import. Only `mcp.run()`
        def tool(self, *a, **k):        # needs the real server.
            return lambda f: f

        def run(self):
            raise SystemExit("the `mcp` package is not installed — `pip install mcp` to serve tools")
    mcp = _NoMCP()

_FACTORS = ("f_momentum, f_value, f_quality, f_growth, "
            "f_revisions, f_short, f_insider, f_institutional")


# ── plain data functions (so they're easy to test) ───────────────────────────

def _status() -> dict:
    d = get_latest_score_date()
    out = {"latest_scored_date": d, "scored_count": 0}
    try:
        if d:
            with get_conn() as c:
                out["scored_count"] = c.execute(
                    "SELECT COUNT(*) n FROM factor_scores WHERE date=?", (d,)
                ).fetchone()["n"]
    except Exception as e:
        out["error"] = str(e)
    return out


def _portfolio() -> dict:
    p = get_portfolio_for_jarvis()
    if not p:
        return {"holdings": [], "options": [], "note": "No portfolio loaded yet."}
    d = get_latest_score_date()
    score_map = {}
    tks = [h.get("ticker") for h in p.get("holdings", []) if h.get("ticker")]
    if d and tks:
        try:
            ph = ",".join("?" * len(tks))
            with get_conn() as c:
                for r in c.execute(
                    f"SELECT ticker, composite, long_short_flag, sector, {_FACTORS} "
                    f"FROM factor_scores WHERE date=? AND ticker IN ({ph})",
                    [d] + tks,
                ).fetchall():
                    score_map[r["ticker"]] = dict(r)
        except Exception:
            pass
    for h in p.get("holdings", []):
        sc = score_map.get(h.get("ticker"), {})
        h["composite_score"] = sc.get("composite")
        h["signal"] = sc.get("long_short_flag")
        h["sector"] = sc.get("sector")
    p["scored_date"] = d
    return p


def _ranked(order: str, n: int) -> list:
    """Top/bottom graded names, with AVOID-tagged traps and non-stocks SUPPRESSED.

    The suppression used to live only in the dashboard's idea surfaces, so this raw screen — which
    is what `/jarvis-longs` step 1 reads — still returned them. On 2026-08-01 it was handing back
    **ROKU and RAMP**, both AVOID'd for live takeovers (Fox at $160; Publicis). That is the same
    leak that put ROKU into the model book at 10% with an arithmetically impossible target. A
    suppression that only some surfaces honour is not a suppression.

    ETFs are dropped too: a fund's composite is built on neutral-50 placeholders (DRAM 57.7, POW
    46.2) because it has no fundamentals to measure, so ranking it beside companies is meaningless.
    """
    d = get_latest_score_date()
    if not d:
        return []
    n = max(1, min(int(n), 50))
    try:
        avoid = set()
        try:
            import verdicts as _V
            avoid = {t for t, v in _V.all_verdicts().items() if v.get("call") == "AVOID"}
        except Exception:
            pass
        # over-fetch, then filter, so suppressing a name doesn't silently shorten the list
        with get_conn() as c:
            rows = c.execute(
                f"""SELECT fs.ticker, u.name, fs.composite, fs.sector, fs.long_short_flag, {_FACTORS}
                    FROM factor_scores fs LEFT JOIN universe u ON fs.ticker = u.ticker
                    WHERE fs.date = ? ORDER BY fs.composite {order} LIMIT ?""",
                (d, n * 3),
            ).fetchall()
        out = []
        try:
            from data.security_type import get_type as _st
        except Exception:
            _st = None
        for r in rows:
            tk = r["ticker"]
            if tk in avoid:
                continue
            if _st and _st(tk) in ("ETF", "INDEX", "FX", "CRYPTO"):
                continue
            out.append(dict(r))
            if len(out) >= n:
                break
        return out
    except Exception as e:
        return [{"error": str(e)}]


def _ticker_score(ticker: str) -> dict:
    d = get_latest_score_date()
    ticker = (ticker or "").strip().upper()
    if not d or not ticker:
        return {"error": "no scores available or no ticker given"}
    try:
        with get_conn() as c:
            r = c.execute(
                f"""SELECT fs.ticker, u.name, fs.composite, fs.sector, fs.long_short_flag,
                           {_FACTORS}, fs.piotroski, fs.altman_z,
                           fu.pe_ratio, fu.beta, fu.target_price, fu.current_price,
                           fu.gross_margin, fu.revenue_growth_yoy, fu.short_pct_float
                    FROM factor_scores fs
                    LEFT JOIN universe u ON fs.ticker = u.ticker
                    LEFT JOIN fundamentals fu ON fs.ticker = fu.ticker
                    WHERE fs.date = ? AND fs.ticker = ?""",
                (d, ticker),
            ).fetchone()
        return dict(r) if r else {"error": f"{ticker} is not in the scored universe"}
    except Exception as e:
        return {"error": str(e)}


def _themes() -> dict:
    """The accumulating themes LIBRARY (themes_lib, what /jarvis-themes maintains). Until
    2026-09-03 this read the one-shot cache/themes.json from June — /jarvis was being shown a
    themes list three months older than the one on the dashboard."""
    try:
        import themes_lib
        lib = themes_lib.load()
        if lib and lib.get("themes"):
            return lib
        f = ROOT / "cache" / "themes.json"
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        return {"error": str(e)}
    return {"themes": [], "note": "No themes generated yet."}


# ── MCP tools (thin wrappers Claude can call) ─────────────────────────────────

@mcp.tool()
def get_status() -> dict:
    """Terminal health: the latest valid scoring date and how many names are scored."""
    return _status()


@mcp.tool()
def get_portfolio() -> dict:
    """The user's REAL current holdings (stocks + options), each stock annotated with
    its composite factor score (0-100), long/short signal, and sector."""
    return _portfolio()


@mcp.tool()
def get_top_longs(n: int = 15) -> list:
    """Highest-scored names in the universe (best long candidates). Sector-neutral 0-100."""
    return _ranked("DESC", n)


@mcp.tool()
def get_top_puts(n: int = 15) -> list:
    """Lowest-scored names (weakest / best put candidates). Sector-neutral 0-100."""
    return _ranked("ASC", n)


@mcp.tool()
def get_ticker_score(ticker: str) -> dict:
    """Full factor breakdown + key fundamentals (PE, beta, target, margins) for one ticker."""
    return _ticker_score(ticker)


@mcp.tool()
def get_themes() -> dict:
    """Current thematic ideas: each theme's name, phase, rationale, and matched tickers."""
    return _themes()


if __name__ == "__main__":
    mcp.run()
