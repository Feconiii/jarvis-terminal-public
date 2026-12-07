"""Live signal pass (SHADOW MODE) — runs after each collector cycle on the droplet.
Builds a daily panel from stored yahoo_daily bars, overlays TODAY as a forming bar aggregated
from the intraday 15-min bars (so distribution-days/weak-close/etc. update live through the
session), computes both composites, steps the persistent state machine, and logs everything to
SQLite. NO alerts in shadow mode — the states table is the silent record we grade before
trusting it with the owner's phone."""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db, signals
from .state import StateMachine, LEVELS

ET = ZoneInfo("America/New_York")

# live cadence: persist = 2 × 10-min cycles (the anti-one-candle rule);
# cooldown = ~1 full session of calmer readings (39 cycles) per de-escalation step
LIVE_PERSIST = 2
LIVE_COOLDOWN = 39


def build_panel(conn, universe: list[str]) -> dict:
    panel = {}
    today = datetime.now(ET).strftime("%Y-%m-%d")
    for tk in universe:
        # any DAILY-bar source, not just Yahoo's: ^VIX3M now arrives as 'cboe_daily' because
        # Yahoo stopped serving it (2026-07-26). A source-specific filter here would store the
        # replacement feed and then never read it — silently keeping the signal dark.
        rows = conn.execute(
            """SELECT ts_utc, open, high, low, close, volume FROM bars
               WHERE ticker=? AND source IN ('yahoo_daily','cboe_daily') AND ts_utc < ?
               ORDER BY ts_utc""",
            (tk, today)).fetchall()
        if not rows:
            continue
        s = {"dates": [r["ts_utc"] for r in rows],
             "open": [r["open"] for r in rows], "high": [r["high"] for r in rows],
             "low": [r["low"] for r in rows], "close": [r["close"] for r in rows],
             "volume": [r["volume"] for r in rows]}
        # today's forming bar from intraday 15-min bars (UTC timestamps starting today ET)
        intra = conn.execute(
            """SELECT open, high, low, close, volume FROM bars
               WHERE ticker=? AND source='yahoo' AND ts_utc >= ? ORDER BY ts_utc""",
            (tk, today)).fetchall()
        if intra:
            s["dates"].append(today)
            s["open"].append(intra[0]["open"])
            s["high"].append(max(r["high"] for r in intra if r["high"] is not None))
            s["low"].append(min(r["low"] for r in intra if r["low"] is not None))
            s["close"].append(intra[-1]["close"])
            vols = [r["volume"] for r in intra if r["volume"]]
            s["volume"].append(sum(vols) if vols else None)
        panel[tk] = s
    return panel


def load_machine(conn) -> StateMachine:
    row = conn.execute("SELECT new_state FROM states ORDER BY ts_utc DESC LIMIT 1").fetchone()
    base = row["new_state"] if row else "NORMAL"
    if base.startswith("RECOVERY"):
        base = "FRAGILE"          # restart mid-recovery → conservative re-seed, counters reset
    return StateMachine(base if base in LEVELS else "NORMAL",
                        persist=LIVE_PERSIST, cooldown=LIVE_COOLDOWN)


def signal_pass(conn, cfg: dict, machine: StateMachine) -> str:
    from . import sync
    from pathlib import Path
    book = cfg["universe"]["book"]
    semis = cfg["universe"]["semis"]
    # live book from the latest pushed payload when present; config seed otherwise.
    # >7 days old → portfolio_fresh=0 on every state row (stale holdings never read as current)
    payload = sync.ingest(conn, Path(cfg["runtime_dir"]))
    uni = config.live_universe(conn, cfg)          # after ingest: a just-pushed buy is in the panel
    age = sync.payload_age_days(conn)
    portfolio_fresh = 1 if (age is not None and age <= 7) else 0
    if payload and payload.get("stocks"):
        book = [p["ticker"] for p in payload["stocks"]]
    breadth_uni = sorted(set(book + semis) - {"SOXX", "SMH"})
    panel = build_panel(conn, uni)
    d = datetime.now(ET).strftime("%Y-%m-%d")
    reading = signals.compute(panel, d, book, semis, breadth_uni)
    now = db.utcnow()
    conn.execute("INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?)",
                 (now, "tactical", reading["tactical"], reading["tactical"],
                  json.dumps(reading["subs"])))
    conn.execute("INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?)",
                 (now, "fragility", reading["fragility"], reading["fragility"],
                  json.dumps({"healing": reading["healing"]})))
    tr = machine.step(reading)
    if tr:
        conn.execute("INSERT INTO states VALUES (?,?,?,?,?,?,?,?)",
                     (now, tr["prev"], tr["new"], None, json.dumps(tr["evidence"]),
                      1, 1, portfolio_fresh))
        from . import alert
        alert.send_transition(conn, cfg, tr)   # no-ops (but records) while alerts disabled
    conn.commit()
    # profit-protect: overheating read on the CURRENT holdings (his #1 leak — giving back gains).
    # NOT a sell signal (overbought stays overbought — graded); a stop-tighten nudge on hot names.
    from . import overheating as OH
    hot = []
    for tk in book:
        r = OH.overheat_score(panel, tk, d)
        if r and r["score"] >= 50:
            st = OH.suggested_stop(panel, tk, d)
            top = max(r["subs"].items(), key=lambda kv: kv[1]["score"])
            hot.append({"ticker": tk, "score": r["score"], "stop": st,
                        "why": f"{top[0]}: {top[1]['detail']}"})
    hot.sort(key=lambda h: -h["score"])
    from . import alert as _A
    try:
        _A.check_overheat(conn, cfg, hot)      # fires a phone alert on names newly crossing hot
    except Exception:
        pass
    # per-sector strength heatmap (who's leading/lagging) — context for the briefs + dashboard
    try:
        from . import sectors as _SEC
        sectors_read = _SEC.sector_report(panel, d)
    except Exception:
        sectors_read = []
    # cross-asset / carry channels (2026-07-26) — the yen/dollar/Japan/EM/24-7 read Sentinel was
    # blind to. Context only (graded, unweighted) but REPORTED everywhere so the blind spot is
    # visibly closed rather than quietly closed.
    try:
        from . import crossasset as _CA
        cross_read = _CA.cross_asset_report(panel, d)
        sim = _CA.simultaneity(panel, d)
        cross_sim = {"score": round(sim[0], 1), "detail": sim[1]} if sim else None
    except Exception:
        cross_read, cross_sim = [], None
    # broadcast the full technical read (+ overheating + sectors) to the silent data channel
    # stale feeds ride along: a signal that silently drops out looks EXACTLY like a calm signal
    # on every downstream surface (snapshot, brief, dashboard). Frozen ^VIX3M read as "calm"
    # through the 7/20-7/24 drawdown for precisely that reason. Dark != quiet.
    # How many bets he ACTUALLY holds right now (concentration.py). Graded NOT predictive, so it
    # rides in the snapshot and the daily brief and is never allowed to buzz — its extremes cluster
    # at bottoms, and an alarm there would train him to sell the low.
    try:
        from . import concentration as CONC
        conc = CONC.read(panel, book)
    except Exception as e:
        db.log_health(conn, "concentration", False, 0, f"{type(e).__name__}: {e}")
        conc = None
    stale = reading.get("stale") or {}
    # THE SNAPSHOT the cloud brains read. Built once, shipped two ways (see datafeed.py):
    #   - git `sentinel-data` branch = the real channel. No size cap, nothing expires, and each
    #     publish is a commit, so "what did Claude see when it wrote that brief" stays answerable.
    #   - ntfy `{topic}-data` = a COMPACT redundant copy. The full version silently exceeded ntfy's
    #     4,096-byte cap (4,393B measured 2026-08-15) and was being converted to a file attachment,
    #     so the agents received the string "You received a file: attachment.json" for weeks.
    # `calls` rides along because the routines have to test his thesis against what HE decided, and
    # the droplet is the only place holding both. Never his cost basis or share counts — those stay
    # on the SSH channel; this branch is on GitHub.
    snap = {
        "ts_utc": now, "state": machine.state, "tactical": reading["tactical"],
        "fragility": reading["fragility"], "healing": reading["healing"],
        "portfolio_fresh": portfolio_fresh,
        "overheating": hot, "sectors": sectors_read, "stale_feeds": stale,
        "crossasset": cross_read, "crossasset_cluster": cross_sim,
        "concentration": conc,
        "calls": (payload or {}).get("calls") or {},
        "signals": {k: {"score": v["score"], "detail": v["detail"]}
                    for k, v in reading["subs"].items()}}
    from . import datafeed as _DF
    _A.publish_snapshot(cfg, _DF.compact(snap))
    # ---- ACTION CHECK — the layer that does not predict anything (2026-08-08).
    # Runs EVERY cycle, not only on a state transition, because a stop is crossed on the tape's
    # schedule and not on the state machine's. Both audits found the predictions weak and this
    # layer strong, so this is now the primary reason the phone is allowed to buzz.
    #
    # Suppressed unless the payload actually carries his calls (schema v2+). Before v2 the droplet
    # had no stops at all, which made every position read as "no stop ever set" — alerting on that
    # would invent alarm out of a missing file, the exact failure this project keeps auditing out.
    action_line = None
    plan = None                      # hoisted: the event detector reads it after this block
    fresh_px = {tk: panel[tk]["close"][-1] for tk in panel
                if panel[tk].get("close") and panel[tk]["close"][-1]}
    stocks = (payload or {}).get("stocks") or []
    try:
        from . import whatnow as WN
        calls = (payload or {}).get("calls") or {}
        if calls and stocks:
            plan = WN.build(machine.state, stocks, calls, tactical=reading["tactical"],
                            fragility=reading["fragility"], healing=reading["healing"],
                            hot=hot, prices=fresh_px)
            # state widens WHICH tiers qualify: in a confirmed breakdown, "no stop set" joins
            # "stop breached" on the phone. HIGH_RISK's vote moved here when it stopped buzzing.
            action_line = _A.check_actions(conn, cfg, plan, book_fresh=bool(portfolio_fresh),
                                           state=machine.state)
        else:
            db.log_health(conn, "action_check", False, 0,
                          "payload carries no calls (pre-v2 sync) — suppressed, not guessed")
    except Exception as e:
        db.log_health(conn, "action_check", False, 0, f"{type(e).__name__}: {e}")

    # ---- EARNINGS CHECK (2026-08-10) — the other alert with no forecast in it. A print is the
    # largest single-day risk in a book (e.g. BTSG beat, raised guidance, closed -18%) and until
    # schema v3 the droplet had no earnings dates at all. Fires at most once per (ticker, date),
    # only for the NEXT session, only when material vs equity — see earnings_watch.py.
    earn_line = None
    try:
        earnings = (payload or {}).get("earnings") or {}
        equity = ((payload or {}).get("account") or {}).get("equity")
        if earnings and stocks:
            earn_line = _A.check_earnings(conn, cfg, stocks, earnings, equity,
                                          book_fresh=bool(portfolio_fresh),
                                          state=machine.state, prices=fresh_px)
        else:
            db.log_health(conn, "earnings_check", False, 0,
                          "payload carries no earnings calendar (pre-v3 sync) — suppressed, "
                          "not reported as 'nothing scheduled'")
    except Exception as e:
        db.log_health(conn, "earnings_check", False, 0, f"{type(e).__name__}: {e}")

    # ---- EVENT QUEUE + DATA CHANNEL (2026-08-15) — what turns the eye into something with a brain
    # attached. Sentinel notices; the scheduled Claude routines interpret. Anything that HAPPENED
    # this cycle becomes a queued event carrying the facts the droplet already holds, and the whole
    # read is committed to the `sentinel-data` branch where the routines can actually fetch it.
    # Wrapped whole: a research-channel failure must never take down the collector.
    feed_line = None
    try:
        from . import events as _EV
        q = _EV.load(cfg["runtime_dir"])
        found = _EV.detect(panel=panel, today=d, state=machine.state, transition=tr,
                           payload=payload, plan=plan, hot=hot, concentration=conc,
                           prices=fresh_px, book_fresh=bool(portfolio_fresh), reading=reading)
        # an unmeasurable margin book is a health FAILURE, never silence (S1, 2026-11-13)
        miss = _EV.margin_input_missing(payload, bool(portfolio_fresh))
        if miss:
            db.log_health(conn, "margin_input_missing", False, 0, miss)
        # one margin event per real change, not one per day (2026-11-18)
        found = _EV.gate_margin(q, found, payload, bool(portfolio_fresh), now=now)
        found = _EV.gate_stop_breach(q, found, plan, bool(portfolio_fresh), now=now)
        q = _EV.merge(q, found, now=now)
        _EV.save(cfg["runtime_dir"], q)
        snap["open_events"] = len(q["open"])
        sha = _DF.publish(conn, snap, q["open"],
                          message=f"snapshot {now}" + (f" +{len(found)} event(s)" if found else ""))
        if found:
            feed_line = f"queued {len(found)}: {','.join(e['kind'] for e in found)}"
        elif sha:
            feed_line = f"feed {sha[:8]}"
    except Exception as e:
        db.log_health(conn, "events", False, 0, f"{type(e).__name__}: {e}")

    lit = [c["channel"] for c in cross_read if c.get("read") == "LIT"]
    return (f"tact={reading['tactical']} frag={reading['fragility']} "
            f"healing={reading['healing']} state={machine.state}"
            + (f"  hot:{','.join(h['ticker'] for h in hot if h['score']>=70)}" if any(h['score']>=70 for h in hot) else "")
            + (f"  X-ASSET:{','.join(lit)}" if lit else "")
            + (f"  STALE:{','.join(sorted(stale))}" if stale else "")
            + (f"  ** {action_line} **" if action_line else "")
            + (f"  ** {earn_line} **" if earn_line else "")
            + (f"  {feed_line}" if feed_line else "")
            + (f"  ** {tr['prev']} → {tr['new']} **" if tr else ""))
