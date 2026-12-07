"""
data/sec_fundamentals.py — Fundamentals straight from SEC EDGAR (free, current, small-cap).

Replaces the slow per-ticker yfinance .info + 5-statement pull for the FINANCIAL
fields. Pulls a company's XBRL facts once (companyfacts API), picks the latest
annual + prior annual + latest/year-ago quarter, and derives the same ratio set
the old fetch_fundamentals produced — so factors/value.py, quality.py, growth.py
read identical field names with no change.

What SEC does NOT carry (short interest, analyst targets/beta) is left at neutral
defaults here and filled by a separate light pass; tickers with no SEC data return
None so the caller can fall back to yfinance.

Network contract: SEC requires a declared User-Agent and asks <10 req/s.
"""
import json
import time
import logging
from datetime import date
from pathlib import Path

import requests

log = logging.getLogger(__name__)

_UA = {"User-Agent": "jarvis-terminal your-email@example.com"}
_CACHE = Path(__file__).resolve().parent.parent / "cache"
_CIK_FILE = _CACHE / "sec_cik_map.json"
_CIK_TTL = 30 * 86400          # refresh the ticker->CIK map monthly
_cik_map_mem = None

# ── Concept fallback chains (XBRL tags vary across filers) ──────────────────────
C_REVENUE   = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
               "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"]
C_NETINCOME = ["NetIncomeLoss", "ProfitLoss"]
C_GROSS     = ["GrossProfit"]
C_COSTREV   = ["CostOfRevenue", "CostOfGoodsAndServicesSold"]
C_OPINCOME  = ["OperatingIncomeLoss"]
C_RD        = ["ResearchAndDevelopmentExpense"]
C_EPS       = ["EarningsPerShareDiluted", "EarningsPerShareBasic"]
C_DA        = ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
               "DepreciationAndAmortization"]
C_ASSETS    = ["Assets"]
C_CURASSETS = ["AssetsCurrent"]
C_CURLIAB   = ["LiabilitiesCurrent"]
C_LIAB      = ["Liabilities"]
C_EQUITY    = ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
C_RETEARN   = ["RetainedEarningsAccumulatedDeficit"]
C_RECV      = ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"]
C_CASH      = ["CashAndCashEquivalentsAtCarryingValue",
               "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]
C_LTD_NC    = ["LongTermDebtNoncurrent", "LongTermDebt"]
C_LTD_CUR   = ["LongTermDebtCurrent", "DebtCurrent"]
C_CFO       = ["NetCashProvidedByUsedInOperatingActivities",
               "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
C_CAPEX     = ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]
C_DIV       = ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"]
C_BUYBACK   = ["PaymentsForRepurchaseOfCommonStock"]
C_SHARES    = ["EntityCommonStockSharesOutstanding"]          # dei namespace
C_SHARES_UG = ["CommonStockSharesOutstanding", "CommonStockSharesIssued"]


# ── HTTP ────────────────────────────────────────────────────────────────────────
def _get_json(url: str):
    for attempt in range(3):
        try:
            r = requests.get(url, headers=_UA, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
        except Exception as e:
            log.debug("GET %s failed (try %d): %s", url, attempt, e)
        time.sleep(0.4 * (attempt + 1))
    return None


# ── ticker -> CIK ───────────────────────────────────────────────────────────────
def _load_cik_map() -> dict:
    global _cik_map_mem
    if _cik_map_mem is not None:
        return _cik_map_mem
    # disk cache
    try:
        if _CIK_FILE.exists() and (time.time() - _CIK_FILE.stat().st_mtime) < _CIK_TTL:
            _cik_map_mem = json.loads(_CIK_FILE.read_text())
            return _cik_map_mem
    except Exception:
        pass
    data = _get_json("https://www.sec.gov/files/company_tickers.json")
    out = {}
    if data:
        for v in data.values():
            try:
                out[v["ticker"].upper()] = int(v["cik_str"])
            except Exception:
                continue
        try:
            _CACHE.mkdir(exist_ok=True)
            _CIK_FILE.write_text(json.dumps(out))
        except Exception:
            pass
    _cik_map_mem = out
    return out


def get_cik(ticker: str):
    return _load_cik_map().get((ticker or "").upper())


def company_facts(cik: int):
    return _get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")


# ── XBRL point extraction ─────────────────────────────────────────────────────
def _points(facts: dict, concepts: list, ns: str = "us-gaap", unit: str = "USD") -> list:
    """All data points across a fallback chain, deduped, sorted oldest->newest by end."""
    node_ns = (facts.get("facts") or {}).get(ns, {})
    out = []
    for c in concepts:
        node = node_ns.get(c)
        if not node:
            continue
        units = node.get("units", {})
        arr = units.get(unit)
        if arr is None and unit == "shares":
            arr = units.get("shares")
        if not arr:
            continue
        out.extend(arr)
    seen, merged = set(), []
    for p in sorted(out, key=lambda x: (x.get("end", ""), x.get("filed", ""))):
        k = (p.get("start"), p.get("end"), p.get("val"))
        if k in seen:
            continue
        seen.add(k)
        merged.append(p)
    return merged


def _dur(p):
    if "start" in p and "end" in p:
        try:
            return (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days
        except Exception:
            return None
    return None


def _annuals(points):
    return [p for p in points if (_dur(p) or 0) and 330 <= _dur(p) <= 400]


def _quarters(points):
    return [p for p in points if (_dur(p) or 0) and 80 <= _dur(p) <= 100]


def _instants(points):
    return [p for p in points if "start" not in p]


def _val(p):
    try:
        return float(p["val"]) if p and p.get("val") is not None else None
    except Exception:
        return None


def _last(series):
    return series[-1] if series else None


def _year_before(series, ref):
    """Point in series ~365 days before ref's end (same period, prior year)."""
    if not ref or not series:
        return None
    try:
        re_ = date.fromisoformat(ref["end"])
    except Exception:
        return None
    best, bestdiff = None, 999
    for p in series:
        if p is ref:
            continue
        try:
            d = abs((re_ - date.fromisoformat(p["end"])).days - 365)
        except Exception:
            continue
        if d < bestdiff and d <= 70:
            best, bestdiff = p, d
    return best


def _safe_div(a, b):
    try:
        if a is None or b in (None, 0):
            return None
        return a / b
    except Exception:
        return None


def _growth(now, prior):
    if now is None or prior in (None, 0):
        return None
    return (now - prior) / abs(prior)


def _shares(facts) -> float:
    """Shares outstanding, summed across share classes at the latest reported date.
    dei -> us-gaap shares -> weighted-average diluted (fallback)."""
    for concepts, ns in ((C_SHARES, "dei"), (C_SHARES_UG, "us-gaap")):
        pts = _instants(_points(facts, concepts, ns=ns, unit="shares"))
        if pts:
            last_end = pts[-1]["end"]
            tot = sum(_val(p) or 0 for p in pts if p.get("end") == last_end)
            if tot:
                return tot
    wa = _annuals(_points(facts, ["WeightedAverageNumberOfDilutedSharesOutstanding",
                                  "WeightedAverageNumberOfSharesOutstandingBasic"], unit="shares"))
    return _val(_last(wa)) or 0


def store_annual_history(ticker: str, facts: dict, years: int = 6) -> int:
    """Persist the last ~`years` ANNUAL periods (revenue/gross/op/NI/CFO/capex) to
    fundamental_history — the trend behind the snapshot. Missing concepts stay NULL
    (never zero-filled). Returns rows written."""
    from database import get_conn
    series = {
        "revenue": _annuals(_points(facts, C_REVENUE)),
        "gross_profit": _annuals(_points(facts, C_GROSS)),
        "op_income": _annuals(_points(facts, C_OPINCOME)),
        "net_income": _annuals(_points(facts, C_NETINCOME)),
        "cfo": _annuals(_points(facts, C_CFO)),
        "capex": _annuals(_points(facts, C_CAPEX)),
    }
    by_end: dict[str, dict] = {}
    for col, pts in series.items():
        for p in pts:
            end, v = p.get("end"), _val(p)
            if end and v is not None:
                by_end.setdefault(end, {})[col] = abs(v) if col == "capex" else v
    # keep annual rows that at least have revenue or net income, newest `years`
    rows = sorted((e, d) for e, d in by_end.items()
                  if d.get("revenue") is not None or d.get("net_income") is not None)[-years:]
    if not rows:
        return 0
    with get_conn() as c:
        c.executemany(
            "INSERT OR REPLACE INTO fundamental_history "
            "(ticker, fiscal_end, revenue, gross_profit, op_income, net_income, cfo, capex) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(ticker, e, d.get("revenue"), d.get("gross_profit"), d.get("op_income"),
              d.get("net_income"), d.get("cfo"), d.get("capex")) for e, d in rows])
    return len(rows)


# ── main assembler ─────────────────────────────────────────────────────────────
def fetch_fundamentals_sec(ticker: str, price: float = 0.0) -> dict | None:
    """
    Build the fundamentals dict for `ticker` from SEC data + the given price.
    Returns None when SEC has no usable financials (caller should fall back).
    Field names match the old yfinance fetch_fundamentals so factors are unchanged.
    """
    cik = get_cik(ticker)
    if not cik:
        return None
    facts = company_facts(cik)
    if not facts or not (facts.get("facts") or {}).get("us-gaap"):
        return None

    # income (annual latest + prior, and quarterly latest + year-ago)
    rev_a = _annuals(_points(facts, C_REVENUE))
    ni_a  = _annuals(_points(facts, C_NETINCOME))
    try:
        store_annual_history(ticker, facts)   # trend series — same payload, no extra requests
    except Exception as e:
        log.debug("annual history store failed for %s: %s", ticker, e)
    rev_q = _quarters(_points(facts, C_REVENUE))
    ni_q  = _quarters(_points(facts, C_NETINCOME))

    revenue   = _val(_last(rev_a))
    revenue_0 = _val(_year_before(rev_a, _last(rev_a)))
    net_inc   = _val(_last(ni_a))
    net_inc_0 = _val(_year_before(ni_a, _last(ni_a)))
    rev_q1, rev_q0 = _val(_last(rev_q)), _val(_year_before(rev_q, _last(rev_q)))
    ni_q1,  ni_q0  = _val(_last(ni_q)),  _val(_year_before(ni_q, _last(ni_q)))

    if revenue is None and net_inc is None:
        return None        # nothing usable

    gross   = _val(_last(_annuals(_points(facts, C_GROSS))))
    if gross is None:
        cost = _val(_last(_annuals(_points(facts, C_COSTREV))))
        if revenue is not None and cost is not None:
            gross = revenue - cost
    op_inc  = _val(_last(_annuals(_points(facts, C_OPINCOME))))
    rd      = _val(_last(_annuals(_points(facts, C_RD)))) or 0.0
    eps     = _val(_last(_annuals(_points(facts, C_EPS, unit="USD/shares"))))
    da      = _val(_last(_annuals(_points(facts, C_DA))))
    cfo     = _val(_last(_annuals(_points(facts, C_CFO))))
    capex   = abs(_val(_last(_annuals(_points(facts, C_CAPEX)))) or 0.0)
    divs    = abs(_val(_last(_annuals(_points(facts, C_DIV)))) or 0.0)
    buybk   = abs(_val(_last(_annuals(_points(facts, C_BUYBACK)))) or 0.0)

    # balance sheet (latest instant)
    assets   = _val(_last(_instants(_points(facts, C_ASSETS))))
    cur_a    = _val(_last(_instants(_points(facts, C_CURASSETS))))
    cur_l    = _val(_last(_instants(_points(facts, C_CURLIAB))))
    liab     = _val(_last(_instants(_points(facts, C_LIAB))))
    equity   = _val(_last(_instants(_points(facts, C_EQUITY))))
    ret_earn = _val(_last(_instants(_points(facts, C_RETEARN)))) or 0.0
    recv     = _val(_last(_instants(_points(facts, C_RECV)))) or 0.0
    cash     = _val(_last(_instants(_points(facts, C_CASH)))) or 0.0
    ltd_nc   = _val(_last(_instants(_points(facts, C_LTD_NC)))) or 0.0
    ltd_cur  = _val(_last(_instants(_points(facts, C_LTD_CUR)))) or 0.0
    total_debt = (ltd_nc + ltd_cur) or None

    shares = _shares(facts)

    mc = (price * shares) if (price and shares) else None
    ebit = op_inc if op_inc is not None else None
    ebitda = (ebit + da) if (ebit is not None and da is not None) else ebit
    fcf = (cfo - capex) if cfo is not None else None
    ev = (mc + (total_debt or 0) - cash) if mc else None

    # liabilities fallback for D/E if total_debt missing
    de_base = total_debt if total_debt is not None else liab
    # HOUSE RULE: a ratio we can't compute is None (NULL in the DB), NEVER 0 — the factor
    # layer's "missing -> neutral 50" branches only work if None actually reaches them.
    # (`or 0` here once made a missing debt_to_equity score 100/100 on the debt check.)
    # Sign guards: negative equity / negative net income make roe & cfo_to_ni meaningless
    # (neg/neg = a large POSITIVE "ROE" for a distressed company).
    d = {
        "ticker": ticker, "period": "latest",
        "roe":               _safe_div(net_inc, equity) if (equity and equity > 0) else None,
        "roa":               _safe_div(net_inc, assets) if (assets and assets > 0) else None,
        "gross_margin":      _safe_div(gross, revenue),
        "operating_margin":  _safe_div(op_inc, revenue),
        "net_margin":        _safe_div(net_inc, revenue),
        "revenue_growth_yoy": _growth(revenue, revenue_0),
        "revenue_growth_qoq": _growth(rev_q1, rev_q0),          # real quarterly YoY now
        "earnings_growth_yoy": _growth(net_inc, net_inc_0),
        "earnings_growth_qoq": _growth(ni_q1, ni_q0),
        "debt_to_equity":    (_safe_div(de_base, equity) * 100) if (equity and equity > 0
                                                                    and de_base is not None) else None,
        "fcf_yield":         _safe_div(fcf, mc),
        "current_ratio":     _safe_div(cur_a, cur_l),
        "ar_to_revenue":     _safe_div(recv, revenue),
        "cfo_to_ni":         _safe_div(cfo, net_inc) if (net_inc and net_inc > 0) else None,
        "accruals_ratio":    _safe_div((net_inc - cfo) if (net_inc is not None and cfo is not None) else None, assets),
        "retained_earnings": ret_earn,
        "working_capital":   (cur_a - cur_l) if (cur_a is not None and cur_l is not None) else None,
        "total_liabilities": liab,
        "ebit":              ebit,
        "rd_expense":        rd,
        "shares_outstanding": shares,
        "dividends_paid":    divs,
        "buybacks":          buybk,
        "asset_turnover":    _safe_div(revenue, assets),
        "pe_ratio":          _safe_div(price, eps) if (eps and eps > 0) else None,
        "pb_ratio":          _safe_div(mc, equity) if (equity and equity > 0) else None,
        "ps_ratio":          _safe_div(mc, revenue) if (revenue and revenue > 0) else None,
        "ev_ebitda":         _safe_div(ev, ebitda) if (ebitda and ebitda > 0) else None,
        "market_cap":        mc,
        "enterprise_value":  ev,
        # residuals (not in SEC) — filled by the light yfinance pass later
        "beta":              None,   # unknown until computed — never fake 1.0
        "short_pct_float":   None,
        "short_ratio":       None,
        "shares_short":      None,
        "current_price":     price,
        "target_price":      None,
        "analyst_rating":    None,
        "forward_eps":       None,
        "trailing_eps":      eps,
        "piotroski_score":   _piotroski(net_inc, assets, cfo, cur_a, cur_l, gross, revenue,
                                        rev_a, ni_a, _instants(_points(facts, C_ASSETS))),
        "altman_z":          _altman(cur_a, cur_l, ret_earn, ebit, mc, liab, total_debt, revenue, assets),
        "sector":            None,    # comes from the universe table in scoring
        "industry":          None,
        "name":              facts.get("entityName", ""),
    }
    return d


def _piotroski(ni, ta, cfo, cur_a, cur_l, gross, rev, rev_a, ni_a, asset_instants) -> int:
    score = 0
    try:
        roa = _safe_div(ni, ta)
        if roa and roa > 0: score += 1
        if cfo and cfo > 0: score += 1
        if (cfo or 0) > (ni or 0): score += 1
        cr = _safe_div(cur_a, cur_l)
        if cr and cr > 1: score += 1
        gm = _safe_div(gross, rev)
        if gm and gm > 0: score += 1
        # YoY improvements where prior data exists
        rev0 = _val(_year_before(rev_a, _last(rev_a)))
        if rev and rev0 and rev > rev0: score += 1
        ni0 = _val(_year_before(ni_a, _last(ni_a)))
        if ni is not None and ni0 is not None and ni > ni0: score += 1
        ta0 = _val(_year_before(asset_instants, _last(asset_instants)))
        if ta and ta0:
            if _safe_div(rev, ta) and _safe_div(rev, ta0) and _safe_div(rev, ta) > _safe_div(rev, ta0):
                score += 1
            if roa and _safe_div(ni0, ta0) and roa > _safe_div(ni0, ta0):
                score += 1
    except Exception:
        pass
    return score


def _altman(cur_a, cur_l, ret_earn, ebit, mc, liab, total_debt, rev, ta) -> float:
    try:
        ta = ta or 1
        wc = (cur_a or 0) - (cur_l or 0)
        tl = liab or total_debt or ta
        z = (1.2 * (wc / ta) + 1.4 * ((ret_earn or 0) / ta) + 3.3 * ((ebit or 0) / ta) +
             0.6 * ((mc / tl) if tl > 0 else 0) + 1.0 * ((rev or 0) / ta))
        return round(float(z), 3)
    except Exception:
        return 0.0


def latest_filing_id(ticker: str):
    """(accession, filed_date) of the most recent financial filing — the refresh watermark."""
    cik = get_cik(ticker)
    if not cik:
        return None
    facts = company_facts(cik)
    if not facts:
        return None
    newest = None
    for c in C_REVENUE + C_NETINCOME + C_ASSETS:
        for p in _points(facts, [c]):
            f = p.get("filed")
            if f and (newest is None or f > newest[1]):
                newest = (p.get("accn"), f)
    return newest
