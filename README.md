# gemini-folderbus (`fbus`)

**[简体中文文档](./README.zh-CN.md)** | **English** | **[MIT License](./LICENSE)**

**Filesystem-as-IPC workspace harness for macOS Gemini Desktop and desktop AI assistants: structured `argv` task queues, persistent `tmux` dev servers, parallel Git worktrees, AST/LSP diagnostics, and live Chrome automation.**

## Overview

Desktop AI assistants on macOS isolate built-in terminal sessions: networked package managers (`npm`, `pnpm`, `uv`) and developer CLIs (`gh`, `colab`) require manual approval per command, persistent `tmux` sockets cannot be created inside isolated shells, and concurrent subagents share a single checkout directory.

`gemini-folderbus` provides a lightweight, allowlist-governed macOS `launchd` service (`fbus`) that watches a local workspace queue directory (`inbox/` and `outbox/`) using only the **Python 3.10+ standard library**.

## Architecture

```mermaid
flowchart LR
  subgraph Client["Desktop AI Assistant"]
    Agent["Main Session & Subagents"]
  end

  subgraph Bus["Workspace Queue Directory (Filesystem IPC)"]
    Inbox["inbox/*.json"]
    Outbox["outbox/*.json"]
    Logs["logs/*.log & screenshots/"]
  end

  subgraph Host["macOS User Session (launchd)"]
    Daemon["FolderBus Daemon (allowlist.json)"]
    Tmux["Isolated tmux Pool (dev servers)"]
    WT["Git Worktree Manager (shared deps)"]
    Intel["AST & Compiler Engine (ast-grep / tsc / pyright / ruff)"]
    Chrome["Persistent Agent360 Bridge (Chrome)"]
  end

  Agent -->|"1. Write job JSON"| Inbox
  Inbox -->|"2. Validate allowlist & argv"| Daemon
  Daemon --> Tmux
  Daemon --> WT
  Daemon --> Intel
  Daemon --> Chrome
  Daemon -->|"3. Write result JSON"| Outbox
  Tmux -->|"ANSI-clean logs"| Logs
  Outbox -->|"4. Read result"| Agent
  Logs --> Agent
```

## Features

| Area | Default Desktop Workflow | With `gemini-folderbus` (`fbus`) |
| :--- | :--- | :--- |
| **TDD & Package Management** | Repetitive confirmation cards on every `npm` / `uv` / `pytest` call | Automated TDD loops within `allowed_roots` and `allowed_binaries` |
| **Developer CLIs (`gh`, `colab`)** | Isolated `$HOME` cannot read login Keychain or Colab OAuth state | Runs in your user session for `gh pr` workflows and Google Colab GPU jobs |
| **Persistent Dev Servers** | Background processes exit between turns | Isolated `tmux` session, readiness regex probes, 5MB rotating clean logs, human `fbus attach` |
| **Parallel Subagents** | Concurrent workers collide in the same directory | `fbus worktree` creates isolated branches + `<0.3s` symlinked `node_modules` / `.venv` |
| **Code Intelligence (LSP)** | Multi-turn regex `grep` across large files | `fbus intel` (`outline`, `defs`, categorized `refs`, `ast-search`, `tsc` + `pyright` + `ruff` JSON) |
| **Browser Automation** | Unauthenticated browser or per-action confirmation prompts | Persistent `@agent360/browser-mcp` bridge (`2ms` warm latency) with dedicated Chrome tab groups |

## Security Boundaries

- **Structured `argv` Execution (`shell=False`)**: Processes launch directly from argument arrays without shell interpolation.
- **Directory & Path Allowlisting**: Every job's `cwd` must resolve inside `allowed_roots` in `allowlist.json`, while sensitive path fragments are rejected across both `cwd` and arguments.
- **Subcommand & Flag Guards**: Inline script flags (`-c`, `-e`, `--eval`) and force-push / package-publish prefixes are blocked by default.
- **Sanitized Environment**: Only safe `PATH` entries and proxy variables are passed to child processes.
- **Dirty-Worktree Protection**: `fbus worktree cleanup` refuses to delete uncommitted work unless `--force` is specified, and safely unlinks shared dependency symlinks before removal.

## Setup (macOS)

1. Place this repository inside a workspace folder connected to your desktop AI assistant, then run the setup script from your terminal:

```text
cd gemini-folderbus
./install.sh
```

2. Edit `allowlist.json` (generated automatically from `config/allowlist.example.json`) and list your project directories under `allowed_roots`. Changes take effect immediately per job without restarting the daemon.

3. Optional companion tools for persistent multiplexing and `fbus intel` diagnostics:
   - `tmux` and `ripgrep` (`rg`) via Homebrew
   - `@ast-grep/cli` (`sg`), `pyright`, and `typescript` (`tsc`) via npm
   - `ruff` via `uv`

4. Import [`skills/folderbus-harness/SKILL.md`](./skills/folderbus-harness/SKILL.md) (and [`skills/agent360-browser/SKILL.md`](./skills/agent360-browser/SKILL.md) when using [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp)) into your assistant's Skills manager.

## `fbus` CLI Reference

```bash
# Daemon health & detected toolchains
fbus ping
fbus doctor

# One-shot allowlisted commands
fbus run --cwd ~/Projects/my-app -- pnpm test
fbus run --cwd ~/Projects/my-app -- gh pr list

# Persistent tmux dev servers
fbus start web --cwd ~/Projects/my-app --ready "Local:|Listening" -- pnpm run dev
fbus status
fbus logs web -n 80
fbus attach web        # Interactive attach (Ctrl+B then D to detach)
fbus stop web

# Parallel subagent Git Worktrees
fbus worktree create --repo ~/Projects/my-app --task feat-billing
fbus worktree list
fbus worktree diff feat-billing --stat
fbus worktree cleanup feat-billing --delete-branch

# AST symbol navigation & compiler diagnostics
fbus intel outline ~/Projects/my-app/src
fbus intel defs AuthGuard --cwd ~/Projects/my-app
fbus intel refs AuthGuard --cwd ~/Projects/my-app
fbus intel ast-search -p 'async function $FN($$$ARGS) { $$$ }' -l ts --cwd ~/Projects/my-app
fbus intel diagnostics --cwd ~/Projects/my-app

# Persistent Chrome bridge (@agent360/browser-mcp)
fbus browser browser_about '{"intent":"info"}'
fbus browser browser_list_tabs '{}'
```

## Testing & Uninstallation

- Run the automated test suite: `python3 -m unittest discover -s tests -p "test_*.py" -v`
- Remove the `LaunchAgent` and CLI symlink: `./uninstall.sh`

## Disclaimer & License

Released under the [MIT License](./LICENSE).

*Unofficial community project; not affiliated with, maintained, or endorsed by Google LLC.*
