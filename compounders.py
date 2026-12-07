"""
The QUIET COMPOUNDER screen — hunting the Monster Beverage / Casey's General Stores shape.

WHY THIS EXISTS
---------------
The owner, 2026-08-09: "how do we find stocks like Monster Energy... stocks that outperform
massively despite no speculative hype or flashy technology... like Casey's General Stores
or some random bank stock that just compounds while barely getting any attention?"

The existing composite cannot find these. It scores a POINT IN TIME — this quarter's
momentum, this quarter's margin. A compounder's whole signature is a MULTI-YEAR TREND:
the same high return on capital, redeployed, for a decade. Monster's net margin went
3.3% (2002) -> 16.5% (2007) while revenue grew 882%. No single snapshot shows that.

THE MECHANICS (Mayer, "100 Baggers"; Phelps, "100 to 1")
-------------------------------------------------------
Two engines, MULTIPLICATIVE not additive:
  * ROIC          — the SPEED. High return on invested capital.
  * Reinvestment  — the DISTANCE. A runway to redeploy earnings at that same high rate.
A company earning 25% on capital that can reinvest all of it doubles roughly every 3
years. Nothing else in finance compounds like that, and it is invisible year to year:
26%/yr for 20 years is 100x, and 26% in any single year gets no headlines. THE RETURNS
COME FROM DURATION, NOT FROM ANY ONE YEAR. That is precisely why they go unnoticed.

TWO PATHS, NOT ONE (learned the hard way, 2026-08-09)
-----------------------------------------------------
The first version of this screen scored capital-light as strictly good and ranked CASY
(Casey's General Stores) out — on capex at 50.5% of operating cash. Casey's is one of the
names the owner NAMED as the thing he wanted to find. The error: there are two ways to compound.

  PATH A - capital-light   (Monster): outsource everything, capex <20% of cash flow, high
           ROIC, margins expand. The cash comes back and the multiple re-rates.
  PATH B - reinvestment    (Casey's, early Walmart, early Home Depot): capex is HUGE because
           every dollar goes into another store at a high incremental return. Margins stay
           flat; unit count compounds. High capex here is the ENGINE, not a warning.

So capital intensity is only a negative when it is NOT buying growth. High capex + high
ROIC + high revenue CAGR is Path B and scores full marks. High capex + low growth is a
capital trap and scores nothing. Margin expansion is a BONUS (the Monster tell), never a
gate — gating on it deletes every Path B compounder.

Supporting signatures, all measurable here:
  * MARGIN EXPANSION — pricing power in the income statement (Monster tell; bonus, not gate)
  * CAPITAL DISCIPLINE — either path A or path B, judged against growth actually delivered
  * CONSISTENCY      — profitable nearly every year, not one lucky cycle
  * LOW COVERAGE     — few analysts. Under-followed is a precondition, not a nice-to-have.

WHAT THIS CANNOT SEE (stated, not hidden)
-----------------------------------------
  * Owner-operator / insider ownership %. Mayer found founder-led was the single biggest
    qualitative edge. We store Form 4 TRANSACTIONS, not ownership stakes. Check by hand.
  * Whether the reinvestment runway is real. High ROIC with nowhere to redeploy is a
    dividend stock, not a compounder. That is a business judgement, not a screen.
  * Any of this is BACKWARD-LOOKING. It finds businesses that HAVE compounded. Whether
    they continue is the actual bet.

HONESTY NOTE: this screen is UNVALIDATED on this book's own data. The 2026-08-01 measurement
round graded momentum (works), low-vol (inverted), reversal (inverted) and beaten-down
(no). It never graded a multi-year quality/reinvestment composite because the point-in-time
score history only began accumulating 2026-07-28. Treat output as a RESEARCH QUEUE, not
as calls. Nothing here is evidence yet.

Usage:
    python compounders.py                 # top 25
    python compounders.py --max-cap 5     # cap the runway filter at $5B
    python compounders.py --all           # ignore the size filter
    python compounders.py --ticker MNST   # explain one name's numbers
"""

from __future__ import annotations

import sys
from datetime import date

TAX = 0.21          # rough statutory rate for the NOPAT leg of ROIC
MIN_YEARS = 5       # need a real history for a trend to mean anything


# ── metric construction ────────────────────────────────────────────────────────
def _cagr(first: float, last: float, years: int):
    if not first or first <= 0 or last is None or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1.0 / years) - 1.0


def _history(conn, ticker):
    rows = conn.execute(
        "SELECT fiscal_end, revenue, gross_profit, op_income, net_income, cfo, capex "
        "FROM fundamental_history WHERE ticker=? ORDER BY fiscal_end", (ticker,)
    ).fetchall()
    return [dict(r) for r in rows]


def _invested_capital(f):
    """Total assets minus current liabilities, derived from what we actually store.

    total_assets   = revenue / asset_turnover
    current_liabs  = working_capital / (current_ratio - 1)      [CA-CL and CA/CL]
    Returns None if any input is missing — never a plausible default.
    """
    rev, at = f.get("_revenue"), f.get("asset_turnover")
    wc, cr = f.get("working_capital"), f.get("current_ratio")
    if not rev or not at or at <= 0:
        return None
    total_assets = rev / at
    if wc is None or cr is None or cr <= 1.0:
        return None
    current_liabs = wc / (cr - 1.0)
    ic = total_assets - current_liabs
    return ic if ic > 0 else None


def metrics(conn, ticker):
    """Every compounder metric for one name. Missing input -> None, never a default."""
    h = _history(conn, ticker)
    if len(h) < MIN_YEARS:
        return None
    f = conn.execute(
        "SELECT * FROM fundamentals WHERE ticker=? AND period='latest'", (ticker,)
    ).fetchone()
    if not f:
        return None
    f = dict(f)

    first, last = h[0], h[-1]
    years = len(h) - 1
    f["_revenue"] = last.get("revenue")

    # --- engine 1: return on capital (the speed) -------------------------------
    ic = _invested_capital(f)
    ebit = last.get("op_income")
    roic = (ebit * (1 - TAX) / ic) if (ebit is not None and ic) else None
    # ARTIFACT GUARD: ROIC above 100% means the derived invested capital collapsed
    # toward zero, not that the business is a money printer. WINA printed 123.3%.
    if roic is not None and (roic > 1.0 or roic < -1.0):
        roic = None
    roe, dte = f.get("roe"), f.get("debt_to_equity")

    # --- engine 2: growth + the runway (the distance) --------------------------
    rev_cagr = _cagr(first.get("revenue"), last.get("revenue"), years)
    ni_cagr = _cagr(first.get("net_income"), last.get("net_income"), years)
    # ARTIFACT GUARD: >80%/yr sustained for 5+ years is a restatement or a near-zero
    # base year far more often than it is a real business. Refuse to rank on it.
    if rev_cagr is not None and rev_cagr > 0.80:
        rev_cagr = None

    # --- the Monster tell: margins EXPANDING over the whole window -------------
    # op_income is only populated for ~1,200 of 1,530 names, so fall back through
    # gross profit and then net income rather than dropping the name entirely.
    def _margin(r):
        rev = r.get("revenue")
        if not rev:
            return None, None
        for key, label in (("op_income", "op"), ("gross_profit", "gross"), ("net_income", "net")):
            if r.get(key) is not None:
                return r[key] / rev, label
        return None, None
    opm_first, basis_f = _margin(first)
    opm_last, basis_l = _margin(last)
    # only comparable if both years used the SAME line item
    if basis_f and basis_l and basis_f == basis_l:
        margin_delta = opm_last - opm_first
        margin_basis = basis_f
    else:
        margin_delta, margin_basis = None, None
    # ARTIFACT GUARD: a margin that moved more than 100 percentage points is a
    # restatement, a segment reclass, or a near-zero base year — not a business change.
    # WINA printed -3029.8% and TBBK -966.1% before this guard; both scored in the top 10.
    if margin_delta is not None and abs(margin_delta) > 1.0:
        margin_delta, margin_basis = None, "suspect"

    # --- capital intensity: Monster's capex stayed <20% of operating cash ------
    capex_ratios = [abs(r["capex"]) / r["cfo"] for r in h
                    if r.get("capex") is not None and r.get("cfo") and r["cfo"] > 0]
    capex_intensity = (sum(capex_ratios) / len(capex_ratios)) if capex_ratios else None

    # --- consistency: profitable nearly every year, not one lucky cycle -------
    ni_years = [r["net_income"] for r in h if r.get("net_income") is not None]
    profitable = (sum(1 for x in ni_years if x > 0) / len(ni_years)) if ni_years else None

    # --- the "quiet" leg: how many analysts actually follow it -----------------
    row = conn.execute(
        "SELECT n_analysts FROM estimate_revisions WHERE ticker=? AND n_analysts IS NOT NULL "
        "ORDER BY date DESC LIMIT 1", (ticker,)
    ).fetchone()
    n_analysts = row["n_analysts"] if row else None

    return {
        "ticker": ticker, "years": years + 1,
        "roic": roic, "roe": roe, "debt_to_equity": dte,
        "rev_cagr": rev_cagr, "ni_cagr": ni_cagr,
        "opm_first": opm_first, "opm_last": opm_last, "margin_delta": margin_delta,
        "margin_basis": margin_basis,
        "capex_intensity": capex_intensity, "profitable_yrs": profitable,
        "n_analysts": n_analysts,
        "sector": None,
        "market_cap": f.get("market_cap"), "piotroski": f.get("piotroski_score"),
        "altman_z": f.get("altman_z"), "beta": f.get("beta"),
        "current_price": f.get("current_price"),
    }


# ── scoring ────────────────────────────────────────────────────────────────────
def _pts(value, lo, hi, cap):
    """Linear points between lo and hi, capped. None -> 0 (absent evidence earns nothing)."""
    if value is None:
        return 0.0
    if value <= lo:
        return 0.0
    return min(cap, cap * (value - lo) / (hi - lo))


def score(m):
    """0-100. Weighted toward the two things Mayer found actually drive 100-baggers."""
    if not m:
        return None
    s = 0.0
    # returns on capital — the speed (30)
    if m["roic"] is not None:
        s += _pts(m["roic"], 0.08, 0.30, 30)
    elif m["roe"] is not None and (m["debt_to_equity"] or 0) < 80:
        s += _pts(m["roe"], 0.10, 0.30, 24)      # capped lower: ROE is the weaker proxy
    # margin expansion — the Monster tell. BONUS ONLY (20): Path B compounders
    # (Casey's) hold margins flat and compound unit count instead.
    s += _pts(m["margin_delta"], 0.0, 0.15, 20)
    # growth — the distance (25). Weighted above margin because it is the leg BOTH paths need.
    s += _pts(m["rev_cagr"], 0.05, 0.25, 25)
    # capital discipline (10) — judged against the growth it actually bought
    ci, g = m["capex_intensity"], m["rev_cagr"]
    if ci is not None:
        if ci <= 0.25:
            s += 10.0                                   # Path A: capital-light (Monster)
        elif g is not None and g >= 0.10:
            # Path B: heavy capex, but it IS buying growth (Casey's). Credit it.
            s += min(10.0, 6.0 + 40.0 * (g - 0.10))
        else:
            s += max(0.0, 6.0 * (0.60 - ci) / 0.35)     # heavy capex, no growth = capital trap
    # consistency (10)
    s += _pts(m["profitable_yrs"], 0.6, 1.0, 10)
    # quiet — few analysts (5)
    if m["n_analysts"] is not None:
        s += max(0.0, min(5.0, 5.0 * (18 - m["n_analysts"]) / 15.0))
    return round(s, 1)


def rank(max_cap=1.0e10, exclude=(), limit=25):
    from database import get_conn
    out = []
    with get_conn() as c:
        tickers = [r[0] for r in c.execute(
            "SELECT ticker FROM fundamental_history GROUP BY ticker HAVING COUNT(*)>=?", (MIN_YEARS,))]
        for t in tickers:
            if t in exclude:
                continue
            m = metrics(c, t)
            if not m:
                continue
            mc = m["market_cap"]
            if max_cap and (not mc or mc > max_cap):
                continue          # no runway = not a compounder candidate
            # hard gates: a compounder must actually earn AND actually grow
            if (m["roic"] is None or m["roic"] < 0.12) and \
               not (m["roe"] and m["roe"] >= 0.15 and (m["debt_to_equity"] or 999) < 80):
                continue
            if m["rev_cagr"] is None or m["rev_cagr"] < 0.05:
                continue
            # NOT gated on margin expansion — that deleted CASY, one of the names this
            # screen exists to find. Margin expansion is scored as a bonus instead.
            if m["profitable_yrs"] is None or m["profitable_yrs"] < 0.6:
                continue          # a compounder is profitable through a cycle, not once
            sec = c.execute("SELECT sector FROM universe WHERE ticker=?", (t,)).fetchone()
            m["sector"] = sec["sector"] if sec else None
            m["score"] = score(m)
            out.append(m)
    out.sort(key=lambda r: -r["score"])
    return out[:limit]


def _fmt_pct(v, w=6):
    return ("%*.1f%%" % (w - 1, 100 * v)) if v is not None else "%*s" % (w, "n/a")


def explain(m):
    print("\n%s — compounder score %s" % (m["ticker"], m["score"] if "score" in m else score(m)))
    print("  history                %d fiscal years" % m["years"])
    print("  ROIC (NOPAT/IC)        %s   [the SPEED - Mayer's single most critical input]" % _fmt_pct(m["roic"]))
    print("  ROE / debt-to-equity   %s / %s" % (_fmt_pct(m["roe"]), m["debt_to_equity"]))
    print("  revenue CAGR           %s   [the DISTANCE]" % _fmt_pct(m["rev_cagr"]))
    print("  net income CAGR        %s" % _fmt_pct(m["ni_cagr"]))
    print("  %-5s margin first->last %s -> %s   (delta %s)  [MONSTER TELL - bonus, not a gate]" % (
        m.get("margin_basis") or "?", _fmt_pct(m["opm_first"]), _fmt_pct(m["opm_last"]), _fmt_pct(m["margin_delta"])))
    ci, g = m["capex_intensity"], m["rev_cagr"]
    path = "n/a"
    if ci is not None:
        if ci <= 0.25:
            path = "PATH A capital-light (Monster)"
        elif g is not None and g >= 0.10:
            path = "PATH B reinvestment - capex is buying growth (Casey's)"
        else:
            path = "capital trap - heavy capex, no growth"
    print("  capex / operating cash %s   [%s]" % (_fmt_pct(ci), path))
    print("  profitable years       %s" % _fmt_pct(m["profitable_yrs"]))
    print("  analysts covering      %s   [the QUIET leg - under-followed]" % (m["n_analysts"] if m["n_analysts"] is not None else "n/a"))
    print("  market cap             %s" % (("$%.2fB" % (m["market_cap"] / 1e9)) if m["market_cap"] else "n/a"))
    print("  Piotroski / Altman Z   %s / %s" % (m["piotroski"], m["altman_z"]))


def main():
    from database import get_conn
    args = sys.argv[1:]
    if "--ticker" in args:
        t = args[args.index("--ticker") + 1].upper()
        with get_conn() as c:
            m = metrics(c, t)
        if not m:
            print("%s: not enough history (need %d fiscal years) or no fundamentals row" % (t, MIN_YEARS))
            return 1
        m["score"] = score(m)
        explain(m)
        return 0

    max_cap = 1.0e10
    if "--max-cap" in args:
        max_cap = float(args[args.index("--max-cap") + 1]) * 1e9
    if "--all" in args:
        max_cap = None

    from data.portfolio_loader import get_held_tickers
    # AVOID is a suppression, not a call — it must be hidden from EVERY idea surface,
    # including this one. CPRX (a tagged score trap) ranked 5th before this was added.
    skip = set(get_held_tickers())
    try:
        import verdicts as _V
        skip |= {t for t, v in _V.all_verdicts().items() if v.get("call") == "AVOID"}
    except Exception:
        pass
    rows = rank(max_cap=max_cap, exclude=skip, limit=25)
    cap_txt = ("<= $%.0fB" % (max_cap / 1e9)) if max_cap else "any size"
    print("QUIET COMPOUNDERS — %s   (market cap %s, >=%d yrs history, earns AND grows)"
          % (date.today().isoformat(), cap_txt, MIN_YEARS))
    print("  FIN = bank/insurer: 'revenue', 'margin' and 'capex' do not mean the same thing there.")
    print("=" * 104)
    print("%-6s %5s %7s %7s %7s %8s %7s %6s %5s %-8s %s" % (
        "TICK", "SCORE", "ROIC", "REVCAGR", "MARGIN+", "CAPEX/CF", "MCAP$B", "ANALYS", "PIO", "PROFYRS", "TYPE"))
    for m in rows:
        print("%-6s %5.1f %7s %7s %7s %8s %7.2f %6s %5s %-8s %s" % (
            m["ticker"], m["score"], _fmt_pct(m["roic"]), _fmt_pct(m["rev_cagr"]),
            _fmt_pct(m["margin_delta"]), _fmt_pct(m["capex_intensity"]),
            (m["market_cap"] or 0) / 1e9,
            m["n_analysts"] if m["n_analysts"] is not None else "n/a",
            m["piotroski"], _fmt_pct(m["profitable_yrs"]),
            "FIN" if (m.get("sector") or "") in ("Financials", "Real Estate") else ""))
    print("\nUNVALIDATED on this book's data — a research queue, not calls. See module docstring.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
