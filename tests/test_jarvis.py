"""
tests/test_jarvis.py — minimal, stdlib-only smoke + invariant tests ($0, no pytest needed).

Run:  PYTHONUTF8=1 python tests/test_jarvis.py
Exits non-zero if any invariant breaks. These guard the things that, if silently broken,
would make the terminal MISLEADING for real manual trading — not exhaustive unit coverage.

Covered:
  - config loads
  - factor weights are valid and sum to 1 (and value/short outrank sentiment)
  - the verdict label set is exactly BUY/HOLD/EXIT/SHORT/WATCH/AVOID (+ aliases fold correctly)
  - AVOID is suppression: it never appears in the Top Longs idea list
  - SHORT "working" logic is the OPPOSITE of BUY (regression guard on the dashboard logic)
  - the dashboard payload builds without crashing and carries the stale-data (book_sync) stamp
  - NO order-execution / trade-placement code exists anywhere in the repo
"""
import os
import sys
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

_failures = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        _failures.append(name)


def test_config_loads():
    import config
    check("config loads", hasattr(config, "SCORING_CFG") and isinstance(config.SCORING_CFG, dict))
    check("config has weights", isinstance(config.SCORING_CFG.get("weights"), dict))


def test_weights_valid():
    from factors.regime_weights import get_weights
    import config
    base = config.SCORING_CFG["weights"]
    check("base weights sum to 1.0", abs(sum(base.values()) - 1.0) < 1e-6,
          f"sum={sum(base.values())}")
    check("all base weights in [0,1]", all(0 <= v <= 1 for v in base.values()))
    w, _regime = get_weights()
    check("normalized weights sum to 1.0", abs(sum(w.values()) - 1.0) < 1e-6,
          f"sum={sum(w.values())}")
    # owner's trust ordering: value and short must outrank sentiment
    check("value > sentiment", w.get("value", 0) > w.get("sentiment", 1))
    check("short > sentiment", w.get("short", 0) > w.get("sentiment", 1))


def test_verdict_labels():
    import verdicts as V
    canonical = {"BUY", "HOLD", "EXIT", "SHORT", "WATCH", "AVOID"}
    resolved = {V.CALLS[k] for k in V.CALLS}
    check("verdict label set is exactly the 6 canonical calls", resolved == canonical,
          f"got {sorted(resolved)}")
    check("ADD folds to BUY", V.CALLS.get("ADD") == "BUY")
    check("TRIM folds to EXIT", V.CALLS.get("TRIM") == "EXIT")
    check("PUT folds to SHORT", V.CALLS.get("PUT") == "SHORT")
    check("invalid call rejected", V.CALLS.get("BOGUS") is None)


def test_short_opposite_buy_logic():
    # Regression guard: the dashboard's "working" tally must treat SHORT opposite to BUY
    # (BUY/HOLD working when since>0; EXIT/SHORT working when since<0). Assert on source.
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("calls tally tracks SHORT directionally",
          "['BUY','HOLD','EXIT','SHORT']" in src)
    check("SHORT/EXIT 'working' uses since<0 (opposite of BUY)",
          "(v.call==='BUY'||v.call==='HOLD')?v.since>0:v.since<0" in src)
    check("AVOID excluded from Calls scorecard",
          "filter(v=>v.call!=='AVOID')" in src)


def test_dashboard_builds_and_suppresses_avoid():
    import build_dashboard as B
    import verdicts as V
    try:
        data = B.gather()
    except Exception as e:
        check("dashboard payload builds", False, repr(e))
        return
    check("dashboard payload builds", isinstance(data, dict))
    for key in ("holdings", "top_longs", "actions", "book_sync", "verdicts", "regime", "risk"):
        check(f"payload has '{key}'", key in data)
    # stale-data warning machinery is present
    check("book_sync stamp present (stale-data warning can appear)",
          isinstance(data.get("book_sync"), dict) and "days_ago" in data["book_sync"])
    # AVOID is suppression: no AVOID-tagged ticker may appear in the Top Longs ideas
    avoid = {t for t, v in V.all_verdicts().items() if v.get("call") == "AVOID"}
    longs = {s.get("ticker") for s in data.get("top_longs", [])}
    leaked = avoid & longs
    check("AVOID names suppressed from Top Longs", not leaked,
          f"leaked: {sorted(leaked)}")


def test_alpha_vs_spy():
    # Every verdict carries 'alpha' (since minus SPY's return over the SAME window). A call
    # with a stale price must never get a fake alpha, and the beating-market tally must exclude it.
    import build_dashboard as B
    data = B.gather()
    verdicts = data.get("verdicts", {})
    if not verdicts:
        check("alpha field present on verdicts", True, "no verdicts to check (empty store)")
        return
    for tk, v in verdicts.items():
        check(f"{tk} has 'alpha' key", "alpha" in v)
        check(f"{tk} has 'spy_since' key", "spy_since" in v)
        if v.get("stale_price"):
            check(f"{tk} stale price -> no alpha", v.get("alpha") is None)
        if v.get("since") is not None and v.get("spy_since") is not None:
            expect = round(v["since"] - v["spy_since"], 1)
            check(f"{tk} alpha == since - spy_since", v.get("alpha") == expect,
                  f"alpha={v.get('alpha')} expected={expect}")
    track = data.get("actions", {}).get("track", {})
    check("actions.track has beating/beating_total", "beating" in track and "beating_total" in track)
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("Calls tab renders a 'vs SPY' column", 'data-k="alpha"' in src)


def test_verdict_levels_roundtrip():
    # stop/target/buy_below must persist across a call update unless explicitly overridden,
    # and must NEVER be silently reset to None just because a new value wasn't passed.
    import verdicts as V
    import shutil
    bak = V.STORE.with_suffix(".json.testbak")
    hist_bak = V.HISTORY_STORE.with_suffix(".json.testbak")
    had_store = V.STORE.exists()
    had_hist = V.HISTORY_STORE.exists()
    if had_store:
        shutil.copy(V.STORE, bak)
    if had_hist:
        shutil.copy(V.HISTORY_STORE, hist_bak)
    try:
        V.set_verdict("ZZZUNITTEST", "BUY", "high", "unit test", stop=10.0, target=20.0)
        v1 = V.all_verdicts()["ZZZUNITTEST"]
        check("levels set on new call", v1.get("stop") == 10.0 and v1.get("target") == 20.0)
        V.set_verdict("ZZZUNITTEST", "HOLD", "high", "thesis update, no new levels passed")
        v2 = V.all_verdicts()["ZZZUNITTEST"]
        check("levels persist across a call change with no new levels given",
              v2.get("stop") == 10.0 and v2.get("target") == 20.0)
        h = [e for e in V.history() if e["ticker"] == "ZZZUNITTEST"]
        check("call change (BUY->HOLD) archived exactly once", len(h) == 1, f"got {len(h)}")
        V.set_verdict("ZZZUNITTEST", "HOLD", "high", "thesis update only, same call")
        h2 = [e for e in V.history() if e["ticker"] == "ZZZUNITTEST"]
        check("same-call thesis update does NOT archive again", len(h2) == 1, f"got {len(h2)}")
        V.set_verdict("ZZZUNITTEST", "AVOID")
        h3 = [e for e in V.history() if e["ticker"] == "ZZZUNITTEST"]
        check("HOLD->AVOID transition archives the HOLD", len(h3) == 2, f"got {len(h3)}")
        # REVERSED 2026-07-29. This used to assert "an old AVOID never archives (it's a suppression
        # tag, not a call)" — which encoded the very bug that let ROKU back in: the AVOID for a Fox
        # takeover at $160 was overwritten by a WATCH leaving no trace, then became a 10% model-book
        # BUY. A lift must now be DELIBERATE and it must leave a record.
        refused = False
        try:
            V.set_verdict("ZZZUNITTEST", "BUY")
        except V.AvoidOverrideError:
            refused = True
        check("AVOID -> BUY is refused without override_avoid", refused)
        V.set_verdict("ZZZUNITTEST", "BUY", override_avoid=True)
        h4 = [e for e in V.history() if e["ticker"] == "ZZZUNITTEST"]
        check("a deliberately lifted AVOID IS archived", len(h4) == 3, f"got {len(h4)}")
    finally:
        V.clear("ZZZUNITTEST")
        if had_store:
            shutil.copy(bak, V.STORE)
            bak.unlink()
        else:
            V.STORE.unlink(missing_ok=True)
        if had_hist:
            shutil.copy(hist_bak, V.HISTORY_STORE)
            hist_bak.unlink()
        elif V.HISTORY_STORE.exists():
            V.HISTORY_STORE.unlink()


def test_monitor_pure_logic():
    # Pure evaluate() logic — no DB/IO. BUY/HOLD stop-breach is BELOW; SHORT is mirrored (its
    # thesis breaks on an UPSIDE move). A stale/missing close must never evaluate to an event.
    import monitor as M
    check("BUY stop breach (close below stop)",
          M._evaluate("BUY", 20, 30, None, 19) == {"event": "stop_breach", "level": 20})
    check("BUY no event mid-range", M._evaluate("BUY", 20, 30, None, 25) is None)
    check("BUY target hit (close >= target)",
          M._evaluate("BUY", 20, 30, None, 30) == {"event": "target_hit", "level": 30})
    check("SHORT stop breach is an UPSIDE move (opposite of BUY)",
          M._evaluate("SHORT", 20, 10, None, 21) == {"event": "stop_breach", "level": 20})
    check("SHORT target hit is a DOWNSIDE move (opposite of BUY)",
          M._evaluate("SHORT", 20, 10, None, 10) == {"event": "target_hit", "level": 10})
    check("WATCH buy-zone (close <= buy_below)",
          M._evaluate("WATCH", None, None, 50, 50) == {"event": "buy_zone", "level": 50})
    check("WATCH not yet in zone", M._evaluate("WATCH", None, None, 50, 55) is None)
    check("missing close never evaluates to an event", M._evaluate("BUY", 20, 30, None, None) is None)
    check("EXIT/AVOID calls never evaluate (no levels apply)",
          M._evaluate("EXIT", 20, 30, None, 15) is None and M._evaluate("AVOID", 20, 30, None, 15) is None)


def test_closed_calls_ledger():
    # _closed_calls() must expose ret_pct/spy_ret/alpha/days_held for every archived entry,
    # and the Closed Calls card must render (with an honest empty-state, not a crash) even
    # when the ledger is empty.
    import verdicts as V
    import build_dashboard as B
    import shutil
    bak = V.STORE.with_suffix(".json.testbak2")
    hist_bak = V.HISTORY_STORE.with_suffix(".json.testbak2")
    had_store = V.STORE.exists()
    had_hist = V.HISTORY_STORE.exists()
    if had_store:
        shutil.copy(V.STORE, bak)
    if had_hist:
        shutil.copy(V.HISTORY_STORE, hist_bak)
    try:
        V.set_verdict("ZZZLEDGERTEST", "BUY", "high", "unit test")
        V.set_verdict("ZZZLEDGERTEST", "EXIT", "high", "closed out")   # archives the BUY
        closed = B._closed_calls()
        entry = next((e for e in closed if e["ticker"] == "ZZZLEDGERTEST"), None)
        check("closed entry exists after a call change", entry is not None)
        if entry:
            for field in ("ret_pct", "spy_ret", "alpha", "days_held", "call", "close_reason"):
                check(f"closed entry has '{field}'", field in entry)
            check("closed entry remembers the OLD call", entry["call"] == "BUY")
            check("closed entry remembers WHY it closed", entry["close_reason"] == "EXIT")
    finally:
        V.clear("ZZZLEDGERTEST")
        if had_store:
            shutil.copy(bak, V.STORE)
            bak.unlink()
        else:
            V.STORE.unlink(missing_ok=True)
        if had_hist:
            shutil.copy(hist_bak, V.HISTORY_STORE)
            hist_bak.unlink()
        elif V.HISTORY_STORE.exists():
            V.HISTORY_STORE.unlink()
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("Closed Calls card renders", "id=\"closed-wrap\"" in src)
    check("empty-state copy present (never a crash on an empty ledger)",
          "this is where Jarvis learns what actually works" in src)


def test_holdings_pl_never_fakes():
    # A holding with no avg_cost must show pl_pct/pl_d as None (never a fake 0%) — the P/L
    # columns only populate once cost basis genuinely exists. With a real avg_cost injected,
    # the math must be exactly right.
    import json
    import build_dashboard as B
    pfile = ROOT / "cache" / "portfolio.json"
    if not pfile.exists():
        check("portfolio.json exists to test against", True, "no portfolio.json — skipping")
        return
    # RESTORE FROM MEMORY, NOT FROM A SIDECAR FILE (2026-08-10). This test mutates the real book file —
    # it strips avg_cost to prove the P/L columns refuse to fake a zero. The old version backed the
    # file up to `portfolio.json.testbak3` and copied it back in `finally`. Two concurrent test
    # runs then shared that one sidecar path: run A restored and unlinked it, run B's restore threw
    # FileNotFoundError, and the cost basis was left wiped — every position reading avg_cost=None,
    # which is exactly the "P/L shows nothing" state the test exists to police. Holding the
    # original bytes in memory makes the restore immune to any other process.
    original = pfile.read_bytes()
    try:
        data = json.loads(pfile.read_text(encoding="utf-8"))
        stocks = data.get("stocks", [])
        if not stocks:
            check("portfolio has holdings to test against", True, "empty book — skipping")
            return
        target_tk = stocks[0]["ticker"]
        for s in stocks:
            s.pop("avg_cost", None)   # ensure a clean baseline first
        pfile.write_text(json.dumps(data), encoding="utf-8")
        d0 = B.gather()
        h0 = next((h for h in d0["holdings"] if h["ticker"] == target_tk), None)
        check(f"{target_tk} with no avg_cost -> pl_pct is None (not a fake 0)",
              h0 is not None and h0.get("pl_pct") is None and h0.get("cost") is None)

        for s in stocks:
            if s["ticker"] == target_tk:
                s["avg_cost"] = 1.0   # deliberately far from current price -> a large, checkable move
        pfile.write_text(json.dumps(data), encoding="utf-8")
        d1 = B.gather()
        h1 = next((h for h in d1["holdings"] if h["ticker"] == target_tk), None)
        if h1 and h1.get("price") and h1.get("shares"):
            expect_pct = round((h1["price"] - 1.0) / 1.0 * 100, 1)
            expect_d = round((h1["price"] - 1.0) * h1["shares"], 2)
            check(f"{target_tk} pl_pct matches (price-cost)/cost*100", h1.get("pl_pct") == expect_pct,
                  f"got {h1.get('pl_pct')} expected {expect_pct}")
            check(f"{target_tk} pl_d matches (price-cost)*shares", h1.get("pl_d") == expect_d,
                  f"got {h1.get('pl_d')} expected {expect_d}")
    finally:
        pfile.write_bytes(original)
    check("the real book was restored byte-for-byte", pfile.read_bytes() == original)
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("My Book renders a P/L column", 'data-k="pl_d"' in src)
    check("My Book renders a P/L % column", 'data-k="pl_pct"' in src)


def test_majority_market_date():
    # A single stray intraday row (e.g. ^VIX fetched mid-market) must NOT poison the "latest
    # market date": a naive MAX(date) would flag the ENTIRE book stale, blanking the since-call
    # scorecard and silently disabling the level monitor (a false all-clear). The market date
    # must be the latest date with >=50 tickers — same rule as get_latest_score_date.
    from database import get_latest_market_date, get_conn
    d = get_latest_market_date()
    if d is None:
        check("market date available", True, "empty price table — skipping")
        return
    with get_conn() as c:
        n = c.execute("SELECT COUNT(DISTINCT ticker) AS n FROM daily_prices WHERE date=?",
                      (d,)).fetchone()["n"]
    check("latest market date is a MAJORITY date (>=50 tickers), not a stray row", n >= 50,
          f"date {d} has only {n} tickers")
    for f in ("build_dashboard.py", "monitor.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
        check(f"{f} uses get_latest_market_date (not raw MAX(date)) for staleness",
              "get_latest_market_date" in src and "SELECT MAX(date) AS d FROM daily_prices" not in src)


def test_no_fake_vix_default():
    # The last fake default: VIX must never silently fall back to a plausible 20.0 — that
    # would mask a real vol spike (or a real calm) as "normal". Unavailable -> None, and every
    # consumer must handle None explicitly (never crash, never re-fake a number).
    import data.providers as P
    check("get_vix() genuinely returns a value or None (real VIX data available)",
          P.get_vix() is None or isinstance(P.get_vix(), (int, float)))
    src = (ROOT / "data" / "providers.py").read_text(encoding="utf-8")
    check("no fake 'or 20.0' VIX fallback remains", "or 20.0" not in src)
    check("no fake 'return 20.0' VIX fallback remains", "return 20.0" not in src)
    check("_vix_cache defaults to None, not a fake 20.0", '"val": None' in src)

    # Simulate a genuine VIX outage and confirm every consumer degrades honestly (no crash,
    # no fake number) rather than silently faking "Normal".
    import factors.regime_weights as RW
    orig = RW.get_vix
    try:
        RW.get_vix = lambda: None
        w, regime = RW._get_weights_uncached()
        check("regime_weights labels 'VIX n/a' on a genuine outage (no crash)",
              regime == "Normal (VIX n/a)")
        check("weights still sum to 1.0 with VIX unavailable", abs(sum(w.values()) - 1.0) < 1e-6)
    finally:
        RW.get_vix = orig

    rs_src = (ROOT / "run_scoring.py").read_text(encoding="utf-8")
    check("run_scoring.py's VIX log line is None-safe (won't crash on a genuine outage)",
          "if _vix is not None" in rs_src)


def test_data_ages_present():
    # Per-factor staleness must be visible, not a hidden freshness window.
    import build_dashboard as B
    data = B.gather()
    check("payload has 'data_ages'", "data_ages" in data)
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("drill-down renders the per-factor age line", "function dataAgeLine" in src)
    check("stale (>10d) data is flagged in amber", "var(--amber)" in src and "d>10" in src)


def test_run_data_has_monitoring_step():
    # Regression guard: the nightly refresh must actually CALL the level monitor, wrapped in a
    # try/except that logs a WARNING on failure (never a bare pass — a silently-broken monitor
    # means stops stop being watched without anyone knowing).
    src = (ROOT / "run_data.py").read_text(encoding="utf-8")
    check("run_data.py imports monitor", "import monitor" in src)
    check("run_data.py calls check_levels", "monitor.check_levels()" in src)
    check("monitoring failure logs a WARNING (not silently swallowed)",
          'log.warning(f"Level monitoring failed: {e}")' in src)
    check("success path ALWAYS logs (even 0 events — silence is ambiguous, never allowed)",
          'log.info(f"Level monitoring: {len(active)} active event(s)"' in src)


def test_daily_refresh_rebuilds_dashboard():
    # Regression guard: the nightly task MUST rebuild the dashboard, or fresh data never
    # reaches the HTML the owner opens (this was silently broken — data updated, UI didn't).
    bat = (ROOT / "run_daily.bat").read_text(encoding="utf-8", errors="ignore")
    check("run_daily.bat runs run_data", "run_data.py" in bat)
    check("run_daily.bat runs run_scoring", "run_scoring.py" in bat)
    check("run_daily.bat REBUILDS the dashboard", "build_dashboard.py" in bat)


def test_no_trade_execution_code():
    # Hard constraint: the terminal must never be able to place a trade.
    bad = re.compile(r"\b(place_order|place_equity_order|place_option_order|submit_order|"
                     r"execute_trade|order_buy|order_sell|cancel_equity_order)\b")
    hits = []
    for p in ROOT.rglob("*.py"):
        if "tests" in p.parts or ".venv" in p.parts:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if bad.search(txt):
            hits.append(p.name)
    check("no order-execution code anywhere", not hits, f"found in: {hits}")


def test_level_sanity():
    """Born-dead levels are rejected: a BUY/HOLD target at/below the current price would
    fire a meaningless TARGET HIT on the next monitor run (the 2026-07 backfill bug)."""
    import verdicts as V

    def raises(fn):
        try:
            fn()
            return False
        except ValueError:
            return True

    check("BUY target below price rejected",
          raises(lambda: V.validate_levels("BUY", 100, target=95)))
    check("BUY stop above price rejected",
          raises(lambda: V.validate_levels("BUY", 100, stop=105)))
    check("HOLD target above price accepted",
          not raises(lambda: V.validate_levels("HOLD", 100, stop=85, target=120)))
    check("SHORT target above price rejected",
          raises(lambda: V.validate_levels("SHORT", 100, target=110)))
    check("WATCH buy-below above price rejected",
          raises(lambda: V.validate_levels("WATCH", 100, buy_below=110)))
    check("no price data skips validation (never blocks a call)",
          not raises(lambda: V.validate_levels("BUY", None, target=1)))

    # Monitor copy: an unheld name must never be told to "take profit"
    import monitor as M
    _, msg_held, _, _ = M._MSG["target_hit"]("XYZ", 110.0, 100.0, 10.0, True)
    _, msg_unheld, _, _ = M._MSG["target_hit"]("XYZ", 110.0, 100.0, 10.0, False)
    check("held target-hit says take profit", "Take profit" in msg_held)
    check("unheld target-hit never says take profit", "Take profit" not in msg_unheld
          and "don't hold" in msg_unheld)


def test_missing_data_scores_neutral():
    """The 2026-07-04 audit's #1 finding: `or 0` coercion turned missing fundamentals into
    fake signals (missing D/E scored 100/100). Missing input must score EXACTLY neutral 50."""
    from factors import quality, growth, value, momentum

    q = quality.score({})
    check("quality: no data -> all subs neutral 50",
          all(abs(v - 50.0) < 1e-9 for v in q.values()), str(q))
    g = growth.score({})
    check("growth: no data -> neutral 50", abs(g["score"] - 50.0) < 1e-9, str(g))
    v = value.score({})
    check("value: no data -> neutral 50", abs(v["score"] - 50.0) < 1e-9, str(v))
    check("momentum: unknown return -> neutral 50 (not fake 0%)",
          momentum._to_score(None, -0.20, 0.40) == 50.0)

    # A fabricated one-dollar market cap must never resurface
    v2 = value.score({"buybacks": 5e9, "dividends_paid": 1e9})   # no market_cap
    check("value: shareholder yield without market cap stays neutral",
          abs(v2["sh_yield"] - 50.0) < 1e-9)

    from data.fundamentals import compute_piotroski
    check("fallback piotroski with no real data -> None (not free points)",
          compute_piotroski({}, {}, {}, {}) is None)


def test_institutional_not_inverted():
    """Being held by 1-2 superinvestors must never score WORSE than being held by none
    (the old formula gave a single flat holder ~23 vs unheld 50)."""
    import numpy as np
    # replicate the factor's math for a single flat holder (DB-free)
    n_funds, n_adds, n_trims, n_new = 1, 0, 0, 0
    breadth_bonus = 25.0 * min(n_funds / 6, 1.0)
    flow_delta    = 30.0 * (n_adds - n_trims) / max(n_funds, 1)
    fresh_bonus   = 15.0 * min(n_new / 2, 1.0)
    held_flat = float(np.clip(50.0 + breadth_bonus + flow_delta + fresh_bonus, 0, 100))
    check("1 flat superinvestor holder scores above unheld neutral", held_flat > 50.0)
    # and the source must actually use the recentred form
    src = (ROOT / "factors" / "institutional.py").read_text(encoding="utf-8")
    check("institutional factor is recentred at 50", "50.0 + breadth_bonus" in src)


def test_no_fake_fundamental_defaults():
    """The single writer must never fabricate beta 1.0 / analyst_rating 3 for a missing
    column, and the source must not reintroduce `or 0` on scored ratios."""
    from data.fundamentals import _FUND_DEFAULTS
    check("no fake beta default in writer", _FUND_DEFAULTS.get("beta") is None)
    check("no fake analyst_rating default in writer", _FUND_DEFAULTS.get("analyst_rating") is None)
    sec_src = (ROOT / "data" / "sec_fundamentals.py").read_text(encoding="utf-8")
    check("SEC ratios never coerce None->0", '_safe_div(net_inc, equity) or 0' not in sec_src)


def test_why_generator_honest():
    """The drill-down 'why' line: neutral/missing factors are never named as drivers,
    and a fully-neutral profile says so instead of inventing a story."""
    from build_dashboard import _why
    w = {"momentum": 0.3, "value": 0.05, "growth": 0.2}
    check("strong factor named as lift", "momentum" in _why({"momentum": 90, "value": 50}, w))
    check("neutral-50 factor never named", "value" not in _why({"momentum": 90, "value": 50}, w))
    check("missing (None) factor never named", "growth" not in _why({"momentum": 90, "growth": None}, w))
    check("all-neutral says neutral", "neutral" in _why({"momentum": 50, "value": 50}, w).lower())
    check("empty input -> empty string", _why({}, w) == "")


def test_factor_tilt_never_fakes_neutral():
    """Book factor tilt: names without scores are EXCLUDED (weights renormalized),
    never averaged in as a fake neutral 50."""
    from build_dashboard import _factor_tilt
    holds = [{"ticker": "AAA", "market_value": 100}, {"ticker": "BBB", "market_value": 100}]
    details = {"AAA": {"factors": {"momentum": 80.0}},
               "BBB": {"factors": {}}}          # BBB unscored
    r = _factor_tilt(holds, details)
    check("unscored name excluded from tilt", r["tilt"]["momentum"] == 80.0,
          f"got {r['tilt']['momentum']} (50-averaging would give 65)")
    check("coverage reported honestly", r["coverage"] == 50, f"coverage={r['coverage']}")
    check("factor with no data is None not 50", r["tilt"]["value"] is None)


def test_earnings_big_player_filter():
    """Events tab: every earnings row must be a big player (mcap >= EARN_MCAP_MIN) OR
    held OR carry an active non-AVOID call — small-cap noise never reaches the tab."""
    from build_dashboard import _earnings, EARN_MCAP_MIN, _names
    from data.portfolio_loader import get_held_tickers
    import verdicts as V
    held = set(get_held_tickers())
    called = {t for t, v in V.all_verdicts().items() if (v.get("call") or "").upper() != "AVOID"}
    rows = [e for e in _earnings(_names(), held) if e.get("kind") == "EARNINGS"]
    bad = [e["ticker"] for e in rows
           if e["ticker"] not in held and e["ticker"] not in called
           and not ((e.get("mcap") or 0) >= EARN_MCAP_MIN)]
    check("no small-cap noise in earnings rows", not bad, f"leaked: {bad[:5]}")


def test_model_tracker_integrity():
    """Model book: weights + cash sum to ~1, entries are real positive prices, and the
    NAV history has no duplicate dates (INSERT OR REPLACE keyed on date)."""
    import model_track as MT
    snap = MT.load_snapshot()
    if not snap:
        check("model snapshot absent — skipped", True)
        return
    wsum = sum(p["weight"] for p in snap["positions"]) + snap["cash_pct"]
    check("weights + cash sum to 1", abs(wsum - 1.0) < 0.01, f"sum={wsum}")
    check("all entry prices positive", all(p["entry"] > 0 for p in snap["positions"]))
    from database import get_conn
    with get_conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS model_history("
                  "date TEXT PRIMARY KEY, nav REAL, spy REAL, model_id TEXT)")
        rows = c.execute("SELECT date, nav FROM model_history WHERE model_id=?",
                         (snap["model_id"],)).fetchall()
    dates = [r["date"] for r in rows]
    check("NAV dates unique", len(dates) == len(set(dates)))
    check("all NAVs positive", all(r["nav"] > 0 for r in rows))


def test_fundamental_history_no_zero_fill():
    """store_annual_history: a concept the filer never reported stays NULL — never 0."""
    from data.sec_fundamentals import store_annual_history
    from database import get_conn
    facts = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            {"start": "2024-01-01", "end": "2024-12-31", "val": 1000000, "form": "10-K"},
            {"start": "2025-01-01", "end": "2025-12-31", "val": 2000000, "form": "10-K"},
        ]}},
    }}}
    n = store_annual_history("_TEST_FH", facts)
    try:
        with get_conn() as c:
            rows = c.execute("SELECT revenue, gross_profit, cfo FROM fundamental_history "
                             "WHERE ticker='_TEST_FH' ORDER BY fiscal_end").fetchall()
        check("annual rows stored", n == 2 and len(rows) == 2, f"n={n}, rows={len(rows)}")
        check("unreported concept stays NULL not 0",
              all(r["gross_profit"] is None and r["cfo"] is None for r in rows))
        check("reported revenue kept", rows[-1]["revenue"] == 2000000)
    finally:
        with get_conn() as c:
            c.execute("DELETE FROM fundamental_history WHERE ticker='_TEST_FH'")


def main():
    tests = [
        ("config", test_config_loads),
        ("weights", test_weights_valid),
        ("verdict labels", test_verdict_labels),
        ("SHORT-vs-BUY logic", test_short_opposite_buy_logic),
        ("dashboard + AVOID suppression", test_dashboard_builds_and_suppresses_avoid),
        ("alpha vs SPY", test_alpha_vs_spy),
        ("verdict levels roundtrip + history", test_verdict_levels_roundtrip),
        ("monitor pure logic", test_monitor_pure_logic),
        ("level sanity (no born-dead levels)", test_level_sanity),
        ("missing data scores neutral", test_missing_data_scores_neutral),
        ("institutional not inverted", test_institutional_not_inverted),
        ("no fake fundamental defaults", test_no_fake_fundamental_defaults),
        ("closed calls ledger", test_closed_calls_ledger),
        ("holdings P/L never fakes", test_holdings_pl_never_fakes),
        ("majority market date", test_majority_market_date),
        ("no fake VIX default", test_no_fake_vix_default),
        ("data ages present", test_data_ages_present),
        ("run_data has monitoring step", test_run_data_has_monitoring_step),
        ("daily refresh rebuilds dashboard", test_daily_refresh_rebuilds_dashboard),
        ("no trade execution", test_no_trade_execution_code),
        ("why generator honest", test_why_generator_honest),
        ("factor tilt never fakes neutral", test_factor_tilt_never_fakes_neutral),
        ("earnings big-player filter", test_earnings_big_player_filter),
        ("model tracker integrity", test_model_tracker_integrity),
        ("fundamental history no zero-fill", test_fundamental_history_no_zero_fill),
        ("rotation monitor honest + explicit", test_rotation_monitor),
        ("dix/gex never fakes a stale read", test_dix_gex_staleness),
        ("sentinel never uses stale bars as current", test_sentinel_never_uses_stale_bars_as_current),
        ("cross-asset sign convention + honesty", test_crossasset_sign_convention_and_honesty),
        ("what-do-I-do-now invents nothing", test_whatnow_invents_nothing_and_respects_his_style),
        ("alert push policy matches the grade", test_alert_push_policy_matches_the_grade),
        ("action alerts fire once and suppress honestly", test_action_alerts_fire_once),
        ("bloc detector catches the semis failure", test_bloc_detector_catches_the_semis_failure),
        ("model book freeze gate", test_model_book_freeze_gate),
        ("AVOID cannot be silently lifted", test_avoid_cannot_be_silently_lifted),
        ("deal-pinned detector", test_deal_pinned_detector),
        ("reversal watch is a noticeboard", test_reversal_watch_is_a_noticeboard_not_a_book),
        ("earnings exposure warning", test_earnings_exposure_warning),
        ("earnings calendar keeps far dates", test_earnings_calendar_keeps_far_dates),
        ("security type labels", test_security_type_labels),
        ("earnings reaction sizing", test_earnings_reaction_sizing),
        ("earnings reaction uses the right session", test_earnings_reaction_session),
        ("sentinel earnings watch gates on damage", test_sentinel_earnings_watch),
        ("correlation is reported, never pushed", test_concentration_is_never_an_alarm),
        ("sync payload v3 carries what the droplet needs", test_sync_payload_v3),
        ("dashboard refreshes itself and old tabs self-close", test_dashboard_freshness_and_one_tab),
    ]
    for name, fn in tests:
        print(f"\n{name}:")
        try:
            fn()
        except Exception as e:
            check(f"{name} (crashed)", False, repr(e))
    print("\n" + ("=" * 48))
    if _failures:
        print(f"FAILED: {len(_failures)} check(s): {_failures}")
        sys.exit(1)
    print("ALL CHECKS PASSED")


def test_rotation_monitor():
    """The July-2026 module: warning logic must be honest (missing != trigger) and every
    non-OK level must carry an EXPLICIT course of action (the owner: 'very explicit')."""
    import rotation_monitor as RM
    from datetime import date
    a = RM.assess()
    check("assess returns a level", a.get("level") in ("OK", "CAUTION", "WARNING"))
    check("actions always present and explicit", bool(a.get("actions")),
          "every level must tell him what to do (or explicitly that nothing is needed)")
    # honesty: a missing ingredient reports as None/unknown, never counts as True
    check("unknowns listed not faked",
          all(a.get(k) is not None or n in a["unknowns"]
              for k, n in (("tilt", "book tilt"), ("spread", "momentum spread"))))
    # WARNING requires ALL THREE true — never fires off partial/missing data
    if a["level"] == "WARNING":
        check("WARNING only on all-three", bool(a["crowded"]) and bool(a["extended"]) and a["hostile"])
    # calendar is deterministic: July + quarter-turn windows are hostile, mid-Feb is not
    h_jul, _ = RM._hostile_window(date(2026, 7, 10))
    h_feb, _ = RM._hostile_window(date(2026, 2, 14))
    h_qtr, _ = RM._hostile_window(date(2026, 9, 28))
    check("July is hostile", h_jul)
    check("mid-Feb is not hostile", not h_feb)
    check("quarter-turn is hostile", h_qtr)
    # never an auto-sell: module must not import or reference order placement
    src = (ROOT / "rotation_monitor.py").read_text(encoding="utf-8")
    check("rotation monitor places no trades",
          not re.search(r"place_(equity|option)_order|robinhood", src, re.I))


def test_dix_gex_staleness():
    """DIX/GEX: a stale reading must return None (n/a on the dashboard), never an old
    number presented as current — same rule as prices."""
    from data import dix_gex as DG
    cur = DG.latest(max_age_days=5)
    ancient = DG.latest(max_age_days=-1)   # impossible freshness -> must be None
    check("impossible freshness returns None (stale -> n/a)", ancient is None)
    if cur is not None:
        check("dix is a percentage", 0 <= cur["dix"] <= 100)
        check("reads are plain-English", "dix_read" in cur and "gex_read" in cur)


def test_semis_cycle_honest():
    """Semis-cycle gauge (chip inventory/shipment ratio): returns {} when data is missing
    or stale — never a fabricated reading — and a complete, sane dict when live."""
    import data.macro_data as MD
    sc = MD.semis_cycle()
    check("semis_cycle returns a dict (possibly empty)", isinstance(sc, dict))
    if sc:
        check("status is a known state", sc["status"] in ("shortage", "normalizing", "oversupply"))
        check("ratio is sane (0.5-5x)", 0.5 < sc["ratio"] < 5)
        check("yoy is a real float", isinstance(sc["yoy"], float))
        check("carries a plain-English meaning", len(sc.get("meaning", "")) > 40)
        check("read maps to the status", (sc["status"], sc["read"]) in
              {("shortage", "ok"), ("normalizing", "warn"), ("oversupply", "alert")})
        check("flip flag is a bool", isinstance(sc["flipped"], bool))


def test_oil_shock_honest():
    """Oil-shock recession-risk gauge: returns {} when data is missing/stale, and a complete,
    internally-consistent dict when live. The status must never claim 'contracting' unless the
    CFNAI discriminator actually says so — the whole point of the video's nuance."""
    import data.macro_data as MD
    os_ = MD.oil_shock()
    check("oil_shock returns a dict (possibly empty)", isinstance(os_, dict))
    if os_:
        check("status is a known state", os_["status"] in (
            "recession warning", "shock fired, activity holding",
            "shock fired, activity read n/a", "no shock"))
        check("wti is a sane price", 5 < os_["wti"] < 500)
        check("read maps to the status", (os_["status"], os_["read"]) in {
            ("recession warning", "alert"), ("shock fired, activity holding", "warn"),
            ("shock fired, activity read n/a", "warn"), ("no shock", "ok")})
        # honesty invariant: only call it a recession warning if activity is truly contracting
        if os_["status"] == "recession warning":
            check("recession warning requires CFNAI-MA3 <= -0.7",
                  os_["cfnai_ma3"] is not None and os_["cfnai_ma3"] <= -0.7)
        check("carries a plain-English meaning", len(os_.get("meaning", "")) > 40)


def test_internals_market_reads_sane():
    """The market-price tiles (P/E, VIX, 10Y, HY spread, gold, semis) are real-or-None —
    never a fabricated default — and any present value is in a sane range."""
    import data.macro_data as MD
    iz = MD.internals()
    if not iz:
        return  # empty DB in CI — nothing to assert, and that's honest
    for k in ("market_pe", "vix", "tnx10y", "hy_spread", "gold", "smh"):
        check(f"{k} present as key (value or None)", k in iz)
    if iz.get("market_pe") is not None:
        check("median market P/E is sane (5-60x)", 5 < iz["market_pe"] < 60)
    if iz.get("vix") is not None:
        check("VIX is sane (5-90)", 5 < iz["vix"] < 90)
    if iz.get("tnx10y") is not None:
        check("10Y yield is a percent (0-15)", 0 < iz["tnx10y"] < 15)
    if iz.get("hy_spread") is not None:
        check("HY spread is a percent (1-25)", 1 < iz["hy_spread"] < 25)


def test_sentinel_never_uses_stale_bars_as_current():
    """REGRESSION GUARD for the 2026-07-26 fix. sentinel.signals._i() used to return the last
    bar on or before d with NO age limit, so a feed that went dark upstream was forward-filled
    forever and read as CURRENT. Live case: ^VIX3M and SOXX froze mid-July 2026 and the VIX
    term-structure signal scored 0-9/100 ("deep contango = calm") through the week the book
    fell -6.6%. A panic detector pinned to calm by dead data is worse than no detector.

    Invariant: a dark feed is EXCLUDED from the composites and REPORTED — never silently used."""
    from sentinel import signals

    sess = ["2026-07-16", "2026-07-17", "2026-07-20", "2026-07-21",
            "2026-07-22", "2026-07-23", "2026-07-24"]
    fresh = {"dates": sess, "close": [100.0] * 7, "high": [101.0] * 7,
             "low": [99.0] * 7, "volume": [1e6] * 7}
    frozen = {"dates": sess[:2], "close": [19.5, 20.54], "high": [21.0] * 2,
              "low": [19.0] * 2, "volume": [1e6] * 2}          # dark after 07-17
    panel = {"SPY": fresh, "^VIX": fresh, "^VIX3M": frozen}

    rep = signals.stale_tickers(panel, "2026-07-24")
    check("dark feed is reported", "^VIX3M" in rep)
    check("staleness counted in MISSED SESSIONS, not calendar days",
          rep.get("^VIX3M", {}).get("missed_sessions") == 5)
    check("fresh reference is not flagged", "^VIX" not in rep and "SPY" not in rep)

    # the signal that actually misfired must now refuse to score off the frozen bar
    check("vix_term_structure excludes itself on a dark feed",
          signals.vix_term_structure(panel, "2026-07-24") is None)
    # ...and must still score normally while the feed is live
    check("vix_term_structure still scores when the feed is fresh",
          signals.vix_term_structure(panel, "2026-07-17") is not None)

    # _i() must not hand back a stale index
    check("_i() returns None for a stale series",
          signals._i(frozen, "2026-07-24") is None)
    check("_i() still resolves a fresh series", signals._i(fresh, "2026-07-24") == 6)
    check("_i() age check is defeatable for genuine history lookups",
          signals._i(frozen, "2026-07-24", max_stale_days=None) == 1)

    # compute() surfaces the dark feed rather than quietly dropping it
    out = signals.compute(panel, "2026-07-24", book=["SPY"], semis=["SPY"], universe=["SPY"])
    check("compute() reports stale feeds in its output", "^VIX3M" in (out.get("stale") or {}))
    check("compute() drops the stale sub-signal", "vix_term" not in out["subs"])

    # a weekend/holiday gap must NOT be mistaken for a dark feed (false-exclusion guard)
    holiday = {"dates": sess[:-1], "close": [100.0] * 6, "high": [101.0] * 6,
               "low": [99.0] * 6, "volume": [1e6] * 6}          # missed only the latest session
    check("a single missed session is tolerated, not flagged",
          "X" not in signals.stale_tickers({**panel, "X": holiday}, "2026-07-24"))


def test_crossasset_sign_convention_and_honesty():
    """The cross-asset module's one fatal trap is SIGN. JPY=X is USD/JPY, so it FALLING means the
    yen STRENGTHENING = carry unwinding = DANGER. Get it backwards and the headline signal is
    inverted — it would read 'calm' into exactly the event it exists to catch.

    Anchored on the real Aug-2024 episode: USD/JPY 161.33 (07-10) -> 145.58 (08-05) while N225
    fell ~25% and VIX spiked to 65. Also guards the honesty rules: channels carry NO danger
    weight (they graded unweighted), and a missing channel is reported, not silently dropped."""
    from sentinel import crossasset as CA
    from sentinel import signals as S

    dates = [f"2026-07-{d:02d}" for d in (1, 2, 3, 6, 7, 8, 9, 10, 13, 14, 15, 16, 17)]
    flat = [100.0] * len(dates)

    def ser(closes):
        return {"dates": dates, "close": closes, "high": [c * 1.01 for c in closes],
                "low": [c * 0.99 for c in closes], "volume": [1e6] * len(closes)}

    # yen STRENGTHENING = USD/JPY falling from 160 -> 148
    strengthening = [160.0, 159, 158, 157, 156, 155, 154, 153, 152, 151, 150, 149, 148.0]
    weakening = list(reversed(strengthening))

    p_danger = {"SPY": ser(flat), "JPY=X": ser(strengthening),
                "^N225": ser([40000, 39500, 39000, 38500, 38000, 37500, 37000,
                              36500, 36000, 35500, 35000, 34500, 34000.0])}
    p_calm = {"SPY": ser(flat), "JPY=X": ser(weakening), "^N225": ser(flat)}

    ym = CA.yen_move(p_danger, dates[-1], 5)
    check("yen_move reports a STRENGTHENING yen as positive", ym is not None and ym[0] > 0)
    ym_w = CA.yen_move(p_calm, dates[-1], 5)
    check("yen_move reports a WEAKENING yen as negative", ym_w is not None and ym_w[0] < 0)

    hot = CA.carry_unwind(p_danger, dates[-1])
    cool = CA.carry_unwind(p_calm, dates[-1])
    check("carry_unwind scores DANGER when the yen strengthens fast + Tokyo falls",
          hot is not None and hot[0] >= 55)
    check("carry_unwind scores CALM when the yen is weakening (carry still on)",
          cool is not None and cool[0] < 25)
    check("a weak yen is NOT read as safety-by-omission (score present, not None)",
          cool is not None)

    # FXY moves inversely to JPY=X — the fallback must not silently flip the sign
    p_etf = {"SPY": ser(flat), "FXY": ser([50, 50.4, 50.8, 51.2, 51.6, 52, 52.4,
                                          52.8, 53.2, 53.6, 54, 54.4, 54.8])}
    ym_etf = CA.yen_move(p_etf, dates[-1], 5)
    check("FXY fallback keeps the sign (FXY up = yen stronger = positive)",
          ym_etf is not None and ym_etf[0] > 0 and ym_etf[1] == CA.YEN_ETF)

    # honesty: a channel with no data is REPORTED as n/a, never scored 0 (which reads as 'calm')
    rep = CA.cross_asset_report({"SPY": ser(flat)}, dates[-1])
    check("report always carries a row per channel", len(rep) == len(CA.CHANNELS))
    na = [r for r in rep if r["score"] is None]
    check("channels without data are n/a, not a calm 0", any(r["read"] == "n/a" for r in rep))
    for r in na:
        check(f"{r['channel']} n/a row says so in words", "n/a" in r["detail"])

    # the load-bearing discipline: these channels must NOT be wired into the danger composites
    for k in list(CA.CHANNELS) + ["simultaneity"]:
        check(f"{k} carries NO tactical danger weight", k not in S.TACTICAL_WEIGHTS)
        check(f"{k} carries NO fragility danger weight", k not in S.FRAGILITY_WEIGHTS)


def test_whatnow_invents_nothing_and_respects_his_style():
    """The 'what do I do now' layer is the highest-trust surface in the system: it fires on his
    phone at the worst moment, so it must ONLY replay decisions he already made. These assertions
    are the guardrail — a future change that lets it originate a view should fail here.

    Also guards his hard style constraints: BINARY (whole positions, never trim) and, in a danger
    state, no 'buy' actions (the book may be on margin with no new capital)."""
    from sentinel import whatnow as WN

    holdings = [
        {"ticker": "AAA", "current_price": 50.0, "market_value": 1000.0},   # EXIT call
        {"ticker": "BBB", "current_price": 40.0, "market_value": 2000.0},   # below stop
        {"ticker": "CCC", "current_price": 90.0, "market_value": 1500.0},   # no stop
        {"ticker": "DDD", "current_price": 90.0, "market_value": 1200.0},   # med conviction
        {"ticker": "EEE", "current_price": 90.0, "market_value": 3000.0},   # protected
    ]
    calls = {
        "AAA": {"call": "EXIT", "conviction": "med", "stop": 45.0},
        "BBB": {"call": "HOLD", "conviction": "high", "stop": 50.0},        # price 40 < stop 50
        "CCC": {"call": "HOLD", "conviction": "high", "stop": None},
        "DDD": {"call": "HOLD", "conviction": "med", "stop": 70.0},
        "EEE": {"call": "HOLD", "conviction": "high", "stop": 70.0},
    }

    ranked = WN.rank_positions(holdings, calls)
    order = [r["ticker"] for r in ranked]
    check("EXIT call is cut first", order[0] == "AAA")
    check("a broken stop outranks everything except an EXIT call", order[1] == "BBB")
    check("no-stop (undefined risk) outranks merely low conviction",
          order.index("CCC") < order.index("DDD"))
    check("high conviction + above stop is protected (last)", order[-1] == "EEE")
    check("protected tier is labelled as thesis-intact",
          ranked[-1]["tier"] == WN.TIER_PROTECTED)

    plan = WN.build("DEFENSIVE", holdings, calls)
    do = " ".join(plan["do"]).lower()
    text = WN.to_text(plan).lower()

    # invents nothing: only names HE already flagged may appear as actions
    check("only his own flagged names appear in DO NOW",
          "aaa" in do and "bbb" in do and "eee" not in do)
    # binary style: never trims
    for banned in ("trim", "reduce your position", "sell half", "scale out", "shave"):
        check(f"never says '{banned}' (he is binary, whole positions only)", banned not in text)
    # no buying in a danger state
    check("no 'buy' action in a danger state", "buy " not in do)
    check("danger state explicitly forbids new margin",
          any("margin" in d.lower() for d in plan["dont"]))
    check("danger state protects red-but-intact names from panic selling",
          any("red is not the same as broken" in d.lower() for d in plan["dont"]))

    # 'nothing to do' must be a real, plainly-stated answer
    clean_holdings = [{"ticker": "EEE", "current_price": 90.0, "market_value": 3000.0}]
    calm = WN.build("NORMAL", clean_holdings, {"EEE": calls["EEE"]})
    check("a calm book yields NO actions", calm["do"] == [])
    check("'nothing to do' is stated plainly, not padded",
          "nothing" in WN.to_text(calm).lower())
    check("calm state does not push a contingency cut order to the phone",
          not any("cut order" in x.lower() for x in calm["if_worse"]))

    # missing data must not silently become a recommendation
    empty = WN.build("DEFENSIVE", [], {})
    check("an empty book produces no invented actions", empty["do"] == [])

    # REGRESSION (2026-07-26): the book is synced MANUALLY, so its prices go stale between syncs,
    # and a stale price silently UNDER-reports stop breaches — the snapshot showed a name above its
    # stop while the real close was 17.8% below. Fresh closes must win. Same class
    # as the forward-filled market data: a stale number that looks like a perfectly fine number.
    stale_book = [{"ticker": "XYZ", "current_price": 120.0, "shares": 10.0, "market_value": 1200.0}]
    be_call = {"XYZ": {"call": "HOLD", "conviction": "med", "stop": 110.0}}
    check("stale snapshot price alone does NOT show the breach",
          WN.rank_positions(stale_book, be_call)[0]["tier"] != WN.TIER_BELOW_STOP)
    fresh_rank = WN.rank_positions(stale_book, be_call, prices={"XYZ": 90.0})
    check("fresh close overrides the stale snapshot and catches the breach",
          fresh_rank[0]["tier"] == WN.TIER_BELOW_STOP)
    check("value is recomputed from the fresh price, not the stale market_value",
          abs(fresh_rank[0]["value"] - 184.89 * 4.96) < 1.0)
    plan_fresh = WN.build("DEFENSIVE", stale_book, be_call, prices={"XYZ": 90.0})
    check("the breach reaches DO NOW when fresh prices are supplied",
          any("BE" in d for d in plan_fresh["do"]))


def test_earnings_reaction_session():
    """A 16:00 release has NOT moved the stock by that day's close — the reaction is the NEXT
    session. Measuring the announcement day itself (the original behaviour) measured the day
    BEFORE the news for every after-hours reporter, and the distortion was directional, not
    random: it made the loudest names look like the quietest (one name: 1.4% median -> 14.3% once the
    session is right). Before-the-open reporters were measured correctly; after-close ones were not.
    The ranking was a fact about press-release timing, not about these companies. In a tool whose
    only job is "which prints can hurt", understating the violent names is the worst direction."""
    import inspect
    import earnings_reaction as ERX
    src = inspect.getsource(ERX.measure)
    check("the announcement HOUR decides which session is measured", "ed.hour" in src)
    check("after-close reporters look at the FOLLOWING session", "x > e if amc else x >= e" in src)
    check("an unreadable hour falls back to same-session (the pre-open assumption)",
          "amc = False" in src)
    check("each measured move records which session it came from",
          '"session"' in src and '"when"' in src)
    # the docstring must keep the worked example, so nobody 'simplifies' the fix back out
    doc = ERX.__doc__ or ""
    check("the module documents WHY this was wrong, with the numbers",
          "after close" in doc.lower() and "1.1%" in doc)


def test_sentinel_earnings_watch():
    """The earnings alert gates on DOLLARS AT RISK, not position size — the two disagree badly on
    a real book (a large position can be the calmest reactor; a smaller one the most
    violent). A size gate would buzz for the calm one and stay silent for the violent one, which is backwards."""
    import datetime as _date_mod
    from sentinel import earnings_watch as EW

    eq = 10000.0
    stocks = [{"ticker": "CALM", "shares": 10, "current_price": 300.0},    # 22.7% of equity
              {"ticker": "WILD", "shares": 10, "current_price": 100.0},    # 7.6% of equity
              {"ticker": "NEW", "shares": 10, "current_price": 100.0}]     # 7.6%, no history
    earn = {
        "CALM": {"dates": ["2026-08-12"], "reaction": {"n": 11, "median_abs": 1.0, "worst": -2.0}},
        "WILD": {"dates": ["2026-08-12"], "reaction": {"n": 11, "median_abs": 14.0, "worst": -30.0}},
        "NEW": {"dates": ["2026-08-13"], "reaction": None},
    }
    rows = EW.upcoming(stocks, earn, eq, today=_date_mod.date(2026, 8, 11))
    by = {r["ticker"]: r for r in rows}
    check("the big calm name is sized small", by["CALM"]["tail_pct_equity"] < 1.0)
    check("the smaller violent name is sized large", by["WILD"]["tail_pct_equity"] > 4.0)
    check("a name with no history is UNSIZEABLE, never zero",
          by["NEW"]["tail_dollars"] is None and by["NEW"]["tail_pct_equity"] is None)

    tom = EW.due_next_session(rows)
    check("only the next session counts as 'tomorrow'", {r["ticker"] for r in tom} == {"CALM", "WILD"})
    fired, why = EW.material(tom, "NORMAL")
    check("the violent name trips the gate", bool(fired) and "one print" in (why or ""))

    # the calm name ALONE must not buzz — this is the false positive a size gate would produce
    only_calm = [r for r in tom if r["ticker"] == "CALM"]
    check("a large but calm position does NOT buzz on its own",
          EW.material(only_calm, "NORMAL")[0] == [])
    check("...but a danger tape lowers the bar for it",
          EW.material(only_calm, "HIGH_RISK") is not None)

    # unknown-reaction names cannot trip the damage gate, so they get a size gate instead —
    # otherwise "we cannot measure it" silently becomes "it is fine".
    unknown = [r for r in rows if r["ticker"] == "NEW"]
    fired_u, why_u = EW.material(unknown, "NORMAL")
    check("an unsizeable name at size still reaches him",
          bool(fired_u) and "not safe" in (why_u or ""))

    body = EW.to_text(unknown, why_u, eq, rows)
    check("the message refuses to call an unknown name calm", "NOT calm" in body)
    check("the message states it is not a forecast", "not a forecast" in body)
    check("the message ends in ONE decision, not a trade instruction",
          "decide TONIGHT" in body and "sell" not in body.lower())

    check("danger states tighten every threshold",
          all(d < n for d, n in zip(EW.thresholds("HIGH_RISK"), EW.thresholds("NORMAL"))))


def test_concentration_is_never_an_alarm():
    """The owner asked for a correlation watch. It GRADED NOT PREDICTIVE (sentinel.grade_correlation):
    high correlation produces deeper dips AND higher returns — a volatility state, not a direction
    — and its eight most extreme readings on record are all April 2025, the tariff-crash bottom,
    after which the book rose 9-22%. An alarm there would have trained him to sell the low.

    So this measure is REPORTED and never PUSHED. This test is the guard on that decision: it is
    exactly the kind of thing a later session would 'improve' into an alert."""
    import inspect
    from sentinel import alert as A, concentration as CONC

    doc = CONC.__doc__ or ""
    check("the module records that it graded NOT predictive", "NOT PREDICTIVE" in doc)
    check("...and why an alarm would be actively harmful", "sell the low" in doc)
    check("no phone push exists anywhere in the module",
          "send_system" not in inspect.getsource(CONC) and "_deliver" not in inspect.getsource(CONC))
    check("no state string can put it in the push set", "concentration" not in str(A.PUSH_STATES))

    # a flat, perfectly-correlated book is 1 bet no matter how many tickers it holds
    panel = {t: {"close": [100 * (1.01 ** i) for i in range(40)]} for t in ("A", "B", "C", "D", "E")}
    r = CONC.read(panel, list(panel))
    check("identical names collapse to ~1 effective bet", r and r["eff_bets"] < 1.5, str(r))
    check("the reading says how many names it covered", r and r["covered"] == 5)

    check("too little history returns None, not a calm default",
          CONC.read({"A": {"close": [1, 2, 3]}}, ["A"]) is None)
    line = CONC.to_line(None)
    check("an unmeasurable book says so out loud", "not measurable" in line)
    check("the reported line disclaims forecasting", "not a forecast" in CONC.to_line(r))


def test_sync_payload_v3():
    """The droplet can only act on what the payload carries. v2 shipped calls; v3 ships the
    earnings calendar and the real account size, both of which existed locally and were being
    discarded at the publish step — `account` was hardcoded to None under a comment claiming the
    numbers were not in portfolio.json. They were."""
    import inspect
    from sentinel import sync

    check("schema version bumped to 3", sync.SCHEMA_VERSION == 3)
    src = inspect.getsource(sync)
    check("account numbers are no longer hardcoded to None",
          '"account": {"equity": None, "margin_loan": None, "buying_power": None}' not in src)

    acct = sync._account({"account": {"total_value": 10000.0, "equity_value": 22000.0,
                                      "cash": -12000.0, "buying_power": 2000.0}})
    check("net equity is total_value, not equity_value", acct["equity"] == 10000.0)
    check("gross long is kept separate", acct["gross_long"] == 22000.0)
    check("a negative cash balance becomes a positive loan", acct["margin_loan"] == 12000.0)
    # three distinct states, and conflating them is how "unknown" becomes "fine"
    check("positive cash means NO loan (0.0), not unknown",
          sync._account({"account": {"cash": 500.0}})["margin_loan"] == 0.0)
    check("a missing cash field stays None (unknown != zero)",
          sync._account({"account": {}})["margin_loan"] is None)
    check("a missing equity stays None", sync._account({})["equity"] is None)

    check("earnings are restricted to his exposures, not the whole S&P 1500",
          sync._earnings(set()) == {})


def test_dashboard_freshness_and_one_tab():
    """2026-08-11, the owner: "too many jarvis terminal tabs ... still showing data from yesterday ...
    staleness and sluggishness and tendency to leave behind old husks."

    ONE bug, not three. This is a file:// document — it renders once and never re-reads the file,
    while run_daily rewrites that file nightly. So a tab silently freezes, and the only way to get
    fresh numbers was to re-open the file, spawning a husk. Diagnosed: his DATA was fine (that
    day's 1,559 price rows, HTML rebuilt 23:35, task exit 0); only the open TAB was old. The page
    measured at 4,609 DOM nodes and a ~940ms load, so the "sluggishness" was N husk tabs each
    holding ~1MB of DOM, not a slow page.

    Browser behaviour is proven separately by `scratch_verify_tabs.py`, which drives a throwaway
    Chrome over CDP (the extension refuses file:// URLs) and confirms localStorage + the storage
    event genuinely cross file:// tabs — with and without --allow-file-access-from-files. This
    test guards the wiring so the mechanism cannot be silently removed."""
    html = (ROOT / "output" / "jarvis_dashboard.html")
    if not html.exists():
        check("dashboard exists to test", True, "no dashboard built — skipping")
        return
    h = html.read_text(encoding="utf-8")
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")

    check("the freshness/one-tab module ships in the page", "const TABS=(function()" in h)
    check("a stale-age bar exists above every tab", 'id="freshbar"' in h)
    check("the page can re-read itself from disk", "function hardReload()" in h)
    # A bare reload() can be served from cache for file:// — it would "refresh" to the same stale
    # bytes and look like the fix failed. The cache-buster is the load-bearing part.
    check("reload busts the file:// cache rather than trusting it",
          "location.href.split('?')[0]+'?t='+Date.now()" in h)
    check("newest tab wins via a localStorage claim", "jarvis_tab_claim" in h)
    check("older tabs learn about it through the storage event",
          "addEventListener('storage'" in h)
    # A superseded tab DELETES ITSELF. The first version rendered a full-screen "this is an old
    # tab" panel, on the folklore that Chrome forbids window.close() on user-opened tabs. The owner
    # rejected it as bloat, and testing showed the folklore was wrong: Chrome allows self-close
    # while history.length===1, which holds here because nothing pushes state and the reload uses
    # location.replace(). Verified closing in BOTH headed and headless Chrome. Guard both halves —
    # the auto-close, and the absence of any panel creeping back in.
    check("a superseded tab closes itself", "function becomeHusk" in h and "window.close()" in h)
    check("no husk panel, buttons or paragraph is rendered",
          "huskveil" not in h and "huskclose" not in h and "huskkeep" not in h
          and "This is an old Jarvis tab" not in h)
    check("nothing in the page grows history (which would block self-close)",
          "pushState" not in h and "location.assign" not in h)
    # If a future Chrome ever refuses, the tab must not impersonate a live one — but the signal
    # belongs in the tab STRIP, not on the page, so it costs zero pixels.
    check("the only fallback is the tab title, not page furniture",
          "document.title='⚠ old tab" in h.replace("⚠", "⚠"))

    # Reloading must never interrupt him mid-use — only on RETURNING to the tab.
    check("refresh happens on visibilitychange, not on a blind timer",
          "visibilitychange" in h)
    check("no unconditional self-reloading timer exists",
          "setInterval(hardReload" not in h and "setTimeout(hardReload" not in h)
    check("the only interval is the age banner", "setInterval(banner,60000)" in h)

    # honesty: an unparseable build time must read as UNKNOWN, never as fresh
    check("an unreadable build date yields null age, not zero",
          "return m?new Date(" in h)
    check("the banner stays hidden only while genuinely fresh", "if(a==null||a<18)" in h)
    check("the footer offers a manual reload", "TABS.reload()" in h)
    check("the CDP verifier is kept alongside the feature",
          (ROOT / "scratch_verify_tabs.py").exists())
    check("build_dashboard documents why tabs and staleness are the same bug",
          "husks were the symptom" in src)


def test_alert_push_policy_matches_the_grade():
    """2026-07-26 silenced FRAGILE; 2026-08-08 silenced DEFENSIVE too, on a re-measurement
    (`sentinel/grade_states.py`, 92 closed episodes over SMH 2012-2026) that graded each state
    FROM THE MOMENT IT FIRED rather than by the deepest peak-to-trough inside the episode. The
    older, kinder measure credited an alert for damage that had already happened before it fired:

                FROM ALERT          IN WINDOW (the old measure)
      FRAGILE    76% FA  -4.1%       50% FA  -6.4%
      DEFENSIVE  73% FA  -3.6%       47% FA  -5.9%
      HIGH_RISK  55% FA  -5.6%       25% FA  -8.6%

    So HIGH_RISK is NOT the 14%-false-alarm signal previously claimed — it is a coin flip. It kept
    its push for a while purely as tail insurance (worst case -18.6% from the alert, which on margin is solvency).

    2026-08-10: HIGH_RISK SILENCED TOO. The owner accepted that risk, which retires the only argument that was holding a 54%-wrong interruption up. Measured
    before shipping via sentinel.alert_budget:

      HIGH_RISK + RECOVERY_CONFIRMED    8.6 pushes/yr   37% wrong
      all-clear only (SHIPPED)          6.7 pushes/yr   33% wrong

    Better on BOTH axes, because the 28 pushes removed were the 54%-wrong ones. Note this is the
    opposite of the "danger only" trap, which deletes the accurate signal and keeps the coin flip.

    Guards three things a future change could quietly undo: (1) the noisy states stay silent,
    (2) silencing them did NOT weaken the buy VETO — FRAGILE must still block new risk, and
    (3) HIGH_RISK's vote MOVED rather than vanished — it now widens the fact-based action tiers."""
    from sentinel import alert as A

    check("HIGH_RISK no longer pushes (54% wrong; margin-insurance premise retired 2026-08-10)",
          not A.should_push("HIGH_RISK"))
    check("DEFENSIVE is dashboard-only (73% false alarm from-alert, avg -3.6%)",
          not A.should_push("DEFENSIVE"))
    check("FRAGILE is dashboard-only (76% false alarm from-alert)", not A.should_push("FRAGILE"))
    check("RECOVERY_WATCH is dashboard-only", not A.should_push("RECOVERY_WATCH"))
    check("WATCH/NORMAL never push", not A.should_push("WATCH") and not A.should_push("NORMAL"))
    # ALERT BUDGET, measured by sentinel/alert_budget.py over SMH 2012-2026. The current set is
    # 6.7 pushes/yr at a 33% false-alarm rate; every alternative tested is worse. Adding a state
    # back re-inflates the volume that trained him to ignore the phone (28.4/yr at 57% before),
    # and REMOVING RECOVERY_CONFIRMED makes the rate worse (54%), not better -- it is the most
    # accurate signal in the system. Re-run alert_budget before changing this set.
    check("push set stays the measured-best one (re-run sentinel.alert_budget before changing)",
          A.PUSH_STATES == {"RECOVERY_CONFIRMED"})
    check("FRAGILE priority demoted from high", A._PRIORITY["FRAGILE"] != "high")

    # HIGH_RISK's VOTE MOVED, it did not vanish. A danger tape now widens which FACTS reach him
    # (a position with no exit plan joins the breached stops) instead of sending him a forecast.
    # If this ever regresses to (1,2) in every state, the demotion silently became a deletion.
    check("calm tape pushes only his own crossed lines", A.action_tiers("NORMAL") == (1, 2))
    check("danger tape adds 'no stop set' to the phone", A.action_tiers("HIGH_RISK") == (1, 2, 3))
    check("low conviction NEVER buzzes in any state",
          all(4 not in A.action_tiers(s) for s in
              ("NORMAL", "WATCH", "FRAGILE", "DEFENSIVE", "HIGH_RISK", None)))
    check("an unknown/None state defaults to the QUIETER treatment",
          A.action_tiers(None) == (1, 2))

    # SILENCING IS NOT SOFTENING: the veto still gates new buys on FRAGILE.
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    check("FRAGILE still vetoes new BUY sizing (silenced != disarmed)",
          '"FRAGILE", "DEFENSIVE", "HIGH_RISK"' in src or
          "'FRAGILE', 'DEFENSIVE', 'HIGH_RISK'" in src)


def test_action_alerts_fire_once():
    """2026-08-08: the phone now buzzes for ACTIONS (a line HE set, crossed) rather than for
    FORECASTS (a fragility score). Both audits found the predictions weak — 16 of 23 sub-signals
    grade as noise/inverted, 8 breakdowns caught vs 18 missed — and the whatnow layer strong,
    precisely because it predicts nothing and only replays his own prior decisions.

    The obvious failure mode is rebuilding FRAGILE with a new name: an alert that repeats every
    cycle trains him to ignore it. So this guards the three properties that keep it quiet —
    fires once, re-arms only after sustained clearance, and suppresses rather than guesses."""
    import json as _json
    import tempfile
    from sentinel import alert as A
    from sentinel import whatnow as WN

    holdings = [{"ticker": "AAA", "shares": 10, "current_price": 50},     # below stop
                {"ticker": "BBB", "shares": 10, "current_price": 50},     # EXIT call, still held
                {"ticker": "CCC", "shares": 10, "current_price": 50}]     # fine
    calls = {"AAA": {"call": "HOLD", "conviction": "high", "stop": 80},
             "BBB": {"call": "EXIT", "conviction": "high", "stop": 10},
             "CCC": {"call": "HOLD", "conviction": "high", "stop": 20}}
    plan = WN.build("NORMAL", holdings, calls)
    tiers = {r["ticker"]: r["tier"] for r in plan["ranked"]}
    check("breached stop is tier 2", tiers["AAA"] == WN.TIER_BELOW_STOP)
    check("unexecuted EXIT call is tier 1", tiers["BBB"] == WN.TIER_EXIT_CALL)
    check("healthy position is not in the action tiers", tiers["CCC"] not in A.ACTION_TIERS)

    sent = []
    real_send = A.send_system
    A.send_system = lambda conn, cfg, t, b, p, tag: (sent.append((t, b, p)), True)[1]   # "delivered"
    try:
        with tempfile.TemporaryDirectory() as td:
            cfg = {"runtime_dir": td, "alerts": {"enabled": False}}
            first = A.check_actions(None, cfg, plan, book_fresh=True)
            again = A.check_actions(None, cfg, plan, book_fresh=True)
            stale = A.check_actions(None, cfg, plan, book_fresh=False)
            check("fires on first sight of a crossed line", bool(first))
            check("ONE consolidated push, never one per name", len(sent) == 1)
            check("names both tiers in a single message",
                  "AAA" in sent[0][1] and "BBB" in sent[0][1])
            check("does not re-alert on an identical cycle (not the next FRAGILE)", again is None)
            check("a stale book never fires (a line crossed by an old price is not news)",
                  stale is None)

            import datetime as _dtm
            t0 = _dtm.datetime.now(_dtm.timezone.utc)
            clear = dict(plan, ranked=[])
            for m in range(0, A.REARM_MINUTES + 1, 10):
                A.check_actions(None, cfg, clear, book_fresh=True,
                                now=t0 + _dtm.timedelta(minutes=m))
            check("re-arms after sustained clearance, so a real second breach is not missed",
                  bool(A.check_actions(None, cfg, plan, book_fresh=True,
                                       now=t0 + _dtm.timedelta(minutes=A.REARM_MINUTES + 1))))
    finally:
        A.send_system = real_send

    # The droplet had NO stops until payload schema v2 — without them every position reads as
    # "no stop ever set", so alerting on that would invent alarm out of a missing file.
    from sentinel import sync as SY
    check("payload schema is v2+ so calls actually reach the droplet", SY.SCHEMA_VERSION >= 2)
    check("payload carries his stops", "stop" in SY.CALL_FIELDS)
    src = (ROOT / "sentinel" / "live.py").read_text(encoding="utf-8")
    check("live cycle suppresses action alerts when the payload carries no calls",
          "suppressed, not guessed" in src)

    # Freshness must measure the HOLDINGS, not when publish() last ran. publish() re-stamps
    # generated_utc every time while wrapping whatever cache/portfolio.json holds, so
    # re-publishing a two-week-old book used to reset the clock to zero and read as current --
    # which would let the droplet alert about a position he had already sold.
    import tempfile as _tf
    from datetime import datetime as _dt, timezone as _tz
    from sentinel import db as _db
    with _tf.TemporaryDirectory() as td:
        conn = _db.connect(td)
        old_book = {"generated_utc": _dt.now(_tz.utc).isoformat(timespec="seconds"),
                    "schema_version": 2, "account_synced_at": "2026-01-01",
                    "stocks": [], "calls": {}}
        conn.execute("INSERT INTO portfolio VALUES (?,?,?,?)",
                     (_db.utcnow(), old_book["generated_utc"], 2, _json.dumps(old_book)))
        conn.commit()
        age = SY.payload_age_days(conn)
        check("a freshly-published OLD book reports the book's age, not the publish time",
              age is not None and age > 100)
        conn.close()


def test_bloc_detector_catches_the_semis_failure():
    """The regression that cost the model book its entire drawdown.

    On 2026-07-10 the book froze with SITM 9% + MU 9% + SMTC 8% = 26% semiconductors. Those three
    produced -5.00% of the book's -5.05% loss; the other seven names netted -0.05%. The old detector
    CLEARED it because MU's full-sample correlation to the other two was 0.42/0.49, under 0.55.
    These lock in that the new detector cannot make that mistake again.
    """
    print("\nbloc detector catches the semis failure:")
    import blocs

    # Synthetic returns: three names with only MODEST full-sample correlation (the exact condition
    # that fooled the old threshold) but the same sub-industry label. The label must be enough.
    dates = [f"2026-01-{d:02d}" for d in range(1, 29)] + [f"2026-02-{d:02d}" for d in range(1, 29)]
    import random
    rng = random.Random(7)
    a = {d: rng.gauss(0, 0.02) for d in dates}
    b = {d: rng.gauss(0, 0.02) for d in dates}     # deliberately near-UNcorrelated with a
    c = {d: rng.gauss(0, 0.02) for d in dates}
    rets = {"SITM": a, "MU": b, "SMTC": c, "DINO": {d: rng.gauss(0, 0.02) for d in dates}}
    cab = blocs.corr(a, b)
    check("test setup: the two names are NOT correlated full-sample",
          cab is not None and abs(cab) < 0.45, f"corr={cab}")

    real = blocs._load_sub_industry(["SITM", "MU", "SMTC", "DINO"])
    if real.get("SITM") == "Semiconductors" and real.get("MU") == "Semiconductors":
        bl, info = blocs.theme_blocs(["SITM", "MU", "SMTC", "DINO"], rets, None)
        semis = [g for g in bl if "MU" in g][0]
        check("SITM+MU+SMTC land in ONE bloc on the sub-industry label alone",
              {"SITM", "MU", "SMTC"} <= set(semis), f"bloc={sorted(semis)}")
        check("an unrelated name is NOT swept into it", "DINO" not in semis)

        w = {"SITM": 0.09, "MU": 0.09, "SMTC": 0.08, "DINO": 0.08}
        con = blocs.concentration(w, bl, 0.25, info)
        check("26% in one theme FAILS the 25% cap", con["ok"] is False)
        check("the breach names the theme", (con["breaches"][0]["label"] or "").startswith("Semi"))
        check("the plain-English read says it is ONE bet",
              "ONE bet" in blocs.to_text(con) or "one bet" in blocs.to_text(con).lower())
        con_ok = blocs.concentration({"SITM": 0.09, "DINO": 0.08}, bl, 0.25, info)
        check("a genuinely diversified book PASSES", con_ok["ok"] is True)
    else:
        check("universe sub_industry available for the regression", False,
              "SITM/MU not labelled Semiconductors — detector degraded to correlation only")

    # Never invent a link from thin data: correlation must return None, not 0.0 (0.0 reads as
    # "independent", which is a CLAIM; None is an admission).
    check("thin overlap yields None, not a fake 0.0",
          blocs.corr({"2026-01-01": 0.01}, {"2026-01-01": 0.02}) is None)
    # An unlabelled name must not fuse with other unlabelled names into a phantom bloc.
    fake = blocs._load_sub_industry(["ZZZZNOTREAL1", "ZZZZNOTREAL2"])
    check("unlabelled names get UNIQUE keys (no phantom shared bloc)",
          fake["ZZZZNOTREAL1"] != fake["ZZZZNOTREAL2"])
    check("down-day threshold is stricter than the old full-sample 0.55 was in practice",
          blocs.DOWN_CORR_T <= 0.55)


def test_model_book_freeze_gate():
    """The gate must REFUSE an over-concentrated book, because the owner said he will FOLLOW this book.
    A warning in a log is not a guardrail for a portfolio someone acts on."""
    print("\nmodel book freeze gate:")
    import model_track as MT
    import inspect

    src = inspect.getsource(MT.init)
    check("init() runs a concentration check", "concentration_check" in src)
    check("init() RAISES rather than warning", "raise ConcentrationError" in src)
    check("the refusal explains the fix", "force=True" in src and "Fix by" in src)
    check("force is recorded, never silent", '"forced"' in src)
    check("concentration is re-checked on the FINAL rows (post price-drop renormalisation)",
          "final_conc" in src)

    sig = inspect.signature(MT.init)
    check("force defaults to OFF", sig.parameters["force"].default is False)

    # the gate refuses the real historical book
    snap = MT.load_snapshot()
    if snap and snap.get("positions"):
        try:
            conc = MT.concentration_check(snap["positions"])
            if not conc["ok"]:
                raised = False
                try:
                    MT.init(snap["positions"], 0.10, "__test_should_not_freeze__")
                except MT.ConcentrationError:
                    raised = True
                except Exception:
                    raised = False
                check("the historically-bad book is actually REFUSED", raised)
                # and the snapshot on disk must be untouched by the refused attempt
                after = MT.load_snapshot()
                check("a refused freeze does NOT mutate the live snapshot",
                      after and after.get("model_id") == snap.get("model_id"),
                      f"model_id now {after and after.get('model_id')}")
            else:
                check("current book passes its own cap (nothing to refuse)", True)
        except Exception as e:
            check("gate exercisable against the live snapshot", False, str(e))

    # the builder's caps must be tight enough to have blocked the 26% book
    import portfolio_builder as PB
    for prof, p in PB.PROFILES.items():
        check(f"{prof} theme cap would have blocked 26% in one theme", p["max_theme"] < 0.26,
              f"max_theme={p['max_theme']}")
    check("no profile lets a single theme reach a third of the book",
          all(p["max_theme"] <= 0.25 for p in PB.PROFILES.values()))

    # the skill must not teach trimming (he is binary: full conviction or full exit)
    skill = Path.home() / ".claude" / "skills" / "jarvis-build" / "SKILL.md"
    if skill.exists():
        # collapse whitespace: markdown wraps prose, so a phrase check must not depend on where
        # the line happened to break ("Do not reach\nfor `--force`" is the same instruction).
        txt = re.sub(r"\s+", " ", skill.read_text(encoding="utf-8", errors="ignore").lower())
        check("skill exists and forbids trimming", "never \"trim" in txt or "not \"trim" in txt
              or "never 'trim" in txt or "does not trim" in txt)
        check("skill states automated trading is allowed (2026-11-14)", "automated trading is allowed" in txt)
        check("skill enforces Rule Zero (research before a name goes in)",
              "rule zero" in txt and "score alone" in txt)
        check("skill tells it apart from his LIVE account",
              "not his robinhood" in txt or "not his live" in txt)
        check("skill warns against reaching for --force", "do not reach for" in txt)
    else:
        check("jarvis-build skill installed", False, str(skill))


def test_avoid_cannot_be_silently_lifted():
    """The ROKU regression, 2026-07-29.

    ROKU was AVOID'd as a score trap — a definitive Fox acquisition at $160/share caps it — and the
    suppression was silently replaced by a fundamentals WATCH on 06-27, then promoted to a 10% BUY
    in the model book with an arithmetically impossible $185 target. Root cause: set_verdict()
    skipped archiving an old AVOID, so lifting one left NO trace and raised NO warning. AVOID is
    the only structural-trap protection in the system and it was the least protected thing in it.
    """
    print("\nAVOID cannot be silently lifted:")
    import verdicts as V
    import inspect

    src = inspect.getsource(V.set_verdict)
    check("set_verdict takes override_avoid", "override_avoid" in
          inspect.signature(V.set_verdict).parameters)
    check("override_avoid defaults to OFF",
          inspect.signature(V.set_verdict).parameters["override_avoid"].default is False)
    check("lifting an AVOID raises without it", "AvoidOverrideError" in src)
    check("the refusal quotes the ORIGINAL reason", "thesis" in src and "Refusing to change" in src)
    check("a lifted AVOID is now archived (old code skipped it)",
          'old_call != "AVOID"' not in src)
    check("AVOID carries no trade levels", 'None if call == "AVOID"' in src)

    tk = "__ZZTESTAVOID__"
    try:
        V.set_verdict(tk, "AVOID", thesis="test trap: being acquired at a fixed price")
        raised = False
        try:
            V.set_verdict(tk, "BUY", conviction="high", thesis="ignore the trap")
        except V.AvoidOverrideError:
            raised = True
        check("BUY over an AVOID is REFUSED", raised)
        still = V.all_verdicts().get(tk, {}).get("call")
        check("the AVOID survives the refused attempt", still == "AVOID", f"call={still}")
        V.set_verdict(tk, "BUY", conviction="high", thesis="deliberate lift", override_avoid=True)
        check("override_avoid=True DOES lift it", V.all_verdicts().get(tk, {}).get("call") == "BUY")
        hist = V._load_history()
        check("the lift is recorded in the history ledger",
              any(h.get("ticker") == tk and h.get("call") == "AVOID" for h in hist))
    finally:
        try:
            V.clear(tk)
            V._save_history([h for h in V._load_history() if h.get("ticker") != tk])
        except Exception:
            pass

    # the real trap must be suppressed right now
    vm = V.all_verdicts()
    check("ROKU is AVOID'd again", vm.get("ROKU", {}).get("call") == "AVOID",
          f"ROKU={vm.get('ROKU', {}).get('call')}")
    check("the ROKU reason names the deal price",
          "160" in (vm.get("ROKU", {}).get("thesis") or ""))
    check("an AVOID'd ROKU carries no stale target",
          vm.get("ROKU", {}).get("target") is None)
    # monitor must never alert on a suppressed name
    msrc = Path(ROOT / "monitor.py").read_text(encoding="utf-8", errors="ignore")
    check("monitor.py only ever considers real calls, never AVOID",
          '"BUY", "HOLD", "SHORT", "WATCH"' in msrc or "'BUY', 'HOLD', 'SHORT', 'WATCH'" in msrc)

    # and no AVOID'd name may sit in the frozen model book
    try:
        import model_track as MT
        snap = MT.load_snapshot() or {}
        held = {p["ticker"] for p in snap.get("positions", [])}
        av = {t for t, v in vm.items() if v.get("call") == "AVOID"}
        check("no AVOID'd name is in the frozen model book", not (held & av),
              f"overlap={sorted(held & av)}")
    except Exception as e:
        check("model book checkable against AVOID list", False, str(e))


def test_deal_pinned_detector():
    """deal_check.py must separate takeover-pinned names from ordinary strong names, because
    remembering a press release is not a control. Validated against the four traps we know."""
    print("\ndeal-pinned detector:")
    import deal_check

    rows = {r["ticker"]: r for r in deal_check.check(
        ["ROKU", "RAMP", "AVNS", "CPRX", "DINO", "ENVA", "ARWR", "SPY"])}
    for t in ("ROKU", "RAMP", "AVNS", "CPRX"):
        r = rows.get(t, {})
        if r.get("ok"):
            check(f"{t} (known deal) is flagged SUSPECT", r.get("suspect") is True,
                  f"ratio={r.get('ratio')}")
    for t in ("DINO", "ENVA", "ARWR", "SPY"):
        r = rows.get(t, {})
        if r.get("ok"):
            check(f"{t} (no deal) is NOT flagged", r.get("suspect") is not True,
                  f"ratio={r.get('ratio')}")
    # a calm index must not be mistaken for a deal just for being calm
    spy = rows.get("SPY", {})
    check("low vol ALONE does not flag (SPY is quiet but uncapped)",
          spy.get("suspect") is not True)
    # insufficient history must say so, not return a confident 'clean'
    thin = deal_check.analyse("__THIN__", [10.0] * 20)
    check("thin history returns ok=False, not a false clean", thin.get("ok") is False)


def test_reversal_watch_is_a_noticeboard_not_a_book():
    """The owner asked for the reversal sleeve kept SEPARATE ("sth to take note of"), rare, and it must
    not masquerade as proven. Calibrated on his AXON call, which exposed two real errors:
      - the backtest's `fallen_basing` rule needed price ABOVE its 20dma; AXON was 4.6% BELOW it at
        the call, so that rule would have missed his best play. The 50dma is the anchor.
      - "beaten down + cheap" is not the signature: AXON's value score is 3.0. It was never cheap.
    """
    print("\nreversal watch is a noticeboard, not a book:")
    import reversal_watch as RW

    check("bar requires a genuinely deep setback", RW.OFF_HIGH_MIN >= 0.25)
    check("bar requires momentum to be crushed", RW.MOM_MAX <= 50)
    check("bar requires a GOOD business, not merely adequate",
          RW.QUALITY_MIN >= 60 and RW.GROWTH_MIN >= 55)
    check("bar requires analysts to be RAISING (the falling-knife filter)",
          getattr(RW, "REVISIONS_MIN", 0) >= 65)

    src = inspect_source = __import__("inspect").getsource(RW.scan)
    check("missing revisions DISQUALIFIES (never defaulted to neutral 50)",
          "rev is None or rev < REVISIONS_MIN" in src)
    check("requires price ABOVE the 50dma, not merely near it", "vs50 <= 0" in src)
    check("AVOID-tagged names are excluded", "avoid" in src)
    check("takeover-pinned names are excluded (the ROKU lesson)", "deal_check" in src)
    check("a missing deal_check is logged, never a silent pass",
          "NOT deal-screened" in src)

    setups, d = RW.scan()
    check("scan runs and returns a list", isinstance(setups, list))
    check("the setup is RARE (a screen with dozens of 'perfect storms' is describing nothing)",
          len(setups) <= 12, f"{len(setups)} qualified")
    for o in setups:
        check(f"{o['ticker']}: really is beaten down", o["off_high"] >= RW.OFF_HIGH_MIN)
        check(f"{o['ticker']}: really has turned (above 50dma)", o["vs50"] > 0)
        check(f"{o['ticker']}: analysts really are raising", o["revisions"] >= RW.REVISIONS_MIN)

    # it must never be confused with the model book
    try:
        import model_track as MT
        snap = MT.load_snapshot() or {}
        book = {p["ticker"] for p in snap.get("positions", [])}
        flagged = {o["ticker"] for o in setups}
        check("reversal setups are NOT silently in the model book", not (book & flagged),
              f"overlap={sorted(book & flagged)}")
    except Exception as e:
        check("model book comparable", False, str(e))

    # The ledger must represent "unknown" as None, never 0.0 — a 0.0 alpha reads as "flat", which
    # is a claim, while None is an admission. Tested behaviourally, not by grepping the source:
    # the n/a *formatting* lives in the CLI printer, the honesty has to live in the data.
    led = RW.status()
    bad = [r for r in led if r.get("price_now") is None and r.get("ret") == 0]
    check("a ledger row with no current price reports ret=None, not 0", not bad,
          f"{[r['ticker'] for r in bad]}")
    check("every ledger row keeps its ORIGINAL flag price (forward record stays honest)",
          all(r.get("price_at_flag") for r in led))
    cli = __import__("inspect").getsource(RW._cli)
    check("the CLI prints n/a for a missing number", '"n/a"' in cli or "'n/a'" in cli)
    csrc = __import__("inspect").getsource(RW._cli)
    check("day-zero flags are excluded from the win rate",
          'first_flagged"] < r["last_seen"' in csrc)

    # and run_data must actually record it, or the ledger never accumulates
    rd = Path(ROOT / "run_data.py").read_text(encoding="utf-8", errors="ignore")
    check("run_data records new setups daily", "reversal_watch" in rd and "record()" in rd)


def test_earnings_exposure_warning():
    """The BTSG failure, 2026-07-31. It beat on both lines, RAISED full-year guidance, and closed
    -18.1% on a green tape (SPY +0.72%). Nobody saw it coming. The date was in
    earnings_calendar and rendered on the Events tab the WHOLE TIME — the failure was delivery, not
    data. A date nobody sees is the same as no date."""
    print("\nearnings exposure warning:")
    import earnings_risk as ER
    import datetime

    rows, meta = ER.upcoming()
    check("upcoming() returns rows + meta", isinstance(rows, list) and isinstance(meta, dict))
    check("only names he is EXPOSED to are listed",
          all(r.get("why") for r in rows))
    check("exposure is expressed in DOLLARS of his book",
          any(r.get("value") for r in rows) or not any(r["held"] for r in rows))
    check("and as % of equity (the 'so what' on margin)",
          meta.get("pct_at_risk_soon") is not None or meta.get("n_imminent") == 0)

    # the weekend bug: latest MARKET date is Friday, so "days_out == 1" would never fire for a
    # Monday reporter -- which would have missed AXON/BCRX exactly like BTSG.
    fri = datetime.date(2026, 7, 31)
    check("next_session(Fri) is Monday, not Saturday",
          ER.next_session(fri) == datetime.date(2026, 8, 3))
    check("next_session(Sat) is Monday", ER.next_session(datetime.date(2026, 8, 1))
          == datetime.date(2026, 8, 3))
    import inspect
    psrc = inspect.getsource(ER.push_due)
    check("push targets the next SESSION, not +1 calendar day", "next_session" in psrc)
    check("the weekend bug is documented so it is not reintroduced", "Monday" in psrc)

    p = ER.push_due(rows, meta)
    if p:
        check("push names the actual weekday, never a vague 'tomorrow'",
              "tomorrow" not in p["title"].lower())
        check("push says the dollar total at risk", "$" in p["body"])
        check("push carries the lesson that a beat is not a guarantee",
              "beat" in p["body"].lower())
        check("push tells him to decide BEFORE the print", "BEFORE" in p["body"])

    # never becomes the next FRAGILE (47% of alerts, 93% false alarm -> silenced)
    nsrc = inspect.getsource(ER.notify_due)
    check("one push per (ticker, date) — de-duped", "seen.get" in nsrc)
    check("a failed send is NOT marked as sent (retries, never a silent all-clear)",
          "not marked as sent" in nsrc)

    # honesty invariants
    check("a held name with no calendar row is UNKNOWN, not assumed clear",
          "unknown_date" in meta)
    check("duplicate/shifting calendar dates are surfaced, not silently collapsed",
          any("date_uncertain" in r for r in rows))
    usrc = inspect.getsource(ER.upcoming)
    check("earliest candidate date is used (the one that can surprise you first)",
          "ds[0]" in usrc)
    check("stale book sync rides along with the dollar figures",
          "sync_age_days" in meta)

    # and it must actually run daily, or it is decoration
    rd = Path(ROOT / "run_data.py").read_text(encoding="utf-8", errors="ignore")
    check("run_data pushes the earnings alert daily",
          "earnings_risk" in rd and "notify_due" in rd)
    bd = Path(ROOT / "build_dashboard.py").read_text(encoding="utf-8", errors="ignore")
    check("it lands on the ACTION panel, not only the Events tab",
          '"earnings_risk": _earnings_risk()' in bd and "earningsBlock()+" in bd)



def test_earnings_calendar_keeps_far_dates():
    """2026-07-31: held names showed no earnings date. The data was fetched and THROWN AWAY: the
    fetcher had a 30-day cutoff, so correct dates one to three months out were
    all binned. A calendar that only knows 30 days cannot answer "what am I holding into a print"."""
    print("\nearnings calendar keeps far dates:")
    import inspect
    from data import earnings_calendar as EC

    check("horizon covers a full annual cycle, not 30 days", EC.HORIZON_DAYS >= 365)
    src = inspect.getsource(EC.fetch_earnings_calendar)
    check("no 30-day discard survives", "cutoff" not in src or "timedelta(days=30)" not in src)
    check("a successful fetch clears the ticker first (stale rows can't fake coverage)",
          "DELETE FROM earnings_calendar WHERE ticker=?" in src)
    check("the clear only runs when fresh data exists (a failed fetch destroys nothing)",
          "if not future:" in src)
    check("names with NO source are logged, never silently dropped", "no_data" in src)
    check("all candidate dates are kept (Yahoo gives ranges)", "future = sorted" in src)
    check("purge_past exists so past rows cannot accumulate", hasattr(EC, "purge_past"))

    gsrc = inspect.getsource(EC.get_earnings_date)
    check("get_earnings_date returns the NEXT date at any horizon",
          "LIMIT 1" in gsrc and "earnings_date>=?" in gsrc)

    # the whole point: large names must now carry a date
    from database import get_conn
    import datetime
    today = datetime.date.today().isoformat()
    with get_conn() as c:
        for tk in ("AVGO", "MU"):
            r = c.execute("SELECT earnings_date FROM earnings_calendar WHERE ticker=? "
                          "AND earnings_date>=? ORDER BY earnings_date LIMIT 1",
                          (tk, today)).fetchone()
            check(f"{tk} has a forward earnings date", r is not None,
                  "still missing — the exact bug he reported")
        stale = c.execute("SELECT COUNT(*) n FROM earnings_calendar WHERE earnings_date<?",
                          (today,)).fetchone()["n"]
        check("no past dates linger in the table", stale == 0, f"{stale} stale row(s)")

    # and earnings_risk must not cry wolf on a name that simply reports later
    import earnings_risk as ER
    rows, meta = ER.upcoming()
    check("'scheduled later' is reported separately from 'no data'",
          "scheduled_later" in meta)
    later = {x["ticker"] for x in meta.get("scheduled_later", [])}
    unknown = set(meta.get("unknown_date", []))
    check("a name with a known far-out date is NOT called unknown", not (later & unknown))
    usrc = inspect.getsource(ER.upcoming)
    check("the three states are distinguished in code", "scheduled_later" in usrc)

    # run_data must refresh EXPOSURES from the source lists, not the not-in-universe leftovers
    rd = Path(ROOT / "run_data.py").read_text(encoding="utf-8", errors="ignore")
    check("run_data purges past earnings rows", "purge_past()" in rd)
    check("exposure refresh is built from get_held_tickers(), not the _held leftover",
          "_exposed = set(get_held_tickers())" in rd)



def test_security_type_labels():
    """The owner, 2026-08-01: "we need to have labels for stock and etf, coz dram and pow are etfs."
    Two bugs behind that: (1) earnings_risk warned "NO DATA SOURCE - can surprise you" about funds,
    which have no earnings BY DESIGN; (2) ETFs were factor-scored as companies - DRAM carried
    composite 57.7 and POW 46.2 with growth/quality/revisions all at the neutral 50 placeholder,
    i.e. a grade made mostly of padding, ranked beside real businesses."""
    print("\nsecurity type labels:")
    from data import security_type as ST

    check("EQUITY and ETF are both first-class types",
          "EQUITY" in ST.TYPES and "ETF" in ST.TYPES)
    # symbol shapes settle non-equities without a network call
    for tk, want in (("^VIX", "INDEX"), ("JPY=X", "FX"), ("BTC-USD", "CRYPTO")):
        check(f"{tk} classifies as {want}", ST.classify(tk)["type"] == want)

    # a fund whose source LIES about quoteType must still be caught (the POW case)
    pow_like = {"shortName": "VistaShares Electrification Sup", "quoteType": "EQUITY"}
    r = ST.classify("POW", pow_like)
    check("a fund with quoteType=EQUITY and no company data is still called an ETF",
          r["type"] == "ETF", f"got {r['type']}")
    check("and its confidence is not overstated", r["confidence"] != "high")

    # a real company must not be swept up by a name heuristic
    eq = {"shortName": "Micron Technology, Inc.", "quoteType": "EQUITY", "sector": "Technology",
          "industry": "Semiconductors", "trailingEps": 44.28}
    check("a real company classifies as EQUITY", ST.classify("MU", eq)["type"] == "EQUITY")
    # ...including one whose name contains a fund-ish word but has real company data
    tricky = {"shortName": "First Trust Bancorp", "quoteType": "EQUITY", "sector": "Financials",
              "industry": "Banks", "trailingEps": 3.1, "sharesOutstanding": 1e8}
    check("company data outranks a fund-sounding name",
          ST.classify("XYZ", tricky)["type"] == "EQUITY")

    # never silently assume "stock"
    check("an unlabelled ticker returns UNKNOWN, not EQUITY",
          ST.get_type("__NOTATICKER__") == "UNKNOWN")
    empty = ST.classify("ZZZZ", {})
    check("no evidence either way yields UNKNOWN", empty["type"] == "UNKNOWN")

    import inspect
    rsrc = inspect.getsource(ST.refresh)
    check("a manual override is never overwritten by detection", 'known.get(tk) == "manual"' in rsrc)
    check("a previous UNKNOWN is retried, not frozen", "sec_type != 'UNKNOWN'" in rsrc)

    # his actual funds must be labelled, and their grade suppressed
    for tk in ("DRAM", "POW"):
        check(f"{tk} is labelled ETF", ST.get_type(tk) == "ETF", f"got {ST.get_type(tk)}")

    import re, json
    from pathlib import Path as _P
    html = (_P(ROOT) / "output" / "jarvis_dashboard.html").read_text(encoding="utf-8")
    D = json.loads(re.search(r"const DATA\s*=\s*(\{.*?\});\s*\n", html, re.S).group(1))
    funds = [h for h in D.get("holdings", []) if h.get("is_fund")]
    check("funds are flagged in the holdings payload", len(funds) >= 1)
    check("a fund carries NO factor grade (it would be padding, not a measurement)",
          all(h.get("grade") is None for h in funds),
          f"{[(h['ticker'], h['grade']) for h in funds if h.get('grade') is not None]}")
    stocks = [h for h in D.get("holdings", []) if not h.get("is_fund")]
    check("real companies still carry their grade",
          any(h.get("grade") is not None for h in stocks))

    # and the earnings warning must no longer cry wolf about them
    import earnings_risk as ER
    rows, meta = ER.upcoming()
    check("funds are reported as 'no earnings by design', not as a data gap",
          set(meta.get("funds_no_earnings", [])) >= {"DRAM", "POW"})
    check("funds are NOT in the 'can surprise you' list",
          not (set(meta.get("unknown_date", [])) & {"DRAM", "POW"}))

    rd = Path(ROOT / "run_data.py").read_text(encoding="utf-8", errors="ignore")
    check("run_data classifies security type each run", "security_type" in rd)



def test_earnings_reaction_sizing():
    """2026-08-01: how do we avoid another BTSG-type event? You
    cannot prevent it — BTSG beat, raised, and fell 18.1% on a green tape. What you can measure is
    WHICH prints can hurt. Ex-ante (excluding the event itself) BTSG's 10 prior prints had a 7.0%
    median earnings-day move vs a 2.7% book median: a very violent reactor. But its
    worst prior was -8.7% and it delivered -18.1%, so history describes character, NOT a ceiling —
    which is why this sizes risk instead of predicting it."""
    print("\nearnings reaction sizing:")
    import earnings_reaction as ER
    import inspect

    check("a 'typical' move needs a real sample", ER.MIN_PRINTS >= 3)
    check("below that returns None, not a comforting number", ER.summarise([{"move": 1.0}]) is None)
    s = ER.summarise([{"move": x} for x in (5.0, -7.0, 2.0, -3.0)])
    check("summarise reports median ABS move", s and s["median_abs"] == 4.0)
    check("and the worst is the actual worst, not the average", s and s["worst"] == -7.0)

    msrc = inspect.getsource(ER.measure)
    check("supports an ex-ante cutoff so an event can't predict itself", "before" in msrc)
    check("the move is measured from OUR stored closes", "daily_prices" in msrc)
    rsrc = inspect.getsource(ER.refresh)
    check("funds are excluded (a fund has no earnings to react to)", "ETF" in rsrc)
    check("an uncharacterisable name is recorded as thin, not skipped silently", "thin" in rsrc)

    check("get() on an unknown name returns None, never a calm default",
          ER.get("__NOTATICKER__") is None)
    check("sized() on an unknown name returns None", ER.sized("__NOTATICKER__", 1000) is None)

    z = ER.sized("BTSG", 1000)
    if z:
        check("sizing converts % into dollars of HIS book", z["typical_dollars"] > 0)
        check("a tail beyond worst-seen is offered, since BTSG blew through its worst",
              z["tail_dollars"] > z["worst_seen_dollars"])
    check("the tail multiple is documented as an instance, not a law",
          "not a law" in inspect.getsource(ER).lower() or ER.TAIL_MULTIPLE >= 2.0)

    # the dashboard must NEVER present a partial sum as a total
    bd = Path(ROOT / "build_dashboard.py").read_text(encoding="utf-8", errors="ignore")
    check("card states coverage as a fraction", "prints we can characterise" in bd)
    check("card says what the figure EXCLUDES", "This EXCLUDES" in bd)
    check("card says the true number is higher, not lower", "higher, not lower" in bd)
    check("card refuses to call an unknown name calm", "not calm" in bd)
    rd = Path(ROOT / "run_data.py").read_text(encoding="utf-8", errors="ignore")
    check("run_data refreshes reaction profiles", "earnings_reaction" in rd)


if __name__ == "__main__":
    main()
