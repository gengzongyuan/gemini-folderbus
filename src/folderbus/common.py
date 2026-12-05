#!/usr/bin/env python3
"""Shared path resolution, atomic JSON I/O, and log helpers for gemini-folderbus."""

from __future__ import annotations

import json
import os
import pwd
import re
import threading
from pathlib import Path
from typing import Any

ANSI_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


def real_user_home() -> Path:
    """Resolve the true OS user home directory even inside sandboxed desktop agent environments."""
    try:
        pw_home = pwd.getpwuid(os.getuid()).pw_dir
        if pw_home:
            return Path(pw_home).resolve()
    except Exception:
        pass
    return Path.home().resolve()


def expand_user_path(raw: str, home: Path | None = None) -> Path:
    h = home or real_user_home()
    if raw == "~":
        return h
    if raw.startswith("~/"):
        return (h / raw[2:]).resolve()
    return Path(os.path.expandvars(raw)).expanduser().resolve()


def default_safe_path(home: Path | None = None) -> str:
    h = home or real_user_home()
    entries = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        str(h / ".local" / "bin"),
        str(h / ".cargo" / "bin"),
        str(h / "go" / "bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    return ":".join(entries)


def resolve_base_dir(cli_override: str | None = None) -> Path:
    if cli_override:
        return expand_user_path(cli_override)
    env_dir = os.environ.get("FOLDERBUS_HOME")
    if env_dir:
        return expand_user_path(env_dir)
    # Default to repository root (two levels above src/folderbus/common.py)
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
