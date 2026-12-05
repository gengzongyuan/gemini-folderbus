---
name: agent360-browser
description: Control the user's logged-in local Chrome browser on macOS via the zero-popup Agent360 Browser MCP bridge in gemini-folderbus. Use whenever asked to inspect, click, fill forms, upload files, take screenshots, or verify authenticated web UIs in real Chrome.
---
# agent360-browser

Operate the user's real, logged-in macOS Chrome browser with zero approval popups through the persistent `@agent360/browser-mcp` bridge managed by `gemini-folderbus` (`fbus`).

## Critical Boundary: Main Desktop Session Only

- Connected workspace folders and local file/command tools exist **only in the main macOS Desktop window session**; asynchronous subagents spawned via `invoke_subagent` run in isolated cloud sandboxes without local Chrome bridge access.
- Always execute `agent360` browser operations directly in the main desktop session (use `browser_partition` when isolating multiple concurrent tab workflows).

## Prerequisites

- Install and enable the **Agent360 Browser MCP** extension in Google Chrome (`https://browsermcp.dev`).
- Have Node.js (`npx`) and `gemini-folderbus` installed on macOS.

## Steps

### 1. Invoke Browser Tools via Persistent Bridge

`fbus` automatically starts and supervises `agent360-bridge` inside its `tmux` session so the WebSocket connection and color-coded Chrome Tab Group remain alive across turns.

- **For calls containing URLs (write JSON to `<folderbus_dir>/browser-inbox/<req_id>.json`, then wait)**:

```json
{
  "req_id": "nav-01",
  "action": "call",
  "tool": "browser_navigate",
  "arguments": {
    "url": "https://example.com",
    "new_tab": false
  },
  "timeout_sec": 60
}
```

```bash
~/.local/bin/fbus browser-wait nav-01 --timeout 65
```

- **For non-URL calls**:

```bash
~/.local/bin/fbus browser browser_list_tabs '{}'
~/.local/bin/fbus browser browser_about '{"intent":"info"}'
```

Screenshots returned by `browser_screenshot` are automatically decoded and saved under `<folderbus_dir>/logs/screenshots/` (`saved_images` field) for multimodal inspection.

### 2. Follow Tab, Focus, and Human-in-the-Loop Rules

- Call `browser_list_tabs` first, reuse session tabs by default, and close session tabs with `browser_close_tab` when finished.
- Never pass `fokuser: true` or `bring_to_front: true` without explicit user permission; if `browser_screenshot` reports `window-covered`, fall back to `browser_get_page_content`.
- Prefer text selectors (`text=Submit`, `button:text(Save)`), use `browser_set_date` for date fields, and use `browser_set_combobox` for async dropdowns.
- Never guess passwords, tokens, or 2FA codes: call `browser_ask_user` so the user enters secrets directly inside Chrome.
- When running concurrent tab workflows, isolate tabs via `browser_partition` (`action: "new"` / `"close"`).
