"""Inside the wreckage: what separates the 3x from the value trap?

Why (the owner, 2026-08-13): the first study established that big winners begin in drawdown — but in
that same bucket P(3x)=20% sat next to P(-50%)=21%. A screen that hands you a coin flip is not a
screen. THIS file asks the only question that matters: among stocks that already look identical
(cheap, fallen, hated), what was OBSERVABLE AT THE TIME that separated the ones that tripled from
the ones that halved?

TWO DESIGN DECISIONS THAT MAKE THIS DIFFERENT FROM THE FIRST STUDY

1. ORDER MATTERS, so outcomes are classified by WHICH CAME FIRST. A name that halves and then
   triples is not a winner for someone on margin — he is liquidated at the low and never sees
   the recovery. So:
       TRIPLE_FIRST  hit 3x before it ever hit -50%
       HALVE_FIRST   hit -50% first (whatever happened after)
       NEITHER       drifted
   Every previous number in this project used "ever tripled", which quietly credits recoveries
   nobody could have held through.

2. MATCHED COHORT. Every comparison happens INSIDE the deep-drawdown group. We are not asking
   "do fallen stocks do better" (answered) but "given two equally fallen stocks, what told them
   apart". This is the value-trap question stated precisely.

FEATURES — deliberately beyond our existing factor set, per his instruction not to stay inside it:
  price/structure : early recovery, base formation (higher low), how long it has been falling,
                    volatility, depth
  fundamentals    : FCF margin, FCF sign, gross margin LEVEL and TREND, revenue growth and its
                    ACCELERATION, operating leverage, profitability inflection (loss -> profit),
                    capex intensity
  Fundamentals come from SEC XBRL annual data (fundamental_history), matched point-in-time with a
  120-DAY REPORTING LAG so nothing is used before it could have been filed.

    python research_discriminators.py
"""
from __future__ import annotations

import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

from research_multibaggers import LOOKBACK, features, load_panel

ROOT = Path(__file__).resolve().parent
LIVE = ROOT / "cache" / "jarvis.db"

FORWARD = 36
STEP = 3
PRICE_FLOOR = 5.0
DEEP_DD = -0.32          # the deepest-quintile threshold from the first study
REPORT_LAG_DAYS = 120    # fiscal period end -> assume filed/known this many days later


# ── outcomes, with order ─────────────────────────────────────────────────────────────────────

def ordered_outcome(cs, i):
    """Which happened FIRST: a triple or a halving? Returns (label, months_to_event)."""
    p = cs[i]
    fwd = cs[i + 1:i + 1 + FORWARD]
    if len([x for x in fwd if x and x > 0]) < FORWARD - 3:
        return None, None
    for k, x in enumerate(fwd, start=1):
        if not x or x <= 0:
            continue
        if x / p >= 3.0:
            return "TRIPLE_FIRST", k
        if x / p <= 0.5:
            return "HALVE_FIRST", k
    return "NEITHER", None


# ── point-in-time fundamentals ───────────────────────────────────────────────────────────────

def load_fundamentals():
    """{ticker: [(known_from_date, row_dict), ...]} sorted, where known_from = fiscal_end + lag."""
    conn = sqlite3.connect(LIVE)
    conn.row_factory = sqlite3.Row
    out: dict = {}
    for r in conn.execute("SELECT ticker,fiscal_end,revenue,gross_profit,op_income,net_income,"
                          "cfo,capex FROM fundamental_history ORDER BY ticker,fiscal_end"):
        try:
            fe = date.fromisoformat(str(r["fiscal_end"])[:10])
        except Exception:
            continue
        known = (fe + timedelta(days=REPORT_LAG_DAYS)).isoformat()
        out.setdefault(r["ticker"], []).append((known, dict(r)))
    conn.close()
    return out


def fundamentals_at(hist, asof):
    """The two most recent annual reports KNOWABLE at `asof` (latest, prior)."""
    if not hist:
        return None, None
    avail = [row for known, row in hist if known <= asof]
    if not avail:
        return None, None
    return avail[-1], (avail[-2] if len(avail) > 1 else None)


def safe_div(a, b):
    try:
        if a is None or b is None or b == 0:
            return None
        return a / b
    except Exception:
        return None


def fundamental_features(cur, prev):
    if not cur or not cur.get("revenue"):
        return {}
    rev, gp = cur.get("revenue"), cur.get("gross_profit")
    cfo, capex = cur.get("cfo"), cur.get("capex")
    fcf = (cfo - abs(capex)) if (cfo is not None and capex is not None) else None
    f = {
        "fcf_margin":   safe_div(fcf, rev),
        "gross_margin": safe_div(gp, rev),
        "op_margin":    safe_div(cur.get("op_income"), rev),
        "capex_int":    safe_div(abs(capex) if capex is not None else None, rev),
        "profitable":   (1.0 if (cur.get("net_income") or 0) > 0 else 0.0),
    }
    if prev and prev.get("revenue"):
        prev_rev = prev["revenue"]
        f["rev_growth"] = safe_div(rev - prev_rev, abs(prev_rev))
        pg = safe_div(prev.get("gross_profit"), prev_rev)
        if pg is not None and f["gross_margin"] is not None:
            f["gm_trend"] = f["gross_margin"] - pg
        po = safe_div(prev.get("op_income"), prev_rev)
        if po is not None and f["op_margin"] is not None:
            f["om_trend"] = f["op_margin"] - po
        # operating leverage: op income growing faster than revenue is the inflection signature
        if prev.get("op_income") and cur.get("op_income") is not None and prev["op_income"] != 0:
            og = (cur["op_income"] - prev["op_income"]) / abs(prev["op_income"])
            if f.get("rev_growth") is not None:
                f["op_leverage"] = og - f["rev_growth"]
        f["turned_profit"] = 1.0 if ((cur.get("net_income") or 0) > 0
                                     and (prev.get("net_income") or 0) <= 0) else 0.0
    return {k: v for k, v in f.items() if v is not None}


# ── extra price-structure features the first study did not have ──────────────────────────────

def structure_features(cs, i):
    p = cs[i]
    w24 = [x for x in cs[max(0, i - 24):i + 1] if x and x > 0]
    w12 = [x for x in cs[max(0, i - 12):i + 1] if x and x > 0]
    w6 = [x for x in cs[max(0, i - 6):i + 1] if x and x > 0]
    if len(w24) < 20 or len(w12) < 11 or len(w6) < 5:
        return {}
    lo12, lo24 = min(w12), min(w24[:-12] or w24)
    out = {
        "ret_6m": (p / cs[i - 6] - 1) if cs[i - 6] else None,
        "ret_3m": (p / cs[i - 3] - 1) if cs[i - 3] else None,
        # base formation: is the recent low ABOVE the older low? (a higher low = it stopped falling)
        "higher_low": (lo12 / lo24 - 1) if lo24 else None,
    }
    # how many months since the 3-year high — a long decline vs a fresh one
    w36 = cs[max(0, i - LOOKBACK):i + 1]
    hi = max([x for x in w36 if x and x > 0], default=None)
    if hi:
        idxs = [k for k, x in enumerate(w36) if x == hi]
        out["months_since_high"] = float(len(w36) - 1 - idxs[-1])
    return {k: v for k, v in out.items() if v is not None}


# ── build ────────────────────────────────────────────────────────────────────────────────────

def build_cohort(series, funds, require_fundamentals=False):
    rows = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        hist = funds.get(tk)
        if require_fundamentals and not hist:
            continue
        for i in range(LOOKBACK, len(cs) - FORWARD, STEP):
            if not cs[i] or cs[i] < PRICE_FLOOR:
                continue
            f = features(cs, i)
            if f is None or f["dd_from_hi"] > DEEP_DD:
                continue                      # matched cohort: deeply fallen names only
            lab, _ = ordered_outcome(cs, i)
            if lab is None:
                continue
            rec = {"tk": tk, "date": ds[i], "label": lab, **f}
            rec.update(structure_features(cs, i))
            if hist:
                cur, prev = fundamentals_at(hist, ds[i])
                ff = fundamental_features(cur, prev)
                if require_fundamentals and not ff:
                    continue
                rec.update(ff)
            elif require_fundamentals:
                continue
            rows.append(rec)
    return rows


# ── report ───────────────────────────────────────────────────────────────────────────────────

def rate(g, lab):
    return sum(1 for o in g if o["label"] == lab) / len(g) if g else 0.0


def discriminate(cohort, key, label, buckets=4):
    have = [o for o in cohort if key in o and o[key] is not None]
    if len(have) < 400:
        print(f"  {label:<44} n={len(have):<6} too thin")
        return None
    have.sort(key=lambda o: o[key])
    n = len(have) // buckets
    print(f"\n  {label}   (n={len(have):,})")
    print(f"    {'bucket':<22}{'n':>7}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
    first = last = None
    for b in range(buckets):
        lo = b * n
        hi = (b + 1) * n if b < buckets - 1 else len(have)
        g = have[lo:hi]
        w, l = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
        rng = f"{g[0][key]:+.2f} to {g[-1][key]:+.2f}"
        print(f"    {rng:<22}{len(g):>7}{w*100:9.1f}%{l*100:11.1f}%{(w-l)*100:+7.1f}")
        if b == 0:
            first = (w, l)
        last = (w, l)
    spread = (last[0] - last[1]) - (first[0] - first[1])
    print(f"    {'':<22}{'':>7}{'':>10}{'edge swing':>12}{spread*100:+7.1f}")
    return spread


def main():
    series = load_panel()
    funds = load_fundamentals()

    print("=" * 84)
    print("0. THE COHORT — everything here is ALREADY deeply fallen and cheap-looking")
    print("=" * 84)
    price_cohort = build_cohort(series, funds, require_fundamentals=False)
    tot = len(price_cohort)
    w = rate(price_cohort, "TRIPLE_FIRST")
    l = rate(price_cohort, "HALVE_FIRST")
    nn = rate(price_cohort, "NEITHER")
    print(f"  {tot:,} observations · price >= ${PRICE_FLOOR:.0f} · at least "
          f"{abs(DEEP_DD)*100:.0f}% below the 3-year high")
    print(f"\n  tripled BEFORE halving   {w*100:5.1f}%")
    print(f"  halved BEFORE tripling   {l*100:5.1f}%   <-- the value trap, and the margin call")
    print(f"  neither, within 36m      {nn*100:5.1f}%")
    print(f"\n  NOTE how different this is from 'ever tripled' (20% in the first study). Ordering")
    print(f"  the events cuts the prize almost in half, because many 'winners' halved on the way.")

    print()
    print("=" * 84)
    print("1. PRICE AND STRUCTURE — does the chart alone separate them?")
    print("=" * 84)
    print("  'edge' = P(3x first) minus P(-50% first). Positive = the good side of the coin.")
    res = {}
    for key, lab in [("dd_from_hi", "DEPTH below the 3y high (deeper = ?)"),
                     ("ret_6m", "6-MONTH RETURN (has it already turned?)"),
                     ("ret_3m", "3-MONTH RETURN"),
                     ("higher_low", "HIGHER LOW — 12m low vs the older low (base formation)"),
                     ("months_since_high", "MONTHS SINCE THE HIGH (fresh fall vs long decline)"),
                     ("vol_12m", "VOLATILITY")]:
        s = discriminate(price_cohort, key, lab)
        if s is not None:
            res[lab] = s

    print()
    print("=" * 84)
    print("2. FUNDAMENTALS — the part a chart cannot see")
    print("=" * 84)
    fcohort = build_cohort(series, funds, require_fundamentals=True)
    if len(fcohort) < 400:
        print(f"  only {len(fcohort)} observations have point-in-time fundamentals — too thin.")
    else:
        fw, fl = rate(fcohort, "TRIPLE_FIRST"), rate(fcohort, "HALVE_FIRST")
        d = sorted(o["date"] for o in fcohort)
        print(f"  {len(fcohort):,} observations with SEC annual data knowable at the time")
        print(f"  ({d[0]} -> {d[-1]}, {REPORT_LAG_DAYS}-day reporting lag applied)")
        print(f"  cohort baseline: 3x-first {fw*100:.1f}% · -50%-first {fl*100:.1f}% "
              f"· edge {(fw-fl)*100:+.1f}")
        for key, lab in [("fcf_margin", "FREE CASH FLOW MARGIN (the literature's top pick)"),
                         ("gross_margin", "GROSS MARGIN LEVEL"),
                         ("gm_trend", "GROSS MARGIN TREND (year-over-year change)"),
                         ("op_margin", "OPERATING MARGIN LEVEL"),
                         ("om_trend", "OPERATING MARGIN TREND"),
                         ("rev_growth", "REVENUE GROWTH"),
                         ("op_leverage", "OPERATING LEVERAGE (op growth minus revenue growth)"),
                         ("capex_int", "CAPEX INTENSITY (capex / revenue)")]:
            s = discriminate(fcohort, key, lab)
            if s is not None:
                res[lab] = s

        for flag, lab in [("profitable", "PROFITABLE last reported year"),
                          ("turned_profit", "TURNED PROFITABLE (loss -> profit)")]:
            have = [o for o in fcohort if flag in o]
            if len(have) < 400:
                continue
            yes = [o for o in have if o[flag] >= 1.0]
            no = [o for o in have if o[flag] < 1.0]
            if len(yes) < 60 or len(no) < 60:
                continue
            print(f"\n  {lab}")
            print(f"    {'group':<22}{'n':>7}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
            for g, nm in ((no, "no"), (yes, "yes")):
                a, b = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
                print(f"    {nm:<22}{len(g):>7}{a*100:9.1f}%{b*100:11.1f}%{(a-b)*100:+7.1f}")

    print()
    print("=" * 84)
    print("3. RANKED — which single signals actually move the edge")
    print("=" * 84)
    print("  'swing' = how much the edge improves from the worst bucket to the best.")
    for lab, s in sorted(res.items(), key=lambda kv: -abs(kv[1])):
        print(f"    {s*100:+7.1f}   {lab}")

    print()
    print("=" * 84)
    print("4. COMBINATIONS — does stacking the survivors compound or collapse?")
    print("=" * 84)
    if len(fcohort) >= 400:
        base_w, base_l = rate(fcohort, "TRIPLE_FIRST"), rate(fcohort, "HALVE_FIRST")
        med = {k: statistics.median([o[k] for o in fcohort if k in o])
               for k in ("fcf_margin", "gross_margin", "rev_growth", "op_leverage", "gm_trend")}
        combos = {
            "positive FCF": lambda o: o.get("fcf_margin", -9) > 0,
            "positive FCF + above-median gross margin":
                lambda o: o.get("fcf_margin", -9) > 0 and o.get("gross_margin", -9) > med["gross_margin"],
            "positive FCF + revenue growing":
                lambda o: o.get("fcf_margin", -9) > 0 and o.get("rev_growth", -9) > 0,
            "positive FCF + margin trend improving":
                lambda o: o.get("fcf_margin", -9) > 0 and o.get("gm_trend", -9) > 0,
            "FCF + growth + improving margin (all three)":
                lambda o: (o.get("fcf_margin", -9) > 0 and o.get("rev_growth", -9) > 0
                           and o.get("gm_trend", -9) > 0),
            "NEGATIVE FCF (the burn) — the trap check":
                lambda o: o.get("fcf_margin", 9) < 0,
            "negative FCF + revenue shrinking":
                lambda o: o.get("fcf_margin", 9) < 0 and o.get("rev_growth", 9) < 0,
        }
        print(f"    {'filter':<46}{'n':>7}{'3x first':>10}{'-50% first':>12}{'edge':>8}")
        print(f"    {'(cohort baseline)':<46}{len(fcohort):>7}{base_w*100:9.1f}%"
              f"{base_l*100:11.1f}%{(base_w-base_l)*100:+7.1f}")
        for nm, fn in combos.items():
            g = [o for o in fcohort if fn(o)]
            if len(g) < 120:
                print(f"    {nm:<46}{len(g):>7}   too thin")
                continue
            a, b = rate(g, "TRIPLE_FIRST"), rate(g, "HALVE_FIRST")
            print(f"    {nm:<46}{len(g):>7}{a*100:9.1f}%{b*100:11.1f}%{(a-b)*100:+7.1f}")

    print()
    print("  CAVEATS: survivorship still inflates the win side and deflates the loss side, and it")
    print("  bites hardest in exactly this cohort. Fundamental sample is ~2019-2023 only (SEC XBRL")
    print("  history depth), i.e. ONE regime. Annual data, so within-year inflections are invisible.")


if __name__ == "__main__":
    main()
