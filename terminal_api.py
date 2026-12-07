"""
terminal_api.py — the terminal host's direct line (2026-09-06). Runs on the droplet, port 8788,
published to the internet by Tailscale Funnel on https://your-host.your-tailnet.ts.net (port 443).
(2026-09-07: it was :8443 for a day. The Claude cloud sandbox's egress proxy passes only port 443 —
a CONNECT to any host on 8443 was reset mid-handshake — so the API took 443 and the tailnet-only
dashboard moved to https://your-host.your-tailnet.ts.net:8443; http://jarvis / :80 is unchanged.)

WHY. Reads went through a git branch and writes through phone/* branches applied every 15 min.
The owner wanted speed: a phone session should see the terminal and record a call in one round trip.
This is that round trip. The git path stays as the fallback (a tunnel can be down; GitHub rarely is).

    python terminal_api.py            # serve (systemd: sentinel/deploy/jarvis-terminal-api.service)
    python terminal_api.py token      # print the bearer token (create it if missing) — cache/api_token.txt

Endpoints (all need `Authorization: Bearer <token>` except /api/health):
    GET  /api/health     {"ok":true, "dashboard_age_s":…}     (unauthenticated liveness, no data)
    GET  /api/snapshot   the scrubbed snapshot (output/terminal_snapshot.json — same bytes as the branch)
    GET  /api/book       the full book (cache/portfolio.json — dollars; this channel is authenticated + TLS)
    GET  /api/receipts   the last receipts (what was applied/refused, when)
    POST /api/intent     {"kind":"verdict_set"|"themes_merge"|"book"|"book_sealed", …}  → applied at once
                         through the SAME code as inbox_apply (verdicts.set_verdict, themes_lib.merge,
                         book_courier.install_book); the receipt is recorded in cache/inbox_applied.json;
                         a background rebuild (dashboard → phone edition → phone card → snapshot)
                         follows within a minute. Response: {"result":"applied"|"refused","detail":…}

Security posture: one 32-byte random token, constant-time compared; 401 on anything else with no
detail; bodies capped at 2 MB; nothing here can place an order (the host has no broker access);
Funnel terminates TLS with a Let's Encrypt cert. Rotate the token by deleting cache/api_token.txt,
restarting, and updating the cloud environment's JARVIS_API_TOKEN.
"""
from __future__ import annotations

import gzip
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "output"
TOKEN_FILE = ROOT / "cache" / "api_token.txt"
DASHBOARD_URL = os.environ.get("JARVIS_DASHBOARD_URL", "https://your-host.your-tailnet.ts.net:8443/")
STATE = ROOT / "cache" / "inbox_applied.json"
DIRTY = ROOT / "cache" / ".rebuild_dirty"
LOCK = ROOT / "cache" / ".rebuild_lock"
HOST = os.environ.get("JARVIS_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("JARVIS_API_PORT", "8788"))
MAX_BODY = 2 * 1024 * 1024


def load_token(create: bool = False) -> str | None:
    try:
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    except OSError:
        pass
    if not create:
        return None
    t = secrets.token_urlsafe(32)
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(t + "\n", encoding="utf-8")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return t


TOKEN = None  # set in main()


def _state() -> dict:
    try:
        if STATE.exists():
            return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"applied": {}, "receipts": []}


def _save(st: dict):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    st["receipts"] = st.get("receipts", [])[-60:]
    STATE.write_text(json.dumps(st, indent=1), encoding="utf-8")


def apply_intent(it: dict) -> tuple[str, str]:
    """Same outcomes as inbox_apply.apply_one, plus the plain 'book' kind."""
    kind = it.get("kind")
    if kind == "book":
        import book_courier as BC
        return BC.install_book(it.get("book") or {})
    import inbox_apply as IA
    return IA.apply_one(it)


def kick_rebuild():
    """Mark dirty and start the rebuild loop unless one is already running (it re-checks the flag)."""
    DIRTY.touch()
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 1800:
        return
    script = ROOT / "rebuild_after_apply.sh"
    subprocess.Popen(["/bin/bash", str(script)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


class H(BaseHTTPRequestHandler):
    server_version = "JarvisTerminalAPI/1"
    protocol_version = "HTTP/1.1"

    def _send(self, obj, code: int = 200, cache: str = "no-store"):
        body = json.dumps(obj, default=str).encode("utf-8")
        enc = None
        if len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body, enc = gzip.compress(body, 6), "gzip"
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Robots-Tag", "noindex")
        if enc:
            self.send_header("Content-Encoding", enc)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _authed(self) -> bool:
        h = self.headers.get("Authorization") or ""
        if not h.startswith("Bearer ") or not TOKEN:
            return False
        return hmac.compare_digest(h[7:].strip(), TOKEN)

    def _deny(self):
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self):
        path = re.sub(r"\?.*$", "", self.path).rstrip("/")
        if path == "":
            # A browser landing on the public host (his old https bookmark) is sent to the dashboard's
            # tailnet-only address. Reveals nothing: the hostname is already public through Funnel.
            self.send_response(302)
            self.send_header("Location", DASHBOARD_URL)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path == "/api/health":
            d = OUT / "jarvis_dashboard.html"
            return self._send({"ok": True, "dashboard_age_s": int(time.time() - d.stat().st_mtime) if d.exists() else None,
                               "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        if not self._authed():
            return self._deny()
        if path == "/api/snapshot":
            p = OUT / "terminal_snapshot.json"
            if not p.exists():
                return self._send({"error": "no snapshot built yet"}, 404)
            try:
                return self._send(json.loads(p.read_text(encoding="utf-8")))
            except Exception as e:
                return self._send({"error": f"snapshot unreadable: {e}"}, 500)
        if path == "/api/book":
            p = ROOT / "cache" / "portfolio.json"
            if not p.exists():
                return self._send({"error": "no book on the host"}, 404)
            return self._send(json.loads(p.read_text(encoding="utf-8")))
        if path == "/api/receipts":
            return self._send({"receipts": _state().get("receipts", [])[-20:]})
        return self._send({"error": "not found"}, 404)

    def do_POST(self):
        path = re.sub(r"\?.*$", "", self.path).rstrip("/")
        if not self._authed():
            return self._deny()
        if path != "/api/intent":
            return self._send({"error": "not found"}, 404)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > MAX_BODY:
            return self._send({"error": "body missing or too large"}, 400)
        try:
            it = json.loads(self.rfile.read(n).decode("utf-8"))
            assert isinstance(it, dict) and it.get("kind")
        except Exception:
            return self._send({"error": "body must be a JSON intent with a kind"}, 400)
        iid = it.get("id") or secrets.token_hex(6)
        it["id"] = iid
        it.setdefault("ts_utc", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        it.setdefault("source", "jarvis-direct")
        st = _state()
        if iid in st.get("applied", {}):
            prev = st["applied"][iid]
            return self._send({"result": prev.get("result"), "detail": f"already {prev.get('result')} on {prev.get('at')}", "id": iid, "duplicate": True})
        try:
            result, detail = apply_intent(it)
        except Exception as e:
            return self._send({"error": f"apply crashed: {type(e).__name__}: {str(e)[:200]}"}, 500)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec = {"id": iid, "at": now, "result": result, "detail": detail, "ticker": it.get("ticker"), "kind": it.get("kind"),
               "call": it.get("call"), "ts_utc": it.get("ts_utc"), "branch": "direct"}
        st.setdefault("applied", {})[iid] = {"result": result, "at": now}
        st.setdefault("receipts", []).append(rec)
        _save(st)
        if result == "applied":
            try:
                kick_rebuild()
            except Exception:
                pass
        return self._send({"result": result, "detail": detail, "id": iid, "at": now})

    def log_message(self, fmt, *args):
        sys.stdout.write("%s %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()


def main():
    global TOKEN
    if len(sys.argv) > 1 and sys.argv[1] == "token":
        print(load_token(create=True))
        return 0
    TOKEN = load_token(create=True)
    srv = ThreadingHTTPServer((HOST, PORT), H)
    print(f"terminal_api: http://{HOST}:{PORT}  (/api/health /api/snapshot /api/book /api/receipts POST /api/intent)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
