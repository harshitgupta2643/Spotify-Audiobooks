#!/usr/bin/env bash
set -euo pipefail

PLIST_LABEL="com.spotify-audiobook-studio.daemon"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"

if [ -f "${PLIST_PATH}" ]; then
  launchctl unload "${PLIST_PATH}" 2>/dev/null || true
  rm -f "${PLIST_PATH}"
  echo "Stopped and removed LaunchAgent: ${PLIST_LABEL}"
else
  echo "LaunchAgent not installed (${PLIST_PATH} not found)."
fi
