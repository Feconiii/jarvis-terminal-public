"""inbox_apply.py — the laptop applies the calls he made from his phone.

    python inbox_apply.py            # fetch phone/* branches, replay each intent once, clean up
    python inbox_apply.py --dry-run  # show what would be applied, change nothing

Runs FIRST in run_daily.bat, before run_data.py, so a stop set from the gym is watched by the
level monitor the same evening. Also safe to run by hand (`! python inbox_apply.py`).

How it stays honest:
  - every intent is replayed through verdicts.set_verdict / themes_lib.merge — the same code path
    as a call made on the laptop. Price-at-call = the price the phone saw (Robinhood) if it sent one,
    else the close ON THE DAY OF THE CALL (never the day this ran). Level validation and the
    AVOID-lift refusal apply exactly as they would have.
  - each intent id is applied at most once (cache/inbox_applied.json), and every outcome —
    applied or REFUSED, with the reason — is kept there and published back to the phone in the next
    snapshot, so he can see on the phone what happened to Tuesday's call.
  - a refusal is a recorded outcome, not a crash: the branch is still removed and one ntfy is sent
    naming the ticker and the reason. A git failure (cannot fetch) exits non-zero and is a FAILED
    tag in the refresh log — the intents stay on the branch and are retried next run.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = Path(os.environ["JARVIS_INBOX_STATE"]) if os.environ.get("JARVIS_INBOX_STATE") \
    else ROOT / "cache" / "inbox_applied.json"
PREFIX = "phone/"
KEEP_RECEIPTS = 60


def _git(*args, timeout=180):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _state() -> dict:
    try:
        if STATE.exists():
            return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"applied": {}, "receipts": []}


def _save(st: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    st["receipts"] = st.get("receipts", [])[-KEEP_RECEIPTS:]
    STATE.write_text(json.dumps(st, indent=1), encoding="utf-8")


def fetch_intents(remote: str) -> tuple[dict, str | None]:
    """{branch: [intent, ...]} from every phone/* branch on the remote; (None, error) on git failure."""
    # Fetched into a private namespace (refs/inbox/…) rather than refs/remotes/<name>/… so the remote
    # may be a name OR a path/URL (the verifier points it at a temp bare repo). --prune drops refs
    # whose branch is gone, so a branch deleted after apply does not linger here.
    r = _git("fetch", "--quiet", "--prune", remote, f"+refs/heads/{PREFIX}*:refs/inbox/{PREFIX}*")
    if r.returncode != 0:
        return None, f"git fetch: {(r.stderr or r.stdout).strip()[:200]}"
    r = _git("for-each-ref", "--format=%(refname)", f"refs/inbox/{PREFIX}")
    out = {}
    for ref in [x.strip() for x in r.stdout.splitlines() if x.strip()]:
        branch = ref[len("refs/inbox/"):]
        files = _git("ls-tree", "-r", "--name-only", ref, "jarvis/inbox/").stdout.split()
        intents = []
        for f in files:
            if not f.endswith(".json"):
                continue
            body = _git("show", f"{ref}:{f}").stdout
            try:
                it = json.loads(body)
                it["_branch"], it["_file"] = branch, f
                intents.append(it)
            except Exception:
                intents.append({"id": f, "kind": "unreadable", "_branch": branch, "_file": f, "ts_utc": ""})
        out[branch] = intents
    return out, None


def apply_one(it: dict) -> tuple[str, str]:
    """('applied' | 'refused', detail)."""
    sys.path.insert(0, str(ROOT))
    kind = it.get("kind")
    if kind == "verdict_set":
        import verdicts as V
        day = (it.get("ts_utc") or "")[:10] or None
        price = it.get("seen_price")
        if price is None:
            price = V._close_on(it["ticker"], day)
        try:
            v = V.set_verdict(it["ticker"], it["call"], it.get("conviction", ""), it.get("thesis", ""),
                              it.get("source") or "jarvis-phone", stop=it.get("stop"), target=it.get("target"),
                              buy_below=it.get("buy_below"), override_avoid=bool(it.get("override_avoid")),
                              price_at_call=price, as_of=day)
        except V.AvoidOverrideError as e:
            return "refused", f"AVOID not lifted: {str(e).splitlines()[0]}"
        except ValueError as e:
            return "refused", f"levels rejected: {e}"
        lv = [f"{k} {v[k]}" for k in ("stop", "target", "buy_below") if v.get(k) is not None]
        return "applied", (f"{v['ticker']} {v['call']}" + (f" @ {v['price_at_call']}" if v.get("price_at_call") else " (no price)")
                           + (f" [{', '.join(lv)}]" if lv else "") + f" · called {day}")
    if kind == "themes_merge":
        import themes_lib as T
        lib = T.merge(it.get("discoveries") or [])
        return "applied", f"themes merged · library {len(lib.get('themes', []))} theme(s)"
    if kind == "fund_review":
        # The Flagship Fund's monthly review (FUND_RULES.md §4), researched in a cloud/laptop session.
        # fund.review enforces every gate itself — the session proposes, the host's code refuses.
        import fund
        try:
            r = fund.review(it.get("review") or {}, source=it.get("source") or "review")
        except fund.FundError as e:
            return "refused", str(e)
        acc = ", ".join(f"{a['op']} {a['ticker']}" for a in r["accepted"]) or "nothing"
        ref = "; ".join(f"{x['op']} {x['ticker']}: {x['why']}" for x in r["refused"])
        return ("applied" if r["accepted"] or not r["refused"] else "refused"), \
               f"fund review {r['as_of']}: accepted {acc}" + (f" · refused {ref}" if ref else "") \
               + " · orders fill at the next close"
    if kind == "book_sealed":
        # A re-synced book from the phone, encrypted to this host's key (book_courier.py). Installing
        # it also feeds Sentinel; the caller (inbox_tick.sh) rebuilds + republishes on 'applied'.
        import book_courier as BC
        return BC.install_sealed(it.get("sealed") or {})
    return "refused", f"unknown intent kind {kind!r}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--remote", default="origin")
    a = ap.parse_args(argv)
    if not (ROOT / "cache" / "jarvis.db").exists():
        print("inbox_apply: no terminal here (cache/jarvis.db missing) — this runs on the terminal host only")
        return 5
    sys.path.insert(0, str(ROOT))
    from terminal_host import is_mirror
    if is_mirror():
        # A mirror applying intents would record them into a copy AND delete the branch — the host
        # would never see the call. Refuse loudly.
        print("inbox_apply: this machine is a MIRROR of the terminal (cache/MIRROR_OF.json) — the host applies the inbox, not a mirror")
        return 5
    branches, err = fetch_intents(a.remote)
    if err:
        print(f"INBOX FAILED — {err}\n  phone calls (if any) stay queued and retry next refresh")
        return 1
    if not branches:
        print("inbox: nothing queued from the phone")
        return 0
    st = _state()
    applied = st.setdefault("applied", {})
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    refusals = []
    for branch, intents in branches.items():
        clean = True
        for it in sorted(intents, key=lambda x: x.get("ts_utc") or ""):
            iid = it.get("id")
            label = f"{it.get('ticker') or it.get('kind')} ({branch})"
            if iid in applied:
                print(f"  skip   {label}: already {applied[iid].get('result')} on {applied[iid].get('at')}")
                continue
            if a.dry_run:
                print(f"  would  {label}: {it.get('kind')} {it.get('call', '')} stop={it.get('stop')} target={it.get('target')} seen={it.get('seen_price')} ts={it.get('ts_utc')}")
                clean = False
                continue
            try:
                result, detail = apply_one(it)
            except Exception as e:           # a crash is NOT an outcome — leave it queued, say so
                print(f"  ERROR  {label}: {type(e).__name__}: {e} — left queued")
                clean = False
                continue
            rec = {"id": iid, "at": now, "result": result, "detail": detail, "ticker": it.get("ticker"),
                   "kind": it.get("kind"), "call": it.get("call"), "ts_utc": it.get("ts_utc"), "branch": branch}
            applied[iid] = {"result": result, "at": now}
            st.setdefault("receipts", []).append(rec)
            print(f"  {result:<7} {label}: {detail}")
            if result == "refused":
                refusals.append(rec)
        if clean and not a.dry_run:
            r = _git("push", "--quiet", a.remote, f":refs/heads/{branch}")
            if r.returncode != 0:
                print(f"  (could not delete {branch}: {(r.stderr or r.stdout).strip()[:120]} — ids are recorded, it will be skipped next time)")
            _git("update-ref", "-d", f"refs/inbox/{branch}")
    if not a.dry_run:
        _save(st)
        if refusals:
            try:
                import alerts
                alerts.notify("Phone call REFUSED by the laptop",
                              "\n".join(f"{r.get('ticker')}: {r['detail']}" for r in refusals), priority="high", tags="warning")
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
