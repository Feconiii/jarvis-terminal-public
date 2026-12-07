"""Stress-test the multibagger finding, replay the names he named, then screen today.

Companion to research_multibaggers.py, which found (133,230 quarterly observations, 1,474
tickers, 1965-2023) that depth below the 3-year high is the strongest single precursor of a 3x:
20.0% vs a 9.0% base rate, and 4.3x the odds of a name sitting AT its high. Before believing it:

  1. PENNY ARTEFACT. A $2 stock reaching $6 is a "3x". Deep-drawdown names are cheap names, so
     the whole finding could be nominal-price arithmetic. Re-run with a price floor.
  2. SURVIVORSHIP, CONCENTRATED. The panel holds tickers alive TODAY. Delisting happens mostly
     in the deep-drawdown bucket, so that bucket is the MOST inflated one in the table. This
     cannot be fixed with the data we have — it can only be stated, and it is stated loudly.
  3. THE ERA TEST. Momentum-as-multibagger-precursor stopped working after 2020; drawdown did
     not. Check whether that survives the price floor too.

Then: where were MU / NBIS / SNDK / CRWV / NVDA standing before their runs (his "go back in
time" question), and which names sit in that setup RIGHT NOW.

    python research_multibaggers_apply.py
"""
from __future__ import annotations

import sqlite3
import statistics
from pathlib import Path

from research_multibaggers import (FORWARD, LOOKBACK, STEP, features, load_panel, outcomes, pct)

ROOT = Path(__file__).resolve().parent
LIVE = ROOT / "cache" / "jarvis.db"
PRICE_FLOOR = 5.0


def build(series, price_floor=0.0):
    obs = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY":
            continue
        for i in range(LOOKBACK, len(cs) - FORWARD, STEP):
            if cs[i] is None or cs[i] < price_floor:
                continue
            f = features(cs, i)
            if f is None:
                continue
            o = outcomes(cs, i)
            if o is None:
                continue
            obs.append({"tk": tk, "date": ds[i], **f, **o})
    return obs


def dd_split(obs, label):
    if len(obs) < 500:
        print(f"  {label:<34} too thin ({len(obs)})")
        return
    base3 = sum(1 for o in obs if o["peak_3x"]) / len(obs)
    baseh = sum(1 for o in obs if o["halved"]) / len(obs)
    s = sorted(obs, key=lambda o: o["dd_from_hi"])
    n = len(s) // 5
    deep, high = s[:n], s[-n:]
    d3 = sum(1 for o in deep if o["peak_3x"]) / len(deep)
    dh = sum(1 for o in deep if o["halved"]) / len(deep)
    h3 = sum(1 for o in high if o["peak_3x"]) / len(high)
    m = sorted(obs, key=lambda o: -o["ret_12m"])[:n]
    m3 = sum(1 for o in m if o["peak_3x"]) / len(m)
    print(f"  {label:<34}{len(obs):>8}{pct(base3):>9}{pct(d3):>11}{pct(dh):>11}"
          f"{pct(h3):>10}{pct(m3):>10}{d3/base3:>8.2f}")


def main():
    series = load_panel()

    print("=" * 92)
    print("1. IS IT A PENNY-STOCK ARTEFACT? (a $2 stock reaching $6 is also a '3x')")
    print("=" * 92)
    print(f"  {'sample':<34}{'n':>8}{'base3x':>9}{'deep-dd':>11}{'dd halve':>11}"
          f"{'at-high':>10}{'hi-mom':>10}{'lift':>8}")
    all_obs = build(series, 0.0)
    dd_split(all_obs, "all observations")
    for floor in (5.0, 10.0, 20.0):
        dd_split(build(series, floor), f"price >= ${floor:.0f} at observation")

    print("\n  If 'deep-dd' stays well above 'base3x' as the floor rises, the effect is not")
    print("  nominal-price arithmetic. 'lift' = deep-drawdown P(3x) divided by the base rate.")

    obs = build(series, PRICE_FLOOR)
    print()
    print("=" * 92)
    print(f"2. ERA STABILITY WITH THE ${PRICE_FLOOR:.0f} FLOOR APPLIED")
    print("=" * 92)
    print(f"    {'era':<12}{'n':>8}{'base P(3x)':>12}{'deep-dd':>10}{'hi-mom':>10}"
          f"{'dd lift':>9}{'mom lift':>10}")
    for lbl, a, b in [("pre-2000", "0000", "2000"), ("2000-2009", "2000", "2010"),
                      ("2010-2019", "2010", "2020"), ("2020+", "2020", "9999")]:
        g = [o for o in obs if a <= o["date"][:4] < b]
        if len(g) < 500:
            print(f"    {lbl:<12}{len(g):>8}   too thin")
            continue
        base = sum(1 for o in g if o["peak_3x"]) / len(g)
        n = max(1, len(g) // 5)
        d = sorted(g, key=lambda o: o["dd_from_hi"])[:n]
        m = sorted(g, key=lambda o: -o["ret_12m"])[:n]
        pd_ = sum(1 for o in d if o["peak_3x"]) / len(d)
        pm_ = sum(1 for o in m if o["peak_3x"]) / len(m)
        print(f"    {lbl:<12}{len(g):>8}{pct(base):>12}{pct(pd_):>10}{pct(pm_):>10}"
              f"{pd_/base:>9.2f}{pm_/base:>10.2f}")

    # ── replay the names he named ────────────────────────────────────────────────────────
    print()
    print("=" * 92)
    print("3. GO BACK IN TIME — where were they standing 12 months BEFORE their big run?")
    print("=" * 92)
    print("  For each name: its biggest 36-month run in the panel, and what the setup looked")
    print("  like at the START of that run. This is what a screen could have seen.")
    print(f"\n  {'name':<7}{'run start':>11}{'36m gain':>10}{'12m ret then':>14}"
          f"{'vs 3y high':>12}{'vol then':>10}")
    for tk in ["MU", "NBIS", "SNDK", "CRWV", "RKLB", "NVDA", "WDC", "AAPL", "APP", "HOOD"]:
        s = series.get(tk)
        if not s:
            print(f"  {tk:<7}  no panel history")
            continue
        ds, cs = s
        best = None
        for i in range(LOOKBACK, len(cs) - 12):
            f = features(cs, i)
            if f is None:
                continue
            fwd = [x for x in cs[i + 1:i + 1 + FORWARD] if x and x > 0]
            if len(fwd) < 12:
                continue
            g = max(fwd) / cs[i] - 1
            if best is None or g > best[0]:
                best = (g, ds[i], f)
        if best is None:
            print(f"  {tk:<7}  too little history")
            continue
        g, d, f = best
        print(f"  {tk:<7}{d:>11}{g*100:>9.0f}%{f['ret_12m']*100:>13.0f}%"
              f"{f['dd_from_hi']*100:>11.0f}%{f['vol_12m']*100:>9.0f}%")

    # ── screen today ─────────────────────────────────────────────────────────────────────
    print()
    print("=" * 92)
    print("4. WHO SITS IN THAT SETUP TODAY")
    print("=" * 92)
    cur = []
    for tk, (ds, cs) in series.items():
        if tk == "SPY" or len(cs) < LOOKBACK + 1:
            continue
        i = len(cs) - 1
        if cs[i] is None or cs[i] < PRICE_FLOOR:
            continue
        f = features(cs, i)
        if f is None:
            continue
        cur.append({"tk": tk, **f})
    if not cur:
        print("  no current observations")
        return
    thr = sorted(o["dd_from_hi"] for o in cur)[max(0, int(len(cur) * 0.20))]
    deep = [o for o in cur if o["dd_from_hi"] <= thr]

    conn = sqlite3.connect(LIVE)
    conn.row_factory = sqlite3.Row
    scores, held, verd = {}, set(), {}
    for r in conn.execute("SELECT ticker, composite, f_momentum FROM factor_scores "
                          "WHERE date=(SELECT MAX(date) FROM factor_scores)"):
        scores[r["ticker"]] = (r["composite"], r["f_momentum"])
    for r in conn.execute("SELECT DISTINCT ticker FROM portfolio_positions"):
        held.add(r["ticker"])
    try:
        import json
        vpath = ROOT / "cache" / "verdicts.json"
        if vpath.exists():
            for k, v in json.loads(vpath.read_text(encoding="utf-8")).items():
                if isinstance(v, dict):
                    verd[k] = v.get("call") or v.get("verdict") or ""
    except Exception:
        pass
    conn.close()

    print(f"  {len(deep)} of {len(cur)} names are in the deepest-drawdown quintile "
          f"(at least {thr*100:.0f}% below their 3-year high).")
    print(f"  Ranked by the terminal's own composite, so the screen and the grade have to agree.\n")
    rows = []
    for o in deep:
        sc = scores.get(o["tk"])
        if not sc or sc[0] is None:
            continue
        rows.append((sc[0], o, sc[1]))
    rows.sort(reverse=True, key=lambda r: r[0])
    print(f"  {'name':<7}{'composite':>11}{'momentum':>10}{'vs 3y high':>12}{'12m ret':>10}"
          f"{'vol':>8}   flags")
    shown = 0
    for comp, o, mom in rows:
        if shown >= 25:
            break
        flags = []
        if o["tk"] in held:
            flags.append("HELD")
        if verd.get(o["tk"]):
            flags.append(verd[o["tk"]])
        print(f"  {o['tk']:<7}{comp:>11.1f}{(mom if mom is not None else float('nan')):>10.1f}"
              f"{o['dd_from_hi']*100:>11.0f}%{o['ret_12m']*100:>9.0f}%{o['vol_12m']*100:>7.0f}%"
              f"   {' · '.join(flags)}")
        shown += 1

    print(f"\n  These are SCREEN OUTPUT, not calls — the same rule as every other list in this")
    print(f"  terminal. Base rate for this bucket was ~20% to triple and ~21% to halve inside")
    print(f"  36 months, BEFORE survivorship inflation, which hits this bucket hardest of all.")


if __name__ == "__main__":
    main()
