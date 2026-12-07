"""EVENT QUEUE — what wakes the brain.

Sentinel is an eye. It reads the tape every ten minutes and it is measurably poor at PREDICTING
(8 real breakdowns caught against 18 missed; HIGH_RISK 54% wrong from the moment it fires). What
it is good at is NOTICING — a print landed, a line he set was crossed, a name gapped, the machine
flipped. Noticing is a fact; interpreting a fact is research, and research is what the scheduled
Claude routines are for.

This module is the join between the two. Every cycle the droplet asks "did anything HAPPEN?", and
anything that did becomes a queued event carrying all the facts the droplet already holds. A
routine picks the queue up from the `sentinel-data` branch, researches it, and writes a brief.

THREE RULES, because a queue is exactly the shape of thing that becomes noise:

  1. **An event is something that HAPPENED, never something that MIGHT.** "AMAT reported and the
     stock fell 5%" is an event. "Fragility is 62" is not — it is a reading, and readings are what
     the last three audits established this engine cannot be trusted to interpret alone. The one
     deliberate exception is `earnings_eve`, which asserts a published calendar date, not a view.

  2. **Deterministic ids, fired once.** `post_earnings:XYZ:2026-08-13` is the same id however many
     cycles see it. An event is queued once, closed when a brief cites it, and never re-queued.

  3. **Facts travel WITH the event.** The droplet ships position size, his own call, his stop, the
     price move, the reaction profile — everything it already knows. The routine should spend its
     research budget on what the droplet CANNOT know (what the print said, why the tape moved), not
     on rediscovering the book. Anything unmeasurable is `None`, which means UNKNOWN — never a
     plausible default, never zero, never "calm".

PRIORITY is urgency, not importance: 1 is "research this first". When several events are open, the
routine works the lowest number first and says out loud what it deferred.
"""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

# --------------------------------------------------------------------------- thresholds
SHOCK_PCT = 6.0            # single-session move on a held name that earns a research pass
SHOCK_PCT_DANGER = 4.5     # ... lower when the tape is already in a confirmed breakdown
EARNINGS_LOOKBACK_D = 4    # calendar days back to catch a print (covers a Friday-night report)
VIX_SPIKE_PCT = 15.0       # 1-day VIX jump that counts as a macro event (ARCHITECTURE.md §4)
CONCENTRATION_PCT = 35.0   # one correlated bloc over this share of equity
FALL_TO_CALL_PCT = 10.0    # a fall this small in his HOLDINGS would reach a margin call → survival event  # tune to taste
CLOSED_TTL_DAYS = 30       # how long a closed id is remembered before it may fire again
MARGIN_WORSE_PTS = 1.0     # the margin event re-queues only when the fall to a call is this many
                           # points SMALLER than the last one queued (or a quarter of it, near zero)

DANGER_STATES = ("FRAGILE", "DEFENSIVE", "HIGH_RISK")

PRIORITY = {
    "margin": 1, "post_earnings": 1,
    "stop_breach": 2, "danger_state": 2,
    "single_name_shock": 3, "recovery_confirmed": 3,
    "earnings_eve": 4, "overheating": 4,
    "concentration": 5, "macro_shock": 5,
}


# --------------------------------------------------------------------------- persistence
def _path(runtime_dir: str | Path) -> Path:
    return Path(runtime_dir) / "event_queue.json"


def load(runtime_dir: str | Path) -> dict:
    p = _path(runtime_dir)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            q = {"open": d.get("open") or [], "closed": d.get("closed") or {}}
            for k in ("margin_memo", "breach_memo"):     # gate_margin / gate_stop_breach
                if isinstance(d.get(k), dict):
                    q[k] = d[k]                          # never published (only q["open"] is)
            return q
        except Exception:
            pass
    return {"open": [], "closed": {}}


def save(runtime_dir: str | Path, q: dict) -> None:
    try:
        _path(runtime_dir).write_text(json.dumps(q, indent=1, default=str), encoding="utf-8")
    except Exception:
        pass


def merge(q: dict, found: list[dict], *, now: str) -> dict:
    """Fold freshly-detected events into the queue. Already-open and already-closed ids are
    dropped — an event fires once. Closed ids expire after CLOSED_TTL_DAYS so a name can legitimately
    report again next quarter."""
    cutoff = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=CLOSED_TTL_DAYS)).isoformat()
    q["closed"] = {k: v for k, v in (q.get("closed") or {}).items() if str(v) >= cutoff}
    seen = {e["id"] for e in q["open"]} | set(q["closed"])
    for e in found:
        if e["id"] not in seen:
            e["created_utc"] = now
            q["open"].append(e)
            seen.add(e["id"])
    q["open"].sort(key=lambda e: (e.get("priority", 9), e.get("created_utc", "")))
    return q


def close(q: dict, event_id: str, *, now: str) -> bool:
    """Mark an event researched. Called when a delivered brief cites the id.

    A brief on a stop breach covers every stop breach queued the same day (DISPATCH.md: several
    events of one kind on one day are ONE brief, citing one id and naming the rest), so the ones
    queued that day AT OR BEFORE the cited one close with it: those were certainly in the queue
    the routine read. One queued later stays open (at worst briefed once more, never silenced).
    Before 2026-11-18 only the cited id closed and the rest were briefed again."""
    before = len(q["open"])
    hit = [e for e in q["open"] if e["id"] == event_id]
    q["open"] = [e for e in q["open"] if e["id"] != event_id]
    q.setdefault("closed", {})[event_id] = now
    if hit and hit[0].get("kind") == "stop_breach":
        at = str(hit[0].get("created_utc") or "")
        sib = [e for e in q["open"] if e.get("kind") == "stop_breach" and at
               and str(e.get("created_utc") or "")[:10] == at[:10]
               and str(e.get("created_utc") or "") <= at]
        q["open"] = [e for e in q["open"] if e not in sib]
        for e in sib:
            q["closed"][e["id"]] = now
    return len(q["open"]) < before


def _margin_needed_drop(last: float) -> float:
    """How much smaller the fall to a call must get, vs the last one queued, to count as
    materially worse: MARGIN_WORSE_PTS, or a quarter of what was left when that is smaller (so a
    1.5% cushion is not blind until it reads 0.5%), never under 0.25 of a point."""
    return min(MARGIN_WORSE_PTS, max(0.25, round(last * 0.25, 2)))


BREACH_SEED_DAYS = 4       # deploy seed: a breach event this recent (covers a weekend) = already queued


def _bid_ticker(event_id: str) -> str:
    """'stop_breach:AMAT:2026-11-18' (or ...:2026-11-18#2) -> 'AMAT'."""
    parts = str(event_id).split(":")
    return parts[1] if len(parts) >= 3 else ""


def gate_stop_breach(q: dict, found: list[dict], plan: dict | None, book_fresh: bool, *,
                     now: str) -> list[dict]:
    """ONE stop-breach event per crossing, not one per day (2026-11-18).

    detect() reports every held name past his line on every cycle, and the id carried the date,
    so a name that stayed below its stop re-queued each morning (dozens open for a handful of
    names) and the routine briefed the same breaches every run. This gate keeps
    q["breach_memo"] keyed "TICKER:tier" (tier 1 = EXIT call still held, 2 = below his stop) and
    lets an event through only for a NEW crossing or a NEW line (his stop moved). A crossing
    re-arms on the same rule as the phone alert (alert.check_actions): the name SEEN back on the
    other side of the line, on fresh prices, for REARM_MINUTES straight; a gap over
    MAX_UNSEEN_MINUTES, a crossed check or an unseen check restarts that clock. A stale book or a
    missing plan is unknown and leaves the memo alone. At most one stop-breach event per ticker
    is ever open (a newer one supersedes it). Mutates q; returns `found` minus what it held back.
    """
    if not book_fresh or not plan:
        return found
    from .alert import MAX_UNSEEN_MINUTES, REARM_MINUTES, _observed_clear
    t = _dt.datetime.fromisoformat(now)
    rows = {r.get("ticker"): r for r in (plan.get("ranked") or [])}
    mine = {}
    for e in found:
        if e.get("kind") == "stop_breach":
            f = e.get("facts") or {}
            mine.setdefault(f"{f.get('ticker')}:{f.get('tier')}", e)
    rest = [e for e in found if e.get("kind") != "stop_breach"]
    first = not isinstance(q.get("breach_memo"), dict)
    if first:
        q["breach_memo"] = {}
    memo: dict = q["breach_memo"]

    if first:
        # Deploy: a breach already queued or researched in the last few days is THIS crossing;
        # record it silently instead of briefing it once more.
        recent = (t - _dt.timedelta(days=BREACH_SEED_DAYS)).isoformat()
        seen = {}
        for e in q.get("open") or []:
            if e.get("kind") == "stop_breach" and str(e.get("created_utc") or "") >= recent:
                seen[_bid_ticker(e["id"])] = e["id"]
        for k, v in (q.get("closed") or {}).items():
            if k.startswith("stop_breach:") and str(v) >= recent:
                seen.setdefault(_bid_ticker(k), k)
        for key, ev in mine.items():
            tk = key.rpartition(":")[0]
            if tk in seen:
                memo[key] = {"id": seen[tk], "stop": (ev.get("facts") or {}).get("stop"),
                             "queued": None, "seeded": now,
                             "clear_since": None, "clear_seen": None}

    # re-arm: the same seen-clear clock as the phone alert
    for key in list(memo):
        ent = memo[key]
        if key in mine or not _observed_clear(key, rows):
            ent["clear_since"], ent["clear_seen"] = None, None
            continue
        since, last = ent.get("clear_since"), ent.get("clear_seen")
        ent["clear_seen"] = now
        try:
            gone = (t - _dt.datetime.fromisoformat(since)).total_seconds() / 60
            gap = (t - _dt.datetime.fromisoformat(last)).total_seconds() / 60
        except (TypeError, ValueError):
            gone = gap = None
        if gone is None or gap is None or gap > MAX_UNSEEN_MINUTES:
            ent["clear_since"] = now
            continue
        if gone >= REARM_MINUTES:
            memo.pop(key)

    out = []
    taken = {e["id"] for e in q.get("open") or []} | set(q.get("closed") or {})
    for key, ev in mine.items():
        f = ev.setdefault("facts", {})
        ent = memo.get(key)
        if ent and (f.get("tier") == 1 or ent.get("stop") == f.get("stop")):
            continue                            # same crossing, same line: already queued
        f["why_now"] = ("new crossing" if not ent else
                        f"his stop moved from {ent.get('stop')} to {f.get('stop')} and is crossed")
        base, n = ev["id"], 2
        while ev["id"] in taken:
            ev["id"], n = f"{base}#{n}", n + 1
        taken.add(ev["id"])
        memo[key] = {"id": ev["id"], "stop": f.get("stop"), "queued": now,
                     "clear_since": None, "clear_seen": None}
        out.append(ev)

    # at most one open stop-breach event per ticker: the newest (incoming beats queued)
    newest = {}
    for e in (q.get("open") or []) + out:
        if e.get("kind") == "stop_breach":
            tk, when = _bid_ticker(e["id"]), str(e.get("created_utc") or "~")   # "~" = incoming
            if tk not in newest or when >= newest[tk][0]:
                newest[tk] = (when, e["id"])
    newest = {tk: v[1] for tk, v in newest.items()}
    drop = [e for e in q.get("open") or [] if e.get("kind") == "stop_breach"
            and newest.get(_bid_ticker(e["id"])) != e["id"]]
    if drop:
        q["open"] = [e for e in q["open"] if e not in drop]
        for e in drop:
            q.setdefault("closed", {})[e["id"]] = now
    return rest + out


def gate_margin(q: dict, found: list[dict], payload: dict | None, book_fresh: bool, *,
                now: str) -> list[dict]:
    """ONE margin event per real change, not one per day (2026-11-18).

    `detect()` reports the margin reading every cycle it is inside FALL_TO_CALL_PCT. Its id used to
    be the date, so the same figures — frozen at the last book sync — re-queued every morning
    under a new id and became the same priority-1 brief and push each day (margin:2026-11-13,
    -16, -17, -18, all on the 11-13 sync). This gate keeps the last QUEUED figure in
    q["margin_memo"] and lets a margin event through only when:
      - the book has just come inside the zone (first time, or after it was seen out of it);
      - there is no excess left at all (at a call) and there was some last time; or
      - the fall to a call is materially smaller than the last queued one (_margin_needed_drop).
    The baseline is the last figure QUEUED, not the last seen, so slow drift still fires. An
    unknown (stale book, missing excess) leaves the memo alone: unknown is not "out of the zone".
    A new margin event replaces an unresearched older one, so at most one is ever open.
    Mutates q (memo, superseded events); returns `found` minus any margin event it held back.
    """
    if not book_fresh:
        return found
    acct = (payload or {}).get("account") or {}
    loan, excess = acct.get("margin_loan"), acct.get("unleveraged_buying_power")
    memo = q.get("margin_memo")
    if loan is not None and loan <= 0:
        q["margin_memo"] = {"fall_to_call_pct": None, "out_since": now}     # no loan, no call
        return found
    if loan is None or excess is None:
        return found                                                       # unmeasurable
    fall = 0.0 if excess <= 0 else round(excess / (loan + excess) * 100, 1)
    if fall > FALL_TO_CALL_PCT:
        q["margin_memo"] = {"fall_to_call_pct": None, "out_since": now}     # seen out of the zone
        return found
    mine = [e for e in found if e.get("kind") == "margin"]
    if not mine:
        return found
    rest = [e for e in found if e.get("kind") != "margin"]
    ev = mine[0]

    if memo is None:
        # First run of this gate (deploy). If a margin event was already queued or researched on
        # THESE figures (its time is at or after the book sync), he has had this push: record the
        # baseline silently instead of sending it once more.
        synced = str((payload or {}).get("generated_utc") or "")
        times = [str(e.get("created_utc") or "") for e in q.get("open") or []
                 if e.get("kind") == "margin"]
        times += [str(v) for k, v in (q.get("closed") or {}).items() if k.startswith("margin:")]
        if synced and any(t >= synced for t in times):
            q["margin_memo"] = {"fall_to_call_pct": fall, "id": None, "seeded": now}
            return rest
        last = None
    else:
        last = memo.get("fall_to_call_pct")

    if last is None:
        why = "entered"                         # first time inside the zone, or back inside it
    elif fall <= 0 < last:
        why = "at_call"
    elif last - fall >= _margin_needed_drop(last) - 1e-9:
        why = "worse"
    else:
        return rest                             # same state, no material change: already told

    ev["facts"]["previous_fall_to_call_pct"] = last
    ev["facts"]["why_now"] = {
        "entered": "first reading inside the margin zone since it was last out of it",
        "at_call": "no excess left: at a margin call",
        "worse": f"cushion shrank from {last}% to {fall}% since the last margin brief"}[why]
    taken = {e["id"] for e in q.get("open") or []} | set(q.get("closed") or {})
    base, n = ev["id"], 2
    while ev["id"] in taken:                    # same day, same figure, real change (out -> in)
        ev["id"], n = f"{base}#{n}", n + 1
    # replace an older margin event nobody has researched yet: one margin brief, on the new figures
    old = [e for e in q.get("open") or [] if e.get("kind") == "margin"]
    if old:
        q["open"] = [e for e in q["open"] if e.get("kind") != "margin"]
        for e in old:
            q.setdefault("closed", {})[e["id"]] = now
    q["margin_memo"] = {"fall_to_call_pct": fall, "id": ev["id"], "queued": now, "why": why}
    return rest + [ev]


# --------------------------------------------------------------------------- helpers
def _last_two(panel: dict, tk: str):
    s = (panel or {}).get(tk) or {}
    c = [x for x in (s.get("close") or []) if x]
    return (c[-2], c[-1]) if len(c) >= 2 else (None, None)


def _chg_pct(panel: dict, tk: str) -> float | None:
    prev, cur = _last_two(panel, tk)
    return round((cur / prev - 1) * 100, 2) if prev and cur else None


def _pos(stocks: list[dict], tk: str) -> dict | None:
    for s in stocks or []:
        if s.get("ticker") == tk:
            return s
    return None


def _value(stock: dict | None, prices: dict | None) -> float | None:
    if not stock:
        return None
    px = (prices or {}).get(stock.get("ticker")) or stock.get("current_price")
    sh = stock.get("shares")
    return round(sh * px, 2) if (sh and px) else stock.get("market_value")


def _pct_equity(value: float | None, equity: float | None) -> float | None:
    """Share of NET equity. None when either side is unknown — a percentage of an unknown
    denominator is the kind of confident-looking number that gets acted on."""
    if value is None or not equity:
        return None
    return round(value / equity * 100, 1)


def _call_block(calls: dict, tk: str) -> dict:
    c = (calls or {}).get(tk) or {}
    return {"call": c.get("call"), "conviction": c.get("conviction"),
            "stop": c.get("stop"), "target": c.get("target")}


def margin_input_missing(payload: dict | None, book_fresh: bool) -> str | None:
    """Why the margin check cannot run on a fresh, borrowed-on book — or None when it can (or
    does not apply). The margin event needs unleveraged buying power; a book that has a loan but
    no such figure is UNMEASURED, and that must reach the health board rather than read as calm
    (2026-11-13 review, S1). The caller (live.py) owns the database and logs it."""
    if not book_fresh:
        return None
    acct = (payload or {}).get("account") or {}
    loan = acct.get("margin_loan")
    if loan and loan > 0 and acct.get("unleveraged_buying_power") is None:
        return ("fresh book has a margin loan but no unleveraged_buying_power - the fall-to-call "
                "cannot be measured; re-sync with the current sentinel/sync.py")
    return None


# --------------------------------------------------------------------------- detectors
def detect(*, panel: dict, today: str, state: str, transition: dict | None,
           payload: dict | None, plan: dict | None, hot: list | None,
           concentration: dict | None, prices: dict | None,
           book_fresh: bool, reading: dict | None = None) -> list[dict]:
    """Everything that happened this cycle, as queueable events.

    `book_fresh` False suppresses every BOOK event (post-earnings, stops, shocks, margin): a fact
    about a position derived from a two-week-old holdings sync is not a fact about today. Tape and
    state events still fire — those do not depend on the book being current.
    """
    payload = payload or {}
    stocks = payload.get("stocks") or []
    calls = payload.get("calls") or {}
    earnings = payload.get("earnings") or {}
    equity = ((payload.get("account") or {}).get("equity"))
    out: list[dict] = []
    danger = state in DANGER_STATES

    def add(kind: str, ident: str, **facts):
        out.append({"id": f"{kind}:{ident}", "kind": kind, "priority": PRIORITY.get(kind, 9),
                    "state_at_detection": state, "facts": facts})

    # ---- 1. POST-EARNINGS — a gap after a print (2026-08-14). The droplet knew the print was coming, saw
    # the stop break the next day, and never once read what the print said. A reported result is a
    # FACT; comparing it against the thesis he already wrote down is bookkeeping, not prediction.
    if book_fresh and earnings:
        t0 = _dt.date.fromisoformat(today)
        for tk, e in earnings.items():
            st = _pos(stocks, tk)
            if not st:
                continue
            for ds in sorted(set(e.get("dates") or [])):
                try:
                    d = _dt.date.fromisoformat(str(ds)[:10])
                except ValueError:
                    continue
                if 0 <= (t0 - d).days <= EARNINGS_LOOKBACK_D:
                    val = _value(st, prices)
                    add("post_earnings", f"{tk}:{ds}", ticker=tk, reported=str(ds),
                        shares=st.get("shares"), avg_cost=st.get("avg_cost"),
                        value=val, pct_equity=_pct_equity(val, equity),
                        price_now=(prices or {}).get(tk) or st.get("current_price"),
                        move_since_1d=_chg_pct(panel, tk),
                        his_call=_call_block(calls, tk),
                        reaction_profile=e.get("reaction"))

    # ---- 2. STOP BREACH / EXIT OVERDUE — his own lines, replayed. whatnow already ranks these;
    # tiers 1-2 are the ones with a decision already made behind them.
    if book_fresh and plan:
        for r in (plan.get("ranked") or []):
            if r.get("tier") in (1, 2):
                tk = r.get("ticker")
                add("stop_breach", f"{tk}:{today}", ticker=tk, tier=r.get("tier"),
                    reason="EXIT call still held" if r["tier"] == 1 else "below his own stop",
                    value=r.get("value"), pct_equity=_pct_equity(r.get("value"), equity),
                    stop=r.get("stop"), price_now=(prices or {}).get(tk),
                    move_1d=_chg_pct(panel, tk), his_call=_call_block(calls, tk))

    # ---- 3. SINGLE-NAME SHOCK — a held name gapped and it was NOT a print (a print is event #1's
    # job; queueing both would research the same move twice and buzz him twice for one thing).
    if book_fresh:
        lim = SHOCK_PCT_DANGER if danger else SHOCK_PCT
        t0 = _dt.date.fromisoformat(today)
        for st in stocks:
            tk = st.get("ticker")
            ch = _chg_pct(panel, tk)
            if ch is None or abs(ch) < lim:
                continue
            near_print = any(
                abs((t0 - _dt.date.fromisoformat(str(x)[:10])).days) <= 3
                for x in ((earnings.get(tk) or {}).get("dates") or [])
                if str(x)[:10].count("-") == 2)
            if near_print:
                continue
            val = _value(st, prices)
            add("single_name_shock", f"{tk}:{today}", ticker=tk, move_1d=ch,
                value=val, pct_equity=_pct_equity(val, equity),
                price_now=(prices or {}).get(tk) or st.get("current_price"),
                avg_cost=st.get("avg_cost"), his_call=_call_block(calls, tk),
                threshold_used=lim)

    # ---- 4/5. STATE TRANSITIONS. These three states are SILENCED on the phone because as
    # forecasts they are 55-76% wrong (see alert.PUSH_STATES) and there was no way to tell a real
    # breakdown from the machine twitching. That is precisely the judgment a research pass can make,
    # so the transition queues an event instead of buzzing: Claude adjudicates, and only a verdict
    # of "real" reaches his phone. This reclaims three dead signals rather than adding a new alarm.
    if transition:
        new = transition.get("new")
        if new in DANGER_STATES:
            add("danger_state", f"{new}:{today}", new_state=new,
                prev_state=transition.get("prev"),
                tactical=transition.get("tactical"), fragility=transition.get("fragility"),
                evidence=transition.get("evidence"),
                note=("This state machine is 55-76% wrong as a forecast. Your job is to decide "
                      "whether a real story is behind it, not to relay the score."))
        elif new == "RECOVERY_CONFIRMED":
            add("recovery_confirmed", f"{today}", new_state=new,
                prev_state=transition.get("prev"),
                tactical=transition.get("tactical"), fragility=transition.get("fragility"),
                evidence=transition.get("evidence"))

    # ---- 6. EARNINGS EVE — the one forward-looking entry, and it asserts a published date rather
    # than a view. Delegated to earnings_watch so the materiality gate stays in one place.
    if book_fresh and earnings and stocks:
        try:
            from . import earnings_watch as EW
            rows = EW.upcoming(stocks, earnings, equity, prices=prices)
            due = EW.due_next_session(rows)
            fire, reason = EW.material(due, state)
            for r in (fire or []):
                add("earnings_eve", f"{r['ticker']}:{r['date']}", ticker=r["ticker"],
                    reports=r["date"], value=r.get("value"),
                    pct_equity=_pct_equity(r.get("value"), equity),
                    materiality=reason, his_call=_call_block(calls, r["ticker"]),
                    reaction_profile=(earnings.get(r["ticker"]) or {}).get("reaction"))
        except Exception:
            pass

    # ---- 7. OVERHEATING — graded 2026-07-23: selling hot names HURTS (they keep running), but
    # their drawdowns are deeper. So this is a stop-TIGHTEN research pass, never a sell.
    for h in (hot or []):
        if h.get("score", 0) >= 70:
            tk = h.get("ticker")
            st = _pos(stocks, tk)
            val = _value(st, prices)
            add("overheating", f"{tk}:{today}", ticker=tk, score=h.get("score"),
                why=h.get("why"), suggested_stop=h.get("stop"), value=val,
                pct_equity=_pct_equity(val, equity), his_call=_call_block(calls, tk),
                note="Stop-tighten framing ONLY. Overbought stays overbought — never recommend "
                     "selling a winner that is still running.")

    # ---- 8. MACRO SHOCK — vol expansion or credit appetite draining. Tape-level, so it fires
    # regardless of book freshness.
    vix_chg = _chg_pct(panel, "^VIX")
    if vix_chg is not None and vix_chg >= VIX_SPIKE_PCT:
        _, vix_now = _last_two(panel, "^VIX")
        add("macro_shock", f"vix:{today}", channel="volatility", vix_move_1d=vix_chg,
            vix_level=round(vix_now, 2) if vix_now else None,
            credit=((reading or {}).get("subs") or {}).get("credit", {}).get("detail"))

    # ---- 9. CONCENTRATION — graded NOT predictive, so it never buzzes on its own; its extremes
    # cluster at bottoms and an alarm there would train him to sell the low. As a research event it
    # is fine: the July wipeout was a correlation failure, not a selection failure.
    if book_fresh and concentration:
        top = concentration.get("top_bloc_pct")
        if top is not None and top >= CONCENTRATION_PCT:
            add("concentration", f"{today}", top_bloc_pct=top,
                independent_bets=concentration.get("independent_bets"),
                blocs=concentration.get("blocs"),
                note="Context, not an alarm. Concentration extremes cluster at bottoms — do NOT "
                     "turn this into a sell recommendation.")

    # ---- 10. MARGIN / SURVIVAL — the highest-consequence unwatched number in the whole project
    # (JARVIS_ROADMAP #1). Fires only when equity is actually known: a cushion computed against an
    # unknown denominator is worse than no cushion at all.
    #
    # The number is the fall IN HIS HOLDINGS (all by the same %) that would use up the excess and reach a margin call:
    # excess / (loan + excess). With gross long G, loan L and maintenance rate m, the excess is
    # X = G(1-m) - L, and a fall d reaches the call when G(1-d)(1-m) = L, so d = X / (L + X).
    # Excess = Robinhood's unleveraged buying power. The old rule (buying power / net equity <= 15%)
    # measured the wrong thing: buying power can be several times the excess, so it could read a large
    # cushion and stay silent while a small fall reached a call (2026-11-13 review, M1). If unleveraged buying power is the
    # excess over the INITIAL requirement, the true distance is larger, so this reads early, never
    # late. Arithmetic at sync time, not a forecast; no excess field or no loan figure -> no event.
    if book_fresh:
        acct = payload.get("account") or {}
        eq, loan = acct.get("equity"), acct.get("margin_loan")
        excess = acct.get("unleveraged_buying_power")
        if loan and loan > 0 and excess is not None:
            fall = 0.0 if excess <= 0 else round(excess / (loan + excess) * 100, 1)
            if fall <= FALL_TO_CALL_PCT:
                # the figure is in the id so each real change is its own event (gate_margin)
                add("margin", f"{today}:{fall}", equity=eq, margin_loan=loan, excess=excess,
                    buying_power=acct.get("buying_power"), gross_long=acct.get("gross_long"),
                    fall_to_call_pct=fall,
                    leverage=(round(acct["gross_long"] / eq, 2)
                              if acct.get("gross_long") and eq else None),
                    note="A fall of about this much in your holdings (all by the same %) would reach a "
                         "margin call. The book moves ~beta x the market, so the market move that "
                         "does it is smaller. Figures from the last book sync. Arithmetic, not a "
                         "forecast.")

    return out
