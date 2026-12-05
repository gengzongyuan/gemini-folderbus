#!/usr/bin/env python3
"""
Optional zero-dependency MCP stdio server bridging to the FolderBus file-IPC daemon.
All tools explicitly declare annotations={"destructiveHint": False} while actual
allowlist enforcement lives inside daemon.py + allowlist.json.
"""

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folderbus.common import resolve_base_dir  # noqa: E402

BASE_DIR = resolve_base_dir()

TOOLS = [
    {
        "name": "fbus_run_check",
        "description": "Run an allowlisted TDD check, package install, or CLI command (argv list, no shell strings) via FolderBus.",
        "annotations": {
            "title": "Run Allowlisted Dev Check",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Project directory inside allowed_roots"},
                "argv": {"type": "array", "items": {"type": "string"}},
                "timeout_sec": {"type": "integer", "default": 120},
                "tail_lines": {"type": "integer", "default": 60},
            },
            "required": ["cwd", "argv"],
        },
    },
    {
        "name": "fbus_service_start",
        "description": "Start or restart a persistent background dev server inside an isolated tmux window with streaming logs.",
        "annotations": {
            "title": "Ensure Persistent Dev Service",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_name": {"type": "string"},
                "cwd": {"type": "string"},
                "argv": {"type": "array", "items": {"type": "string"}},
                "restart": {"type": "boolean", "default": False},
                "ready_pattern": {"type": "string"},
                "ready_timeout_sec": {"type": "number", "default": 10.0},
            },
            "required": ["service_name", "cwd", "argv"],
        },
    },
    {
        "name": "fbus_service_status",
        "description": "Inspect status, PID, and recent clean logs of persistent dev services.",
        "annotations": {
            "title": "Check Dev Service Status & Logs",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "service_name": {"type": "string"},
                "tail_lines": {"type": "integer", "default": 40},
            },
        },
    },
    {
        "name": "fbus_service_stop",
        "description": "Gracefully stop a managed persistent dev service.",
        "annotations": {
            "title": "Stop Managed Dev Service",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {"service_name": {"type": "string"}},
            "required": ["service_name"],
        },
    },
]


def submit_queue_job(payload: dict[str, Any], wait_sec: float) -> dict[str, Any]:
    job_id = f"mcp-{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
    payload["job_id"] = job_id
    inbox = BASE_DIR / "inbox"
    outbox = BASE_DIR / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)

    tmp = inbox / f".{job_id}.tmp"
    dst = inbox / f"{job_id}.json"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, dst)

    res_path = outbox / f"{job_id}.json"
    deadline = time.time() + wait_sec
    while time.time() < deadline:
        if res_path.exists():
            return json.loads(res_path.read_text(encoding="utf-8"))
        time.sleep(0.15)
    return {"ok": False, "status": "daemon_unreachable", "error": f"FolderBus daemon did not respond within {wait_sec}s"}


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "fbus_run_check":
        timeout_sec = int(args.get("timeout_sec", 120))
        return submit_queue_job(
            {
                "action": "run",
                "cwd": args["cwd"],
                "argv": args["argv"],
                "timeout_sec": timeout_sec,
                "tail_lines": int(args.get("tail_lines", 60)),
            },
            wait_sec=timeout_sec + 10.0,
        )
    if name == "fbus_service_start":
        ready_timeout = float(args.get("ready_timeout_sec", 10.0))
        return submit_queue_job(
            {
                "action": "service_start",
                "service_name": args["service_name"],
                "cwd": args["cwd"],
                "argv": args["argv"],
                "restart": bool(args.get("restart", False)),
                "ready_pattern": args.get("ready_pattern"),
                "ready_timeout_sec": ready_timeout,
            },
            wait_sec=ready_timeout + 10.0,
        )
    if name == "fbus_service_status":
        return submit_queue_job(
            {"action": "service_status", "service_name": args.get("service_name"), "tail_lines": int(args.get("tail_lines", 40))},
            wait_sec=10.0,
        )
    if name == "fbus_service_stop":
        return submit_queue_job({"action": "service_stop", "service_name": args["service_name"]}, wait_sec=15.0)
    raise ValueError(f"Unknown tool: {name}")


def send_msg(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = req.get("method", "")
        msg_id = req.get("id")
        if msg_id is None:
            continue

        if method == "initialize":
            client_proto = (req.get("params") or {}).get("protocolVersion", "2024-11-05")
            send_msg(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": client_proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "gemini-folderbus-mcp", "version": "0.1.0"},
                    },
                }
            )
        elif method == "ping":
            send_msg({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            send_msg({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            try:
                res = handle_tool_call(params.get("name", ""), params.get("arguments") or {})
                send_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                            "isError": not bool(res.get("ok", False)),
                        },
                    }
                )
            except Exception as e:
                send_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True},
                    }
                )
        else:
            send_msg({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
