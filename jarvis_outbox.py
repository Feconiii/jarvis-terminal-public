"""jarvis_outbox.py — record a call from WHEREVER the advisor is running.

    python jarvis_outbox.py set TICKER CALL [--conviction high|med|low] [--thesis "..."]
                                [--stop 17.9] [--target 28.6] [--buy-below 15] [--override-avoid]
                                [--source jarvis-phone] [--seen-price 132.10]
    python jarvis_outbox.py themes '<json list of discoveries>'

ON THE LAPTOP (cache/jarvis.db exists) this is exactly `verdicts.py set` / `themes_lib.merge` —
the call is written, priced at the latest close, validated, archived. Nothing new.

ON THE PHONE (a Claude cloud session: this repo, no data) there is nothing to write to — the
sandbox is thrown away. So the call becomes an INTENT: one small JSON file committed to a
`phone/<date>-<id>` branch and pushed. The laptop's next daily refresh (`inbox_apply.py`, first
step of run_daily.bat) replays it through the real `verdicts.set_verdict` — which is the only
place that knows the real price-at-call, validates levels against a real close, refuses to lift an
AVOID silently, and archives the old call. The intent carries the price the phone SAW (from the
Robinhood connector, if given) and the time, so a Tuesday call applied on Friday is still priced
as Tuesday's.

What this prints on the phone is the contract with the owner: "QUEUED for the laptop … this stop is
NOT being watched until the laptop's next refresh." Never "recorded". If the push is refused, the
call is not lost — the exact laptop line is printed to paste instead.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
INBOX_DIR = "jarvis/inbox"
_IDENT = ["-c", "user.name=JarvisPhone", "-c", "user.email=phone@jarvis"]


def _git(*args, timeout=120, extra_env=None):
    # GRAPHIFY_SKIP_HOOK: an intent commit is one JSON file on a throwaway branch — it must not
    # trigger the repo's graphify hooks (2026-09-06: seventeen queued calls spawned seventeen console
    # windows on the laptop). queue() also never checks anything out, so post-checkout cannot fire.
    env = {**os.environ, "GRAPHIFY_SKIP_HOOK": "1", **(extra_env or {})}
    return subprocess.run(["git", *_IDENT, *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace", env=env)


def laptop_line(argv) -> str:
    return "! python verdicts.py " + " ".join(shlex.quote(a) for a in argv)


def _intent_set(a) -> dict:
    sys.path.insert(0, str(ROOT))
    import verdicts as V
    tk = (a.ticker or "").upper().strip()
    call = V.CALLS.get((a.call or "").upper().strip())
    if not tk or not call:
        raise SystemExit(f"need a ticker and a valid call ({'/'.join(sorted(set(V.CALLS)))})")
    conv = (a.conviction or "").lower().strip()
    conv = "med" if conv == "medium" else conv
    if conv and conv not in V.CONVICTIONS:
        raise SystemExit(f"conviction must be high/med/low, not {a.conviction!r}")
    # Sanity against the price the phone saw, if any — the laptop re-validates against a real close.
    V.validate_levels(call, a.seen_price, stop=a.stop, target=a.target, buy_below=a.buy_below)
    now = datetime.now(timezone.utc)
    return {
        "id": uuid.uuid4().hex[:12], "kind": "verdict_set", "ts_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ticker": tk, "call": call, "conviction": conv, "thesis": (a.thesis or "").strip()[:240],
        "stop": a.stop, "target": a.target, "buy_below": a.buy_below,
        "override_avoid": bool(a.override_avoid), "source": a.source or "jarvis-phone",
        "seen_price": a.seen_price, "seen_source": a.seen_source if a.seen_price is not None else None,
        "laptop_line": laptop_line(sys.argv[1:]),
    }


def _intent_themes(raw: str) -> dict:
    try:
        discoveries = json.loads(raw)
    except Exception as e:
        raise SystemExit(f"themes: not valid JSON ({e})")
    if not isinstance(discoveries, list) or not all(isinstance(d, dict) and d.get("name") for d in discoveries):
        raise SystemExit("themes: expected a JSON list of {name, phase, thesis, macro, names:[...]} objects")
    now = datetime.now(timezone.utc)
    return {"id": uuid.uuid4().hex[:12], "kind": "themes_merge", "ts_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "discoveries": discoveries, "source": "jarvis-phone"}


def queue(intent: dict, push: bool = True) -> tuple[bool, str]:
    """Commit the intent on a fresh phone/* branch and push it. Returns (pushed, branch).

    Plumbing only (2026-09-06): the intent is hashed into a temporary index and committed with
    commit-tree, so the working tree is never touched, no branch is ever checked out, and no git
    hook runs. The old checkout/add/commit/checkout-back dance fired the repo's post-commit AND
    post-checkout hooks on every call — a console window per call on the laptop."""
    import tempfile
    stamp = intent["ts_utc"].replace("-", "").replace(":", "")[:15]
    label = intent.get("ticker") or intent["kind"]
    branch = f"phone/{stamp}-{label}-{intent['id'][:6]}"
    relpath = f"{INBOX_DIR}/{stamp}_{label}_{intent['id']}.json"
    head = _git("rev-parse", "HEAD").stdout.strip()
    if not head:
        return False, "git rev-parse HEAD failed (not a git checkout?)"
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "intent.json"
        f.write_text(json.dumps(intent, indent=1), encoding="utf-8")
        r = _git("hash-object", "-w", str(f))
        blob = r.stdout.strip()
        if r.returncode != 0 or not blob:
            return False, f"git hash-object failed: {(r.stderr or r.stdout).strip()[:200]}"
        env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
        r = _git("read-tree", head, extra_env=env)
        if r.returncode != 0:
            return False, f"git read-tree failed: {(r.stderr or r.stdout).strip()[:200]}"
        r = _git("update-index", "--add", "--cacheinfo", f"100644,{blob},{relpath}", extra_env=env)
        if r.returncode != 0:
            return False, f"git update-index failed: {(r.stderr or r.stdout).strip()[:200]}"
        tree = _git("write-tree", extra_env=env).stdout.strip()
    r = _git("commit-tree", tree, "-p", head, "-m", f"phone intent: {intent['kind']} {label} {intent['ts_utc']}")
    commit = r.stdout.strip()
    if r.returncode != 0 or not commit:
        return False, f"git commit-tree failed: {(r.stderr or r.stdout).strip()[:200]}"
    _git("update-ref", f"refs/heads/{branch}", commit)          # a local trace; nothing is checked out
    if push:
        r = _git("push", "-q", "origin", f"{commit}:refs/heads/{branch}", timeout=180)
        if r.returncode != 0:
            return False, f"git push refused: {(r.stderr or r.stdout).strip()[:300]}"
    return True, branch


def _fund_review(a, TH) -> int:
    """Apply a Flagship Fund review here on the host, or send it to the host (direct line, then the
    git queue). The host's fund.review() enforces every gate either way."""
    def _is_file(s):
        try:
            return len(s) < 400 and Path(s).is_file()
        except OSError:
            return False
    raw = sys.stdin.read() if a.review_json == "-" else (
        Path(a.review_json).read_text(encoding="utf-8") if _is_file(a.review_json) else a.review_json)
    try:
        review = json.loads(raw)
        assert isinstance(review, dict) and isinstance(review.get("ops"), list)
    except Exception:
        raise SystemExit('fund-review: expected JSON {"note": "...", "ops": [...]} (see FUND_RULES.md §4)')
    if DB.exists() and not TH.is_mirror():
        sys.path.insert(0, str(ROOT))
        import fund
        r = fund.review(review, source=a.source)
        fund._print_review(r)
        return 0 if r["accepted"] or not r["refused"] else 2
    now = datetime.now(timezone.utc)
    intent = {"id": uuid.uuid4().hex[:12], "kind": "fund_review", "ts_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "review": review, "source": a.source}
    import terminal_api_client as TAC
    if TAC.configured() and not a.no_push:
        result, detail = TAC.send_intent(intent)
        if result in ("applied", "refused"):
            print(f"{'RECORDED' if result == 'applied' else 'REFUSED'} by the host (direct): {detail}")
            return 0 if result == "applied" else 2
        print(f"  (host not reachable directly: {detail} — queuing instead)")
    ok, where = queue(intent, push=not a.no_push)
    if ok:
        print(f"QUEUED for the host (branch {where}): fund review with {len(review['ops'])} op(s). The host applies it "
              f"on its next inbox tick (within ~15 min); its gates may still refuse ops — the receipt is in the "
              f"next snapshot. Until then nothing in the fund has changed — say so.")
        return 0
    print(f"NOT QUEUED — {where}")
    return 3


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="record a Jarvis call, here or queued for the laptop")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("set")
    s.add_argument("ticker"); s.add_argument("call")
    s.add_argument("--conviction", default=""); s.add_argument("--thesis", default="")
    s.add_argument("--source", default=None, help="which skill made the call (default: jarvis here, jarvis-phone when queued)")
    s.add_argument("--stop", type=float, default=None); s.add_argument("--target", type=float, default=None)
    s.add_argument("--buy-below", type=float, default=None, dest="buy_below")
    s.add_argument("--override-avoid", action="store_true", dest="override_avoid")
    s.add_argument("--seen-price", type=float, default=None, dest="seen_price",
                   help="the live price the session saw (Robinhood quote) — becomes price-at-call on replay")
    s.add_argument("--seen-source", default="robinhood", dest="seen_source")
    s.add_argument("--no-push", action="store_true", dest="no_push", help=argparse.SUPPRESS)
    t = sub.add_parser("themes"); t.add_argument("discoveries_json")
    t.add_argument("--no-push", action="store_true", dest="no_push", help=argparse.SUPPRESS)
    f = sub.add_parser("fund-review", help="the Flagship Fund's review (FUND_RULES.md §4) — a JSON file or '-'")
    f.add_argument("review_json")
    f.add_argument("--source", default="review")
    f.add_argument("--no-push", action="store_true", dest="no_push", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help(); return 4

    import terminal_host as TH
    if a.cmd == "fund-review":
        return _fund_review(a, TH)
    if DB.exists() and not TH.is_mirror():            # HOST — the terminal is right here
        sys.path.insert(0, str(ROOT))
        if a.cmd == "set":
            import verdicts as V
            try:
                v = V.set_verdict(a.ticker, a.call, a.conviction, a.thesis, a.source or "jarvis", stop=a.stop,
                                  target=a.target, buy_below=a.buy_below, override_avoid=a.override_avoid)
            except V.AvoidOverrideError as e:
                print(f"REFUSED: {e}"); return 2
            lv = [f"{k} {v[k]}" for k in ("stop", "target", "buy_below") if v.get(k) is not None]
            print(f"recorded: {v['ticker']} {v['call']}" + (f" ({v['conviction']})" if v["conviction"] else "")
                  + (f" @ {v['price_at_call']}" if v.get("price_at_call") else "") + (f" [{', '.join(lv)}]" if lv else ""))
            return 0
        import themes_lib as T
        lib = T.merge(json.loads(a.discoveries_json))
        print(f"merged — library now {len(lib.get('themes', []))} theme(s)")
        return 0

    # PHONE or laptop MIRROR — queue an intent for the host (the droplet applies it on its next
    # inbox tick, ~15 min; a mirror must never write locally — the next pull would erase it)
    try:
        intent = _intent_set(a) if a.cmd == "set" else _intent_themes(a.discoveries_json)
    except ValueError as e:   # levels that make no sense against the price the phone saw
        print(f"REJECTED before sending — {e}")
        return 2
    if TH.is_mirror() and a.source is None and a.cmd == "set":
        intent["source"] = "jarvis"
    # 2026-09-06: the host's direct API (Tailscale Funnel + bearer token) — one round trip, recorded
    # at once, receipts included. Only if it is unreachable does the call fall back to the git queue.
    import terminal_api_client as TAC
    if TAC.configured() and not a.no_push:
        result, detail = TAC.send_intent(intent)
        if result == "applied":
            print(f"RECORDED by the host (direct): {detail}\n  Live on the dashboard within a minute; this stop IS being watched from the next close.")
            return 0
        if result == "refused":
            print(f"REFUSED by the host: {detail}")
            return 2
        print(f"  (host not reachable directly: {detail} — queuing instead)")
    ok, where = queue(intent, push=not a.no_push)
    if a.cmd == "set":
        lv = [f"{k.replace('_', '-')} {getattr(a, k)}" for k in ("stop", "target", "buy_below") if getattr(a, k) is not None]
        what = f"{intent['ticker']} {intent['call']}" + (f" ({intent['conviction']})" if intent["conviction"] else "") \
               + (f" [{', '.join(lv)}]" if lv else "") \
               + (f" · seen {intent['seen_price']} via {intent['seen_source']}" if intent.get("seen_price") is not None else " · no live price given")
    else:
        what = f"themes merge ({len(intent['discoveries'])} theme(s))"
    if ok:
        print(f"QUEUED for the host (branch {where}): {what}\n"
              f"  The terminal host (droplet) applies this on its next inbox tick (within ~15 min) and the receipt "
              f"appears in the next snapshot. Until then "
              f"{'this stop is NOT being watched' if a.cmd == 'set' else 'the library is unchanged'} — say so.")
        return 0
    print(f"NOT QUEUED — {where}\n  The call is not lost. Retry when the push works, or paste this in Claude Code on a machine that can reach GitHub:\n  "
          + (intent.get("laptop_line") if a.cmd == "set" else "! python jarvis_outbox.py themes " + shlex.quote(a.discoveries_json)))
    return 3


if __name__ == "__main__":
    sys.exit(main())
