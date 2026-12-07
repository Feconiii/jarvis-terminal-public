"""Sentinel health CLI — the "is it alive" one-liner:  python3 -m sentinel.health"""
from __future__ import annotations

from pathlib import Path

from . import config, db


def main() -> None:
    cfg = config.load()
    dbfile = Path(cfg["runtime_dir"]) / "sentinel.db"
    if not dbfile.exists():
        print("NO DATABASE — sentinel has never run here.")
        return
    conn = db.connect(cfg["runtime_dir"])
    last = conn.execute("SELECT MAX(ts_utc) t FROM health").fetchone()["t"]
    print(f"sentinel.db {dbfile.stat().st_size / 1e6:.1f} MB · last activity {last or 'never'} UTC")
    rows = conn.execute(
        """SELECT component, COUNT(*) n, SUM(ok) oks, AVG(latency_ms) ms,
                  MAX(CASE WHEN ok=0 THEN detail END) last_err
           FROM health WHERE ts_utc > datetime('now','-1 day')
           GROUP BY component ORDER BY component""").fetchall()
    for r in rows:
        print(f"  {r['component']:20s} {r['n']:4d} cycles/24h  {100*r['oks']/r['n']:5.1f}% ok  avg {r['ms'] or 0:5.0f}ms")
        if r["last_err"]:
            print(f"      last error: {r['last_err'][:100]}")
    # 4-day window so a weekend read still shows Friday's session instead of a scary zero
    b = conn.execute(
        """SELECT COUNT(*) c, COUNT(DISTINCT ticker) t, MAX(ts_utc) latest
           FROM bars WHERE ts_utc > datetime('now','-4 day')""").fetchone()
    print(f"  bars(recent): {b['c']} rows · {b['t']} tickers · latest {b['latest'] or 'n/a'}")
    st = conn.execute("SELECT new_state, ts_utc FROM states ORDER BY ts_utc DESC LIMIT 1").fetchone()
    print(f"  state: {st['new_state'] + ' since ' + st['ts_utc'] if st else 'NORMAL (shadow mode, no transitions logged yet)'}")
    # alert delivery health — the metric that would have caught the 2026-07-21 silent-failure bug
    a = conn.execute(
        """SELECT COUNT(*) n, SUM(delivered) d FROM alerts WHERE ts_utc > datetime('now','-7 day')""").fetchone()
    if a and a["n"]:
        undelivered = a["n"] - (a["d"] or 0)
        flag = "  ⚠ UNDELIVERED ALERTS — check config/network" if undelivered else ""
        print(f"  alerts(7d): {a['n']} generated, {a['d'] or 0} delivered{flag}")
    hb = conn.execute(
        "SELECT ts_utc FROM alerts WHERE severity='system' AND title LIKE 'Sentinel daily%' ORDER BY ts_utc DESC LIMIT 1").fetchone()
    print(f"  last heartbeat: {hb['ts_utc'] if hb else 'none yet'}")
    # DATA CHANNEL — is the brain actually being fed? This line exists because its absence let the
    # cloud briefs run blind for three weeks (the snapshot silently exceeded ntfy's 4KB cap and was
    # turned into a file attachment). "Service is active" said nothing about whether Claude could
    # read anything; this says it directly.
    try:
        from . import datafeed, events
        warn = datafeed.stale_publish(conn)
        df = conn.execute(
            "SELECT ts_utc, detail FROM health WHERE component='datafeed' AND ok=1 "
            "ORDER BY ts_utc DESC LIMIT 1").fetchone()
        print(f"  data channel: {'⚠ ' + warn if warn else 'ok · ' + (df['detail'] if df else '')}")
        q = events.load(cfg["runtime_dir"])
        openq = q.get("open") or []
        kinds = ", ".join(sorted({e.get("kind", "?") for e in openq})) if openq else "none"
        print(f"  event queue: {len(openq)} open ({kinds}) · {len(q.get('closed') or {})} researched")
    except Exception as e:
        print(f"  data channel: UNKNOWN ({type(e).__name__}: {e})")


if __name__ == "__main__":
    main()
