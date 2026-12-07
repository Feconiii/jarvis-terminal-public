# Jarvis Flagship Fund — the rules (v1, pre-registered 2026-11-15)

Written down **before the first managed trade**, the same way jarvis-quant pre-registers a strategy.
These rules change only by a new dated version in this file. A change made after a bad stretch, to
make the record look better, is the failure this file exists to prevent.

## 1. What the fund is

The owner, 2026-11-15: *"make this build book portfolio the flagship jarvis portfolio and have it
actively manage the portfolio ... maintain it, rebalance, switch names, but of course without
overdoing it"*, then *"i want this more to be like a stock picker for long term outperformance not
trader ... chooses stocks with best chance of return regardless of market condition ... i wanna see
it maintain itself and keep up with the world"*.

- A **long-term stock picker**. It holds names while the thesis holds, mostly fully invested.
- It is the **terminal's own paper book** (an index, 1.0 = inception) — not his Robinhood account,
  and it places no orders. Real-money execution belongs to Jarvis Quant, paper-first.
- Seeded 2026-11-11 from the model book `jarvis-hc-2026-11-12` (8 kept names + V, 27% cash).
- Code: `fund.py`. Verifier: `scratch_verify_fund.py` (ALL OK is the bar).

## 2. The constants

| rule | value | why |
|---|---|---|
| Cost per side | 25 bp | cost was never in any backtest; the small/mid names it picks are not free to trade |
| Cash floor | 5% | a picker is invested; the floor only absorbs costs |
| Cash earns | 3-month T-bill (FRED DGS3MO) | real cash earns it; 0 + a flag if the feed is down |
| Max entry weight | 14% | no single idea can sink the fund |
| **The cap** | a name over **20%** is cut back to **15%** | his choice, 2026-11-15: "only past a cap" — a safety rule, not a trim |
| New names | at most **3 per calendar month** | "without overdoing it"; measured: rank churn eats the whole edge |
| Thesis-check grace | 10 sessions | then an unanswered breach is sold |
| Earnings block | no NEW entry within 7 days of a print | BTSG/FPS: a print decides, not the score |
| Theme cap | `blocs.MAX_THEME_DEFAULT` (25%) | the July semis book: 26% in one theme lost 5.00 of 5.05 points |

## 3. When the fund sells (and the one reason it never does)

A sell needs one of these reasons, plus a researched note:

- `thesis_broken` — the business case is wrong now.
- `deal` — under an agreed takeover; upside capped.
- `theme_cap` — its correlated theme is over the cap.
- `replaced` — a **researched** better long-term name takes the seat (the new name's BUY counts
  against the 3/month cap like any other).
- automatic `unanswered_breach` — a thesis-check line broke and no review answered it in 10 sessions.
- automatic `cap_trim` — over 20% of the fund, cut back to 15%.

**Never "something else ranks higher."** RESEARCH_STOCKPICKING §10 measured that the score has no
resolution between rank 1 and rank 40 and that rank-driven turnover (~80%/month) costs the entire
edge. The code refuses any other reason.

**A stop is a thesis-check line, not an auto-sell.** A close through it flags a check. The next review
must answer it: `HOLD` (with a researched note and, usually, a new line) or `SELL`. A name broke its
line and kept falling by a third because nothing answered it — that is what the grace
rule stops. A HOLD answer that arrives before the automatic sale fills cancels that sale; a HOLD
cannot contradict a researched SELL already waiting. Orders always fill at the close of the session
**after** they were decided, never at the line itself (a gap through a stop is a real cost). A
session is processed only once it has closed (a refresh run during market hours waits for tonight).

## 4. The review (monthly, plus whenever a thesis check is due)

The monthly review is research, not a screen run (Rule Zero). It must:

1. Read the news on **every holding** — earnings, guidance, filings, deals, regulation — and answer
   every open thesis check. "Keep up with the world" means this step, every month.
2. Look for up to 3 new names: the engine's graded pool **and** the themes library, each researched
   (business, why now, moat, asymmetry, binary events inside the hold, a thesis-check line).
3. Submit it as JSON:

```json
{"note": "November review: what changed in the world and why",
 "ops": [
   {"action": "HOLD", "ticker": "ENVA", "note": "Q3 beat, buyback live; bank leg gone but core intact", "stop": 140},
   {"action": "SELL", "ticker": "XYZ", "reason": "thesis_broken", "note": "lost the contract that was the thesis"},
   {"action": "BUY", "ticker": "ABC", "weight": 8, "stop": 41.5, "target": 90, "conviction": "high",
    "thesis": "what it does, why now, why it compounds for years",
    "binary_events": "none known  |  or: Phase 3 readout ~Mar 2027",
    "next_print": "2027-02-04  (needed only when the terminal has no upcoming report date for it)"}
 ]}
```

Code enforces, at apply time, and refuses with the reason: Rule Zero (a 40+ character thesis),
`binary_events` stated, a line below the price, weight 2–14%, not an AVOID, not inside 7 days of a
print (when the terminal has no upcoming report date, the research must state `next_print` —
missing is not "no print"), not deal-pinned (unless `deal_cleared` after reading the news; if the
deal screen cannot run, the BUY waits), the 3/month cap, the cash floor (orders already waiting
count), the theme cap, and the **tactical veto** — no new money while Sentinel reads FRAGILE /
DEFENSIVE / HIGH_RISK, on either the droplet's live intraday read or the end-of-day state, and none
while its state is unknown (house rule: unknown is not calm). The veto only delays an entry; it never
sells anything. Re-submit when it clears. A malformed review is refused with the reason, never applied
in part by accident.

An empty seat stays cash. A review that finds nothing worth buying is a valid review.

## 5. How it is judged (fixed now)

Reported continuously: return vs SPY over the same days, **beta**, worst drop vs SPY's, cash, every
trade with its reason. Judged at **6 months (2027-05-11)** and **12 months (2027-11-11)**:

- **Working:** ahead of SPY **and** ahead after adjusting for beta (return − beta × SPY return > 0).
  This project's meta-rule: in this window beta *was* the return, so a fund that beats SPY only by
  carrying more market risk has not shown skill.
- **Broken:** more than 10 points behind SPY over a trailing 6 months, **or** a worst drop deeper than
  1.5× SPY's over the same window. Then the rules get re-examined in a new dated version — not
  quietly tweaked, and the old record stays.
- In between: undecided. Keep going.

## 6. The record

- One continuous index across every trade (`fund_nav`), every trade with its reason (`fund_trades`).
  Nothing is deleted. (One exception, mechanical: ledger rows written by a run that died before it
  saved its state are removed before the replay, so a fill is never recorded twice.)
- After a stock split the stored price history is re-stated; the fund re-states that position's
  units, entry price and lines by the same ratio, so a split is never booked as a loss or a gain.
- The two earlier **frozen** books are kept as `frozen:<id>` and labelled **unmanaged**: 07-10→07-29
  −7.57% vs SPY −3.38%; 07-29→11-11 +6.38% vs SPY +4.16%. The fund is not credited with either.
