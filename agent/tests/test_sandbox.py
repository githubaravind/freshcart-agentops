import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent.tools import Sandbox  # noqa: E402

STORE = Path(__file__).resolve().parents[2] / "store"


@pytest.fixture()
def sb(tmp_path):
    copy = tmp_path / "store"
    shutil.copytree(STORE, copy, ignore=shutil.ignore_patterns("__pycache__", "*.db", ".pytest_cache"))
    return Sandbox(copy)


@pytest.mark.parametrize("bad", ["../README.md", "/etc/passwd", "C:\\Windows\\win.ini", "app/../../x", "..\\x"])
def test_reads_outside_store_are_refused(sb, bad):
    assert sb.call("read_file", {"path": bad}).startswith("ERROR")


@pytest.mark.parametrize("bad", ["requirements.txt", "Dockerfile", "pytest.ini", "tests/conftest.py",
                                 "app/new.sh", "app/static/logo.png", "README.md"])
def test_writes_outside_allowed_area_are_refused(sb, bad):
    assert sb.call("write_file", {"path": bad, "content": "x"}).startswith("ERROR")


def test_cannot_overwrite_existing_file_with_write_file(sb):
    assert "already exists" in sb.call("write_file", {"path": "app/pricing.py", "content": "x"})


def test_store_prefix_is_tolerated(sb):
    assert "def price_cart" in sb.call("read_file", {"path": "store/app/pricing.py"})


def test_replace_requires_exactly_one_match(sb):
    assert "not found" in sb.call("replace_in_file", {"path": "app/pricing.py", "old_text": "nope nope", "new_text": "x"})
    assert "appears" in sb.call("replace_in_file", {"path": "app/pricing.py", "old_text": "amount", "new_text": "x"})


def test_replace_edits_and_preserves_crlf(sb):
    path = sb.root / "app" / "pricing.py"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    out = sb.call("replace_in_file", {"path": "app/pricing.py", "old_text": "GST_RATE_PERCENT = 5", "new_text": "GST_RATE_PERCENT = 6"})
    assert out.startswith("edited")
    raw = path.read_bytes()
    assert b"GST_RATE_PERCENT = 6" in raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_search_and_list(sb):
    assert "app/pricing.py" in sb.call("search", {"pattern": "def delivery_fee"})
    listing = sb.call("list_files", {"path": "app"})
    assert "app/main.py" in listing and "__pycache__" not in listing


def test_run_tests_rejects_option_injection(sb):
    assert sb.call("run_tests", {"target": "--co -q; rm -rf /"}).startswith("ERROR")
    assert sb.call("run_tests", {"target": "../x"}).startswith("ERROR")


def test_run_tests_runs_suite(sb):
    out = sb.call("run_tests", {"target": "tests/test_pricing.py"})
    assert out.startswith("exit code: 0"), out


def test_unknown_tool_and_bad_args(sb):
    assert "unknown tool" in sb.call("rm_rf", {})
    assert sb.call("read_file", {}).startswith("ERROR")


def test_run_tests_output_includes_pass_summary_line(sb):
    out = sb.call("run_tests", {"target": "tests/test_pricing.py"})
    assert " passed" in out.splitlines()[-1], out


def test_summary_line_skips_trailing_docs_link():
    from agent.runner import summarize_tests
    out = "....\n=== warnings summary ===\nx\n-- Docs: https://docs.pytest.org/\n17 passed, 1 warning in 2.31s"
    assert summarize_tests(out) == "17 passed, 1 warning in 2.31s"
    assert summarize_tests("no summary here") == "see run record"
