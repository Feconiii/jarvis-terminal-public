"""
terminal_api_client.py — talk to the terminal host directly (2026-09-06), from anywhere.

The droplet runs terminal_api.py behind Tailscale Funnel at JARVIS_API_URL (default
https://your-host.your-tailnet.ts.net, port 443). Every call needs the bearer token:
  - env JARVIS_API_TOKEN  (the Claude cloud environment's variable — the phone path), or
  - cache/api_token.txt   (the laptop mirror; copied from the host once; gitignored).
No token → not configured → callers fall back to the git branch / phone/* queue and say so.

Stdlib only. Short timeouts on purpose: a phone session must never hang on a sleeping tunnel —
it falls back within seconds.
"""
from __future__ import annotations

import gzip
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_URL = "https://your-host.your-tailnet.ts.net"   # port 443: the only port the cloud sandbox proxy passes
TOKEN_FILE = ROOT / "cache" / "api_token.txt"


def url() -> str:
    return os.environ.get("JARVIS_API_URL", DEFAULT_URL).rstrip("/")


def token() -> str | None:
    t = os.environ.get("JARVIS_API_TOKEN", "").strip()
    if t:
        return t
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        return t or None
    except OSError:
        return None


def configured() -> bool:
    return bool(token()) and os.environ.get("JARVIS_API_DISABLE", "") != "1"


def _call(method: str, path: str, body: dict | None = None, timeout: float = 8.0) -> tuple[int, dict | None, str]:
    """(status, json, error). status 0 = could not reach the host at all."""
    if not configured():
        return 0, None, "no API token here (JARVIS_API_TOKEN env or cache/api_token.txt)"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url() + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token()}")
    req.add_header("Accept", "application/json")
    req.add_header("Accept-Encoding", "gzip")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            try:
                return r.status, json.loads(raw.decode("utf-8")), ""
            except Exception as e:
                return r.status, None, f"bad JSON from host: {e}"
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
            if e.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            obj = None
        return e.code, obj, f"HTTP {e.code}" + (f": {obj.get('error')}" if isinstance(obj, dict) and obj.get("error") else "")
    except Exception as e:
        return 0, None, f"{type(e).__name__}: {str(e)[:120]}"


def get(path: str, timeout: float = 8.0):
    return _call("GET", path, None, timeout)


def post(path: str, body: dict, timeout: float = 20.0):
    return _call("POST", path, body, timeout)


def snapshot() -> tuple[dict | None, str]:
    """The scrubbed terminal snapshot straight from the host, or (None, why)."""
    st, obj, err = get("/api/snapshot", timeout=10.0)
    if st == 200 and isinstance(obj, dict) and obj.get("generated_utc"):
        return obj, f"droplet API (live, {url()})"
    return None, err or f"HTTP {st}"


def send_intent(intent: dict) -> tuple[str, str]:
    """('applied' | 'refused' | 'unreachable', detail). The host applies verdict_set / themes_merge /
    book intents immediately and rebuilds in the background."""
    st, obj, err = post("/api/intent", intent)
    if st == 200 and isinstance(obj, dict) and obj.get("result") in ("applied", "refused"):
        return obj["result"], str(obj.get("detail", ""))
    return "unreachable", err or f"HTTP {st}"
