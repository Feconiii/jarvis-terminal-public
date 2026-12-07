"""Plain-English translator — turns Sentinel's quant jargon into what a human actually needs to
know. The owner is non-technical; 'semis breadth 1/13 above 20d MA' means nothing to him, but 'only
1 of 13 chip stocks is still in an uptrend — the sector is falling apart together' does. Used in
alerts, the daily brief, and the dashboard tooltips."""
from __future__ import annotations

# For each signal: a short human name + what a HIGH (dangerous) reading is telling you, in words.
SIGNAL_PLAIN = {
    "spy_trend": ("Market trend", "The overall market (S&P 500) has dropped below its recent average price and is trending down — the tide is going out."),
    "spy_weak_close": ("Weak closes", "The market keeps closing near the LOW of each day — buyers show up early but sellers win by the close. A sign of quiet distribution."),
    "vix": ("Fear gauge (VIX)", "The 'fear index' is elevated — options traders are paying up for protection, meaning they expect bigger swings."),
    "vix_term": ("Fear curve", "Short-term fear has spiked ABOVE longer-term fear ('backwardation') — a rare panic signal that has preceded almost every major drop."),
    "vrp": ("Risk cushion", "The gap between expected and actual volatility has collapsed — the market's shock-absorber is gone, so real moves aren't being cushioned."),
    "breadth": ("Market breadth", "Very few stocks are still in an uptrend — the market is being held up by a handful of names while most are sinking. A narrow, fragile market."),
    "breadth_diverge": ("Hidden weakness", "The index looks fine near its highs, but underneath most stocks are already rolling over — the 'generals' are leading while the 'troops' retreat. A classic topping tell."),
    "credit": ("Credit stress", "Riskier corporate bonds are underperforming safe government bonds — the bond market, which usually senses trouble first, is getting nervous."),
    "defensive_lead": ("Defensive rotation", "Money is quietly moving into safe-haven sectors (utilities, staples, healthcare) even while the market holds up — a whispered risk-off vote. This one has the strongest track record."),
    "semis_rs": ("Chip leadership", "Semiconductors are badly lagging the broader market — the group that usually LEADS both up and down is breaking down first."),
    "semis_breadth": ("Chip participation", "Almost no chip stocks are still in an uptrend — the whole semiconductor group is falling apart together, not just one name."),
    "semis_lows": ("Chips breaking together", "Many chip stocks are hitting fresh lows on the SAME day — when leaders break in unison, it's a group event, not noise."),
    "correlation": ("Everything moving as one", "Your holdings are starting to move in lockstep — when correlations rush toward 1, 'diversified' names all fall together and there's nowhere to hide."),
    "book_accel": ("Your book's bleed", "The decline in your specific holdings is ACCELERATING — the last few days are falling faster than the prior stretch."),
    "spy_dist_days": ("Institutions selling (market)", "Multiple 'distribution days' — heavy-volume DOWN days on the S&P — meaning big institutions are quietly unloading, not just retail."),
    "smh_dist_days": ("Institutions selling (chips)", "Heavy-volume down days piling up in semiconductors — the footprint of big money exiting the chip trade over days/weeks."),
    "book_updown_vol": ("Selling pressure (your book)", "In your holdings, more volume is trading on DOWN days than up days — supply is overwhelming demand."),
    "semis_updown_vol": ("Selling pressure (chips)", "In semiconductors, the volume is flowing into down days — distribution, not accumulation."),
    "smh_weak_closes": ("Selling into strength (chips)", "Chips are closing weak on HEAVY volume — big players using any bounce as an exit door."),
    # multi-sector engine (2026-07-25)
    "tech_weakness": ("Tech-wide health", "Tech as a WHOLE (software, chips, communications) is weak — not just one chip name wobbling. Your zone is rolling over."),
    "market_breadth": ("How many sectors are weak", "Most of the market's sectors are weak at once — broad damage, not a rotation from one group into another."),
    "contagion_sectors": ("Nowhere to hide", "Even the defensive sectors (utilities, staples, healthcare) are falling alongside the risky ones — that's a market-wide event, not money rotating."),
    # cross-asset / carry channels (2026-07-26)
    "carry_unwind": ("Yen carry unwind", "The Japanese yen is STRENGTHENING fast and Tokyo stocks are falling. Cheap yen borrowing funds leveraged bets worldwide; when the yen snaps back those bets get force-sold. This is what crashed markets in August 2024. NOTE: reported for your eyes only — it has not earned a role in the danger score."),
    "dollar_stress": ("Dollar squeeze", "The US dollar is rising fast. A strong dollar makes dollar debts more expensive worldwide and drains money out of risky assets — a quiet global funding squeeze."),
    "flight_to_safety": ("Flight to safety", "Gold AND government bonds are being bought while stocks fall — money is leaving risk altogether rather than rotating within it."),
    "em_stress": ("Emerging-market stress", "Emerging markets are badly lagging the US. They're the other end of the cheap-money trade, so they crack first when funding tightens."),
    "funding_stress": ("Bank/funding stress", "Regional banks are badly lagging the market — they were the first domino in March 2023 and they lead when credit gets tight."),
    "crypto_canary": ("Crypto liquidity canary", "Bitcoin is falling hard. It trades 24/7, so it's the ONLY thing here that can warn you overnight and on weekends when every other market is closed."),
    "simultaneity": ("Multiple alarms at once", "Several unrelated markets (currencies, emerging markets, credit, crypto) are stressed at the SAME time. Historically the big unwinds show up in three or more places within days — one alarm is noise, three together is an event."),
}

# Core term glossary — for a help/tooltip surface.
TERMS = {
    "breadth": "How many stocks are participating in a move. Broad = healthy (most stocks rising together). Narrow = fragile (a few big names hiding widespread weakness).",
    "distribution days": "A day where price falls on HIGHER volume than the day before. It's the fingerprint of institutions selling — they can't dump all at once, so they feed stock out over many such days. 4-5 in a few weeks = caution; 6+ = the exit door is crowded.",
    "accumulation": "The opposite of distribution — institutions quietly BUYING over days/weeks, often while price is flat or falling, absorbing supply before a move up.",
    "VWAP": "Volume-Weighted Average Price — the average price weighted by volume through the day. Big traders judge their fills against it; closing above/below VWAP signals who won the day, buyers or sellers.",
    "fragility": "Sentinel's 0-100 score for how VULNERABLE semiconductors are to a drop — not a prediction of when, but a read on how much dry tinder is on the floor.",
    "tactical risk": "Sentinel's 0-100 score for near-term (days-weeks) danger in the broad market — the fast dial, separate from the slow 1-6 month regime.",
    "backwardation": "When short-term fear (VIX) rises ABOVE longer-term fear (VIX3M). Rare, and it has preceded nearly every major market drop — a genuine panic signal.",
    "correlation": "How together things move. In a calm market your holdings move independently; in a crisis correlations rush to 1 and everything falls together — which is why 'diversified by ticker' can still be one big bet.",
    "healing": "Sentinel's count (out of 6) of RECOVERY conditions that are actually present — breadth improving, leaders reclaiming trend, buying volume returning. Needs 3+ to confirm a recovery rather than a dead-cat bounce.",
}


def explain(signal_key: str) -> tuple[str, str]:
    """(human name, plain-English meaning) for a signal; ('','') if unknown."""
    return SIGNAL_PLAIN.get(signal_key, ("", ""))
