#!/bin/zsh
# Stop a bridge started with start.sh. If autostart is enabled, launchd will
# restart it; use disable-autostart.sh in that case.
cd "$(dirname "$0")"
if [[ -f bridge.lock ]] && kill "$(cat bridge.lock)" 2>/dev/null; then
  echo "Bridge stopped."
else
  echo "Bridge was not running."
fi
rm -f bridge.lock
