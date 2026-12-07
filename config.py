"""config.py — Load config.yaml + .env, expose all settings."""
import os, yaml
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")

with open(ROOT / "config.yaml") as f:
    _cfg = yaml.safe_load(f)

# ── No API keys ──────────────────────────────────────────────────────────────
# By design Jarvis is $0/keyless: all data is free/keyless (Yahoo, SEC EDGAR, OpenFIGI,
# FINRA, FRED) and there is NO brokerage automation, so no paid-API or login keys are read.

# ── Config sections ───────────────────────────────────────────────────────────
UNIVERSE_CFG    = _cfg["universe"]
SCORING_CFG     = _cfg["scoring"]
PORTFOLIO_CFG   = _cfg["portfolio"]
RISK_CFG        = _cfg["risk"]
ANALYSIS_CFG    = _cfg["analysis"]
DASHBOARD_CFG   = _cfg["dashboard"]

# ── Shortcuts ─────────────────────────────────────────────────────────────────
FACTOR_WEIGHTS      = SCORING_CFG["weights"]
CORRELATION_THRESHOLD = RISK_CFG["correlation_threshold"]
CIRCUIT_BREAKERS    = RISK_CFG["circuit_breakers"]
TOP_CANDIDATES      = SCORING_CFG.get("top_candidates", 10)

# ── Theme — normalise key names ───────────────────────────────────────────────
_t = DASHBOARD_CFG["theme"]
THEME = {
    # canonical names used throughout dashboard
    "bg_primary":    _t.get("bg",        "#0b0e17"),
    "bg_secondary":  _t.get("card",      "#131827"),
    "accent":        _t.get("accent",    "#6366f1"),
    "long_color":    _t.get("long_col",  "#10b981"),
    "short_color":   _t.get("short_col", "#f43f5e"),
    "text_primary":  _t.get("text",      "#e2e8f0"),
    "text_secondary":_t.get("muted",     "#64748b"),
    # raw keys too, for anything that uses them directly
    **_t,
}

# ── Directories ───────────────────────────────────────────────────────────────
CACHE_DIR  = ROOT / "cache"
OUTPUT_DIR = ROOT / "output"
CACHE_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)
(OUTPUT_DIR / "logs").mkdir(exist_ok=True)
(OUTPUT_DIR / "reports").mkdir(exist_ok=True)
