"""Source-agnostic market-data fetchers. Every function returns (bars, detail) where bars is a
list of dicts {ticker, ts_utc, open, high, low, close, volume, source} — the collector doesn't
know or care which provider produced them. Failures RAISE; the collector decides fallback.
House rule: a source that can't provide a field returns None for it — never a plausible fake."""
from __future__ import annotations

import json
import os
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) JarvisSentinel/1.0"}


def _iso(ts) -> str:
    return ts.isoformat(timespec="seconds")


def yahoo_bars(universe: list[str]) -> tuple[list[dict], str]:
    """One batched request → 15-min OHLCV bars for the whole universe. Primary source."""
    import yfinance as yf

    df = yf.download(universe, period="1d", interval="15m", progress=False,
                     threads=False, group_by="ticker")
    if df is None or df.empty:
        raise RuntimeError("yahoo returned empty frame")
    bars, got = [], 0
    have = set(df.columns.get_level_values(0))
    for tk in universe:
        if tk not in have:
            continue
        sub = df[tk].dropna(subset=["Close"])
        if sub.empty:
            continue
        got += 1
        for ts, row in sub.iterrows():
            ts = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
            bars.append({
                "ticker": tk, "ts_utc": _iso(ts),
                "open": float(row["Open"]), "high": float(row["High"]),
                "low": float(row["Low"]), "close": float(row["Close"]),
                "volume": int(row["Volume"]) if row["Volume"] == row["Volume"] else None,
                "source": "yahoo",
            })
    if got == 0:
        raise RuntimeError("yahoo frame had zero tickers with data")
    return bars, f"{got}/{len(universe)} tickers"


def yahoo_daily(universe: list[str]) -> tuple[list[dict], str]:
    """Daily-bar history refresh (70d) — the signal engine's context window (MAs, distribution
    days, up/down volume all need daily history). Run once per day, not per cycle."""
    import yfinance as yf

    df = yf.download(universe, period="70d", interval="1d", progress=False,
                     threads=False, group_by="ticker")
    if df is None or df.empty:
        raise RuntimeError("yahoo daily returned empty frame")
    bars, got = [], 0
    have = set(df.columns.get_level_values(0))
    for tk in universe:
        if tk not in have:
            continue
        sub = df[tk].dropna(subset=["Close"])
        if sub.empty:
            continue
        got += 1
        for ts, row in sub.iterrows():
            bars.append({
                "ticker": tk, "ts_utc": str(ts.date()),      # daily bars keyed by date
                "open": float(row["Open"]), "high": float(row["High"]),
                "low": float(row["Low"]), "close": float(row["Close"]),
                "volume": int(row["Volume"]) if row["Volume"] == row["Volume"] else None,
                "source": "yahoo_daily",
            })
    if got == 0:
        raise RuntimeError("yahoo daily frame had zero tickers")
    return bars, f"{got}/{len(universe)} tickers, 70d daily"


def finnhub_quotes(universe: list[str]) -> tuple[list[dict], str]:
    """Fallback: quote sweep (60/min free tier). No OHLCV bars → each quote becomes a single
    'bar' with only close (+ day high/low as high/low); volume None. Signals needing real bars
    read source and degrade honestly."""
    from datetime import datetime, timezone

    key = os.environ.get("FINNHUB_KEY")
    if not key:
        raise RuntimeError("FINNHUB_KEY not set")
    bars, got = [], 0
    now = _iso(datetime.now(timezone.utc))
    for tk in universe:
        if tk.startswith("^"):        # finnhub doesn't serve index symbols on free tier
            continue
        url = f"https://finnhub.io/api/v1/quote?symbol={tk}&token={key}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
                d = json.load(r)
            if d.get("c"):
                got += 1
                bars.append({"ticker": tk, "ts_utc": now, "open": d.get("o"),
                             "high": d.get("h"), "low": d.get("l"), "close": float(d["c"]),
                             "volume": None, "source": "finnhub_quote"})
        except Exception:
            continue                   # per-ticker misses tolerated; total failure caught below
    if got == 0:
        raise RuntimeError("finnhub returned zero quotes")
    return bars, f"{got}/{len(universe)} quotes"


def alpaca_bars(universe: list[str]) -> tuple[list[dict], str]:
    """Second fallback / potential upgrade: official IEX feed, real 15-min bars, 200 req/min.
    Needs free-account keys (APCA_KEY / APCA_SECRET)."""
    key, sec = os.environ.get("APCA_KEY"), os.environ.get("APCA_SECRET")
    if not (key and sec):
        raise RuntimeError("APCA_KEY/APCA_SECRET not set")
    syms = ",".join(t for t in universe if not t.startswith("^"))
    url = f"https://data.alpaca.markets/v2/stocks/bars?symbols={syms}&timeframe=15Min&limit=1000&feed=iex"
    req = urllib.request.Request(url, headers={**UA, "APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
    bars = []
    for tk, rows in (d.get("bars") or {}).items():
        for b in rows:
            bars.append({"ticker": tk, "ts_utc": b["t"][:19] + "+00:00", "open": b["o"],
                         "high": b["h"], "low": b["l"], "close": b["c"],
                         "volume": b.get("v"), "source": "alpaca_iex"})
    if not bars:
        raise RuntimeError("alpaca returned zero bars")
    return bars, f"{len(d.get('bars') or {})}/{len(universe)} tickers"


def cboe_vix() -> tuple[list[dict], str]:
    """Keyless VIX backup (Yahoo's ^VIX already comes with the batch when Yahoo is primary)."""
    from datetime import datetime, timezone

    url = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/_VIX.json"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        d = json.load(r)
    px = d.get("data", {}).get("current_price")
    if px is None:
        raise RuntimeError("cboe payload missing current_price")
    now = _iso(datetime.now(timezone.utc))
    return ([{"ticker": "^VIX", "ts_utc": now, "open": None, "high": None, "low": None,
              "close": float(px), "volume": None, "source": "cboe"}], f"VIX {px}")


# CBOE's own daily history CSVs — keyless, free, and the AUTHORITATIVE source for its indices.
# Added 2026-07-26 because Yahoo stopped serving ^VIX3M and ^MOVE after 2026-07-17 while ^VIX kept
# printing, which silently killed vix_term_structure (the VIX/VIX3M panic-curve signal). Yahoo
# remains primary for equities/ETFs; these index symbols now come from the horse's mouth.
CBOE_HISTORY = {
    "^VIX": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "^VIX3M": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
}


def cboe_index_daily(tickers: list[str] | None = None, days: int = 400) -> tuple[list[dict], str]:
    """Daily OHLC history for CBOE index symbols from CBOE's public CSVs. No volume is published
    for these indices, so volume is None — never a fabricated 0 (house rule)."""
    import csv
    import io
    from datetime import datetime, timedelta, timezone

    want = [t for t in (tickers or CBOE_HISTORY) if t in CBOE_HISTORY]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    bars, detail = [], []
    for tk in want:
        req = urllib.request.Request(CBOE_HISTORY[tk], headers=UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
        n = 0
        for row in csv.DictReader(io.StringIO(raw)):
            try:                                    # CSV dates are M/D/YYYY
                mm, dd, yy = row["DATE"].split("/")
                iso = f"{yy}-{int(mm):02d}-{int(dd):02d}"
            except (KeyError, ValueError):
                continue
            if iso < cutoff:
                continue
            try:
                c = float(row["CLOSE"])
            except (KeyError, TypeError, ValueError):
                continue
            if c <= 0:                              # CBOE pads pre-history rows with 0
                continue

            def _f(key):
                try:
                    v = float(row[key])
                    return v if v > 0 else None
                except (KeyError, TypeError, ValueError):
                    return None

            bars.append({"ticker": tk, "ts_utc": iso, "open": _f("OPEN"), "high": _f("HIGH"),
                         "low": _f("LOW"), "close": c, "volume": None, "source": "cboe_daily"})
            n += 1
        detail.append(f"{tk} {n}")
    if not bars:
        raise RuntimeError("cboe history returned no usable rows")
    return bars, ", ".join(detail)


SOURCES = {"yahoo": yahoo_bars, "finnhub": finnhub_quotes, "alpaca": alpaca_bars}
