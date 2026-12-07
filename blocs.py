"""
blocs.py — "how many bets is this REALLY?" — the shared correlated-bloc detector.

WHY THIS EXISTS (2026-07-29). The Jarvis Model Book froze on 2026-07-10 with SITM 9% + MU 9% +
SMTC 8% = 26% in semiconductors. Nineteen days later those three names contributed **-5.00% of the
book's -5.05% total loss**; the other seven names netted -0.05%. One bet, three tickers, the entire
drawdown — the same shape as the July 2026 selloff of mid-2026.

The guardrail was already there and it CLEARED the book. `portfolio_builder._blocs` links two names
when their full-sample daily return correlation >= 0.55. Measured on the actual snapshot:

    SITM-SMTC  0.655  -> linked      (17% bloc)
    MU-SMTC    0.492  -> NOT linked
    MU-SITM    0.420  -> NOT linked  => MU counted as an INDEPENDENT BET at 9%

So the third leg of the same semis trade was scored as diversification. Two root causes:

  1. FULL-SAMPLE CORRELATION IS THE WRONG STATISTIC. It averages calm days (where sector names
     drift apart on idiosyncratic news) with crash days (where they move as one). Survival only
     cares about the second kind. Measured on the same data: MU-SMTC rises 0.492 -> 0.581 when
     restricted to SPY-down days. That reclassification alone would have chained
     MU-SMTC (0.581) - SMTC-SITM (0.573) into a single 26% bloc and caught it.
  2. BUT 0.581 CLEARS 0.55 BY 0.03. Betting the whole guardrail on a hair-width margin in a noisy
     estimate is not a guardrail. Correlation cannot be the only mechanism.

THE FIX — two independent mechanisms, either one sufficient (union of both):

  A. SUB-INDUSTRY UNION (deterministic, no estimation). `universe.sub_industry` is populated for
     all 1,506 names and is exactly the right granularity: SITM/MU/SMTC/NVDA are all literally
     "Semiconductors". Same sub-industry = same bet, full stop, whatever the correlation says.
     This alone catches the failure above and cannot drift with the sample.
  B. DOWN-DAY CORRELATION (data-driven, catches what labels miss). Cross-sector links that no
     industry taxonomy expresses — an "AI-adjacent" utility, a payments name that trades as
     high-beta tech. Uses SPY-down days only, because co-movement in a falling tape is the only
     co-movement that can force a margin sale. Applied BOTH between individual names AND between
     whole sub-industry groups (median pairwise), so the semis complex and semi-cap-equipment
     merge on evidence rather than on a hardcoded list that would rot.

There is deliberately NO hand-written "these industries are related" table. Every merge here is
either a label match or a measured correlation, so the detector stays honest as data changes.

Used by: portfolio_builder (model slate construction), model_track (the freeze gate), Build tab.
"""
from __future__ import annotations

import logging
import statistics
from bisect import bisect_left

log = logging.getLogger(__name__)

# Correlation on SPY-DOWN days only. Lower than the old 0.55 full-sample threshold on purpose:
# restricting to down days both raises the correlations that matter and removes the calm-day noise
# that was diluting them, so the same strictness needs a lower number.
DOWN_CORR_T = 0.50
GROUP_CORR_T = 0.45          # merging two whole sub-industry groups — median pairwise
MIN_OVERLAP = 40             # fewer shared down-days than this = no opinion, never a fake link

# A "theme" over this share of the book is one bad week away from deciding the whole year.
MAX_THEME_DEFAULT = 0.25


def _load_sub_industry(tickers):
    from database import get_conn
    out = {}
    try:
        with get_conn() as c:
            qs = ",".join("?" * len(tickers))
            for r in c.execute(f"SELECT ticker, sub_industry, sector FROM universe "
                               f"WHERE ticker IN ({qs})", list(tickers)):
                si = (r["sub_industry"] or "").strip()
                # Fall back to sector, then to a per-ticker unique key. NEVER a shared "" bucket:
                # that would silently fuse every unknown name into one giant phantom bloc.
                out[r["ticker"]] = si or (r["sector"] or "").strip() or f"?{r['ticker']}"
    except Exception as e:
        log.warning("blocs: sub_industry lookup failed (%s) — falling back to correlation only", e)
    for t in tickers:
        out.setdefault(t, f"?{t}")
    return out


def down_days(spy_rets, limit=None):
    """The set of dates SPY fell. `spy_rets` is {date: return} as produced by _returns()."""
    d = {dt for dt, r in (spy_rets or {}).items() if r is not None and r < 0}
    if limit and len(d) > limit:
        d = set(sorted(d)[-limit:])
    return d


def corr(a, b, keys=None):
    """Pearson correlation of two {date: return} maps, optionally restricted to `keys`.
    Returns None on insufficient overlap — never 0.0, which would read as 'independent'."""
    ks = set(a) & set(b)
    if keys is not None:
        ks &= keys
    if len(ks) < MIN_OVERLAP:
        return None
    ks = sorted(ks)
    x = [a[k] for k in ks]
    y = [b[k] for k in ks]
    mx, my = statistics.mean(x), statistics.mean(y)
    sx = sum((v - mx) ** 2 for v in x) ** 0.5
    sy = sum((v - my) ** 2 for v in y) ** 0.5
    if sx <= 0 or sy <= 0:
        return None
    return sum((u - mx) * (v - my) for u, v in zip(x, y)) / (sx * sy)


class _UF:
    def __init__(self, items):
        self.p = {i: i for i in items}

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb

    def groups(self):
        g = {}
        for i in self.p:
            g.setdefault(self.find(i), []).append(i)
        return [sorted(v) for v in g.values()]


def theme_blocs(tickers, rets, spy_rets=None, *, explain=False):
    """Group `tickers` into blocs that move as one thing.

    rets     : {ticker: {date: return}}
    spy_rets : {date: return} for SPY. Without it, down-day correlation is skipped and only the
               sub-industry union applies (still catches the semis case) — degraded, not silent:
               the returned `mechanisms` says so.

    Returns (blocs, info) where blocs is a list of ticker lists and info explains each link.
    """
    tickers = [t for t in dict.fromkeys(tickers)]
    if not tickers:
        return [], {"mechanisms": [], "links": []}
    sub = _load_sub_industry(tickers)
    uf = _UF(tickers)
    links, mechs = [], []

    # --- A. sub-industry union (deterministic) ---
    by_si = {}
    for t in tickers:
        by_si.setdefault(sub[t], []).append(t)
    for si, names in by_si.items():
        if len(names) > 1 and not si.startswith("?"):
            for t in names[1:]:
                uf.union(names[0], t)
            links.append({"kind": "sub_industry", "detail": si, "tickers": sorted(names)})
    mechs.append("sub-industry label match")

    # --- B. down-day correlation (measured) ---
    dd = down_days(spy_rets) if spy_rets else set()
    if len(dd) >= MIN_OVERLAP:
        mechs.append(f"SPY-down-day correlation >= {DOWN_CORR_T:.2f} ({len(dd)} down days)")
        for i, a in enumerate(tickers):
            for b in tickers[i + 1:]:
                if uf.find(a) == uf.find(b):
                    continue
                c = corr(rets.get(a, {}), rets.get(b, {}), dd)
                if c is not None and c >= DOWN_CORR_T:
                    uf.union(a, b)
                    links.append({"kind": "down_corr", "detail": f"{c:.2f}", "tickers": [a, b]})
        # group-level merge: two whole blocs whose members co-move in a falling tape
        for _ in range(4):
            gs = uf.groups()
            merged = False
            for i, ga in enumerate(gs):
                for gb in gs[i + 1:]:
                    cs = [c for c in (corr(rets.get(x, {}), rets.get(y, {}), dd)
                                      for x in ga for y in gb) if c is not None]
                    if len(cs) >= 2 and statistics.median(cs) >= GROUP_CORR_T:
                        uf.union(ga[0], gb[0])
                        links.append({"kind": "group_corr", "detail": f"{statistics.median(cs):.2f}",
                                      "tickers": sorted(ga + gb)})
                        merged = True
                        break
                if merged:
                    break
            if not merged:
                break
    else:
        mechs.append("down-day correlation SKIPPED (insufficient SPY history) — labels only")

    blocs = uf.groups()
    # name each bloc by the sub-industry holding the most of its members
    named = []
    for g in blocs:
        counts = {}
        for t in g:
            s = sub[t]
            counts[s] = counts.get(s, 0) + 1
        label = max(counts, key=lambda k: (counts[k], k))
        named.append({"tickers": g, "label": ("mixed" if label.startswith("?") else label)})
    info = {"mechanisms": mechs, "links": links, "named": named, "sub_industry": sub}
    return blocs, info


def concentration(weights, blocs, max_theme=MAX_THEME_DEFAULT, info=None):
    """Score a candidate book's theme concentration.

    weights : {ticker: weight} (fractions of the whole book, cash excluded from the sum)
    Returns a dict with per-bloc weights, the worst offender, and a pass/fail verdict.
    `ok=False` means this book is one theme wearing several tickers.
    """
    label_of = {}
    for b in (info or {}).get("named", []):
        for t in b["tickers"]:
            label_of[t] = b["label"]
    rows = []
    for g in blocs:
        w = sum(weights.get(t, 0.0) for t in g)
        if w <= 0:
            continue
        rows.append({"tickers": sorted(g), "weight": round(w, 4),
                     "label": label_of.get(g[0], "mixed"), "n": len(g)})
    rows.sort(key=lambda r: -r["weight"])
    invested = sum(weights.values()) or 1.0
    breaches = [r for r in rows if r["weight"] > max_theme + 1e-9]
    # effective independent bets on BLOC weights (Herfindahl) — "1.0" would mean one bet.
    eff = (1.0 / sum((r["weight"] / invested) ** 2 for r in rows)) if rows else 0.0
    return {
        "ok": not breaches,
        "max_theme": max_theme,
        "blocs": rows,
        "breaches": breaches,
        "top_weight": rows[0]["weight"] if rows else 0.0,
        "top_label": rows[0]["label"] if rows else None,
        "n_blocs": len(rows),
        "eff_bets": round(eff, 2),
        "invested": round(invested, 4),
    }


def report(weights, rets, spy_rets=None, max_theme=MAX_THEME_DEFAULT):
    """One-call convenience: blocs + concentration verdict for a {ticker: weight} book."""
    blocs, info = theme_blocs(list(weights), rets, spy_rets)
    c = concentration(weights, blocs, max_theme, info)
    c["mechanisms"] = info["mechanisms"]
    return c


def to_text(c, width=78):
    """Plain-English read — the 'so what', not the statistic."""
    L = []
    top = c.get("top_weight") or 0
    L.append(f"{c['n_blocs']} independent bet(s) across {sum(b['n'] for b in c['blocs'])} names "
             f"· effective bets {c['eff_bets']}")
    for b in c["blocs"][:6]:
        flag = "  <-- OVER CAP" if b["weight"] > c["max_theme"] + 1e-9 else ""
        L.append(f"   {b['weight']*100:5.1f}%  {b['label'][:34]:34s} {', '.join(b['tickers'])}{flag}")
    if c["ok"]:
        L.append(f"PASS — biggest single bet {top*100:.1f}% (cap {c['max_theme']*100:.0f}%).")
    else:
        w = c["breaches"][0]
        L.append(f"FAIL — '{w['label']}' is {w['weight']*100:.1f}% of the book in "
                 f"{w['n']} ticker(s) (cap {c['max_theme']*100:.0f}%). That is ONE bet, not {w['n']}. "
                 f"A bad week in it decides the whole book.")
    return "\n".join(L)


def _cli():
    """python blocs.py            -> grade the CURRENT frozen Model Book
       python blocs.py A B C ...  -> grade an equal-weight candidate list"""
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import portfolio_builder as PB
    args = [a.upper() for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        weights = {t: 1.0 / len(args) for t in args}
        title = f"equal-weight candidate ({len(args)} names)"
    else:
        import model_track as MT
        snap = MT.load_snapshot()
        if not snap:
            print("No frozen Model Book. Pass tickers instead: python blocs.py NVDA MU ...")
            return
        weights = {p["ticker"]: p["weight"] for p in snap["positions"]}
        title = f"frozen Model Book '{snap['model_id']}' ({snap['date']})"
    rets = {t: PB._returns(t) for t in weights}
    c = report(weights, rets, PB._returns("SPY"))
    print(f"{title}\nmechanisms: {' + '.join(c['mechanisms'])}\n")
    print(to_text(c))


if __name__ == "__main__":
    _cli()
