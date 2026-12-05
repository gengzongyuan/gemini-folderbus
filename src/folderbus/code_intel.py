#!/usr/bin/env python3
"""
AST Symbol Navigator & Compiler Diagnostics Engine (LSP-Lite) for gemini-folderbus.
Provides high-signal repository symbol outlines, Go-to-Definition (`defs`),
categorized Find-All-References (`refs`), structural `ast-grep` queries (`ast-search`),
and unified compiler/type-checker JSON diagnostics (`tsc` + `pyright` + `ruff`).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folderbus.common import default_safe_path, expand_user_path  # noqa: E402

SAFE_PATH = default_safe_path()

RG_BIN = shutil.which("rg", path=SAFE_PATH) or "rg"
SG_BIN = shutil.which("sg", path=SAFE_PATH) or shutil.which("ast-grep", path=SAFE_PATH) or "sg"
PYRIGHT_BIN = shutil.which("pyright", path=SAFE_PATH) or "pyright"
RUFF_BIN = shutil.which("ruff", path=SAFE_PATH) or "ruff"
TSC_BIN = shutil.which("tsc", path=SAFE_PATH) or "tsc"

CODE_EXTS = {".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".go", ".rs"}

TS_DECL_PATTERNS = [
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*[(<]"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)\b"),
    re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)\b"),
    re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*[=<]"),
    re.compile(r"^\s*(?:export\s+)?enum\s+([A-Za-z_$][\w$]*)\b"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
    re.compile(r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b"),
]

GO_RS_DECL_PATTERNS = [
    re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)\b"),
    re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type)\s+([A-Za-z_]\w*)\b"),
    re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b"),
]

TSC_LINE_RE = re.compile(r"^(.+?)\((\d+),(\d+)\):\s+(error|warning)\s+(TS\d+):\s+(.+)$")


def effective_code_ext(fpath: Path) -> str | None:
    if fpath.suffix in CODE_EXTS:
        return fpath.suffix
    if fpath.suffix == "" and fpath.is_file():
        try:
            with fpath.open("rb") as f:
                head = f.read(96).decode("utf-8", errors="ignore")
            if head.startswith("#!"):
                if "python" in head:
                    return ".py"
                if any(x in head for x in ("node", "bun", "deno", "ts-node")):
                    return ".ts"
        except OSError:
            pass
    return None


def format_py_args(args: ast.arguments) -> str:
    parts: list[str] = []
    all_pos = list(args.posonlyargs) + list(args.args)
    defaults_offset = len(all_pos) - len(args.defaults)
    for idx, a in enumerate(all_pos):
        piece = a.arg
        if a.annotation:
            try:
                piece += f": {ast.unparse(a.annotation)}"
            except Exception:
                pass
        if idx >= defaults_offset:
            piece += "=..."
        parts.append(piece)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    for kw, dflt in zip(args.kwonlyargs, args.kw_defaults):
        piece = kw.arg
        if kw.annotation:
            try:
                piece += f": {ast.unparse(kw.annotation)}"
            except Exception:
                pass
        if dflt is not None:
            piece += "=..."
        parts.append(piece)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


def extract_python_outline(fpath: Path) -> list[dict[str, Any]]:
    try:
        src = fpath.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(fpath))
    except Exception as e:
        return [{"kind": "parse_error", "name": fpath.name, "line": 1, "detail": str(e)}]

    symbols: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = []
            for b in node.bases:
                try:
                    bases.append(ast.unparse(b))
                except Exception:
                    pass
            sig = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
            methods: list[dict[str, Any]] = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async def" if isinstance(item, ast.AsyncFunctionDef) else "def"
                    ret = ""
                    if item.returns:
                        try:
                            ret = f" -> {ast.unparse(item.returns)}"
                        except Exception:
                            pass
                    methods.append(
                        {
                            "kind": "method",
                            "name": item.name,
                            "line": item.lineno,
                            "end_line": getattr(item, "end_lineno", item.lineno),
                            "signature": f"{prefix} {item.name}({format_py_args(item.args)}){ret}",
                        }
                    )
            symbols.append(
                {
                    "kind": "class",
                    "name": node.name,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": sig,
                    "methods": methods,
                }
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            ret = ""
            if node.returns:
                try:
                    ret = f" -> {ast.unparse(node.returns)}"
                except Exception:
                    pass
            symbols.append(
                {
                    "kind": "function",
                    "name": node.name,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": f"{prefix} {node.name}({format_py_args(node.args)}){ret}",
                }
            )
    return symbols


def extract_ts_go_rs_outline(fpath: Path) -> list[dict[str, Any]]:
    try:
        lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    patterns = GO_RS_DECL_PATTERNS if fpath.suffix in (".go", ".rs") else TS_DECL_PATTERNS
    symbols: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        for pat in patterns:
            m = pat.search(line)
            if m:
                symbols.append(
                    {
                        "kind": "declaration",
                        "name": m.group(1),
                        "line": idx,
                        "signature": line.strip()[:140],
                    }
                )
                break
    return symbols


def list_code_files(target: Path) -> list[Path]:
    if shutil.which(RG_BIN, path=SAFE_PATH) or Path(RG_BIN).exists():
        res = subprocess.run([RG_BIN, "--files", str(target)], capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            return sorted(Path(p) for p in res.stdout.splitlines() if effective_code_ext(Path(p)) is not None)
    # Fallback pure-Python walk if ripgrep is absent
    out: list[Path] = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__", "dist", "build")]
        for fn in files:
            fp = Path(root) / fn
            if effective_code_ext(fp) is not None:
                out.append(fp)
    return sorted(out)


def cmd_outline(target_raw: str, max_files: int = 50) -> dict[str, Any]:
    target = expand_user_path(target_raw)
    if not target.exists():
        return {"ok": False, "error": f"Path does not exist: {target}"}

    if target.is_file():
        ext = effective_code_ext(target) or target.suffix
        syms = extract_python_outline(target) if ext == ".py" else extract_ts_go_rs_outline(target)
        return {"ok": True, "mode": "file", "file": str(target), "symbols": syms}

    files = list_code_files(target)
    truncated = len(files) > max_files
    repo_map: list[dict[str, Any]] = []
    for fp in files[:max_files]:
        ext = effective_code_ext(fp)
        syms = extract_python_outline(fp) if ext == ".py" else extract_ts_go_rs_outline(fp)
        if syms:
            rel = str(fp.relative_to(target)) if fp.is_relative_to(target) else str(fp)
            repo_map.append({"file": rel, "symbols": syms})

    return {
        "ok": True,
        "mode": "directory",
        "root": str(target),
        "scanned_files": min(len(files), max_files),
        "total_code_files": len(files),
        "truncated": truncated,
        "files": repo_map,
    }


def snippet_around(fpath: Path, line_no: int, context: int = 5) -> str:
    try:
        lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start = max(1, line_no - 2)
    end = min(len(lines), line_no + context)
    return "\n".join(f"{i:4d} | {lines[i - 1]}" for i in range(start, end + 1))


def is_definition_line(ext: str, line_text: str, symbol: str) -> str | None:
    esc = re.escape(symbol)
    if ext == ".py":
        m = re.match(rf"^\s*(async\s+def|def|class)\s+{esc}\b", line_text)
        if m:
            return m.group(1)
        if re.match(rf"^{esc}\s*(?::[^=]+)?=", line_text):
            return "constant_or_global"
        return None
    if ext in {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"}:
        m = re.match(
            rf"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class|interface|type|enum|const|let|var)\s+{esc}\b",
            line_text,
        )
        return m.group(1) if m else None
    if ext in {".go", ".rs"}:
        m = re.match(rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(fn|struct|enum|trait|type|func)\b.*\b{esc}\b", line_text)
        return m.group(1) if m else None
    return None


def is_import_line(ext: str, line_text: str) -> bool:
    s = line_text.strip()
    if ext == ".py":
        return s.startswith("import ") or s.startswith("from ")
    return s.startswith("import ") or (s.startswith("export ") and " from " in s) or "require(" in s


def is_comment_line(ext: str, line_text: str) -> bool:
    s = line_text.strip()
    if ext == ".py":
        return s.startswith("#")
    return s.startswith("//") or s.startswith("/*") or s.startswith("*")


def word_matches(cwd: Path, symbol: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    if shutil.which(RG_BIN, path=SAFE_PATH) or Path(RG_BIN).exists():
        res = subprocess.run([RG_BIN, "--json", "-w", symbol, str(cwd)], capture_output=True, text=True, timeout=20)
        for raw in res.stdout.splitlines():
            try:
                evt = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if evt.get("type") != "match":
                continue
            data = evt["data"]
            fpath = Path(data["path"]["text"])
            ext = effective_code_ext(fpath)
            if ext is None:
                continue
            line_no = int(data["line_number"])
            line_text = data["lines"]["text"].rstrip("\r\n")
            col = int(data["submatches"][0]["start"]) + 1 if data.get("submatches") else 1
            hits.append({"file": fpath, "ext": ext, "line": line_no, "col": col, "text": line_text})
        return hits

    # Pure-Python fallback when ripgrep is not installed
    word_re = re.compile(rf"\b{re.escape(symbol)}\b")
    for fp in list_code_files(cwd):
        ext = effective_code_ext(fp)
        if not ext:
            continue
        try:
            for idx, line in enumerate(fp.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                m = word_re.search(line)
                if m:
                    hits.append({"file": fp, "ext": ext, "line": idx, "col": m.start() + 1, "text": line})
        except OSError:
            continue
    return hits


def cmd_defs(symbol: str, cwd_raw: str) -> dict[str, Any]:
    cwd = expand_user_path(cwd_raw)
    hits = word_matches(cwd, symbol)
    defs: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    py_files = sorted({h["file"] for h in hits if h["ext"] == ".py"})
    for pf in py_files:
        try:
            tree = ast.parse(pf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
                key = (str(pf), node.lineno)
                if key not in seen:
                    seen.add(key)
                    rel = str(pf.relative_to(cwd)) if pf.is_relative_to(cwd) else str(pf)
                    defs.append(
                        {
                            "file": rel,
                            "line": node.lineno,
                            "end_line": getattr(node, "end_lineno", node.lineno),
                            "kind": type(node).__name__,
                            "snippet": snippet_around(pf, node.lineno),
                        }
                    )

    for h in hits:
        fp: Path = h["file"]
        kind = is_definition_line(h["ext"], h["text"], symbol)
        key = (str(fp), h["line"])
        if kind and key not in seen:
            seen.add(key)
            rel = str(fp.relative_to(cwd)) if fp.is_relative_to(cwd) else str(fp)
            defs.append({"file": rel, "line": h["line"], "kind": kind, "snippet": snippet_around(fp, h["line"])})

    return {"ok": True, "symbol": symbol, "cwd": str(cwd), "count": len(defs), "definitions": defs}


def cmd_refs(symbol: str, cwd_raw: str, max_usages: int = 80) -> dict[str, Any]:
    cwd = expand_user_path(cwd_raw)
    hits = word_matches(cwd, symbol)
    definitions: list[dict[str, Any]] = []
    imports: list[dict[str, Any]] = []
    usages: list[dict[str, Any]] = []

    for h in hits:
        fp: Path = h["file"]
        ext: str = h["ext"]
        txt = h["text"]
        if is_comment_line(ext, txt):
            continue
        rel = str(fp.relative_to(cwd)) if fp.is_relative_to(cwd) else str(fp)
        item = {"file": rel, "line": h["line"], "col": h["col"], "code": txt.strip()[:160]}
        if is_definition_line(ext, txt, symbol):
            definitions.append(item)
        elif is_import_line(ext, txt):
            imports.append(item)
        else:
            usages.append(item)

    return {
        "ok": True,
        "symbol": symbol,
        "cwd": str(cwd),
        "summary": {"definitions": len(definitions), "imports": len(imports), "usages": len(usages)},
        "definitions": definitions,
        "imports": imports[:40],
        "usages": usages[:max_usages],
        "usages_truncated": len(usages) > max_usages,
    }


def cmd_ast_search(pattern: str, lang: str, cwd_raw: str, max_matches: int = 50) -> dict[str, Any]:
    cwd = expand_user_path(cwd_raw)
    sg_exec = shutil.which(SG_BIN, path=SAFE_PATH)
    if not sg_exec:
        return {"ok": False, "error": "ast-grep ('sg') is not installed. Run: npm i -g @ast-grep/cli"}
    res = subprocess.run(
        [sg_exec, "run", "--json=stream", "-p", pattern, "-l", lang, str(cwd)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    matches: list[dict[str, Any]] = []
    for raw in res.stdout.splitlines():
        if not raw.strip():
            continue
        try:
            m = json.loads(raw)
        except json.JSONDecodeError:
            continue
        fp = Path(m.get("file", ""))
        rel = str(fp.relative_to(cwd)) if fp.is_absolute() and fp.is_relative_to(cwd) else str(fp)
        rng = m.get("range", {})
        start = rng.get("start", {})
        end = rng.get("end", {})
        matches.append(
            {
                "file": rel,
                "start_line": int(start.get("line", 0)) + 1,
                "end_line": int(end.get("line", 0)) + 1,
                "text": m.get("text", "")[:300],
            }
        )
        if len(matches) >= max_matches:
            break

    return {"ok": True, "pattern": pattern, "lang": lang, "cwd": str(cwd), "returned_matches": len(matches), "matches": matches}


def find_tsconfigs(root: Path) -> list[Path]:
    direct = root / "tsconfig.json"
    if direct.exists():
        return [direct]
    found: list[Path] = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.name.startswith(".") and child.name != "node_modules":
            tc = child / "tsconfig.json"
            if tc.exists():
                found.append(tc)
    return found


def find_python_venv_interpreter(root: Path) -> str | None:
    for cand in (root / ".venv" / "bin" / "python", root.parent / ".venv" / "bin" / "python"):
        if cand.exists():
            return str(cand)
    return None


def cmd_diagnostics(cwd_raw: str, max_items: int = 60) -> dict[str, Any]:
    cwd = expand_user_path(cwd_raw)
    if not cwd.exists():
        return {"ok": False, "error": f"Path does not exist: {cwd}"}

    env = dict(os.environ, PATH=SAFE_PATH)
    diagnostics: list[dict[str, Any]] = []
    by_tool: dict[str, Any] = {}

    for tc in find_tsconfigs(cwd):
        pkg_dir = tc.parent
        local_tsc = pkg_dir / "node_modules" / ".bin" / "tsc"
        root_tsc = cwd / "node_modules" / ".bin" / "tsc"
        tsc_exec = (
            str(local_tsc)
            if local_tsc.exists()
            else (str(root_tsc) if root_tsc.exists() else shutil.which(TSC_BIN, path=SAFE_PATH))
        )
        if tsc_exec and Path(tsc_exec).exists():
            res = subprocess.run(
                [tsc_exec, "--noEmit", "--pretty", "false", "-p", str(tc)],
                cwd=str(pkg_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
            )
            ts_errs = 0
            for raw in (res.stdout + "\n" + res.stderr).splitlines():
                m = TSC_LINE_RE.match(raw.strip())
                if m:
                    fp = (pkg_dir / m.group(1)).resolve()
                    rel = str(fp.relative_to(cwd)) if fp.is_relative_to(cwd) else m.group(1)
                    sev = m.group(4)
                    if sev == "error":
                        ts_errs += 1
                    diagnostics.append(
                        {
                            "tool": "tsc",
                            "file": rel,
                            "line": int(m.group(2)),
                            "col": int(m.group(3)),
                            "severity": sev,
                            "code": m.group(5),
                            "message": m.group(6),
                        }
                    )
            by_tool[f"tsc:{tc.relative_to(cwd)}"] = {"exit_code": res.returncode, "errors": ts_errs}

    has_py = any(effective_code_ext(fp) == ".py" for fp in list_code_files(cwd))
    if has_py:
        pyright_exec = shutil.which(PYRIGHT_BIN, path=SAFE_PATH)
        if pyright_exec:
            py_args = [pyright_exec, "--outputjson"]
            venv_py = find_python_venv_interpreter(cwd)
            if venv_py:
                py_args.extend(["--pythonpath", venv_py])
            py_args.append(str(cwd))
            res = subprocess.run(py_args, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=90)
            try:
                pdata = json.loads(res.stdout)
                for d in pdata.get("generalDiagnostics", []):
                    fp = Path(d.get("file", ""))
                    rel = str(fp.relative_to(cwd)) if fp.is_absolute() and fp.is_relative_to(cwd) else str(fp)
                    rng = (d.get("range") or {}).get("start") or {}
                    diagnostics.append(
                        {
                            "tool": "pyright",
                            "file": rel,
                            "line": int(rng.get("line", 0)) + 1,
                            "col": int(rng.get("character", 0)) + 1,
                            "severity": d.get("severity", "error"),
                            "code": d.get("rule", "type-check"),
                            "message": d.get("message", ""),
                        }
                    )
                summary = pdata.get("summary", {})
                by_tool["pyright"] = {
                    "errors": summary.get("errorCount", 0),
                    "warnings": summary.get("warningCount", 0),
                    "files_analyzed": summary.get("filesAnalyzed", 0),
                }
            except json.JSONDecodeError:
                by_tool["pyright"] = {"exit_code": res.returncode, "note": "non-json output"}

        ruff_exec = shutil.which(RUFF_BIN, path=SAFE_PATH)
        if ruff_exec:
            rres = subprocess.run(
                [ruff_exec, "check", "--output-format", "json", str(cwd)],
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            try:
                ritems = json.loads(rres.stdout) if rres.stdout.strip() else []
                for item in ritems:
                    fp = Path(item.get("filename", ""))
                    rel = str(fp.relative_to(cwd)) if fp.is_absolute() and fp.is_relative_to(cwd) else str(fp)
                    loc = item.get("location") or {}
                    diagnostics.append(
                        {
                            "tool": "ruff",
                            "file": rel,
                            "line": int(loc.get("row", 1)),
                            "col": int(loc.get("column", 1)),
                            "severity": "warning",
                            "code": item.get("code", "RUFF"),
                            "message": item.get("message", ""),
                        }
                    )
                by_tool["ruff"] = {"issues": len(ritems)}
            except json.JSONDecodeError:
                pass

    total_errors = sum(1 for d in diagnostics if d["severity"] == "error")
    total_warnings = sum(1 for d in diagnostics if d["severity"] != "error")
    return {
        "ok": total_errors == 0,
        "cwd": str(cwd),
        "total_errors": total_errors,
        "total_warnings": total_warnings,
        "by_tool": by_tool,
        "diagnostics_truncated": len(diagnostics) > max_items,
        "diagnostics": diagnostics[:max_items],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="FolderBus AST & Compiler Diagnostics")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_out = sub.add_parser("outline")
    p_out.add_argument("target")
    p_out.add_argument("--max-files", type=int, default=50)

    p_defs = sub.add_parser("defs")
    p_defs.add_argument("symbol")
    p_defs.add_argument("--cwd", default=os.getcwd())

    p_refs = sub.add_parser("refs")
    p_refs.add_argument("symbol")
    p_refs.add_argument("--cwd", default=os.getcwd())
    p_refs.add_argument("--max", type=int, default=80)

    p_ast = sub.add_parser("ast-search")
    p_ast.add_argument("--pattern", "-p", required=True)
    p_ast.add_argument("--lang", "-l", required=True)
    p_ast.add_argument("--cwd", default=os.getcwd())
    p_ast.add_argument("--max", type=int, default=50)

    p_diag = sub.add_parser("diagnostics")
    p_diag.add_argument("--cwd", default=os.getcwd())
    p_diag.add_argument("--max", type=int, default=60)

    args = parser.parse_args()
    if args.cmd == "outline":
        out = cmd_outline(args.target, args.max_files)
    elif args.cmd == "defs":
        out = cmd_defs(args.symbol, args.cwd)
    elif args.cmd == "refs":
        out = cmd_refs(args.symbol, args.cwd, args.max)
    elif args.cmd == "ast-search":
        out = cmd_ast_search(args.pattern, args.lang, args.cwd, args.max)
    elif args.cmd == "diagnostics":
        out = cmd_diagnostics(args.cwd, args.max)
    else:
        out = {"ok": False, "error": f"Unknown command {args.cmd}"}

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
