#!/usr/bin/env python3
"""
Persistent Stdio-to-Queue Bridge for @agent360/browser-mcp inside gemini-folderbus.
Holds a single long-lived `@agent360/browser-mcp` child process (lazy-spawned on first call),
multiplexes concurrent JSON-RPC calls by `id`, and saves base64 PNG screenshots to disk.
"""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folderbus.common import atomic_write_json, default_safe_path, real_user_home, resolve_base_dir  # noqa: E402


class PersistentAgent360Client:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.user_home = real_user_home()
        self._proc: subprocess.Popen[str] | None = None
        self._spawn_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._next_id = 10
        self.server_info: dict[str, Any] = {}

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _load_env(self) -> dict[str, str]:
        cfg_path = self.base_dir / "allowlist.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
        safe_path = default_safe_path(self.user_home)
        env = dict(os.environ)
        env["HOME"] = str(self.user_home)
        env["PATH"] = safe_path
        if cfg.get("browser_mcp_profile"):
            env["BROWSER_MCP_PROFILE"] = str(cfg["browser_mcp_profile"])
        return env

    def ensure_started(self) -> None:
        with self._spawn_lock:
            if self.is_alive():
                return
            self._cleanup_locked()
            env = self._load_env()
            npx_bin = shutil.which("npx", path=env["PATH"]) or "npx"
            proc = subprocess.Popen(
                [npx_bin, "@agent360/browser-mcp@latest"],
                cwd=str(self.base_dir),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            self._proc = proc
            threading.Thread(target=self._stdout_reader, args=(proc,), daemon=True).start()
            threading.Thread(target=self._stderr_logger, args=(proc,), daemon=True).start()

            init_res = self._rpc_unlocked(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "gemini-folderbus-bridge", "version": "0.1.0"},
                },
                timeout_sec=25.0,
            )
            self.server_info = init_res.get("serverInfo", {})
            self._notify_unlocked("notifications/initialized", {})

    def _stdout_reader(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                req_id = msg.get("id")
                if isinstance(req_id, int):
                    with self._pending_lock:
                        slot = self._pending.get(req_id)
                        if slot is not None:
                            slot["response"] = msg
                            slot["event"].set()
        finally:
            with self._pending_lock:
                for slot in self._pending.values():
                    if "response" not in slot:
                        slot["response"] = {
                            "error": {"code": -32000, "message": "agent360 child process exited"}
                        }
                    slot["event"].set()

    def _stderr_logger(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        log_file = self.base_dir / "logs" / "agent360-stderr.log"
        try:
            for raw in proc.stderr:
                with log_file.open("a", encoding="utf-8", errors="replace") as f:
                    f.write(raw)
        except Exception:
            pass

    def _notify_unlocked(self, method: str, params: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            return
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params}, ensure_ascii=False) + "\n"
        with self._write_lock:
            self._proc.stdin.write(msg)
            self._proc.stdin.flush()

    def _rpc_unlocked(self, method: str, params: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError("MCP child process is not running")
        with self._pending_lock:
            req_id = self._next_id
            self._next_id += 1
            ev = threading.Event()
            slot: dict[str, Any] = {"event": ev}
            self._pending[req_id] = slot

        payload = (
            json.dumps(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
                ensure_ascii=False,
            )
            + "\n"
        )
        try:
            with self._write_lock:
                self._proc.stdin.write(payload)
                self._proc.stdin.flush()
            if not ev.wait(timeout=timeout_sec):
                raise TimeoutError(f"MCP '{method}' timed out after {timeout_sec}s")
            resp = slot.get("response", {})
            if "error" in resp:
                err = resp["error"]
                raise RuntimeError(f"MCP error {err.get('code')}: {err.get('message')}")
            return resp.get("result", {})
        finally:
            with self._pending_lock:
                self._pending.pop(req_id, None)

    def rpc(self, method: str, params: dict[str, Any], timeout_sec: float = 90.0) -> dict[str, Any]:
        self.ensure_started()
        return self._rpc_unlocked(method, params, timeout_sec=timeout_sec)

    def _cleanup_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def reset(self) -> None:
        with self._spawn_lock:
            self._cleanup_locked()


class BrowserBridgeDaemon:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()
        self.inbox = self.base_dir / "browser-inbox"
        self.proc = self.base_dir / "browser-processing"
        self.outbox = self.base_dir / "browser-outbox"
        self.shots = self.base_dir / "logs" / "screenshots"
        self.state = self.base_dir / "state"
        for d in (self.inbox, self.proc, self.outbox, self.shots, self.state):
            d.mkdir(parents=True, exist_ok=True)
        self.client = PersistentAgent360Client(self.base_dir)
        self._stop = threading.Event()

    def _format_tool_result(self, req_id: str, raw_res: dict[str, Any]) -> dict[str, Any]:
        is_error = bool(raw_res.get("isError", False))
        texts: list[str] = []
        saved_images: list[str] = []
        idx = 0

        for item in raw_res.get("content", []):
            itype = item.get("type")
            if itype == "text":
                texts.append(item.get("text", ""))
            elif itype == "image" and item.get("data"):
                idx += 1
                ext = "jpg" if "jpeg" in item.get("mimeType", "") else "png"
                img_path = self.shots / f"{req_id}-{idx}.{ext}"
                img_path.write_bytes(base64.b64decode(item["data"]))
                saved_images.append(str(img_path))

        combined_text = "\n".join(texts).strip()
        parsed_json: Any = None
        if combined_text.startswith("{") or combined_text.startswith("["):
            try:
                parsed_json = json.loads(combined_text)
            except json.JSONDecodeError:
                parsed_json = None

        out: dict[str, Any] = {"ok": not is_error, "isError": is_error, "text": combined_text}
        if parsed_json is not None:
            out["data"] = parsed_json
        if saved_images:
            out["saved_images"] = saved_images
        return out

    def handle_request_file(self, claimed: Path) -> None:
        req_id = claimed.stem
        t0 = time.time()
        try:
            req = json.loads(claimed.read_text(encoding="utf-8"))
            req_id = str(req.get("req_id") or req_id)
            action = str(req.get("action", "call")).strip()
            timeout_sec = min(300.0, max(5.0, float(req.get("timeout_sec", 90.0))))

            if action == "ping":
                res: dict[str, Any] = {
                    "ok": True,
                    "bridge_pid": os.getpid(),
                    "mcp_child_alive": self.client.is_alive(),
                    "server_info": self.client.server_info,
                }
            elif action == "list_tools":
                raw = self.client.rpc("tools/list", {}, timeout_sec=30.0)
                tools = raw.get("tools", [])
                atomic_write_json(self.base_dir / "logs" / "agent360-tools.json", {"tools": tools})
                res = {
                    "ok": True,
                    "count": len(tools),
                    "tools": [{"name": t.get("name"), "description": t.get("description", "")[:160]} for t in tools],
                }
            elif action == "reset_session":
                self.client.reset()
                res = {"ok": True, "status": "mcp_child_reset"}
            elif action == "call":
                tool_name = str(req.get("tool", "")).strip()
                if not tool_name.startswith("browser_"):
                    raise ValueError(f"Only 'browser_*' tools are permitted, got: '{tool_name}'")
                arguments = req.get("arguments") or {}
                if not isinstance(arguments, dict):
                    raise ValueError("'arguments' must be a JSON object")
                raw = self.client.rpc(
                    "tools/call",
                    {"name": tool_name, "arguments": arguments},
                    timeout_sec=timeout_sec,
                )
                res = self._format_tool_result(req_id, raw)
                res["tool"] = tool_name
            else:
                raise ValueError(f"Unknown browser bridge action: '{action}'")
        except Exception as e:
            res = {"ok": False, "isError": True, "error": f"{type(e).__name__}: {e}"}
        finally:
            claimed.unlink(missing_ok=True)

        res["req_id"] = req_id
        res["duration_ms"] = int((time.time() - t0) * 1000)
        res["completed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        atomic_write_json(self.outbox / f"{req_id}.json", res)

    def write_heartbeat(self) -> None:
        atomic_write_json(
            self.state / "browser-bridge-heartbeat.json",
            {
                "bridge_pid": os.getpid(),
                "updated_at": time.time(),
                "updated_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "mcp_child_alive": self.client.is_alive(),
                "server_info": self.client.server_info,
            },
        )

    def serve_forever(self) -> None:
        def _stop_handler(_sig: int, _frm: Any) -> None:
            self._stop.set()

        signal.signal(signal.SIGTERM, _stop_handler)
        signal.signal(signal.SIGINT, _stop_handler)

        for stranded in self.proc.glob("*.json"):
            try:
                os.replace(stranded, self.inbox / stranded.name)
            except OSError:
                pass

        self.write_heartbeat()
        print("AGENT360_BRIDGE_READY", flush=True)
        last_hb = time.time()

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            while not self._stop.is_set():
                for candidate in sorted(self.inbox.glob("*.json")):
                    if candidate.name.startswith("."):
                        continue
                    claimed = self.proc / candidate.name
                    try:
                        os.replace(candidate, claimed)
                    except OSError:
                        continue
                    pool.submit(self.handle_request_file, claimed)

                now = time.time()
                if now - last_hb >= 5.0:
                    self.write_heartbeat()
                    last_hb = now
                self._stop.wait(0.15)

        self.client.reset()


if __name__ == "__main__":
    daemon = BrowserBridgeDaemon(resolve_base_dir())
    daemon.serve_forever()
