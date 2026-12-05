#!/bin/zsh
# Start the bridge in the background for this login session
# (does NOT survive reboot/logout; use enable-autostart.sh for that).
#
# Uses the python3 on your PATH. Override with: PYTHON=/path/to/python3 ./start.sh
cd "$(dirname "$0")"
PYTHON="${PYTHON:-$(command -v python3)}"
if [[ ! -f config.json ]]; then
  echo "config.json missing. Copy config.example.json to config.json and fill it in first." >&2
  exit 1
fi
rm -f bridge.lock
nohup "$PYTHON" bridge.py >> launchd.stdout.log 2>> launchd.stderr.log &
disown
echo "Bridge started (PID $!). Stop it with ./stop.sh"
