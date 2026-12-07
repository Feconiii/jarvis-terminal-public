"""Sentinel phone alerts — ntfy.sh push (keyless), same channel pattern as the terminal's
alerts.py. OFF by default (config alerts.enabled) until shadow mode is graded: an alarm you
don't yet trust trains you to ignore alarms, which is worse than no alarm.

Rules (ARCHITECTURE.md §6):
- one alert per state TRANSITION only — never per reading
- hard cap per day (default 4); when the cap hits, the suppression itself is logged
- every alert: what changed, top evidence in plain English, what confirms vs invalidates
- severity → ntfy priority (HIGH_RISK/DEFENSIVE = high, recovery = default)
"""
from __future__ import annotations

import json
import urllib.request

from . import db

CONFIRM = {
    "WATCH": "More weak closes / breadth loss would confirm; two calm sessions clears it.",
    "FRAGILE": "Failed bounces or leaders making new lows together would confirm breakdown. "
               "NO NEW BUYING / NO NEW MARGIN until this clears.",
    "DEFENSIVE": "Breakdown active. Review weakest recent adds. Continuation would show as "
                 "weak closes + expanding lows; reclaiming 20-day lines invalidates.",
    "HIGH_RISK": "Full defensive posture. Protect maintenance cushion first. Any bounce is "
                 "suspect until breadth actually heals (healing count ≥3).",
    "RECOVERY_WATCH": "Selling pressure easing — do NOT chase the first bounce. Confirmation "
                      "needs breadth healing + leaders reclaiming trend.",
    "RECOVERY_CONFIRMED": "Recovery confirmed by positive evidence. Tactical re-entry can be "
                          "considered, gradually — not all at once.",
}

# Alert priority. FRAGILE was demoted to silent 2026-07-26; DEFENSIVE 2026-08-08 — see PUSH_STATES.
_PRIORITY = {"HIGH_RISK": "urgent", "DEFENSIVE": "low", "FRAGILE": "low",
             "RECOVERY_CONFIRMED": "default", "RECOVERY_WATCH": "default", "WATCH": "low",
             "NORMAL": "default"}

# WHICH STATES EARN A PHONE PUSH — measured, and RE-measured (`python3 -m sentinel.grade_states`).
#
# The 2026-07-26 audit silenced FRAGILE on these numbers: FRAGILE 93% false alarm, DEFENSIVE 68%,
# HIGH_RISK 14%. Re-running it on 2012-2026 (3,670 sessions, 92 closed episodes) exposed that
# those numbers came from the FLATTERING measure — deepest peak-to-trough INSIDE the episode,
# which credits an alert for damage that had already happened before it fired.
#
# Graded instead from the moment the phone actually buzzes — "it fired; what happened to my money
# FROM THERE?", which is the only version that can justify an interruption:
#
#                     FROM ALERT                    IN WINDOW (the old, kinder measure)
#   FRAGILE     42 eps  76% false alarm  -4.1%       50% false alarm  -6.4%
#   DEFENSIVE   30 eps  73% false alarm  -3.6%       47% false alarm  -5.9%
#   HIGH_RISK   20 eps  55% false alarm  -5.6%       25% false alarm  -8.6%
#
# TWO consequences, and the second one is uncomfortable:
#
#  1. DEFENSIVE is silenced (2026-08-08). At 73% false alarm for an average -3.6% it is the same
#     disease FRAGILE had, one level up: three buzzes to be right once, about a move he would not
#     act on anyway (the owner does not liquidate on state — the veto only blocks NEW buys). Together
#     with FRAGILE that is ~79% of all alert traffic removed. Silenced != disarmed: DEFENSIVE is
#     still computed, stored, shown on the dashboard, and still vetoes new risk.
#
#  2. HIGH_RISK is NOT the excellent signal the previous comment claimed. 55% false alarm is a
#     coin flip. It kept its push for a while on one honest reason and not a better one: on margin
#     the tail is solvency, not comfort — its worst case was -18.6% from the alert. It was bought as insurance with a known-poor hit
#     rate, not carried as a forecast.
#
#     SILENCED 2026-08-10, on the owner's instruction. The
#     insurance argument above was a MARGIN argument, and the owner accepted that risk.
#     Once that premise is retired, a 54%-wrong interruption has nothing left holding it up.
#     Measured before shipping, same method as every row below:
#
#       policy                                pushes/yr   false-alarm rate
#       HIGH_RISK + RECOVERY_CONFIRMED             8.6         37%
#       all-clear only (SHIPPED)                   6.7         33%
#
#     Strictly better on both axes — fewer interruptions AND a higher hit rate — because the 28
#     pushes removed were the 54%-wrong ones. This is NOT the "danger only" trap in the table
#     below; that one deletes the ACCURATE signal and keeps the coin flip. This deletes the coin
#     flip and keeps the accurate signal. Opposite change, opposite result.
#
#     SILENCED != DISARMED, and this is the whole point of the change. HIGH_RISK is still
#     computed, stored, shown on the dashboard, and still vetoes new buys. What it does INSTEAD of
#     buzzing is raise the sensitivity of the layers that deal in facts — see `action_tiers()` and
#     `earnings_watch.thresholds()`. A bad tape no longer sends him a forecast; it makes the
#     fact-based alerts harder to sleep through. That is the trade this file has been converging
#     on for three audits: the tape conditions the alarm, it never IS the alarm.
#
# WHY RECOVERY_CONFIRMED STAYS, despite a record that reads badly (8/14 positive, avg +1.5%,
# one at -21.6%). That record graded it as a PRICE FORECAST — "will the market go up" — which is
# not its job. Its job is "is the danger over", so the honest test is whether a drop followed it.
# Measured that way (`python3 -m sentinel.alert_budget`) it is the MOST accurate thing in the
# system: 98 pushes over 14.6 years, only 33% followed by a >=5% drop anyway. Silencing it was
# proposed twice on the bad framing and would have made the phone WORSE, not better:
#
#   policy                              pushes/yr   false-alarm rate
#   before 2026-07-26 (everything)           28.4        57%   -> he learned to ignore the phone
#   after FRAGILE silenced                   12.9        47%
#   NOW (FRAGILE + DEFENSIVE silenced)        8.7        37%   -> worth reading
#   "danger only" (drop RECOVERY_CONFIRMED)   1.9        54%   -> WORSE. Do not do this.
#
# Fewer alerts is not the goal. A phone worth answering is the goal, and dropping the accurate
# signal to shrink the count moves backwards on the only metric that matters.
#
# The real lesson across both audits: this engine's value is not in predicting. See ACTION_ALERTS
# below — the layer that just tells him which of HIS OWN lines he has walked past.
PUSH_STATES = {"RECOVERY_CONFIRMED"}

# The tape states that make the FACT-based alerts more sensitive instead of sending a forecast.
# This is where HIGH_RISK's vote went when it stopped buzzing (see note 2 above).
DANGER_STATES = ("FRAGILE", "DEFENSIVE", "HIGH_RISK")


def should_push(state: str) -> bool:
    """True if this state earns a phone push — now ONLY the all-clear, the single most accurate
    thing the engine produces (33% wrong vs 54% for HIGH_RISK). Every danger state is
    dashboard-only: computed, stored, vetoing new buys, and raising action-alert sensitivity via
    `action_tiers()` — but never interrupting him with a prediction."""
    return state in PUSH_STATES


def action_tiers(state: str | None) -> tuple[int, ...]:
    """Which `whatnow` tiers earn a phone push, CONDITIONED ON THE TAPE.

    Calm tape → tiers 1-2 only: his EXIT calls and his breached stops. Both are lines he set
    himself, so both are facts, and rule 3 below keeps tier 3 off the phone so it can't become the
    new noise.

    Danger tape → tier 3 joins them: "you own this and never gave it an exit plan". On a quiet day
    that is a chore. In a confirmed breakdown it is the position most likely to become a decision
    made in a panic, which is the decision this whole system exists to prevent. Note what is NOT
    here: tier 4 (low conviction) never buzzes in any state — being less sure about a name is not
    an event, and a state machine that is 55% wrong must not be allowed to promote a non-event.
    """
    return (1, 2, 3) if state in DANGER_STATES else ACTION_TIERS


def _ascii(s: str) -> str:
    """HTTP headers must be latin-1/ASCII safe — urllib chokes on '→', '•', emoji, etc. Bug
    caught 2026-07-21: every real alert had silently failed on the '→' in the title. The BODY
    is UTF-8 data and keeps its Unicode; only header VALUES get sanitized."""
    return (s.replace("→", "->").replace("•", "-").replace("’", "'")
            .encode("ascii", "replace").decode("ascii"))


def _topic(cfg) -> str | None:
    t = (cfg.get("alerts") or {}).get("ntfy_topic")
    return t or None


def alerts_today(conn) -> int:
    r = conn.execute("SELECT COUNT(*) c FROM alerts WHERE ts_utc > datetime('now','-1 day')").fetchone()
    return r["c"]


def _what_now(tr: dict) -> str:
    """Build the phone-length 'what do I do now' block for a transition alert. Reads the synced
    book + his own calls/stops; returns '' if either is unavailable (the alert still ships, just
    with the old generic guidance). Stamps the book's sync age — acting on a stale book is its own
    hazard, and a buy/sell only reaches us via a re-sync."""
    import json as _json
    from datetime import date as _date
    from pathlib import Path as _Path
    from . import whatnow as WN

    root = _Path(__file__).resolve().parent.parent
    pj, vj = root / "cache" / "portfolio.json", root / "cache" / "verdicts.json"
    if not pj.exists():
        return ""
    pf = _json.loads(pj.read_text(encoding="utf-8"))
    holdings = pf.get("stocks") or []
    if not holdings:
        return ""
    calls = _json.loads(vj.read_text(encoding="utf-8")).get("verdicts", {}) if vj.exists() else {}

    # fresh closes from the terminal DB beat the snapshot's stale prices (see whatnow.rank_positions)
    fresh = {}
    try:
        import sqlite3 as _sq
        _c = _sq.connect(str(root / "cache" / "jarvis.db"))
        for (tkr, px) in _c.execute(
                "SELECT ticker, close FROM daily_prices WHERE date=(SELECT MAX(date) FROM daily_prices)"):
            fresh[tkr] = px
        _c.close()
    except Exception:
        fresh = {}

    plan = WN.build(tr["new"], holdings, calls, tactical=tr.get("tactical"),
                    fragility=tr.get("fragility"), prices=fresh)
    text = WN.to_text(plan)

    synced = pf.get("synced_at")
    if synced:
        try:
            age = (_date.today() - _date.fromisoformat(str(synced)[:10])).days
            if age > 3:
                text += (f"\n\n(Book last synced {age}d ago — if you've traded since, "
                         f"re-sync so this list is right.)")
        except ValueError:
            pass
    return text


def send_transition(conn, cfg: dict, tr: dict) -> bool:
    """Push a state-transition alert. Returns True if delivered. Always records to the alerts
    table (delivered or suppressed) — the record IS the audit trail."""
    enabled = bool((cfg.get("alerts") or {}).get("enabled"))
    topic = _topic(cfg)
    cap = int((cfg.get("alerts") or {}).get("daily_cap", 4))
    new = tr["new"]
    # translate each evidence signal into plain English (the owner isn't technical — 'breadth' etc.
    # mean nothing without the human meaning attached)
    from . import glossary
    ev_parts = []
    for k, v in list(tr.get("evidence", {}).items())[:3]:
        name, meaning = glossary.explain(k)
        if meaning:
            ev_parts.append(f"- {name}: {meaning}")
        else:
            ev_parts.append(f"- {v}")
    ev_lines = "\n".join(ev_parts)
    title = f"Sentinel: {tr['prev']} -> {new}"
    # THE MOVE COMES FIRST (2026-07-26, his ask: "what i really need is a what do i do now as of
    # this notification"). A phone buzzing "fragility 62/100" is a fact, not a decision, and the
    # moment he most needs a decision is the moment he can least make one. The plan replays stops
    # and calls HE already set — it invents nothing — so it is safe to lead with. Falls back to
    # the old generic line if the book/verdicts aren't readable; never blocks the alert.
    move = ""
    try:
        move = _what_now(tr)
    except Exception as e:
        db.log_health(conn, "whatnow", False, 0, f"{type(e).__name__}: {e}")
    body = (f"{move}\n\n{'-'*28}\nWHY:\n{ev_lines}\n\n"
            f"Tactical risk {tr.get('tactical')}/100, semis fragility {tr.get('fragility')}/100."
            if move else
            f"{ev_lines}\n\n"
            f"Tactical risk {tr.get('tactical')}/100, semis fragility {tr.get('fragility')}/100.\n\n"
            f"WHAT TO DO: {CONFIRM.get(new, '')}")

    delivered = False
    detail = ""
    if not enabled or not topic:
        detail = "shadow mode (alerts disabled)"
    elif not should_push(new):
        # Recorded, shown on the dashboard, still vetoes new buys — just doesn't buzz.
        # FRAGILE-only episodes graded 93% false alarm / -1.4% avg outcome over 98 episodes
        # (see PUSH_STATES). Silencing them is what makes a HIGH_RISK push mean something.
        detail = f"dashboard-only state ({new}) — no push by policy"
    else:
        tag = "rotating_light" if new in ("DEFENSIVE", "HIGH_RISK") else "eyes"
        try:
            _deliver(topic, title, body, _PRIORITY.get(new, "default"), tag)
            delivered = True
        except Exception as e:
            detail = f"send failed: {type(e).__name__}: {e}"
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?,?)",
                 (db.utcnow(), _PRIORITY.get(new, "default"), title,
                  json.dumps({"body": body, "note": detail}), int(delivered)))
    conn.commit()
    # Rat ourselves out: if alerts are ON and we ACTUALLY TRIED to send, non-delivery is a health
    # failure (the silent-non-delivery class of bug that hid for days on 2026-07-21). But a state
    # we deliberately chose not to push is NOT a failure — logging it as one would make the health
    # channel cry wolf, which is the exact disease this whole change is treating.
    if enabled and topic and should_push(new) and alerts_today(conn) <= cap:
        db.log_health(conn, "alert_delivery", delivered, 0,
                      "ok" if delivered else detail)
    return delivered


def _deliver(topic: str, title: str, body: str, priority: str, tags: str) -> None:
    """Low-level ntfy push. Header values ASCII-sanitized; body stays UTF-8. Raises on failure."""
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
        headers={"Title": _ascii(title), "Priority": _ascii(priority), "Tags": _ascii(tags)})
    with urllib.request.urlopen(req, timeout=15) as r:
        if r.status != 200:
            raise RuntimeError(f"ntfy status {r.status}")


def push_enabled(cfg: dict) -> bool:
    """Alerts switched on AND a topic configured — i.e. a push could go out at all."""
    return bool((cfg.get("alerts") or {}).get("enabled")) and bool(_topic(cfg))


def send_system(conn, cfg: dict, title: str, body: str, priority: str = "default",
                tag: str = "satellite") -> bool:
    """System/health messages (heartbeat, degraded-delivery notice). Bypasses the transition
    daily-cap and is tagged severity='system' so it never counts against real alerts."""
    topic = _topic(cfg)
    if not push_enabled(cfg):
        return False
    delivered, detail = False, ""
    try:
        _deliver(topic, title, body, priority, tag)
        delivered = True
    except Exception as e:
        detail = f"send failed: {type(e).__name__}: {e}"
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?,?)",
                 (db.utcnow(), "system", title, json.dumps({"body": body, "note": detail}), int(delivered)))
    conn.commit()
    db.log_health(conn, "alert_delivery", delivered, 0, "system:" + ("ok" if delivered else detail))
    return delivered


def check_overheat(conn, cfg: dict, hot: list) -> None:
    """Fire a profit-protect phone alert when a holding CROSSES into hot (>=70), de-duped with
    hysteresis: fires once on cross-up, re-arms only after it cools below 60. NOT a sell alert —
    it says 'tighten the stop to lock the gain' (overbought stays overbought; graded 2026-07-23)."""
    import json as _json
    from pathlib import Path
    sp = Path(cfg["runtime_dir"]) / "overheat_flagged.json"
    flagged = {}
    if sp.exists():
        try:
            flagged = _json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            flagged = {}
    cur = {h["ticker"]: h for h in hot}
    # re-arm names that have cooled below 60
    for tk in list(flagged):
        sc = cur.get(tk, {}).get("score", 0)
        if sc < 60:
            flagged.pop(tk, None)
    for h in hot:
        if h["score"] >= 70 and h["ticker"] not in flagged:
            st = h.get("stop") or {}
            body = (f"{h['ticker']} is running HOT ({h['score']:.0f}/100) - {h.get('why','')}.\n\n"
                    f"This is your give-it-back zone. Don't sell a winner that's still running - "
                    f"instead TIGHTEN YOUR STOP to lock the gain: stop near ${st.get('stop','?')} "
                    f"({st.get('give_back_pct','?')}% from ${st.get('price','?')}). "
                    f"If it keeps ripping you stay in; if it rolls over you're out with the profit.")
            # flag only a DELIVERED alert: a failed push retries next cycle (2026-11-13, M3)
            if send_system(conn, cfg, f"Profit-protect: {h['ticker']} hot", body, "default",
                           "chart_with_upwards_trend"):
                flagged[h["ticker"]] = h["score"]
    try:
        sp.write_text(_json.dumps(flagged), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------- ACTION ALERTS
#
# THE POINT OF THIS SECTION. Two audits (2026-07-26, 2026-08-08) both concluded the same thing
# from different angles: this engine's PREDICTIONS are weak. 16 of 23 sub-signals grade as noise
# or inverted; the state machine catches 8 real breakdowns and misses 18; even HIGH_RISK is a
# 55% false alarm measured from the moment it fires.
#
# What is NOT weak is `whatnow` — because it predicts nothing. It replays decisions the owner ALREADY
# made (his stops, his EXIT calls, his conviction grades) and tells him which ones he has walked
# past without noticing. There is no forecast in it to be wrong about. On 2026-08-03 it named 7
# positions sitting past lines he set himself, three of them EXIT calls from a month earlier that
# were never executed — found independently by the calls review the same week.
#
# So the alert policy is inverted: the phone now buzzes for ACTIONS, not for FORECASTS.
#   - a forecast alert says "fragility 62" -> he cannot act on it, and it is wrong most of the time
#   - an action alert says "XYZ is below the $100 stop YOU set" -> it is a FACT, and the
#     decision was already made; the only thing missing was noticing
#
# ANTI-FRAGILE-DISEASE RULES, because the failure mode here is obvious and we have made it twice:
#   1. ONE consolidated message. Seven names crossing lines is ONE alert, never seven.
#   2. De-duped per (ticker, tier), fired ONCE PER CROSSING, re-armed only after the name has been
#      SEEN back on the other side of the line for REARM_MINUTES of wall-clock time. (Until
#      2026-11-18 it re-armed after 3 "clear" cycles, and a cycle with no fresh price counted as
#      clear, because whatnow falls back to the sync-time price. A name hovering at its stop, or a
#      feed hiccup, re-armed it ~20 min after it first looked clear and the same line buzzed
#      again: one name twice on 08-14, M6.)
#   3. Only tiers 1-2 (his EXIT calls, his breached stops) buzz. Tier 3 (no stop set) and tier 4
#      (low conviction) are real but not URGENT — dashboard only, or they become the new noise.
#   4. Stale holdings never fire. A line crossed by a price from a week-old sync is not news.

ACTION_TIERS = (1, 2)          # TIER_EXIT_CALL, TIER_BELOW_STOP — see whatnow.py
REARM_MINUTES = 30             # seen clear this long, continuously, before a name may alert again
MAX_UNSEEN_MINUTES = 20        # a longer gap between two clear sightings restarts that clock
                               # (cycles run every 10 min in the session, 15 min outside it)


def _observed_clear(key: str, rows: dict) -> bool:
    """True when THIS check positively sees the name back on the other side of the line behind
    `key` ("TICKER:tier"). An unknown is not clear (house rule: stale prices never trigger OR
    clear): a stop row whose price is not a fresh close this cycle says nothing about the stop."""
    tk, _, tier = key.rpartition(":")
    r = rows.get(tk)
    if r is None:
        return True                  # no longer in the synced book: the line no longer applies
    if tier == "2":                  # TIER_BELOW_STOP: needs a fresh price ABOVE the stop (a
        # name that went tier 1 while still under its stop has not cleared it); no stop = no line
        tsp = r.get("to_stop_pct")
        return bool(r.get("price_fresh")) and (r.get("stop") is None or (tsp is not None and tsp > 0))
    return True                      # EXIT call changed / stop now set / tape calmer: facts, not prices


def check_actions(conn, cfg: dict, plan: dict, *, book_fresh: bool = True,
                  state: str | None = None, now=None) -> str | None:
    """Push ONE consolidated alert naming positions that have newly crossed a line HE set.

    Returns a short log line when something was sent, else None. `plan` is whatnow.build()'s
    output; `book_fresh` False (a stale holdings sync) suppresses entirely — see rule 4.
    `state` is the current Sentinel state and only widens WHICH tiers qualify (`action_tiers`);
    it never invents a row. Default None = calm treatment, so a caller that forgets to pass it
    gets the QUIETER behaviour, never the louder one. `now` (aware UTC datetime) is for tests.
    """
    import datetime as _dt
    import json as _json
    from pathlib import Path

    now = now or _dt.datetime.now(_dt.timezone.utc)

    if not book_fresh:
        return None
    tiers = action_tiers(state)
    ranked = [r for r in (plan.get("ranked") or []) if r.get("tier") in tiers]

    sp = Path(cfg["runtime_dir"]) / "action_flagged.json"
    state = {}
    if sp.exists():
        try:
            state = _json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    cur = {f"{r['ticker']}:{r['tier']}": r for r in ranked}
    rows = {r.get("ticker"): r for r in (plan.get("ranked") or [])}
    # Re-arm a flagged name only once it has been SEEN clear for REARM_MINUTES straight. Any check
    # that sees it crossed again, or cannot see it at all (no fresh price), restarts the clock — a
    # name hovering at its stop must not re-alert on every wobble. Entries in the pre-11-18 shape
    # ({"clear": n, "value"}) have no clock yet and are treated as flagged, so a deploy never
    # re-sends them. The old "clear" counter is still written, so a rollback reads this file too.
    for key in list(state):
        ent = state[key]
        if key in cur or not _observed_clear(key, rows):
            ent["clear"], ent["clear_since"], ent["clear_seen"] = 0, None, None
            continue
        ent["clear"] = ent.get("clear", 0) + 1
        since, seen = ent.get("clear_since"), ent.get("clear_seen")
        ent["clear_seen"] = now.isoformat(timespec="seconds")
        try:
            gone = (now - _dt.datetime.fromisoformat(since)).total_seconds() / 60
            gap = (now - _dt.datetime.fromisoformat(seen)).total_seconds() / 60
        except (TypeError, ValueError):
            gone = gap = None                                        # no clock / unreadable
        # unwatched for longer than a couple of cycles (stale book, empty plan, a crash between
        # checks): what happened in between is unknown, so the 30 minutes start again
        if gone is None or gap is None or gap > MAX_UNSEEN_MINUTES:
            ent["clear_since"] = now.isoformat(timespec="seconds")
            continue
        if gone >= REARM_MINUTES:
            state.pop(key)

    fresh_keys = [k for k in cur if k not in state]
    fresh = [cur[k] for k in fresh_keys]

    def _save():
        try:
            sp.write_text(_json.dumps(state), encoding="utf-8")
        except Exception:
            pass

    if not fresh:
        _save()
        return None

    fresh.sort(key=lambda r: (r["tier"], -(r.get("value") or 0)))
    at_risk = sum(r.get("value") or 0 for r in fresh)
    lines = []
    for r in fresh:
        if r["tier"] == 1:
            lines.append(f"- EXIT {r['ticker']} (${r['value']:,.0f}) - you already called EXIT. "
                         f"Still held. This one is overdue.")
        elif r["tier"] == 2:
            stop = r.get("stop")
            lines.append(f"- {r['ticker']} (${r['value']:,.0f}) is BELOW the "
                         f"${stop:g} stop YOU set." if stop else
                         f"- {r['ticker']} (${r['value']:,.0f}) is below your stop.")
        else:
            # tier 3, danger states only — the honest wording matters here. This name has NOT
            # crossed anything; the point is that there is no line to cross. Saying "no exit plan"
            # rather than implying a breach keeps this from reading like a breach alert.
            lines.append(f"- {r['ticker']} (${r['value']:,.0f}) has NO stop set - undefined "
                         f"downside in a breakdown. Set a line or decide to ride it.")
    n = len(fresh)
    n_crossed = sum(1 for r in fresh if r["tier"] in (1, 2))
    n_nostop = n - n_crossed
    title = (f"Your line crossed: {fresh[0]['ticker']}" if n == 1 and n_crossed
             else f"No stop set: {fresh[0]['ticker']}" if n == 1
             else f"{n} positions need a decision")
    # The lead sentence must match what is actually in the list. A tier-3 row has crossed nothing,
    # so a blanket "passed a line YOU set" would misdescribe it — and an alert that overstates its
    # own contents is how a fact-based channel decays back into the noise it replaced.
    if n_nostop and n_crossed:
        lead = (f"{n_crossed} passed a line YOU set; {n_nostop} never had one, and the tape is in "
                f"a confirmed breakdown.")
    elif n_nostop:
        lead = (f"{'This position has' if n == 1 else 'These positions have'} no exit plan at all, "
                f"and the tape is in a confirmed breakdown.")
    else:
        lead = f"{'This position has' if n == 1 else 'These positions have'} passed a line YOU set."
    tail = ("the decision was already made, it just needs executing or consciously re-underwriting"
            if n_crossed else "these are facts about your book, not a view on the market")
    body = (f"{lead} Nothing here is a forecast - {tail}.\n\n" + "\n".join(lines) +
            f"\n\n${at_risk:,.0f} affected. Decide out loud - exit it, or keep it on purpose. "
            f"What you must not do is leave it undecided.")
    # Stamp the names only once the push is DELIVERED. Stamping first meant one failed push
    # (ntfy down, a network blip) silenced the alert for good (2026-11-13 review, M3).
    delivered = send_system(conn, cfg, title, body, "high", "triangular_flag_on_post")
    if delivered:
        for k in fresh_keys:
            state[k] = {"clear": 0, "clear_since": None, "value": cur[k].get("value")}
    _save()
    line = f"action alert: {n} name(s) ({n_crossed} crossed, {n_nostop} no-stop), ${at_risk:,.0f}"
    if not delivered and not push_enabled(cfg):
        return None                  # alerts switched off: nothing was meant to go out
    return line if delivered else line + " - push FAILED, retrying next cycle"


def check_earnings(conn, cfg: dict, stocks: list, earnings: dict, equity, *,
                   book_fresh: bool = True, state: str | None = None,
                   prices: dict | None = None) -> str | None:
    """Push ONE consolidated alert for prints landing on the NEXT session (earnings_watch.py).

    Suppressed entirely when the payload carries no earnings map — the droplet must never infer
    "nothing scheduled" from "the terminal did not send me a calendar". Same failure class as the
    pre-v2 calls gap, which made every position read as "no stop ever set".
    """
    import json as _json
    from pathlib import Path
    from . import earnings_watch as EW

    if not book_fresh or not earnings or not stocks:
        return None

    rows = EW.upcoming(stocks, earnings, equity, prices=prices)
    tomorrow = EW.due_next_session(rows)
    fire, reason = EW.material(tomorrow, state)
    if not fire:
        return None

    # De-dup on (ticker, date), NOT on ticker: a print that slips from Thursday to Friday is new
    # information and should re-arm. Old keys are dropped once their date is in the past, so the
    # file cannot grow without bound.
    sp = Path(cfg["runtime_dir"]) / "earnings_flagged.json"
    seen = {}
    if sp.exists():
        try:
            seen = _json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            seen = {}
    import datetime as _dt
    today_iso = _dt.date.today().isoformat()
    seen = {k: v for k, v in seen.items() if str(v) >= today_iso}

    fresh = [r for r in fire if seen.get(f"{r['ticker']}:{r['date']}") != r["date"]]
    if not fresh:
        return None

    body = EW.to_text(fresh, reason, equity, rows)
    n = len(fresh)
    w = fresh[0].get("when")
    when = "tomorrow" if w in (None, "TOMORROW") else w      # "on Mon 16 Nov" on a Friday
    title = (f"{fresh[0]['ticker']} reports {when}" if n == 1
             else f"{n} of your positions report {when}")
    # stamp (ticker, date) only once the push is DELIVERED, so a failed push retries (M3)
    delivered = send_system(conn, cfg, title, body, "high", "calendar")
    if delivered:
        for r in fresh:
            seen[f"{r['ticker']}:{r['date']}"] = r["date"]
    try:
        sp.write_text(_json.dumps(seen), encoding="utf-8")
    except Exception:
        pass
    dollars = sum(r["value"] or 0 for r in fresh)
    line = f"earnings alert: {n} name(s), ${dollars:,.0f}"
    if not delivered and not push_enabled(cfg):
        return None                  # alerts switched off: nothing was meant to go out
    return line if delivered else line + " - push FAILED, retrying next cycle"


def publish_snapshot(cfg: dict, snap: dict) -> bool:
    """Broadcast the full technical read to a SILENT data channel ({topic}-data) so the cloud
    brief agents — which can't SSH to the droplet — see everything the droplet sees. Market
    indicators only (no holdings; those come live from Robinhood, kept off a guessable topic).
    Priority 'min' = never notifies the phone; the agents poll the topic's latest message."""
    topic = _topic(cfg)
    if not topic:
        return False
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}-data", data=json.dumps(snap).encode("utf-8"),
            headers={"Title": _ascii("Sentinel snapshot"), "Priority": "min", "Tags": "chart"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except Exception:
        return False


def maybe_daily_heartbeat(conn, cfg: dict) -> bool:
    """Dead-man's switch: once per UTC day, push 'Sentinel alive + current state'. If the owner ever
    STOPS getting this, the silence itself is the alarm (droplet down, network, crash). Reads the
    latest state + readings from the DB so it's self-contained."""
    if not bool((cfg.get("alerts") or {}).get("enabled")) or not _topic(cfg):
        return False
    already = conn.execute(
        "SELECT 1 FROM alerts WHERE severity='system' AND title LIKE 'Sentinel daily%' "
        "AND ts_utc >= date('now') LIMIT 1").fetchone()
    if already:
        return False
    st = conn.execute("SELECT new_state FROM states ORDER BY ts_utc DESC LIMIT 1").fetchone()
    tac = conn.execute("SELECT value FROM signals WHERE name='tactical' ORDER BY cycle_utc DESC LIMIT 1").fetchone()
    fra = conn.execute("SELECT value FROM signals WHERE name='fragility' ORDER BY cycle_utc DESC LIMIT 1").fetchone()
    hea = conn.execute("SELECT inputs_json FROM signals WHERE name='fragility' ORDER BY cycle_utc DESC LIMIT 1").fetchone()
    state = st["new_state"] if st else "NORMAL"
    healing = "?"
    try:
        healing = json.loads(hea["inputs_json"]).get("healing", "?") if hea else "?"
    except Exception:
        pass
    from . import brief as B
    title, body = B.build(conn, cfg, state, tac["value"] if tac else "n/a",
                          fra["value"] if fra else "n/a", healing)
    return send_system(conn, cfg, title, body, "default", "sunrise")
