"""
earnings_risk.py — "what in MY book reports, and when" — the warning that should have existed.

WHY (2026-07-31). BTSG reported Q2 before the open, beat on both lines, RAISED full-year guidance
on revenue and EBITDA — and closed **-18.1%** on 3.8x volume, at the low of the day, on a green tape
(SPY +0.72%). The part that actually mattered: **nobody saw it coming.**

The terminal KNEW. `earnings_calendar` held the row `BTSG -> 2026-07-31` the whole time, and the
Events tab rendered it. The failure was DELIVERY, not data: the date sat on a tab he does not read
before a trading day, and nothing put it on the Dashboard's action panel or on his phone. A date in
a table that nobody sees is the same as not having it.

It was not one name, either. On the day this was written, **26 earnings events inside 14 days**
touched the book's exposures within 13 days. That is a portfolio-level risk concentration nobody had ever totalled.

WHAT THIS DOES: totals earnings exposure over a horizon for (a) his live holdings, (b) the frozen
model book, (c) open calls — and expresses it the only way that means anything to him: **dollars of
his book, and percent of equity, walking into a binary event.**

HONESTY RULES CARRIED THROUGH:
  - Yahoo's calendar carries DUPLICATE and shifting dates for the same quarter (AXON appeared on
    both 08-03 and 08-05). Rows are deduped to the EARLIEST date per ticker and the spread is
    reported as `date_uncertain`, never silently collapsed — "reports Monday" when it might be
    Wednesday is worse than "reports Mon-Wed".
  - A ticker with no calendar row is UNKNOWN, not "no earnings". Absence of data is stated.
  - Dollars come from the synced book, which can be stale; the sync age rides along so a number
    from a week-old sync is never presented as current.
"""
from __future__ import annotations

import datetime
import json
import logging
import pathlib

log = logging.getLogger(__name__)
ROOT = pathlib.Path(__file__).parent

# A print inside this window is "imminent" — close enough that it should change what you do today.
IMMINENT_DAYS = 7
HORIZON_DAYS = 14


def _today():
    from database import get_latest_market_date
    d = get_latest_market_date()
    return datetime.date.fromisoformat(d) if d else datetime.date.today()


def _book():
    """His live positions + how stale the sync is. Never fabricates a value."""
    p = ROOT / "cache" / "portfolio.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}, None, None
    held = {}
    for h in (d.get("stocks") or []):
        tk = h.get("ticker") or h.get("symbol")
        if tk:
            held[tk] = h.get("market_value")
    acct = d.get("account") or {}
    return held, (acct.get("total_value") or None), d.get("synced_at")


def upcoming(days=HORIZON_DAYS):
    """Earnings inside `days`, restricted to things he is actually exposed to.
    Returns (rows, meta). Each row: ticker, date, days_out, value, pct_equity, why[]."""
    from database import get_conn
    t0 = _today()
    end = (t0 + datetime.timedelta(days=days)).isoformat()
    held, equity, synced = _book()

    try:
        import verdicts as V
        vm = V.all_verdicts()
        calls = {t for t, v in vm.items() if v.get("call") in ("BUY", "HOLD", "SHORT")}
    except Exception:
        calls = set()
    try:
        import model_track as MT
        snap = MT.load_snapshot() or {}
        book = {p["ticker"]: p["weight"] for p in snap.get("positions", [])}
    except Exception:
        book = {}

    raw = {}
    with get_conn() as c:
        for r in c.execute("SELECT ticker, earnings_date FROM earnings_calendar "
                           "WHERE earnings_date>=? AND earnings_date<=? ORDER BY earnings_date",
                           (t0.isoformat(), end)):
            raw.setdefault(r["ticker"], []).append(r["earnings_date"])

    rows = []
    for tk, dates in raw.items():
        why = []
        if tk in held:
            why.append("held")
        if tk in book:
            why.append("model book")
        if tk in calls and tk not in held:
            why.append("open call")
        if not why:
            continue
        ds = sorted(set(dates))
        d0 = datetime.date.fromisoformat(ds[0])
        # Yahoo publishes several candidate dates for one quarter — take the earliest (the one that
        # can surprise you first) and SAY the range rather than pretending to precision.
        spread = (datetime.date.fromisoformat(ds[-1]) - d0).days if len(ds) > 1 else 0
        val = held.get(tk)
        rows.append({
            "ticker": tk, "date": ds[0], "days_out": (d0 - t0).days,
            "date_uncertain": (ds[-1] if spread >= 1 else None), "spread_days": spread,
            "value": val, "pct_equity": (round(val / equity * 100, 1)
                                         if (val and equity) else None),
            "why": why, "held": tk in held,
            "book_weight": book.get(tk),
        })
    # Attach HOW VIOLENTLY each name reacts to its own prints, sized in dollars. A date alone
    # says "something happens"; this says "and roughly this much of your money is in play".
    # None stays None — a name we cannot characterise is UNKNOWN, never quietly treated as calm.
    try:
        import earnings_reaction as ERX
        for r in rows:
            r["reaction"] = ERX.sized(r["ticker"], r.get("value"), equity) if r.get("value") else None
            if r["reaction"] is None:
                prof = ERX.get(r["ticker"])
                r["reaction_unknown"] = True
                r["reaction_n"] = (prof or {}).get("n", 0)
    except Exception as e:
        log.debug("earnings_risk reaction: %s", e)

    rows.sort(key=lambda r: (r["days_out"], -(r["value"] or 0)))

    held_rows = [r for r in rows if r["held"]]
    imminent = [r for r in held_rows if r["days_out"] <= IMMINENT_DAYS]
    at_risk = sum(r["value"] or 0 for r in held_rows)
    at_risk_soon = sum(r["value"] or 0 for r in imminent)
    # THREE distinct states, not two (fixed 2026-07-31). The first version lumped everything not
    # in the window into "unknown", so AVGO and MU — which simply report in September — appeared
    # alongside DRAM and POW, which genuinely have no data source. Crying wolf on
    # a name that is merely far out is exactly how a warning stops being read.
    with get_conn() as c:
        later = {}
        for t in held:
            r = c.execute("SELECT earnings_date FROM earnings_calendar WHERE ticker=? "
                          "AND earnings_date>? ORDER BY earnings_date LIMIT 1",
                          (t, end)).fetchone()
            if r:
                later[t] = r["earnings_date"]
    scheduled_later = sorted(later.items(), key=lambda kv: kv[1])   # known, just beyond the window
    unknown = sorted(t for t in held if t not in raw and t not in later)

    # An ETF has no earnings date because it HAS NO EARNINGS. Listing DRAM and POW under
    # "NO DATA SOURCE — can surprise you" was a category error (2026-08-01), and a warning that fires on something structurally incapable of surprising you is
    # exactly how a warning stops being read. They are split out, not silently dropped — a fund
    # still moves with its holdings' earnings, it just has no print of its own.
    try:
        from data.security_type import get_type
        funds = sorted(t for t in unknown if get_type(t) in ("ETF", "INDEX", "FX", "CRYPTO"))
        unknown = [t for t in unknown if t not in set(funds)]
    except Exception:
        funds = []
    meta = {
        "asof": t0.isoformat(), "horizon_days": days, "equity": equity, "synced_at": synced,
        "sync_age_days": ((t0 - datetime.date.fromisoformat(synced[:10])).days
                          if synced else None),
        "n_events": len(rows), "n_held": len(held_rows), "n_imminent": len(imminent),
        "at_risk": round(at_risk, 2), "at_risk_soon": round(at_risk_soon, 2),
        "pct_at_risk": (round(at_risk / equity * 100, 1) if (at_risk and equity) else None),
        "pct_at_risk_soon": (round(at_risk_soon / equity * 100, 1)
                             if (at_risk_soon and equity) else None),
        "unknown_date": unknown,
        "funds_no_earnings": funds,
        "scheduled_later": [{"ticker": t, "date": d} for t, d in scheduled_later],
    }
    return rows, meta


def to_text(rows, meta, limit=12):
    """Plain English, with the 'so what' attached to every number."""
    L = []
    if not rows:
        L.append(f"No earnings in the next {meta['horizon_days']} days on anything you hold, "
                 f"own a call on, or carry in the model book.")
        if meta.get("unknown_date"):
            L.append(f"  (no calendar date on file for: {', '.join(meta['unknown_date'])} — "
                     f"unknown, not confirmed-clear)")
        return "\n".join(L)
    if meta["n_imminent"]:
        pct = meta.get("pct_at_risk_soon")
        L.append(f"{meta['n_imminent']} position(s) you OWN report within {IMMINENT_DAYS} days"
                 + (f" — ${meta['at_risk_soon']:,.0f}"
                    + (f", {pct}% of your equity" if pct else "") if meta["at_risk_soon"] else "")
                 + ". Each one is a binary you are holding through.")
    L.append(f"{meta['n_events']} event(s) inside {meta['horizon_days']} days:")
    for r in rows[:limit]:
        when = ("TODAY" if r["days_out"] == 0 else
                ("TOMORROW" if r["days_out"] == 1 else f"in {r['days_out']}d"))
        d = r["date"] + (f"–{r['date_uncertain']}" if r["date_uncertain"] else "")
        val = f" ${r['value']:,.0f}" if r.get("value") else ""
        L.append(f"   {r['ticker']:<6} {d:<24} {when:<10} {'+'.join(r['why'])}{val}")
    if len(rows) > limit:
        L.append(f"   … and {len(rows)-limit} more")
    if meta.get("sync_age_days") and meta["sync_age_days"] > 3:
        L.append(f"  NOTE: dollar figures come from a book synced {meta['sync_age_days']}d ago "
                 f"— re-sync for current sizes.")
    if meta.get("scheduled_later"):
        nxt = ", ".join(f"{x['ticker']} {x['date']}" for x in meta["scheduled_later"][:8])
        L.append(f"  Scheduled beyond the window (known, not a risk yet): {nxt}")
    if meta.get("funds_no_earnings"):
        L.append(f"  ETFs/funds (no earnings of their own by design): "
                 f"{', '.join(meta['funds_no_earnings'])}")
    if meta.get("unknown_date"):
        L.append(f"  NO DATA SOURCE for: {', '.join(meta['unknown_date'])} — unknown, "
                 f"NOT confirmed-clear. These can surprise you.")
    return "\n".join(L)


def next_session(after):
    """The next weekday strictly after `after`. Holidays are not modelled — that would at worst
    fire an alert a session early, which is safe; the failure this guards against is firing LATE
    or never."""
    d = after + datetime.timedelta(days=1)
    while d.weekday() >= 5:               # 5=Sat, 6=Sun
        d += datetime.timedelta(days=1)
    return d


def push_due(rows, meta):
    """The phone-alert payload for positions reporting on the NEXT TRADING SESSION — the last
    moment a decision can still be made. Returns None when there is nothing to say.

    NOT `days_out == 1`. `_today()` is the latest MARKET date, so over a weekend it stays on
    Friday and a Monday reporter reads as 3 days out — the alert would never have fired for ANY
    Monday earnings. That bug would have missed every Monday reporter (2026-08-03) in exactly the way
    a print goes unseen, which is the whole reason this module exists."""
    # The next SESSION, not "+1 calendar day" — and never a same-day print, which has already
    # happened by the time the refresh runs after the close. Pushing "AXON reports today" at 5pm is
    # noise, and noise is what got FRAGILE silenced.
    nxt = next_session(datetime.date.fromisoformat(meta["asof"])).isoformat()
    tm = [r for r in rows if r["held"] and r["date"] == nxt]
    if not tm:
        return None
    names = ", ".join(f"{r['ticker']}" + (f" (${r['value']:,.0f})" if r.get("value") else "")
                      for r in tm)
    total = sum(r["value"] or 0 for r in tm)
    # Say the actual day. "Tomorrow" is a lie on a Friday run, and a wrong date on a risk alert
    # costs more trust than it saves characters.
    when = datetime.date.fromisoformat(nxt)
    label = when.strftime("%a %d %b")
    return {
        "title": f"Earnings {label}: {len(tm)} position(s) you own",
        "body": (f"{names}\n\nTotal ${total:,.0f} through a binary event on {label}. "
                 f"Decide BEFORE the print — after it you are reacting, not choosing. "
                 f"A beat is not a guarantee: BTSG beat and raised on 2026-07-31 and fell 18%."),
        "tickers": [r["ticker"] for r in tm],
    }


_SENT = ROOT / "cache" / "earnings_pushed.json"


def notify_due(dry_run=False):
    """Push ONE alert per (ticker, earnings date) — never the same print twice, or this becomes
    the next FRAGILE (47% of alerts, 93% false alarm, silenced 2026-07-28). Returns what was sent.
    A send failure RAISES into the caller's log; it must never look like a quiet all-clear."""
    rows, meta = upcoming()
    p = push_due(rows, meta)
    if not p:
        return None
    try:
        seen = json.loads(_SENT.read_text(encoding="utf-8"))
    except Exception:
        seen = {}
    nxt = next_session(datetime.date.fromisoformat(meta["asof"])).isoformat()
    due = [r for r in rows if r["held"] and r["date"] == nxt
           and seen.get(r["ticker"]) != r["date"]]
    if not due:
        return None
    if dry_run:
        return {"would_send": [r["ticker"] for r in due], "title": p["title"]}
    import alerts
    ok = alerts.notify(p["title"], p["body"], priority="high", tags="calendar,warning")
    if ok:
        for r in due:
            seen[r["ticker"]] = r["date"]
        _SENT.parent.mkdir(parents=True, exist_ok=True)
        _SENT.write_text(json.dumps(seen, indent=1), encoding="utf-8")
    else:
        log.warning("earnings_risk: ntfy push FAILED for %s — not marked as sent, will retry",
                    ", ".join(r["ticker"] for r in due))
    return {"sent": [r["ticker"] for r in due], "ok": bool(ok)}


def _cli():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import sys
    args = sys.argv[1:]
    if args and args[0] == "notify":
        r = notify_due(dry_run="--dry-run" in args)
        print(r or "nothing due (no held position reports tomorrow, or already pushed)")
        return
    days = int(args[0]) if args and args[0].isdigit() else HORIZON_DAYS
    rows, meta = upcoming(days)
    print(f"EARNINGS EXPOSURE — as of {meta['asof']}\n")
    print(to_text(rows, meta, limit=40))
    p = push_due(rows, meta)
    print("\nphone alert that would fire: " + (p["title"] if p else "none (nothing reports tomorrow)"))


if __name__ == "__main__":
    _cli()
