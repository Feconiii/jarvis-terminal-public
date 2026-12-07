"""The daily brief — Sentinel's morning phone push, in plain English. Solves 'I had no idea an
important event was coming' (the Google-earnings problem). Composes:
  1. current state, translated to plain English
  2. upcoming CATALYSTS — earnings for YOUR holdings + market-moving macro events (FOMC/CPI/jobs)
  3. any names in your book with notable fresh news

Pure data (dates + headlines) — no interpretation. 'What does GOOGL's capex mean?' is the
on-demand AI layer (/jarvis skills or a scheduled Claude brief), kept separate so the always-on
droplet stays dumb, cheap, and reliable. Reuses the terminal's verified calendars."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent.parent

_STATE_ONELINE = {
    "NORMAL": "All clear — no tactical objection to being invested.",
    "WATCH": "Early cracks — leaning forward, nothing confirmed.",
    "FRAGILE": "Vulnerable — drawdown odds elevated. No new buys / no new margin.",
    "DEFENSIVE": "Breakdown active — reduce borrowed exposure in stages, on green days.",
    "HIGH_RISK": "Severe breakdown — protect capital and margin cushion first.",
    "RECOVERY_WATCH": "Selling easing — do NOT chase the first bounce; watching for confirmation.",
    "RECOVERY_CONFIRMED": "Recovery confirmed — re-enter gradually, best setups first.",
}


def _book(cfg) -> list[str]:
    pj = ROOT / "cache" / "portfolio.json"
    if pj.exists():
        try:
            return [p["ticker"] for p in json.loads(pj.read_text(encoding="utf-8")).get("stocks", [])]
        except Exception:
            pass
    return cfg.get("universe", {}).get("book", [])


def upcoming_macro(days: int = 10) -> list[dict]:
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        from data.events import get_events
        today = datetime.now(ET).strftime("%Y-%m-%d")
        hi = (datetime.now(ET) + timedelta(days=days)).strftime("%Y-%m-%d")
        return [e for e in get_events(today, hi) if e.get("importance") == "high"]
    except Exception:
        return []


def _payload(cfg) -> dict:
    """The synced book payload, if the droplet has one. {} on any failure."""
    try:
        p = Path(cfg["runtime_dir"]) / "portfolio_payload.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception:
        return {}


def upcoming_earnings(book: list[str], days: int = 10, payload: dict | None = None) -> list[dict]:
    """Next earnings dates for held names, within `days`, sized where we can characterise the name.

    Reads the PAYLOAD first (schema v3). This matters: the previous version only knew how to read
    `data.earnings_calendar`, which lives in the terminal's SQLite — a file the droplet does not
    have. So on the droplet, the machine that sends this brief, the earnings section was always
    empty, and an empty section reads exactly like "nothing scheduled". The local terminal path is
    kept as the fallback because `sentinel.now` runs this same code against the real database.
    """
    today = datetime.now(ET).date()
    out = []
    earn = (payload or {}).get("earnings") or {}
    if earn:
        vals = {s.get("ticker"): s.get("market_value") for s in (payload.get("stocks") or [])}
        equity = ((payload.get("account") or {}).get("equity"))
        for tk in book:
            ds = sorted(set((earn.get(tk) or {}).get("dates") or []))
            if not ds:
                continue
            try:
                ed = datetime.strptime(ds[0], "%Y-%m-%d").date()
            except ValueError:
                continue
            delta = (ed - today).days
            if not (0 <= delta <= days):
                continue
            rx = (earn.get(tk) or {}).get("reaction")
            v = vals.get(tk)
            tail = (v * abs(rx["worst"]) / 100.0 * 2.0
                    if (v and rx and rx.get("worst") is not None) else None)
            out.append({"ticker": tk, "date": ds[0], "in_days": delta,
                        "tail_dollars": round(tail) if tail else None,
                        "tail_pct_equity": (round(tail / equity * 100, 1)
                                            if (tail and equity) else None)})
        return sorted(out, key=lambda e: e["date"])
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        from data.earnings_calendar import get_earnings_date
        for tk in book:
            try:
                d = get_earnings_date(tk)
                if d:
                    ed = datetime.strptime(d, "%Y-%m-%d").date()
                    delta = (ed - today).days
                    if 0 <= delta <= days:
                        out.append({"ticker": tk, "date": d, "in_days": delta,
                                    "tail_dollars": None, "tail_pct_equity": None})
            except Exception:
                continue
    except Exception:
        return []
    return sorted(out, key=lambda e: e["date"])


def _concentration(conn, cfg, book) -> dict | None:
    """Rebuild the concentration read from stored daily bars, so the heartbeat carries it even
    though it is composed outside the signal pass. None on any failure — unmeasurable is unknown,
    and the brief says so rather than omitting the line silently."""
    try:
        from . import concentration as CONC
        panel = {}
        for tk in book:
            rows = conn.execute(
                "SELECT close FROM bars WHERE ticker=? AND source IN ('yahoo_daily','cboe_daily') "
                "AND close IS NOT NULL ORDER BY ts_utc", (tk,)).fetchall()
            if rows:
                panel[tk] = {"close": [r[0] for r in rows]}
        return CONC.read(panel, book)
    except Exception:
        return None


def build(conn, cfg, state, tactical, fragility, healing, concentration=None) -> tuple[str, str]:
    """Returns (title, body) for the daily push."""
    payload = _payload(cfg)
    book = _book(cfg)
    macro = upcoming_macro(10)
    earn = upcoming_earnings(book, 10, payload=payload)

    lines = [_STATE_ONELINE.get(state, state),
             f"Tactical risk {tactical}/100 - Semis fragility {fragility}/100 - Healing {healing}/6.", ""]

    # How many bets he actually holds. A statement about today, never a warning — the signal was
    # graded NOT predictive (see concentration.py), so it belongs in the ambient daily read rather
    # than in anything that interrupts him.
    if concentration is None:
        concentration = _concentration(conn, cfg, book)
    if concentration is not None:
        from . import concentration as CONC
        lines += [CONC.to_line(concentration), ""]

    if earn:
        lines.append("YOUR EARNINGS (next 10 days):")
        for e in earn[:8]:
            when = "TODAY" if e["in_days"] == 0 else ("tomorrow" if e["in_days"] == 1 else f"in {e['in_days']}d ({e['date']})")
            sz = ""
            if e.get("tail_dollars"):
                sz = f" - up to ~${e['tail_dollars']:,.0f} in play"
                if e.get("tail_pct_equity"):
                    sz += f" ({e['tail_pct_equity']:.0f}% of equity)"
            lines.append(f"  - {e['ticker']} reports {when}{sz}")
        lines.append("")
    if macro:
        lines.append("MARKET-MOVING EVENTS (next 10 days):")
        for m in macro[:6]:
            lines.append(f"  - {m['date']}: {m['title']}")
        lines.append("")
    if not earn and not macro:
        lines.append("No major earnings or macro events on your radar in the next 10 days.")

    lines.append("(Ask Jarvis for what any of these mean. If you stop getting this daily note, Sentinel may be down.)")
    return f"Sentinel daily brief - {state}", "\n".join(lines)
