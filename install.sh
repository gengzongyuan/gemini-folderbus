#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_LABEL="io.github.folderbus.daemon"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"

export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME}/.local/bin:${HOME}/.cargo/bin:${PATH}"

PYTHON_BIN="$(command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "Error: python3 (>= 3.10) is required." >&2
  exit 1
fi

TMUX_BIN="$(command -v tmux || true)"
SOCK_PATH="${REPO_DIR}/state/tmux.sock"

chmod +x "${REPO_DIR}/bin/fbus" \
         "${REPO_DIR}/src/folderbus/daemon.py" \
         "${REPO_DIR}/src/folderbus/log_pipe.py" \
         "${REPO_DIR}/src/folderbus/worktree_mgr.py" \
         "${REPO_DIR}/src/folderbus/code_intel.py" \
         "${REPO_DIR}/src/folderbus/browser_bridge.py" \
         "${REPO_DIR}/src/folderbus/mcp_server.py"

mkdir -p "${REPO_DIR}/inbox" \
         "${REPO_DIR}/processing" \
         "${REPO_DIR}/outbox" \
         "${REPO_DIR}/logs" \
         "${REPO_DIR}/state" \
         "${REPO_DIR}/worktrees" \
         "${HOME}/.local/bin" \
         "${HOME}/Library/LaunchAgents"
chmod 700 "${REPO_DIR}/state"

if [ ! -f "${REPO_DIR}/allowlist.json" ]; then
  cp "${REPO_DIR}/config/allowlist.example.json" "${REPO_DIR}/allowlist.json"
  echo "==> Created ${REPO_DIR}/allowlist.json from template (edit allowed_roots to match your project folders)."
fi

ln -sf "${REPO_DIR}/bin/fbus" "${HOME}/.local/bin/fbus"

PROXY_XML=""
for var in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
  val="${!var:-}"
  if [ -n "$val" ]; then
    PROXY_XML="${PROXY_XML}
    <key>${var}</key>
    <string>${val}</string>"
  fi
done

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${PLIST_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${REPO_DIR}/src/folderbus/daemon.py</string>
    <string>--base-dir</string>
    <string>${REPO_DIR}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>FOLDERBUS_HOME</key>
    <string>${REPO_DIR}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:${HOME}/.local/bin:${HOME}/.cargo/bin:${HOME}/go/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>LANG</key>
    <string>en_US.UTF-8</string>${PROXY_XML}
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${REPO_DIR}/logs/daemon.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${REPO_DIR}/logs/daemon.stderr.log</string>
</dict>
</plist>
EOF

echo "==> [1/3] Cleaning stale LaunchAgent or tmux socket..."
launchctl bootout "gui/$(id -u)/${PLIST_LABEL}" >/dev/null 2>&1 || true
if [ -S "$SOCK_PATH" ] && [ -n "$TMUX_BIN" ]; then
  "$TMUX_BIN" -S "$SOCK_PATH" kill-server >/dev/null 2>&1 || true
  rm -f "$SOCK_PATH"
fi

echo "==> [2/3] Bootstrapping macOS LaunchAgent (${PLIST_LABEL})..."
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
launchctl kickstart -k "gui/$(id -u)/${PLIST_LABEL}"

echo "==> [3/3] Verifying daemon health, tmux, and outbound network..."
sleep 0.8
"${REPO_DIR}/bin/fbus" ping

echo ""
echo "============================================================"
echo "gemini-folderbus installed and running!"
echo "  CLI symlink:   ${HOME}/.local/bin/fbus"
echo "  Allowlist:     ${REPO_DIR}/allowlist.json"
echo "  Diagnostics:   fbus doctor"
echo "  Attach tmux:   fbus attach"
echo "============================================================"
