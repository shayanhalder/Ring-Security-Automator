#!/bin/bash
# Runs the server as a macOS background service (a launchd agent).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
LABEL="${RING_SERVICE_LABEL:-local.ring-security}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
LOGS="$ROOT/server/logs"
CODE_FILE="$LOGS/ring-code"

usage() {
  cat <<USAGE
Usage: ./service.sh <command>

  install      Install dependencies, then start the service now and at every login
  uninstall    Stop the service and stop starting it at login
  start        Start the service
  stop         Stop the service until the next login or 'start'
  restart      Restart the service, e.g. after changing the code or .env
  status       Show whether the service is running
  logs         Follow the server's log
  code 123456  Give the server the one-time code Ring sent you
USAGE
}

is_loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

write_plist() {
  mkdir -p "$LOGS" "$(dirname "$PLIST")"
  "$ROOT/venv/bin/python" - "$LABEL" "$ROOT" "$PLIST" <<'PY'
import plistlib
import sys

label, root, plist = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [f"{root}/venv/bin/python", "-u", "macbook_server.py"],
        "WorkingDirectory": f"{root}/server",
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,  # seconds between restarts if it keeps crashing
        "ProcessType": "Interactive",  # otherwise macOS slows down the camera processing
        # Crashes and library output. The server writes its own log to server.log.
        "StandardOutPath": f"{root}/server/logs/service-output.log",
        "StandardErrorPath": f"{root}/server/logs/service-output.log",
    }, f)
PY
}

start() {
  if is_loaded; then
    echo "Already running."
    return
  fi
  if [ ! -f "$PLIST" ]; then
    echo "Not installed yet. Run: ./service.sh install" >&2
    exit 1
  fi
  # Two servers would both control the alarm.
  if pgrep -f "macbook_server.py" >/dev/null; then
    echo "The server is already running outside the service. Stop that one first." >&2
    exit 1
  fi
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "Started. Follow the log with: ./service.sh logs"
}

stop() {
  if ! is_loaded; then
    echo "Not running."
    return
  fi
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  for _ in $(seq 60); do
    if ! is_loaded; then
      echo "Stopped."
      return
    fi
    sleep 0.5
  done
  echo "The service did not stop." >&2
  exit 1
}

send_code() {
  if [[ ! "${1:-}" =~ ^[0-9]{6}$ ]]; then
    echo "Usage: ./service.sh code 123456" >&2
    exit 1
  fi
  (umask 077 && printf '%s' "$1" >"$CODE_FILE.tmp")
  mv "$CODE_FILE.tmp" "$CODE_FILE"
  for _ in $(seq 10); do  # the server deletes the file once it has read it
    if [ ! -e "$CODE_FILE" ]; then
      echo "The server has the code."
      return
    fi
    sleep 0.5
  done
  rm -f "$CODE_FILE"
  echo "The server isn't waiting for a code." >&2
  exit 1
}

case "${1:-}" in
  install)
    "$ROOT/venv/bin/python" -m pip install -q -r "$ROOT/server/requirements.txt"
    # Keep browsers that other projects may have downloaded to the shared cache.
    PLAYWRIGHT_SKIP_BROWSER_GC=1 "$ROOT/venv/bin/python" -m playwright install chromium
    if is_loaded; then stop; fi
    write_plist
    start
    ;;
  uninstall)
    stop
    rm -f "$PLIST"
    echo "Uninstalled."
    ;;
  start) start ;;
  stop) stop ;;
  restart)
    if is_loaded; then stop; fi
    start
    ;;
  status)
    if is_loaded; then
      launchctl print "$DOMAIN/$LABEL" | grep -E '^[[:space:]](state|pid|runs|last exit code) =' || true
    else
      echo "Not running."
    fi
    ;;
  logs) tail -n 50 -F "$LOGS/server.log" ;;
  code) send_code "${2:-}" ;;
  *)
    usage
    exit 1
    ;;
esac
