"""Git data channel — the droplet's snapshot + event queue, published to a branch the scheduled
cloud agents can actually READ.

WHY THIS EXISTS (2026-08-15). The snapshot used to be broadcast to a silent ntfy topic
(`{topic}-data`). Three independent things were wrong with that, and all three failed silently:

  1. **ntfy caps a message at 4,096 bytes** and converts anything larger into a FILE ATTACHMENT,
     replacing the body with the literal string "You received a file: attachment.json". The
     snapshot had grown to **4,393 bytes** as signals/sectors/cross-asset were added — over by 297.
  2. **ntfy is a notification bus, not a store.** Messages age out in ~12h and attachments sooner:
     the 2026-08-14 snapshot's attachment had already expired by the next morning. A routine that
     fires at the wrong moment reads nothing at all.
  3. **The cloud-routine sandbox has NO OUTBOUND CURL** (diagnosed 2026-07-23 — it is the entire
     reason briefs are DELIVERED over git). A channel the agent cannot reach to *send* is not one
     it can be trusted to reach to *read*.

Net effect: every evening brief since the snapshot crossed 4KB said "Sentinel: No snapshot (feed
empty). No tactical read tonight." The brain was never reading the eye. It never faked a reading —
the honesty layer held exactly as designed — but it was blind, and the declaration went unnoticed
for weeks because nothing was watching for it. Hence `stale_publish()` at the bottom of this file.

THE FIX is to stop inventing a transport and reuse the one already PROVEN in that exact sandbox:
git. The routine has written briefs to `sentinel-outbox` from inside the sandbox every weekday for
three weeks. So the droplet writes the other direction.

    droplet  --push-->  sentinel-data    --fetch-->  scheduled Claude
    droplet  <--pull--  sentinel-outbox  <--push--   scheduled Claude   (already worked)

No size cap, nothing expires, and every publish is a commit — so "what did Claude actually see
when it wrote that brief" stays answerable forever instead of for twelve hours.

SAFETY — this NEVER touches the droplet's checked-out working tree. The commit is built with git
plumbing against a TEMPORARY index (`GIT_INDEX_FILE`): no checkout, no branch switch, no staged
state, nothing written inside the repo. That is deliberate and load-bearing. A tracked file the
droplet wrote is precisely what pinned it at 2026-07-25 for two weeks ("commit your changes before
you merge"), and this module runs every cycle. It must be structurally incapable of repeating that.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import db

REPO = Path(__file__).resolve().parent.parent
BRANCH = "sentinel-data"

SNAPSHOT_PATH = "sentinel/data/snapshot.json"
EVENTS_PATH = "sentinel/data/events.json"
README_PATH = "sentinel/data/README.md"

# Git imposes no practical size limit, so this is a sanity rail rather than a transport cap: a
# payload this large means something is looping, not that the market got interesting. Logged as a
# health failure and published anyway (truncating the data to protect a number nobody set is how
# the ETF-scored-as-a-company class of bug happens).
SANE_BYTES = 256 * 1024

# Identity for the data commits. Set explicitly so this never depends on the droplet's git config
# being present — an unconfigured committer makes `commit-tree` fail, which would take the whole
# data channel down for a reason that has nothing to do with the data.
_IDENT = {
    "GIT_AUTHOR_NAME": "JarvisSentinel", "GIT_AUTHOR_EMAIL": "sentinel@jarvis",
    "GIT_COMMITTER_NAME": "JarvisSentinel", "GIT_COMMITTER_EMAIL": "sentinel@jarvis",
}

README = """# sentinel/data — the droplet's read of the world

Written by the droplet (`sentinel/datafeed.py`), read by the scheduled Claude routines.
**Do not edit by hand and do not merge this branch into `main`** — it is a data channel, not code.

- `snapshot.json` — the current technical read. Always carries `ts_utc`; check it before trusting
  anything else in the file. A stale snapshot is the one failure mode that matters here.
- `events.json` — the open work queue. Each entry is something that HAPPENED and is waiting for a
  research pass. Entries are removed once a brief cites their `id`.

Every field that could not be measured is `null`, never a plausible default. `null` means UNKNOWN.
It does not mean zero, and it does not mean calm.
"""


def _run(args: list[str], *, env: dict | None = None, stdin: bytes | None = None,
         timeout: int = 60) -> subprocess.CompletedProcess:
    e = os.environ.copy()
    e.update(_IDENT)
    if env:
        e.update(env)
    return subprocess.run(args, cwd=REPO, input=stdin, capture_output=True, env=e, timeout=timeout)


def _blob(content: bytes) -> str:
    r = _run(["git", "hash-object", "-w", "--stdin"], stdin=content)
    if r.returncode != 0:
        raise RuntimeError(f"hash-object: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout.decode().strip()


def _parent() -> str | None:
    """Tip of the remote data branch, or None the first time it is published. Fetched fresh —
    the droplet is the only writer, but reading our own last state from the remote (rather than a
    local ref that a `git gc` or a re-clone could lose) keeps the history chain unbroken."""
    _run(["git", "fetch", "--quiet", "origin", f"{BRANCH}:refs/remotes/origin/{BRANCH}"], timeout=90)
    r = _run(["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{BRANCH}"])
    sha = r.stdout.decode().strip()
    return sha or None


def publish(conn, snapshot: dict, events: list[dict], *, message: str = "") -> str | None:
    """Commit snapshot+events to the data branch and push. Returns the commit sha on success,
    None on failure. NEVER raises into the collector loop — a data-channel problem must not take
    down the eye. Failures are logged to `health` under 'datafeed' and are visible to the runbook's
    health one-liner.
    """
    try:
        snap_b = json.dumps(snapshot, indent=1, sort_keys=True, default=str).encode("utf-8")
        evt_b = json.dumps(events, indent=1, sort_keys=True, default=str).encode("utf-8")
        total = len(snap_b) + len(evt_b)
        if total > SANE_BYTES:
            # Published anyway — see SANE_BYTES. The point is that it can never again be
            # silently reshaped by the transport without a health row saying so.
            db.log_health(conn, "datafeed", False, 0,
                          f"payload {total}B exceeds sane {SANE_BYTES}B — published, investigate")

        files = {SNAPSHOT_PATH: snap_b, EVENTS_PATH: evt_b, README_PATH: README.encode("utf-8")}
        blobs = {p: _blob(c) for p, c in files.items()}

        with tempfile.TemporaryDirectory() as td:
            env = {"GIT_INDEX_FILE": str(Path(td) / "index")}
            for path, sha in blobs.items():
                r = _run(["git", "update-index", "--add", "--cacheinfo",
                          f"100644,{sha},{path}"], env=env)
                if r.returncode != 0:
                    raise RuntimeError(f"update-index: {r.stderr.decode('utf-8','replace').strip()}")
            r = _run(["git", "write-tree"], env=env)
            if r.returncode != 0:
                raise RuntimeError(f"write-tree: {r.stderr.decode('utf-8','replace').strip()}")
            tree = r.stdout.decode().strip()

        parent = _parent()
        # Nothing changed since the last publish → don't manufacture a commit. Keeps the audit
        # trail meaningful (every commit is a real change) and the branch small on quiet nights.
        if parent:
            r = _run(["git", "rev-parse", f"{parent}^{{tree}}"])
            if r.returncode == 0 and r.stdout.decode().strip() == tree:
                return None

        msg = message or f"snapshot {snapshot.get('ts_utc', '?')}"
        args = ["git", "commit-tree", tree, "-m", msg]
        if parent:
            args += ["-p", parent]
        r = _run(args)
        if r.returncode != 0:
            raise RuntimeError(f"commit-tree: {r.stderr.decode('utf-8','replace').strip()}")
        commit = r.stdout.decode().strip()

        r = _run(["git", "push", "--quiet", "origin", f"{commit}:refs/heads/{BRANCH}"], timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"push: {r.stderr.decode('utf-8','replace').strip()}")

        db.log_health(conn, "datafeed", True, 0,
                      f"{commit[:8]} · snapshot {len(snap_b)}B · {len(events)} open event(s)")
        return commit
    except Exception as e:
        db.log_health(conn, "datafeed", False, 0, f"{type(e).__name__}: {e}")
        return None


def compact(snapshot: dict) -> dict:
    """A <4KB version of the snapshot for the ntfy data channel, which stays alive as a redundant
    path. Drops the per-signal `detail` prose and the long context arrays — the parts that pushed
    the full payload over ntfy's cap in the first place. Git carries the full read; this exists
    only so a total git failure still leaves the agents something.
    """
    return {
        "ts_utc": snapshot.get("ts_utc"),
        "state": snapshot.get("state"),
        "tactical": snapshot.get("tactical"),
        "fragility": snapshot.get("fragility"),
        "healing": snapshot.get("healing"),
        "portfolio_fresh": snapshot.get("portfolio_fresh"),
        "stale_feeds": sorted((snapshot.get("stale_feeds") or {}).keys()),
        "open_events": snapshot.get("open_events"),
        "scores": {k: v.get("score") for k, v in (snapshot.get("signals") or {}).items()},
        "note": "compact fallback — full read is on the sentinel-data git branch",
    }


def stale_publish(conn, *, hours: int = 6) -> str | None:
    """Watchdog: has the data channel actually published recently?

    This is the check whose absence let a blind brain run for weeks. The failure was never that
    something crashed loudly — it was that the snapshot quietly stopped being readable and the only
    evidence was one line inside a brief nobody was receiving. Returns a human sentence when the
    channel looks dead, else None. Market-hours-agnostic on purpose: the collector publishes on
    every cycle including the off-hours heartbeat, so a 6-hour gap is a real fault at any hour.
    """
    row = conn.execute(
        "SELECT ts_utc, detail FROM health WHERE component='datafeed' AND ok=1 "
        "ORDER BY ts_utc DESC LIMIT 1").fetchone()
    if not row:
        return "data channel has NEVER published — the cloud briefs are running blind"
    gap = conn.execute(
        "SELECT (julianday('now') - julianday(?)) * 24 h", (row["ts_utc"],)).fetchone()["h"]
    if gap is not None and gap > hours:
        return (f"data channel last published {gap:.0f}h ago ({row['ts_utc']}) — "
                f"the cloud briefs are running blind")
    return None
