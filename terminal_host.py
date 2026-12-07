"""
terminal_host.py — where does the terminal live, and what is THIS machine?

2026-09-05: the terminal moved to the DigitalOcean droplet (always on). Every other machine is a
viewer:
  HOST    the droplet — holds cache/jarvis.db and refreshes it on a timer. Writes happen here.
  MIRROR  the laptop — a copy of the host's cache/ + output/ pulled by mirror_from_droplet.py
          (cache/MIRROR_OF.json marks it). Reads are local and identical to the host; WRITES
          (calls, themes, a book re-sync) go to the host — queued on a phone/* branch or sent over
          ssh — never into the mirror, which the next pull would overwrite.
  PHONE   a Claude cloud session — no cache/ at all; reads the terminal-data branch, queues writes.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "cache" / "jarvis.db"
MIRROR_MARK = ROOT / "cache" / "MIRROR_OF.json"

HOST_SSH = os.environ.get("JARVIS_HOST_SSH", "user@your-droplet")
HOST_ROOT = os.environ.get("JARVIS_HOST_ROOT", "/opt/jarvis-sentinel")
HOST_KEY = Path(os.environ.get("JARVIS_HOST_KEY", str(Path.home() / ".ssh" / "your_key")))
HOST_PY = f"{HOST_ROOT}/venv/bin/python3"


def is_mirror() -> bool:
    # JARVIS_FORCE_ROLE=HOST exists for scratch_verify_phone.py only: it must exercise the host's
    # publish/apply code paths on the laptop, which is a mirror. Never set it in a real shell.
    if os.environ.get("JARVIS_FORCE_ROLE", "").upper() == "HOST":
        return False
    return MIRROR_MARK.exists()


def role() -> str:
    """HOST | MIRROR | PHONE."""
    if is_mirror():
        return "MIRROR"
    if DB.exists():
        return "HOST"
    return "PHONE"


def mirror_info() -> dict:
    try:
        return json.loads(MIRROR_MARK.read_text(encoding="utf-8"))
    except Exception:
        return {}


def mirror_age_hours() -> float | None:
    at = mirror_info().get("pulled_at")
    if not at:
        return None
    try:
        t = datetime.fromisoformat(at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600
    except Exception:
        return None


def can_ssh_host() -> bool:
    return HOST_KEY.exists()


def ssh_cmd(remote_cmd: str) -> list[str]:
    return ["ssh", "-i", str(HOST_KEY), "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", HOST_SSH, remote_cmd]


def scp_cmd(local: str, remote_rel: str) -> list[str]:
    return ["scp", "-q", "-i", str(HOST_KEY), "-o", "BatchMode=yes", local, f"{HOST_SSH}:{HOST_ROOT}/{remote_rel}"]


WRITE_REFUSAL = ("NOT RECORDED HERE — this machine is a MIRROR of the terminal (cache/MIRROR_OF.json); "
                 "writes go to the host so the next pull cannot erase them.")
