"""
risk_engine.py — the portfolio risk doctor.

A grade tells you if a stock is good. This tells you if your BOOK is sane. It reads
the live holdings + price history and answers the questions that actually blow accounts:

  - How concentrated am I, really? (not "how many tickers" — how many INDEPENDENT bets)
  - How much of my book moves as one thing? (correlated blocs — the AI-everything trap)
  - How hard do I get hit if the market drops 10%? (beta stress)
  - How much is in speculative / unprofitable / weak names?

It's deliberately calm and rules-based — a checklist with thresholds, not vibes — so it
keeps the owner sane instead of reacting to a green or red day.

Used by build_dashboard.py (the Risk tab) and runnable standalone:  python risk_engine.py
"""
import sys
from pathlib import Path

import logging
import numpy as np

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

log = logging.getLogger(__name__)

CORR_EDGE = 0.60       # two names "move together" above this correlation
MIN_OVERLAP = 20       # need this many common days to trust a correlation
LOOKBACK = 120         # trading days of history to use


def _returns(ticker):
    """Daily returns {date: pct} for a ticker from the local DB."""
    from database import get_conn
    try:
        with get_conn() as c:
            rows = c.execute(
                "SELECT date, close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT ?",
                (ticker, LOOKBACK + 1),
            ).fetchall()
    except Exception:
        return {}
    rows = list(reversed(rows))
    out = {}
    for i in range(1, len(rows)):
        p0, p1 = rows[i - 1]["close"], rows[i]["close"]
        if p0:
            out[rows[i]["date"]] = p1 / p0 - 1.0
    return out


def _betas(tickers):
    from database import get_conn
    out = {}
    try:
        ph = ",".join("?" * len(tickers))
        with get_conn() as c:
            for r in c.execute(f"SELECT ticker, beta FROM fundamentals WHERE ticker IN ({ph})", tickers):
                b = r["beta"]
                if b and 0 < b < 6:
                    out[r["ticker"]] = float(b)
    except Exception:
        pass
    return out


def _pair_corr(ra, rb):
    common = sorted(set(ra) & set(rb))
    if len(common) < MIN_OVERLAP:
        return None
    a = np.array([ra[d] for d in common]); b = np.array([rb[d] for d in common])
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _blocs(tickers, corr, rets=None):
    """Names that move as one. Delegates to blocs.theme_blocs (2026-08-01).

    The legacy path below linked names on FULL-SAMPLE correlation >= CORR_EDGE, and on his live
    book that UNDERSTATED the concentration badly: it reported a 48.9% top bloc and 2.5 "effective
    bets", counting OUST, ANET and NBIS+CRWV as independent. The fixed detector — sub-industry union
    plus SPY-DOWN-DAY correlation, the only co-movement that can force a margin sale — puts them in
    the same complex and finds one dominant bloc. Same class of bug that
    let the model book freeze 26% of semis while the guardrail said fine; this one was on a real
    account, where it matters more. Falls back to the legacy logic if the import fails, so the Risk
    tab can never go blank over it.
    """
    try:
        import blocs as _B
        groups, _info = _B.theme_blocs(tickers, rets or {}, _returns("SPY"))
        return groups
    except Exception as e:
        log.warning("risk_engine: blocs.theme_blocs unavailable (%s) — legacy correlation", e)
    parent = {t: t for t in tickers}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)
    for i, a in enumerate(tickers):
        for b in tickers[i + 1:]:
            c = corr.get((a, b))
            if c is not None and c >= CORR_EDGE:
                union(a, b)
    groups = {}
    for t in tickers:
        groups.setdefault(find(t), []).append(t)
    return list(groups.values())


def _flag(key, label, value, warn, alert, worse="high", fmt="{:.0%}", note=""):
    """Build one rule row. worse='high' → bigger is riskier; 'low' → smaller is riskier."""
    if value is None:
        status = "na"
    elif worse == "high":
        status = "alert" if value >= alert else ("warn" if value >= warn else "ok")
    else:
        status = "alert" if value <= alert else ("warn" if value <= warn else "ok")
    return {"key": key, "label": label, "value": value, "status": status,
            "display": (fmt.format(value) if value is not None else "—"), "note": note}


def analyze(holdings, total_equity, options_value=0.0, net_equity=None):
    """holdings: list of dicts with ticker, market_value/value, (composite_score|grade), (signal).
    Returns the full risk report dict.

    `total_equity` is the GROSS book (weights are shares of it). `net_equity` is what is actually
    his (gross minus the margin loan); when known, the stress and largest-position figures are
    also stated against it, because on margin a 10% market drop costs a multiple of 10% of HIS
    money (2026-11-13 review, M5: on margin a fall in the book is a multiple of that fall in equity).
    None = unknown, and the equity figures then read n/a, never the gross number.
    `options_value` None = contracts held but not valued (the sync carries no notional), which
    reads n/a; 0.0 = genuinely no options (M7)."""
    hs = [h for h in (holdings or []) if (h.get("market_value") or h.get("value"))]
    total = total_equity or sum((h.get("market_value") or h.get("value") or 0) for h in hs)
    if not hs or not total:
        return {"ok": False, "note": "No holdings to analyze."}

    tks = [h["ticker"] for h in hs]
    w = {h["ticker"]: (h.get("market_value") or h.get("value") or 0) / total for h in hs}
    grade = {h["ticker"]: (h.get("composite_score") if h.get("composite_score") is not None else h.get("grade")) for h in hs}
    signal = {h["ticker"]: h.get("signal") for h in hs}

    rets = {t: _returns(t) for t in tks}
    betas = _betas(tks)

    # pairwise correlation
    corr = {}
    cvals = []
    for i, a in enumerate(tks):
        for b in tks[i + 1:]:
            c = _pair_corr(rets.get(a, {}), rets.get(b, {}))
            corr[(a, b)] = corr[(b, a)] = c
            if c is not None:
                cvals.append((c, w[a] * w[b]))
    # weighted average pairwise correlation
    avg_corr = (sum(c * wt for c, wt in cvals) / sum(wt for _, wt in cvals)) if cvals else None

    # concentration
    weights = np.array([w[t] for t in tks])
    hhi = float((weights ** 2).sum())
    eff_positions = 1.0 / hhi if hhi else 0
    ranked = sorted(tks, key=lambda t: -w[t])
    largest = ranked[0]
    top5 = sum(w[t] for t in ranked[:5])

    # correlation-adjusted effective independent bets: N_eff = 1 / (w' C w)
    n = len(tks)
    C = np.eye(n)
    idx = {t: i for i, t in enumerate(tks)}
    for (a, b), c in corr.items():
        if c is not None:
            C[idx[a], idx[b]] = c
    quad = float(weights @ C @ weights)
    # eff bets = 1/(wᵀCw). C is built from pairwise corrs over mismatched windows so it isn't
    # guaranteed PSD; clamp to [1, n_positions] so a degenerate quad can't report absurd
    # "independent bets" (unchanged on a normal book — just a guardrail).
    eff_bets = min(max(1.0 / quad, 1.0), eff_positions) if quad > 0 else eff_positions

    # correlated blocs
    blocs = _blocs(tks, corr, rets)
    bloc_list = sorted(({"tickers": sorted(g, key=lambda t: -w[t]),
                         "weight": sum(w[t] for t in g)} for g in blocs),
                       key=lambda x: -x["weight"])
    biggest_bloc = bloc_list[0] if bloc_list else {"tickers": [], "weight": 0}

    # portfolio beta + stress — measured over the KNOWN-beta portion only; never inject a fake
    # 1.0 for a name whose beta we couldn't compute (thin history). Normalize by measured weight.
    _known = [t for t in tks if betas.get(t) is not None]
    _cov_w = sum(w[t] for t in _known)
    port_beta = (sum(w[t] * betas[t] for t in _known) / _cov_w) if _cov_w > 0 else None
    beta_coverage = round(_cov_w, 3)   # fraction of the book with a real (computed) beta
    stress_10 = (-10.0 * port_beta) if port_beta is not None else None
    # Leverage = gross / net. The equity hit is the gross hit times it: the loan does not shrink
    # when prices fall, so every dollar the book loses comes out of his part.
    leverage = (total / net_equity) if (net_equity and net_equity > 0) else None
    stress_10_equity = (stress_10 * leverage) if (stress_10 is not None and leverage) else None

    # historical worst stretch (current weights applied to history)
    common = None
    for t in tks:
        s = set(rets.get(t, {}))
        common = s if common is None else (common & s)
    worst_day = worst_week = ann_vol = None
    if common and len(common) >= MIN_OVERLAP:
        days = sorted(common)
        port = np.array([sum(w[t] * rets[t][d] for t in tks) for d in days])
        worst_day = float(port.min())
        if len(port) >= 5:
            roll = np.convolve(port, np.ones(5), "valid")
            worst_week = float(roll.min())
        ann_vol = float(port.std() * np.sqrt(252))

    # speculative weight: weak grade, short-signal, or very high beta
    def _spec(t):
        g = grade.get(t)
        # speculative = weak grade, bearish signal, or genuinely extreme beta (post-Blume ~2.5+)
        return (g is not None and g < 45) or signal.get(t) == "SHORT" or (betas.get(t) or 0) >= 2.5
    spec_w = sum(w[t] for t in tks if _spec(t))
    opt_exp = (options_value / total) if (total and options_value is not None) else None

    rules = [
        _flag("bloc", "Largest correlated bloc", biggest_bloc["weight"], 0.45, 0.65, "high",
              note="share of the book that moves as ONE thing"),
        _flag("effbets", "Effective independent bets", eff_bets, 5, 3, "low", fmt="{:.1f}",
              note="how many truly separate bets you hold"),
        _flag("corr", "Average correlation", avg_corr, 0.45, 0.60, "high", fmt="{:.2f}",
              note="how much everything moves together"),
        _flag("top5", "Top-5 concentration", top5, 0.55, 0.70, "high"),
        _flag("largest", f"Largest position ({largest})", w[largest], 0.15, 0.25, "high"),
        _flag("beta", "Portfolio beta", port_beta, 1.30, 1.60, "high", fmt="{:.2f}",
              note="amplification vs the market"),
        _flag("spec", "Speculative / weak names", spec_w, 0.30, 0.45, "high",
              note="weak grade, short-signal, or beta ≥ 2.5"),
        _flag("opt", "Options exposure", opt_exp, 0.10, 0.20, "high",
              note="notional vs equity"),
    ]

    # risk score 0-100 (higher = riskier), bloc + eff-bets weighted heaviest
    wmap = {"bloc": 2.5, "effbets": 2.5, "corr": 1.5, "top5": 1.0,
            "largest": 1.0, "beta": 1.0, "spec": 1.0, "opt": 0.5}
    sc = {"ok": 0, "warn": 0.5, "alert": 1.0, "na": 0.25}
    num = sum(wmap[r["key"]] * sc[r["status"]] for r in rules)
    den = sum(wmap.values())
    risk_score = round(num / den * 100)
    alerts = [r for r in rules if r["status"] == "alert"]
    warns = [r for r in rules if r["status"] == "warn"]
    # a single red flag (esp. on a heavyweight rule) must not hide behind a calm score
    if alerts:
        risk_score = max(risk_score, 42 + 10 * (len(alerts) - 1))
    risk_score = min(risk_score, 100)
    label = ("HIGH RISK" if risk_score >= 60 else "ELEVATED" if risk_score >= 38 else "BALANCED")

    # concentration is the binding constraint when effective bets are few — lead with it
    concentrated = eff_bets < max(4.0, len(tks) * 0.35)
    if concentrated:
        bloc_str = (f" — your tightest cluster is {', '.join(biggest_bloc['tickers'][:5])}"
                    f" ({biggest_bloc['weight']:.0%})" if len(biggest_bloc["tickers"]) > 1 else "")
        verdict = (f"You hold {len(tks)} names but only ~{eff_bets:.1f} INDEPENDENT bets"
                   + f"{bloc_str}. "
                   + (f"With beta {port_beta:.2f}, a 10% market drop ≈ {stress_10:.0f}% on your book"
                      + (f" ≈ {stress_10_equity:.0f}% of your own money at {leverage:.1f}x leverage"
                         if stress_10_equity is not None else "") + ". "
                      if port_beta is not None else "")
                   + "Diversify the THEME (uncorrelated ideas), not just the ticker count.")
    elif alerts:
        verdict = f"{len(alerts)} red flag(s): " + "; ".join(r["label"] for r in alerts) + "."
    elif warns:
        verdict = "Mostly sound, watch: " + "; ".join(r["label"] for r in warns) + "."
    else:
        verdict = "Well-balanced book — no structural red flags."

    # per-holding risk contribution
    bloc_id = {}
    for i, b in enumerate(bloc_list):
        for t in b["tickers"]:
            bloc_id[t] = i
    _pb = port_beta if port_beta is not None else 1.0   # honest proxy for contrib RANKING only
    rows = sorted(({
        "ticker": t, "weight": w[t],
        "beta": (round(betas[t], 2) if betas.get(t) is not None else None),   # n/a, not a fake 1.0
        "grade": grade.get(t), "signal": signal.get(t),
        # contrib needs a number to rank; for an unknown beta use the BOOK beta as a proxy
        # (the displayed beta above still shows n/a — we don't fake the per-name value).
        "contrib": round(w[t] * (betas[t] if betas.get(t) is not None else _pb), 4),
        "bloc": bloc_id.get(t, -1), "spec": _spec(t),
    } for t in tks), key=lambda x: -x["contrib"])

    return {
        "ok": True, "score": risk_score, "label": label, "verdict": verdict,
        "n_positions": len(tks), "eff_positions": round(eff_positions, 1),
        "eff_bets": round(eff_bets, 1), "avg_corr": round(avg_corr, 2) if avg_corr is not None else None,
        "hhi": round(hhi, 3), "largest": largest, "largest_w": round(w[largest], 3),
        "top5": round(top5, 3),
        "port_beta": round(port_beta, 2) if port_beta is not None else None,
        "beta_coverage": beta_coverage,
        # stress_10 is derived from port_beta, so it is None whenever beta is unknown (e.g. a
        # freshly re-synced book whose new names have no stored return history yet). It must
        # report as n/a like every other missing number — crashing here took the WHOLE risk read
        # offline on 2026-08-08 rather than degrading the one line it could not compute.
        "stress_10": round(stress_10, 1) if stress_10 is not None else None,
        "leverage": round(leverage, 2) if leverage is not None else None,
        "stress_10_equity": round(stress_10_equity, 1) if stress_10_equity is not None else None,
        "largest_w_equity": round(w[largest] * leverage, 3) if leverage is not None else None,
        "worst_day": round(worst_day * 100, 1) if worst_day is not None else None,
        "worst_week": round(worst_week * 100, 1) if worst_week is not None else None,
        "ann_vol": round(ann_vol * 100, 1) if ann_vol is not None else None,
        "spec_w": round(spec_w, 3), "opt_exp": round(opt_exp, 3) if opt_exp is not None else None,
        "rules": rules, "blocs": bloc_list, "holdings": rows,
    }


def _cli():
    import jarvis_mcp as J
    p = J._portfolio()
    holds = p.get("holdings", []) or []
    opts = p.get("options", []) or []
    total = (p.get("summary", {}) or {}).get("total_equity") or sum(h.get("market_value", 0) for h in holds)
    opt_val = sum(o.get("notional", 0) or 0 for o in opts)
    r = analyze(holds, total, opt_val)
    if not r.get("ok"):
        print(r.get("note")); return
    print(f"\n  RISK SCORE: {r['score']}/100  [{r['label']}]")
    print(f"  {r['verdict']}\n")
    print(f"  positions={r['n_positions']}  effective bets={r['eff_bets']}  avg corr={r['avg_corr']}  beta={r['port_beta']}")
    print(f"  largest={r['largest']} {r['largest_w']:.0%}  top5={r['top5']:.0%}  spec={r['spec_w']:.0%}")
    print(f"  stress SPY-10% -> {r['stress_10']}%   worst day={r['worst_day']}%  worst week={r['worst_week']}%  ann vol={r['ann_vol']}%\n")
    for rule in r["rules"]:
        mark = {"ok": "[ ok ]", "warn": "[WARN]", "alert": "[ !! ]", "na": "[ -- ]"}[rule["status"]]
        print(f"  {mark} {rule['label']:30} {rule['display']:>7}   {rule['note']}")
    print("\n  Correlated blocs (move together):")
    for b in r["blocs"]:
        if len(b["tickers"]) > 1:
            print(f"    {b['weight']:.0%}  {', '.join(b['tickers'])}")


if __name__ == "__main__":
    _cli()
