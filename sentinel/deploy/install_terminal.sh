#!/usr/bin/env bash
# Install (or re-install after a git pull) the Jarvis Terminal units on the droplet.
# Run ON the droplet:  cd /opt/jarvis-sentinel && sudo bash sentinel/deploy/install_terminal.sh
# Idempotent: copies the unit files, reloads systemd, enables the timers + web server, prints state.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
chmod +x run_daily.sh inbox_tick.sh rebuild_after_apply.sh
mkdir -p logs output cache
chown jarvis:jarvis logs output cache 2>/dev/null || true
for u in jarvis-terminal-refresh.service jarvis-terminal-refresh.timer \
         jarvis-terminal-inbox.service jarvis-terminal-inbox.timer \
         jarvis-terminal-web.service jarvis-terminal-api.service; do
  install -m 644 "sentinel/deploy/$u" "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now jarvis-terminal-refresh.timer jarvis-terminal-inbox.timer jarvis-terminal-web.service jarvis-terminal-api.service
systemctl restart jarvis-terminal-web.service jarvis-terminal-api.service
echo "--- timers"
systemctl list-timers --no-pager 'jarvis-terminal-*'
echo "--- web"
systemctl is-active jarvis-terminal-web.service
curl -s -o /dev/null -w "http://127.0.0.1:8787/health -> %{http_code}\n" http://127.0.0.1:8787/health || true
