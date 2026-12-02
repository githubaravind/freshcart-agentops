"""The only things the agent can do. Everything is confined to the store/ folder.

* Reads: anywhere inside store/ (except caches and databases).
* Writes: only store/app and store/tests, only source/text files, never conftest.py.
* Tests: pytest, run as a subprocess with a time limit and no telemetry export.
There is deliberately no shell tool, no network tool and no delete tool.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

MAX_READ_LINES = 400
MAX_RESULT_CHARS = 6000
READ_SUFFIXES = {".py", ".js", ".html", ".css", ".md", ".txt", ".ini", ".yml", ".yaml", ".json"}
WRITE_SUFFIXES = {".py", ".js", ".html", ".css", ".md"}
WRITE_DIRS = {"app", "tests"}
BLOCKED_WRITE_NAMES = {"conftest.py"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "node_modules"}

TOOL_SPECS = [
    {
        "name": "list_files",
        "description": "List files under a folder of the store project (default: the project root).",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
    {
        "name": "read_file",
        "description": "Read a file with line numbers. Use start_line/end_line for big files.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "search",
        "description": "Case-insensitive regex search across the project's source files. Returns path:line: text.",
        "parameters": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
    },
    {
        "name": "replace_in_file",
        "description": "Replace exact text in an existing file under app/ or tests/. old_text must appear exactly once.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "write_file",
        "description": "Create a NEW file (typically a test in tests/). Refuses to overwrite existing files.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "run_tests",
        "description": "Run pytest. Without a target it runs the whole suite. Optional target like tests/test_pricing.py or tests/test_pricing.py::test_name.",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
    },
    {
        "name": "finish",
        "description": "Call exactly once when done. status is 'fixed' only if the full test suite passes.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["fixed", "cannot_fix"]},
                "root_cause": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["status", "summary"],
        },
    },
]


class ToolError(Exception):
    """A problem the model should read and react to (bad path, no match, ...)."""


def _truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... [truncated, {len(text) - limit} more characters]"


class Sandbox:
    def __init__(self, store_dir: Path, python: str | None = None, test_timeout: int = 180):
        self.root = Path(store_dir).resolve()
        self.python = python or sys.executable
        self.test_timeout = test_timeout
        self.files_written: set[str] = set()

    # ---- path safety
    def _resolve(self, rel: str | None, *, write: bool = False) -> Path:
        rel = (rel or ".").strip().replace("\\", "/")
        if rel.startswith("store/"):  # models often include the project folder name
            rel = rel[len("store/"):]
        if os.path.isabs(rel) or re.match(r"^[A-Za-z]:", rel) or ".." in Path(rel).parts:
            raise ToolError(f"path '{rel}' is outside the project; use paths like app/pricing.py")
        path = (self.root / rel).resolve()
        if path != self.root and self.root not in path.parents:
            raise ToolError(f"path '{rel}' is outside the project")
        if any(part in SKIP_DIRS for part in path.relative_to(self.root).parts):
            raise ToolError(f"path '{rel}' is not accessible")
        if write:
            parts = path.relative_to(self.root).parts
            if len(parts) < 2 or parts[0] not in WRITE_DIRS:
                raise ToolError("you may only write files inside app/ or tests/")
            if path.suffix not in WRITE_SUFFIXES or path.name in BLOCKED_WRITE_NAMES:
                raise ToolError(f"writing '{path.name}' is not allowed")
        return path

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    @staticmethod
    def _read_text(path: Path) -> tuple[str, bool]:
        raw = path.read_bytes().decode("utf-8")
        crlf = "\r\n" in raw
        return raw.replace("\r\n", "\n"), crlf

    # ---- tools
    def list_files(self, path: str = ".") -> str:
        base = self._resolve(path)
        if not base.is_dir():
            raise ToolError(f"'{path}' is not a folder")
        found = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                full = Path(dirpath) / name
                if full.suffix in READ_SUFFIXES or name == "Dockerfile":
                    found.append(f"{self._rel(full)}  ({full.stat().st_size} bytes)")
        return "\n".join(found[:200]) or "(empty)"

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        file = self._resolve(path)
        if not file.is_file():
            raise ToolError(f"'{path}' is not a file (use list_files)")
        if file.suffix not in READ_SUFFIXES and file.name != "Dockerfile":
            raise ToolError(f"cannot read '{file.name}'")
        text, _ = self._read_text(file)
        lines = text.split("\n")
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line) if end_line else start + MAX_READ_LINES - 1, start + MAX_READ_LINES - 1)
        body = "\n".join(f"{n:4d}  {lines[n - 1]}" for n in range(start, end + 1))
        note = f"\n[showing lines {start}-{end} of {len(lines)}]" if (start > 1 or end < len(lines)) else ""
        return _truncate(body) + note

    def search(self, pattern: str, path: str = ".") -> str:
        base = self._resolve(path)
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            rx = re.compile(re.escape(pattern), re.IGNORECASE)
        hits: list[str] = []
        files: list[Path] = [base] if base.is_file() else []
        if base.is_dir():
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                files.extend(Path(dirpath) / n for n in sorted(filenames))
        for file in files:
            if file.suffix not in READ_SUFFIXES:
                continue
            try:
                text, _ = self._read_text(file)
            except (UnicodeDecodeError, OSError):
                continue
            for number, line in enumerate(text.split("\n"), 1):
                if rx.search(line):
                    hits.append(f"{self._rel(file)}:{number}: {line.strip()[:160]}")
                    if len(hits) >= 40:
                        return "\n".join(hits) + "\n[stopped at 40 matches]"
        return "\n".join(hits) or "no matches"

    def replace_in_file(self, path: str, old_text: str, new_text: str) -> str:
        file = self._resolve(path, write=True)
        if not file.is_file():
            raise ToolError(f"'{path}' does not exist; use write_file to create new files")
        text, crlf = self._read_text(file)
        old = old_text.replace("\r\n", "\n")
        count = text.count(old)
        if count == 0:
            raise ToolError("old_text not found. Read the file again and copy the exact text, including indentation.")
        if count > 1:
            raise ToolError(f"old_text appears {count} times; include more surrounding lines so it matches once.")
        updated = text.replace(old, new_text.replace("\r\n", "\n"), 1)
        file.write_bytes((updated.replace("\n", "\r\n") if crlf else updated).encode("utf-8"))
        self.files_written.add(self._rel(file))
        return f"edited {self._rel(file)}"

    def write_file(self, path: str, content: str) -> str:
        file = self._resolve(path, write=True)
        if file.exists():
            raise ToolError(f"'{path}' already exists; use replace_in_file to change it")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.replace("\r\n", "\n").encode("utf-8"))
        self.files_written.add(self._rel(file))
        return f"created {self._rel(file)} ({len(content)} characters)"

    def run_tests(self, target: str | None = None) -> str:
        # addopts= clears pytest.ini's own -q, otherwise two -q hide the "N passed" summary line
        cmd = [self.python, "-m", "pytest", "-o", "addopts=", "-q", "--no-header", "-p", "no:cacheprovider"]
        if target:
            target = target.strip().replace("\\", "/")
            if target.startswith("store/"):
                target = target[len("store/"):]
            if not re.fullmatch(r"tests/[\w./-]+(::[\w\[\]-]+)?", target) or ".." in target:
                raise ToolError("target must look like tests/test_file.py or tests/test_file.py::test_name")
            cmd.append(target)
        env = {k: v for k, v in os.environ.items() if k not in {"OTEL_EXPORTER_OTLP_ENDPOINT", "DATABASE_URL"}}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=self.test_timeout, env=env)
        except subprocess.TimeoutExpired:
            return f"exit code: timeout after {self.test_timeout}s"
        output = (proc.stdout + proc.stderr).strip().split("\n")
        return _truncate(f"exit code: {proc.returncode}\n" + "\n".join(output[-100:]))

    # ---- dispatch
    def call(self, name: str, args: dict) -> str:
        handlers = {
            "list_files": self.list_files, "read_file": self.read_file, "search": self.search,
            "replace_in_file": self.replace_in_file, "write_file": self.write_file, "run_tests": self.run_tests,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"ERROR: unknown tool '{name}'. Available: {', '.join(handlers)}, finish"
        try:
            return _truncate(str(handler(**args)))
        except ToolError as err:
            return f"ERROR: {err}"
        except TypeError as err:
            return f"ERROR: bad arguments for {name}: {err}"
        except (OSError, UnicodeDecodeError) as err:
            return f"ERROR: {type(err).__name__}: {err}"

    @staticmethod
    def preview(args: dict) -> str:
        return json.dumps({k: (v if len(str(v)) < 80 else str(v)[:77] + "...") for k, v in args.items()})
