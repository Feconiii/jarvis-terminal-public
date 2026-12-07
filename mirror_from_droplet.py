"""
mirror_from_droplet.py — make this laptop an exact copy of the terminal on the droplet.

    python mirror_from_droplet.py          # pull cache/ + output/ + refresh log if the host is newer
    python mirror_from_droplet.py --force  # pull regardless

Since 2026-09-05 the terminal lives on the droplet (always on, refreshes itself). This laptop is a
VIEWER: the desktop dashboard icon, /jarvis, /jarvis-portfolio etc. all read the mirror, which is
byte-identical to what the phone reads. Pulled at logon and hourly by the JarvisMirror task.

Honesty rules:
  - cache/MIRROR_OF.json is written on every successful pull (host, pulled_at, host's dashboard
    stamp). Its presence is what makes verdicts.py / jarvis_outbox.py / inbox_apply.py refuse to
    WRITE here — a call recorded into a mirror would be erased by the next pull.
  - a failed pull leaves the previous mirror in place and says so (exit 1); it never half-copies the
    database (download to .tmp, then rename).
  - the ssh key ~/.ssh/your_key is the only credential; nothing else is stored.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import terminal_host as TH  # noqa: E402

CACHE_FILES = ["verdicts.json", "verdicts_history.json", "themes_library.json", "themes.json", "level_state.json",
               "model_portfolio.json", "portfolio.json", "publish_state.json", "inbox_applied.json",
               "sp1500_constituents.json", "sp500_constituents.json", "descriptions.json", "info_extras.json",
               "overrides.json", "earnings_pushed.json", "fred_cache.json", "news_cache.json", "fund.json"]
OUTPUT_GLOBS = ["jarvis_dashboard.html", "jarvis_dashboard_mobile.html", "jarvis_phone.html", "jarvis_phone_artifact.html", "terminal_snapshot.json"]


def gunzip_stream(src, dst, chunk: int = 1 << 20) -> bool:
    """Unpack a gzip stream from file-like `src` into `dst` in Python (no gzip binary needed).
    Returns True only if a COMPLETE gzip member arrived — a cut-off transfer (ssh dropped mid-way)
    returns False, so the caller never swaps a truncated database in."""
    import zlib
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)   # 16+ = expect the gzip header/trailer
    try:
        while True:
            buf = src.read(chunk)
            if not buf:
                break
            dst.write(d.decompress(buf))
            if d.eof:
                break
        dst.write(d.flush())
    except zlib.error:
        return False
    return d.eof


def _run(cmd, timeout=900):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")


def host_stamp() -> tuple[int | None, str, str]:
    """(mtime of the host's dashboard, refresh-service state, last refresh-log line) — (None, '', error) on failure.
    Never copies while the host is mid-refresh: a database gzipped while it is being written is not a mirror."""
    cmd = (f"stat -c %Y {TH.HOST_ROOT}/output/jarvis_dashboard.html 2>/dev/null || echo none; "
           f"systemctl is-active jarvis-terminal-refresh.service 2>/dev/null || true; "
           f"tail -n 1 {TH.HOST_ROOT}/logs/daily_run.log 2>/dev/null || echo '(no refresh log yet)'")
    r = _run(TH.ssh_cmd(cmd), timeout=60)
    lines = [x.strip() for x in r.stdout.splitlines()]
    if r.returncode != 0 or not lines:
        return None, "", f"ssh failed: {(r.stderr or r.stdout).strip()[:200]}"
    if lines[0] == "none":
        return None, "", "host has no dashboard yet (has the refresh run there?)"
    try:
        mtime = int(lines[0])
    except ValueError:
        return None, "", f"unexpected reply from host: {lines[0][:80]}"
    state = lines[1] if len(lines) > 1 else ""
    last = lines[2] if len(lines) > 2 else ""
    return mtime, state, last


def pull(force: bool = False) -> int:
    if not TH.can_ssh_host():
        print(f"MIRROR FAILED — no ssh key at {TH.HOST_KEY}")
        return 1
    t0 = time.time()
    remote_mtime, state, last_line = host_stamp()
    if remote_mtime is None:
        print(f"MIRROR FAILED — {last_line}; the previous mirror stays in place")
        return 1
    if state in ("active", "activating", "deactivating"):
        print("host is refreshing right now — not copying a database mid-write; the previous mirror stays in place (try again in ~10 min)")
        return 0
    info = TH.mirror_info()
    if not force and info.get("host_dashboard_mtime") == remote_mtime:
        print(f"mirror is current (host dashboard unchanged since {datetime.fromtimestamp(remote_mtime).strftime('%Y-%m-%d %H:%M')})")
        return 0

    (ROOT / "cache").mkdir(exist_ok=True)
    (ROOT / "output").mkdir(exist_ok=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    # 1. the database: gzip over ssh into .tmp, rename only when complete
    # The gzip runs on the HOST; the unpacking happens here in Python. The old version piped into a
    # local `gzip -d`, which exists in Git Bash but NOT on the PATH Task Scheduler gives the hourly
    # JarvisMirror task — so every scheduled pull since 2026-09-06 died with WinError 2 and the laptop
    # sat 66 days stale. Python's zlib needs nothing on the PATH.
    tmp = ROOT / "cache" / "jarvis.db.tmp"
    try:
        p1 = subprocess.Popen(TH.ssh_cmd(f"gzip -1 -c {TH.HOST_ROOT}/cache/jarvis.db"), stdout=subprocess.PIPE)
    except OSError as e:   # e.g. ssh itself not on the PATH the scheduled task gets
        tmp.unlink(missing_ok=True)
        print(f"MIRROR FAILED — could not start the database transfer ({e}); the previous mirror stays in place")
        return 1
    # A failure DURING the transfer (laptop disk full, the .tmp locked by antivirus) is a different
    # problem from ssh not starting: say which, and never leave the ssh child running (2026-11-13
    # review: the old handler blamed the PATH and left ssh orphaned on every hourly run).
    # Any other error (a zlib/Runtime error out of the unpacker, Ctrl+C) still reaps ssh: the
    # finally kills a child that has not exited (2026-11-13 follow-up R4).
    try:
        with open(tmp, "wb") as fh:
            unpacked_ok = gunzip_stream(p1.stdout, fh)
        p1.stdout.close()
        p1.wait()
    except Exception as e:
        tmp.unlink(missing_ok=True)
        if isinstance(e, OSError):
            print(f"MIRROR FAILED — the database transfer broke off while writing on this laptop ({e}; "
                  f"is the disk full?); the previous mirror stays in place")
        else:
            print(f"MIRROR FAILED — the database transfer failed unexpectedly ({type(e).__name__}: {e}); "
                  f"the previous mirror stays in place")
        return 1
    finally:
        if p1.returncode is None:   # still running: never leave ssh orphaned
            with contextlib.suppress(Exception):
                p1.kill()
            with contextlib.suppress(Exception):
                p1.stdout.close()
            with contextlib.suppress(Exception):
                p1.wait(timeout=10)
    if p1.returncode != 0 or not unpacked_ok or tmp.stat().st_size < 1_000_000:
        tmp.unlink(missing_ok=True)
        print("MIRROR FAILED — database transfer incomplete; the previous mirror stays in place")
        return 1
    # Windows refuses to replace a file another process has open (a running skill, the verifier,
    # an open sqlite handle). Retry briefly; if it still will not move, keep the old database, still
    # copy the small files below, and say so — the next hourly pull swaps it in.
    db_swapped = False
    for attempt in range(6):
        try:
            os.replace(tmp, TH.DB)
            db_swapped = True
            break
        except PermissionError:
            time.sleep(2)
    if not db_swapped:
        tmp.unlink(missing_ok=True)
        print("database is in use here (another Jarvis process has it open) — keeping the previous database; calls/outputs still refreshed below; retry: ! python mirror_from_droplet.py --force")
    # 2. cache json + outputs + log (one scp each group; a missing file on the host is not fatal)
    def scp_down(remote_paths: list[str], local_dir: Path):
        cmd = ["scp", "-q", "-i", str(TH.HOST_KEY), "-o", "BatchMode=yes"] + [f"{TH.HOST_SSH}:{p}" for p in remote_paths] + [str(local_dir) + "/"]
        return _run(cmd)
    # Ask the host which of the wanted files exist, copy only those, and name the important absentees.
    wanted = [f"cache/{f}" for f in CACHE_FILES] + [f"output/{f}" for f in OUTPUT_GLOBS] + ["logs/daily_run.log"]
    r = _run(TH.ssh_cmd(f"cd {TH.HOST_ROOT} && ls -1 {' '.join(wanted)} output/market_brief_*.txt 2>/dev/null"), timeout=60)
    present = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    absent = [w for w in wanted if w not in present]
    missing = [w for w in absent if w in ("cache/verdicts.json", "cache/portfolio.json", "output/jarvis_dashboard.html")]
    for sub in ("cache", "output", "logs"):
        group = [p for p in present if p.startswith(sub + "/")]
        if group:
            r = scp_down([f"{TH.HOST_ROOT}/{p}" for p in group], ROOT / sub)
            if r.returncode != 0:
                missing.append(f"{sub}/ (scp error)")
    if not db_swapped:
        return 1
    # 3. the marker — this is what turns the laptop into a viewer
    TH.MIRROR_MARK.write_text(json.dumps({
        "host": TH.HOST_SSH, "root": TH.HOST_ROOT,
        "pulled_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host_dashboard_mtime": remote_mtime,
        "host_dashboard_at": datetime.fromtimestamp(remote_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host_last_refresh_line": last_line,
    }, indent=1), encoding="utf-8")
    secs = int(time.time() - t0)
    print(f"mirrored from {TH.HOST_SSH} in {secs}s — host dashboard built "
          f"{datetime.fromtimestamp(remote_mtime).strftime('%Y-%m-%d %H:%M')} local"
          + (f" (WARNING: {', '.join(missing)} did not copy)" if missing else ""))
    print(f"  host's last refresh line: {last_line[:140]}")
    return 0


if __name__ == "__main__":
    sys.exit(pull(force="--force" in sys.argv))
