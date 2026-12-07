"""
terminal_web.py — serve the terminal's pages on the droplet, to the owner's devices only.

Binds 127.0.0.1 only. Tailscale Serve puts it on his private network
(`tailscale serve --bg --http=80 http://127.0.0.1:8787`, and `--https=443` once HTTPS is enabled on
the tailnet); nothing here is reachable from the public internet. Stdlib only, no dependencies.

    /          the dashboard — phones get the PHONE EDITION (output/jarvis_dashboard_mobile.html,
               built by mobile_dashboard.py), everything else the desktop file. Dollars included;
               private network only.
    /m         the phone edition, always      /desktop   the desktop file, always
    /phone     the one-page phone card (output/jarvis_phone.html)
    /brief     the latest market brief text
    /status    what refreshed when — the last lines of the refresh log + the publish receipt
    /health    JSON: dashboard age, last refresh outcome (for scripts)
    /apple-touch-icon.png · /manifest.webmanifest   the home-screen "app" identity

Speed (2026-09-06): responses are gzip-compressed when the client accepts it (the 800 KB
dashboard travels as ~200 KB), carry an ETag + Last-Modified so a reload that finds nothing new
costs one small 304, and are otherwise no-store so the phone never shows yesterday's file from
its own cache.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import struct
import sys
import time
import zlib
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
LOG = ROOT / "logs" / "daily_run.log"
HOST = os.environ.get("JARVIS_WEB_HOST", "127.0.0.1")
PORT = int(os.environ.get("JARVIS_WEB_PORT", "8787"))
MOBILE_UA = re.compile(r"iPhone|iPod|Android.*Mobile|Mobile Safari|Windows Phone", re.I)


def _age(p: Path) -> str:
    if not p.exists():
        return "missing"
    s = int(time.time() - p.stat().st_mtime)
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s / 3600:.1f} h"
    return f"{s / 86400:.1f} d"


def _latest_brief() -> Path | None:
    briefs = sorted(OUT.glob("market_brief_*.txt"))
    return briefs[-1] if briefs else None


def _log_tail(n: int = 25) -> str:
    if not LOG.exists():
        return "(no refresh log yet)"
    lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:])


def _last_outcome() -> str:
    if not LOG.exists():
        return "never ran"
    for line in reversed(LOG.read_text(encoding="utf-8", errors="replace").splitlines()):
        if "FINISHED WITH PROBLEMS" in line or " OK - " in line:
            return line.strip()
    return "unknown"


# ── home-screen icon: a 180×180 PNG drawn with the stdlib (no Pillow on the droplet) ──
def _icon_png(size: int = 180) -> bytes:
    bg, fg, glow = (10, 14, 21), (52, 210, 232), (27, 143, 163)
    # block-letter J on a 7×9 grid
    grid = ["..#####", "....#..", "....#..", "....#..", "....#..", "....#..", "#...#..", "#...#..", ".###..."]
    cell = size // 11
    ox, oy = (size - 7 * cell) // 2, (size - 9 * cell) // 2
    rows = []
    for y in range(size):
        row = bytearray(b"\x00")
        for x in range(size):
            gx, gy = (x - ox) // cell, (y - oy) // cell
            on = 0 <= gx < 7 and 0 <= gy < 9 and grid[gy][gx] == "#"
            # soft vignette so it does not look like a flat swatch
            d = ((x - size / 2) ** 2 + (y - size / 2) ** 2) ** 0.5 / (size / 2)
            c = fg if on else tuple(int(b + (g - b) * max(0.0, 0.18 - d * 0.18)) for b, g in zip(bg, glow))
            row += bytes(c)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


ICON = _icon_png()
def _manifest(name: str, short: str, start: str) -> bytes:
    return json.dumps({"name": name, "short_name": short, "start_url": start, "scope": "/",
                       "display": "standalone", "background_color": "#05080d", "theme_color": "#05080d",
                       "orientation": "portrait",
                       "icons": [{"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png",
                                  "purpose": "any maskable"}]}).encode()


MANIFEST = _manifest("Jarvis Terminal", "Jarvis", "/")
# The one-page view is its own installable app: added from /phone, the icon must reopen /phone.
MANIFEST_PHONE = _manifest("Jarvis Phone", "Jarvis", "/phone")


class H(BaseHTTPRequestHandler):
    server_version = "JarvisTerminal/2"
    protocol_version = "HTTP/1.1"

    def _send(self, body: bytes, ctype: str, code: int = 200, cache: str = "no-store, max-age=0", etag: str | None = None,
              mtime: float | None = None):
        if etag and code == 200 and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        enc = None
        if len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "") and not ctype.startswith("image/"):
            body = gzip.compress(body, 6)
            enc = "gzip"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("Vary", "Accept-Encoding, User-Agent")
        if enc:
            self.send_header("Content-Encoding", enc)
        if etag:
            self.send_header("ETag", etag)
        if mtime:
            self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _file(self, p: Path, ctype: str):
        if not p.exists():
            return self._send(f"{p.name} has not been built yet — the refresh has not run on this host".encode(), "text/plain; charset=utf-8", 404)
        st = p.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        return self._send(p.read_bytes(), ctype, etag=etag, mtime=st.st_mtime)

    def _is_phone(self) -> bool:
        return bool(MOBILE_UA.search(self.headers.get("User-Agent") or ""))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = re.sub(r"\?.*$", "", self.path).rstrip("/") or "/"
        mobile = OUT / "jarvis_dashboard_mobile.html"
        desktop = OUT / "jarvis_dashboard.html"
        if path == "/":
            return self._file(mobile if (self._is_phone() and mobile.exists()) else desktop, "text/html; charset=utf-8")
        if path == "/m":
            return self._file(mobile if mobile.exists() else desktop, "text/html; charset=utf-8")
        if path == "/desktop":
            return self._file(desktop, "text/html; charset=utf-8")
        if path == "/phone":
            return self._file(OUT / "jarvis_phone.html", "text/html; charset=utf-8")
        if path == "/brief":
            b = _latest_brief()
            if not b:
                return self._send(b"no brief yet", "text/plain; charset=utf-8", 404)
            return self._file(b, "text/plain; charset=utf-8")
        if path == "/apple-touch-icon.png" or path.startswith("/apple-touch-icon"):
            return self._send(ICON, "image/png", cache="public, max-age=86400")
        if path == "/manifest.webmanifest":
            return self._send(MANIFEST, "application/manifest+json", cache="public, max-age=3600")
        if path == "/manifest-phone.webmanifest":
            return self._send(MANIFEST_PHONE, "application/manifest+json", cache="public, max-age=3600")
        if path == "/status":
            import platform
            txt = (f"host: {platform.node()}\n"
                   f"dashboard built: {_age(desktop)} ago · phone edition: {_age(mobile)} ago\n"
                   f"phone page built: {_age(OUT / 'jarvis_phone.html')} ago\n"
                   f"last refresh: {_last_outcome()}\n\n--- refresh log (last 25 lines) ---\n{_log_tail()}\n")
            return self._send(txt.encode("utf-8"), "text/plain; charset=utf-8")
        if path == "/health":
            body = {"dashboard_age_s": int(time.time() - desktop.stat().st_mtime) if desktop.exists() else None,
                    "mobile_age_s": int(time.time() - mobile.stat().st_mtime) if mobile.exists() else None,
                    "last_refresh": _last_outcome(), "ok": desktop.exists() and (time.time() - desktop.stat().st_mtime) < 36 * 3600}
            return self._send(json.dumps(body).encode(), "application/json")
        if path == "/favicon.ico":
            return self._send(ICON, "image/png", cache="public, max-age=86400")
        return self._send(b"not found", "text/plain; charset=utf-8", 404)

    def log_message(self, fmt, *args):  # one line per request, to stdout (systemd journal)
        sys.stdout.write("%s %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()


def main():
    srv = ThreadingHTTPServer((HOST, PORT), H)
    print(f"terminal_web: serving {OUT} on http://{HOST}:{PORT}  (/ /m /desktop /phone /brief /status /health)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
