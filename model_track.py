"""
model_track.py — paper-tracks the JARVIS MODEL PORTFOLIO over time (vs SPY).

The owner asked (2026-07-11): "rebuild your portfolio with your most high conviction mix...
I'm interested in how this portfolio would perform over time." Individual calls already
have a tracker (Jarvis Calls, alpha vs SPY); this adds the PORTFOLIO-level record: a
frozen snapshot of the model (tickers + weights + entry prices) and a daily NAV series,
so portfolio construction itself builds a track record — proof or disproof, same rule
as everything else here.

Honesty rules:
  - Entry prices = the close on snapshot day from OUR price DB (no lookahead, no intraday).
  - A ticker with no price on a given day carries its LAST known value (never faked to par);
    NAV on a day where >30% of weight is stale is not written at all.
  - Cash sleeve earns nothing (conservative; real cash would earn ~4% — noted, not faked).
  - The snapshot is FROZEN. Rebuilding/replacing it archives the old one with its final
    return — the record survives, same as verdicts_history.

Usage:
  python model_track.py init          (freeze cache/model_portfolio.json into tracking)
  python model_track.py update        (compute+store today's NAV — run_data step 11)
  python model_track.py status        (print the curve vs SPY)
"""
import json
import sys
import logging
from pathlib import Path

log = logging.getLogger(__name__)
ROOT = Path(__file__).parent
SNAP = ROOT / "cache" / "model_portfolio.json"

_DDL = """CREATE TABLE IF NOT EXISTS model_history(
    date TEXT PRIMARY KEY, nav REAL, spy REAL, model_id TEXT)"""


def _conn():
    from database import get_conn
    return get_conn()


def _close_on(c, ticker, date):
    r = c.execute("SELECT close FROM daily_prices WHERE ticker=? AND date<=? "
                  "ORDER BY date DESC LIMIT 1", (ticker, date)).fetchone()
    return float(r["close"]) if r and r["close"] else None


def load_snapshot():
    try:
        return json.loads(SNAP.read_text(encoding="utf-8"))
    except Exception:
        return None


class ConcentrationError(Exception):
    """Raised when a candidate model book is one theme wearing several tickers."""


def concentration_check(positions, max_theme=None):
    """Bloc read on a candidate book. Returns the `blocs.concentration()` dict (ok=False when a
    single correlated theme exceeds the cap). Never raises — callers decide what to do."""
    import blocs
    import portfolio_builder as PB
    w = {p["ticker"]: float(p["weight"]) for p in positions if p.get("ticker")}
    rets = {t: PB._returns(t) for t in w}
    return blocs.report(w, rets, PB._returns("SPY"),
                        max_theme=(max_theme if max_theme is not None else blocs.MAX_THEME_DEFAULT))


def init(positions, cash_pct, model_id, note="", max_theme=None, force=False):
    """Freeze a model: positions = [{ticker, weight}] (weights sum to 1-cash). Entry =
    latest close in the DB per name. Archives any existing snapshot first.

    GATED ON THEME CONCENTRATION (added 2026-07-29). The 2026-07-10 book froze with 26% in
    semiconductors — SITM+MU+SMTC — and those three names produced -5.00% of its -5.05% total loss
    while the other seven netted -0.05%. The old guardrail cleared it because MU's full-sample
    correlation to the other two sat under 0.55, so a third leg of the same trade was counted as
    diversification. `blocs.py` fixes the detection; this refuses to freeze the result.

    The owner will FOLLOW this book, so the gate raises rather than warns — a warning in a log is not
    a guardrail for a portfolio someone acts on. `force=True` overrides deliberately and records
    that the override happened, so an intentional concentrated bet stays possible but never silent.
    """
    from database import get_latest_market_date
    conc = concentration_check(positions, max_theme)
    if not conc["ok"] and not force:
        import blocs as _B
        raise ConcentrationError(
            "refusing to freeze this model book — theme concentration:\n"
            + _B.to_text(conc)
            + "\n\nFix by dropping/replacing names in the offending bloc, or pass force=True to "
              "freeze it anyway (the override is recorded in the snapshot).")
    # SUPERSEDED BY THE FLAGSHIP FUND (2026-11-15). Re-freezing a fresh book was the old way to
    # "manage" it, and it erased the previous book's daily NAV (the DELETE below) — the record a
    # managed fund exists to keep. Once fund.json exists, changes go through fund.py review.
    if (ROOT / "cache" / "fund.json").exists() and not force:
        raise SystemExit("REFUSED: the Flagship Fund is live (cache/fund.json). Change the book with a "
                         "review — `python fund.py check/review FILE` or `jarvis_outbox.py fund-review` — "
                         "not a re-freeze. See FUND_RULES.md.")
    with _conn() as c:
        c.execute(_DDL)
        d = get_latest_market_date()
        old = load_snapshot()
        if old:
            hist = old.setdefault("archived", [])
            # keep prior archives, drop the live fields into the archive list
            prev = {k: old[k] for k in ("model_id", "date", "positions", "cash_pct") if k in old}
            prev["archived_on"] = d
            hist.append(prev)
        rows = []
        for p in positions:
            px = _close_on(c, p["ticker"], d)
            if px is None:
                log.warning("model init: %s has no price — EXCLUDED (weight renormalized)", p["ticker"])
                continue
            rows.append({"ticker": p["ticker"], "weight": p["weight"], "entry": px})
        wsum = sum(r["weight"] for r in rows)
        if wsum <= 0:
            raise SystemExit("model init: no priceable positions")
        target = 1 - cash_pct
        for r in rows:
            r["weight"] = round(r["weight"] * target / wsum, 5)
        spy = _close_on(c, "SPY", d)
        # Re-run the bloc read on the FINAL rows: names can be dropped above for missing prices and
        # weights renormalised, either of which changes theme concentration from what was checked.
        final_conc = concentration_check(rows, max_theme)
        snap = {"model_id": model_id, "date": d, "note": note, "cash_pct": cash_pct,
                "positions": rows, "spy_entry": spy,
                "concentration": {k: final_conc[k] for k in
                                  ("ok", "max_theme", "blocs", "top_weight", "top_label",
                                   "n_blocs", "eff_bets", "mechanisms")},
                "forced": bool(force and not final_conc["ok"]),
                "archived": (old or {}).get("archived", [])}
        if snap["forced"]:
            log.warning("model init: FROZE OVER-CAP — %s is %.0f%% of the book (force=True)",
                        final_conc["top_label"], (final_conc["top_weight"] or 0) * 100)
        SNAP.parent.mkdir(parents=True, exist_ok=True)
        SNAP.write_text(json.dumps(snap, indent=1), encoding="utf-8")
        c.execute("DELETE FROM model_history WHERE model_id != ?", (model_id,))
    return snap


def _nav_on(c, snap, d):
    """Model NAV and SPY-relative on one date. Returns (nav, spy_rel, stale_weight)."""
    nav, stale_w = snap["cash_pct"], 0.0
    for p in snap["positions"]:
        px = _close_on(c, p["ticker"], d)
        fresh = c.execute("SELECT 1 FROM daily_prices WHERE ticker=? AND date=?",
                          (p["ticker"], d)).fetchone()
        if px is None:
            stale_w += p["weight"]
            nav += p["weight"]              # carried at entry: no data at all yet
            continue
        if not fresh:
            stale_w += p["weight"]
        nav += p["weight"] * (px / p["entry"])
    spy_e, spy = snap.get("spy_entry"), _close_on(c, "SPY", d)
    spy_rel = (spy / spy_e) if (spy and spy_e) else None
    return nav, spy_rel, stale_w


def update():
    """Store the model NAV (1.0 = inception) for EVERY trading day still missing since
    inception — not just the latest one.

    Until 2026-08-09 this wrote exactly one row, for get_latest_market_date(). If the daily
    refresh did not run on a given day (PC asleep, task skipped, a failed run), that session's
    NAV was never written and nothing ever went back for it: the stored curve held 07-30,
    07-31, 08-03, 08-04, 08-07 while daily_prices had all seven sessions. A track record with
    silent holes understates volatility and cannot be audited, which defeats the entire point
    of freezing a model book. Backfilling is free — the closes are already in the DB.

    A day whose prices are >30% stale is still skipped: a mostly-stale NAV is a fake number.
    """
    snap = load_snapshot()
    if not snap:
        return None
    from database import get_latest_market_date
    with _conn() as c:
        c.execute(_DDL)
        d = get_latest_market_date()
        if not d or d < snap["date"]:
            return None

        # every session from inception to now that has prices but no NAV row yet
        sessions = [r[0] for r in c.execute(
            "SELECT DISTINCT date FROM daily_prices WHERE date>=? AND date<=? ORDER BY date",
            (snap["date"], d)).fetchall()]
        have = {r[0] for r in c.execute(
            "SELECT date FROM model_history WHERE model_id=?", (snap["model_id"],)).fetchall()}
        todo = [s for s in sessions if s not in have or s == d]   # always re-mark the latest

        written, last = 0, None
        for s in todo:
            nav, spy_rel, stale_w = _nav_on(c, snap, s)
            if stale_w > 0.30:
                log.warning("model update: %.0f%% of weight stale on %s — NAV not written",
                            stale_w * 100, s)
                continue
            c.execute("INSERT OR REPLACE INTO model_history(date,nav,spy,model_id) VALUES(?,?,?,?)",
                      (s, round(nav, 5), round(spy_rel, 5) if spy_rel else None, snap["model_id"]))
            written += 1
            last = {"date": s, "nav": round(nav, 5),
                    "spy": round(spy_rel, 5) if spy_rel else None}
        if written > 1:
            log.info("model update: wrote %d NAV point(s), backfilling missed sessions", written)
    return last


def status():
    snap = load_snapshot()
    if not snap:
        print("No model snapshot. Run: python model_track.py init")
        return
    with _conn() as c:
        c.execute(_DDL)
        rows = c.execute("SELECT date,nav,spy FROM model_history WHERE model_id=? ORDER BY date",
                         (snap["model_id"],)).fetchall()
    print(f"Model '{snap['model_id']}' since {snap['date']} — {len(snap['positions'])} names "
          f"+ {snap['cash_pct']*100:.0f}% cash (cash earns 0 here; real cash would earn ~4%)")
    for p in snap["positions"]:
        print(f"   {p['ticker']:6} {p['weight']*100:4.1f}%  entry ${p['entry']:,.2f}")
    if not rows:
        print("No NAV points yet — first one lands on the next daily refresh.")
        return
    last = rows[-1]
    ret = (last["nav"] - 1) * 100
    spy = ((last["spy"] - 1) * 100) if last["spy"] else None
    alpha = (ret - spy) if spy is not None else None
    print(f"\n{len(rows)} day(s) tracked · model {ret:+.2f}% · SPY {spy:+.2f}%"
          f" · alpha {alpha:+.2f}%" if spy is not None else
          f"\n{len(rows)} day(s) tracked · model {ret:+.2f}% · SPY n/a")


def _parse_pairs(args):
    """TICKER:WEIGHT_PERCENT ... -> [{ticker, weight}] with weights as fractions.
    Accepts 'MU:9' or 'MU:0.09'; anything > 1 is read as a percent."""
    out = []
    for a in args:
        if ":" not in a:
            raise SystemExit(f"expected TICKER:WEIGHT, got {a!r}")
        tk, w = a.split(":", 1)
        v = float(w)
        out.append({"ticker": tk.strip().upper(), "weight": (v / 100.0 if v > 1 else v)})
    return out


def check(positions, max_theme=None):
    """Print the bloc/concentration read for a candidate book WITHOUT freezing anything.
    This is what /jarvis-build runs before proposing a slate to the owner."""
    import blocs as _B
    c = concentration_check(positions, max_theme)
    inv = sum(p["weight"] for p in positions)
    print(f"candidate: {len(positions)} names, {inv*100:.0f}% invested "
          f"({(1-inv)*100:.0f}% cash)")
    print(f"mechanisms: {' + '.join(c['mechanisms'])}\n")
    print(_B.to_text(c))
    print("\nVERDICT: " + ("PASS — safe to freeze." if c["ok"] else
                           "FAIL — freeze will be REFUSED. Replace a name in the offending bloc."))
    return c


def _cli_freeze(argv):
    """freeze --id NAME [--note "..."] [--cash 10] [--force] TICKER:W TICKER:W ..."""
    import argparse
    ap = argparse.ArgumentParser(prog="model_track.py freeze")
    ap.add_argument("--id", required=True, help="model_id, e.g. jarvis-hc-2026-07-29")
    ap.add_argument("--note", default="", help="one line on what this mix IS and why")
    ap.add_argument("--cash", type=float, default=10.0, help="cash sleeve %% (default 10)")
    ap.add_argument("--max-theme", type=float, default=None,
                    help="theme cap %% (default from blocs.MAX_THEME_DEFAULT)")
    ap.add_argument("--force", action="store_true",
                    help="freeze even if a theme breaches the cap (recorded in the snapshot)")
    ap.add_argument("positions", nargs="+", help="TICKER:WEIGHT_PERCENT ...")
    a = ap.parse_args(argv)
    pos = _parse_pairs(a.positions)
    mt = (a.max_theme / 100.0) if a.max_theme else None
    try:
        snap = init(pos, a.cash / 100.0, a.id, a.note, max_theme=mt, force=a.force)
    except ConcentrationError as e:
        print(f"REFUSED.\n\n{e}")
        raise SystemExit(2)
    print(f"FROZEN '{snap['model_id']}' on {snap['date']} — {len(snap['positions'])} names "
          f"+ {snap['cash_pct']*100:.0f}% cash")
    if snap.get("forced"):
        print("  WARNING: frozen OVER the theme cap via --force (recorded as forced=true).")
    for p in snap["positions"]:
        print(f"   {p['ticker']:6} {p['weight']*100:4.1f}%  entry ${p['entry']:,.2f}")
    n_arch = len(snap.get("archived") or [])
    print(f"  previous model archived ({n_arch} in the archive) — its record is not erased.")
    print("  NAV tracking starts on the next daily refresh (run_data step 11).")
    return snap


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "check":
        check(_parse_pairs(sys.argv[2:]))
    elif cmd == "freeze":
        _cli_freeze(sys.argv[2:])
    elif cmd == "update":
        print(update() or "not updated (no snapshot / stale prices)")
    elif cmd == "status":
        status()
    else:
        print(__doc__)
