"""publish_terminal.py — put a SCRUBBED copy of the terminal where the phone can read it.

WHY (2026-09-03). The terminal exists in exactly one place: this laptop. jarvis.db, cache/*.json
and output/ are all gitignored, so a Claude session started from the owner's phone — a cloud sandbox
that clones the GitHub repo — gets the code and none of the data, and a Remote Control session
dies the moment the laptop sleeps. He asked for the advisor at the gym, laptop asleep. The only
always-reachable, already-proven pipe this project has is a git data branch: the droplet has
published `sentinel-data` every ten minutes since 2026-08-15 and the cloud routines read it.
This module does the same thing from the laptop, once per daily refresh:

    laptop  --push-->  terminal-data:jarvis/data/terminal.json  --fetch-->  phone cloud session

WHAT TRAVELS — and what never does. The private repo is readable by his user key, the droplet's
deploy key and Anthropic's cloud sandboxes. His calls + stops already travel on `sentinel-data`;
his DOLLARS do not, and this module keeps that line: tickers, weights (% of book), grades,
factors, sector, calls with stop/target/thesis, regime, brief text, earnings dates, feed health.
Never: shares, market value, cost basis, P/L, account equity/cash/buying power, the equity curve,
the account number. The scrub is structural (FORBIDDEN keys dropped anywhere in the tree, every
`$<digits>` in prose redacted) and then ASSERTED — if anything slips, nothing is published and
the refresh reports FAILED. A stale phone beats a leaked book.

HOW. Reads the DATA the dashboard already baked (output/jarvis_dashboard.html — same numbers he
sees, no second gather), adds what the skills need beyond it (ticker index, themes library, feed
health, a prices-as-of date that ignores NULL closes), scrubs, and commits with git plumbing
against a temporary index — never the working tree — exactly like sentinel/datafeed.py. Identical
tree → no commit. Push failure → non-zero exit + ntfy, so the branch can never go quietly dead.

    python publish_terminal.py            # publish (run_daily.bat does this after the build)
    python publish_terminal.py --dry-run  # build + scrub + write output/terminal_snapshot.json only
    python publish_terminal.py --remote <url-or-name>   # push somewhere else (used by the verifier)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DASH = ROOT / "output" / "jarvis_dashboard.html"
SNAP_OUT = ROOT / "output" / "terminal_snapshot.json"
STATE = ROOT / "cache" / "publish_state.json"

BRANCH = "terminal-data"
SNAPSHOT_PATH = "jarvis/data/terminal.json"
README_PATH = "jarvis/data/README.md"
SCHEMA_VERSION = 1

# Keys that carry his money in dollars or in units that reconstruct dollars. Dropped wherever
# they appear in the tree, then asserted absent. Extend this list when a new DATA key carries a
# dollar figure — the assertion below is what tells you it happened.
FORBIDDEN_KEYS = frozenset({
    "shares", "market_value", "cost", "avg_cost", "pl", "pl_d", "pl_pct", "pl_usd",
    "equity", "equity_full", "equity_value", "total_value", "total_equity", "nav",
    "dollars", "cash", "buying_power", "account", "account_number", "notional",
    "contracts", "qty", "avg_price", "opt_val", "day_d", "ret_d", "value_usd", "exposure_usd",
    "gross", "loan", "margin_loan", "at_risk", "at_risk_soon", "usd", "amount", "dollar", "dollars_at_risk",
})
# Whole top-level DATA sections that are either pure money or not needed on the phone.
DROP_SECTIONS = ("kpis", "alloc", "equity", "equity_full", "details", "market_news", "build",
                 "options", "holdings", "model_track", "dix_gex", "reversal_watch", "macro")
DOLLAR_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s?[kKmMbB]?\b")
REDACTED = "$[on laptop]"

_IDENT = {
    "GIT_AUTHOR_NAME": "JarvisTerminal", "GIT_AUTHOR_EMAIL": "terminal@jarvis",
    "GIT_COMMITTER_NAME": "JarvisTerminal", "GIT_COMMITTER_EMAIL": "terminal@jarvis",
}

README = """# jarvis/data — the laptop terminal's read, for the phone

Written by the laptop (`publish_terminal.py`, end of every daily refresh), read by
`jarvis_view.py` inside a Claude cloud session started from the phone.
**Do not edit by hand and do not merge this branch into `main`** — it is a data channel, not code.

- `terminal.json` — grades, book weights, calls with stops, regime, brief, earnings, feed health.
  Always check `generated_utc` and `prices_as_of` before trusting a number. A stale snapshot is
  the one failure mode that matters here, and the header `jarvis_view.py` prints states the age.

It carries NO dollar figures, shares, cost basis or account balances — those never leave the
laptop. Positions in dollars come from the live Robinhood connector inside the session.
Every field that could not be measured is `null`, never a plausible default.
"""


class PrivacyError(RuntimeError):
    pass


# ── gather ──────────────────────────────────────────────────────────────────

def _dashboard_data() -> dict:
    """The DATA object baked into the dashboard — one JSON literal after `const DATA = `."""
    if not DASH.exists():
        raise RuntimeError(f"{DASH.name} missing — build_dashboard.py has not run")
    html = DASH.read_text(encoding="utf-8")
    marker = "const DATA = "
    i = html.find(marker)
    if i < 0:
        raise RuntimeError("dashboard has no DATA literal — template changed?")
    obj, _ = json.JSONDecoder().raw_decode(html, i + len(marker))
    return obj


def _prices_as_of():
    """Latest date with >= 50 NON-NULL closes. database.get_latest_market_date() counts rows,
    and on 2026-09-03 Yahoo returned a full day of NULL closes that it called fresh."""
    from database import get_conn
    with get_conn() as c:
        r = c.execute(
            """SELECT date, COUNT(DISTINCT ticker) n FROM daily_prices WHERE close IS NOT NULL
               GROUP BY date HAVING n >= 50 ORDER BY date DESC LIMIT 1""").fetchone()
        latest = c.execute(
            """SELECT date FROM daily_prices GROUP BY date HAVING COUNT(DISTINCT ticker) >= 50
               ORDER BY date DESC LIMIT 1""").fetchone()
    good = r["date"] if r else None
    newest = latest["date"] if latest else None
    return good, (good is not None and good == newest)


def _ticker_index(scored_date):
    """grade + sector + type for every scored name (~50 KB) so the phone can answer
    'what grade is X' for a name outside the book and the top lists."""
    from database import get_conn
    try:
        from data.security_type import get_type
    except Exception:
        get_type = None
    out = {}
    with get_conn() as c:
        for r in c.execute("SELECT ticker, composite, sector, long_short_flag FROM factor_scores WHERE date=?",
                           (scored_date,)).fetchall():
            tk = r["ticker"]
            out[tk] = {"g": r["composite"], "s": r["sector"], "f": r["long_short_flag"]}
            if get_type:
                try:
                    t = get_type(tk)
                    if t and t != "STOCK":
                        out[tk]["t"] = t
                except Exception:
                    pass
    return out


def _names(tickers):
    from database import get_conn
    if not tickers:
        return {}
    ph = ",".join("?" * len(tickers))
    with get_conn() as c:
        return {r["ticker"]: r["name"] for r in
                c.execute(f"SELECT ticker, name FROM universe WHERE ticker IN ({ph})", list(tickers)).fetchall()}


def _book(data: dict):
    """His positions as WEIGHTS — an explicit allowlist (dashboard holdings carry value, shares,
    cost, P/L; none of that is copied), built before the scrub so the weight can be computed from
    values that will never be published."""
    holds = data.get("holdings") or []
    total = sum((h.get("value") or 0) for h in holds) or 0
    names = _names([h.get("ticker") for h in holds if h.get("ticker")])
    out = []
    for h in holds:
        v = h.get("value") or 0
        out.append({
            "ticker": h.get("ticker"), "name": names.get(h.get("ticker")),
            "weight_pct": round(v / total * 100, 1) if total else None,
            "price": h.get("price"), "day_change_pct": h.get("day"),
            "grade": h.get("grade"), "signal": h.get("signal"), "sector": h.get("sector"),
            "sec_type": h.get("sec_type"), "is_fund": h.get("is_fund"),
            "call": h.get("call"), "pe": h.get("pe"),
        })
    out.sort(key=lambda x: -(x["weight_pct"] or 0))
    # options: the contract, never the size or what he paid for it
    opts = [{"ticker": o.get("ticker"), "type": o.get("type"), "side": o.get("side"),
             "strike": o.get("strike"), "expiry": o.get("expiry") or o.get("expiration")}
            for o in (data.get("options") or [])]
    return out, opts


def _strip_money(snap: dict) -> None:
    """Sections that carry his dollars under GENERIC key names the global scrub cannot drop
    ('value' also means a factor score and a rule reading; 'total' also counts calls). Found by
    auditing the first dry-run on 2026-09-03: the droplet's what-now ranking carried every
    position's value and the gross book; the earnings-risk rows carried dollars at risk."""
    wn = ((snap.get("sentinel") or {}).get("whatnow") or {}) if isinstance(snap.get("sentinel"), dict) else {}
    wn.pop("total", None)
    for row in wn.get("ranked") or []:
        row.pop("value", None)
    er = (snap.get("actions") or {}).get("earnings_risk") or {}
    for row in er.get("rows") or []:
        row.pop("value", None)
    for k in ("total_value", "gross", "equity", "value"):
        er.pop(k, None)


def gather() -> dict:
    sys.path.insert(0, str(ROOT))
    from database import get_latest_score_date, get_latest_market_date
    import verdicts as V
    import themes_lib as T
    import data_health

    data = _dashboard_data()
    book, options = _book(data)
    scored = get_latest_score_date()
    prices_good, closes_valid = _prices_as_of()
    try:
        feeds = [{k: r.get(k) for k in ("feed", "status", "as_of", "age_td", "max_age", "detail")}
                 for r in data_health.check()]
    except Exception as e:
        feeds = [{"feed": "data_health", "status": "BROKEN", "detail": f"check failed: {e}"}]
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True).stdout.strip() or None
    except Exception:
        sha = None
    try:
        synced = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8")).get("synced_at")
    except Exception:
        synced = None
    try:   # what happened to the calls he made from the phone (inbox_apply.py receipts)
        receipts = (json.loads((ROOT / "cache" / "inbox_applied.json").read_text(encoding="utf-8")).get("receipts") or [])[-15:]
    except Exception:
        receipts = []

    snap = {
        "schema_version": SCHEMA_VERSION,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dashboard_built_at": data.get("generated_at"),
        "code_sha": sha,
        "scored_date": scored, "scored_count": data.get("scored_count"),
        "market_date": get_latest_market_date(),
        "prices_as_of": prices_good, "closes_valid": closes_valid,
        "book_synced_at": synced,
        "phone_receipts": receipts,
        "feeds": feeds,
        "book": book, "options": options,
        "held_tickers": [b["ticker"] for b in book if b.get("ticker")],
        "verdicts": data.get("verdicts") or V.all_verdicts(),
        "closed_calls": (data.get("closed_calls") or [])[:25],
        "top_longs": data.get("top_longs") or [],
        "top_puts": data.get("top_puts") or [],
        "regime": data.get("regime"),
        "risk": data.get("risk"),
        "actions": data.get("actions"),
        "level_alerts": data.get("level_alerts"),
        "earnings": data.get("earnings"),
        "brief": data.get("brief"),
        "sentinel": data.get("sentinel"),
        "overheating": data.get("overheating"),
        "rotation": data.get("rotation"),
        "factor_tilt": data.get("factor_tilt"),
        "data_ages": data.get("data_ages"),
        "book_sync": data.get("book_sync"),
        "themes": data.get("themes"),
        # The Flagship Fund (fund.py): an index (1.0 = inception) + weights + stock prices — no
        # dollar figure of his exists in it. The monthly review routine reads it from here.
        "fund": data.get("fund"),
        "themes_library": T.load(),
        "ticker_index": _ticker_index(scored) if scored else {},
    }
    _strip_money(snap)
    return snap


# ── scrub ───────────────────────────────────────────────────────────────────

def scrub(obj):
    """Drop every FORBIDDEN key anywhere in the tree; redact dollar amounts in every string."""
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k not in FORBIDDEN_KEYS}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str):
        return DOLLAR_RE.sub(REDACTED, obj)
    return obj


def assert_clean(obj, path="$"):
    """Refuse to publish if a forbidden key or a dollar amount survived. Raises PrivacyError."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_KEYS:
                raise PrivacyError(f"forbidden key {k!r} at {path}")
            assert_clean(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            assert_clean(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        if DOLLAR_RE.search(obj):
            raise PrivacyError(f"dollar amount survived at {path}: {obj[:80]!r}")


def build() -> dict:
    snap = gather()
    snap = scrub(snap)
    assert_clean(snap)
    return snap


# ── git plumbing (port of sentinel/datafeed.py — never touches the working tree) ─────────

def _run(args, *, env=None, stdin=None, timeout=90):
    e = os.environ.copy()
    e.update(_IDENT)
    if env:
        e.update(env)
    return subprocess.run(args, cwd=ROOT, input=stdin, capture_output=True, env=e, timeout=timeout)


def _blob(content: bytes) -> str:
    r = _run(["git", "hash-object", "-w", "--stdin"], stdin=content)
    if r.returncode != 0:
        raise RuntimeError(f"hash-object: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode().strip()


def _parent(remote: str):
    """Tip of the remote data branch (read fresh from the remote so the chain never breaks), or
    None the first time. `remote` may be a name or a URL/path — FETCH_HEAD works for both."""
    r = _run(["git", "fetch", "--quiet", remote, f"refs/heads/{BRANCH}"], timeout=120)
    if r.returncode != 0:
        return None          # first publish, or the remote has no such branch yet
    r = _run(["git", "rev-parse", "--verify", "--quiet", "FETCH_HEAD"])
    sha = r.stdout.decode().strip()
    return sha or None


def publish(snap: dict, remote: str = "origin") -> str | None:
    """Commit the snapshot to the data branch and push. Returns the commit sha, or None when the
    tree is identical to the last publish (nothing to say). Raises on any failure."""
    snap_b = json.dumps(snap, indent=1, sort_keys=True, default=str).encode("utf-8")
    files = {SNAPSHOT_PATH: snap_b, README_PATH: README.encode("utf-8")}
    blobs = {p: _blob(c) for p, c in files.items()}
    with tempfile.TemporaryDirectory() as td:
        env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
        for path, sha in blobs.items():
            r = _run(["git", "update-index", "--add", "--cacheinfo", f"100644,{sha},{path}"], env=env)
            if r.returncode != 0:
                raise RuntimeError(f"update-index: {r.stderr.decode('utf-8', 'replace').strip()}")
        r = _run(["git", "write-tree"], env=env)
        if r.returncode != 0:
            raise RuntimeError(f"write-tree: {r.stderr.decode('utf-8', 'replace').strip()}")
        tree = r.stdout.decode().strip()

    parent = _parent(remote)
    if parent:
        r = _run(["git", "rev-parse", f"{parent}^{{tree}}"])
        if r.returncode == 0 and r.stdout.decode().strip() == tree:
            return None
    msg = f"terminal snapshot {snap.get('generated_utc')} · prices {snap.get('prices_as_of')} · scored {snap.get('scored_date')}"
    args = ["git", "commit-tree", tree, "-m", msg] + (["-p", parent] if parent else [])
    r = _run(args)
    if r.returncode != 0:
        raise RuntimeError(f"commit-tree: {r.stderr.decode('utf-8', 'replace').strip()}")
    commit = r.stdout.decode().strip()
    r = _run(["git", "push", "--quiet", remote, f"{commit}:refs/heads/{BRANCH}"], timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"push: {r.stderr.decode('utf-8', 'replace').strip()}")
    return commit


def _receipt(**kw):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(kw, indent=1), encoding="utf-8")
    except Exception:
        pass


def _alert(title, msg):
    try:
        import alerts
        alerts.notify(title, msg, priority="high", tags="warning")
    except Exception:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="build + scrub, write output/terminal_snapshot.json, no git")
    ap.add_argument("--remote", default="origin", help="git remote to push to (default origin)")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sys.path.insert(0, str(ROOT))
    from terminal_host import is_mirror
    if is_mirror() and not a.dry_run:
        # 2026-09-05: only the host publishes. A mirror pushing its (older) copy over the host's
        # snapshot would make the phone go backwards in time.
        print("PUBLISH REFUSED — this machine is a MIRROR of the terminal (cache/MIRROR_OF.json); the host publishes")
        return 3
    try:
        snap = build()
    except PrivacyError as e:
        print(f"PUBLISH REFUSED — privacy guard: {e}")
        _receipt(ok=False, at=now, error=f"privacy: {e}")
        _alert("Phone snapshot REFUSED", f"privacy guard tripped: {e}\nNothing was published; the phone stays on the previous snapshot.")
        return 2
    except Exception as e:
        print(f"PUBLISH FAILED — could not build snapshot: {type(e).__name__}: {e}")
        _receipt(ok=False, at=now, error=f"build: {e}")
        _alert("Phone snapshot FAILED", f"could not build it: {type(e).__name__}: {e}")
        return 1
    body = json.dumps(snap, default=str)
    SNAP_OUT.parent.mkdir(parents=True, exist_ok=True)
    SNAP_OUT.write_text(body, encoding="utf-8")
    summary = (f"{len(body) // 1024} KB · prices {snap['prices_as_of']} (closes_valid={snap['closes_valid']}) · "
               f"scored {snap['scored_date']} · {len(snap['book'])} positions · {len(snap['verdicts'])} calls · "
               f"{len(snap['ticker_index'])} graded names · privacy guard OK")
    if a.dry_run:
        print(f"dry-run: {summary}\n  written {SNAP_OUT}")
        return 0
    try:
        sha = publish(snap, a.remote)
    except Exception as e:
        print(f"PUBLISH FAILED — {type(e).__name__}: {e}\n  snapshot was built ({summary}) but the branch did not move.")
        _receipt(ok=False, at=now, error=f"git: {e}")
        _alert("Phone snapshot NOT published", f"{type(e).__name__}: {e}\nThe phone will read the previous snapshot and show its age.")
        return 1
    if sha is None:
        print(f"unchanged since last publish — no new commit ({summary})")
        _receipt(ok=True, at=now, commit=None, note="unchanged")
        return 0
    print(f"published {BRANCH} @ {sha[:8]} · {summary}")
    _receipt(ok=True, at=now, commit=sha)
    return 0


if __name__ == "__main__":
    sys.exit(main())
