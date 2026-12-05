# gemini-folderbus (`fbus`)

👉 **[中文用户点这里：1 分钟无脑安装与使用指南 (简体中文)](./README.zh-CN.md)** | **English** | **[MIT License](./LICENSE)**

**Stop clicking "Allow" 50 times an hour. Turn macOS Gemini Desktop into a zero-popup, full-stack Coding Agent in 1 minute.**

## What Problem Does This Solve?

macOS Gemini Desktop can already edit your local files, so why does real coding with it still feel painful?

- **Constant approval popups**: Every `npm install`, `pytest`, or `git push` pauses and waits for you to click confirm, breaking hands-free TDD loops.
- **Dev servers can't stay alive**: `npm run dev` dies between turns, and `tmux` fails with `Operation not permitted`.
- **Blind to your local logins**: It cannot reach your logged-in `gh` (GitHub CLI), `colab` (Google Colab GPU CLI), or your logged-in Chrome tabs.
- **Parallel tasks overwrite each other**: Multiple subagents editing the same folder collide on disk.

**`gemini-folderbus` fixes all of this in 60 seconds** — without modifying the Gemini app, without installing third-party Python packages, and without handing AI an unrestricted `sh -c` shell.

## 1-Minute Setup (3 Brainless Steps)

### Step 1: Run the installer in your Mac Terminal

Clone this repository into `~/agent-tools/gemini-folderbus` and run:

```text
cd ~/agent-tools/gemini-folderbus
./install.sh
```

*(Zero config required: `install.sh` automatically detects your local `~/Projects`, `~/Desktop`, `~/Documents`, and `~/Developer` folders, sets up `~/.local/bin/fbus`, and starts the background service on boot.)*

### Step 2: Connect your folder + add the Skill in Gemini Desktop

1. In the Gemini Desktop chat bar, click **`+` -> Connect Folder** and connect your home folder (or both `~/agent-tools` and your code folder).
2. Open **Skills** in Gemini Desktop and upload [`skills/folderbus-harness/SKILL.md`](./skills/folderbus-harness/SKILL.md) *(one-time setup so every future chat knows how to use `fbus` automatically)*.

### Step 3: Send your first test prompt in Gemini Chat

Paste this single line into Gemini to verify everything is live:

```text
Run ~/.local/bin/fbus ping offline to check our local FolderBus connection.
```

Once Gemini replies with `"status": "alive", "network_ok": true`, **you're ready to go!** *(Don't even want to upload a Skill first? Just tell Gemini in chat: "Use `~/.local/bin/fbus run --cwd <dir> -- <cmd>` offline for tests, package installs, git/gh, and dev servers.")*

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
- **Run parallel subagents without file conflicts**
  > *"Create two isolated worktrees and spin up two subagents in parallel: one for `auth` and one for `billing`. Run type checks in each and show me both diffs."*

## Optional Add-Ons

1. **Let Gemini drive your logged-in Chrome browser**:
   Install the [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp) Chrome extension and add [`skills/agent360-browser/SKILL.md`](./skills/agent360-browser/SKILL.md) to Gemini's **Skills**. Then ask:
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
~/.local/bin/fbus worktree list # List active parallel subagent worktrees
./uninstall.sh                  # Stop service and remove symlink cleanly
```

</details>

## License & Disclaimer

Released under the [MIT License](./LICENSE). *Unofficial community project; not affiliated with or endorsed by Google LLC.*
