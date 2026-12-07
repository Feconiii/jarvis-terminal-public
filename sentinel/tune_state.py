"""State-machine parameter sweep with WALK-FORWARD validation.

Why this exists (2026-07-26): is the state machine actually useful?
Fair question. Three consecutive waves of signal work left the scorecard byte-identical (8 catches / 7 false
alarms / 18 misses), which says the binding constraint is NOT the signal inputs — it is the state
machine's decision thresholds. This sweeps those thresholds and asks honestly whether a better
operating point exists, or whether the current one is already near the achievable frontier.

METHOD — the anti-self-deception parts, which matter more than the result:
  1. Signals are computed ONCE per date and cached. The readings do not depend on the state-machine
     parameters, so every parameter set is scored on identical inputs. No re-derivation drift.
  2. Deep history (2012->) via the same loader strategy_backtest uses. The weights were graded on
     2023-11 onward, so the 2012-2023 block — which contains 2018 Q4, COVID and the 2022 bear — is
     genuinely out-of-sample for them.
  3. WALK-FORWARD: parameters are chosen on the TRAIN half and reported on the TEST half. An
     in-sample sweep over ~40 configurations will always find something that looks better; the only
     number worth anything is what the train-selected config did on data it never saw.
  4. The objective assumes a margined book, so drawdown is not a comfort metric,
     it is a solvency metric: a -34% drawdown on margin is a forced liquidation, a -17% one is not.
     So we rank on return-per-unit-drawdown (Calmar-like) and report CAGR/MaxDD/Sharpe alongside —
     never on raw return, which would just recommend "never de-risk".

    python3 -m sentinel.tune_state            # sweep on SMH (his concentration proxy)
    python3 -m sentinel.tune_state QQQ        # generality check on a broad index
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sentinel import signals as S
from sentinel import state as ST
from sentinel.strategy_backtest import ALL, SEMIS, START, TAPE, build_panel

STATE_WEIGHT = {"NORMAL": 100, "WATCH": 90, "FRAGILE": 60, "DEFENSIVE": 30,
                "HIGH_RISK": 0, "RECOVERY_WATCH": 40, "RECOVERY_CONFIRMED": 75}


def load_readings(instrument="SMH"):
    """Compute every daily reading ONCE. This is the expensive step; the sweep is then ~free."""
    import yfinance as yf
    tickers = sorted(set(ALL + [instrument]))
    raw = yf.download(tickers, start=START, auto_adjust=True, progress=False, group_by="ticker")
    px = {tk: raw[tk] for tk in tickers if tk in raw.columns.get_level_values(0)}
    panel = build_panel(px)
    if "SPY" not in panel or instrument not in panel:
        raise SystemExit("insufficient history")
    dates = [d for d in panel["SPY"]["dates"] if d >= "2012-01-01"]
    universe = sorted(set(TAPE + SEMIS) - {"^VIX", "^VIX3M", "TLT", "HYG", "XLU", "XLP", "XLV"})
    readings = []
    for d in dates:
        readings.append(S.compute(panel, d, SEMIS, SEMIS, universe))
    return panel, dates, readings


def run_machine(readings, thresholds, elevated_subs, persist, cooldown):
    """Replay the machine under one parameter set. Patches module-level knobs around the run and
    restores them — the machine reads them at call time, so this must never leak."""
    old_sub = ST.ELEVATED_SUBS
    old_tl = ST.target_level

    def target_level(reading):
        scores = [s for s in (reading.get("tactical"), reading.get("fragility")) if s is not None]
        if not scores:
            return 0
        worst = max(scores)
        for lvl in (4, 3, 2, 1):
            if worst >= thresholds[4 - lvl]:
                return lvl
        return 0

    ST.ELEVATED_SUBS = elevated_subs
    ST.target_level = target_level
    try:
        sm = ST.StateMachine(persist=persist, cooldown=cooldown)
        states = []
        for r in readings:
            sm.step(r)
            states.append(sm.state)
    finally:
        ST.ELEVATED_SUBS = old_sub
        ST.target_level = old_tl
    return states


def evaluate(states, dates, closes, rf_daily=0.0):
    """Apply yesterday's state to today's return (no lookahead). Returns economics."""
    w = np.array([STATE_WEIGHT[s] / 100.0 for s in states])
    px = np.array(closes, dtype=float)
    ret = np.diff(px) / px[:-1]
    wt = w[:-1]                                  # last close's state -> next day's return
    strat = wt * ret + (1 - wt) * rf_daily
    curve = np.cumprod(1 + strat)
    yrs = len(strat) / 252.0
    cagr = curve[-1] ** (1 / yrs) - 1 if yrs > 0 else 0.0
    peak = np.maximum.accumulate(curve)
    mdd = float((curve / peak - 1).min())
    vol = float(strat.std() * np.sqrt(252))
    sharpe = float((strat.mean() * 252) / vol) if vol else 0.0
    bh = np.cumprod(1 + ret)
    bh_cagr = bh[-1] ** (1 / yrs) - 1 if yrs > 0 else 0.0
    bh_peak = np.maximum.accumulate(bh)
    bh_mdd = float((bh / bh_peak - 1).min())
    return {"cagr": cagr, "mdd": mdd, "sharpe": sharpe, "vol": vol,
            "calmar": (cagr / abs(mdd)) if mdd else 0.0,
            "pct_in": float(w.mean()), "bh_cagr": bh_cagr, "bh_mdd": bh_mdd,
            "bh_calmar": (bh_cagr / abs(bh_mdd)) if bh_mdd else 0.0}


GRID_THRESH = [(75, 65, 55, 45),      # current
               (70, 60, 50, 40),      # more sensitive
               (80, 70, 60, 50),      # less sensitive
               (72, 62, 52, 42),
               (78, 68, 58, 48)]


def main():
    instrument = sys.argv[1] if len(sys.argv) > 1 else "SMH"
    print(f"Loading deep history + computing readings once (instrument {instrument})…")
    panel, dates, readings = load_readings(instrument)

    inst = panel[instrument]
    by_date = dict(zip(inst["dates"], inst["close"]))
    closes = [by_date.get(d) for d in dates]
    keep = [i for i, c in enumerate(closes) if c]
    dates = [dates[i] for i in keep]
    closes = [closes[i] for i in keep]
    readings = [readings[i] for i in keep]

    split = int(len(dates) * 0.6)
    print(f"{len(dates)} sessions · TRAIN {dates[0]}→{dates[split-1]} · TEST {dates[split]}→{dates[-1]}\n")

    rows = []
    for th in GRID_THRESH:
        for es in (2, 3, 4):
            for pe in (1, 2):
                for co in (2, 3, 4):
                    states = run_machine(readings, th, es, pe, co)
                    tr = evaluate(states[:split], dates[:split], closes[:split])
                    te = evaluate(states[split:], dates[split:], closes[split:])
                    rows.append({"th": th, "es": es, "pe": pe, "co": co,
                                 "train": tr, "test": te})

    cur = next(r for r in rows if r["th"] == (75, 65, 55, 45) and r["es"] == 3
               and r["pe"] == 1 and r["co"] == 2)

    print("=" * 96)
    print("BASELINE (what is live today: thresholds 75/65/55/45, elevated>=3, persist 1, cooldown 2)")
    for lbl, m in (("TRAIN", cur["train"]), ("TEST ", cur["test"])):
        print(f"  {lbl}  CAGR {m['cagr']*100:6.2f}%  MaxDD {m['mdd']*100:7.2f}%  Sharpe {m['sharpe']:.2f}"
              f"  Calmar {m['calmar']:.2f}  avg-in {m['pct_in']*100:.0f}%"
              f"   | buy&hold CAGR {m['bh_cagr']*100:6.2f}% MaxDD {m['bh_mdd']*100:7.2f}% Calmar {m['bh_calmar']:.2f}")

    ranked = sorted(rows, key=lambda r: -r["train"]["calmar"])
    print("\n" + "=" * 96)
    print("TOP 8 BY *TRAIN* CALMAR — and what each then did OUT-OF-SAMPLE on TEST")
    print(f"{'thresholds':<20}{'sub':>4}{'per':>4}{'cool':>5} |{'trCAGR':>8}{'trDD':>8}{'trCal':>7} |"
          f"{'teCAGR':>8}{'teDD':>8}{'teCal':>7}{'teShrp':>8}")
    for r in ranked[:8]:
        t, e = r["train"], r["test"]
        star = "  <-- LIVE" if r is cur else ""
        print(f"{str(r['th']):<20}{r['es']:>4}{r['pe']:>4}{r['co']:>5} |"
              f"{t['cagr']*100:7.2f}%{t['mdd']*100:7.1f}%{t['calmar']:7.2f} |"
              f"{e['cagr']*100:7.2f}%{e['mdd']*100:7.1f}%{e['calmar']:7.2f}{e['sharpe']:8.2f}{star}")

    best = ranked[0]
    print("\n" + "=" * 96)
    print("WALK-FORWARD VERDICT (the only number that counts)")
    print(f"  train-selected config : thresholds {best['th']}, elevated>={best['es']}, "
          f"persist {best['pe']}, cooldown {best['co']}")
    b, c = best["test"], cur["test"]
    print(f"  on TEST  ->  CAGR {b['cagr']*100:.2f}% vs live {c['cagr']*100:.2f}%   "
          f"MaxDD {b['mdd']*100:.1f}% vs live {c['mdd']*100:.1f}%   "
          f"Calmar {b['calmar']:.2f} vs live {c['calmar']:.2f}")
    if best["th"] == cur["th"] and best["es"] == cur["es"] and best["pe"] == cur["pe"] and best["co"] == cur["co"]:
        print("  -> the LIVE config already won the train half. Nothing to change.")
    elif b["calmar"] <= c["calmar"] * 1.05:
        print("  -> the tuned config did NOT beat live out-of-sample by a meaningful margin.")
        print("     That is evidence the current operating point is near the achievable frontier,")
        print("     and that the train-half improvement was fitting noise. DO NOT SHIP a retune.")
    else:
        print("  -> the tuned config held up out-of-sample. Candidate for a real change,")
        print("     but re-run on QQQ before shipping — a semis-only win may not generalise.")


if __name__ == "__main__":
    main()
