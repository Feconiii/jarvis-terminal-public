"""
backtest.py — does a high score actually predict returns?

This runs a clean, LOOKAHEAD-FREE backtest of the MOMENTUM factor (your biggest
weight, 0.30, and the one factor that's purely point-in-time from prices):

  • Every ~month over the available price history, rank the universe by 12m-1m
    momentum using ONLY prices up to that date (no peeking ahead).
  • Form a top quintile (strong momentum) and bottom quintile (weak).
  • Measure each quintile's FORWARD 1-month return.
  • Aggregate: does top beat bottom, and beat the universe?

Honest scope: the full 8-factor composite can't be cleanly backtested yet — the
fundamentals are a current snapshot (lookahead bias on past dates). But the daily
refresh now SAVES factor_scores each day, so a true composite backtest becomes
possible as that point-in-time history accumulates. This validates the dominant
factor today.

Run:  python backtest.py
"""
import os
import sys
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from database import get_conn

LOOKBACK = 252      # 12 months
SKIP = 21           # skip the most recent month (standard momentum)
FWD = 21            # forward holding period (1 month)
STEP = 21           # rebalance monthly


def load_prices() -> pd.DataFrame:
    with get_conn() as c:
        df = pd.read_sql_query("SELECT ticker,date,close FROM daily_prices WHERE close>0", c)
    df["date"] = pd.to_datetime(df["date"])
    wide = df.pivot_table(index="date", columns="ticker", values="close").sort_index()
    # keep names with a decent history
    wide = wide.dropna(axis=1, thresh=int(len(wide) * 0.6))
    return wide


def main():
    wide = load_prices()
    n_days, n_tk = wide.shape
    print(f"Universe: {n_tk} tickers · {n_days} trading days "
          f"({wide.index.min().date()} → {wide.index.max().date()})")
    if n_days < LOOKBACK + FWD + STEP:
        print("Not enough price history to backtest yet.")
        return

    rows = []
    for i in range(LOOKBACK, n_days - FWD, STEP):
        p_now, p_then = wide.iloc[i - SKIP], wide.iloc[i - LOOKBACK]
        mom = (p_now / p_then - 1).dropna()
        if len(mom) < 30:
            continue
        fwd = (wide.iloc[i + FWD] / wide.iloc[i] - 1)
        q = mom.rank(pct=True)
        top = fwd[mom.index[q >= 0.8]].dropna()
        bot = fwd[mom.index[q <= 0.2]].dropna()
        uni = fwd[mom.index].dropna()
        if len(top) and len(bot):
            rows.append((wide.index[i].date(), top.mean(), bot.mean(), uni.mean()))

    res = pd.DataFrame(rows, columns=["date", "top", "bot", "uni"])
    if res.empty:
        print("No valid rebalance windows.")
        return
    res["spread"] = res["top"] - res["bot"]

    def comp(s):
        return float(np.prod(1 + s.dropna()) - 1)

    print(f"\nRebalances (monthly): {len(res)}\n")
    print(f"  Avg forward 1-mo return")
    print(f"    Top quintile (strong momentum): {res['top'].mean()*100:+.2f}%")
    print(f"    Bottom quintile (weak):         {res['bot'].mean()*100:+.2f}%")
    print(f"    Universe average:               {res['uni'].mean()*100:+.2f}%")
    print(f"    Top-minus-bottom spread:        {res['spread'].mean()*100:+.2f}%  / month")
    print()
    print(f"  Hit rate")
    print(f"    Top beats bottom:    {(res['spread']>0).mean()*100:.0f}% of months")
    print(f"    Top beats universe:  {(res['top']>res['uni']).mean()*100:.0f}% of months")
    print()
    print(f"  Compounded over the {len(res)}-month backtest (monthly rebalance)")
    print(f"    Top quintile:    {comp(res['top'])*100:+.0f}%")
    print(f"    Bottom quintile: {comp(res['bot'])*100:+.0f}%")
    print(f"    Universe:        {comp(res['uni'])*100:+.0f}%")
    sh = res["spread"]
    sharpe = (sh.mean() / sh.std() * np.sqrt(12)) if sh.std() else 0
    print(f"\n  Long-top / short-bottom spread Sharpe (annualized): {sharpe:.2f}")
    print("\n  Verdict:", "MOMENTUM WORKS in this universe — high beats low."
          if res['spread'].mean() > 0 and (res['spread'] > 0).mean() > 0.5
          else "Momentum edge is weak/unclear here — investigate before trusting the score.")


if __name__ == "__main__":
    main()
