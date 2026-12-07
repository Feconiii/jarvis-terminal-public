"""
data/events.py — macro EVENT calendar (FOMC, CPI, jobs, ...) for the Events & Catalysts tab.

$0/keyless and honest: every date here was VERIFIED against the publishing source
(federalreserve.gov FOMC calendar; econ dates from the OMB "Schedule of Release Dates for
Principal Federal Economic Indicators for 2026" PDF, cross-checked vs the BLS schedule pages)
— we do NOT guess dates from memory. Recurring releases beyond the verified horizon are simply
absent until the next verification pass (missing > fake, per the house no-fake-data rule).

importance: 'high' = market-moving, highlighted on the dashboard · 'med' = context.
FOMC verified 2026-07-02 · econ releases verified through Dec 2026 on 2026-07-09.
"""

# (date, kind, title, importance, note)
EVENTS_2026 = [
    # ── FOMC — full 2026 schedule from federalreserve.gov (verified 2026-07-02) ──
    ("2026-01-28", "FOMC", "FOMC rate decision + press conference", "high",
     "Fed decides rates; presser follows"),
    ("2026-02-18", "FED",  "FOMC minutes (January meeting)", "med", "detail behind the Jan decision"),
    ("2026-03-18", "FOMC", "FOMC rate decision + projections (SEP/dot plot)", "high",
     "decision + the dot plot — where the Fed thinks rates go"),
    ("2026-04-08", "FED",  "FOMC minutes (March meeting)", "med", ""),
    ("2026-04-29", "FOMC", "FOMC rate decision + press conference", "high", ""),
    ("2026-05-20", "FED",  "FOMC minutes (April meeting)", "med", ""),
    ("2026-06-17", "FOMC", "FOMC rate decision + projections (SEP/dot plot)", "high",
     "decision + updated dot plot"),
    ("2026-07-29", "FOMC", "FOMC rate decision + press conference", "high",
     "the next Fed decision — market is debating a HIKE (Warsh: 'prices too high')"),
    ("2026-09-16", "FOMC", "FOMC rate decision + projections (SEP/dot plot)", "high", ""),
    ("2026-10-28", "FOMC", "FOMC rate decision + press conference", "high", ""),
    ("2026-12-09", "FOMC", "FOMC rate decision + projections (SEP/dot plot)", "high", ""),

    # ── Economic releases — full 2026-H2, verified vs the OMB principal-indicators
    # schedule + BLS pages (2026-07-09). Reference month in parentheses. ──
    ("2026-07-02", "JOBS",   "Nonfarm payrolls + unemployment (June)", "high",
     "the jobs report — labor cracking = late-cycle turn signal"),
    ("2026-07-14", "CPI",    "CPI inflation (June)", "high",
     "THE inflation print — drives the rate-hike debate"),
    ("2026-07-15", "PPI",    "Producer prices (June)", "med", "pipeline inflation"),
    ("2026-07-16", "RETAIL", "Retail sales (June)", "med", "is the consumer holding up?"),
    ("2026-08-07", "JOBS",   "Nonfarm payrolls + unemployment (July)", "high", ""),
    ("2026-08-12", "CPI",    "CPI inflation (July)", "high", ""),
    ("2026-08-13", "PPI",    "Producer prices (July)", "med", ""),
    ("2026-08-14", "RETAIL", "Retail sales (July)", "med", ""),
    ("2026-09-04", "JOBS",   "Nonfarm payrolls + unemployment (August)", "high", ""),
    ("2026-09-10", "PPI",    "Producer prices (August)", "med", ""),
    ("2026-09-11", "CPI",    "CPI inflation (August)", "high",
     "last CPI before the Sep 16 FOMC + dot plot"),
    ("2026-09-16", "RETAIL", "Retail sales (August)", "med", ""),
    ("2026-10-02", "JOBS",   "Nonfarm payrolls + unemployment (September)", "high", ""),
    ("2026-10-14", "CPI",    "CPI inflation (September)", "high", ""),
    ("2026-10-15", "PPI",    "Producer prices (September)", "med", ""),
    ("2026-10-15", "RETAIL", "Retail sales (September)", "med", ""),
    ("2026-11-06", "JOBS",   "Nonfarm payrolls + unemployment (October)", "high", ""),
    ("2026-11-10", "CPI",    "CPI inflation (October)", "high", ""),
    ("2026-11-13", "PPI",    "Producer prices (October)", "med", ""),
    ("2026-11-17", "RETAIL", "Retail sales (October)", "med", ""),
    ("2026-12-04", "JOBS",   "Nonfarm payrolls + unemployment (November)", "high", ""),
    ("2026-12-10", "CPI",    "CPI inflation (November)", "high",
     "lands the day AFTER the Dec 9 FOMC — the Fed decides without seeing it"),
    ("2026-12-15", "PPI",    "Producer prices (November)", "med", ""),
    ("2026-12-16", "RETAIL", "Retail sales (November)", "med", ""),

    # ── Flow/positioning calendar (added 2026-07-13, the owner ask after the July momentum
    # unwind). Deterministic dates: OpEx = 3rd Friday of Mar/Jun/Sep/Dec (triple witching);
    # rebalance = quarter end. Honest context: pension/index rebalance pressure is real but
    # SMALL (~16bps, mean-reverts in ~2 weeks per NBER w33554) — a heads-up for a crowded
    # book, never a sell signal on its own. rotation_monitor.py owns the actual warning. ──
    ("2026-09-18", "OPEX",  "Quarterly options expiry (triple witching)", "med",
     "big mechanical volume; moves around this date are often flow, not fundamentals"),
    ("2026-09-30", "REBAL", "Quarter end — index/pension rebalance window", "med",
     "quarter-turn flow can hit crowded momentum names; small + mean-reverting"),
    ("2026-12-18", "OPEX",  "Quarterly options expiry (triple witching)", "med", ""),
    ("2026-12-31", "REBAL", "Quarter end — index/pension rebalance window", "med", ""),
]


def get_events(lo=None, hi=None):
    """Events within [lo, hi] (ISO dates, inclusive). Sorted by date."""
    out = [{"date": d, "kind": k, "title": t, "importance": imp, "note": n}
           for d, k, t, imp, n in EVENTS_2026
           if (not lo or d >= lo) and (not hi or d <= hi)]
    return sorted(out, key=lambda e: e["date"])
