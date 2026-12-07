"""Tests for the 2026-11-12 cleanup (his yes):
  1. data_health exit codes — STALE (1) no longer fails the refresh; BROKEN or a crashed check (2) does.
     Checked end-to-end through run_daily.sh's own branch logic, not just the Python function.
  2. names that stop pricing drop out on their own (data/price_health.py, 5 failed refreshes in a row)
     and come back when they price again; old calls are never touched.
No network; the price-health tests use a throwaway SQLite file. Run:  python tests/test_health_and_dead_tickers.py"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

import data_health as H  # noqa: E402
from data import universe as U  # noqa: E402


def _rows(*statuses):
    return [{"feed": f"f{i}", "status": s} for i, s in enumerate(statuses)]


# ── 1. data_health exit codes ────────────────────────────────────────────────
def test_exit_code_all_ok():
    assert H.exit_code(_rows("OK", "OK")) == 0


def test_exit_code_stale_only_is_1():
    assert H.exit_code(_rows("OK", "STALE", "STALE")) == 1


def test_exit_code_broken_wins_over_stale():
    assert H.exit_code(_rows("STALE", "BROKEN", "OK")) == 2


def _health_block() -> str:
    """run_daily.sh from the data_health step to the end, verbatim, so the test runs the shipped logic."""
    src = (ROOT / "run_daily.sh").read_text(encoding="utf-8")
    return src[src.index("# Independent verdict on the DATA"):]


def _run_health_branch(hc: int):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "data_health.py").write_text(f"import sys; sys.exit({hc})\n")
        log = d / "run.log"
        script = (
            'set -u\nFAILED=""\nstamp() { echo "[t]"; }\n'
            f'PY="{Path(sys.executable).as_posix()}"\nLOG="{log.as_posix()}"\n'
            f'cd "{d.as_posix()}"\n' + _health_block()
        )
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        return r.returncode, log.read_text(encoding="utf-8"), r.stderr


def test_run_daily_health_branch():
    if shutil.which("bash") is None:
        print("    (skipped: no bash)")
        return
    for hc, want_exit, want_line in [
        (0, 0, "all feeds fresh"),
        (1, 0, "some feeds STALE"),
        (2, 1, "FINISHED WITH PROBLEMS: data_health"),
        (3, 1, "FINISHED WITH PROBLEMS: data_health"),   # any other failure still fails the run
    ]:
        code, log, err = _run_health_branch(hc)
        assert code == want_exit, (hc, code, err)
        assert want_line in log, (hc, log)


def test_crashed_check_exits_2():
    """A check that cannot run must not be mistaken for 'only stale'."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "database.py").write_text(                      # shadows the real module
            "def get_conn():\n    raise RuntimeError('db gone')\n")
        code = (f"import sys, runpy; sys.path[:0] = [{str(d)!r}, {str(ROOT)!r}]; "
                f"sys.argv = ['data_health.py', '--quiet']; "
                f"runpy.run_path({str(ROOT / 'data_health.py')!r}, run_name='__main__')")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=d)
        assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
        assert "db gone" in r.stderr


# ── 2. dead tickers ──────────────────────────────────────────────────────────
def _temp_db(monkeypatch, d):
    import database
    monkeypatch.setattr(database, "DB_PATH", Path(d) / "t.db")
    with database.get_conn() as c:
        c.execute("CREATE TABLE daily_prices (ticker TEXT, date TEXT, close REAL)")
    return database


def _prices(database, day, tickers):
    with database.get_conn() as c:
        c.executemany("INSERT INTO daily_prices VALUES (?, ?, 1.0)", [(t, day) for t in tickers])


def test_seeded_names_are_dropped_now(monkeypatch):
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        _temp_db(monkeypatch, d)
        assert {"CWEN-A", "CPRX", "AVNS", "BLFS"} <= P.dropped()
        assert U.drop_dead(["MU", "AVNS", "CWEN", "CWEN-A", "CPRX", "BLFS", "SPY"]) == ["MU", "CWEN", "SPY"]


def test_five_failed_refreshes_drop_then_a_price_revives(monkeypatch):
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]                 # 60 names so the market date counts
        _prices(db, "2026-11-01", live + ["ZZZ"])
        for n in range(1, P.DROP_AFTER + 1):
            day = f"2026-11-{n + 1:02d}"
            _prices(db, day, live)                           # ZZZ never prices again
            out = P.record(live + ["ZZZ"], today=date.fromisoformat(day))
            if n < P.DROP_AFTER:
                assert out["failing"] == {"ZZZ": n} and "ZZZ" not in P.dropped(), (n, out)
        assert out["dropped"] == ["ZZZ"] and "ZZZ" in P.dropped()
        assert U.drop_dead(["L1", "ZZZ"]) == ["L1"]
        _prices(db, "2026-11-09", live + ["ZZZ"])            # it prices again (the weekly probe)
        out = P.record(live + ["ZZZ"], today=date(2026, 11, 9))
        assert out["revived"] == ["ZZZ"] and "ZZZ" not in P.dropped()


def test_one_good_night_resets_the_streak(monkeypatch):
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]
        for day, names in [("2026-11-02", live), ("2026-11-03", live), ("2026-11-04", live + ["YYY"]),
                           ("2026-11-05", live), ("2026-11-06", live), ("2026-11-09", live),
                           ("2026-11-10", live)]:
            _prices(db, day, names)
            out = P.record(live + ["YYY"], today=date.fromisoformat(day))
        assert out["failing"] == {"YYY": 4} and "YYY" not in P.dropped()


def test_streak_counts_market_dates_not_refreshes(monkeypatch):
    """The host refreshes 3x per market date (17:30 + 21:00 ET, and Saturday against Friday's bars).
    A name missing ONE market date must be 1/5 after all three, not 3/5 — otherwise a 2-day Yahoo
    glitch drops real index members (TCBI, 2026-11-12: one missed bar, 2/5 after one day)."""
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]
        _prices(db, "2026-11-11", live + ["TCBI"])
        _prices(db, "2026-11-12", live)                      # TCBI misses 11-12
        for today in (date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14)):   # 3 refreshes
            out = P.record(live + ["TCBI"], today=today)
        assert out["failing"] == {"TCBI": 1}, out
        # five DISTINCT missed market dates still drop it
        drops = []
        for day in ("2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18"):
            _prices(db, day, live)
            for _ in range(2):                                         # 17:30 and 21:00 runs
                out = P.record(live + ["TCBI"], today=date.fromisoformat(day))
                drops += [(day, t) for t in out["dropped"]]
        assert drops == [("2026-11-18", "TCBI")], drops


def test_a_row_from_the_old_code_is_never_counted_early(monkeypatch):
    """The old code stamped last_failed with the run's UTC date: the Friday 21:00 ET run is Saturday
    02:00 UTC, so it wrote 11-14 for market date 11-13. The new code's Saturday --full run (market
    11-13) must see that day as already counted, or a 4/5 name is dropped a day early."""
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]
        _prices(db, "2026-11-12", live + ["TCBI"])
        _prices(db, "2026-11-13", live)                       # TCBI misses Friday
        with db.get_conn() as c:
            P._ensure(c)
            c.execute("INSERT INTO price_failures (ticker, streak, first_failed, last_failed, "
                      "dropped_on) VALUES ('TCBI', 4, '2026-11-12', '2026-11-14', NULL)")
        out = P.record(live + ["TCBI"], today=date(2026, 11, 14))
        assert out["failing"] == {"TCBI": 4} and not out["dropped"], out
        assert "TCBI" not in P.dropped()


def test_dropped_is_a_pure_read(monkeypatch):
    """dropped() runs several times per refresh and on the laptop mirror: it must never write.
    On a read-only database it must still return the dropped names (the old version tried to
    CREATE/INSERT, failed, and returned 'nothing dropped' -> every dead name back in)."""
    import sqlite3
    from contextlib import contextmanager
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]
        _prices(db, "2026-11-02", live)
        P.record(live, today=date(2026, 11, 2))          # creates the table + seed (the writer)
        path = str(db.DB_PATH)

        @contextmanager
        def ro_conn():
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                yield c
            finally:
                c.close()

        monkeypatch.setattr(P, "get_conn", ro_conn)
        assert {"CWEN-A", "CPRX", "AVNS", "BLFS"} <= P.dropped()

    # no table yet (fresh database): the seed is the answer, and nothing gets created
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        monkeypatch.setattr(P, "get_conn", db.get_conn)
        assert P.dropped() == frozenset(P.SEED_DROPPED)
        with db.get_conn() as c:
            assert not c.execute("SELECT name FROM sqlite_master WHERE name='price_failures'").fetchall()


def test_market_holiday_fails_nobody(monkeypatch):
    """A second refresh with no new market day must not count against names that are current."""
    from datetime import date
    from data import price_health as P
    with tempfile.TemporaryDirectory() as d:
        db = _temp_db(monkeypatch, d)
        live = [f"L{i}" for i in range(60)]
        _prices(db, "2026-11-10", live)
        for _ in range(P.DROP_AFTER + 2):
            out = P.record(live, today=date(2026, 11, 11))
        assert out == {"dropped": [], "revived": [], "failing": {}}


def test_drop_dead_survives_a_broken_db(monkeypatch):
    """A database that cannot be read drops NOTHING; it must never empty the universe."""
    import database
    monkeypatch.setattr(database, "DB_PATH", Path("Z:/no/such/dir/x.db"))
    assert U.drop_dead(["MU", "AVNS"]) == ["MU", "AVNS"]


def test_stale_for_weeks_is_broken():
    """A feed past its window by more than STALE_IS_BROKEN_AFTER trading days must fail the run."""
    from datetime import date, timedelta
    today = date(2026, 11, 12)

    def status_for(days_old):
        stamp = (today - timedelta(days=days_old)).isoformat()

        class _Cur:
            def __init__(self, v): self.v = v
            def fetchone(self): return (self.v,)

        class _Conn:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql, *a):
                return _Cur(1000 if "COUNT" in sql else stamp)

        import database
        old_conn, old_book = database.get_conn, H._book_stamp
        database.get_conn, H._book_stamp = (lambda: _Conn()), (lambda: stamp)
        try:
            rows = H.check(today)
        finally:
            database.get_conn, H._book_stamp = old_conn, old_book
        return {r["feed"]: r["status"] for r in rows}

    # sentiment: limit 4 trading days. ~2 weeks old (10 trading days) = STALE, ~5 weeks = BROKEN.
    assert status_for(14)["sentiment"] == "STALE"
    assert status_for(35)["sentiment"] == "BROKEN"
    assert status_for(1)["sentiment"] == "OK"
    # the book is a MANUAL sync no refresh can repair: old = STALE (pushed), never BROKEN
    # (which would fail every nightly run until he re-syncs and bury real failures again)
    assert status_for(21)["book"] == "STALE"
    assert status_for(60)["book"] == "STALE"


def test_health_ages_feeds_on_the_new_york_date(monkeypatch):
    """The host is on UTC: its 21:00 ET Thursday run is Friday 02:00 UTC. Prices from Tuesday are
    2 trading days old in New York (OK, limit 2), not 3 (STALE)."""
    from datetime import datetime, timezone
    monkeypatch.setattr(H, "_utcnow", lambda: datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc))
    assert H.market_today().isoformat() == "2026-11-12"

    class _Cur:
        def __init__(self, v): self.v = v
        def fetchone(self): return (self.v,)

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, *a): return _Cur(1000 if "COUNT" in sql else "2026-11-10")

    import database
    monkeypatch.setattr(database, "get_conn", lambda: _Conn())
    monkeypatch.setattr(H, "_book_stamp", lambda: "2026-11-10")
    rows = {r["feed"]: r for r in H.check()}
    assert rows["prices"]["age_td"] == 2 and rows["prices"]["status"] == "OK", rows["prices"]


def test_unchanged_stale_feed_is_re_pushed_weekly(monkeypatch):
    """Same unhealthy set: quiet for a week, then ONE reminder (it used to go silent forever)."""
    from datetime import datetime, timezone
    import alerts
    import database
    pushes = []
    monkeypatch.setattr(alerts, "notify", lambda title, body, **k: pushes.append(title))
    rows = [{"feed": "book", "status": "STALE", "detail": "15 trading days old (limit 10)",
             "feeds": "every dollar figure", "repair": "/jarvis-portfolio"}]
    with tempfile.TemporaryDirectory() as d:
        monkeypatch.setattr(database, "DB_PATH", Path(d) / "t.db")
        with database.get_conn() as c:
            c.execute("CREATE TABLE risk_state (key TEXT PRIMARY KEY, value TEXT, "
                      "updated_at TEXT DEFAULT (datetime('now')))")
        from datetime import timedelta
        clock = [datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc)]
        monkeypatch.setattr(H, "_utcnow", lambda: clock[0])
        assert H.alert(rows) is True and len(pushes) == 1            # first time: push
        clock[0] += timedelta(days=1)
        assert H.alert(rows) is False and len(pushes) == 1           # next night: quiet
        clock[0] += timedelta(days=H.REPUSH_AFTER_DAYS)
        assert H.alert(rows) is True and len(pushes) == 2            # a week on: one reminder
        clock[0] += timedelta(hours=4)
        assert H.alert(rows) is False and len(pushes) == 2           # and quiet again after it


def test_universe_fallback_drops_dead(monkeypatch):
    """get_universe_tickers' offline fallback (SP500_CLEAN) — also read by short_finra — is filtered."""
    class _Broken:
        def __enter__(self): raise RuntimeError("no db")
        def __exit__(self, *a): return False

    monkeypatch.setattr(U, "get_conn", lambda: _Broken())
    from data import price_health
    monkeypatch.setattr(price_health, "dropped", lambda: frozenset({"AVNS", "CPRX"}))
    monkeypatch.setattr(U, "SP500_CLEAN", [("MU", "", "", ""), ("AVNS", "", "", ""), ("CPRX", "", "", "")])
    assert U.get_universe_tickers() == ["MU"]


def test_run_data_assembly_drops_dead_from_every_source(monkeypatch):
    """The real run_data wiring: dead names arriving as held, theme or verdict names are dropped too."""
    import run_data as R
    import themes_lib
    import verdicts
    from data import portfolio_loader
    from data import price_health
    monkeypatch.setattr(price_health, "dropped", lambda: frozenset({"CWEN-A", "CPRX", "AVNS", "HALT"}))
    monkeypatch.setattr(U, "get_universe_tickers", lambda: ["MU", "CWEN-A"])
    monkeypatch.setattr(portfolio_loader, "get_held_tickers", lambda: ["ENVA", "HALT"])
    monkeypatch.setattr(themes_lib, "all_tickers", lambda: ["NBIS", "CPRX"])
    monkeypatch.setattr(verdicts, "all_verdicts", lambda: {"ROKU": {}, "AVNS": {}, "CPRX": {}})
    # HALT is dropped but HELD: a held name is always fetched.
    assert R.assemble_tickers() == ["MU", "ENVA", "HALT", "NBIS", "ROKU"]


def test_run_scoring_skips_dead_theme_names(monkeypatch):
    """run_scoring re-adds /jarvis-themes discoveries; a dead one must not be graded on frozen prices.
    A held name is graded even when dropped."""
    import run_scoring as S
    import themes_lib
    from data import portfolio_loader
    from data import price_health
    monkeypatch.setattr(price_health, "dropped", lambda: frozenset({"DEADTHEME", "HALT"}))
    monkeypatch.setattr(U, "get_universe_tickers", lambda: ["MU", "AAPL"])
    monkeypatch.setattr(portfolio_loader, "get_held_tickers", lambda: ["HALT"])
    monkeypatch.setattr(themes_lib, "all_tickers", lambda: ["NBIS", "DEADTHEME"])
    assert S.scoring_tickers() == ["MU", "AAPL", "HALT", "NBIS"]


def test_probe_revived_names_rejoin_the_same_run(monkeypatch):
    """A name the Saturday probe revives must be in the run's ticker list for that run's weekly
    heavy steps, not wait a week behind their FRESH_DAYS windows."""
    import run_data as R
    from data import price_health
    seen = []

    def fake_record(names, today=None):
        seen.append(list(names))
        return {"dropped": [], "revived": ["BLFS"], "failing": {}}

    monkeypatch.setattr(price_health, "record", fake_record)
    assert R.record_price_health(["MU", "AAPL"], ["BLFS", "CPRX"]) == ["MU", "AAPL", "BLFS"]
    assert seen == [["MU", "AAPL", "BLFS", "CPRX"]]
    # a failed streak update leaves the list alone
    monkeypatch.setattr(price_health, "record", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("locked")))
    assert R.record_price_health(["MU"], ["BLFS"]) == ["MU"]


def test_refresh_universe_skips_dead(monkeypatch):
    written = []

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a): pass
        def executemany(self, sql, rows): written.extend(rows)

    import data.sp500 as S
    monkeypatch.setattr(S, "get_sp1500_constituents", lambda: [
        ("CWEN", "Clearway C", "Utilities", ""), ("CWEN-A", "Clearway A", "Utilities", ""),
        ("MU", "Micron", "Information Technology", "")])
    monkeypatch.setattr(U, "get_conn", lambda: _Conn())
    from data import price_health
    monkeypatch.setattr(price_health, "dropped", lambda: frozenset({"CWEN-A"}))
    assert U.refresh_universe() == ["CWEN", "MU"]
    assert [r[0] for r in written] == ["CWEN", "MU"]


# ── standalone runner (no pytest on this machine; same shape as test_mirror_and_news.py) ──
class _MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setattr(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self):
        for obj, name, old in reversed(self._undo):
            setattr(obj, name, old)
        self._undo.clear()


def main() -> int:
    import inspect
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        mp = _MonkeyPatch()
        try:
            fn(mp) if "monkeypatch" in inspect.signature(fn).parameters else fn()
            print(f"  OK    {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}\n{traceback.format_exc()}")
        finally:
            mp.undo()
    print("ALL OK" if not failed else f"{failed} FAILED", f"({len(tests)} tests)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
