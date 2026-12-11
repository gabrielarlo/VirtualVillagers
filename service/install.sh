#!/bin/sh
# Install and load the village daemon LaunchAgent.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
LABEL=com.virtualvillagers.village-daemon
RUNTIME="$HOME/Library/Application Support/VirtualVillagers"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p "$RUNTIME/run" "$HOME/Library/LaunchAgents"
cp "$HERE/village-daemon" "$RUNTIME/village-daemon"
chmod +x "$RUNTIME/village-daemon"
cp "$HERE/$LABEL.plist" "$PLIST"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl kickstart -k "gui/$(id -u)/$LABEL"
echo "loaded $LABEL"
echo "runtime: $RUNTIME/run"
