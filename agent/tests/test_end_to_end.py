"""Whole flow with NO network: a scripted 'model' fixes the SAVE10 bug in a local git clone.

Proves the plumbing (clone -> branch -> baseline -> agent tools -> verification ->
commit -> push -> PR text) works, independent of any real LLM.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent.config import Settings  # noqa: E402
from agent.llm import LLMResult, ToolCall  # noqa: E402
from agent.runner import Runner  # noqa: E402

REPO = Path(__file__).resolve().parents[2]

NEW_TEST = '''from app.pricing import LineItem, price_cart


def test_save10_takes_ten_percent_off():
    items = [LineItem("A", "A", 100_000, 1)]  # Rs 1000
    assert price_cart(items, "SAVE10").discount == 10_000


def test_fresh20_is_capped():
    items = [LineItem("A", "A", 200_000, 1)]  # Rs 2000 -> 20% = Rs 400, cap Rs 150
    assert price_cart(items, "FRESH20").discount == 15_000
'''


class ScriptedLLM:
    """Plays a fixed sequence of tool calls, like a model that already knows the answer."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def describe(self):
        return "scripted(test)"

    def complete(self, messages, tools):
        name, args = self.script.pop(0)
        self.calls.append(name)
        return LLMResult(text="", tool_calls=[ToolCall(f"call_{len(self.calls)}", name, args)],
                         provider="scripted", model="test", input_tokens=100, output_tokens=20, latency_s=0.01)


class FakeGitHub:
    def __init__(self):
        self.events = []

    def get_issue(self, n):
        return {"number": n, "title": "SAVE10 discount gives only Rs 10 off", "body": "On Rs 1000 the discount is -Rs 10."}

    def comment(self, n, body): self.events.append(("comment", n, body[:60]))
    def add_labels(self, n, labels): self.events.append(("add_labels", n, labels))
    def remove_label(self, n, label): self.events.append(("remove_label", n, label))

    def create_pull_request(self, title, body, head, base):
        self.events.append(("pr", title, head, base, body))
        return {"html_url": "https://github.com/x/y/pull/1"}


@pytest.fixture()
def remote(tmp_path):
    """A local 'GitHub': copy the project, commit it, expose it as a bare repo."""
    src = tmp_path / "src"
    shutil.copytree(REPO, src, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.db", ".pytest_cache", "agent-workspace", ".venv"))
    run = lambda *a, cwd=src: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    run("add", "-A")
    run("commit", "-q", "-m", "init")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)], check=True)
    return bare


def settings(tmp_path):
    return Settings(github_token="TOKEN123", github_repo="x/y", workspace=tmp_path / "ws", max_steps=15)


FIX = ("replace_in_file", {"path": "app/pricing.py", "old_text": '        amount = rule["value"] * 100',
                          "new_text": '        amount = cart_subtotal * rule["value"] // 100'})


def test_full_run_opens_a_pr(tmp_path, remote):
    llm = ScriptedLLM([
        ("search", {"pattern": "percent"}),
        ("read_file", {"path": "app/pricing.py"}),
        ("write_file", {"path": "tests/test_discounts_regression.py", "content": NEW_TEST}),
        ("run_tests", {"target": "tests/test_discounts_regression.py"}),   # fails: bug reproduced
        FIX,
        ("run_tests", {}),
        ("finish", {"status": "fixed", "root_cause": "percent discounts were computed as rupees", "summary": "Use percent of subtotal."}),
    ])
    gh = FakeGitHub()
    out = Runner(settings(tmp_path), gh, llm, remote_url=str(remote), log=lambda *_: None).run_issue(2)
    assert out.status == "pr_opened", out.detail
    kinds = [e[0] for e in gh.events]
    assert "pr" in kinds and ("remove_label", 2, "agent-fix") in gh.events
    pr_body = next(e for e in gh.events if e[0] == "pr")[4]
    assert "Fixes #2" in pr_body and "scripted/test" in pr_body and "TOKEN123" not in pr_body
    # the branch really reached the remote with both the fix and the new test
    branches = subprocess.run(["git", "branch", "--list", "agent/*"], cwd=remote, capture_output=True, text=True).stdout
    assert "agent/issue-2-" in branches
    files = subprocess.run(["git", "diff", "--name-only", "main", branches.split()[-1]], cwd=remote, capture_output=True, text=True).stdout.split()
    assert sorted(files) == ["store/app/pricing.py", "store/tests/test_discounts_regression.py"]
    record = json.loads(Path(out.record_path).read_text())
    assert record["outcome"]["status"] == "pr_opened" and record["agent"]["input_tokens"] == 700


def test_agent_claiming_fixed_without_fixing_is_rejected(tmp_path, remote):
    llm = ScriptedLLM([("finish", {"status": "fixed", "root_cause": "", "summary": "trust me"})])
    gh = FakeGitHub()
    out = Runner(settings(tmp_path), gh, llm, remote_url=str(remote), log=lambda *_: None).run_issue(2)
    assert out.status == "failed" and "no change to the application code" in out.detail
    assert not any(e[0] == "pr" for e in gh.events)
    assert ("add_labels", 2, ["agent-failed"]) in gh.events


def test_breaking_the_suite_is_caught_by_the_runner(tmp_path, remote):
    llm = ScriptedLLM([
        ("replace_in_file", {"path": "app/pricing.py", "old_text": "GST_RATE_PERCENT = 5", "new_text": "GST_RATE_PERCENT = 9"}),
        ("finish", {"status": "fixed", "root_cause": "x", "summary": "done"}),
    ])
    gh = FakeGitHub()
    out = Runner(settings(tmp_path), gh, llm, remote_url=str(remote), log=lambda *_: None).run_issue(2)
    assert out.status == "failed" and "test suite fails" in out.detail
    assert not any(e[0] == "pr" for e in gh.events)


def test_dry_run_pushes_nothing(tmp_path, remote):
    llm = ScriptedLLM([FIX, ("finish", {"status": "fixed", "root_cause": "r", "summary": "s"})])
    gh = FakeGitHub()
    out = Runner(settings(tmp_path), gh, llm, remote_url=str(remote), log=lambda *_: None).run_issue(2, dry_run=True)
    assert out.status == "dry_run" and gh.events == []
    assert subprocess.run(["git", "branch", "--list", "agent/*"], cwd=remote, capture_output=True, text=True).stdout.strip() == ""


def test_llm_outage_leaves_the_issue_untouched(tmp_path, remote):
    from agent.llm import LLMError

    class DeadLLM:
        total_wait_s = 0
        def describe(self): return "dead"
        def complete(self, messages, tools): raise LLMError("All LLM providers failed:\n  - gemini: quota")

    gh = FakeGitHub()
    runner = Runner(settings(tmp_path), gh, DeadLLM(), remote_url=str(remote), log=lambda *_: None)
    out = runner.run_issue(2)
    assert out.status == "failed" and out.infra
    assert not any(e[0] in ("add_labels", "remove_label", "pr") for e in gh.events)
    runner.run_issue(2)  # a retry must not post a second "picked up" comment
    assert sum(1 for e in gh.events if e[0] == "comment") == 1
