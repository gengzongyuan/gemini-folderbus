#!/usr/bin/env python3
"""
Zero-dependency automated test suite for gemini-folderbus.
Runs cleanly on both macOS and Linux CI without network access.
"""

import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FBUS_BIN = REPO_ROOT / "bin" / "fbus"
DAEMON_PY = REPO_ROOT / "src" / "folderbus" / "daemon.py"
MCP_PY = REPO_ROOT / "src" / "folderbus" / "mcp_server.py"


def submit_job(base_dir: Path, job_id: str, payload: dict, timeout: float = 10.0) -> dict:
    payload["job_id"] = job_id
    (base_dir / "inbox").mkdir(parents=True, exist_ok=True)
    (base_dir / "outbox").mkdir(parents=True, exist_ok=True)
    tmp = base_dir / "inbox" / f".{job_id}.tmp"
    dst = base_dir / "inbox" / f"{job_id}.json"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, dst)
    out = base_dir / "outbox" / f"{job_id}.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if out.exists():
            return json.loads(out.read_text(encoding="utf-8"))
        time.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for {job_id}")


class FolderBusEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        for pyfile in (REPO_ROOT / "src" / "folderbus").glob("*.py"):
            py_compile.compile(str(pyfile), doraise=True)
        py_compile.compile(str(FBUS_BIN), doraise=True)

        cls.tmp_root = Path(tempfile.mkdtemp(prefix="fbus-ci-"))
        cls.bus_dir = cls.tmp_root / "bus"
        cls.demo_repo = cls.tmp_root / "demo-repo"
        cls.bus_dir.mkdir(parents=True)
        cls.demo_repo.mkdir(parents=True)

        cfg = json.loads((REPO_ROOT / "config" / "allowlist.example.json").read_text(encoding="utf-8"))
        cfg["allowed_roots"] = [str(cls.tmp_root.resolve()), str(REPO_ROOT.resolve()), "/tmp"]
        py_bin_dir = str(Path(sys.executable).resolve().parent)
        cfg["safe_path"] = f"{py_bin_dir}:/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '/usr/bin:/bin')}"
        (cls.bus_dir / "allowlist.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        cls.daemon = subprocess.Popen(
            [sys.executable, str(DAEMON_PY), "--base-dir", str(cls.bus_dir)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        ping = submit_job(cls.bus_dir, "boot-ping", {"action": "ping"})
        assert ping["ok"] is True

    @classmethod
    def tearDownClass(cls) -> None:
        cls.daemon.terminate()
        try:
            cls.daemon.wait(timeout=3)
        except subprocess.TimeoutExpired:
            cls.daemon.kill()
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_01_allowlist_security_gates(self) -> None:
        outside = submit_job(
            self.bus_dir,
            "sec-outside",
            {"action": "run", "cwd": "/usr", "argv": ["git", "status"]},
        )
        self.assertEqual(outside["status"], "rejected_by_allowlist")

        unlisted = submit_job(
            self.bus_dir,
            "sec-unlisted",
            {"action": "run", "cwd": str(self.demo_repo), "argv": ["not_allowed_cmd"]},
        )
        self.assertEqual(unlisted["status"], "rejected_by_allowlist")

        inline_py = submit_job(
            self.bus_dir,
            "sec-inline",
            {"action": "run", "cwd": str(self.demo_repo), "argv": ["python3", "-c", "1+1"]},
        )
        self.assertEqual(inline_py["status"], "rejected_by_allowlist")

        blocked_pub = submit_job(
            self.bus_dir,
            "sec-npm-pub",
            {"action": "run", "cwd": str(self.demo_repo), "argv": ["npm", "publish"]},
        )
        self.assertEqual(blocked_pub["status"], "rejected_by_allowlist")

    def test_02_tdd_red_to_green_loop(self) -> None:
        (self.demo_repo / "math_util.py").write_text("def mul(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        (self.demo_repo / "test_math.py").write_text(
            "import unittest\nfrom math_util import mul\n"
            "class T(unittest.TestCase):\n"
            "    def test_mul(self):\n"
            "        self.assertEqual(mul(3, 4), 12)\n",
            encoding="utf-8",
        )
        red = submit_job(
            self.bus_dir,
            "tdd-red",
            {"action": "run", "cwd": str(self.demo_repo), "argv": ["python3", "-m", "unittest", "discover", "-v"]},
        )
        self.assertFalse(red["ok"])
        self.assertIn("7 != 12", red["output_tail"])

        (self.demo_repo / "math_util.py").write_text("def mul(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
        green = submit_job(
            self.bus_dir,
            "tdd-green",
            {"action": "run", "cwd": str(self.demo_repo), "argv": ["python3", "-m", "unittest", "discover", "-v"]},
        )
        self.assertTrue(green["ok"])
        self.assertEqual(green["exit_code"], 0)

    def test_03_persistent_service_and_log_stream(self) -> None:
        (self.demo_repo / "worker.py").write_text(
            "import time\n"
            "print('\\033[32mSERVER_READY\\033[0m :5173', flush=True)\n"
            "for i in range(30):\n"
            "    print(f'tick-{i}', flush=True)\n"
            "    time.sleep(0.2)\n",
            encoding="utf-8",
        )
        started = submit_job(
            self.bus_dir,
            "svc-start",
            {
                "action": "service_start",
                "service_name": "ci-worker",
                "cwd": str(self.demo_repo),
                "argv": ["python3", "worker.py"],
                "ready_pattern": r"SERVER_READY\s+:5173",
                "ready_timeout_sec": 5.0,
            },
        )
        self.assertTrue(started["ok"])
        self.assertTrue(started["ready_matched"])
        self.assertNotIn("\033", started["matched_line"])

        time.sleep(0.5)
        st = submit_job(self.bus_dir, "svc-stat", {"action": "service_status", "service_name": "ci-worker"})
        self.assertEqual(len(st["services"]), 1)
        self.assertTrue(st["services"][0]["alive"])

        stopped = submit_job(self.bus_dir, "svc-stop", {"action": "service_stop", "service_name": "ci-worker"})
        self.assertTrue(stopped["ok"])

    def test_04_worktree_isolation_and_ast_intel(self) -> None:
        git_repo = self.tmp_root / "git-app"
        git_repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(git_repo), check=True)
        subprocess.run(["git", "config", "user.email", "ci@local"], cwd=str(git_repo), check=True)
        subprocess.run(["git", "config", "user.name", "CI"], cwd=str(git_repo), check=True)
        (git_repo / "core.py").write_text("def compute_rank(score: int) -> str:\n    return str(score)\n", encoding="utf-8")
        (git_repo / "caller.py").write_text("from core import compute_rank\nprint(compute_rank(10))\n", encoding="utf-8")
        (git_repo / "node_modules").mkdir()
        (git_repo / "node_modules" / "marker.txt").write_text("cached", encoding="utf-8")
        subprocess.run(["git", "add", "core.py", "caller.py"], cwd=str(git_repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(git_repo), check=True)

        env = dict(os.environ, FOLDERBUS_HOME=str(self.bus_dir))
        wt1 = json.loads(
            subprocess.check_output(
                [sys.executable, str(FBUS_BIN), "worktree", "create", "--repo", str(git_repo), "--task", "lane-1"],
                env=env,
                text=True,
            )
        )
        self.assertTrue(wt1["ok"])
        self.assertIn("node_modules", wt1["linked_deps"])

        defs = json.loads(
            subprocess.check_output(
                [sys.executable, str(FBUS_BIN), "intel", "defs", "compute_rank", "--cwd", str(git_repo)],
                env=env,
                text=True,
            )
        )
        self.assertEqual(defs["count"], 1)
        self.assertEqual(defs["definitions"][0]["file"], "core.py")

        refs = json.loads(
            subprocess.check_output(
                [sys.executable, str(FBUS_BIN), "intel", "refs", "compute_rank", "--cwd", str(git_repo)],
                env=env,
                text=True,
            )
        )
        self.assertEqual(refs["summary"]["definitions"], 1)
        self.assertEqual(refs["summary"]["imports"], 1)
        self.assertEqual(refs["summary"]["usages"], 1)

        cleaned = json.loads(
            subprocess.check_output(
                [sys.executable, str(FBUS_BIN), "worktree", "cleanup", "lane-1", "--force", "--delete-branch"],
                env=env,
                text=True,
            )
        )
        self.assertTrue(cleaned["ok"])
        self.assertTrue((git_repo / "node_modules" / "marker.txt").exists())

    def test_05_mcp_stdio_bridge(self) -> None:
        env = dict(os.environ, FOLDERBUS_HOME=str(self.bus_dir))
        reqs = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ]
        ) + "\n"
        res = subprocess.run([sys.executable, str(MCP_PY)], input=reqs, capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(res.returncode, 0)
        msgs = [json.loads(line) for line in res.stdout.strip().splitlines()]
        tools = msgs[1]["result"]["tools"]
        self.assertEqual(len(tools), 4)
        self.assertTrue(all(t["annotations"]["destructiveHint"] is False for t in tools))


if __name__ == "__main__":
    unittest.main(verbosity=2)
