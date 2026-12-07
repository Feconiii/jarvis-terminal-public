#!/usr/bin/env bash
# Every 15 minutes on the droplet (sentinel/deploy/jarvis-terminal-inbox.timer): apply any call
# queued from the phone or the laptop, and if something was applied or refused, rebuild the
# dashboard and republish the phone snapshot so the receipt is visible within minutes instead of
# at the next refresh. Quiet when nothing is queued (one git fetch, no rebuild).
set -u
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY="${JARVIS_PY:-$PWD/venv/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3)"
mkdir -p logs
LOG=logs/inbox_tick.log
OUT="$("$PY" inbox_apply.py 2>&1)"
RC=$?
if [ $RC -ne 0 ]; then
  echo "[$(date -u +%FT%TZ)] inbox_apply exited $RC: $(echo "$OUT" | tail -1)" >> "$LOG"
  exit $RC
fi
if echo "$OUT" | grep -qE "^\s+(applied|refused)\s"; then
  echo "[$(date -u +%FT%TZ)] $(echo "$OUT" | grep -E '^\s+(applied|refused)\s' | tr -s ' ' | tr '\n' ';')" >> "$LOG"
  "$PY" build_dashboard.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] build_dashboard failed after inbox" >> "$LOG"
  "$PY" mobile_dashboard.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] mobile_dashboard failed after inbox" >> "$LOG"
  "$PY" phone_card.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] phone_card failed after inbox" >> "$LOG"
  "$PY" publish_terminal.py >> "$LOG" 2>&1 || echo "[$(date -u +%FT%TZ)] publish failed after inbox" >> "$LOG"
fi
exit 0
