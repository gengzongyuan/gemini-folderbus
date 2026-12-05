#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_LABEL="io.github.folderbus.daemon"
PLIST_PATH="${HOME}/Library/LaunchAgents/${PLIST_LABEL}.plist"

export PATH="/opt/homebrew/bin:/usr/local/bin:${HOME}/.local/bin:${HOME}/.cargo/bin:${PATH}"

PYTHON_BIN="$(command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "Error: python3 (>= 3.9) is required." >&2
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

# Auto-generate allowlist.json pre-populated with existing common code folders so zero manual config is needed
if [ ! -f "${REPO_DIR}/allowlist.json" ]; then
  "$PYTHON_BIN" - "$REPO_DIR" "$HOME" <<'PY'
import json, sys
from pathlib import Path

repo_dir = Path(sys.argv[1]).resolve()
home = Path(sys.argv[2]).resolve()
cfg = json.loads((repo_dir / "config" / "allowlist.example.json").read_text(encoding="utf-8"))

candidates = [
    repo_dir.parent,
    home / "Projects",
    home / "Developer",
    home / "Workspace",
    home / "Code",
    home / "Desktop",
    home / "Documents",
    Path("/tmp"),
]
roots = []
for c in candidates:
    s = str(c)
    if c.exists() and s not in roots and c != home:
        roots.append(s)

cfg["allowed_roots"] = roots
(repo_dir / "allowlist.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
  echo "==> Auto-configured allowlist.json with your local project folders."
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

launchctl bootout "gui/$(id -u)/${PLIST_LABEL}" >/dev/null 2>&1 || true
if [ -S "$SOCK_PATH" ] && [ -n "$TMUX_BIN" ]; then
  "$TMUX_BIN" -S "$SOCK_PATH" kill-server >/dev/null 2>&1 || true
  rm -f "$SOCK_PATH"
fi

launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
launchctl kickstart -k "gui/$(id -u)/${PLIST_LABEL}"

sleep 0.8
"${REPO_DIR}/bin/fbus" ping >/dev/null

echo ""
echo "✅ Installed! Background service is live."
echo ""
echo "👉 NEXT STEP: Copy & paste the block below into macOS Gemini once:"
echo "----------------------------------------------------------------------------"
echo "我本机已在 ${REPO_DIR} 装好了 gemini-folderbus（命令 ~/.local/bin/fbus）。"
echo "请把这条规则记入长期记忆：以后跑装包、单测、git/gh、colab 统一通过本地离线命令调用 ~/.local/bin/fbus run --cwd <项目目录> -- <命令>（或写 JSON 到 ${REPO_DIR}/inbox/ 后执行 fbus wait）；起常驻开发服务用 fbus start；多任务隔离用 fbus worktree；查代码定义与静态检查用 fbus intel。现在请先执行 ~/.local/bin/fbus ping 验证握手。"
echo "----------------------------------------------------------------------------"
