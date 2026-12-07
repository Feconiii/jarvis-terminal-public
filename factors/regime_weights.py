import time as _time
"""factors/regime_weights.py — VIX-conditional factor weights."""
import logging
from data.providers import get_vix
from config import SCORING_CFG
import copy

log = logging.getLogger(__name__)

BASE_WEIGHTS = SCORING_CFG["weights"]
REGIME_CFG   = SCORING_CFG["regime_weights"]

def _apply(base: dict, override: dict) -> dict:
    """Set the named factors to EXACTLY their configured values, and take the difference
    proportionally out of the ones the config did NOT name.

    The old version assigned the overrides and then divided the whole vector by its new sum.
    Two things went wrong with that. (1) The named factors never reached their configured
    values -- `momentum: 0.36` actually shipped as 0.336. (2) Every UNTOUCHED factor was
    silently rescaled too: in low_vol, growth/revisions/quality/short/insider/institutional/
    sentiment all fell 6.5% without appearing anywhere in config.yaml. A regime block that
    names two factors should move two factors. (2026-09-08)
    """
    w = copy.deepcopy(base)
    named = {k: v for k, v in override.items() if k in w}
    if not named:
        return w
    want = sum(named.values())
    rest = {k: v for k, v in w.items() if k not in named}
    have = sum(rest.values())
    room = 1.0 - want
    if have <= 0 or room <= 0:            # a regime block that leaves no room is a config bug
        log.warning("regime weights %s leave no room for the other factors; staying at base",
                    sorted(named))
        return w
    for k in named:
        w[k] = named[k]
    for k in rest:
        w[k] = rest[k] / have * room
    return w


def _get_weights_uncached() -> tuple[dict, str]:
    """Return (weights_dict, regime_label). VIX unavailable -> stay at BASE (Normal) weights;
    never fake a VIX reading just to pick a vol regime.

    NOTE (2026-09-08): this whole mechanism is FACTOR TIMING, which this project measured at
    +0.03%/mo over static weights and refused (RESEARCH_STOCKPICKING sections 1.5, 5), and
    which AQR's own work calls harder than timing the market. It is live anyway, and it is not
    a small tilt: momentum -- the only factor here with measured evidence -- runs 0.336 when
    VIX < 15 and 0.148 when VIX > 25, so it MORE THAN HALVES exactly when the tape is stressed.
    TURNED OFF on the owner's call, 2026-09-08: `scoring.regime_weights_enabled: false`, so the
    engine now scores on the researched static vector. The mechanism is kept rather than
    deleted so the refusal stays visible and re-testable; set the flag true to re-enable.
    """
    if not SCORING_CFG.get("regime_weights_enabled", True):
        return dict(BASE_WEIGHTS), "Static (factor timing off)"

    try:
        vix = get_vix()
    except Exception:
        vix = None

    if vix is None:
        return dict(BASE_WEIGHTS), "Normal (VIX n/a)"
    if vix < 15:
        return _apply(BASE_WEIGHTS, REGIME_CFG["low_vol"]), f"Low Vol (VIX {vix:.1f})"
    if vix > 25:
        return _apply(BASE_WEIGHTS, REGIME_CFG["high_vol"]), f"High Vol (VIX {vix:.1f})"
    return dict(BASE_WEIGHTS), f"Normal (VIX {vix:.1f})"


_weights_cache = {"val": None, "ts": 0.0}

def get_weights() -> tuple[dict, str]:
    """Cached regime weights — refreshes every 5 minutes."""
    if _weights_cache["val"] is None or _time.time() - _weights_cache["ts"] > 300:
        try:
            _weights_cache["val"] = _get_weights_uncached()
            _weights_cache["ts"]  = _time.time()
        except Exception:
            # NEVER an empty dict. composite.py falls back to `weights.get(k, 1/8)`, so {}
            # silently equal-weights all nine factors -- momentum 0.30 -> 0.125, insider
            # 0.01 -> 0.125 -- and swaps 10 of the top 20 with nothing written anywhere.
            # Measured 2026-09-08 (research_regime_weights.py, W4). Fall back to the
            # researched static vector and say so, loudly. (2026-09-08)
            log.error("regime weight lookup failed; falling back to STATIC base weights",
                      exc_info=True)
            _weights_cache["val"] = (dict(BASE_WEIGHTS), "Normal (weights fallback)")
    return _weights_cache["val"]
