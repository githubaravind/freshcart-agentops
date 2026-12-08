"""Put the demo back to its starting state, so it can be run again for the next audience.

`python -m agent demo-reset` does four things:
  1. store/ on the main branch goes back to the very first commit (the five planted bugs), as a new commit
  2. the demo issues are reopened and relabelled (the presenter adds `agent-fix` live)
  3. the agent's pull requests are closed and their branches deleted; its comments are removed from the issues
  4. the store container is rebuilt so the running site has the bugs again (and the load generator is running)
Only store/ is touched in git; the agent, dashboards and docs are left alone.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .github import Git, GitHub, GitHubError

DEMO_LABELS = ["bug"]  # how scripts/step2-create-issues.ps1 labels the demo issues
AGENT_COMMENT_PREFIX = "**FreshCart Fixer"
# A fact that is only true while the first planted bug exists: protects against restoring the wrong baseline.
BASELINE_CHECK = ("store/app/pricing.py", 'rule["value"] * 100')


@dataclass
class ResetReport:
    commit: str = ""  # the reset commit, empty when store/ was already at the baseline
    baseline: str = ""
    reopened: list[int] = field(default_factory=list)
    closed_prs: list[int] = field(default_factory=list)
    deleted_branches: list[str] = field(default_factory=list)
    deleted_comments: int = 0
    notes: list[str] = field(default_factory=list)


def parse_issue_list(text: str) -> list[int]:
    """'1-5' or '1,2,4' or '1-3,5' -> [1, 2, 3, 5]"""
    numbers: list[int] = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            low, high = part.split("-", 1)
            numbers.extend(range(int(low), int(high) + 1))
        else:
            numbers.append(int(part))
    return sorted(set(numbers))


def find_baseline(git: Git) -> str:
    """The first commit of the repository: Step 1, with the five bugs in store/."""
    roots = git.run("rev-list", "--max-parents=0", "HEAD").split()
    if not roots:
        raise GitHubError("This repository has no commits.")
    return roots[-1]


def reset_store(git: Git, baseline: str, branch: str = "main", push: bool = True, log=print) -> str:
    """Restore store/ to the baseline commit as a new commit. Returns the new commit id, or '' if nothing to do."""
    current = git.run("rev-parse", "--abbrev-ref", "HEAD")
    if current != branch:
        raise GitHubError(f"You are on branch '{current}'. Switch to '{branch}' first:  git checkout {branch}")
    if git.run("status", "--porcelain"):
        raise GitHubError("There are uncommitted changes. Commit or stash them first (git status shows them).")
    path, marker = BASELINE_CHECK
    if marker not in git.run("show", f"{baseline}:{path}", check=False):
        raise GitHubError(f"Commit {baseline[:7]} does not contain the planted bugs (expected {marker!r} in {path}). "
                          f"Pass the right commit with --baseline.")
    if push:
        git.run("pull", "--ff-only", "--quiet")
    git.run("rm", "-r", "-q", "-f", "--ignore-unmatch", "store")
    git.run("checkout", baseline, "--", "store")
    if not git.run("diff", "--cached", "--name-only"):
        log("  store/ already matches the baseline; no commit needed")
        return ""
    changed = git.run("diff", "--cached", "--name-only").splitlines()
    git.run("commit", "-q", "-m", "Demo reset: put the planted bugs back in store/\n\n"
            f"Restores store/ to {baseline[:7]} ({len(changed)} file(s) changed).")
    commit = git.run("rev-parse", "--short", "HEAD")
    if push:
        git.run("push", "--quiet", "origin", branch)
    log(f"  store/ restored to the baseline in commit {commit} ({len(changed)} file(s)){' and pushed' if push else ''}")
    return commit


def reset_github(gh: GitHub, issues: list[int], log=print) -> ResetReport:
    report = ResetReport()
    for number in issues:
        try:
            issue = gh.get_issue(number)
        except GitHubError as err:
            report.notes.append(f"issue #{number}: skipped ({err})")
            continue
        if issue.get("state") != "open":
            gh.reopen_issue(number)
            report.reopened.append(number)
        gh.set_labels(number, DEMO_LABELS)
        for comment in gh.list_comments(number):
            if (comment.get("body") or "").startswith(AGENT_COMMENT_PREFIX):
                gh.delete_comment(comment["id"])
                report.deleted_comments += 1
    for pr in gh.list_pulls("all"):
        branch = pr["head"]["ref"]
        if not branch.startswith("agent/"):
            continue
        if pr.get("state") == "open":
            gh.close_pull(pr["number"])
            report.closed_prs.append(pr["number"])
        gh.delete_branch(branch)
        report.deleted_branches.append(branch)
    log(f"  issues reopened: {report.reopened or 'none (already open)'}; labels reset to {DEMO_LABELS}; "
        f"{report.deleted_comments} agent comment(s) removed")
    log(f"  agent pull requests closed: {report.closed_prs or 'none'}; agent branches deleted: {len(report.deleted_branches)}")
    return report


def redeploy(root: Path, log=print, run=subprocess.run) -> bool:
    """Rebuild the store container (so the running site has the bugs again) and make sure shoppers are running."""
    steps = [["docker", "compose", "up", "-d", "--build", "store"],
             ["docker", "compose", "--profile", "load", "up", "-d"]]
    for cmd in steps:
        log("  $ " + " ".join(cmd))
        try:
            result = run(cmd, cwd=root)
        except (FileNotFoundError, OSError) as err:
            log(f"  could not run docker ({err}); start Docker Desktop and run the commands above yourself")
            return False
        if getattr(result, "returncode", 0) != 0:
            log("  docker reported an error; run the command above yourself to see why")
            return False
    return True


def wipe_workspace(workspace: Path, log=print) -> None:
    """Delete agent-workspace/ (old clones and run records). Git marks some files read-only on Windows."""
    def make_writable(function, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        function(path)

    if workspace.exists():
        shutil.rmtree(workspace, onerror=make_writable)
        log(f"  deleted {workspace}")
