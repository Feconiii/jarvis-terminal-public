"""
verdicts.py — the persistent store of Jarvis's RESEARCHED calls.

A grade is a number; a *verdict* is Jarvis's actual call after researching the
business + macro (BUY / ADD / HOLD / WATCH / TRIM / AVOID). The /jarvis skills
record their calls here so they PERSIST and surface on the dashboard — turning the
terminal from a screener into an advisor with a track record.

Accumulates (never wiped): the latest call for a ticker wins, but first_seen and the
price-at-first-call are kept, so the dashboard can show how the call has done since.

Data model (cache/verdicts.json):
{
  "updated_at": "YYYY-MM-DD",
  "verdicts": {
    "<TICKER>": {
      "ticker", "call", "conviction", "thesis",
      "price_at_call", "first_seen", "date", "source",
      "stop", "target", "buy_below"   # optional risk levels — see below
    }
  }
}

Risk levels (optional, set from the SAME technical read behind a call — never invented here):
  stop       — for BUY/HOLD (and SHORT, where it's the level ABOVE that breaks the short thesis):
               the price that breaks the thesis. A BUY without a stop is an undefined risk.
  target     — for BUY/HOLD/SHORT: the level that says "take profit / re-evaluate conviction".
  buy_below  — for WATCH: the pullback price that would flip it into an actionable buy.
Levels persist across call updates unless a new one is explicitly passed (same as thesis/conviction).
monitor.py compares daily closes against these and pushes a phone alert + dashboard banner on
breach/hit/entry — always framed as a "thesis check", never an auto-sell instruction.

CLI (this is what the skills run):
  python verdicts.py set NVDA BUY --conviction high --thesis "AI capex still early" \
      --stop 118 --target 165 --source jarvis
  python verdicts.py set VCYT WATCH --thesis "wait for a pullback" --buy-below 52
  python verdicts.py list
  python verdicts.py history          # closed/changed calls — the outcome ledger
  python verdicts.py clear NVDA
"""
import os
import sys
import json
import shlex
import argparse
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
# JARVIS_VERDICTS_STORE lets a verifier point the store at a temp file — the real ledger must
# never be touched by a test (scratch_verify_phone.py replays phone calls end to end).
STORE = Path(os.environ["JARVIS_VERDICTS_STORE"]) if os.environ.get("JARVIS_VERDICTS_STORE") \
    else ROOT / "cache" / "verdicts.json"

# The owner's vocabulary: BUY a name he doesn't own · HOLD or EXIT a position he owns ·
# SHORT a bearish/put idea. He's binary — full conviction or full exit, no trimming.
# WATCH = on-deck/not yet (a real on-deck call, tracked).
# AVOID = NOT a call — a suppression tag: a trap / dead-money name to hide from the idea
#   lists AND from the Calls scorecard. If the bearish view is actionable, use SHORT, not AVOID.
# COMPOUND = a BUY held on a MULTI-YEAR clock, with a stop but DELIBERATELY NO TARGET.
#   Added 2026-08-09 after measuring the gap between what this system surfaces and what
#   actually multiplies. The numbers that forced it:
#     - closed calls: median holding period 14 DAYS, mean 18, longest ever 48, none past 90;
#     - the best realised outcome across 17 closed calls was +16.7% (a 5x needs +400%);
#     - the names that actually did >=5x in this database took 3.2 YEARS;
#     - and calls were closing on "TARGET-HIT" — TWLO banked +9.3% in 6 days.
#   Every other bullish call carries a --target, and monitor.py pushes an alert when it
#   prints, so the architecture GUARANTEED winners got capped. A 10x cannot survive a
#   system that fires "success" at +30%. COMPOUND is the call that refuses a target:
#   the stop still does the risk work, the upside is left open, and the Calls tab judges
#   it on a multi-year clock instead of a two-week one.
CALLS = {
    "BUY": "BUY", "HOLD": "HOLD", "EXIT": "EXIT",
    "WATCH": "WATCH", "AVOID": "AVOID", "SHORT": "SHORT",
    "COMPOUND": "COMPOUND",
    "ADD": "BUY", "SELL": "EXIT", "TRIM": "EXIT", "PUT": "SHORT",
    "COMPOUNDER": "COMPOUND", "HOLDFOREVER": "COMPOUND",
}
# Calls that express a bullish, actionable position (as opposed to WATCH/AVOID/EXIT).
BULLISH = ("BUY", "HOLD", "COMPOUND")
CONVICTIONS = {"high", "med", "medium", "low"}


# Which way a call points. A call can only be judged against the move that happened AFTER it was
# made, so the price-at-call anchor has to reset whenever the DIRECTION changes (2026-09-08).
SIDE = {"BUY": 1, "HOLD": 1, "COMPOUND": 1, "EXIT": -1, "SHORT": -1, "WATCH": 0, "AVOID": 0}


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def load():
    try:
        if STORE.exists():
            return json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"updated_at": None, "verdicts": {}}


def save(store):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(store, indent=2), encoding="utf-8")


def _latest_close(ticker):
    """Latest close from the local DB — the price the call was made at."""
    try:
        from database import get_conn
        with get_conn() as c:
            r = c.execute("SELECT close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
                          "ORDER BY date DESC LIMIT 1", (ticker,)).fetchone()
        return round(float(r["close"]), 2) if r else None
    except Exception:
        return None


def _close_on(ticker, on_date):
    """Last close ON OR BEFORE a date — the price a call made on that day was made at. Used when
    a call recorded elsewhere (his phone) is applied here days later: the honest price-at-call
    is the close of the day he called it, not the day the laptop woke up. None if unknown."""
    if not on_date:
        return _latest_close(ticker)
    try:
        from database import get_conn
        with get_conn() as c:
            r = c.execute("SELECT close FROM daily_prices WHERE ticker=? AND date<=? AND close IS NOT NULL "
                          "ORDER BY date DESC LIMIT 1", (ticker, str(on_date)[:10])).fetchone()
        return round(float(r["close"]), 2) if r else None
    except Exception:
        return None


HISTORY_STORE = STORE.with_name(STORE.stem + "_history.json")


def _load_history():
    try:
        if HISTORY_STORE.exists():
            d = json.loads(HISTORY_STORE.read_text(encoding="utf-8"))
            return d if isinstance(d, list) else []
    except Exception:
        pass
    return []


def _save_history(entries):
    HISTORY_STORE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_STORE.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def history():
    """Closed/changed calls — the outcome ledger. Newest first."""
    return sorted(_load_history(), key=lambda e: e.get("closed_date", ""), reverse=True)


def validate_levels(call, ref, stop=None, target=None, buy_below=None):
    """Reject levels that are nonsense relative to the reference price (usually the
    latest close). A BUY/HOLD 'target' at/below the current price is born-hit — it fires
    a meaningless TARGET HIT the moment the monitor runs (the exact bug the 2026-07 analyst-
    mean backfill shipped). Only validates levels explicitly passed (not None), so a
    thesis-only update never trips over an old level. ref=None (no price data) skips."""
    if ref is None:
        return
    if call == "COMPOUND":
        # The whole point of this call type is that there is no ceiling. Accepting a target
        # here would quietly recreate the thing it exists to prevent.
        if target is not None:
            raise ValueError(
                "COMPOUND calls take NO target — that is the point of the call type. "
                "The measured problem was winners being capped: median hold 14 days, best "
                "outcome +16.7%, calls closing on TARGET-HIT. Set a --stop and leave the "
                "upside open, or use BUY if you actually want a take-profit level.")
        if stop is not None and stop >= ref:
            raise ValueError(f"COMPOUND stop {stop} is at/above the current price {ref} — "
                             f"it would breach instantly")
    elif call in ("BUY", "HOLD"):
        if target is not None and target <= ref:
            raise ValueError(f"{call} target {target} is at/below the current price {ref} — "
                             f"already hit; pick a real upside level or leave it unset")
        if stop is not None and stop >= ref:
            raise ValueError(f"{call} stop {stop} is at/above the current price {ref} — "
                             f"it would breach instantly")
    elif call == "SHORT":
        if target is not None and target >= ref:
            raise ValueError(f"SHORT target {target} is at/above the current price {ref}")
        if stop is not None and stop <= ref:
            raise ValueError(f"SHORT stop {stop} is at/below the current price {ref}")
    elif call == "WATCH":
        if buy_below is not None and buy_below >= ref:
            raise ValueError(f"WATCH buy-below {buy_below} is at/above the current price {ref} — "
                             f"it would trigger instantly")


class AvoidOverrideError(Exception):
    """Raised when lifting an AVOID suppression without saying so explicitly."""


def set_verdict(ticker, call, conviction="", thesis="", source="jarvis",
                 stop=None, target=None, buy_below=None, override_avoid=False,
                 price_at_call=None, as_of=None):
    """Record (or update) Jarvis's call on a ticker. Latest call wins; first_seen and
    the original price-at-call are preserved so we can track the call's performance.
    Optional risk levels (stop/target/buy_below) persist across updates unless a new
    value is explicitly passed. If the CALL itself changes (e.g. BUY -> HOLD -> EXIT,
    or WATCH -> AVOID), the OLD call is archived to the history ledger first — never
    silently overwritten — so the outcome of every past call stays auditable.

    LIFTING AN AVOID REQUIRES override_avoid=True (added 2026-07-29). AVOID is the only
    structural-trap protection this system has, and it was the ONLY verdict that could be
    erased with no trace: the archive rule below deliberately skipped old AVOIDs, so a later
    `set TICKER WATCH` silently deleted the suppression. That is exactly what happened to ROKU
    — AVOID'd for a Fox takeover capping it at $160/share, quietly overwritten with a
    fundamentals WATCH on 2026-06-27, then promoted to a 10% BUY in the model book on 07-29 with
    an arithmetically impossible $185 target. Nothing warned, and the archive held no record
    that a suppression had ever existed. The reason a trap was tagged does not expire because
    someone forgot it, so lifting one now has to be deliberate AND leaves a trail.

    REPLAY (2026-09-04): `price_at_call` / `as_of` let a call made elsewhere — his phone, applied
    by the laptop days later (inbox_apply.py) — keep the price and date it was actually made at.
    Without them a Tuesday call applied on Friday would be priced at Friday's close and the
    since-call return would start three days late. Neither changes anything when omitted."""
    tk = (ticker or "").upper().strip()
    call = CALLS.get((call or "").upper().strip())
    if not tk or not call:
        raise ValueError(f"need a ticker and a valid call ({'/'.join(sorted(set(CALLS)))})")
    conv = (conviction or "").lower().strip()
    conv = "med" if conv == "medium" else conv
    if conv and conv not in CONVICTIONS:
        conv = ""
    today = str(as_of)[:10] if as_of else _today()
    ref_price = price_at_call if price_at_call is not None else (
        _close_on(tk, today) if as_of else _latest_close(tk))
    store = load()
    store["updated_at"] = _today()
    ex = store["verdicts"].get(tk, {})
    validate_levels(call, ref_price, stop=stop, target=target, buy_below=buy_below)

    old_call = ex.get("call")
    # An AVOID may only be lifted deliberately. Refuse otherwise — a suppression that anything
    # can silently clear is not a suppression.
    if old_call == "AVOID" and call != "AVOID" and not override_avoid:
        raise AvoidOverrideError(
            f"{tk} is tagged AVOID (a trap/dead-money suppression), reason:\n"
            f"    \"{ex.get('thesis') or '(no reason recorded)'}\"\n"
            f"Refusing to change it to {call} silently. If that reason is genuinely dead (deal "
            f"terminated, thesis changed), re-verify it FIRST — `python deal_check.py {tk}` plus "
            f"the news — then pass --override-avoid to lift it on the record.")

    # Archive the OLD call whenever the call itself changes. A lifted AVOID is now archived TOO
    # (it used to be skipped on the reasoning that a suppression has no outcome to record) —
    # the point of the record is not the P&L, it is that the suppression existed and was lifted.
    if old_call and old_call != call:
        _save_history(_load_history() + [{
            "ticker": tk, "call": old_call, "conviction": ex.get("conviction", ""),
            "thesis": ex.get("thesis", ""), "price_at_call": ex.get("price_at_call"),
            "first_seen": ex.get("first_seen"), "closed_date": today,
            "close_reason": call, "price_at_close": ref_price,
        }])

    # RE-ANCHOR ON A DIRECTION CHANGE (2026-09-08). Keeping the first call's price is the right
    # rule while a view is CONTINUOUS (BUY -> HOLD is one long opinion, and re-pricing it at
    # today's lower close would be how a losing call gets its clock reset). It is the wrong rule
    # the moment the view REVERSES. On 2026-09-06 five EXIT calls were recorded on names that had
    # already fallen for eleven weeks; because each inherited its June anchor, the scorecard read
    # "5 of 5 EXITs working, 25% avoided" when two of them were two days old and had avoided
    # nothing, and one (CRWV) had actually risen 9% since the exit was called. A call cannot be
    # credited or blamed for a move that happened before it existed. So: when the call flips side
    # (long <-> exit/short, or off/onto the direction-less WATCH+AVOID), the OLD call is archived
    # with its own record and the NEW one starts its clock here, at today's price.
    flipped = bool(old_call) and SIDE.get(old_call, 0) != SIDE.get(call, 0)
    keep_price = ex.get("price_at_call") and not flipped
    store["verdicts"][tk] = {
        "ticker": tk, "call": call, "conviction": conv,
        "thesis": (thesis or "").strip()[:240],
        # the first call's price + date while the view holds; a reversal starts a fresh clock
        "price_at_call": ex.get("price_at_call") if keep_price else ref_price,
        "first_seen": (ex.get("first_seen") or today) if not flipped else today,
        "date": today, "source": source or "jarvis",
        # AVOID is a suppression, not a trade — it carries NO levels. Inheriting them made an
        # AVOID'd ROKU hold a $185 target that the takeover made impossible; monitor.py ignores
        # AVOID so nothing fired, but the number was still recorded as if it meant something, and
        # lifting the AVOID would have silently restored it.
        "stop": None if call == "AVOID" else (stop if stop is not None else ex.get("stop")),
        # COMPOUND carries NO target, ever — including on conversion. Converting a BUY to
        # COMPOUND is the main way this call type gets used ("stop capping this one"), and
        # the inherit-if-not-passed rule below would have silently restored the very ceiling
        # the conversion was meant to remove.
        "target": None if call in ("AVOID", "COMPOUND")
                  else (target if target is not None else ex.get("target")),
        "buy_below": None if call == "AVOID" else (buy_below if buy_below is not None
                                                  else ex.get("buy_below")),
    }
    save(store)
    return store["verdicts"][tk]


def clear(ticker):
    tk = (ticker or "").upper().strip()
    store = load()
    if tk in store.get("verdicts", {}):
        del store["verdicts"][tk]
        save(store)
        return True
    return False


def close(ticker, reason="CLOSED"):
    """Finish a call and BANK its outcome in the history ledger (unlike clear(), which
    deletes without a trace). Use when a call reached its conclusion — target hit, thesis
    played out, or a BUY idea that completed without an entry. AVOID has no outcome to
    record, so it just clears."""
    tk = (ticker or "").upper().strip()
    store = load()
    v = store.get("verdicts", {}).get(tk)
    if not v:
        return None
    if v.get("call") != "AVOID":
        _save_history(_load_history() + [{
            "ticker": tk, "call": v.get("call"), "conviction": v.get("conviction", ""),
            "thesis": v.get("thesis", ""), "price_at_call": v.get("price_at_call"),
            "first_seen": v.get("first_seen"), "closed_date": _today(),
            "close_reason": (reason or "CLOSED").upper().strip()[:40],
            "price_at_close": _latest_close(tk),
        }])
    del store["verdicts"][tk]
    save(store)
    return True


def all_verdicts():
    return load().get("verdicts", {})


def _cli():
    ap = argparse.ArgumentParser(description="Jarvis verdict store")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("set", help="record a call")
    s.add_argument("ticker")
    s.add_argument("call", help="BUY (new) / COMPOUND (multi-year, no target) / HOLD or EXIT "
                                "(owned) / SHORT (put) / WATCH / AVOID (suppress, not a call)")
    s.add_argument("--conviction", default="", help="high/med/low")
    s.add_argument("--thesis", default="", help="one-line reason for the call")
    s.add_argument("--source", default="jarvis", help="which skill made the call")
    s.add_argument("--stop", type=float, default=None, help="thesis-breaking price (BUY/HOLD/SHORT)")
    s.add_argument("--target", type=float, default=None, help="take-profit / re-evaluate price")
    s.add_argument("--buy-below", type=float, default=None, dest="buy_below",
                    help="pullback price that flips a WATCH into a buy")
    s.add_argument("--override-avoid", action="store_true", dest="override_avoid",
                    help="deliberately LIFT an AVOID suppression (re-verify the trap first; the "
                         "lift is archived to the history ledger)")
    sub.add_parser("list", help="show all calls")
    sub.add_parser("history", help="show closed/changed calls (the outcome ledger)")
    c = sub.add_parser("clear", help="remove a call WITHOUT recording an outcome (typos etc.)")
    c.add_argument("ticker")
    cl = sub.add_parser("close", help="finish a call and bank its outcome in the ledger")
    cl.add_argument("ticker")
    cl.add_argument("--reason", default="CLOSED", help="e.g. TARGET-HIT, THESIS-DONE")
    args = ap.parse_args()

    # PHONE GUARD (2026-09-03). The advisor skills now also run inside Claude cloud sessions started
    # from the owner's phone — a sandbox with this repo and NO cache/. Run there, this CLI would happily
    # create an empty jarvis.db, record the call with price_at_call=None into a verdicts.json that is
    # thrown away with the sandbox, and print "recorded". A call that vanishes silently is worse than
    # one refused loudly, so writes require the real terminal. jarvis_view.py is the read side.
    # 2026-09-05: the terminal moved to the droplet; the laptop is a MIRROR (cache/MIRROR_OF.json).
    # A write into a mirror is erased by the next pull, so it is refused the same way.
    sys.path.insert(0, str(ROOT))
    from terminal_host import is_mirror as _im
    _is_mirror = _im()
    if args.cmd in ("set", "close", "clear") and (not (ROOT / "cache" / "jarvis.db").exists() or _is_mirror):
        why = ("this machine is a MIRROR of the terminal (cache/MIRROR_OF.json)" if _is_mirror
               else "this machine does not hold the terminal (no cache/jarvis.db)")
        print(f"NOT RECORDED — {why}, so this call cannot be written or priced here.\n"
              "Record it through the outbox instead (it is queued to the host and applied within ~15 min):\n"
              f"  ! python jarvis_outbox.py {' '.join(shlex.quote(a) for a in sys.argv[1:])}")
        raise SystemExit(4)

    if args.cmd == "set":
        try:
            v = set_verdict(args.ticker, args.call, args.conviction, args.thesis, args.source,
                             stop=args.stop, target=args.target, buy_below=args.buy_below,
                             override_avoid=args.override_avoid)
        except AvoidOverrideError as e:
            print(f"REFUSED: {e}")
            raise SystemExit(2)
        levels = []
        if v.get("stop") is not None:
            levels.append(f"stop {v['stop']}")
        if v.get("target") is not None:
            levels.append(f"target {v['target']}")
        if v.get("buy_below") is not None:
            levels.append(f"buy-below {v['buy_below']}")
        print(f"recorded: {v['ticker']} {v['call']}"
              + (f" ({v['conviction']})" if v["conviction"] else "")
              + (f" @ {v['price_at_call']}" if v["price_at_call"] else "")
              + (f" [{', '.join(levels)}]" if levels else ""))
    elif args.cmd == "clear":
        print("removed" if clear(args.ticker) else "not found")
    elif args.cmd == "close":
        print(f"closed -> ledger ({args.reason})" if close(args.ticker, args.reason) else "not found")
    elif args.cmd == "history":
        h = history()
        print(f"{len(h)} closed calls:")
        for e in h:
            ret = None
            if e.get("price_at_call") and e.get("price_at_close"):
                ret = (e["price_at_close"] - e["price_at_call"]) / e["price_at_call"] * 100
            print(f"  {e['ticker']:6} {e['call']:6} -> {e.get('close_reason',''):6} "
                  f"{e.get('closed_date','')}  {('%+.1f%%' % ret) if ret is not None else '—':>8}  "
                  f"{e.get('thesis','')[:60]}")
    else:
        vs = all_verdicts()
        print(f"{len(vs)} verdicts (updated {load().get('updated_at')}):")
        for v in sorted(vs.values(), key=lambda x: x.get("date", ""), reverse=True):
            levels = []
            if v.get("stop") is not None:
                levels.append(f"stop {v['stop']}")
            if v.get("target") is not None:
                levels.append(f"tgt {v['target']}")
            if v.get("buy_below") is not None:
                levels.append(f"buy<{v['buy_below']}")
            print(f"  {v['ticker']:6} {v['call']:6} {v.get('conviction',''):4} "
                  f"{v.get('date','')}  {v.get('thesis','')[:60]}"
                  + (f"  [{', '.join(levels)}]" if levels else ""))


if __name__ == "__main__":
    _cli()
