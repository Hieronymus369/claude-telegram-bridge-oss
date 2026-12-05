#!/bin/zsh
# Install a LaunchAgent so the bridge runs continuously in the background
# (starts at login, restarts after a crash). Undo with ./disable-autostart.sh
#
# Uses the python3 on your PATH. Override with: PYTHON=/path/to/python3 ./enable-autostart.sh
set -e
cd "$(dirname "$0")"
BRIDGE_DIR="$(pwd)"
PYTHON="${PYTHON:-$(command -v python3)}"
LABEL="local.claude-telegram-bridge"
TARGET="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ -z "$PYTHON" ]]; then
  echo "python3 not found. Set PYTHON=/path/to/python3 and try again." >&2
  exit 1
fi
if [[ ! -f config.json ]]; then
  echo "config.json missing. Copy config.example.json to config.json and fill it in first." >&2
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
sed -e "s|__PYTHON__|$PYTHON|g" -e "s|__BRIDGE_DIR__|$BRIDGE_DIR|g" \
  launchd/claude-telegram-bridge.plist.template > "$TARGET"
rm -f bridge.lock
launchctl unload "$TARGET" 2>/dev/null || true
launchctl load "$TARGET"
echo "Autostart enabled ($TARGET). The bridge now runs continuously."
