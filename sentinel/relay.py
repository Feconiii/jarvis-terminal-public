"""Brief relay — the delivery bridge for cloud briefs. The cloud routine (which can research with
Opus + read live Robinhood + read the droplet's technical snapshot, but CANNOT curl out of its
sandbox) writes its finished brief to the `sentinel-outbox` branch of the repo. The droplet — which
CAN reach ntfy — pulls that branch, and pushes any NEW brief to the owner's phone. Runs from the main
loop every cycle; cheap (a shallow fetch + a file read).

Dedup: the last-delivered brief's hash is kept in runtime; a brief is pushed once, never re-sent.
Solves the 2026-07-23 finding that the CCR sandbox has no outbound curl."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from . import alert

REPO = Path(__file__).resolve().parent.parent
OUTBOX_BRANCH = "sentinel-outbox"
OUTBOX_FILE = "sentinel/outbox/brief.json"   # cloud writes {title, body, kind} here


def _state_path(runtime_dir: str | Path) -> Path:
    return Path(runtime_dir) / "relay_state.json"


def _git(*args, timeout=60):
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, timeout=timeout)


def check_and_deliver(conn, cfg: dict) -> str | None:
    """Fetch the outbox branch, read the latest brief, push it to ntfy if unseen. Returns a
    status string when it delivers (for logging), else None. Never raises into the main loop."""
    runtime = cfg["runtime_dir"]
    try:
        f = _git("fetch", "origin", OUTBOX_BRANCH, "--depth", "1")
        if f.returncode != 0:
            return None                      # branch may not exist yet — silent, not an error
        show = _git("show", f"origin/{OUTBOX_BRANCH}:{OUTBOX_FILE}")
        if show.returncode != 0 or not show.stdout.strip():
            return None
        brief = json.loads(show.stdout)
        title = brief.get("title", "Jarvis brief")
        body = brief.get("body", "")
        if not body:
            return None
        h = hashlib.sha256((title + body).encode("utf-8")).hexdigest()[:16]
        sp = _state_path(runtime)
        seen = {}
        if sp.exists():
            try:
                seen = json.loads(sp.read_text(encoding="utf-8"))
            except Exception:
                seen = {}
        if seen.get("last_hash") == h:
            return None                      # already delivered this exact brief
        # deliver via the droplet's working ntfy path
        tag = "sunrise" if "pre-market" in title.lower() else ("night_with_stars" if "post-close" in title.lower() else "newspaper")
        if not alert.push_enabled(cfg):
            return None                      # alerts off: nothing could go out, nothing to log
        ok = alert.send_system(conn, cfg, title, body, "default", tag)
        if not ok:
            # Remember the brief as delivered only once it IS: saving the hash first meant one
            # failed push lost the brief for good (2026-11-13 review, M3). Next cycle retries;
            # the blind-brief streak is not advanced by a retry of the same brief.
            from . import db
            db.log_health(conn, "brief_relay", False, 0, "ntfy push failed - retrying next cycle")
            return f"relayed '{title}' -> FAILED (retrying next cycle)"
        seen["last_hash"] = h
        seen["last_delivered"] = alert.db.utcnow() if hasattr(alert, "db") else ""

        # CLOSE THE LOOP. A brief that cites an event_id has researched it; drop it from the queue
        # so tomorrow's routine picks up the NEXT thing instead of re-researching this one.
        extra = ""
        eid = brief.get("event_id")
        if ok and eid:
            try:
                from . import events as EV
                q = EV.load(runtime)
                if EV.close(q, eid, now=alert.db.utcnow()):
                    EV.save(runtime, q)
                    extra = f" · closed {eid}"
            except Exception:
                pass

        # BLIND-BRIEF WATCHDOG. `data_sha` is the routine's receipt that it actually read the
        # snapshot. Its absence is the exact failure that ran undetected from late July to
        # 2026-08-15: the briefs kept arriving, kept honestly saying "no snapshot (feed empty)",
        # and nobody noticed the brain was blind. Two in a row is now an alert, because the whole
        # lesson of that episode is that a system declaring its own blindness into a void is
        # indistinguishable from one that is fine.
        blind = 0 if brief.get("data_sha") else int(seen.get("blind_streak", 0)) + 1
        seen["blind_streak"] = blind
        sp.write_text(json.dumps(seen), encoding="utf-8")
        if ok and blind == 2:
            alert.send_system(
                conn, cfg, "Sentinel: briefs are running blind",
                "The last 2 briefs were written WITHOUT reading Sentinel's data — they cited no "
                "snapshot. The research is still real (web + your live positions) but there is no "
                "tactical read behind it.\n\nThis is the failure that hid for three weeks in "
                "July-August. Check the sentinel-data branch is publishing:\n"
                "  git log -1 origin/sentinel-data",
                "high", "warning")

        from . import db
        db.log_health(conn, "brief_relay", ok, 0,
                      (f"delivered '{title}'{extra}" +
                       (f" · BLIND x{blind}" if blind else "")) if ok else "ntfy push failed")
        return f"relayed '{title}' -> {'delivered' if ok else 'FAILED'}{extra}"
    except Exception as e:
        try:
            from . import db
            db.log_health(conn, "brief_relay", False, 0, f"{type(e).__name__}: {e}")
        except Exception:
            pass
        return None
