#!/usr/bin/env bash
# Started by terminal_api.py after a direct apply (a call, a themes merge, a re-synced book).
# Rebuilds what a viewer sees — dashboard, phone edition, phone card, scrubbed snapshot — and loops
# while new applies keep arriving (cache/.rebuild_dirty), so ten calls in a row cost one or two
# rebuilds, not ten. Single instance via cache/.rebuild_lock.
set -u
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY="${JARVIS_PY:-$PWD/venv/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3)"
LOCK=cache/.rebuild_lock
DIRTY=cache/.rebuild_dirty
LOG=logs/rebuild.log
mkdir -p logs cache
if [ -e "$LOCK" ] && [ "$(( $(date +%s) - $(stat -c %Y "$LOCK") ))" -lt 1800 ]; then
  exit 0
fi
touch "$LOCK"
trap 'rm -f "$LOCK"' EXIT
n=0
while [ -e "$DIRTY" ] && [ $n -lt 10 ]; do
  rm -f "$DIRTY"
  n=$((n+1))
  echo "[$(date -u +%FT%TZ)] rebuild #$n after direct apply" >> "$LOG"
  "$PY" build_dashboard.py  >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] build_dashboard failed" >> "$LOG"
  "$PY" mobile_dashboard.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] mobile_dashboard failed" >> "$LOG"
  "$PY" phone_card.py       >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] phone_card failed" >> "$LOG"
  "$PY" publish_terminal.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] publish failed" >> "$LOG"
done
exit 0
