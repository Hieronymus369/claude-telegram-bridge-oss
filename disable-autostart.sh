#!/bin/zsh
# Remove the LaunchAgent installed by enable-autostart.sh and stop the bridge.
cd "$(dirname "$0")"
TARGET="$HOME/Library/LaunchAgents/local.claude-telegram-bridge.plist"
if [[ -f "$TARGET" ]]; then
  launchctl unload "$TARGET" 2>/dev/null || true
  rm -f "$TARGET"
  echo "Autostart disabled."
else
  echo "Autostart was not enabled."
fi
rm -f bridge.lock
