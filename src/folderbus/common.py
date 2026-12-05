#!/usr/bin/env python3
"""Shared path resolution, login shell PATH extraction, atomic JSON I/O, and log helpers for gemini-folderbus."""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

ANSI_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")

PATH_MARKER_START = "__FBUS_PATH__"
PATH_MARKER_END = "__END__"


def real_user_home() -> Path:
    """Resolve the true OS user home directory even inside sandboxed desktop agent environments."""
    try:
        pw_home = pwd.getpwuid(os.getuid()).pw_dir
        if pw_home:
            return Path(pw_home).resolve()
    except Exception:
        pass
    return Path.home().resolve()


def real_username() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER", "user")


def expand_user_path(raw: str, home: Path | None = None) -> Path:
    h = home or real_user_home()
    if raw == "~":
        return h
    if raw.startswith("~/"):
        return (h / raw[2:]).resolve()
    expanded = raw.replace("${HOME}", str(h)).replace("$HOME", str(h))
    return Path(os.path.expandvars(expanded)).expanduser().resolve()


def fallback_common_dirs(home: Path | None = None) -> list[str]:
    h = home or real_user_home()
    return [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        "/usr/local/sbin",
        str(h / ".local" / "bin"),
        str(h / ".docker" / "bin"),
        str(h / ".orbstack" / "bin"),
        "/Applications/Docker.app/Contents/Resources/bin",
        "/Applications/OrbStack.app/Contents/MacOS/xbin",
        str(h / ".cargo" / "bin"),
        str(h / "go" / "bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]


def default_safe_path(home: Path | None = None) -> str:
    return ":".join(fallback_common_dirs(home))


def extract_login_shell_path(
    home: Path | None = None, username: str | None = None, timeout_sec: float = 3.0
) -> tuple[str, bool]:
    """Extract clean $PATH from an interactive login shell while ignoring .zshrc welcome banners."""
    h = home or real_user_home()
    user = username or real_username()
    shell_bin = ""
    for candidate in ("/bin/zsh", shutil.which("zsh") or "", "/bin/bash", shutil.which("bash") or ""):
        if candidate and Path(candidate).exists():
            shell_bin = candidate
            break
    if not shell_bin:
        return "", False

    probe_cmd = f'printf "{PATH_MARKER_START}%s{PATH_MARKER_END}" "$PATH"'
    try:
        res = subprocess.run(
            [shell_bin, "-lic", probe_cmd],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env={
                "HOME": str(h),
                "USER": user,
                "LOGNAME": user,
                "SHELL": shell_bin,
                "TERM": "dumb",
                "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            },
        )
        stdout = res.stdout or ""
        if PATH_MARKER_START in stdout and PATH_MARKER_END in stdout:
            s_idx = stdout.index(PATH_MARKER_START) + len(PATH_MARKER_START)
            e_idx = stdout.index(PATH_MARKER_END, s_idx)
            extracted = stdout[s_idx:e_idx].strip()
            if extracted:
                return extracted, True
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass
    return "", False


def contains_denied_path_fragment(text: str, denied_fragments: list[str]) -> str | None:
    """Match sensitive path fragments by path segment so commit messages mentioning 'secrets' do not false-positive."""
    if not text:
        return None
    norm = text.replace("\\", "/")
    segments = [seg for part in norm.split("=") for seg in part.split("/") if seg]
    for frag in denied_fragments:
        if not frag:
            continue
        if "/" in frag:
            if frag in norm:
                return frag
        elif frag.startswith("."):
            if frag in segments or norm.endswith(f"/{frag}") or norm == frag:
                return frag
        else:
            if ("/" in norm or norm == frag) and frag in segments:
                return frag
    return None


def resolve_base_dir(cli_override: str | None = None) -> Path:
    if cli_override:
        return expand_user_path(cli_override)
    env_dir = os.environ.get("FOLDERBUS_HOME")
    if env_dir:
        return expand_user_path(env_dir)
    return Path(__file__).resolve().parents[2]


def atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def tail_file(path: Path, max_lines: int = 40, max_chars: int = 8000, start_offset: int = 0) -> str:
    if not path.exists():
        return ""
    try:
        size = path.stat().st_size
        read_from = max(start_offset, max(0, size - 65536))
        with path.open("rb") as f:
            f.seek(read_from)
            raw = f.read().decode("utf-8", errors="replace")
        clean = ANSI_RE.sub("", raw).replace("\r\n", "\n").replace("\r", "\n")
        lines = clean.splitlines()
        excerpt = "\n".join(lines[-max_lines:])
        if len(excerpt) > max_chars:
            excerpt = excerpt[-max_chars:]
        return excerpt
    except OSError:
        return ""
