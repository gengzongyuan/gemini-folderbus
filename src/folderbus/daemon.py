#!/usr/bin/env python3
"""
FolderBus Host Daemon (v2.0)
- Dual security modes: `permissive` (default allow any local CLI + high-risk denylist circuit breaker)
  or `allowlist` (strict allowed_binaries mode).
- Dynamic login shell PATH sync (`/bin/zsh -lic`) + common fallback directories + automatic 0-restart
  PATH refresh & single retry when a newly installed CLI tool is not found.
- Structured `argv` execution (`shell=False`) and persistent `tmux` background service supervision.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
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
    contains_denied_path_fragment,
    expand_user_path,
    extract_login_shell_path,
    fallback_common_dirs,
    real_user_home,
    real_username,
    resolve_base_dir,
    tail_file,
)

SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$")
SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")

BUILTIN_PRIV_BINS = {"sudo", "su", "csrutil", "dscl", "visudo", "doas", "pkexec"}
BUILTIN_POWER_BINS = {"shutdown", "reboot", "halt", "poweroff"}
TRANSPARENT_WRAPPERS = {"env", "command", "nohup", "nice", "time", "arch", "xcrun"}
SHELL_BINS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}

FORBIDDEN_ENV_KEYS = {
    "PATH",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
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


class DenylistError(AllowlistError):
    pass


class CommandNotFoundError(AllowlistError):
    def __init__(self, message: str, refreshed: bool = False) -> None:
        super().__init__(message)
        self.refreshed = refreshed


def unwrap_command_tokens(argv: list[str]) -> list[str]:
    """Strip leading wrapper commands (env, nice, nohup, command, time) to inspect the real target binary."""
    idx = 0
    n = len(argv)
    while idx < n:
        head = Path(argv[idx].strip()).name.lower()
        if head not in TRANSPARENT_WRAPPERS:
            break
        idx += 1
        if head == "env":
            while idx < n:
                tok = argv[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in ("-u", "-C", "-S") and (idx + 1) < n:
                    idx += 2
                    continue
                if tok.startswith("-") or ("=" in tok and not tok.startswith("=")):
                    idx += 1
                    continue
                break
        else:
            while idx < n and argv[idx].startswith("-"):
                if argv[idx] == "--":
                    idx += 1
                    break
                idx += 1
    return argv[idx:] if idx < n else argv


def check_rm_safety(cmd_argv: list[str], cwd: Path, user_home: Path) -> None:
    """Block rm targeting /, ~, $HOME, /Users, or user home root while allowing normal project cleanups."""
    targets: list[str] = []
    after_ddash = False
    for tok in cmd_argv[1:]:
        if after_ddash:
            targets.append(tok)
        elif tok == "--":
            after_ddash = True
        elif tok.startswith("-") and len(tok) > 1:
            continue
        else:
            targets.append(tok)

    home_resolved = user_home.resolve()
    username = home_resolved.name
    protected_paths = {
        Path("/"),
        Path("/Users"),
        Path("/home"),
        home_resolved,
        Path("/System"),
        Path("/Applications"),
        Path("/Library"),
        Path("/Volumes"),
        Path("/tmp"),
        Path("/private/tmp"),
        Path("/var"),
        Path("/private/var"),
        Path("/etc"),
        Path("/private/etc"),
        Path("/dev"),
    }
    protected_strs = {str(p) for p in protected_paths} | {str(user_home)}
    raw_home_tokens = {
        "/",
        "~",
        "$HOME",
        "${HOME}",
        f"~{username}",
        "/Users",
        "/home",
        str(user_home).rstrip("/"),
        str(home_resolved).rstrip("/"),
    }

    for raw_t in targets:
        stripped = raw_t.strip()
        if not stripped:
            continue
        no_slash = stripped.rstrip("/") or "/"
        if no_slash in raw_home_tokens:
            raise DenylistError(
                f"Blocked by high-risk denylist: refusing 'rm' on protected root/home target '{raw_t}'"
            )
        if no_slash.endswith("/*"):
            parent_tok = no_slash[:-2] or "/"
            if parent_tok in raw_home_tokens:
                raise DenylistError(
                    f"Blocked by high-risk denylist: refusing wildcard 'rm' directly under protected root/home '{raw_t}'"
                )

        expanded = stripped
        if expanded == "~" or expanded.startswith("~/"):
            expanded = str(home_resolved) + expanded[1:]
        elif expanded == f"~{username}" or expanded.startswith(f"~{username}/"):
            expanded = str(home_resolved) + expanded[len(username) + 1 :]
        expanded = expanded.replace("${HOME}", str(home_resolved)).replace("$HOME", str(home_resolved))

        cand_norm = os.path.normpath(os.path.join(str(cwd), expanded))
        try:
            cand_resolved = str(
                (cwd / expanded).resolve() if not os.path.isabs(expanded) else Path(expanded).resolve()
            )
        except OSError:
            cand_resolved = cand_norm

        if cand_norm in protected_strs or cand_resolved in protected_strs:
            raise DenylistError(
                f"Blocked by high-risk denylist: refusing 'rm' on protected directory '{raw_t}' (resolved to {cand_resolved})"
            )


def check_high_risk_denylist(
    argv_raw: list[str], cwd: Path, user_home: Path, cfg: dict[str, Any], _depth: int = 0
) -> None:
    """Enforce high-risk circuit breaker rules across direct commands, wrappers, and shell -c strings."""
    if not argv_raw or _depth > 3:
        return

    cmd_argv = unwrap_command_tokens(argv_raw)
    if not cmd_argv:
        return

    base_bin = Path(cmd_argv[0].strip()).name.lower()
    sub_args = cmd_argv[1:]
    lower_sub = [a.lower() for a in sub_args]

    custom_denied = {str(x).strip().lower() for x in cfg.get("denied_binaries", []) if str(x).strip()}
    if base_bin in BUILTIN_PRIV_BINS:
        raise DenylistError(
            f"Blocked by high-risk denylist: '{base_bin}' (privilege escalation / system directory command is forbidden)"
        )
    if base_bin in BUILTIN_POWER_BINS:
        raise DenylistError(
            f"Blocked by high-risk denylist: '{base_bin}' (system shutdown/reboot command is forbidden)"
        )
    if base_bin in custom_denied:
        raise DenylistError(f"Blocked by high-risk denylist: binary '{base_bin}' is in denied_binaries")
    if base_bin == "launchctl" and lower_sub and lower_sub[0] in ("reboot", "halt", "userspace-reboot"):
        raise DenylistError(f"Blocked by high-risk denylist: 'launchctl {sub_args[0]}' is forbidden")

    if base_bin == "security":
        for a in lower_sub:
            if a in ("dump-keychain", "export"):
                raise DenylistError(
                    f"Blocked by high-risk denylist: 'security {a}' (keychain secret dump/export is forbidden)"
                )
        if any(a in ("find-generic-password", "find-internet-password") for a in lower_sub):
            has_secret_flag = any(
                (a in ("-w", "-g"))
                or (a.startswith("-") and not a.startswith("--") and ("w" in a[1:] or "g" in a[1:]))
                for a in sub_args
            )
            if has_secret_flag:
                raise DenylistError(
                    "Blocked by high-risk denylist: 'security find-*-password -w/-g' (plaintext password export is forbidden)"
                )

    if base_bin == "mkfs" or base_bin.startswith(("mkfs.", "mkfs_", "newfs")):
        raise DenylistError(
            f"Blocked by high-risk denylist: '{base_bin}' (filesystem formatting command is forbidden)"
        )

    if base_bin == "diskutil":
        for a in lower_sub:
            if a.startswith("erase") or a in (
                "secureerase",
                "zerodisk",
                "randomdisk",
                "partitiondisk",
                "deletecontainer",
            ):
                raise DenylistError(
                    f"Blocked by high-risk denylist: 'diskutil {a}' (destructive disk erase/partition is forbidden)"
                )

    if base_bin == "dd":
        for idx, arg in enumerate(sub_args):
            target_dev = ""
            if arg.lower().startswith("of="):
                target_dev = arg[3:].strip()
            elif arg in ("-of", "of") and (idx + 1) < len(sub_args):
                target_dev = sub_args[idx + 1].strip()
            if target_dev and re.match(r"^/(?:private/)?dev/(?:r?disk|sd|nvme|loop)", target_dev, re.IGNORECASE):
                raise DenylistError(
                    f"Blocked by high-risk denylist: 'dd of={target_dev}' (raw disk block write is forbidden)"
                )

    if base_bin == "rm":
        check_rm_safety(cmd_argv, cwd=cwd, user_home=user_home)

    if base_bin in SHELL_BINS:
        for idx, tok in enumerate(sub_args):
            is_c_flag = (tok == "-c") or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:])
            if is_c_flag and (idx + 1) < len(sub_args):
                script_str = sub_args[idx + 1]
                for seg in SHELL_SPLIT_RE.split(script_str):
                    seg = seg.strip()
                    if not seg:
                        continue
                    try:
                        seg_tokens = shlex.split(seg)
                    except ValueError:
                        seg_tokens = seg.split()
                    if seg_tokens:
                        check_high_risk_denylist(seg_tokens, cwd=cwd, user_home=user_home, cfg=cfg, _depth=_depth + 1)
                break


class FolderBusDaemon:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()
        self.user_home = real_user_home()
        self.username = real_username()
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
        self._path_lock = threading.Lock()
        self._fallback_procs: dict[str, dict[str, Any]] = {}
        self._net_cache: tuple[float, bool] = (0.0, False)

        self._dynamic_path: str = ""
        self._login_shell_synced: bool = False
        self._path_refreshed_at: float = 0.0
        self._path_refresh_count: int = 0
        self._last_refresh_reason: str = "init"

        self.refresh_login_path(reason="startup")

        cfg = self.load_config()
        eff_path = self.get_effective_path(cfg)
        self.tmux_bin = shutil.which("tmux", path=eff_path) or "/opt/homebrew/bin/tmux"
        self.tmux_ok = self._probe_tmux(self._tmux_sock_path(cfg))

    def load_config(self) -> dict[str, Any]:
        if self.config_path.exists():
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        if self.example_config_path.exists():
            return json.loads(self.example_config_path.read_text(encoding="utf-8"))
        return {}

    def security_mode(self, cfg: dict[str, Any] | None = None) -> str:
        c = cfg if cfg is not None else self.load_config()
        mode = str(c.get("security_mode", "permissive")).strip().lower()
        return "allowlist" if mode == "allowlist" else "permissive"

    def refresh_login_path(self, reason: str = "manual") -> str:
        cfg = self.load_config()
        extracted, synced = extract_login_shell_path(self.user_home, self.username, timeout_sec=3.0)

        prepend_dirs = [str(expand_user_path(p, self.user_home)) for p in cfg.get("prepend_path", []) if p]
        login_dirs = [p.strip() for p in extracted.split(":") if p.strip()] if extracted else []
        extra_cfg_dirs = [str(expand_user_path(p, self.user_home)) for p in cfg.get("extra_path_dirs", []) if p]
        fb_dirs = fallback_common_dirs(self.user_home)

        legacy_safe = cfg.get("safe_path", "")
        legacy_dirs = [
            str(expand_user_path(p.strip(), self.user_home)) if p.strip().startswith("~") else p.strip()
            for p in legacy_safe.split(":")
            if p.strip()
        ]
        env_dirs = [p.strip() for p in os.environ.get("PATH", "").split(":") if p.strip()]

        merged: list[str] = []
        for raw_p in prepend_dirs + login_dirs + extra_cfg_dirs + fb_dirs + legacy_dirs + env_dirs:
            if raw_p and raw_p not in merged:
                merged.append(raw_p)

        new_path = ":".join(merged)
        with self._path_lock:
            self._dynamic_path = new_path
            self._login_shell_synced = synced
            self._path_refreshed_at = time.time()
            self._path_refresh_count += 1
            self._last_refresh_reason = reason
        return new_path

    def get_effective_path(self, cfg: dict[str, Any] | None = None) -> str:
        with self._path_lock:
            current = self._dynamic_path
        if not current:
            current = self.refresh_login_path(reason="lazy_init")
        if cfg and cfg.get("prepend_path"):
            prep = [str(expand_user_path(p, self.user_home)) for p in cfg["prepend_path"] if p]
            parts = prep + [p for p in current.split(":") if p and p not in prep]
            return ":".join(parts)
        return current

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

    def _resolve_binary(self, bin_name: str, cwd: Path, mode: str, cfg: dict[str, Any]) -> tuple[str, str, bool]:
        eff_path = self.get_effective_path(cfg)
        did_refresh = False

        if "/" in bin_name or "\\" in bin_name:
            if mode == "allowlist":
                raise AllowlistError(f"Binary name '{bin_name}' must not contain path separators in allowlist mode")
            cand = expand_user_path(bin_name, self.user_home) if bin_name.startswith(("~", "$")) else (
                (cwd / bin_name).resolve() if not os.path.isabs(bin_name) else Path(bin_name).resolve()
            )
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand), eff_path, False
            eff_path = self.refresh_login_path(reason=f"path_bin_miss:{bin_name}")
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand), eff_path, True
            raise CommandNotFoundError(f"Executable '{bin_name}' not found or not executable", refreshed=True)

        if mode == "allowlist":
            if bin_name not in set(cfg.get("allowed_binaries", [])):
                raise AllowlistError(f"Binary '{bin_name}' is not in allowed_binaries (security_mode=allowlist)")

        resolved = shutil.which(bin_name, path=eff_path)
        if not resolved:
            eff_path = self.refresh_login_path(reason=f"which_miss:{bin_name}")
            did_refresh = True
            resolved = shutil.which(bin_name, path=eff_path)

        if not resolved:
            raise CommandNotFoundError(
                f"Command '{bin_name}' not found even after refreshing login PATH", refreshed=did_refresh
            )
        return resolved, eff_path, did_refresh

    def validate_and_resolve(
        self, cwd_raw: str, argv_raw: Any, extra_env_raw: Any = None
    ) -> tuple[Path, list[str], dict[str, str], dict[str, Any], bool]:
        cfg = self.load_config()
        mode = self.security_mode(cfg)
        denied = cfg.get("denied_path_fragments", [])

        if not cwd_raw or not isinstance(cwd_raw, str):
            raise AllowlistError("Missing required string field: 'cwd'")
        cwd = expand_user_path(cwd_raw, self.user_home)
        hit_cwd = contains_denied_path_fragment(str(cwd), denied) or contains_denied_path_fragment(cwd_raw, denied)
        if hit_cwd:
            raise AllowlistError(f"cwd rejected by denied_path_fragments ('{hit_cwd}'): {cwd_raw}")

        raw_roots = list(cfg.get("allowed_roots", []))
        allowed_roots = [expand_user_path(r, self.user_home) for r in raw_roots] + [self.base_dir]
        if not any(cwd == root or cwd.is_relative_to(root) for root in allowed_roots):
            raise AllowlistError(f"cwd '{cwd}' is outside allowed_roots")
        if not cwd.is_dir():
            raise AllowlistError(f"cwd directory does not exist: {cwd}")

        if not isinstance(argv_raw, list) or not argv_raw or not all(isinstance(x, str) for x in argv_raw):
            raise AllowlistError("'argv' must be a non-empty list of strings (shell strings are forbidden)")
        if len(argv_raw) > 128:
            raise AllowlistError("'argv' exceeds maximum 128 arguments")

        check_high_risk_denylist(argv_raw, cwd=cwd, user_home=self.user_home, cfg=cfg)

        for arg in argv_raw[1:]:
            hit_arg = contains_denied_path_fragment(arg, denied)
            if hit_arg:
                raise AllowlistError(f"Argument rejected by denied_path_fragments ('{hit_arg}')")

        bin_name = argv_raw[0].strip()
        base_bin = Path(bin_name).name

        lower_argv = [a.lower() for a in argv_raw]
        for prefix in cfg.get("blocked_arg_prefixes", []):
            plen = len(prefix)
            if len(lower_argv) >= plen and lower_argv[:plen] == [p.lower() for p in prefix]:
                raise AllowlistError(f"Command rejected by blocked_arg_prefixes: {' '.join(prefix)}")
        if mode == "allowlist" and base_bin == "git" and len(lower_argv) >= 2 and lower_argv[1] == "push":
            if any(a in ("-f", "--force", "--force-with-lease") for a in lower_argv[2:]):
                raise AllowlistError("Force git push is blocked in allowlist mode")

        default_block_eval = mode == "allowlist"
        if cfg.get("block_inline_eval", default_block_eval):
            if base_bin in ("python", "python3"):
                if any(a == "-c" or a.startswith("-c") for a in argv_raw[1:]):
                    raise AllowlistError("Inline 'python3 -c' is disabled; run a module (-m) or project file")
            if base_bin in ("node", "bun", "deno"):
                if any(a in ("-e", "--eval", "-p", "--print") for a in argv_raw[1:]):
                    raise AllowlistError(f"Inline '{base_bin} -e/--eval' is disabled; run a project script file")
            if base_bin == "uv" and "python" in argv_raw[1:] and "-c" in argv_raw[1:]:
                raise AllowlistError("Inline 'uv python -c' is disabled")

        resolved_bin, eff_path, did_refresh = self._resolve_binary(bin_name, cwd=cwd, mode=mode, cfg=cfg)

        env: dict[str, str] = {
            "HOME": str(self.user_home),
            "USER": self.username,
            "LOGNAME": self.username,
            "PATH": eff_path,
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
                hit_env = contains_denied_path_fragment(vs, denied)
                if hit_env:
                    raise AllowlistError(f"Environment value for '{ks}' contains denied fragment '{hit_env}'")
                env[ks] = vs

        resolved_argv = [resolved_bin, *argv_raw[1:]]
        return cwd, resolved_argv, env, cfg, did_refresh

    def append_audit(self, record: dict[str, Any]) -> None:
        audit_file = self.logs_dir / "audit.jsonl"
        try:
            with audit_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _exec_once(
        self, cwd: Path, resolved_argv: list[str], env: dict[str, str], job_log: Path, timeout_sec: int, append: bool = False
    ) -> tuple[int, bool]:
        timed_out = False
        mode = "a" if append else "w"
        with job_log.open(mode, encoding="utf-8") as lf:
            if append:
                lf.write("\n--- [folderbus: auto-refreshed login PATH and retrying once] ---\n")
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
        return exit_code, timed_out

    def handle_run(self, job_id: str, job: dict[str, Any]) -> dict[str, Any]:
        cwd, resolved_argv, env, cfg, did_refresh = self.validate_and_resolve(
            job.get("cwd", ""), job.get("argv"), job.get("env")
        )
        max_timeout = int(cfg.get("max_timeout_sec", 600))
        default_timeout = int(cfg.get("default_timeout_sec", 120))
        timeout_sec = min(max_timeout, max(1, int(job.get("timeout_sec", default_timeout))))

        job_log = self.logs_dir / f"job-{job_id}.log"
        t0 = time.time()

        try:
            exit_code, timed_out = self._exec_once(cwd, resolved_argv, env, job_log, timeout_sec, append=False)
        except FileNotFoundError:
            if not did_refresh:
                new_path = self.refresh_login_path(reason=f"popen_fnf:{job.get('argv', [''])[0]}")
                did_refresh = True
                env["PATH"] = new_path
                cwd, resolved_argv, env, cfg, _ = self.validate_and_resolve(
                    job.get("cwd", ""), job.get("argv"), job.get("env")
                )
                exit_code, timed_out = self._exec_once(cwd, resolved_argv, env, job_log, timeout_sec, append=True)
            else:
                raise

        tail_lines = int(job.get("tail_lines", 60))
        output_tail = tail_file(job_log, max_lines=tail_lines, max_chars=12000)

        if (
            not timed_out
            and exit_code != 0
            and not did_refresh
            and (exit_code == 127 or "command not found" in output_tail.lower())
        ):
            new_path = self.refresh_login_path(reason=f"subcmd_not_found:{job.get('argv', [''])[0]}")
            did_refresh = True
            env["PATH"] = new_path
            exit_code, timed_out = self._exec_once(cwd, resolved_argv, env, job_log, timeout_sec, append=True)
            output_tail = tail_file(job_log, max_lines=tail_lines, max_chars=12000)

        duration_ms = int((time.time() - t0) * 1000)
        res: dict[str, Any] = {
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
        if did_refresh:
            res["path_auto_refreshed"] = True
        return res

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
        cwd, resolved_argv, env, cfg, did_refresh = self.validate_and_resolve(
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
        out: dict[str, Any] = {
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
        if did_refresh:
            out["path_auto_refreshed"] = True
        return out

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

    def handle_env_check(self, job: dict[str, Any]) -> dict[str, Any]:
        if job.get("refresh"):
            self.refresh_login_path(reason="env_check_refresh")
        cfg = self.load_config()
        mode = self.security_mode(cfg)
        eff_path = self.get_effective_path(cfg)
        path_entries = [p for p in eff_path.split(":") if p]

        with self._path_lock:
            synced = self._login_shell_synced
            refreshed_at = self._path_refreshed_at
            refresh_count = self._path_refresh_count
            last_reason = self._last_refresh_reason

        probe_bins = (
            "docker",
            "docker-compose",
            "orbctl",
            "kubectl",
            "git",
            "gh",
            "node",
            "pnpm",
            "python3",
            "uv",
            "cargo",
            "go",
            "tmux",
            "rg",
            "sg",
            "colab",
        )
        detected = {b: shutil.which(b, path=eff_path) for b in probe_bins}
        custom_denied = {str(x).strip().lower() for x in cfg.get("denied_binaries", []) if str(x).strip()}
        all_denied_bins = sorted(BUILTIN_PRIV_BINS | BUILTIN_POWER_BINS | custom_denied)

        return {
            "ok": True,
            "status": "ok",
            "pid": os.getpid(),
            "security_mode": mode,
            "denylist_summary": {
                "denied_binaries": all_denied_bins,
                "denied_rules": [
                    "privilege_escalation: sudo, su, csrutil, dscl, visudo, doas, pkexec",
                    "power_control: shutdown, reboot, halt, poweroff, launchctl reboot/halt",
                    "keychain_secrets: security dump-keychain | export | find-(generic|internet)-password -w/-g",
                    "disk_destruction: diskutil erase*/partitionDisk/zeroDisk, mkfs*, newfs*, dd of=/dev/r?disk*",
                    "root_home_rm_guard: rm targeting /, ~, $HOME, /Users, or user home root (project subdirs allowed)",
                ],
                "denied_path_fragments": cfg.get("denied_path_fragments", []),
                "allowed_roots": [str(expand_user_path(r, self.user_home)) for r in cfg.get("allowed_roots", [])],
            },
            "path_info": {
                "login_shell_synced": synced,
                "refresh_count": refresh_count,
                "last_refresh_reason": last_reason,
                "last_refreshed_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(refreshed_at)),
                "entries_count": len(path_entries),
                "path_entries": path_entries,
                "effective_path": eff_path,
            },
            "detected_tools": detected,
        }

    def handle_ping(self) -> dict[str, Any]:
        cfg = self.load_config()
        net_ok = self.get_network_ok(force=True)
        services = self.list_services(tail_lines=0)
        eff_path = self.get_effective_path(cfg)
        return {
            "ok": True,
            "status": "alive",
            "pid": os.getpid(),
            "uptime_sec": round(time.time() - self.started_at, 1),
            "security_mode": self.security_mode(cfg),
            "login_path_synced": self._login_shell_synced,
            "path_entries_count": len([p for p in eff_path.split(":") if p]),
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
            elif action == "env_check":
                res = self.handle_env_check(job)
            elif action == "reload":
                res = {"ok": True, "status": "reloading", "pid": os.getpid()}
                threading.Timer(0.25, self._stop_event.set).start()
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
        except DenylistError as e:
            res = {"ok": False, "status": "rejected_by_denylist", "exit_code": 126, "error": str(e)}
        except CommandNotFoundError as e:
            res = {
                "ok": False,
                "status": "command_not_found",
                "exit_code": 127,
                "path_auto_refreshed": e.refreshed,
                "error": str(e),
            }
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
        cfg = self.load_config()
        services = self.list_services(tail_lines=0)
        atomic_write_json(
            self.state_dir / "heartbeat.json",
            {
                "pid": os.getpid(),
                "started_at": self.started_at,
                "updated_at": time.time(),
                "updated_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "security_mode": self.security_mode(cfg),
                "login_path_synced": self._login_shell_synced,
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
    parser = argparse.ArgumentParser(description="FolderBus File-IPC Daemon (v2.0)")
    parser.add_argument("--base-dir", default=None, help="Override FOLDERBUS_HOME directory")
    args = parser.parse_args()
    daemon = FolderBusDaemon(resolve_base_dir(args.base_dir))
    daemon.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
