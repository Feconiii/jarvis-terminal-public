#!/usr/bin/env bash
# Jarvis daily refresh — the droplet edition of run_daily.bat (2026-09-05).
#
# Runs on the DigitalOcean droplet under systemd (sentinel/deploy/jarvis-terminal-refresh.timer),
# weekdays after the close and Saturday morning with --full. Same steps, same order, same honesty
# rules as the laptop's .bat: every step is checked, the summary line states what ACTUALLY
# happened, and a failure exits non-zero so systemd records it.
#
#   ./run_daily.sh          # daily/incremental
#   ./run_daily.sh --full   # force every data step (the Saturday run)
set -u
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY="${JARVIS_PY:-$PWD/venv/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3)"
mkdir -p logs
LOG=logs/daily_run.log
FAILED=""
stamp() { date -u +"[%Y-%m-%d %H:%M:%S UTC]"; }

echo "$(stamp) Starting daily Jarvis refresh on $(hostname) ($*)..." >> "$LOG"

# Phone inbox: apply calls he made from his phone BEFORE the data refresh, so a stop set from
# the gym is watched by the level monitor (run_data step 10) tonight.
"$PY" inbox_apply.py >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: inbox_apply.py exited $? (phone calls stay queued)" >> "$LOG"; FAILED="$FAILED inbox"; }

"$PY" run_data.py "$@" >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: run_data.py exited $?" >> "$LOG"; FAILED="$FAILED run_data"; }

"$PY" run_scoring.py --no-ai >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: run_scoring.py exited $?" >> "$LOG"; FAILED="$FAILED run_scoring"; }

"$PY" build_dashboard.py >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: build_dashboard.py exited $?" >> "$LOG"; FAILED="$FAILED build_dashboard"; }

# Phone edition of the dashboard (2026-09-06): the desktop file post-processed for the iPhone.
"$PY" mobile_dashboard.py >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: mobile_dashboard.py exited $?" >> "$LOG"; FAILED="$FAILED mobile"; }

# Phone page + scrubbed snapshot (no dollars) to the terminal-data branch. Reads the dashboard's
# baked DATA, so it runs after build_dashboard.
"$PY" phone_card.py >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: phone_card.py exited $?" >> "$LOG"; FAILED="$FAILED phone_card"; }
"$PY" publish_terminal.py >> "$LOG" 2>&1 || { echo "$(stamp) ERROR: publish_terminal.py exited $? (phone snapshot NOT updated)" >> "$LOG"; FAILED="$FAILED publish"; }

# Independent verdict on the DATA, regardless of what the steps above claimed.
# Exit 1 = a feed is STALE: reported (and pushed) but the refresh itself did its job, so it does
# not fail the run. Exit 2 = a feed is BROKEN (empty), or the check itself crashed: that fails it.
STALE=""
"$PY" data_health.py --alert >> "$LOG" 2>&1
HC=$?
if [ "$HC" -eq 1 ]; then
  STALE=" (some feeds STALE - see the data health report above)"
  echo "$(stamp) WARNING: data_health: stale feeds (alert pushed); refresh not failed for it" >> "$LOG"
elif [ "$HC" -ne 0 ]; then
  echo "$(stamp) ERROR: data_health exited $HC (a feed is BROKEN or the check failed; alert pushed)" >> "$LOG"
  FAILED="$FAILED data_health"
fi

if [ -n "$FAILED" ]; then
  echo "$(stamp) FINISHED WITH PROBLEMS:$FAILED" >> "$LOG"
  exit 1
fi
if [ -n "$STALE" ]; then
  echo "$(stamp) OK - data, scoring, dashboard rebuilt, phone page published$STALE." >> "$LOG"
else
  echo "$(stamp) OK - data, scoring, dashboard rebuilt, phone page published; all feeds fresh." >> "$LOG"
fi
exit 0
