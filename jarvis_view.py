"""jarvis_view.py — the ONE entry point the advisor skills use to read the terminal, wherever
they happen to be running.

    python jarvis_view.py status     # the honesty header only: where the data is, how old
    python jarvis_view.py jarvis     # what /jarvis reads: book · top longs/puts · themes · calls
    python jarvis_view.py longs      # what /jarvis-longs reads: top graded names he does NOT own
    python jarvis_view.py portfolio  # what /jarvis-portfolio reads: graded book + risk read
    python jarvis_view.py regime     # what /jarvis-regime reads: the quantitative regime model
    python jarvis_view.py themes     # what /jarvis-themes reads: the themes library
    python jarvis_view.py brief      # the market brief's bottom line
    python jarvis_view.py ticker MU  # grade / call / factors for one name

TWO PLACES THIS RUNS (2026-09-03):

  LOCAL  — on the laptop, cache/jarvis.db exists. Delegates to jarvis_mcp / regime_engine /
           risk_engine / themes_lib exactly as the skills always did. Nothing changes here.

  PHONE  — a Claude cloud session started from the owner's phone. It has this repo (pushed `main`)
           and nothing else: no database, no cache/, no output/. The laptop's daily refresh
           publishes a scrubbed snapshot to the `terminal-data` branch (publish_terminal.py);
           this reads it with plain git + stdlib. No pip installs, no Windows paths.

THE HEADER IS NOT DECORATION. The first lines printed say WHERE the data came from and HOW OLD
it is. Until 2026-09-03 the code run without a database did not fail — database.get_conn()
created an empty DB, every reader returned empty-not-error, and regime_engine printed a
NEUTRAL-50 read built from nothing. A skill would have advised him on a book of "$0 · 0
positions" without noticing. So: if there is no local database AND no snapshot, this exits 3
with NO TERMINAL DATA and the skill must stop, not improvise.

Exit codes: 0 ok · 3 no terminal data anywhere · 4 unknown subcommand.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
BRANCH = "terminal-data"
SNAPSHOT_PATH = "jarvis/data/terminal.json"
SENTINEL_BRANCH = "sentinel-data"
SENTINEL_PATH = "sentinel/data/snapshot.json"
STALE_WEEKDAYS = 2          # prices older than this → the header shouts STALE

_TRUNC = 4000               # themes library print cap (both modes) — keeps a skill's context sane


# ── where is the terminal? ───────────────────────────────────────────────────

def mode() -> str:
    if DB.exists():
        return "LOCAL"
    if os.environ.get("JARVIS_SNAPSHOT"):
        return "FILE"
    return "PHONE"


def _git(args, timeout=120):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)


def _fetch_branch_file(branch: str, path: str):
    """(json, commit sha, error). Fetches the branch tip into FETCH_HEAD — no checkout, no local
    branch, works in a --depth 1 clone. `git show` is what the cloud routines have used to read
    sentinel-data since 2026-08-15, so this is the proven path, not a new one."""
    r = _git(["fetch", "--quiet", "--depth", "1", "origin", f"refs/heads/{branch}"])
    if r.returncode != 0:
        return None, None, f"git fetch origin {branch}: {(r.stderr or r.stdout).strip()[:200]}"
    sha = _git(["rev-parse", "FETCH_HEAD"]).stdout.strip()[:8]
    r = _git(["show", f"FETCH_HEAD:{path}"])
    if r.returncode != 0:
        return None, sha, f"git show FETCH_HEAD:{path}: {(r.stderr or r.stdout).strip()[:200]}"
    try:
        return json.loads(r.stdout), sha, None
    except Exception as e:
        return None, sha, f"{path} is not valid JSON: {e}"


_SNAP = None
_API_ERR: list[str] = []


def snapshot() -> tuple[dict | None, str]:
    """The phone snapshot (cached per process) and a one-line provenance string."""
    global _SNAP
    if _SNAP is not None:
        return _SNAP
    if os.environ.get("JARVIS_SNAPSHOT"):
        p = Path(os.environ["JARVIS_SNAPSHOT"])
        try:
            _SNAP = (json.loads(p.read_text(encoding="utf-8")), f"file {p}")
        except Exception as e:
            _SNAP = (None, f"JARVIS_SNAPSHOT unreadable: {e}")
        return _SNAP
    # 2026-09-06: the host's direct API first (live, one round trip); the git branch is the fallback.
    try:
        sys.path.insert(0, str(ROOT))
        import terminal_api_client as TAC
        if TAC.configured():
            snap, prov = TAC.snapshot()
            if snap:
                _SNAP = (snap, prov)
                return _SNAP
            _API_ERR.append(prov)
    except Exception as e:  # never let the fast path break the safe path
        _API_ERR.append(str(e))
    snap, sha, err = _fetch_branch_file(BRANCH, SNAPSHOT_PATH)
    prov = f"branch {BRANCH} (commit {sha})" if snap else (err or "unknown")
    if snap and _API_ERR:
        prov += f" — direct API unavailable ({_API_ERR[-1][:80]}), so this is the last PUBLISHED copy"
    _SNAP = (snap, prov)
    return _SNAP


# ── ages, in words a skill must repeat ──────────────────────────────────────

def _weekdays_between(then: date, now: date) -> int:
    n, d = 0, then
    while d < now:
        d = date.fromordinal(d.toordinal() + 1)
        if d.weekday() < 5:
            n += 1
    return n


def _age_line(label: str, stamp: str | None) -> tuple[str, bool]:
    """'label 2026-09-02 · 1 weekday(s) old', plus whether that counts as stale."""
    if not stamp:
        return f"{label} UNKNOWN", True
    try:
        d = date.fromisoformat(str(stamp)[:10])
    except Exception:
        return f"{label} {stamp}", False
    age = _weekdays_between(d, datetime.now(timezone.utc).date())
    stale = age > STALE_WEEKDAYS
    return f"{label} {d.isoformat()} · {age} weekday(s) old" + ("  ⚠ STALE" if stale else ""), stale


def _hours_ago(stamp_utc: str | None) -> str:
    try:
        t = datetime.strptime(stamp_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        try:
            t = datetime.fromisoformat(str(stamp_utc).replace("Z", "+00:00"))
        except Exception:
            return "age unknown"
    h = (datetime.now(timezone.utc) - t).total_seconds() / 3600
    return f"{h * 60:.0f} min ago" if h < 1 else (f"{h:.1f} h ago" if h < 48 else f"{h / 24:.1f} days ago")


def header() -> tuple[list[str], int]:
    """The honesty header. Returns (lines, exit_code); exit 3 means there is nothing to read."""
    m = mode()
    if m == "LOCAL":
        sys.path.insert(0, str(ROOT))
        from database import get_latest_score_date, get_latest_market_date
        pl, _ = _age_line("prices as of", get_latest_market_date())
        mark = ROOT / "cache" / "MIRROR_OF.json"
        from terminal_host import is_mirror
        if is_mirror():
            # 2026-09-05: the laptop is a mirror of the droplet — same bytes the phone reads.
            try:
                mi = json.loads(mark.read_text(encoding="utf-8"))
            except Exception:
                mi = {}
            return [f"SOURCE: laptop MIRROR of the terminal host ({mi.get('host', '?')}) · pulled {mi.get('pulled_at', '?')} "
                    f"({_hours_ago(mi.get('pulled_at'))}) · host refreshed {mi.get('host_dashboard_at', '?')} · "
                    f"scored {get_latest_score_date()} · {pl}",
                    "CALLS: this is a mirror — calls are queued to the host via jarvis_outbox.py (applied within ~15 min)"], 0
        return [f"SOURCE: local database ({DB}) · scored {get_latest_score_date()} · {pl}"], 0

    snap, prov = snapshot()
    if not snap:
        return [
            "NO TERMINAL DATA — the host's phone snapshot could not be read.",
            f"  reason: {prov}",
            "  Do NOT invent a book, a grade or a regime. Tell the owner the terminal host (droplet) has not published "
            "(it publishes after every refresh and inbox apply; check http://your-host.your-tailnet.ts.net/status or, on the laptop, `! python mirror_from_droplet.py`) "
            "and stop here.",
        ], 3
    lines = [f"SOURCE: phone snapshot from {prov} · published {snap.get('generated_utc')} ({_hours_ago(snap.get('generated_utc'))})"]
    pl, stale = _age_line("PRICES: as of", snap.get("prices_as_of"))
    if snap.get("closes_valid") is False:
        pl += "  (closes_valid=False — the newest price rows were NULL, so this is the last GOOD day)"
    lines.append(pl)
    sl, _ = _age_line("SCORED:", snap.get("scored_date"))
    bl, _ = _age_line("BOOK synced", snap.get("book_synced_at"))
    lines.append(f"{sl} · {bl} — weights only; dollars never leave the host, and positions may have changed since: check the live Robinhood connector")
    feeds = snap.get("feeds") or []
    ok = sum(1 for f in feeds if f.get("status") == "OK")
    bad = [f"{f.get('feed')} {f.get('status')}" for f in feeds if f.get("status") != "OK"]
    lines.append(f"FEEDS: {ok} OK" + (f" · {', '.join(bad)}" if bad else ""))
    if stale:
        lines.insert(0, f"⚠ STALE: the terminal host has not refreshed for {pl.split('·')[1].strip().replace('  ⚠ STALE', '')}. "
                        "Say this before any number. Grades and calls below are from that last run.")
    # the droplet's live tactical read — the eye that keeps running while the laptop sleeps
    sen, sha, err = _fetch_branch_file(SENTINEL_BRANCH, SENTINEL_PATH)
    if sen:
        lines.append(f"SENTINEL (droplet, live): state {sen.get('state')} · tactical {sen.get('tactical')} · "
                     f"fragility {sen.get('fragility')} · read {_hours_ago(sen.get('ts_utc'))} · "
                     f"{sen.get('open_events', 0)} open event(s)")
    else:
        lines.append(f"SENTINEL: unavailable ({err})")
    rec = snap.get("phone_receipts") or []
    if rec:
        last = rec[-3:]
        lines.append("PHONE CALLS applied by the host (latest): " + " · ".join(
            f"{r.get('ticker') or r.get('kind')} {r.get('call') or ''} {r.get('result')} {str(r.get('at'))[:10]}"
            + (f" — {r.get('detail')}" if r.get("result") == "refused" else "") for r in last))
    try:
        import terminal_api_client as TAC
        direct = TAC.configured() and not _API_ERR
    except Exception:
        direct = False
    if direct:
        lines.append("CALLS: `jarvis_outbox.py set …` records DIRECTLY on the host here (prints `RECORDED by the host (direct)`; "
                     "live on the dashboard within a minute). `verdicts.py set` refuses on this machine. A re-synced book: "
                     "`book_courier.py send` (direct too).")
    else:
        lines.append("CALLS: `jarvis_outbox.py set …` QUEUES a call for the host here (recorded within ~15 min by the "
                     "droplet's inbox tick — say so); `verdicts.py set` refuses on this machine. A re-synced book: "
                     "`book_courier.py send` (sealed, queued the same way).")
    return lines, 0


# ── views ────────────────────────────────────────────────────────────────────

def _dump(obj):
    print(json.dumps(obj, default=str))


def view_jarvis(snap):
    if snap is None:
        import jarvis_mcp as J
        _dump({"status": J._status(), "portfolio": J._portfolio(), "top_longs": J._ranked("DESC", 12),
               "top_puts": J._ranked("ASC", 8), "themes": J._themes()})
        return
    _dump({
        "status": {"latest_scored_date": snap.get("scored_date"), "scored_count": snap.get("scored_count"),
                   "prices_as_of": snap.get("prices_as_of"), "closes_valid": snap.get("closes_valid")},
        "book": snap.get("book"), "options": snap.get("options"),
        "top_longs": (snap.get("top_longs") or [])[:12], "top_puts": (snap.get("top_puts") or [])[:8],
        "calls": snap.get("verdicts"), "regime": _regime_brief(snap.get("regime")),
        "your_move_today": (snap.get("actions") or {}),
        "level_alerts": snap.get("level_alerts"),
        "earnings_next": (snap.get("earnings") or [])[:20],
        "themes": snap.get("themes"),
        "phone_receipts": snap.get("phone_receipts"),
    })


def _regime_brief(r):
    if not isinstance(r, dict):
        return r
    keep = ("label", "score", "raw_score", "equity_pct", "cash_pct", "duration_days", "flipped", "prev_label",
            "to_downgrade", "to_upgrade", "bottom_line", "cycle", "indicators", "date", "ok", "note")
    return {k: r.get(k) for k in keep if k in r}


def view_longs(snap):
    if snap is None:
        import jarvis_mcp as J
        from data.portfolio_loader import get_held_tickers
        held = set(get_held_tickers())
        _dump([r for r in J._ranked("DESC", 40) if r["ticker"] not in held][:20])
        return
    held = set(snap.get("held_tickers") or [])
    _dump([r for r in (snap.get("top_longs") or []) if r.get("ticker") not in held][:20])


def view_portfolio(snap):
    if snap is None:
        import jarvis_mcp as J
        _dump(J._portfolio())
        print("\n--- risk engine ---")
        subprocess.run([sys.executable, str(ROOT / "risk_engine.py")], cwd=ROOT)
        return
    _dump({"book": snap.get("book"), "options": snap.get("options"), "calls": snap.get("verdicts"),
           "risk": snap.get("risk"), "factor_tilt": snap.get("factor_tilt"),
           "earnings_next": (snap.get("earnings") or [])[:20], "level_alerts": snap.get("level_alerts"),
           "note": "risk read is PRECOMPUTED on the laptop for the book as of book_synced_at; it cannot be "
                   "recomputed here if positions changed"})


def view_regime(snap):
    if snap is None:
        subprocess.run([sys.executable, str(ROOT / "regime_engine.py")], cwd=ROOT)
        return
    r = snap.get("regime")
    if not isinstance(r, dict) or not r.get("label"):
        print("REGIME: not in snapshot (the laptop's regime model did not run) — no quantitative anchor; say so.")
        return
    print(f"MARKET REGIME (laptop model, as of {r.get('date') or snap.get('scored_date')}): {r.get('label')} "
          f"({r.get('score')}/100) · lean ~{r.get('equity_pct')}% long / {r.get('cash_pct')}% cash · "
          f"in this regime ~{r.get('duration_days')} day(s)" + (f" (flipped from {r.get('prev_label')})" if r.get("flipped") else ""))
    if r.get("bottom_line"):
        print(f"  bottom line: {r['bottom_line']}")
    _dump(_regime_brief(r))


def view_themes(snap):
    if snap is None:
        import themes_lib as T
        lib = T.load()
    else:
        lib = snap.get("themes_library") or {}
    print(json.dumps(lib, default=str)[:_TRUNC])


def view_brief(snap):
    if snap is None:
        files = sorted((ROOT / "output").glob("market_brief_*.txt"))
        print(files[-1].read_text(encoding="utf-8") if files else "no brief file — run market_brief.py")
        return
    b = snap.get("brief")
    if not b:
        print("BRIEF: not in snapshot (market_brief.py failed at the laptop's build) — nothing is hidden, there is no brief.")
        return
    _dump({"bottom_line": b.get("bottom_line"), "tape": b.get("tape"), "internals": b.get("internals"),
           "tested": b.get("tested"),
           "sectors": b.get("sectors"), "as_of": b.get("as_of") or b.get("date")})


def view_ticker(snap, tk):
    tk = (tk or "").upper().strip()
    if snap is None:
        import jarvis_mcp as J
        _dump(J._ticker_score(tk))
        return
    idx = (snap.get("ticker_index") or {}).get(tk)
    out = {"ticker": tk,
           "grade": idx.get("g") if idx else None, "sector": idx.get("s") if idx else None,
           "signal": idx.get("f") if idx else None, "type": (idx or {}).get("t", "STOCK") if idx else None,
           "in_scored_universe": idx is not None,
           "held": tk in set(snap.get("held_tickers") or []),
           "call": (snap.get("verdicts") or {}).get(tk),
           "book_row": next((b for b in (snap.get("book") or []) if b.get("ticker") == tk), None),
           "screen_row": next((r for r in (snap.get("top_longs") or []) + (snap.get("top_puts") or [])
                               if r.get("ticker") == tk), None)}
    if idx is None:
        out["note"] = "not in the scored universe on the laptop's last run — no grade exists; do not infer one"
    _dump(out)


def view_fund(snap):
    """The Flagship Fund (FUND_RULES.md) + what a monthly review needs: every holding, open thesis
    checks, the graded pool and the themes library to hunt in, the calls, and the tactical state."""
    if snap is None:
        import fund as F
        import jarvis_mcp as J
        _dump({"fund": F.summary(), "top_longs": J._ranked("DESC", 40), "themes_library": J._themes()})
        return
    held = set(snap.get("held_tickers") or [])
    _dump({"fund": snap.get("fund"),
           "candidate_pool": [r for r in (snap.get("top_longs") or [])][:40],
           "themes_library": snap.get("themes_library"),
           "calls": snap.get("verdicts"), "sentinel": snap.get("sentinel"),
           "regime": _regime_brief(snap.get("regime")),
           "earnings_next": (snap.get("earnings") or [])[:30],
           "note": "the fund is the terminal's own paper book, not his account; names he owns are "
                   f"{sorted(held)} (weights only on the phone)"})


VIEWS = {"jarvis": view_jarvis, "longs": view_longs, "portfolio": view_portfolio, "regime": view_regime,
         "themes": view_themes, "brief": view_brief, "fund": view_fund}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    sub = argv[0] if argv else "status"
    lines, code = header()
    print("\n".join(lines))
    if code:
        return code
    if sub == "status":
        return 0
    snap = None if mode() == "LOCAL" else snapshot()[0]
    if mode() == "LOCAL":
        sys.path.insert(0, str(ROOT))
    print("---")
    if sub == "ticker":
        if len(argv) < 2:
            print("usage: jarvis_view.py ticker TICKER"); return 4
        view_ticker(snap, argv[1]); return 0
    fn = VIEWS.get(sub)
    if not fn:
        print(f"unknown view {sub!r} — one of: status, {', '.join(VIEWS)}, ticker T"); return 4
    fn(snap)
    return 0


if __name__ == "__main__":
    sys.exit(main())
