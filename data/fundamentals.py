"""
data/fundamentals.py — 24 derived fundamental ratios via yfinance.
Computes Piotroski F-Score and Altman Z-Score.
"""
from data.yf_client import fetch_info, fetch_financials as _yf_financials
import pandas as pd
import numpy as np
from database import get_conn
import logging, time

log = logging.getLogger(__name__)

def compute_piotroski(info: dict, fin: dict, cf: dict, bs: dict) -> int | None:
    """Approximate F-score from yfinance data. Only checks with REAL data award points —
    the old version gave free points ('sharesOutstanding > 0', 'roa > roa*0.9') that
    inflated every fallback name by ~2. Fewer than 5 checkable signals -> None (unknown),
    which the quality factor treats as neutral, never as a fabricated mid-score."""
    checks = []
    try:
        roa = info.get("returnOnAssets")
        cfo = _get_val(cf, "Operating Cash Flow") or _get_val(cf, "Total Cash From Operating Activities")
        ta  = _get_val(bs, "Total Assets")
        if roa is not None: checks.append(roa > 0)
        if cfo is not None: checks.append(cfo > 0)
        if cfo is not None and ta and roa is not None: checks.append(cfo / ta > roa)  # accruals check
        de = info.get("debtToEquity")
        if de is not None: checks.append(de < 50)
        cr = info.get("currentRatio")
        if cr is not None: checks.append(cr > 1.5)
        gm = info.get("grossMargins")
        if gm is not None: checks.append(gm > 0.3)
        rg = info.get("revenueGrowth")
        if rg is not None: checks.append(rg > 0)
    except Exception:
        return None
    if len(checks) < 5:
        return None
    return round(sum(checks) / len(checks) * 9)   # scale to the 0-9 Piotroski range

def compute_altman_z(info: dict, bs: dict, fin: dict) -> float | None:
    try:
        ta   = _get_val(bs, "Total Assets")
        if not ta or ta <= 0:
            return None            # no balance sheet -> unknown, not a fake 0.0 ("distressed")
        wc   = (info.get("currentRatio",1) - 1) * (_get_val(bs,"Total Current Liabilities") or 0)
        re   = _get_val(bs, "Retained Earnings") or 0
        ebit = _get_val(fin, "EBIT") or _get_val(fin,"Operating Income") or 0
        mc   = info.get("marketCap") or 0
        tl   = _get_val(bs, "Total Liabilities Net Minority Interest") or _get_val(bs,"Total Debt") or ta
        sales= _get_val(fin, "Total Revenue") or 0
        z = (1.2*(wc/ta) + 1.4*(re/ta) + 3.3*(ebit/ta) +
             0.6*(mc/tl if tl>0 else 0) + 1.0*(sales/ta))
        return round(float(z), 3)
    except Exception:
        return None

def _get_val(df_dict: dict, key: str) -> float | None:
    if not df_dict or key not in df_dict:
        return None
    vals = list(df_dict[key].values())
    for v in vals:
        if v is not None and not (isinstance(v, float) and np.isnan(v)):
            return float(v)
    return None

def fetch_fundamentals(ticker: str) -> dict:
    try:
        info    = fetch_info(ticker)
        # An empty .info is an UPSTREAM OUTAGE (rate-limit/block), not a company with no
        # data — and it raises no exception, so every .get() below would quietly yield
        # None and we'd store a row of NULLs. Bail before building the payload.
        if not info:
            log.warning(f"Fundamentals: empty info for {ticker} — upstream outage, not writing")
            return {"ticker": ticker, "error": "empty info (upstream outage)"}
        _fin    = _yf_financials(ticker)
        fin     = _fin["income"]
        bs      = _fin["balance"]
        cf      = _fin["cashflow"]
        q_fin   = _fin["q_income"]
        q_bs    = _fin["q_balance"]

        # HOUSE RULE: missing input -> None (NULL), never a plausible default. The factor
        # layer's None->neutral-50 branches are dead code if a 0/1 gets fabricated here.
        cfo       = _get_val(cf, "Operating Cash Flow") or _get_val(cf,"Total Cash From Operating Activities")
        ni        = _get_val(fin,"Net Income")
        ta        = _get_val(bs,"Total Assets")
        revenue   = _get_val(fin,"Total Revenue")
        ar        = _get_val(bs,"Net Receivables")
        rd        = _get_val(fin,"Research And Development") or 0
        buybacks  = abs(_get_val(cf,"Repurchase Of Capital Stock") or 0)
        divs      = abs(_get_val(cf,"Cash Dividends Paid") or 0)
        mc        = info.get("marketCap")
        capex     = _get_val(cf,"Capital Expenditure")
        fcf       = info.get("freeCashflow")
        if fcf is None and cfo is not None and capex is not None:
            fcf = cfo - abs(capex)

        piotroski = compute_piotroski(info, fin, cf, bs)
        altman_z  = compute_altman_z(info, bs, fin)

        data = {
            "ticker": ticker,
            "period": "latest",
            "roe":               info.get("returnOnEquity"),
            "roa":               info.get("returnOnAssets"),
            "gross_margin":      info.get("grossMargins"),
            "operating_margin":  info.get("operatingMargins"),
            "net_margin":        info.get("profitMargins"),
            "revenue_growth_yoy": info.get("revenueGrowth"),
            "revenue_growth_qoq": None,
            "earnings_growth_yoy": info.get("earningsGrowth"),
            "earnings_growth_qoq": None,
            "debt_to_equity":    info.get("debtToEquity"),
            "fcf_yield":         (fcf / mc) if (fcf is not None and mc) else None,
            "current_ratio":     info.get("currentRatio"),
            "ar_to_revenue":     (ar / revenue) if (ar is not None and revenue) else None,
            "cfo_to_ni":         (cfo / ni) if (cfo is not None and ni and ni > 0) else None,
            "accruals_ratio":    ((ni - cfo) / ta) if (ni is not None and cfo is not None and ta) else None,
            "retained_earnings": _get_val(bs,"Retained Earnings"),
            "working_capital":   ((_get_val(bs,"Total Current Assets") or 0) - (_get_val(bs,"Total Current Liabilities") or 0))
                                 if _get_val(bs,"Total Current Assets") is not None else None,
            "total_liabilities": _get_val(bs,"Total Liabilities Net Minority Interest"),
            "ebit":              _get_val(fin,"EBIT") or _get_val(fin,"Operating Income"),
            "rd_expense":        rd,
            "shares_outstanding": info.get("sharesOutstanding"),
            "dividends_paid":    divs,
            "buybacks":          buybacks,
            "asset_turnover":    (revenue / ta) if (revenue is not None and ta) else None,
            "pe_ratio":          info.get("trailingPE"),
            "pb_ratio":          info.get("priceToBook"),
            "ps_ratio":          info.get("priceToSalesTrailing12Months"),
            "ev_ebitda":         info.get("enterpriseToEbitda"),
            "market_cap":        mc,
            "enterprise_value":  info.get("enterpriseValue"),
            "beta":              info.get("beta") or None,   # None when unknown — never fake 1.0
            "short_pct_float":   info.get("shortPercentOfFloat"),
            "short_ratio":       info.get("shortRatio"),
            "shares_short":      info.get("sharesShort"),
            "current_price":     info.get("currentPrice") or info.get("regularMarketPrice"),
            "target_price":      info.get("targetMeanPrice"),
            "analyst_rating":    info.get("recommendationMean"),
            "forward_eps":       info.get("forwardEps"),
            "trailing_eps":      info.get("trailingEps"),
            "piotroski_score":   piotroski,
            "altman_z":          altman_z,
            "sector":            info.get("sector","Unknown"),
            "industry":          info.get("industry","Unknown"),
            "name":              info.get("longName",""),
        }

        _store_fundamentals(data)
        return data
    except Exception as e:
        log.warning(f"Fundamentals fetch failed for {ticker}: {e}")
        return {"ticker": ticker, "error": str(e)}

def get_fundamentals(ticker: str) -> dict:
    """Load from DB (fast), fetch if missing."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM fundamentals WHERE ticker=? AND period='latest'", (ticker,)
        ).fetchone()
    if row:
        return dict(row)
    return fetch_fundamentals(ticker)


# ── single writer + SEC-first hybrid ────────────────────────────────────────────
_FUND_COLS = (
    "ticker", "period", "roe", "roa", "gross_margin", "operating_margin", "net_margin",
    "revenue_growth_yoy", "revenue_growth_qoq", "earnings_growth_yoy", "earnings_growth_qoq",
    "debt_to_equity", "fcf_yield", "current_ratio", "ar_to_revenue", "cfo_to_ni", "accruals_ratio",
    "retained_earnings", "working_capital", "total_liabilities", "ebit", "rd_expense",
    "shares_outstanding", "dividends_paid", "buybacks", "asset_turnover",
    "pe_ratio", "pb_ratio", "ps_ratio", "ev_ebitda", "market_cap", "enterprise_value", "beta",
    "short_pct_float", "short_ratio", "shares_short", "current_price", "target_price",
    "analyst_rating", "forward_eps", "trailing_eps", "piotroski_score", "altman_z",
)
_FUND_DEFAULTS = {"period": "latest"}   # a missing column stores NULL — never beta 1.0 / rating 3

# 'ticker'/'period' are bookkeeping; everything else is actual measured data.
_FUND_SIGNAL_COLS = tuple(c for c in _FUND_COLS if c not in ("ticker", "period"))
_MIN_SIGNAL = 5          # fewer real fields than this = an outage, not a company


def _signal_count(data: dict) -> int:
    """How many real (non-None) data fields a payload carries."""
    return sum(1 for c in _FUND_SIGNAL_COLS if data.get(c) is not None)


def _store_fundamentals(data: dict) -> None:
    """Single writer for the fundamentals table — shared by the yfinance and SEC paths,
    so the two can never drift out of sync with the schema.

    REFUSES to overwrite stored data with an empty or drastically degraded payload.
    On 2026-08-07 an upstream outage returned empty payloads for the whole universe and
    this writer replaced 1,540 good rows with NULLs; run_scoring then neutralised
    value/quality/growth to 50 for 1,538 of 1,540 names and still logged status='ok'.
    House rule: missing = n/a, never a plausible default — and never destructive.
    """
    ticker = data.get("ticker")
    if not ticker:
        log.warning("fundamentals: payload with no ticker — not writing")
        return

    fresh = _signal_count(data)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM fundamentals WHERE ticker=? AND period='latest'", (ticker,)
        ).fetchone()
    held = _signal_count(dict(row)) if row else 0

    if fresh < _MIN_SIGNAL:
        log.warning(
            "fundamentals: refusing near-empty write for %s (%d real fields) — "
            "keeping the %d stored", ticker, fresh, held,
        )
        return
    if held >= 15 and fresh * 3 < held:
        log.warning(
            "fundamentals: refusing degraded write for %s (%d real fields vs %d stored) — "
            "looks like a partial upstream failure", ticker, fresh, held,
        )
        return

    vals = tuple(data.get(c, _FUND_DEFAULTS.get(c)) for c in _FUND_COLS)
    placeholders = ",".join("?" * len(_FUND_COLS))
    with get_conn() as conn:
        conn.execute(
            f"INSERT OR REPLACE INTO fundamentals ({','.join(_FUND_COLS)}) VALUES ({placeholders})",
            vals,
        )


def _yf_residuals(ticker: str) -> dict:
    """The few market/analyst fields SEC filings don't carry — one light yfinance .info call."""
    info = fetch_info(ticker) or {}
    return {
        "beta":            info.get("beta") or None,   # None when unknown — never fake 1.0
        "short_pct_float": info.get("shortPercentOfFloat"),
        "short_ratio":     info.get("shortRatio"),
        "shares_short":    info.get("sharesShort"),
        "target_price":    info.get("targetMeanPrice"),
        "analyst_rating":  info.get("recommendationMean"),
        "forward_eps":     info.get("forwardEps"),
    }


def _beta_from_db(ticker: str, bench: str = "SPY", days: int = 252):
    """Beta from our own stored daily prices vs SPY — no Yahoo .info (that was crumb-flaky).
    cov(stock, bench) / var(bench) over ~1y of daily returns."""
    try:
        import numpy as np
        import pandas as pd
        from data.market_data import get_price_history
        s = get_price_history(ticker)
        b = get_price_history(bench)
        if s is None or s.empty or b is None or b.empty:
            return None
        d = pd.concat([s["close"].pct_change(), b["close"].pct_change()],
                      axis=1, join="inner").dropna().tail(days)
        if len(d) < 60:
            return None
        d = d.clip(-0.25, 0.25)   # guard against split/data-glitch outliers
        cov = np.cov(d.iloc[:, 0], d.iloc[:, 1])
        var = cov[1][1]
        if not var:
            return None
        raw = cov[0][1] / var
        # Blume adjustment: 1-yr DAILY beta vs a calm SPY runs hot; betas mean-revert toward 1.
        # This is the standard correction and matches the betas people actually expect.
        return round(float(0.67 * raw + 0.33), 2)
    except Exception:
        return None


def fetch_fundamentals_hybrid(ticker: str) -> dict:
    """
    Fundamentals, SEC-first. Financials + valuation come from SEC EDGAR + the batched
    price; a light yfinance .info pass fills the residuals SEC can't carry (short
    interest, analyst targets, beta). Tickers with no SEC data fall back to the full
    yfinance pull. Populates the fundamentals table; identical field names to
    fetch_fundamentals, so factors/value|quality|growth are unchanged.
    """
    from data.market_data import get_latest_price
    from data.sec_fundamentals import fetch_fundamentals_sec
    price = get_latest_price(ticker)
    sec = fetch_fundamentals_sec(ticker, price)
    if sec is None:
        data = fetch_fundamentals(ticker)        # SEC-less -> full yfinance (also stores)
        data["_source"] = "yfinance"
        return data
    try:
        sec.update(_yf_residuals(ticker))
    except Exception as e:
        log.debug("residual fetch failed for %s: %s", ticker, e)
    b = _beta_from_db(ticker)          # beta from our own prices beats flaky Yahoo .info
    if b is not None:
        sec["beta"] = b
    _store_fundamentals(sec)
    sec["_source"] = "SEC"
    return sec
