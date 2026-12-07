"""Sentinel main loop — the long-running systemd process (ARCHITECTURE.md §2).
Market hours (ET): collect every cycle_minutes 9:30–16:00 + lighter pre (8:00–9:30) and
post-close (16:00–16:30) reads. Off-hours: hourly heartbeat cycle. All storage UTC.
Signal engine + state machine plug in here once built (shadow mode first)."""
from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db, collector, live, sources, alert

ET = ZoneInfo("America/New_York")

# NYSE full-day holidays 2026 (hardcoded per-year, per ARCHITECTURE; re-verify each January).
# One list for the whole Sentinel, in sessions.py, so the earnings alert reads the same calendar.
from .sessions import HOLIDAYS, HOLIDAYS_2026, calendar_gap  # noqa: E402,F401


def market_phase(now: datetime) -> str:
    if now.weekday() >= 5 or now.strftime("%Y-%m-%d") in HOLIDAYS:
        return "closed"
    hm = now.hour * 60 + now.minute
    if 9 * 60 + 30 <= hm < 16 * 60:
        return "open"
    if 8 * 60 <= hm < 9 * 60 + 30 or 16 * 60 <= hm < 16 * 60 + 30:
        return "edge"           # pre-market gap-risk read / settle read
    return "closed"


def consecutive_primary_failures(conn, primary: str) -> int:
    rows = conn.execute(
        "SELECT ok FROM health WHERE component=? ORDER BY ts_utc DESC LIMIT 10",
        (f"source:{primary}",)).fetchall()
    n = 0
    for r in rows:
        if r["ok"]:
            break
        n += 1
    return n


def _store_daily(conn, bars: list[dict]) -> None:
    now = db.utcnow()
    conn.executemany(
        """INSERT OR REPLACE INTO bars VALUES
           (:ticker,:ts_utc,:open,:high,:low,:close,:volume,:source,:fetched)""",
        [{**b, "fetched": now} for b in bars])
    conn.commit()


def daily_refresh(conn, cfg) -> None:
    """Refresh the 70d daily-bar context window (signal engine's lookback)."""
    import time as _t
    t0 = _t.monotonic()
    try:
        bars, detail = sources.yahoo_daily(config.live_universe(conn, cfg))
        _store_daily(conn, bars)
        db.log_health(conn, "daily_refresh", True, int((_t.monotonic() - t0) * 1000), detail)
    except Exception as e:
        db.log_health(conn, "daily_refresh", False, int((_t.monotonic() - t0) * 1000),
                      f"{type(e).__name__}: {e}")

    # CBOE indices come from CBOE, not Yahoo (2026-07-26). Yahoo silently stopped serving ^VIX3M
    # after 2026-07-17 while ^VIX kept printing, which killed the VIX/VIX3M panic-curve signal.
    # Logged as its OWN health row so this feed going dark is visible instead of hiding inside
    # a "daily_refresh OK" that only really covered the equities.
    t1 = _t.monotonic()
    try:
        bars, detail = sources.cboe_index_daily()
        _store_daily(conn, bars)
        db.log_health(conn, "cboe_indices", True, int((_t.monotonic() - t1) * 1000), detail)
    except Exception as e:
        db.log_health(conn, "cboe_indices", False, int((_t.monotonic() - t1) * 1000),
                      f"{type(e).__name__}: {e}")


def run() -> None:
    cfg = config.load()
    conn = db.connect(cfg["runtime_dir"])
    machine = live.load_machine(conn)
    alerts_on = bool((cfg.get("alerts") or {}).get("enabled")) and (cfg.get("alerts") or {}).get("ntfy_topic")
    print(f"[sentinel] up — runtime={cfg['runtime_dir']} primary={cfg['sources']['primary']} "
          f"state={machine.state} ({'ALERTS LIVE (cap ' + str(cfg['alerts'].get('daily_cap', 4)) + '/day)' if alerts_on else 'SHADOW MODE — no alerts'})", flush=True)
    last_prune = 0.0
    last_daily = ""
    while True:
        now = datetime.now(ET)
        phase = market_phase(now)
        if now.strftime("%Y-%m-%d") != last_daily:
            gap = calendar_gap(now.date())      # a year with no holiday list must say so (S3)
            if gap:
                print(f"[sentinel] WARNING {gap}", flush=True)
                db.log_health(conn, "calendar", False, 0, gap)
            daily_refresh(conn, cfg)
            last_daily = now.strftime("%Y-%m-%d")
        if phase in ("open", "edge"):
            collector.run_cycle(conn, cfg)
            try:
                line = live.signal_pass(conn, cfg, machine)
                print(f"[{now:%H:%M ET}] {line}", flush=True)
            except Exception as e:
                db.log_health(conn, "signal_pass", False, 0, f"{type(e).__name__}: {e}")
            try:
                if alert.maybe_daily_heartbeat(conn, cfg):
                    print(f"[{now:%H:%M ET}] daily heartbeat sent", flush=True)
            except Exception as e:
                db.log_health(conn, "heartbeat_push", False, 0, f"{type(e).__name__}: {e}")
            fails = consecutive_primary_failures(conn, cfg["sources"]["primary"])
            if fails == cfg["sources"]["fail_alert_after"]:
                print(f"[sentinel] WARNING primary source down {fails} consecutive cycles", flush=True)
            sleep_s = cfg["cycle_minutes"] * 60 if phase == "open" else 15 * 60
        else:
            db.log_health(conn, "heartbeat", True, 0, "off-hours")
            sleep_s = 15 * 60      # 15-min off-hours cadence keeps brief delivery responsive
        # ALWAYS (every phase): deliver any cloud-written brief on the outbox branch. The CCR
        # sandbox can't curl ntfy, so the droplet is its delivery arm — and the pre-market /
        # post-close briefs land while the market is CLOSED, so this must run off-hours too.
        try:
            from . import relay
            r = relay.check_and_deliver(conn, cfg)
            if r:
                print(f"[{now:%H:%M ET}] {r}", flush=True)
        except Exception as e:
            db.log_health(conn, "brief_relay", False, 0, f"{type(e).__name__}: {e}")
        if time.monotonic() - last_prune > 86400:
            db.prune(conn, cfg["prune"]["bars_days"], cfg["prune"]["health_days"])
            last_prune = time.monotonic()
        time.sleep(sleep_s)


if __name__ == "__main__":
    run()
