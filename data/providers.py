"""
data/providers.py — Data source router. $0/keyless by design: prices/quotes from yfinance,
macro from keyless FRED CSV. (Paid-provider fallbacks were removed — no paid APIs, no keys.)
"""
import logging

log = logging.getLogger(__name__)

def get_price_provider() -> str:
    return "yfinance"

def get_transcript_provider() -> str:
    return None

def get_macro_provider() -> str:
    return "fred"   # keyless FRED CSV (regime_engine._fred_series / data.macro_data)

@__import__("functools").lru_cache(maxsize=1)
def _get_vix_uncached():
    """Current VIX level, or None if genuinely unavailable — never a fake 20.0. A faked
    'normal' VIX would silently mask a real vol spike (or a real calm), which is worse than
    honestly reporting 'unknown' (the no-fake-defaults rule)."""
    try:
        from data.market_data import get_latest_price
        vix = get_latest_price("^VIX")
        if vix and vix > 0:
            return vix
    except Exception:
        pass
    try:
        from data.yf_client import fetch_info as _yf_info
        info = _yf_info("^VIX")
        v = info.get("regularMarketPrice") or info.get("currentPrice")
        return float(v) if v else None
    except Exception:
        return None

PROVIDER_STATUS = {
    "prices":      get_price_provider(),
    "transcripts": get_transcript_provider(),
    "macro":       get_macro_provider(),
}


import time as _time
_vix_cache = {"val": None, "ts": 0.0}

def get_vix():
    """Cached VIX (refreshes at most every 5 minutes) — returns None, not a fake number,
    if VIX genuinely can't be read this cycle. Callers must handle None explicitly."""
    if _time.time() - _vix_cache["ts"] > 300:
        try:
            v = _get_vix_uncached()
            if v is not None:
                _vix_cache["val"] = v
                _vix_cache["ts"] = _time.time()
        except Exception:
            pass
    return _vix_cache["val"]
