# gemini-folderbus (`fbus`)

👉 **[中文用户点这里：1 分钟无脑安装与使用指南 (简体中文)](./README.zh-CN.md)** | **English** | **[MIT License](./LICENSE)**

**Stop clicking "Allow" 50 times an hour. Turn macOS Gemini Desktop into a zero-popup, full-stack Coding Agent in 1 minute.**

## What Problem Does This Solve?

macOS Gemini Desktop can already edit your local files, so why does real coding with it still feel painful?

- **Constant approval popups**: Every `npm install`, `pytest`, or `git push` pauses and waits for you to click confirm, breaking hands-free TDD loops.
- **Dev servers can't stay alive**: `npm run dev` dies between turns, and `tmux` fails with `Operation not permitted`.
- **Blind to your local logins**: It cannot reach your logged-in `gh` (GitHub CLI), `colab` (Google Colab GPU CLI), or your logged-in Chrome tabs.
- **Multi-window / multi-branch collisions**: Editing two features across windows or local tools overwrites your main working directory.

**`gemini-folderbus` fixes all of this in 60 seconds** — without modifying the Gemini app, without installing third-party Python packages, and without handing AI an unrestricted `sh -c` shell.

## 1-Minute Setup (Zero Manual Config, Self-Installing Skill)

### Step 1: Run the installer in your Mac Terminal

Clone this repository into `~/agent-tools/gemini-folderbus` and run:

```text
cd ~/agent-tools/gemini-folderbus
./install.sh
```

*(Zero config required: `install.sh` automatically detects your local `~/Projects`, `~/Desktop`, `~/Documents`, and `~/Developer` folders, sets up `~/.local/bin/fbus`, and starts the background service on boot.)*

### Step 2: Connect your folder in Gemini Desktop

In the Gemini Desktop chat bar, click **`+` -> Connect Folder** and connect your home folder (or both `~/agent-tools` and your code folder).

### Step 3: Paste 1 line into Gemini Chat (Auto-Installs the Skill!)

You don't even need to open Settings or upload any files — just send this single line to Gemini. **Gemini will read the bundled `SKILL.md`, install the Skill into itself, and verify the connection automatically:**

```text
Import and install the skill from ~/agent-tools/gemini-folderbus/skills/folderbus-harness/SKILL.md, then run ~/.local/bin/fbus ping offline to verify our connection.
```

Once Gemini shows the saved Skill card and `"status": "alive", "network_ok": true`, **you're completely done!** Every future chat will use `fbus` automatically.

## How to Talk to Gemini Afterwards (Real Prompt Examples)

You **never** need to type `fbus` commands yourself — just talk to Gemini in plain language:

- **Auto-fix tests until green (0 popups)**
  > *"Install `zod` in `~/Projects/my-app`, run the unit tests, and keep fixing any errors until the whole test suite passes."*
- **Keep frontend/backend dev servers running in the background**
  > *"Start the `my-app` dev server in the background, check its logs, and tell me which local port it's listening on."*
  > *(Want to watch the live terminal yourself? Type `fbus attach` in your Mac terminal anytime; press `Ctrl+B` then `D` to detach.)*
- **Open GitHub PRs & run Google Colab GPUs with your existing logins**
  > *"Create branch `feat/cache`, commit my changes, push, and create a pull request with `gh`."*
  > *"Run `benchmark.py` on a Colab T4 GPU using `colab`, download the results, and stop the runtime when finished."*
- **Isolate experimental branches without touching your main checkout**
  > *"Create an isolated `fbus worktree` for `feat/new-parser` so my main repo stays clean, implement the refactor there, run `fbus intel diagnostics` to verify zero type errors, and show me the diff."*

> **Important Note on Subagents**: In macOS Gemini Desktop, connected local folders belong **only to the main desktop window** — background subagents spawned via `invoke_subagent` run in isolated cloud containers without local disk access. The bundled `folderbus-harness` skill automatically instructs Gemini to keep all local `fbus` jobs in the main desktop session (where `fbus` runs a 6-worker concurrent thread pool) while reserving cloud subagents for web research, Drive scans, or cloud MCPs.

## Optional Add-Ons

1. **Let Gemini drive your logged-in Chrome browser**:
   Install the [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp) Chrome extension, then tell Gemini in chat:
   > *"Import and install the skill from `~/agent-tools/gemini-folderbus/skills/agent360-browser/SKILL.md`."*

   After that, just ask:
   > *"Open my local dev server in Chrome in the background, click Sign In, check console logs for errors, and close the tab when done without stealing window focus."*
2. **Enable `tmux` persistence & AST/LSP compiler checks (`fbus intel`)**:
   Install `tmux` and `ripgrep` via Homebrew, plus `@ast-grep/cli`, `pyright`, and `typescript` via npm.

## Is It Safe?

Unlike raw terminal plugins that expose unrestricted shell strings, `gemini-folderbus` enforces strict rules in [`allowlist.json`](./config/allowlist.example.json):
- **Directory allowlist**: Runs only inside your allowed project folders; sensitive paths (`.ssh`, `.aws`, `.gnupg`, `Keychains`, `secrets`) are rejected.
- **No shell injection**: Commands run strictly as `argv` arrays (`shell=False`) — `;`, `&&`, and backticks cannot inject extra commands.
- **High-risk guards**: Inline eval flags (`-c`, `-e`), force-pushes, and `npm publish` are blocked by default.

<details>
<summary><b>How It Works & Human CLI Cheat Sheet (Click to expand)</b></summary>

### Architecture in One Sentence

Gemini writes a JSON request into `inbox/` inside your connected folder (0 popups) -> your macOS `launchd` user service validates `allowlist.json`, runs the job in your real user session (`tmux` / `git` / `npm`), and writes the result to `outbox/` -> Gemini reads `outbox/` locally (0 popups).

### Handy Commands for Humans

```bash
~/.local/bin/fbus ping          # Check daemon health, tmux & internet status
~/.local/bin/fbus doctor        # Check detected local developer tools
~/.local/bin/fbus status        # List running background dev servers
~/.local/bin/fbus attach        # Watch live background servers in tmux
~/.local/bin/fbus worktree list # List active isolated worktrees
./uninstall.sh                  # Stop service and remove symlink cleanly
```

</details>

## License & Disclaimer

Released under the [MIT License](./LICENSE). *Unofficial community project; not affiliated with or endorsed by Google LLC.*
