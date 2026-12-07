"""
portfolio_builder.py — turn the pile of graded names into an actual PORTFOLIO.

Conviction-ANCHORED, not screen-anchored. It reshapes the owner's OWN book (the names he
researched and believes) into a version that can outperform while staying solvent — it does
NOT dump his thesis for a pile of unresearched high-grade names (that would violate Rule Zero).

What it does:
  • Anchors on his holdings + his researched BUY calls (never auto-buys un-researched names).
  • Consolidates redundancy — within each correlated bloc (theme) it keeps only the best
    1–2 by conviction, so 4 memory names / 5 power names / 2 neoclouds collapse to the winners.
  • Themes-first but survivable — his lead theme can be his biggest bet, capped where a crash
    won't kill him (MAX_THEME), with the rest as independent ballast.
  • Sized so nothing sinks him — max ~12% per name; conviction-weighted (grade + his call).
  • Regime-scaled cash — never all-in; cash sleeve set by the regime (stay-in-market).
  • Separately SUGGESTS (does not buy) a few researched diversifier ideas to run /jarvis on.

Output: the reshaped target book (keep/sizes), EXIT list (redundant/weak), research-these
ideas, and before→after risk stats. Run: python portfolio_builder.py
"""
import sys
import logging
from pathlib import Path

import numpy as np

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from database import get_conn, get_latest_score_date
from risk_engine import _returns, _betas, _pair_corr
import jarvis_mcp as J

log = logging.getLogger(__name__)

MAX_NAME = 0.12          # no single position over 12% of the book
MAX_THEME = 0.40         # lead theme can be the biggest bet, but capped to survive a crash
KEEP_PER_THEME = 2       # consolidate: keep at most the best 2 names per correlated bloc
CORR_T = 0.55            # correlation that counts as "same theme / not an independent bet"


def _scores():
    d = get_latest_score_date()
    out = {}
    with get_conn() as c:
        for r in c.execute("SELECT ticker, composite, sector FROM factor_scores WHERE date=?", (d,)):
            out[r["ticker"]] = {"grade": r["composite"], "sector": r["sector"] or "—"}
    return out


def _blocs(tickers, rets):
    """Correlated blocs. Delegates to blocs.theme_blocs (2026-07-29).

    The old implementation here linked names on FULL-SAMPLE daily correlation >= 0.55 and that
    missed the case that mattered: the frozen Model Book's SITM+MU+SMTC were 26% of the book and
    produced -5.00% of its -5.05% loss, yet MU scored as an independent bet because its full-sample
    correlation to the other two was 0.42/0.49. blocs.py adds a deterministic sub-industry union
    (all three are literally "Semiconductors") plus SPY-down-day correlation, which is the only
    co-movement that can force a margin sale. Falls back to the old logic if that import fails, so
    a builder run can never die on this.
    """
    try:
        import blocs as _B
        groups, _info = _B.theme_blocs(tickers, rets, _returns("SPY"))
        return groups
    except Exception as e:
        log.warning("blocs.theme_blocs unavailable (%s) — legacy full-sample correlation", e)
    parent = {t: t for t in tickers}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    for i, a in enumerate(tickers):
        for b in tickers[i + 1:]:
            c = _pair_corr(rets.get(a, {}), rets.get(b, {}))
            if c is not None and c >= CORR_T:
                parent[find(a)] = find(b)
    groups = {}
    for t in tickers:
        groups.setdefault(find(t), []).append(t)
    return list(groups.values())


def construct():
    port = J._portfolio()
    holds = {h["ticker"]: (h.get("market_value") or 0) for h in port.get("holdings", []) if h.get("ticker")}
    total = (port.get("summary", {}) or {}).get("total_equity") or sum(holds.values()) or 0
    if not total:
        return {"ok": False, "note": "No portfolio/capital found."}

    try:
        import regime_engine
        reg = regime_engine.regime_summary()
        inv = (reg.get("equity_pct") or 85) / 100.0
        regime_label = reg.get("label", "—")
    except Exception:
        inv, regime_label = 0.85, "—"
    try:
        import verdicts as V
        vmap = V.all_verdicts()
    except Exception:
        vmap = {}

    scores = _scores()
    exits_called = {t for t, v in vmap.items() if v.get("call") == "EXIT"}
    buys_called = {t for t, v in vmap.items() if v.get("call") == "BUY"}

    # CONVICTION POOL = his holdings + his researched BUY calls (never the raw screen)
    pool = (set(holds) | buys_called) - exits_called
    pool = [t for t in pool if t in scores]
    rets = {t: _returns(t) for t in pool}
    betas = _betas(pool)

    def conv(t):
        v = vmap.get(t, {})
        boost = {"BUY": 8, "HOLD": 4}.get(v.get("call"), 0) + {"high": 4, "med": 2}.get(v.get("conviction"), 0)
        return (scores[t]["grade"] or 50) + boost

    blocs = _blocs(pool, rets)
    bloc_of = {t: i for i, g in enumerate(blocs) for t in g}

    # CONSOLIDATE: within each theme keep the best KEEP_PER_THEME by conviction; rest -> exit
    keep, drop_redundant = [], []
    for g in blocs:
        ranked = sorted(g, key=lambda t: -conv(t))
        keep += ranked[:KEEP_PER_THEME]
        drop_redundant += ranked[KEEP_PER_THEME:]

    # WEIGHT by conviction, cap per name, cap per theme, scale to regime equity%
    raw = {t: max(conv(t) - 45, 3.0) for t in keep}
    s = sum(raw.values()) or 1
    w = {t: raw[t] / s for t in keep}
    for _ in range(15):
        # name cap
        over = {k: v for k, v in w.items() if v > MAX_NAME + 1e-9}
        # theme cap
        theme_tot = {}
        for t in keep:
            theme_tot[bloc_of[t]] = theme_tot.get(bloc_of[t], 0) + w[t]
        over_theme = [b for b, v in theme_tot.items() if v > MAX_THEME + 1e-9]
        if not over and not over_theme:
            break
        for k in over:
            w[k] = MAX_NAME
        for b in over_theme:
            names = [t for t in keep if bloc_of[t] == b]
            scale = MAX_THEME / theme_tot[b]
            for t in names:
                w[t] *= scale
        tot = sum(w.values()) or 1
        w = {k: v / tot for k, v in w.items()}
    target = {t: round(w[t] * inv, 4) for t in keep}

    _kb = [t for t in target if betas.get(t) is not None]   # measure beta over known only
    _cw = sum(target[t] for t in _kb) or 1.0
    port_beta = sum(target[t] * betas[t] for t in _kb) / _cw
    n_themes = len({bloc_of[t] for t in keep})
    top_theme = max((sum(target[t] for t in keep if bloc_of[t] == b) for b in {bloc_of[t] for t in keep}), default=0)

    # RESEARCH IDEAS (suggest, don't buy): top-grade names UNcorrelated with his kept book
    held_rets = [rets[t] for t in keep]
    ideas = []
    d = get_latest_score_date()
    with get_conn() as c:
        cand = [r["ticker"] for r in c.execute(
            "SELECT ticker FROM factor_scores WHERE date=? AND composite>=72 ORDER BY composite DESC LIMIT 60", (d,))]
    for t in cand:
        if t in pool or t in holds:
            continue
        tr = _returns(t)
        if max((_pair_corr(tr, hr) or 0) for hr in held_rets) < 0.45:  # genuinely independent
            ideas.append({"ticker": t, "grade": round(scores[t]["grade"], 1), "sector": scores[t]["sector"]})
        if len(ideas) >= 5:
            break

    # DELTA
    keeps_held = [{"ticker": t, "weight": target[t], "grade": round(scores[t]["grade"], 1),
                   "beta": (round(betas[t], 2) if betas.get(t) is not None else None), "theme": bloc_of[t]} for t in keep if t in holds]
    buys_new = [{"ticker": t, "weight": target[t], "dollars": round(target[t] * total),
                 "grade": round(scores[t]["grade"], 1)} for t in keep if t not in holds]
    exits = []
    for t in holds:
        if t not in target:
            why = "your EXIT call" if t in exits_called else "redundant in its theme" if t in drop_redundant else "not in target"
            exits.append({"ticker": t, "dollars": round(holds[t]), "why": why})

    try:
        import risk_engine
        cur = risk_engine.analyze(port.get("holdings", []), total)
    except Exception:
        cur = {}

    return {
        "ok": True, "regime": regime_label, "capital": round(total),
        "equity_pct": round(inv * 100), "cash_pct": round((1 - inv) * 100),
        "keeps": sorted(keeps_held, key=lambda x: -x["weight"]),
        "buys": sorted(buys_new, key=lambda x: -x["weight"]),
        "exits": sorted(exits, key=lambda x: -x["dollars"]),
        "ideas": ideas, "n_names": len(keep), "n_themes": n_themes,
        "port_beta": round(port_beta, 2), "top_theme_pct": round(top_theme * 100),
        "before": {"n_names": len(holds), "eff_bets": cur.get("eff_bets"),
                   "beta": cur.get("port_beta"), "risk_score": cur.get("score")},
    }


def _apply_caps(w, bloc_of, max_name, max_theme):
    for _ in range(15):
        over = {k: v for k, v in w.items() if v > max_name + 1e-9}
        theme_tot = {}
        for t in w:
            theme_tot[bloc_of[t]] = theme_tot.get(bloc_of[t], 0) + w[t]
        over_theme = [b for b, v in theme_tot.items() if v > max_theme + 1e-9]
        if not over and not over_theme:
            break
        for k in over:
            w[k] = max_name
        for b in over_theme:
            scale = max_theme / theme_tot[b]
            for t in [x for x in w if bloc_of[x] == b]:
                w[t] *= scale
        s = sum(w.values()) or 1
        w = {k: v / s for k, v in w.items()}
    return w


# risk-tolerance profiles — knobs that define the model book's character.
#
# max_theme TIGHTENED 2026-07-29 (was .40/.28/.20). Measured reason, not caution for its own sake:
# the frozen Model Book held 26% in semis and that sleeve produced -5.00% of its -5.05% total loss
# in 19 days while the other 64% of the book netted -0.05%. Under the old .40 cap that book was
# COMPLIANT. A cap a losing book passes is not a cap. .25 would have blocked it; per_theme drops to
# 2 so a theme can't reach the cap via a third ticket either.
PROFILES = {
    "aggressive": {"names": 11, "max_name": 0.14, "max_theme": 0.25, "per_theme": 2, "min_grade": 65, "min_inv": 0.90, "asym_floor": 3},
    "balanced":   {"names": 14, "max_name": 0.10, "max_theme": 0.20, "per_theme": 2, "min_grade": 60, "min_inv": 0.0, "asym_floor": 2},
    "defensive":  {"names": 17, "max_name": 0.08, "max_theme": 0.15, "per_theme": 2, "min_grade": 58, "min_inv": 0.0, "asym_floor": 1},
}


def model_portfolio(profile="aggressive"):
    """Build a FRESH model book from scratch (ignores current holdings) — a candidate slate
    to pick & research, drawn from the wide graded pool + the themes library, diversified
    across independent themes, tuned to the chosen risk profile."""
    p = PROFILES.get(profile, PROFILES["aggressive"])
    scores = _scores()
    if not scores:
        return {"ok": False, "note": "No scores — run a refresh."}
    try:
        import regime_engine
        reg = regime_engine.regime_summary()
        inv = max((reg.get("equity_pct") or 90) / 100.0, p["min_inv"])
        regime_label = reg.get("label", "—")
    except Exception:
        inv, regime_label = max(0.90, p["min_inv"]), "—"
    try:
        import themes_lib
        theme_tks = set(themes_lib.all_tickers())
    except Exception:
        theme_tks = set()
    try:
        held = {h["ticker"] for h in J._portfolio().get("holdings", []) if h.get("ticker")}
    except Exception:
        held = set()

    try:
        import verdicts as V
        avoid = {t for t, v in V.all_verdicts().items() if v.get("call") == "AVOID"}
    except Exception:
        avoid = set()
    ranked = sorted([t for t, s in scores.items() if s["grade"] is not None and t not in avoid],
                    key=lambda t: -scores[t]["grade"])
    pool = [t for t in ranked if scores[t]["grade"] >= p["min_grade"]][:80]
    for t in theme_tks:
        if t in scores and t not in pool and t not in avoid:
            pool.append(t)
    rets = {t: _returns(t) for t in pool}
    betas = _betas(pool)

    def conv(t):
        return (scores[t]["grade"] or 50) + (5 if t in theme_tks else 0)   # tilt to asymmetric themes

    blocs = _blocs(pool, rets)
    bloc_of = {t: i for i, g in enumerate(blocs) for t in g}
    by_bloc = {}
    for t in pool:
        by_bloc.setdefault(bloc_of[t], []).append(t)
    cands = []
    for b, names in by_bloc.items():
        cands += sorted(names, key=lambda t: -conv(t))[:p["per_theme"]]
    cands = sorted(cands, key=lambda t: -conv(t))[:p["names"]]

    # guarantee themes-library (asymmetric early-stage) representation — his edge
    floor = p.get("asym_floor", 0)
    in_asym = [t for t in cands if t in theme_tks]
    if floor and len(in_asym) < floor:
        # prefer NON-held themes-library names — the genuinely new early-stage bets
        fresh_asym = (theme_tks & set(pool)) - held
        extra = [t for t in sorted(fresh_asym, key=lambda t: -conv(t)) if t not in cands][:floor - len(in_asym)]
        weak_non_asym = [t for t in sorted(cands, key=conv) if t not in theme_tks]
        for i, a in enumerate(extra):
            if i < len(weak_non_asym):
                cands[cands.index(weak_non_asym[i])] = a

    raw = {t: max(conv(t) - 50, 3.0) for t in cands}
    s = sum(raw.values()) or 1
    w = _apply_caps({t: raw[t] / s for t in cands}, bloc_of, p["max_name"], p["max_theme"])
    target = {t: round(w[t] * inv, 4) for t in cands}
    _kb = [t for t in target if betas.get(t) is not None]
    _cw = sum(target[t] for t in _kb) or 1.0
    beta = sum(target[t] * betas[t] for t in _kb) / _cw
    rows = sorted(({"ticker": t, "weight": target[t], "grade": round(scores[t]["grade"], 1),
                    "beta": (round(betas[t], 2) if betas.get(t) is not None else None), "sector": scores[t]["sector"],
                    "theme": bloc_of[t], "held": t in held, "asym": t in theme_tks} for t in cands),
                  key=lambda x: -x["weight"])
    # Theme-concentration read on the FINAL slate, using the same detector and cap the freeze gate
    # applies. Reported even when it passes, so the Build tab can show "this is N real bets" rather
    # than leaving him to count tickers and assume they're independent.
    conc = None
    try:
        import blocs as _B
        _bl, _info = _B.theme_blocs(cands, rets, _returns("SPY"))
        conc = _B.concentration(target, _bl, p["max_theme"], _info)
        conc["mechanisms"] = _info["mechanisms"]
        conc["text"] = _B.to_text(conc)
    except Exception as e:
        log.warning("model_portfolio: concentration read unavailable (%s)", e)

    return {"ok": True, "profile": profile, "regime": regime_label,
            "equity_pct": round(inv * 100), "cash_pct": round((1 - inv) * 100),
            "names": len(cands), "n_themes": len({bloc_of[t] for t in cands}),
            "beta": round(beta, 2), "rows": rows, "concentration": conc,
            "n_held": sum(1 for r in rows if r["held"]), "n_asym": sum(1 for r in rows if r["asym"])}


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if len(sys.argv) > 1 and sys.argv[1] == "model":
        prof = sys.argv[2] if len(sys.argv) > 2 else "aggressive"
        r = model_portfolio(prof)
        if not r.get("ok"):
            print(r.get("note")); return
        print(f"\n  MODEL PORTFOLIO ({r['profile']}) · regime {r['regime']} · {r['equity_pct']}% invested / {r['cash_pct']}% cash")
        print(f"  {r['names']} names · {r['n_themes']} independent themes · est beta {r['beta']} · "
              f"{r['n_held']} you already own · {r['n_asym']} from your themes library")
        print(f"  (a candidate slate — pick what you believe, run /jarvis before buying)\n")
        for x in r["rows"]:
            tags = ("OWN " if x["held"] else "    ") + ("ASYM" if x["asym"] else "    ")
            print(f"    {tags} {x['ticker']:6} {x['weight']*100:4.1f}%  grade {x['grade']:.0f}  beta {x['beta']:.2f}  {x['sector'][:22]:22} theme#{x['theme']}")
        return
    r = construct()
    if not r.get("ok"):
        print(r.get("note")); return
    b = r["before"]
    print(f"\n  TARGET BOOK  ·  regime {r['regime']}  ·  ${r['capital']:,}  ·  {r['equity_pct']}% invested / {r['cash_pct']}% cash")
    print(f"  {r['n_names']} names · {r['n_themes']} independent themes · est beta {r['port_beta']} · biggest theme {r['top_theme_pct']}%")
    print(f"  NOW: {b['n_names']} names · ~{b['eff_bets']} independent bets · beta {b['beta']} · risk {b['risk_score']}/100\n")
    print("  KEEP (your conviction, sized):")
    for x in r["keeps"]:
        print(f"    {x['ticker']:6} {x['weight']*100:4.1f}%  grade {x['grade']:.0f}  beta {x['beta']:.2f}  theme#{x['theme']}")
    if r["buys"]:
        print("  ADD (your researched BUY calls):")
        for x in r["buys"]:
            print(f"    {x['ticker']:6} {x['weight']*100:4.1f}%  ≈ ${x['dollars']:,}")
    print("\n  EXIT (frees cash to consolidate):")
    for x in r["exits"]:
        print(f"    {x['ticker']:6} ${x['dollars']:,}  — {x['why']}")
    if r["ideas"]:
        print("\n  RESEARCH to diversify (run /jarvis FIRST — do not buy blind):")
        for x in r["ideas"]:
            print(f"    {x['ticker']:6} grade {x['grade']}  {x['sector']}")


if __name__ == "__main__":
    main()
