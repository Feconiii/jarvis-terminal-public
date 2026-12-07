"""scratch_verify_phone.py — prove the phone path end to end WITHOUT touching GitHub.

Simulates exactly what a Claude cloud session started from the phone gets: a fresh, shallow clone of
the repo's committed tree with NO cache/, NO output/, NO database — then runs the same commands the
skills run. Project rule: verify by executing, never by assertion.

    python scratch_verify_phone.py

Steps
  1. publish_terminal.py --dry-run → the scrub + privacy assertion on today's real data, plus an
     injected-leak test (a `shares` key and a "$1,234" string must make assert_clean raise).
  2. A temporary BARE repo cloned from this working tree's HEAD stands in for GitHub; the real
     publisher pushes the real snapshot to it (`--remote <path>`), twice (second must be "unchanged").
  3. A --depth 1 clone of that bare repo stands in for the sandbox: jarvis_view.py status/jarvis/longs/
     portfolio/regime/themes/brief/ticker must print the SOURCE header and valid JSON with no money keys;
     verdicts.py set must REFUSE (exit 4) and write nothing; jarvis_view against a clone whose origin
     has no terminal-data branch must exit 3 with NO TERMINAL DATA.
  4. On this laptop jarvis_view.py status must still say SOURCE: local database.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable
# JARVIS_FORCE_ROLE=HOST: since 2026-09-05 this laptop is a MIRROR of the droplet; the host's own
# publish/apply paths (steps 2–3) must still be exercised here. Step 5 drops it to test the mirror guards.
ENV = {**os.environ, "PYTHONUTF8": "1", "JARVIS_FORCE_ROLE": "HOST"}
FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def run(args, cwd, **kw):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=ENV, encoding="utf-8",
                          errors="replace", **kw)


def fake_github(bare: Path):
    """A bare repo whose `main` is a commit of THIS WORKING TREE (tracked files + the new phone
    files), so the test covers what is on disk, committed or not. Built through a temporary index
    — the real index and HEAD are never touched. Untracked junk (e.g. cache/*.pre-*) is not added."""
    # --initial-branch matters: a bare repo whose HEAD points at a branch we never push clones as
    # an EMPTY working tree, and every "file not found" then looks like a phone failure.
    run(["git", "init", "--quiet", "--bare", "--initial-branch=main", str(bare)], ROOT)
    with tempfile.TemporaryDirectory() as td:
        env = {**ENV, "GIT_INDEX_FILE": str(Path(td) / "index")}
        def g(*a):
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, env=env, encoding="utf-8")
        assert g("read-tree", "HEAD").returncode == 0
        assert g("add", "-u").returncode == 0
        for f in ("publish_terminal.py", "jarvis_view.py", "scratch_verify_phone.py", "jarvis_outbox.py", "inbox_apply.py", "phone_card.py", ".claude/skills/jarvis-phone/SKILL.md"):
            assert g("add", f).returncode == 0, f
        tree = g("write-tree").stdout.strip()
        commit = g("commit-tree", tree, "-p", "HEAD", "-m", "verify: working tree").stdout.strip()
        assert commit, "commit-tree failed"
    r = run(["git", "push", "--quiet", str(bare), f"{commit}:refs/heads/main"], ROOT)
    assert r.returncode == 0, r.stderr


def main():
    sys.path.insert(0, str(ROOT))
    import publish_terminal as P

    print("1. build + scrub on real data")
    snap = P.build()
    body = json.dumps(snap)
    check("shares" not in body and "avg_cost" not in body and "buying_power" not in body, "no forbidden key names in the JSON text")
    check(not P.DOLLAR_RE.search(body), "no $<digits> anywhere in the JSON text")
    check("total" not in (snap.get("sentinel") or {}).get("whatnow", {}), "whatnow.total (gross book) stripped")
    check(all("value" not in r for r in (snap.get("sentinel") or {}).get("whatnow", {}).get("ranked", [])), "whatnow ranked values stripped")
    check(snap["book"] and all(set(b) <= {"ticker", "name", "weight_pct", "price", "day_change_pct", "grade", "signal",
                                          "sector", "sec_type", "is_fund", "call", "pe"} for b in snap["book"]), "book rows are the allowlist only")
    check(abs(sum(b["weight_pct"] or 0 for b in snap["book"]) - 100) < 1.5, "book weights sum to ~100")
    check(len(snap["ticker_index"]) > 1000 and snap["verdicts"] and snap["top_longs"], "index, calls and screens present")
    for bad in ({"x": {"shares": 3}}, {"x": ["fine", "costs $1,234 today"]}, {"y": {"account": {"cash": 1}}}):
        try:
            P.assert_clean(bad); check(False, f"assert_clean must raise on {bad}")
        except P.PrivacyError:
            check(True, f"assert_clean raises on {list(bad.values())[0]!r}")

    tmp = Path(tempfile.mkdtemp(prefix="jarvis_phone_"))
    try:
        print("2. fake GitHub (bare clone of HEAD) + real publish")
        bare = tmp / "origin.git"
        fake_github(bare)
        check((bare / "HEAD").exists(), "fake GitHub built from the working tree")
        r = run([PY, "publish_terminal.py", "--remote", str(bare)], ROOT)
        check(r.returncode == 0 and "published terminal-data" in r.stdout, f"first publish: {r.stdout.strip()[:160]} {r.stderr.strip()[:160]}")
        first = run(["git", "--git-dir", str(bare), "rev-parse", "terminal-data"], ROOT).stdout.strip()
        r = run([PY, "publish_terminal.py", "--remote", str(bare)], ROOT)
        check(r.returncode == 0 and "published terminal-data" in r.stdout, f"second publish (new generated_utc → new commit): {r.stdout.strip()[:120]}")
        parent = run(["git", "--git-dir", str(bare), "rev-parse", "terminal-data^"], ROOT).stdout.strip()
        check(parent == first, "second publish chains onto the first (history, not a reset)")
        r = run(["git", "--git-dir", str(bare), "ls-tree", "--name-only", "-r", "terminal-data"], ROOT)
        check("jarvis/data/terminal.json" in r.stdout and "jarvis/data/README.md" in r.stdout, "branch holds terminal.json + README")
        check("main" not in run(["git", "--git-dir", str(bare), "log", "--oneline", "-1", "terminal-data"], ROOT).stdout, "data branch is orphan (own history)")

        print("3. the sandbox: shallow clone, no cache/, no output/")
        sb = tmp / "sandbox"
        r = run(["git", "clone", "--quiet", "--depth", "1", str(bare), str(sb)], ROOT)
        check(r.returncode == 0 and (sb / "jarvis_view.py").exists() and (sb / ".claude" / "skills" / "jarvis" / "SKILL.md").exists()
              and not (sb / "cache" / "jarvis.db").exists() and not (sb / "output").exists(), "clone has the code (and skills) but no data")
        for sub in ("status", "jarvis", "longs", "portfolio", "regime", "themes", "brief"):
            r = run([PY, "jarvis_view.py", sub], sb)
            head = r.stdout.splitlines()[0] if r.stdout else ""
            check(r.returncode == 0 and head.startswith("SOURCE: phone snapshot from branch terminal-data"), f"jarvis_view {sub}: exit {r.returncode} · {head[:90]}")
            if sub in ("jarvis", "longs", "portfolio"):
                payload = r.stdout.split("---\n", 1)[1] if "---\n" in r.stdout else ""
                try:
                    obj = json.loads(payload); ok = True
                except Exception:
                    obj, ok = None, False
                check(ok, f"jarvis_view {sub}: body is JSON")
                check(ok and not P.DOLLAR_RE.search(payload) and "shares" not in payload, f"jarvis_view {sub}: no money in body")
                if sub == "longs" and ok:
                    held = set(snap["held_tickers"])
                    check(obj and all(x["ticker"] not in held for x in obj), "longs excludes held names")
            check("SENTINEL" in r.stdout, f"jarvis_view {sub}: header carries the SENTINEL line")
        r = run([PY, "jarvis_view.py", "ticker", "MU"], sb)
        check(r.returncode == 0 and '"ticker": "MU"' in r.stdout and '"grade": ' in r.stdout, "ticker MU answered from the index")
        r = run([PY, "jarvis_view.py", "ticker", "ZZZZ9"], sb)
        check(r.returncode == 0 and "not in the scored universe" in r.stdout, "unknown ticker says so instead of inventing a grade")
        r = run([PY, "verdicts.py", "set", "NVDA", "BUY", "--stop", "1", "--target", "999", "--thesis", "x"], sb)
        check(r.returncode == 4 and "NOT RECORDED" in r.stdout and "! python jarvis_outbox.py set NVDA BUY" in r.stdout, f"verdicts.py set refuses in the sandbox and points to the outbox (exit {r.returncode})")
        check(not (sb / "cache" / "verdicts.json").exists() and not (sb / "cache" / "jarvis.db").exists(), "refusal wrote nothing")
        r = run([PY, "-c", "import sys; [sys.modules.__setitem__(m, None) for m in ('mcp','mcp.server','mcp.server.fastmcp')]; import jarvis_mcp; print('ok')"], sb)
        check(r.returncode == 0 and "ok" in r.stdout, "jarvis_mcp imports without the mcp package")

        r = run([PY, "phone_card.py"], sb)
        pg = (sb / "output" / "jarvis_phone.html")
        check(r.returncode == 0 and pg.exists() and not P.DOLLAR_RE.search(pg.read_text(encoding="utf-8")) and "Your move today" in pg.read_text(encoding="utf-8"),
              f"phone: phone_card.py builds the page from the branch, no $ figures (exit {r.returncode})")
        check("http" not in pg.read_text(encoding="utf-8").split("<body")[0].replace("http-equiv", ""), "phone page loads no external resources")

        print("3b. write-back: phone queues a call → laptop applies it (against TEMP ledgers, never the real ones)")
        r = run([PY, "jarvis_outbox.py", "set", "NVDA", "BUY", "--conviction", "med", "--thesis", "phone test",
                 "--stop", "100", "--target", "300", "--seen-price", "150.5"], sb)
        check(r.returncode == 0 and r.stdout.startswith("QUEUED for the host (branch phone/") and "NOT being watched" in r.stdout,
              f"phone: outbox queues NVDA BUY (exit {r.returncode}): {r.stdout.strip()[:100]}")
        r = run([PY, "jarvis_outbox.py", "set", "AMD", "HOLD", "--stop", "50"], sb)
        check(r.returncode == 0 and "no live price given" in r.stdout, "phone: a second call without a live price queues too")
        r = run([PY, "jarvis_outbox.py", "set", "XYZ", "BUY", "--stop", "900", "--seen-price", "100"], sb)
        check(r.returncode != 0 and "QUEUED" not in r.stdout, "phone: nonsense levels vs the seen price are rejected before queueing")
        r = run([PY, "jarvis_outbox.py", "themes", json.dumps([{"name": "Phone Test Theme", "phase": "Accumulation", "thesis": "t", "macro": "m", "names": [{"ticker": "NVDA", "reason": "r", "moat": "m"}]}])], sb)
        check(r.returncode == 0 and "QUEUED" in r.stdout, "phone: themes merge queues")
        heads = run(["git", "--git-dir", str(bare), "for-each-ref", "--format=%(refname:short)", "refs/heads/phone/"], ROOT).stdout.split()
        check(len(heads) == 3, f"fake GitHub now has 3 phone/* branches ({len(heads)})")

        led = tmp / "verdicts_test.json"
        st = tmp / "inbox_state.json"
        tl = tmp / "themes_library.json"
        tl.write_bytes((ROOT / "cache" / "themes_library.json").read_bytes()) if (ROOT / "cache" / "themes_library.json").exists() else tl.write_text("{}")
        env_l = {**ENV, "JARVIS_VERDICTS_STORE": str(led), "JARVIS_INBOX_STATE": str(st), "JARVIS_THEMES_STORE": str(tl)}
        real_before = (ROOT / "cache" / "verdicts.json").read_bytes()
        themes_before = (ROOT / "cache" / "themes_library.json").read_bytes() if (ROOT / "cache" / "themes_library.json").exists() else b""
        r = subprocess.run([PY, "inbox_apply.py", "--remote", str(bare), "--dry-run"], cwd=ROOT, capture_output=True, text=True, env=env_l, encoding="utf-8", errors="replace")
        check(r.returncode == 0 and r.stdout.count("would") == 3 and not led.exists(), f"laptop: dry-run lists exactly 3 intents (one per branch) and writes nothing: {r.stdout.count('would')}")
        sbh = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], sb).stdout.strip()
        check(sbh == "main", f"phone: session returned to its own branch after queueing (on {sbh})")
        r = subprocess.run([PY, "inbox_apply.py", "--remote", str(bare)], cwd=ROOT, capture_output=True, text=True, env=env_l, encoding="utf-8", errors="replace")
        check(r.returncode == 0 and r.stdout.count("applied") >= 2, f"laptop: apply ran (exit {r.returncode}): {r.stdout.strip()[:300]}")
        ledger = json.loads(led.read_text(encoding="utf-8")) if led.exists() else {}
        nv = (ledger.get("verdicts") or {}).get("NVDA") or {}
        check(nv.get("call") == "BUY" and nv.get("price_at_call") == 150.5 and nv.get("stop") == 100 and nv.get("source") == "jarvis-phone",
              f"laptop: NVDA priced at the phone's seen price, stop kept, source phone: {nv}")
        am = (ledger.get("verdicts") or {}).get("AMD") or {}
        check(am.get("call") == "HOLD" and (am.get("price_at_call") is None or am.get("price_at_call") > 0), f"laptop: AMD applied from the day's close: {am.get('price_at_call')}")
        check((ROOT / "cache" / "verdicts.json").read_bytes() == real_before, "the REAL verdicts.json is untouched")
        check(((ROOT / "cache" / "themes_library.json").read_bytes() if themes_before else b"") == themes_before, "the REAL themes_library.json is untouched (the test theme went to the temp copy)")
        heads = run(["git", "--git-dir", str(bare), "for-each-ref", "--format=%(refname:short)", "refs/heads/phone/"], ROOT).stdout.split()
        check(len(heads) == 0, "applied phone/* branches were deleted from the fake GitHub")
        r = subprocess.run([PY, "inbox_apply.py", "--remote", str(bare)], cwd=ROOT, capture_output=True, text=True, env=env_l, encoding="utf-8", errors="replace")
        check(r.returncode == 0 and "nothing queued" in r.stdout, "laptop: second apply finds nothing (idempotent)")
        # the themes merge touched the REAL library? it must not have — themes_lib has no env override, so the
        # test only queued it; confirm the receipt exists and the library file is unchanged in size class
        stj = json.loads(st.read_text(encoding="utf-8"))
        check(len(stj.get("receipts", [])) == 3 and all(x["result"] in ("applied", "refused") for x in stj["receipts"]), f"receipts recorded: {[x['result'] for x in stj.get('receipts', [])]}")

        print("4. no snapshot anywhere → refuse")
        bare2 = tmp / "origin2.git"
        fake_github(bare2)
        sb2 = tmp / "sandbox2"
        run(["git", "clone", "--quiet", "--depth", "1", str(bare2), str(sb2)], ROOT)
        r = run([PY, "jarvis_view.py", "jarvis"], sb2)
        check(r.returncode == 3 and r.stdout.startswith("NO TERMINAL DATA"), f"exit 3 + NO TERMINAL DATA (got {r.returncode})")

        print("5. this machine reads its own database — and says whether it is the host or a mirror")
        env_real = {k: v for k, v in ENV.items() if k != "JARVIS_FORCE_ROLE"}
        r = subprocess.run([PY, "jarvis_view.py", "status"], cwd=ROOT, capture_output=True, text=True, env=env_real, encoding="utf-8", errors="replace")
        is_mirror_here = (ROOT / "cache" / "MIRROR_OF.json").exists()
        want = "SOURCE: laptop MIRROR of the terminal host" if is_mirror_here else "SOURCE: local database"
        check(r.returncode == 0 and r.stdout.startswith(want), r.stdout.strip()[:110])
        if is_mirror_here:
            print("5b. a mirror refuses to write, apply or publish (and points to the outbox)")
            r = subprocess.run([PY, "verdicts.py", "set", "ZZZT", "HOLD", "--stop", "1"], cwd=ROOT, capture_output=True, text=True, env=env_real, encoding="utf-8", errors="replace")
            check(r.returncode == 4 and "MIRROR" in r.stdout and "jarvis_outbox.py set ZZZT HOLD" in r.stdout, f"verdicts.py refuses on a mirror (exit {r.returncode})")
            r = subprocess.run([PY, "inbox_apply.py", "--dry-run"], cwd=ROOT, capture_output=True, text=True, env=env_real, encoding="utf-8", errors="replace")
            check(r.returncode == 5 and "MIRROR" in r.stdout, f"inbox_apply refuses on a mirror (exit {r.returncode})")
            r = subprocess.run([PY, "publish_terminal.py", "--remote", str(bare)], cwd=ROOT, capture_output=True, text=True, env=env_real, encoding="utf-8", errors="replace")
            check(r.returncode == 3 and "PUBLISH REFUSED" in r.stdout, f"publish_terminal refuses on a mirror (exit {r.returncode})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'ALL OK' if not FAILS else str(len(FAILS)) + ' FAILURE(S)'}")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
