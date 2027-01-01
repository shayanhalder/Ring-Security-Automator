#!/bin/bash
# Installs dependencies and starts the server in tmux. Arguments go to macbook_server.py,
# e.g. ./run.sh -p shayan sohini
set -euo pipefail

SESSION="ring-security"
cd "$(dirname "$0")/facialRecognition/server"

if tmux has-session -t "=$SESSION" 2>/dev/null; then
  echo "tmux session '$SESSION' already exists. Stop the server and close it first." >&2
  exit 1
fi

# The old TypeScript controller would control the same alarm.
if lsof -nP -iTCP:3000 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Something is still listening on port 3000, probably the old securityController. Stop it first." >&2
  exit 1
fi

../venv/bin/python -m pip install -r requirements.txt
../venv/bin/python -m playwright install chromium

# Browser restarts are scheduled inside the server now, so remove the old cron job.
OLD_JOB="http://localhost:3000/restart-browser"
if crontab -l 2>/dev/null | grep -Fq "$OLD_JOB"; then
  { crontab -l | grep -Fv "$OLD_JOB" || true; } | crontab -
fi

COMMAND="../venv/bin/python macbook_server.py"
if [ "$#" -gt 0 ]; then
  COMMAND+="$(printf ' %q' "$@")"
fi
tmux new-session -d -s "$SESSION" -c "$PWD"
tmux send-keys -t "$SESSION" "$COMMAND" C-m
echo "Started. View it with: tmux attach -t $SESSION"
