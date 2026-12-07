"""WHAT DO I DO NOW — the layer that turns a Sentinel reading into an ordered, specific move.

Why this exists (2026-07-26): an alert is only useful if it answers "what do I do now".
That is right. A phone
buzzing "semis fragility 62/100" at 10am is a fact, not a decision, and the moment you most need a
decision is the moment you are least able to make one. Every prior surface stopped at the fact.

DESIGN RULE — THIS MODULE INVENTS NOTHING. It replays decisions he ALREADY made, in priority
order, at the moment they become relevant:
  - his stops (set per call, in verdicts.json)
  - his calls (EXIT means he already concluded the thesis is broken)
  - his conviction levels (high vs med, recorded when he researched the name)
It never originates a view on a company, never sizes a new position, never says "sell because I
think X". If a name is not already flagged by his own prior work, it is not in the cut list. That
is the difference between a decision-support tool and a tipster — and it is what makes the output
trustworthy at the exact moment he is scared.

CONSTRAINTS BAKED IN (from CLAUDE.md + the Sentinel brief):
  - BINARY, never trim: actions are HOLD or EXIT a WHOLE position. "Reduce exposure" at portfolio
    level means exiting whole names one at a time, worst-first — never shaving each.
  - Assume no new capital and a margined book. So in a danger state there are no
    "buy" actions; the only levers are exit / hold / tighten-stop / do-nothing.
  - "Nothing to do" is a first-class, valid, CALMING answer and must be said plainly when true.
    A tool that always finds something to do is a tool that manufactures anxiety.
"""
from __future__ import annotations

DANGER = ("FRAGILE", "DEFENSIVE", "HIGH_RISK")
CALM = ("NORMAL", "WATCH")

# Cut order. Lower number = goes first. Every tier is a decision HE already made, not a new one.
TIER_EXIT_CALL = 1      # he already concluded the thesis is broken
TIER_BELOW_STOP = 2     # his own predetermined risk line, already crossed
TIER_NO_STOP = 3        # undefined risk — never given an exit plan
TIER_LOW_CONV = 4       # he graded it lower-conviction himself
TIER_PROTECTED = 9      # high conviction, above stop, thesis intact


def _pct(a, b):
    return None if not a or not b else (a / b - 1) * 100


def rank_positions(holdings: list[dict], calls: dict, stressed: set[str] | None = None,
                   prices: dict | None = None) -> list[dict]:
    """Order the book by 'if something has to go, what goes first' — using only his prior calls.
    Returns every holding annotated with tier, reason, distance-to-stop and value.

    `prices` overrides the snapshot's current_price with FRESH closes. This matters: the book is
    only re-synced manually, so its prices go stale between syncs, and a stale price silently
    UNDER-reports stop breaches — on 2026-07-26 a 13-day-old snapshot hid four of them (BE was
    17.8% below its stop and the snapshot still showed it above). Same class of bug as the
    forward-filled market data: a stale number that looks like a fine number."""
    stressed = stressed or set()
    prices = prices or {}
    out = []
    for h in holdings:
        tk = h.get("ticker")
        c = calls.get(tk) or {}
        call = (c.get("call") or "").upper()
        conv = (c.get("conviction") or "").lower()
        stop = c.get("stop")
        px = prices.get(tk) or h.get("current_price")
        shares = h.get("shares")
        mv = (px * shares) if (px and shares) else (h.get("market_value") or 0)
        to_stop = _pct(px, stop) if (px and stop) else None

        if call == "EXIT":
            tier, why = TIER_EXIT_CALL, "you already called EXIT — thesis broken"
        elif to_stop is not None and to_stop <= 0:
            tier, why = TIER_BELOW_STOP, f"BELOW your stop (${stop:g}) — your own line, already crossed"
        elif stop is None:
            tier, why = TIER_NO_STOP, "no stop ever set — undefined risk"
        elif conv and conv != "high":
            tier, why = TIER_LOW_CONV, f"you graded it {conv} conviction"
        else:
            tier, why = TIER_PROTECTED, "high conviction, above stop — thesis intact"

        out.append({"ticker": tk, "tier": tier, "why": why, "call": call or "—",
                    "conviction": conv or "—", "stop": stop, "price": px,
                    # True only when px is a FRESH close, not the sync-time fallback: the action
                    # alert re-arms on a seen-clear price, never on a stale one (M6, 2026-11-18)
                    "price_fresh": bool(prices.get(tk)),
                    "to_stop_pct": None if to_stop is None else round(to_stop, 1),
                    "value": round(mv, 2), "stressed": tk in stressed})
    # within a tier: most-stressed first, then closest to its stop, then biggest position
    out.sort(key=lambda r: (r["tier"], not r["stressed"],
                            r["to_stop_pct"] if r["to_stop_pct"] is not None else 999,
                            -r["value"]))
    return out


def build(state: str, holdings: list[dict], calls: dict, *, tactical=None, fragility=None,
          healing=None, hot: list[dict] | None = None, stressed: set[str] | None = None,
          cross_lit: list[str] | None = None, prices: dict | None = None) -> dict:
    """The move, right now. Returns {headline, do, dont, if_worse, watchlist} — all plain English,
    all specific, phone-length. `do` is ordered; an empty `do` is a real and good answer.
    Pass `prices` (fresh closes) whenever available — see rank_positions on why."""
    ranked = rank_positions(holdings, calls, stressed, prices)
    hot = hot or []
    cross_lit = cross_lit or []
    total = sum(r["value"] for r in ranked) or 0.0

    breached = [r for r in ranked if r["tier"] == TIER_BELOW_STOP]
    exits = [r for r in ranked if r["tier"] == TIER_EXIT_CALL]
    nostop = [r for r in ranked if r["tier"] == TIER_NO_STOP]
    near = [r for r in ranked if r["to_stop_pct"] is not None and 0 < r["to_stop_pct"] <= 8]

    do, dont, if_worse = [], [], []

    # ---- DO: only things his own prior decisions already justify -------------------------
    for r in exits:
        do.append(f"EXIT {r['ticker']} (${r['value']:,.0f}) — {r['why']}. This one is overdue.")
    for r in breached:
        do.append(f"{r['ticker']} (${r['value']:,.0f}) is BELOW your ${r['stop']:g} stop — "
                  f"the decision is already made. Exit it, or consciously re-underwrite it; "
                  f"what you must not do is leave it undecided.")
    for h in hot:
        if h.get("score", 0) >= 70 and h.get("stop") is not None:
            do.append(f"{h['ticker']} is running hot — raise its stop to ${h['stop']} "
                      f"to lock the gain in. Not a sell: it keeps running, you stay in.")
    if state in DANGER and nostop:
        names = ", ".join(r["ticker"] for r in nostop[:3])
        do.append(f"Set a stop on {names} — no exit plan on {len(nostop)} position(s) means "
                  f"undefined downside in a state that historically gets worse before better.")

    # ---- DON'T: the panic-prevention list -----------------------------------------------
    if state in DANGER:
        dont += ["Do NOT add new positions or new margin — the buy list is frozen.",
                 "Do NOT buy this dip until the healing checklist turns.",
                 "Do NOT sell your high-conviction names just because they are red. "
                 "Red is not the same as broken — only a failed thesis or a broken stop is."]
    elif state == "RECOVERY_WATCH":
        dont += ["Do NOT chase this bounce — it is not confirmed.",
                 "Do NOT re-add margin here."]
    elif state == "RECOVERY_CONFIRMED":
        dont.append("Re-enter gradually if at all — margin stays off until well into recovery.")
    else:
        dont.append("Nothing defensive is required right now. Do not invent a trade.")

    # ---- IF IT GETS WORSE: pre-decide the next step, while calm --------------------------
    protected = [r for r in ranked if r["tier"] == TIER_PROTECTED]
    cut_order = [r for r in ranked if r["tier"] < TIER_PROTECTED]
    # Contingency planning belongs in a state where it might be NEEDED. Pushing a full cut-order
    # to his phone while the tape is calm is noise, and noise is how a useful alert becomes one
    # more thing to swipe away. When calm, only the genuinely early warning survives: what is
    # close to a stop. (The full ladder is always available in `python -m sentinel.now`.)
    calm_now = state in CALM
    if cut_order and not calm_now:
        seq = " -> ".join(f"{r['ticker']}" for r in cut_order[:4])
        if_worse.append(f"If this escalates, your cut order is already decided: {seq}. "
                        f"Whole positions, one at a time, on BOUNCES not on red days.")
    if protected and not calm_now:
        keep = ", ".join(r["ticker"] for r in protected[:5])
        if_worse.append(f"Last to go (high conviction, above stop): {keep}.")
    if near:
        n = ", ".join(f"{r['ticker']} {r['to_stop_pct']}% away" for r in near[:4])
        if_worse.append(f"Closest to triggering: {n}.")

    # ---- headline ------------------------------------------------------------------------
    urgent = len(exits) + len(breached)
    if urgent:
        headline = (f"{urgent} position(s) have already hit a line YOU set. "
                    f"That is the whole message — the rest is context.")
    elif state in DANGER:
        headline = (f"Defensive state, but nothing of yours has broken a line yet. "
                    f"Your job today is to NOT act, and to know your order if it worsens.")
    elif state == "RECOVERY_WATCH":
        headline = "Bounce attempt, unconfirmed. Nothing to do but wait for it to prove itself."
    else:
        headline = "Nothing needs doing. No line of yours is close."

    watch = []
    if cross_lit:
        watch.append("Cross-asset lit: " + ", ".join(cross_lit) + " (context, not a trigger).")
    if healing is not None and state in DANGER + ("RECOVERY_WATCH",):
        watch.append(f"Healing {healing}/6 — needs 3+ to flip constructive.")

    return {"headline": headline, "do": do, "dont": dont, "if_worse": if_worse,
            "watchlist": watch, "ranked": ranked, "total": total,
            "state": state, "tactical": tactical, "fragility": fragility}


def to_text(plan: dict, width_hint: int = 0) -> str:
    """Phone-length rendering for an ntfy body. Short on purpose: a wall of text on a lock screen
    is the same as no text at all."""
    L = [plan["headline"], ""]
    if plan["do"]:
        L.append("DO NOW:")
        L += [f"{i}. {x}" for i, x in enumerate(plan["do"], 1)]
    else:
        L.append("DO NOW: nothing. No position of yours has hit a line you set.")
    if plan["dont"]:
        L.append("")
        L.append("DON'T:")
        L += [f"- {x}" for x in plan["dont"]]
    if plan["if_worse"]:
        L.append("")
        L.append("WATCH NEXT:" if plan.get("state") in CALM else "IF IT GETS WORSE:")
        L += [f"- {x}" for x in plan["if_worse"]]
    if plan["watchlist"]:
        L.append("")
        L += [f"({x})" for x in plan["watchlist"]]
    return "\n".join(L)
