#!/usr/bin/env python3
"""Real-time ANSI-stripping log writer with automatic size rotation for tmux pipe-pane."""

import os
import re
import sys
import time
from pathlib import Path

ANSI_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


def rotate_if_needed(log_path: Path, max_bytes: int) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size >= max_bytes:
            backup = log_path.with_suffix(log_path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            log_path.replace(backup)
    except OSError:
        pass


def main() -> int:
    if len(sys.argv) < 2:
        return 1
    log_path = Path(sys.argv[1])
    max_bytes = int(sys.argv[2]) if len(sys.argv) > 2 else 5 * 1024 * 1024
    log_path.parent.mkdir(parents=True, exist_ok=True)

    header = f"\n=== [folderbus stream opened at {time.strftime('%Y-%m-%d %H:%M:%S')}] ===\n"
    with log_path.open("a", encoding="utf-8", errors="replace") as f:
        f.write(header)
        f.flush()

    while True:
        chunk = os.read(0, 4096)
        if not chunk:
            break
        text = chunk.decode("utf-8", errors="replace")
        clean = ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
        rotate_if_needed(log_path, max_bytes)
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            f.write(clean)
            f.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
