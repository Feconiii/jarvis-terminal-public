"""One collection cycle: primary source → fallback → store → health. Called by main.py's loop;
also runnable directly for a smoke test:  python3 -m sentinel.collector --once"""
from __future__ import annotations

import time

from . import config, db, sources


def run_cycle(conn, cfg: dict) -> bool:
    """Returns True if any bars were stored this cycle."""
    uni = config.live_universe(conn, cfg)
    order = [cfg["sources"]["primary"], cfg["sources"]["fallback"]]
    stored = False
    for i, name in enumerate(order):
        fn = sources.SOURCES.get(name)
        if fn is None:
            db.log_health(conn, f"source:{name}", False, 0, "unknown source in config")
            continue
        t0 = time.monotonic()
        try:
            bars, detail = fn(uni)
            ms = int((time.monotonic() - t0) * 1000)
            now = db.utcnow()
            conn.executemany(
                """INSERT OR REPLACE INTO bars VALUES
                   (:ticker,:ts_utc,:open,:high,:low,:close,:volume,:source,:fetched)""",
                [{**b, "fetched": now} for b in bars])
            conn.commit()
            db.log_health(conn, f"source:{name}", True, ms, f"{detail}, {len(bars)} bars")
            stored = True
            break                      # primary worked (or fallback did) — done
        except Exception as e:
            ms = int((time.monotonic() - t0) * 1000)
            db.log_health(conn, f"source:{name}", False, ms, f"{type(e).__name__}: {e}")
            if i == 0:
                # primary failed — fall through to fallback; consecutive-failure alarm is
                # main.py's job (it reads the health table, keeping this function stateless)
                continue
    return stored


if __name__ == "__main__":
    cfg = config.load()
    conn = db.connect(cfg["runtime_dir"])
    ok = run_cycle(conn, cfg)
    n = conn.execute("SELECT COUNT(*) c, COUNT(DISTINCT ticker) t FROM bars").fetchone()
    print(f"cycle {'OK' if ok else 'FAILED'} — bars table: {n['c']} rows, {n['t']} tickers")
