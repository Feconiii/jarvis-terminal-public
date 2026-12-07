# Drawdown / Crash Early-Warning Indicators — Literature Review

Compiled 2026-07-20 (Opus, after a fanned-out search of academic + rigorous-practitioner
sources). Purpose: decide which signals earn a place in Sentinel's rules engine. Ranked by
**evidence quality × implementability at $0**. Every entry notes lead time and false-alarm
behavior, because a signal's *character* (fast/slow, rare/noisy) decides whether it belongs in
the **tactical** engine (days–weeks) or the **strategic** regime (1–6 months).

## The two meta-lessons (these outrank any single indicator)

1. **Out-of-sample decay is the default, not the exception.** Sullivan, Timmermann & White
   (1999, *Journal of Finance*, "Data-Snooping, Technical Trading Rule Performance, and the
   Bootstrap") tested ~26 trading rules over 100 years of DJIA data. The best rule looked
   superior *even after* correcting for data-snooping — then **failed completely in the
   subsequent 10-year out-of-sample period.** This is the single most important paper for us:
   it is direct evidence that in-sample-tuned rules (exactly what Sentinel v1 is) routinely stop
   working. Consequence for us: **walk-forward validation is non-negotiable**, and every new
   signal must prove itself on data it wasn't tuned on before its weight is trusted.
2. **Confirmation/clustering beats any single trigger.** The Hindenburg Omen research is the
   cautionary example: as a *single* trigger it's ~20–25% accurate (mostly false alarms), but
   becomes meaningful only when 2–3 signals cluster within ~30 days. Sentinel's state machine
   already encodes this (≥3 independent sub-signals + persistence to escalate) — the literature
   validates that design choice. Keep it; it's the main defense against lesson #1.

## Tier 1 — strongest evidence, free, and we should add/keep these

| Indicator | Evidence | Lead / character | Free? | Sentinel status |
|---|---|---|---|---|
| **Variance Risk Premium (VRP)** | Bollerslev, Tauchen & Zhou (2009, *RFS*, "Expected Stock Returns and Variance Risk Premia"). Implied variance − realized variance. Its return-predictability **"easily dominates" P/E, dividend yield, default spread, and CAY**; strongest at ~1–3 month horizon. | Tactical (weeks–quarter). Spikes = elevated forward risk priced in. | **YES** — VIX² − realized variance of SPY (both from data we have). | **NOT YET — highest-value add.** |
| **VIX term structure (VIX/VIX3M)** | Practitioner + academic: backwardation (VIX>VIX3M) has preceded ~all major drawdowns 1990–2025; fires <1-in-12 days (low false-alarm cost); its *resolution* is a strong buy-relief signal (~88% 5-day hit in one study). | Tactical, both directions (Trigger AND Recovery). | **YES** — ^VIX + ^VIX3M (Yahoo). | **Started 2026-07-20** (^VIX3M collecting). Wire the ratio next. |
| **Credit spreads (HY OAS)** | Lead equities and the economy by ~2–4 months across the last several cycles; "credit standards" predict realized volatility in- and out-of-sample (ScienceDirect 2026). Most reliable = HY-minus-Treasury. | Slow-tactical → strategic (weeks–months). | **YES** — FRED `BAMLH0A0HYM2`. | **HAVE** (credit sub-signal + regime engine). Keep. |
| **Near-term forward spread** | Engstrom & Sharpe (2018, Fed FEDS 2018-055). The 6-quarter-forward 3m rate minus current 3m **dominates the 2s10s** — once included, 2s10s is statistically redundant. Recession 12–18mo out. | **Strategic only** (too slow for tactical). | **YES** — FRED. | Not in Sentinel; belongs in the **Strategic regime**, not the tactical engine. |

## Tier 2 — good evidence, real caveats, add selectively

- **CBOE SKEW / put-skew.** Negative-SKEW (put-side) predicts downturns out-of-sample (ScienceDirect
  2020); skewness risk premium positively predicts index returns in- and out-of-sample. BUT SKEW is
  **notoriously noisy as a standalone timing tool** (chronic false alarms). Use as a confirming
  sub-signal, never a trigger. Free: Cboe publishes SKEW daily; per-name put-skew computable from
  yfinance option chains (SMH/NVDA). Worth adding at low weight.
- **Semiconductor cycle (sector-specific).** Semis lead the broad cycle by 1–2 quarters; historical
  peak→trough averages ~−30% with the trough ~5–6 months after the peak. Best *fundamental* leads:
  **inventory days** (>120 = correction risk) and **book-to-bill** (SEMI, monthly) — but these are
  slow and not truly free/real-time. The **price-based** lead that IS free and fast: **SOX/SPX
  relative strength** (and its YoY) — a recognized semis-cycle leading indicator. Sentinel already
  runs this (`semis_rs`). Validated — keep and lean on it.
- **Breadth thrust (Zweig) / follow-through days.** Strong *recovery-side* record on 6–12mo horizons
  in original NYSE-wide form; rare. Our basket approximation is weaker than the real thing — label it
  honestly and use it to *confirm* recovery, not call it alone.

## Tier 3 — famous but weak / failed replication — DO NOT build on these

- **Hindenburg Omen** — ~20–25% single-signal accuracy, dominated by false positives. Lesson (clustering)
  is worth more than the indicator. Skip as a standalone; the new-highs-AND-new-lows *concept* (internal
  divergence) can be a low-weight sub-signal only.
- **LPPL / log-periodic power law (Sornette)** — theoretically elegant bubble/crash-timing model, but
  parameter instability and post-hoc fitting (fit only 7/11 Hang Seng crashes within its own specified
  ranges); no reliable real-time out-of-sample record. High complexity, low delivered reliability.
  **Not worth implementing.**
- **Generic technical trading rules** — the Sullivan-Timmermann-White result (meta-lesson #1). Any
  moving-average/breakout rule we add is guilty-until-walk-forward-proven.

## What this means for Sentinel (the build implications)

1. **Add VRP first** — it's the best-evidenced free signal we're not using, and it's tactical
   (right horizon). VIX² − trailing realized variance of SPY; high VRP = risk being repriced up.
2. **Finish the VIX term-structure signal** (ratio + backwardation flag) — feeds Trigger and Recovery.
3. **Keep and trust** credit spreads + SOX/SPX RS — both are literature-validated and already in.
4. **Add SKEW/put-skew at low weight** as confirmation, never trigger.
5. **Route slow macro (near-term forward spread) to the Strategic regime, not the tactical engine** —
   respecting the strategic/tactical split is itself a research-backed design (mixing horizons is how
   you get a slow signal vetoing a fast one, the original sin we're fixing).
6. **Science before more signals eventually:** per-sub-signal hit-rate ledger + walk-forward, or we're
   just re-running the STW mistake with more inputs. Rules-first was right; validate before trusting.

## Debt/GDP & valuation-to-GDP (the owner's find, 2026-07-20) — STRATEGIC fragility, NOT tactical

Right instinct, wrong layer. These measure **how much dry tinder is on the floor** (size/severity
of a potential drawdown), not **when the match gets lit** (timing). All belong in the **Strategic
Macro Regime**, never the tactical engine — putting a quarterly-moving variable in a 10-min monitor
is the exact strategic/tactical category error we exist to prevent.

- **BIS credit-to-GDP GAP** (private credit vs its own long trend) — the *rigorous* version.
  Borio & Lowe (2002/04), BIS: one of the single best early-warning indicators of systemic banking
  crises across 100+ yrs and dozens of countries; long lead (quarters–years). Free (BIS/FRED).
  This is the one worth wiring — into the Strategic regime as a fragility multiplier.
- **Government debt/GDP + the Reinhart-Rogoff "90% threshold"** — CAUTION. The famous claim had a
  spreadsheet error + selective exclusions (Herndon, Ash & Pollin 2013); corrected, the cliff
  vanished (−0.1% → +2.2% growth above 90%). Government debt/GDP is NOT a usable market signal, and
  it's our own data-snooping lesson in the wild. Don't build on it.
- **Buffett indicator (total market cap/GDP)** — a valuation cousin, **234% as of 2026-07 — the
  highest in history** (past Dot-Com's ~190%). Verdict: *excellent* predictor of low long-run
  returns, *terrible* at timing (flagged ~7 of 14 drawdowns since 1971 = 50%, and reads "expensive"
  for years). Use as a *stakes* gauge, never a trigger.
- **Margin debt/GDP** — near record highs (~1.25% of market cap, highest since 1997). Relevant to a
  margined book specifically, but more coincident than leading.

**→ Sentinel:** fold debt/valuation-to-GDP into the **Strategic regime as a fragility MULTIPLIER**:
when it's stretched (like now — Buffett 234%, margin debt at records), the *size* of any drawdown
is bigger, so danger states should carry more weight and the drawdown-brake ladder (Desk Playbook
§7) should start more conservative. It raises the stakes of every tactical signal; it never fires one.

## Key sources
- Bollerslev, Tauchen & Zhou (2009), *Review of Financial Studies* 22(11): 4463–4492 — VRP.
- Sullivan, Timmermann & White (1999), *Journal of Finance* — data-snooping / OOS decay.
- Engstrom & Sharpe (2018), Federal Reserve FEDS 2018-055 — near-term forward spread.
- CBOE SKEW predictive-power studies (ScienceDirect, 2020) — tail-risk index.
- Semiconductor cycle: Regions/SMU electronics-cycle work; SOX/SPX YoY leading-indicator analyses.
- Hindenburg Omen reliability: SentimenTrader / QuantifiedStrategies backtests.
- LPPL critique: Fantazzini & Geraskin (2013), "Everything You Always Wanted to Know About LPPL…"
