#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_LABEL="io.github.folderbus.daemon"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"
SOCK_PATH="${REPO_DIR}/state/tmux.sock"

echo "==> Stopping LaunchAgent (${PLIST_LABEL})..."
launchctl bootout "gui/$(id -u)/${PLIST_LABEL}" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"

if [ -S "$SOCK_PATH" ] && command -v tmux >/dev/null 2>&1; then
  tmux -S "$SOCK_PATH" kill-server >/dev/null 2>&1 || true
  rm -f "$SOCK_PATH"
fi

if [ -L "${HOME}/.local/bin/fbus" ]; then
  rm -f "${HOME}/.local/bin/fbus"
fi

echo "==> Uninstalled gemini-folderbus LaunchAgent cleanly."
