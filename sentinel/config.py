"""Sentinel configuration — defaults inline, overridable via sentinel.toml next to this file
(or at $SENTINEL_CONFIG). Thresholds/universe live in config, not code, so tuning never
needs a redeploy (ARCHITECTURE.md rule)."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

_PKG = Path(__file__).resolve().parent

DEFAULTS: dict = {
    "runtime_dir": os.environ.get("SENTINEL_RUNTIME", str(_PKG.parent / "runtime")),
    "cycle_minutes": 10,
    "universe": {
        # BOOK = your own holdings (example list; a fresh pushed book from sync.fresh_book is priced
        # on top of this, so this list is only the floor if the payload is stale or missing).
        "book": ["AAPL", "MSFT", "NVDA"],
        "tape": ["SPY", "QQQ", "IWM", "RSP", "TLT", "HYG", "LQD", "^VIX", "^VIX3M"],
        # all 11 SPDR sectors — the multi-sector strength engine (2026-07-25). Without these
        # collected, tech_weakness / sector heatmap are None live and the 7/24 fix does nothing.
        "sectors": ["XLK", "XLF", "XLE", "XLI", "XLY", "XLB", "XLC", "XLRE", "XLU", "XLP", "XLV"],
        "semis": ["SOXX", "SMH", "NVDA", "AMD", "AVGO", "TSM", "MU", "AMAT",
                  "ASML", "LRCX", "KLAC", "MRVL", "INTC", "TXN", "ON", "MPWR"],
        "themes": ["VRT", "ETN", "PWR", "ANET", "DELL", "CIEN", "MSFT", "META"],
        # cross-asset / carry channels (2026-07-26). Sentinel had NO FX, dollar, Japan, EM or
        # 24/7 read, so a yen-carry unwind — a deleveraging event that hits leveraged crowded
        # high-beta books FIRST — could only reach it after US equity prices moved, i.e. late.
        # JPY=X is USD/JPY: it FALLING means the yen strengthening (see crossasset.py sign note).
        # BTC-USD earns its place by trading weekends, when every other feed here is dark.
        "crossasset": ["JPY=X", "FXY", "^N225", "EWJ", "UUP", "GLD", "EEM", "KRE", "BTC-USD"],
    },
    "sources": {
        "primary": "yahoo",           # yahoo | alpaca | finnhub  (probe/stress evidence decides)
        "fallback": "finnhub",
        "fail_alert_after": 3,        # consecutive primary failures before health alarm
    },
    "prune": {"bars_days": 90, "health_days": 30},
    # alerts stay OFF until shadow mode is graded — flip enabled=true + set ntfy_topic
    # (same topic as cache/alerts.json locally) to go live
    "alerts": {"enabled": False, "ntfy_topic": "", "daily_cap": 4},
}


def load() -> dict:
    cfg = {k: v for k, v in DEFAULTS.items()}
    toml_path = Path(os.environ.get("SENTINEL_CONFIG", _PKG / "sentinel.toml"))
    if toml_path.exists():
        with open(toml_path, "rb") as f:
            user = tomllib.load(f)
        for k, v in user.items():   # shallow merge — sections replace wholesale, keeps semantics obvious
            cfg[k] = v
    return cfg


def universe_list(cfg: dict, extra_book: list[str] | None = None) -> list[str]:
    """Every ticker Sentinel prices. extra_book = the latest FRESH pushed book
    (sync.fresh_book); it adds to the config list, never replaces it."""
    seen, out = set(), []
    groups = [cfg["universe"].get("book", []), extra_book or []]
    groups += [cfg["universe"].get(g, []) for g in ("tape", "semis", "themes", "sectors", "crossasset")]
    for group in groups:
        for t in group:
            if t not in seen:
                seen.add(t)
                out.append(t)
    return out


def live_universe(conn, cfg: dict) -> list[str]:
    """universe_list plus the latest fresh pushed book: what the collector and the daily refresh
    price, so a new buy is priced from its first re-sync without editing this file."""
    from . import sync
    return universe_list(cfg, sync.fresh_book(conn))
