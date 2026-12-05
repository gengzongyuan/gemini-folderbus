#!/usr/bin/env python3
"""
FolderBus Host Daemon
Watches inbox/*.json in a connected workspace folder, validates requests against allowlist.json,
and executes allowlisted commands (`argv`-only, zero shell-string injection) and persistent
`tmux` background services outside the desktop AI client's sandbox.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folderbus.common import (  # noqa: E402
    ANSI_RE,
    atomic_write_json,
    default_safe_path,
    expand_user_path,
    real_user_home,
    resolve_base_dir,
    tail_file,
)

SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$")

FORBIDDEN_ENV_KEYS = {
    "PATH",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "NODE_OPTIONS",
    "BASH_ENV",
    "ENV",
    "GIT_SSH_COMMAND",
    "GIT_EXEC_PATH",
}

PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def probe_network() -> bool:
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 443), ("223.5.5.5", 443), ("github.com", 443)):
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except OSError:
            continue
    return False


class AllowlistError(ValueError):
    pass


class FolderBusDaemon:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()
        self.user_home = real_user_home()
        self.config_path = self.base_dir / "allowlist.json"
        self.example_config_path = self.base_dir / "config" / "allowlist.example.json"
        self.log_pipe_script = Path(__file__).resolve().parent / "log_pipe.py"

        self.inbox_dir = self.base_dir / "inbox"
        self.proc_dir = self.base_dir / "processing"
        self.outbox_dir = self.base_dir / "outbox"
        self.logs_dir = self.base_dir / "logs"
        self.state_dir = self.base_dir / "state"
        self.worktrees_dir = self.base_dir / "worktrees"

        for d in (
            self.inbox_dir,
            self.proc_dir,
            self.outbox_dir,
            self.logs_dir,
            self.state_dir,
            self.worktrees_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass

        if not self.config_path.exists() and self.example_config_path.exists():
            shutil.copy2(self.example_config_path, self.config_path)

        self.started_at = time.time()
        self._stop_event = threading.Event()
        self._svc_lock = threading.Lock()
        self._fallback_procs: dict[str, dict[str, Any]] = {}
        self._net_cache: tuple[float, bool] = (0.0, False)

        cfg = self.load_config()
        safe_path = self._effective_safe_path(cfg)
        self.tmux_bin = shutil.which("tmux", path=safe_path) or "/opt/homebrew/bin/tmux"
        self.tmux_ok = self._probe_tmux(self._tmux_sock_path(cfg))

    def load_config(self) -> dict[str, Any]:
        if self.config_path.exists():
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        if self.example_config_path.exists():
            return json.loads(self.example_config_path.read_text(encoding="utf-8"))
        return {}

    def _effective_safe_path(self, cfg: dict[str, Any]) -> str:
        raw = cfg.get("safe_path")
        if not raw:
            return default_safe_path(self.user_home)
        parts = [str(expand_user_path(p, self.user_home)) if p.startswith("~") else p for p in raw.split(":")]
        return ":".join(parts)

    def _tmux_sock_path(self, cfg: dict[str, Any]) -> Path:
        raw = cfg.get("tmux_socket")
        if raw:
            return expand_user_path(str(raw), self.user_home)
        return self.state_dir / "tmux.sock"

    def _probe_tmux(self, sock_path: Path) -> bool:
        if not Path(self.tmux_bin).exists():
            return False
        probe_sock = sock_path.parent / f".probe-{os.getpid()}.sock"
        try:
            res = subprocess.run(
                [self.tmux_bin, "-S", str(probe_sock), "-f", "/dev/null", "start-server"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode != 0 and "Operation not permitted" in (res.stderr or ""):
                return False
            subprocess.run(
                [self.tmux_bin, "-S", str(probe_sock), "kill-server"],
                capture_output=True,
                timeout=2,
            )
            probe_sock.unlink(missing_ok=True)
            return res.returncode == 0
        except Exception:
            return False

    def get_network_ok(self, force: bool = False) -> bool:
        now = time.time()
        if not force and (now - self._net_cache[0]) < 30.0:
            return self._net_cache[1]
        ok = probe_network()
        self._net_cache = (now, ok)
        return ok

    def validate_and_resolve(
        self, cwd_raw: str, argv_raw: Any, extra_env_raw: Any = None
    ) -> tuple[Path, list[str], dict[str, str], dict[str, Any]]:
        cfg = self.load_config()
        denied = cfg.get("denied_path_fragments", [])

        if not cwd_raw or not isinstance(cwd_raw, str):
            raise AllowlistError("Missing required string field: 'cwd'")
        cwd = expand_user_path(cwd_raw, self.user_home)
        cwd_str = str(cwd)
        for frag in denied:
            if frag in cwd_str or frag in cwd_raw:
                raise AllowlistError(f"cwd rejected by denied_path_fragments ('{frag}'): {cwd_raw}")

        raw_roots = list(cfg.get("allowed_roots", []))
        # Always allow base_dir itself (for internal helpers & worktrees)
        allowed_roots = [expand_user_path(r, self.user_home) for r in raw_roots] + [self.base_dir]
        if not any(cwd == root or cwd.is_relative_to(root) for root in allowed_roots):
            raise AllowlistError(f"cwd '{cwd}' is outside allowed_roots")
        if not cwd.is_dir():
            raise AllowlistError(f"cwd directory does not exist: {cwd}")

        if not isinstance(argv_raw, list) or not argv_raw or not all(isinstance(x, str) for x in argv_raw):
            raise AllowlistError("'argv' must be a non-empty list of strings (shell strings are forbidden)")
        if len(argv_raw) > 64:
            raise AllowlistError("'argv' exceeds maximum 64 arguments")

        bin_name = argv_raw[0].strip()
        if "/" in bin_name or "\\" in bin_name:
            raise AllowlistError(f"Binary name '{bin_name}' must not contain path separators")
        if bin_name not in set(cfg.get("allowed_binaries", [])):
            raise AllowlistError(f"Binary '{bin_name}' is not in allowed_binaries")

        safe_path = self._effective_safe_path(cfg)
        resolved_bin = shutil.which(bin_name, path=safe_path)
        if not resolved_bin:
            raise AllowlistError(f"Binary '{bin_name}' not found in safe_path")

        for arg in argv_raw[1:]:
            for frag in denied:
                if frag in arg:
                    raise AllowlistError(f"Argument rejected by denied_path_fragments ('{frag}')")

        lower_argv = [a.lower() for a in argv_raw]
        for prefix in cfg.get("blocked_arg_prefixes", []):
            plen = len(prefix)
            if len(lower_argv) >= plen and lower_argv[:plen] == [p.lower() for p in prefix]:
                raise AllowlistError(f"Command rejected by blocked_arg_prefixes: {' '.join(prefix)}")
        if bin_name == "git" and len(lower_argv) >= 2 and lower_argv[1] == "push":
            if any(a in ("-f", "--force", "--force-with-lease") for a in lower_argv[2:]):
                raise AllowlistError("Force git push is blocked by allowlist")

        if cfg.get("block_inline_eval", True):
            if bin_name in ("python", "python3"):
                if any(a == "-c" or a.startswith("-c") for a in argv_raw[1:]):
                    raise AllowlistError("Inline 'python3 -c' is disabled; run a module (-m) or project file")
            if bin_name in ("node", "bun", "deno"):
                if any(a in ("-e", "--eval", "-p", "--print") for a in argv_raw[1:]):
                    raise AllowlistError(f"Inline '{bin_name} -e/--eval' is disabled; run a project script file")
            if bin_name == "uv" and "python" in argv_raw[1:] and "-c" in argv_raw[1:]:
                raise AllowlistError("Inline 'uv python -c' is disabled")

        try:
            username = pwd.getpwuid(os.getuid()).pw_name
        except Exception:
            username = os.environ.get("USER", "user")

        env: dict[str, str] = {
            "HOME": str(self.user_home),
            "USER": username,
            "LOGNAME": username,
            "PATH": safe_path,
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "TERM": "xterm-256color",
            "FOLDERBUS_HOME": str(self.base_dir),
        }
        for pk in PROXY_ENV_KEYS:
            if os.environ.get(pk):
                env[pk] = os.environ[pk]
        for k, v in cfg.get("extra_env", {}).items():
            env[str(k)] = str(v)

        if extra_env_raw is not None:
            if not isinstance(extra_env_raw, dict):
                raise AllowlistError("'env' must be an object mapping string keys to string values")
            for k, v in extra_env_raw.items():
                ks = str(k)
                if ks.upper() in FORBIDDEN_ENV_KEYS or ks in FORBIDDEN_ENV_KEYS:
                    raise AllowlistError(f"Environment variable '{ks}' cannot be overridden")
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", ks):
                    raise AllowlistError(f"Invalid environment variable key '{ks}'")
                vs = str(v)
                for frag in denied:
                    if frag in vs:
                        raise AllowlistError(f"Environment value for '{ks}' contains denied fragment '{frag}'")
                env[ks] = vs

        resolved_argv = [resolved_bin, *argv_raw[1:]]
        return cwd, resolved_argv, env, cfg

    def append_audit(self, record: dict[str, Any]) -> None:
        audit_file = self.logs_dir / "audit.jsonl"
        try:
            with audit_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def handle_run(self, job_id: str, job: dict[str, Any]) -> dict[str, Any]:
        cwd, resolved_argv, env, cfg = self.validate_and_resolve(
            job.get("cwd", ""), job.get("argv"), job.get("env")
        )
        max_timeout = int(cfg.get("max_timeout_sec", 600))
        default_timeout = int(cfg.get("default_timeout_sec", 120))
        timeout_sec = min(max_timeout, max(1, int(job.get("timeout_sec", default_timeout))))

        job_log = self.logs_dir / f"job-{job_id}.log"
        t0 = time.time()
        timed_out = False

        with job_log.open("w", encoding="utf-8") as lf:
            lf.write(f"$ (cd {shlex.quote(str(cwd))} && {shlex.join(resolved_argv)})\n\n")
            lf.flush()
            proc = subprocess.Popen(
                resolved_argv,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=lf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                exit_code = proc.wait(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    time.sleep(0.5)
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                exit_code = -124

        duration_ms = int((time.time() - t0) * 1000)
        tail_lines = int(job.get("tail_lines", 60))
        output_tail = tail_file(job_log, max_lines=tail_lines, max_chars=12000)
        return {
            "ok": (exit_code == 0 and not timed_out),
            "status": "timeout" if timed_out else ("passed" if exit_code == 0 else "failed"),
            "exit_code": exit_code,
            "timed_out": timed_out,
            "duration_ms": duration_ms,
            "cwd": str(cwd),
            "argv": job.get("argv"),
            "log_file": str(job_log),
            "output_tail": output_tail,
        }

    def _tmux_cmd(self, cfg: dict[str, Any], *args: str) -> subprocess.CompletedProcess[str]:
        sock = str(self._tmux_sock_path(cfg))
        return subprocess.run(
            [self.tmux_bin, "-S", sock, "-f", "/dev/null", *args],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def _ensure_tmux_session(self, cfg: dict[str, Any]) -> str:
        session = cfg.get("tmux_session", "folderbus")
        chk = self._tmux_cmd(cfg, "has-session", "-t", session)
        if chk.returncode != 0:
            self._tmux_cmd(
                cfg,
                "new-session",
                "-d",
                "-s",
                session,
                "-n",
                "_anchor",
                "/bin/sleep",
                "86400",
            )
            self._tmux_cmd(cfg, "set-option", "-g", "remain-on-exit", "on")
        return session

    def _get_tmux_window_info(self, cfg: dict[str, Any], service_name: str) -> dict[str, Any] | None:
        session = cfg.get("tmux_session", "folderbus")
        res = self._tmux_cmd(
            cfg,
            "list-panes",
            "-t",
            f"{session}:{service_name}",
            "-F",
            "#{pane_dead}|#{pane_pid}|#{pane_dead_status}|#{pane_current_command}",
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        parts = res.stdout.strip().splitlines()[0].split("|")
        while len(parts) < 4:
            parts.append("")
        dead = parts[0] == "1"
        return {
            "service_name": service_name,
            "backend": "tmux",
            "alive": not dead,
            "pane_pid": int(parts[1]) if parts[1].isdigit() else None,
            "exit_status": int(parts[2]) if (dead and parts[2].lstrip("-").isdigit()) else None,
            "current_command": parts[3],
        }

    def handle_service_start(self, job: dict[str, Any]) -> dict[str, Any]:
        svc_name = str(job.get("service_name", "")).strip()
        if not SERVICE_NAME_RE.match(svc_name) or svc_name == "_anchor":
            raise AllowlistError(
                "Invalid 'service_name' (use 1-40 chars: letters, digits, '.', '_', '-'; '_anchor' reserved)"
            )
        cwd, resolved_argv, env, cfg = self.validate_and_resolve(
            job.get("cwd", ""), job.get("argv"), job.get("env")
        )
        restart = bool(job.get("restart", False))
        ready_pattern = job.get("ready_pattern")
        ready_re = re.compile(str(ready_pattern)) if ready_pattern else None
        ready_timeout = min(60.0, max(0.5, float(job.get("ready_timeout_sec", 8.0))))
        log_path = self.logs_dir / f"{svc_name}.log"
        max_log_bytes = int(cfg.get("max_log_bytes", 5 * 1024 * 1024))

        with self._svc_lock:
            if self.tmux_ok:
                session = self._ensure_tmux_session(cfg)
                sock = str(self._tmux_sock_path(cfg))
                existing = self._get_tmux_window_info(cfg, svc_name)
                if existing and existing["alive"] and not restart:
                    return {
                        "ok": True,
                        "status": "already_running",
                        "backend": "tmux",
                        "service_name": svc_name,
                        "pane_pid": existing["pane_pid"],
                        "log_file": str(log_path),
                        "attach_cmd": f"{self.tmux_bin} -S {shlex.quote(sock)} attach -t {session}:{svc_name}",
                        "log_tail": tail_file(log_path, max_lines=40),
                    }
                if existing:
                    self._tmux_cmd(cfg, "send-keys", "-t", f"{session}:{svc_name}", "C-c")
                    time.sleep(0.3)
                    self._tmux_cmd(cfg, "kill-window", "-t", f"{session}:{svc_name}")

                start_offset = log_path.stat().st_size if log_path.exists() else 0
                self._tmux_cmd(
                    cfg,
                    "new-window",
                    "-d",
                    "-t",
                    session,
                    "-n",
                    svc_name,
                    "-c",
                    str(cwd),
                    "/bin/sleep",
                    "300",
                )
                pipe_cmd = (
                    f"{shlex.quote(sys.executable)} {shlex.quote(str(self.log_pipe_script))} "
                    f"{shlex.quote(str(log_path))} {max_log_bytes}"
                )
                self._tmux_cmd(cfg, "pipe-pane", "-t", f"{session}:{svc_name}", "-o", pipe_cmd)

                env_flags: list[str] = []
                for k, v in env.items():
                    env_flags.extend(["-e", f"{k}={v}"])
                self._tmux_cmd(
                    cfg,
                    "respawn-pane",
                    "-k",
                    "-t",
                    f"{session}:{svc_name}",
                    "-c",
                    str(cwd),
                    *env_flags,
                    shlex.join(resolved_argv),
                )
                attach_cmd = f"{self.tmux_bin} -S {shlex.quote(sock)} attach -t {session}:{svc_name}"
                check_alive_fn = lambda: self._get_tmux_window_info(cfg, svc_name)
            else:
                existing_fb = self._fallback_procs.get(svc_name)
                if existing_fb and existing_fb["proc"].poll() is None and not restart:
                    return {
                        "ok": True,
                        "status": "already_running",
                        "backend": "popen_fallback",
                        "service_name": svc_name,
                        "pane_pid": existing_fb["proc"].pid,
                        "log_file": str(log_path),
                        "attach_cmd": f"tail -f {shlex.quote(str(log_path))}",
                        "log_tail": tail_file(log_path, max_lines=40),
                    }
                if existing_fb and existing_fb["proc"].poll() is None:
                    self._stop_fallback_proc(svc_name)

                start_offset = log_path.stat().st_size if log_path.exists() else 0
                proc = subprocess.Popen(
                    resolved_argv,
                    cwd=str(cwd),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                t = threading.Thread(
                    target=self._stream_pipe_to_log,
                    args=(proc.stdout, log_path, max_log_bytes),
                    daemon=True,
                )
                t.start()
                self._fallback_procs[svc_name] = {
                    "proc": proc,
                    "cwd": str(cwd),
                    "argv": job.get("argv"),
                    "started_at": time.time(),
                }
                attach_cmd = f"tail -f {shlex.quote(str(log_path))}"

                def check_alive_fn() -> dict[str, Any] | None:
                    rc = proc.poll()
                    return {
                        "service_name": svc_name,
                        "backend": "popen_fallback",
                        "alive": rc is None,
                        "pane_pid": proc.pid,
                        "exit_status": rc,
                    }

        deadline = time.time() + ready_timeout
        matched_line: str | None = None
        last_info = check_alive_fn()
        while time.time() < deadline:
            last_info = check_alive_fn()
            if not last_info or not last_info["alive"]:
                break
            recent = tail_file(log_path, max_lines=80, start_offset=start_offset)
            if ready_re and recent:
                for line in recent.splitlines():
                    if ready_re.search(line):
                        matched_line = line.strip()
                        break
                if matched_line is not None:
                    break
            elif not ready_re and (time.time() - (deadline - ready_timeout)) >= 1.2:
                break
            time.sleep(0.2)

        last_info = check_alive_fn()
        alive = bool(last_info and last_info["alive"])
        return {
            "ok": alive,
            "status": "running" if alive else "crashed_on_startup",
            "backend": "tmux" if self.tmux_ok else "popen_fallback",
            "service_name": svc_name,
            "pane_pid": last_info.get("pane_pid") if last_info else None,
            "exit_status": last_info.get("exit_status") if last_info else None,
            "ready_matched": matched_line is not None,
            "matched_line": matched_line,
            "cwd": str(cwd),
            "argv": job.get("argv"),
            "log_file": str(log_path),
            "attach_cmd": attach_cmd,
            "log_tail": tail_file(log_path, max_lines=45, start_offset=start_offset),
        }

    def _stream_pipe_to_log(self, pipe: Any, log_path: Path, max_bytes: int) -> None:
        header = f"\n=== [folderbus fallback stream opened at {time.strftime('%Y-%m-%d %H:%M:%S')}] ===\n"
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            f.write(header)
            f.flush()
        try:
            while True:
                chunk = pipe.read1(4096) if hasattr(pipe, "read1") else pipe.read(1024)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                clean = ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
                if log_path.exists() and log_path.stat().st_size >= max_bytes:
                    bak = log_path.with_suffix(".log.1")
                    if bak.exists():
                        bak.unlink()
                    log_path.replace(bak)
                with log_path.open("a", encoding="utf-8", errors="replace") as f:
                    f.write(clean)
                    f.flush()
        except Exception:
            pass

    def _stop_fallback_proc(self, svc_name: str) -> bool:
        entry = self._fallback_procs.pop(svc_name, None)
        if not entry:
            return False
        proc = entry["proc"]
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            except ProcessLookupError:
                pass
        return True

    def list_services(self, tail_lines: int = 25, filter_name: str | None = None) -> list[dict[str, Any]]:
        cfg = self.load_config()
        items: list[dict[str, Any]] = []
        if self.tmux_ok:
            session = cfg.get("tmux_session", "folderbus")
            res = self._tmux_cmd(cfg, "list-windows", "-t", session, "-F", "#{window_name}")
            if res.returncode == 0:
                for win in res.stdout.strip().splitlines():
                    win = win.strip()
                    if not win or win == "_anchor":
                        continue
                    if filter_name and win != filter_name:
                        continue
                    info = self._get_tmux_window_info(cfg, win)
                    if info:
                        lp = self.logs_dir / f"{win}.log"
                        info["log_file"] = str(lp)
                        if tail_lines > 0:
                            info["log_tail"] = tail_file(lp, max_lines=tail_lines)
                        items.append(info)
        else:
            for name, entry in list(self._fallback_procs.items()):
                if filter_name and name != filter_name:
                    continue
                rc = entry["proc"].poll()
                lp = self.logs_dir / f"{name}.log"
                info = {
                    "service_name": name,
                    "backend": "popen_fallback",
                    "alive": rc is None,
                    "pane_pid": entry["proc"].pid,
                    "exit_status": rc,
                    "log_file": str(lp),
                }
                if tail_lines > 0:
                    info["log_tail"] = tail_file(lp, max_lines=tail_lines)
                items.append(info)
        return items

    def handle_service_status(self, job: dict[str, Any]) -> dict[str, Any]:
        filter_name = job.get("service_name")
        tail_lines = min(200, max(0, int(job.get("tail_lines", 30))))
        services = self.list_services(tail_lines=tail_lines, filter_name=filter_name)
        return {
            "ok": True,
            "status": "ok",
            "backend": "tmux" if self.tmux_ok else "popen_fallback",
            "services": services,
        }

    def handle_service_stop(self, job: dict[str, Any]) -> dict[str, Any]:
        svc_name = str(job.get("service_name", "")).strip()
        if not SERVICE_NAME_RE.match(svc_name) or svc_name == "_anchor":
            raise AllowlistError("Invalid 'service_name'")
        cfg = self.load_config()
        stopped = False
        with self._svc_lock:
            if self.tmux_ok:
                session = cfg.get("tmux_session", "folderbus")
                existing = self._get_tmux_window_info(cfg, svc_name)
                if existing:
                    if existing["alive"] and existing.get("pane_pid"):
                        self._tmux_cmd(cfg, "send-keys", "-t", f"{session}:{svc_name}", "C-c")
                        for _ in range(12):
                            time.sleep(0.2)
                            chk = self._get_tmux_window_info(cfg, svc_name)
                            if not chk or not chk["alive"]:
                                break
                    self._tmux_cmd(cfg, "kill-window", "-t", f"{session}:{svc_name}")
                    stopped = True
            else:
                stopped = self._stop_fallback_proc(svc_name)
        return {
            "ok": True,
            "status": "stopped" if stopped else "not_found",
            "service_name": svc_name,
        }

    def handle_ping(self) -> dict[str, Any]:
        net_ok = self.get_network_ok(force=True)
        services = self.list_services(tail_lines=0)
        return {
            "ok": True,
            "status": "alive",
            "pid": os.getpid(),
            "uptime_sec": round(time.time() - self.started_at, 1),
            "tmux_ok": self.tmux_ok,
            "network_ok": net_ok,
            "active_services": [s["service_name"] for s in services if s.get("alive")],
            "base_dir": str(self.base_dir),
        }

    def process_job_file(self, claimed_path: Path) -> None:
        job_id = claimed_path.stem
        t0 = time.time()
        try:
            job = json.loads(claimed_path.read_text(encoding="utf-8"))
            job_id = str(job.get("job_id") or job_id)
            action = str(job.get("action", "run")).strip()

            if action == "ping":
                res = self.handle_ping()
            elif action == "run":
                res = self.handle_run(job_id, job)
            elif action == "service_start":
                res = self.handle_service_start(job)
            elif action == "service_status":
                res = self.handle_service_status(job)
            elif action == "service_stop":
                res = self.handle_service_stop(job)
            else:
                raise AllowlistError(f"Unknown action '{action}'")
        except AllowlistError as e:
            res = {"ok": False, "status": "rejected_by_allowlist", "error": str(e)}
        except Exception as e:
            res = {"ok": False, "status": "daemon_error", "error": f"{type(e).__name__}: {e}"}
        finally:
            claimed_path.unlink(missing_ok=True)

        res["job_id"] = job_id
        res["completed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        atomic_write_json(self.outbox_dir / f"{job_id}.json", res)
        self.append_audit(
            {
                "ts": res["completed_at"],
                "job_id": job_id,
                "status": res.get("status"),
                "ok": res.get("ok"),
                "elapsed_ms": int((time.time() - t0) * 1000),
            }
        )

    def write_heartbeat(self) -> None:
        services = self.list_services(tail_lines=0)
        atomic_write_json(
            self.state_dir / "heartbeat.json",
            {
                "pid": os.getpid(),
                "started_at": self.started_at,
                "updated_at": time.time(),
                "updated_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "tmux_ok": self.tmux_ok,
                "network_ok": self.get_network_ok(force=False),
                "services": services,
            },
        )

    def cleanup_old_outbox(self) -> None:
        cutoff = time.time() - 86400
        for f in self.outbox_dir.glob("*.json"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    def serve_forever(self) -> None:
        def _sig_handler(_signum: int, _frame: Any) -> None:
            self._stop_event.set()

        signal.signal(signal.SIGTERM, _sig_handler)
        signal.signal(signal.SIGINT, _sig_handler)

        for stranded in self.proc_dir.glob("*.json"):
            try:
                os.replace(stranded, self.inbox_dir / stranded.name)
            except OSError:
                pass

        self.get_network_ok(force=True)
        self.write_heartbeat()
        last_hb = time.time()
        last_gc = time.time()

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            while not self._stop_event.is_set():
                for candidate in sorted(self.inbox_dir.glob("*.json")):
                    if candidate.name.startswith("."):
                        continue
                    claimed = self.proc_dir / candidate.name
                    try:
                        os.replace(candidate, claimed)
                    except OSError:
                        continue
                    pool.submit(self.process_job_file, claimed)

                now = time.time()
                if now - last_hb >= 5.0:
                    self.write_heartbeat()
                    last_hb = now
                if now - last_gc >= 600.0:
                    self.cleanup_old_outbox()
                    last_gc = now

                self._stop_event.wait(0.2)

        for name in list(self._fallback_procs.keys()):
            self._stop_fallback_proc(name)


def main() -> int:
    parser = argparse.ArgumentParser(description="FolderBus File-IPC Daemon")
    parser.add_argument("--base-dir", default=None, help="Override FOLDERBUS_HOME directory")
    args = parser.parse_args()
    daemon = FolderBusDaemon(resolve_base_dir(args.base_dir))
    daemon.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
