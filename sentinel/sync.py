"""Portfolio sync — local terminal publishes a minimal versioned payload; the droplet ingests
it (ARCHITECTURE.md portfolio-sync design). Transport = the git repo itself is WRONG for this
(personal financial data must never be committed), so the payload travels over SSH:

    LOCAL (after a Robinhood re-sync):
        python -m sentinel.sync publish            # writes runtime/portfolio_payload.json
        scp it to jarvis@droplet:/opt/jarvis-sentinel/runtime/  (deploy/push_portfolio.sh)

    DROPLET (each cycle, automatic):
        live.build refreshes book from the latest ingested payload; stale payload → the
        portfolio_fresh flag on every state row goes 0 and survival math degrades honestly.

Payload schema v1: generated_utc, schema_version, source, stocks[{ticker, shares, avg_cost}],
account{equity, margin_loan, buying_power}  — margin fields None until the owner provides them
(missing ≠ 0: an unknown loan must never read as "no loan").

Schema v2 (2026-08-08) adds `calls` and per-stock `current_price`. WHY: the droplet could not
actually run the one layer measured to be worth anything. `whatnow` ranks the book using HIS
stops and HIS EXIT calls — and those live in cache/verdicts.json, which is gitignored and so
never reached the droplet. With `calls` empty, every position fell through to "no stop ever set",
i.e. the droplet's view of his book was not merely incomplete, it was WRONG in the direction that
manufactures alarm. Calls travel the same SSH channel as the holdings, never git.

Schema v3 (2026-08-10) adds `earnings` and REAL account numbers. Two fixes, same root cause —
data that exists locally and was being thrown away at the publish step:

  1. `account` was hardcoded to {equity: None, margin_loan: None, buying_power: None} under a
     comment saying the numbers "are NOT in portfolio.json". They ARE, and have been since the
     Robinhood MCP sync started writing an `account` block: total_value (net equity), cash (the
     loan, negative), buying_power. So the droplet has been blind to the size of the book not
     because the data was missing but because the publisher discarded it. Equity is what turns
     "$2,000 of XYZ reports tomorrow" into "17% of everything you have reports tomorrow", which is
     the only version that means anything. NOTE: these numbers are carried so exposure can be
     expressed as a PERCENTAGE OF HIS MONEY. No margin/maintenance logic is built on them.
  2. `earnings` — the verified calendar lives in the terminal's gitignored SQLite, so the droplet
     never had a single earnings date. It could watch a stop all day and had no idea the position
     was walking into a print that night. A print is the largest single-day risk in a book and
     Sentinel could not see it."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 3
ROOT = Path(__file__).resolve().parent.parent

# How far ahead to ship earnings dates. The droplet only ever alerts on the next session, but a
# fortnight of context lets it say "and 4 more this week" without another round trip.
EARNINGS_HORIZON_DAYS = 21

# The only verdict fields the droplet needs to replay his decisions. Deliberately NOT the thesis
# text — the droplet needs his LINES, not his reasoning, and a smaller payload is a smaller leak.
CALL_FIELDS = ("call", "conviction", "stop", "target", "buy_below")


def _calls() -> dict:
    """His calls + risk levels, so the droplet can rank the book by decisions he already made.
    Empty dict if unreadable — the droplet then suppresses action alerts rather than guessing."""
    vj = ROOT / "cache" / "verdicts.json"
    if not vj.exists():
        return {}
    try:
        raw = json.loads(vj.read_text(encoding="utf-8"))
    except Exception:
        return {}
    vs = raw.get("verdicts", raw)
    out = {}
    for tk, v in vs.items():
        if not isinstance(v, dict):
            continue
        out[tk] = {k: v.get(k) for k in CALL_FIELDS}
    return out


def _account(d: dict) -> dict:
    """Real account size from the Robinhood snapshot. Missing stays None — an unknown equity must
    never read as zero, because zero would make every position 'infinity% of the book'.

    Robinhood's field names are confusing enough to be worth pinning down here, since getting them
    backwards would silently mis-scale every percentage the droplet prints:
        total_value   = NET equity (what is actually his)          <- the denominator we want
        equity_value  = GROSS long stock market value
        cash          = the margin loan, as a NEGATIVE number
    """
    a = d.get("account") or {}
    cash = a.get("cash")
    equity = a.get("total_value")
    return {
        "equity": equity,
        "gross_long": a.get("equity_value"),
        # loan is the absolute value of negative cash; a POSITIVE cash balance means no loan (0.0),
        # and a missing field means unknown (None). Those are three different states, kept distinct.
        "margin_loan": (abs(cash) if (cash is not None and cash < 0)
                        else 0.0 if cash is not None else None),
        "buying_power": a.get("buying_power"),
        # the excess over the margin requirement (buying_power can be several times it); the
        # droplet's margin trigger measures the fall-to-call from it (2026-11-13 review, M1)
        "unleveraged_buying_power": a.get("unleveraged_buying_power"),
    }


def _earnings(tickers: set[str]) -> dict:
    """Upcoming earnings dates + each name's reaction character, for the exposures only.

    Ships the dates the terminal already verified (SEC/Yahoo, gitignored SQLite) plus how violently
    the name has historically moved on its OWN prints. The reaction profile rides along because the
    droplet cannot compute it — it has no earnings history — and a date without a magnitude is just
    a calendar entry. `reaction: None` is preserved and means UNKNOWN, never calm.

    Restricted to `tickers` (what he holds or has an open call on). The calendar covers the whole
    S&P 1500, and shipping 117 names so the droplet can use 6 is both payload bloat and needless
    leak surface — same reasoning as CALL_FIELDS omitting the thesis text.

    Any failure returns {} and the droplet then suppresses earnings alerts entirely rather than
    inferring "nothing scheduled" from "we could not read the file".
    """
    import datetime as _dt
    if not tickers:
        return {}
    try:
        from database import get_conn
    except Exception:
        return {}
    t0 = _dt.date.today()
    end = (t0 + _dt.timedelta(days=EARNINGS_HORIZON_DAYS)).isoformat()
    out: dict = {}
    try:
        with get_conn() as c:
            for r in c.execute("SELECT ticker, earnings_date FROM earnings_calendar "
                               "WHERE earnings_date>=? AND earnings_date<=? ORDER BY earnings_date",
                               (t0.isoformat(), end)):
                if r["ticker"] in tickers:
                    out.setdefault(r["ticker"], {"dates": []})["dates"].append(r["earnings_date"])
    except Exception:
        return {}
    try:
        import earnings_reaction as ERX
        for tk, row in out.items():
            p = ERX.get(tk)
            row["reaction"] = ({"n": p["n"], "median_abs": p["median_abs"], "worst": p["worst"]}
                               if p else None)
    except Exception:
        for row in out.values():
            row.setdefault("reaction", None)
    return out


def publish() -> Path:
    src = ROOT / "cache" / "portfolio.json"
    if not src.exists():
        raise SystemExit("cache/portfolio.json missing — run a Robinhood re-sync first")
    d = json.loads(src.read_text(encoding="utf-8"))
    calls = _calls()
    payload = {
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "schema_version": SCHEMA_VERSION,
        "source": "jarvis-terminal local sync",
        "account_synced_at": d.get("synced_at"),
        # current_price rides along so a droplet cycle that cannot reach fresh quotes still has a
        # price — but it is the SNAPSHOT price, and whatnow overrides it with a fresh close
        # whenever one exists (a stale price silently UNDER-reports stop breaches).
        "stocks": [{"ticker": p["ticker"], "shares": p.get("shares"),
                    "avg_cost": p.get("avg_cost"),
                    "current_price": p.get("current_price"),
                    "market_value": p.get("market_value")} for p in d.get("stocks", [])],
        "calls": calls,
        "account": _account(d),
        "earnings": _earnings({p["ticker"] for p in d.get("stocks", []) if p.get("ticker")}
                              | set(calls)),
    }
    out = ROOT / "runtime"
    out.mkdir(exist_ok=True)
    p = out / "portfolio_payload.json"
    p.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    n_stop = sum(1 for v in calls.values() if v.get("stop") is not None)
    acct, earn = payload["account"], payload["earnings"]
    n_react = sum(1 for e in earn.values() if e.get("reaction"))
    eq = f"${acct['equity']:,.0f}" if acct.get("equity") else "UNKNOWN"
    print(f"payload written: {p}  ({len(payload['stocks'])} stocks, "
          f"{len(calls)} calls / {n_stop} with a stop, "
          f"account snapshot {payload['account_synced_at']})")
    print(f"  equity {eq} · {len(earn)} name(s) with an earnings date "
          f"({n_react} characterised, {len(earn) - n_react} unknown reaction)")
    if not calls:
        print("  WARNING: no calls found — the droplet will SUPPRESS action alerts rather than "
              "treat every position as 'no stop set'.")
    if not earn:
        print("  WARNING: no earnings dates — the droplet will SUPPRESS earnings alerts rather "
              "than report 'nothing scheduled'.")
    if not acct.get("equity"):
        print("  WARNING: no equity figure — earnings exposure cannot be expressed as a % of "
              "your book; the droplet will report dollars only.")
    print("push with:  bash sentinel/deploy/push_portfolio.sh")
    return p


def ingest(conn, runtime_dir: Path) -> dict | None:
    """Droplet side: load the newest pushed payload into the portfolio table. Returns the
    payload or None. Freshness judgement happens at read time, not here."""
    p = Path(runtime_dir) / "portfolio_payload.json"
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    from . import db
    row = conn.execute("SELECT generated_utc FROM portfolio ORDER BY received_utc DESC LIMIT 1").fetchone()
    if row and row["generated_utc"] == d.get("generated_utc"):
        return d                                    # already ingested this one
    conn.execute("INSERT INTO portfolio VALUES (?,?,?,?)",
                 (db.utcnow(), d.get("generated_utc"), d.get("schema_version"), json.dumps(d)))
    conn.commit()
    return d


def payload_age_days(conn) -> float | None:
    """How old are the HOLDINGS — not how recently the payload was written.

    THE BUG THIS FIXES (2026-08-08). This used to measure `generated_utc`, i.e. when publish()
    last ran. But publish() re-stamps that on every run while wrapping whatever
    cache/portfolio.json happens to hold, and that file only changes on a manual Robinhood
    re-sync. So re-publishing a 13-day-old book reset the clock to zero and the droplet read it
    as current — the freshness guard measured the messenger, not the message.

    That matters now that action alerts exist: `portfolio_fresh` gates them, and the promise made
    was "a stale book never fires". On a stale holdings list the droplet can alert about a
    position he already sold — a false alarm generated by the very check meant to prevent one.
    Same family as the stale-price bug in whatnow.rank_positions: a number that looks fine.

    Falls back to `generated_utc` only for pre-v2 payloads that carry no book date, and even then
    prefers the OLDER of the two, since an unknown sync date must never read as fresher.
    """
    row = conn.execute(
        "SELECT generated_utc, payload_json FROM portfolio ORDER BY received_utc DESC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    from datetime import datetime as dt

    def _age(stamp):
        if not stamp:
            return None
        try:
            t = dt.fromisoformat(str(stamp))
        except ValueError:
            return None
        if t.tzinfo is None:                       # a bare date (synced_at) is midnight UTC
            t = t.replace(tzinfo=timezone.utc)
        return (dt.now(timezone.utc) - t).total_seconds() / 86400

    synced = None
    try:
        synced = (json.loads(row["payload_json"]) or {}).get("account_synced_at")
    except Exception:
        synced = None
    ages = [a for a in (_age(synced), _age(row["generated_utc"])) if a is not None]
    return max(ages) if ages else None             # the older reading wins — never the flattering one


FRESH_BOOK_DAYS = 7      # the same line signal_pass uses for portfolio_fresh


def fresh_book(conn, max_age_days: float = FRESH_BOOK_DAYS) -> list[str]:
    """The stock tickers in the latest pushed payload, IF that book is fresh; [] otherwise.

    The collector and the daily refresh used to price only config's hand-kept book list, so a
    new buy had no intraday bars until someone edited sentinel/config.py (ENVA, 2026-11-12:
    held, synced, and never priced). They now price config's list PLUS these names. A missing,
    unreadable or stale (> max_age_days) payload returns [] and so changes nothing - the config
    list stays the floor, and a weeks-old book cannot add names he sold long ago."""
    try:
        age = payload_age_days(conn)
        if age is None or age > max_age_days:
            return []
        row = conn.execute(
            "SELECT payload_json FROM portfolio ORDER BY received_utc DESC LIMIT 1").fetchone()
        stocks = (json.loads(row["payload_json"]) or {}).get("stocks") or []
        out = []
        for p in stocks:
            t = str((p or {}).get("ticker") or "").strip().upper()
            if t and t not in out:
                out.append(t)
        return out
    except Exception:
        return []


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "publish":
        publish()
    else:
        print(__doc__)
