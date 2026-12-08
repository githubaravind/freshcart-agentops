import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent import demo  # noqa: E402
from agent.github import Git, GitHubError  # noqa: E402

BUGGY = 'def discount(rule):\n    amount = rule["value"] * 100\n    return amount\n'
FIXED = 'def discount(rule):\n    amount = rule["value"] // 100\n    return amount\n'


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def repo(tmp_path):
    """A work copy plus a bare 'GitHub'. Commit 1 = the planted bugs, commits 2-3 = what the agent's PRs did."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
    sh(work, "config", "user.email", "t@t")
    sh(work, "config", "user.name", "t")
    (work / "store" / "app").mkdir(parents=True)
    (work / "store" / "tests").mkdir()
    (work / "store" / "app" / "pricing.py").write_text(BUGGY)
    (work / "store" / "tests" / "test_pricing.py").write_text("def test_ok():\n    pass\n")
    (work / "agent_code.py").write_text("# the agent itself\n")
    sh(work, "add", "-A")
    sh(work, "commit", "-q", "-m", "Step 1")
    baseline = sh(work, "rev-parse", "HEAD")
    sh(work, "push", "-q", "origin", "main")
    # the agent's fixes arrive as merged pull requests (new commits on main)
    (work / "store" / "app" / "pricing.py").write_text(FIXED)
    (work / "store" / "tests" / "test_bug_save10.py").write_text("def test_save10():\n    pass\n")
    sh(work, "add", "-A")
    sh(work, "commit", "-q", "-m", "Merge pull request #6 from x/agent/issue-2")
    (work / "agent_code.py").write_text("# the agent itself, now with telemetry\n")  # outside store/: must survive
    sh(work, "add", "-A")
    sh(work, "commit", "-q", "-m", "Step 4")
    sh(work, "push", "-q", "origin", "main")
    return work, bare, baseline


def test_store_goes_back_to_the_baseline_and_nothing_else_changes(repo):
    work, bare, baseline = repo
    git = Git(work)
    assert demo.find_baseline(git) == baseline
    commit = demo.reset_store(git, baseline, log=lambda *_: None)
    assert commit
    assert (work / "store" / "app" / "pricing.py").read_text() == BUGGY
    assert not (work / "store" / "tests" / "test_bug_save10.py").exists()  # the agent's new test is gone too
    assert (work / "agent_code.py").read_text() == "# the agent itself, now with telemetry\n"  # untouched
    assert sh(work, "diff", baseline, "HEAD", "--", "store") == ""
    assert sh(bare, "rev-parse", "main") == sh(work, "rev-parse", "HEAD")  # pushed
    assert sh(work, "status", "--porcelain") == ""


def test_running_the_reset_twice_is_harmless(repo):
    work, bare, baseline = repo
    git = Git(work)
    demo.reset_store(git, baseline, log=lambda *_: None)
    head = sh(work, "rev-parse", "HEAD")
    assert demo.reset_store(git, baseline, log=lambda *_: None) == ""
    assert sh(work, "rev-parse", "HEAD") == head  # no empty commit


def test_a_demo_can_be_reset_again_after_a_second_round_of_fixes(repo):
    work, bare, baseline = repo
    git = Git(work)
    demo.reset_store(git, baseline, log=lambda *_: None)
    (work / "store" / "app" / "pricing.py").write_text(FIXED)  # the next audience's PR gets merged
    sh(work, "commit", "-q", "-am", "Merge pull request #9")
    sh(work, "push", "-q", "origin", "main")
    assert demo.reset_store(git, baseline, log=lambda *_: None)
    assert (work / "store" / "app" / "pricing.py").read_text() == BUGGY


def test_refuses_uncommitted_changes_and_wrong_branch(repo):
    work, bare, baseline = repo
    git = Git(work)
    (work / "notes.txt").write_text("unsaved work")
    with pytest.raises(GitHubError, match="uncommitted"):
        demo.reset_store(git, baseline, log=lambda *_: None)
    (work / "notes.txt").unlink()
    sh(work, "checkout", "-q", "-b", "feature")
    with pytest.raises(GitHubError, match="Switch to 'main'"):
        demo.reset_store(git, baseline, log=lambda *_: None)


def test_refuses_a_baseline_that_has_no_planted_bugs(repo):
    work, bare, baseline = repo
    fixed_commit = sh(work, "rev-parse", "HEAD")
    with pytest.raises(GitHubError, match="does not contain the planted bugs"):
        demo.reset_store(Git(work), fixed_commit, log=lambda *_: None)
    assert (work / "store" / "app" / "pricing.py").read_text() == FIXED  # nothing was touched


# ---- GitHub side

class FakeGitHub:
    def __init__(self):
        self.issues = {
            1: {"state": "closed", "labels": ["bug", "agent-pr-opened"]},
            2: {"state": "open", "labels": ["bug", "agent-fix"]},
            3: {"state": "closed", "labels": []},
        }
        self.comments = {1: [{"id": 11, "body": "**FreshCart Fixer picked this up.**"},
                             {"id": 12, "body": "**FreshCart Fixer opened a pull request:** https://x"},
                             {"id": 13, "body": "A human comment that must stay"}],
                         2: [], 3: []}
        self.pulls = [
            {"number": 6, "state": "closed", "head": {"ref": "agent/issue-2-a"}},   # merged earlier
            {"number": 7, "state": "open", "head": {"ref": "agent/issue-1-b"}},
            {"number": 9, "state": "open", "head": {"ref": "feature/mine"}},         # not the agent's: leave alone
        ]
        self.closed, self.deleted_branches, self.deleted_comments, self.reopened = [], [], [], []

    def get_issue(self, n):
        if n not in self.issues:
            from agent.github import GitHubError
            raise GitHubError("404")
        return {"number": n, **self.issues[n]}

    def reopen_issue(self, n): self.issues[n]["state"] = "open"; self.reopened.append(n)
    def set_labels(self, n, labels): self.issues[n]["labels"] = list(labels)
    def list_comments(self, n): return self.comments[n]
    def delete_comment(self, cid): self.deleted_comments.append(cid)
    def list_pulls(self, state="all"): return self.pulls
    def close_pull(self, n): self.closed.append(n)
    def delete_branch(self, b): self.deleted_branches.append(b)


def test_github_is_put_back_to_the_starting_state():
    gh = FakeGitHub()
    report = demo.reset_github(gh, [1, 2, 3, 99], log=lambda *_: None)
    assert all(i["state"] == "open" and i["labels"] == ["bug"] for i in gh.issues.values())
    assert gh.reopened == [1, 3] and report.reopened == [1, 3]
    assert gh.deleted_comments == [11, 12]  # the human comment (13) stays
    assert gh.closed == [7] and sorted(gh.deleted_branches) == ["agent/issue-1-b", "agent/issue-2-a"]
    assert any("#99" in note for note in report.notes)


# ---- docker and small helpers

def test_redeploy_runs_the_two_docker_commands_and_reports_failure():
    seen = []

    class Done:
        returncode = 0

    assert demo.redeploy(Path("."), log=lambda *_: None, run=lambda cmd, cwd: seen.append(cmd) or Done()) is True
    assert seen[0] == ["docker", "compose", "up", "-d", "--build", "store"] and "--profile" in seen[1]

    def no_docker(cmd, cwd):
        raise FileNotFoundError("docker")

    assert demo.redeploy(Path("."), log=lambda *_: None, run=no_docker) is False


def test_issue_list_parsing():
    assert demo.parse_issue_list("1-5") == [1, 2, 3, 4, 5]
    assert demo.parse_issue_list("1, 3-4,3") == [1, 3, 4]
    with pytest.raises(ValueError):
        demo.parse_issue_list("one")


def test_wipe_workspace_removes_read_only_files(tmp_path):
    folder = tmp_path / "agent-workspace" / "clone" / ".git"
    folder.mkdir(parents=True)
    locked = folder / "objects.pack"
    locked.write_text("x")
    locked.chmod(0o444)
    demo.wipe_workspace(tmp_path / "agent-workspace", log=lambda *_: None)
    assert not (tmp_path / "agent-workspace").exists()
