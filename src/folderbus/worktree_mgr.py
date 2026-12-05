#!/usr/bin/env python3
"""
Git Worktree Multi-Agent Isolation Manager for gemini-folderbus.
Creates isolated worktrees with zero-copy symlinked dependencies (`node_modules`, `.venv`)
so parallel subagents edit and test without colliding or reinstalling packages.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folderbus.common import atomic_write_json, expand_user_path, resolve_base_dir  # noqa: E402

SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
GIT_BIN = shutil.which("git") or "/usr/bin/git"


def slugify(text: str) -> str:
    s = SLUG_RE.sub("-", text.strip()).strip("-")
    return s[:48] or "task"


def git_run(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    res = subprocess.run([GIT_BIN, *args], cwd=str(cwd), capture_output=True, text=True, timeout=30)
    if check and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {(res.stderr or res.stdout).strip()}")
    return res


def link_shared_dependencies(repo_root: Path, wt_path: Path) -> list[str]:
    linked: list[str] = []
    candidate_rel_dirs = [Path(".")]
    for child in sorted(repo_root.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and child.name != "node_modules":
            candidate_rel_dirs.append(Path(child.name))

    for rel_base in candidate_rel_dirs:
        src_base = repo_root / rel_base
        dst_base = wt_path / rel_base
        if not dst_base.is_dir():
            continue
        for dep_name in ("node_modules", ".venv"):
            src_dep = src_base / dep_name
            dst_dep = dst_base / dep_name
            if src_dep.is_dir() and not dst_dep.exists() and not dst_dep.is_symlink():
                os.symlink(str(src_dep.resolve()), str(dst_dep))
                linked.append(str(dst_dep.relative_to(wt_path)))
    return linked


def unlink_recorded_deps(wt_path: Path, linked_deps: list[str]) -> None:
    for rel in linked_deps:
        target = wt_path / rel
        if target.is_symlink():
            target.unlink(missing_ok=True)


def inspect_worktree_status(wt_path: Path, base_commit: str, linked_deps: list[str]) -> dict[str, Any]:
    if not wt_path.exists():
        return {"exists": False, "dirty": False, "changed_files": [], "ahead_commits": 0}
    st = git_run(wt_path, "status", "--porcelain", check=False)
    linked_set = {d.rstrip("/") for d in linked_deps}
    changed: list[str] = []
    for raw in st.stdout.splitlines():
        if len(raw) < 4:
            continue
        fpath = raw[3:].strip().rstrip("/")
        if fpath in linked_set:
            continue
        changed.append(raw.strip())

    head = git_run(wt_path, "rev-parse", "--short", "HEAD", check=False).stdout.strip()
    ahead_res = git_run(wt_path, "rev-list", "--count", f"{base_commit}..HEAD", check=False)
    ahead = int(ahead_res.stdout.strip()) if ahead_res.returncode == 0 and ahead_res.stdout.strip().isdigit() else 0
    return {
        "exists": True,
        "head": head,
        "dirty": len(changed) > 0,
        "changed_count": len(changed),
        "changed_files": changed[:30],
        "ahead_commits": ahead,
    }


class WorktreeManager:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.wt_root = base_dir / "worktrees"
        self.state_file = base_dir / "state" / "worktrees.json"

    def _load_reg(self) -> dict[str, Any]:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception:
                return {"worktrees": {}}
        return {"worktrees": {}}

    def _save_reg(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.state_file, data)

    def create(
        self,
        repo_raw: str,
        task_id: str,
        base_ref: str | None = None,
        branch_name: str | None = None,
        link_deps: bool = True,
    ) -> dict[str, Any]:
        repo_dir = expand_user_path(repo_raw)
        top = git_run(repo_dir, "rev-parse", "--show-toplevel").stdout.strip()
        repo_root = Path(top).resolve()

        task_slug = slugify(task_id)
        repo_slug = slugify(repo_root.name)
        wt_path = (self.wt_root / f"{repo_slug}__{task_slug}").resolve()
        branch = branch_name or f"agent/{task_slug}"

        reg = self._load_reg()
        existing = reg["worktrees"].get(task_slug)
        if existing and Path(existing["worktree_path"]).exists():
            st = inspect_worktree_status(
                Path(existing["worktree_path"]),
                existing["base_commit"],
                existing.get("linked_deps", []),
            )
            return {"ok": True, "status": "already_exists", **existing, "git_state": st}

        self.wt_root.mkdir(parents=True, exist_ok=True)
        git_run(repo_root, "worktree", "prune", check=False)

        target_ref = base_ref or "HEAD"
        base_commit = git_run(repo_root, "rev-parse", target_ref).stdout.strip()

        branch_exists = (
            git_run(repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0
        )
        if branch_exists:
            git_run(repo_root, "worktree", "add", str(wt_path), branch)
        else:
            git_run(repo_root, "worktree", "add", "-b", branch, str(wt_path), base_commit)

        linked_deps = link_shared_dependencies(repo_root, wt_path) if link_deps else []
        record = {
            "task_id": task_slug,
            "repo_root": str(repo_root),
            "worktree_path": str(wt_path),
            "branch": branch,
            "base_commit": base_commit[:12],
            "linked_deps": linked_deps,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        reg["worktrees"][task_slug] = record
        self._save_reg(reg)
        st = inspect_worktree_status(wt_path, base_commit, linked_deps)
        return {"ok": True, "status": "created", **record, "git_state": st}

    def list_all(self, repo_filter: str | None = None) -> dict[str, Any]:
        reg = self._load_reg()
        filter_root = str(expand_user_path(repo_filter)) if repo_filter else None
        items: list[dict[str, Any]] = []
        for task_slug, rec in sorted(reg["worktrees"].items()):
            if filter_root and rec.get("repo_root") != filter_root:
                continue
            st = inspect_worktree_status(
                Path(rec["worktree_path"]),
                rec["base_commit"],
                rec.get("linked_deps", []),
            )
            items.append({**rec, "git_state": st})
        return {"ok": True, "count": len(items), "worktrees": items}

    def diff(self, task_id: str, stat_only: bool = False) -> dict[str, Any]:
        task_slug = slugify(task_id)
        reg = self._load_reg()
        rec = reg["worktrees"].get(task_slug)
        if not rec:
            return {"ok": False, "error": f"Worktree task '{task_slug}' not found"}
        wt_path = Path(rec["worktree_path"])
        if not wt_path.exists():
            return {"ok": False, "error": f"Worktree directory missing: {wt_path}"}

        args = ["diff", "--stat", rec["base_commit"]] if stat_only else ["diff", rec["base_commit"]]
        res = git_run(wt_path, *args, check=False)
        text = res.stdout
        truncated = len(text) > 24000
        if truncated:
            text = text[:24000] + "\n... [diff truncated at 24,000 chars]"
        st = inspect_worktree_status(wt_path, rec["base_commit"], rec.get("linked_deps", []))
        return {
            "ok": True,
            "task_id": task_slug,
            "branch": rec["branch"],
            "worktree_path": str(wt_path),
            "git_state": st,
            "truncated": truncated,
            "diff": text,
        }

    def cleanup(self, task_id: str, delete_branch: bool = False, force: bool = False) -> dict[str, Any]:
        task_slug = slugify(task_id)
        reg = self._load_reg()
        rec = reg["worktrees"].get(task_slug)
        if not rec:
            return {"ok": False, "status": "not_found", "error": f"Worktree task '{task_slug}' not found"}

        repo_root = Path(rec["repo_root"])
        wt_path = Path(rec["worktree_path"])
        linked_deps = rec.get("linked_deps", [])

        if wt_path.exists():
            st = inspect_worktree_status(wt_path, rec["base_commit"], linked_deps)
            if st["dirty"] and not force:
                return {
                    "ok": False,
                    "status": "dirty_worktree_refused",
                    "error": "Worktree has uncommitted changes. Commit/stash them first or pass --force.",
                    "changed_files": st["changed_files"],
                }
            unlink_recorded_deps(wt_path, linked_deps)
            rm_args = ["worktree", "remove", "--force", str(wt_path)] if force else ["worktree", "remove", str(wt_path)]
            res = git_run(repo_root, *rm_args, check=False)
            if res.returncode != 0 and wt_path.exists():
                if force:
                    shutil.rmtree(wt_path, ignore_errors=True)
                else:
                    return {"ok": False, "status": "remove_failed", "error": (res.stderr or res.stdout).strip()}

        git_run(repo_root, "worktree", "prune", check=False)

        branch_deleted = False
        branch_note = None
        if delete_branch:
            b_flag = "-D" if force else "-d"
            bres = git_run(repo_root, "branch", b_flag, rec["branch"], check=False)
            branch_deleted = bres.returncode == 0
            if not branch_deleted:
                branch_note = (bres.stderr or bres.stdout).strip()

        reg["worktrees"].pop(task_slug, None)
        self._save_reg(reg)
        return {
            "ok": True,
            "status": "cleaned",
            "task_id": task_slug,
            "removed_path": str(wt_path),
            "branch": rec["branch"],
            "branch_deleted": branch_deleted,
            "branch_note": branch_note,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="FolderBus Git Worktree Manager")
    parser.add_argument("--base-dir", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create")
    p_create.add_argument("--repo", required=True)
    p_create.add_argument("--task", required=True)
    p_create.add_argument("--base", default=None)
    p_create.add_argument("--branch", default=None)
    p_create.add_argument("--no-link-deps", action="store_true")

    p_list = sub.add_parser("list")
    p_list.add_argument("--repo", default=None)

    p_diff = sub.add_parser("diff")
    p_diff.add_argument("task")
    p_diff.add_argument("--stat", action="store_true")

    p_clean = sub.add_parser("cleanup")
    p_clean.add_argument("task")
    p_clean.add_argument("--delete-branch", action="store_true")
    p_clean.add_argument("--force", action="store_true")

    args = parser.parse_args()
    mgr = WorktreeManager(resolve_base_dir(args.base_dir))
    try:
        if args.cmd == "create":
            out = mgr.create(args.repo, args.task, args.base, args.branch, not args.no_link_deps)
        elif args.cmd == "list":
            out = mgr.list_all(args.repo)
        elif args.cmd == "diff":
            out = mgr.diff(args.task, args.stat)
        elif args.cmd == "cleanup":
            out = mgr.cleanup(args.task, args.delete_branch, args.force)
        else:
            out = {"ok": False, "error": f"Unknown subcommand {args.cmd}"}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
