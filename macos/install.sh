#!/bin/sh
set -eu
cd "$(dirname "$0")"

./build.sh

APP_DST="${APP_DST:-/Applications/MonitorSwitch.app}"
sudo rm -rf "$APP_DST"
sudo cp -R MonitorSwitch.app "$APP_DST"
sudo install -m 755 displaylayout /usr/local/bin/displaylayout

mkdir -p "$HOME/Library/LaunchAgents"
sed "s|__HOME__|$HOME|g" com.example.monitorswitch.plist \
    > "$HOME/Library/LaunchAgents/com.example.monitorswitch.plist"

launchctl bootout "gui/$(id -u)/com.example.monitorswitch" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.example.monitorswitch.plist"
launchctl kickstart -k "gui/$(id -u)/com.example.monitorswitch"

if [ -n "${MONITOR_URL:-}" ]; then
    defaults write com.example.monitorswitch MonitorBaseURL "$MONITOR_URL"
fi

echo "Installed MonitorSwitch.app and displaylayout."
echo "Set the router URL (if not already set):"
echo "  defaults write com.example.monitorswitch MonitorBaseURL 'http://router.local:8080'"
