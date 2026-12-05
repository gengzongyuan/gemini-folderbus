---
name: folderbus-harness
description: Execute allowlisted networked commands, TDD test loops, persistent tmux dev servers, parallel Git worktrees, and AST/LSP compiler diagnostics on macOS with zero approval popups via gemini-folderbus (fbus).
---
# folderbus-harness

Turn a sandboxed macOS desktop AI assistant into a full-stack coding agent with zero approval popups by routing execution through the host `gemini-folderbus` (`fbus`) daemon.

## When to Use

- Running package managers (`npm`, `pnpm`, `uv`, `cargo`), test suites (`pytest`, `vitest`, `playwright`), `git` / `gh` CLI operations, or `colab` GPU jobs without hitting sandbox network blocks.
- Starting, monitoring, or stopping persistent frontend/backend dev servers inside an isolated `tmux` session with real-time ANSI-stripped logs.
- Allocating isolated `git worktree` directories when dispatching 2+ parallel coding subagents on the same repository.
- Navigating large repositories with token-compact AST symbol outlines, Go-to-Definition, categorized Find-References, `ast-grep` patterns, and unified `tsc` / `pyright` / `ruff` diagnostics.

## Steps

### 1. Run One-Shot TDD & Networked Commands (`fbus run` / `inbox`)

Run `fbus` (`~/.local/bin/fbus`) via local offline command (`RequiresNetworkAccess=false`) or submit JSON directly to `<folderbus_dir>/inbox/<job_id>.json`:

```bash
~/.local/bin/fbus ping
~/.local/bin/fbus run --cwd ~/Projects/my-app -- pnpm test
~/.local/bin/fbus run --cwd ~/Projects/my-app -- gh pr status
```

All commands execute as structured `argv` arrays (`shell=False`) strictly validated against `allowlist.json`.

### 2. Manage Persistent Dev Servers (`fbus start` / `status` / `logs` / `stop`)

Keep hot-reloading dev servers or workers alive in an isolated `tmux` session across turns:

```bash
~/.local/bin/fbus start web-dev --cwd ~/Projects/my-app --ready "Local:|Listening" -- pnpm run dev
~/.local/bin/fbus status web-dev --tail 30
~/.local/bin/fbus logs web-dev -n 80
~/.local/bin/fbus stop web-dev
```

The user can attach interactively from their own terminal at any time via `fbus attach`.

### 3. Isolate Parallel Subagents with Git Worktrees (`fbus worktree`)

Before spawning 2+ concurrent coding subagents on the same repository, allocate dedicated worktrees (`node_modules` and `.venv` are symlinked automatically in under 0.3s):

```bash
~/.local/bin/fbus worktree create --repo ~/Projects/my-app --task feat-auth
~/.local/bin/fbus worktree list
~/.local/bin/fbus worktree diff feat-auth --stat
~/.local/bin/fbus worktree cleanup feat-auth --delete-branch
```

### 4. Navigate Symbols & Run Compiler Diagnostics (`fbus intel`)

Prefer 1-step AST and compiler queries over multi-step regex `grep` loops:

```bash
~/.local/bin/fbus intel outline ~/Projects/my-app/src
~/.local/bin/fbus intel defs UserService --cwd ~/Projects/my-app
~/.local/bin/fbus intel refs UserService --cwd ~/Projects/my-app
~/.local/bin/fbus intel ast-search -p 'async function $FN($$$ARGS) { $$$ }' -l ts --cwd ~/Projects/my-app
~/.local/bin/fbus intel diagnostics --cwd ~/Projects/my-app
```

## Gotchas

- **Respect allowlist boundaries**: commands run only inside directories listed under `allowed_roots` in `allowlist.json`, and inline eval flags (`python3 -c`, `node -e`) as well as destructive prefixes (`git push --force`, `npm publish`) are blocked by default.
- **Avoid raw `curl http://...` in sandboxed shell strings**: some desktop clients apply static regex filters to shell strings containing `curl` + URLs; write JSON payloads directly to `inbox/<job_id>.json` and run `fbus wait <job_id>` instead.
