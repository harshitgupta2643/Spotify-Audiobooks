#!/usr/bin/env bash
set -euo pipefail

# Installs a macOS LaunchAgent so Spotify Audiobook Studio runs continuously
# every day (even after reboot) until you run scripts/uninstall_launchd.sh
# or `python3 -m studio stop`.

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_PYTHON="${PROJECT_DIR}/.venv/bin/python"
if [[ -x "${VENV_PYTHON}" ]]; then
  PYTHON_BIN="${VENV_PYTHON}"
else
  PYTHON_BIN="$(command -v python3)"
fi
if ! "${PYTHON_BIN}" -c 'import certifi' >/dev/null 2>&1; then
  echo "certifi is required for verified Spotify HTTPS connections." >&2
  echo "Create .venv and install the project with: .venv/bin/python -m pip install -e ." >&2
  exit 1
fi
PLIST_LABEL="com.spotify-audiobook-studio.daemon"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"

mkdir -p "${HOME}/Library/LaunchAgents" "${PROJECT_DIR}/data"

cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${PLIST_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>-m</string>
    <string>studio</string>
    <string>daemon</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${PROJECT_DIR}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>StandardOutPath</key>
  <string>${PROJECT_DIR}/data/daemon.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${PROJECT_DIR}/data/daemon.stderr.log</string>
</dict>
</plist>
EOF

launchctl unload "${PLIST_PATH}" 2>/dev/null || true
launchctl load "${PLIST_PATH}"

echo "Installed and started LaunchAgent: ${PLIST_LABEL}"
echo "Logs:"
echo "  ${PROJECT_DIR}/data/daemon.stdout.log"
echo "  ${PROJECT_DIR}/data/daemon.stderr.log"
echo ""
echo "To stop anytime:"
echo "  cd \"${PROJECT_DIR}\" && python3 -m studio stop"
echo "  or run ./scripts/uninstall_launchd.sh"
