#!/bin/bash
# Credit-card due check. launchd fires this at 07:00, and again at every login
# (RunAtLoad) so a day the Mac was off still gets its reminder.
#
# Two triggers land here, so a run has to be idempotent per day. A stamp file
# holds the date of the last completed run; a second run that day does nothing.
# Nothing is stamped when due_check.py fails, so a send that failed is retried
# at the next login instead of being silently lost.
cd "$(dirname "$0")" || exit 1

STAMP=logs/last-run.date
TODAY=$(date '+%Y-%m-%d')
NOW=$(date '+%H%M')

echo "--- $(date '+%Y-%m-%d %H:%M:%S %Z') ---"

if [ "$(cat "$STAMP" 2>/dev/null)" = "$TODAY" ]; then
  echo "[$TODAY] already ran today — skipping"
  exit 0
fi

# A login before 07:00 is not a missed day, the scheduled run is still coming.
# Without this a 06:00 boot would send the reminder an hour early, stamp the
# day, and the 07:00 run would then skip itself. 10# forces base 10: bash reads
# a bare "0930" as octal and dies on it.
if [ "$((10#$NOW))" -lt 700 ]; then
  echo "[$TODAY] before 07:00 — leaving it to the scheduled run"
  exit 0
fi

if /usr/bin/python3 ./due_check.py; then
  echo "$TODAY" > "$STAMP"
else
  echo "[$TODAY] due_check.py failed — not stamped, retries at next login"
  exit 1
fi
