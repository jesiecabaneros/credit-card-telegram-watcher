#!/bin/bash
# Keeps a Claude Code session alive with the Telegram channel attached.
# launchd restarts this whenever it exits (KeepAlive).
export PATH="$HOME/.bun/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

# Never inherit a parent Claude session's markers — they disable transcript
# saving and confuse session identity.
unset CLAUDE_CODE_CHILD_SESSION CLAUDE_CODE_ENTRYPOINT CLAUDECODE CLAUDE_CODE_SSE_PORT

SESSION=tgbot
LOG="$HOME/credit-card-notifier/logs/telegram-daemon.log"
echo "--- $(date '+%Y-%m-%d %H:%M:%S %Z') daemon wake ---" >> "$LOG"

if screen -ls 2>/dev/null | grep -q "\.${SESSION}[[:space:]]"; then
  echo "session already running; holding" >> "$LOG"
else
  echo "starting session" >> "$LOG"
  cd "$HOME/credit-card-notifier" || exit 1
  screen -dmS "$SESSION" -L bash -lc \
    'unset CLAUDE_CODE_CHILD_SESSION CLAUDE_CODE_ENTRYPOINT CLAUDECODE CLAUDE_CODE_SSE_PORT
     cd ~/credit-card-notifier
     exec claude --channels plugin:telegram@claude-plugins-official'
  sleep 10
fi

# Hold the job open while the session lives, and flush the input line each pass.
#
# Why the flush: a Telegram message that arrives while Claude is mid-answer is
# typed into the prompt but not always submitted, so it sits there unsent and
# the bot looks dead. Enter on an empty prompt does nothing, so sending one
# every 30s is harmless when idle and unsticks a queued message when not.
#
# The -p 0 is load-bearing. Without a window selector this screen (4.00.03,
# Apple's build) accepts the command, exits 0, and does nothing at all - the
# keystroke never reaches the window, so the flush above was dead from the day
# it was written and queued messages sat in the prompt forever. The same trap
# applies to hardcopy: 'screen -S tgbot -X hardcopy f' writes an empty file,
# 'screen -S tgbot -p 0 -X hardcopy f' writes the screen. Always pass -p 0.
while screen -ls 2>/dev/null | grep -q "\.${SESSION}[[:space:]]"; do
  sleep 30
  screen -S "$SESSION" -p 0 -X stuff $'\r' 2>/dev/null
done
echo "session ended at $(date '+%H:%M:%S')" >> "$LOG"
