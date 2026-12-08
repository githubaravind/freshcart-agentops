"""Minimal GitHub REST client and git helpers (standard library + the git CLI)."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"


class GitHubError(Exception):
    pass


class GitHub:
    def __init__(self, repo: str, token: str):
        self.repo, self.token = repo, token

    def _request(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(
            API + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "freshcart-fixer",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:300]
            raise GitHubError(f"{method} {path} -> HTTP {err.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise GitHubError(f"{method} {path} failed: {err}") from None

    def repo_info(self) -> dict:
        return self._request("GET", f"/repos/{self.repo}")

    def get_issue(self, number: int) -> dict:
        issue = self._request("GET", f"/repos/{self.repo}/issues/{number}")
        if "pull_request" in issue:
            raise GitHubError(f"#{number} is a pull request, not an issue")
        return issue

    def labelled_issues(self, label: str) -> list[dict]:
        items = self._request("GET", f"/repos/{self.repo}/issues?state=open&labels={label}&per_page=20") or []
        return [i for i in items if "pull_request" not in i]

    def comment(self, number: int, body: str) -> None:
        self._request("POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": body})

    def add_labels(self, number: int, labels: list[str]) -> None:
        self._request("POST", f"/repos/{self.repo}/issues/{number}/labels", {"labels": labels})

    def remove_label(self, number: int, label: str) -> None:
        try:
            self._request("DELETE", f"/repos/{self.repo}/issues/{number}/labels/{label}")
        except GitHubError:
            pass  # already gone

    # ---- used by `python -m agent demo-reset` to put the demo back to its starting state
    def list_pulls(self, state: str = "all") -> list[dict]:
        return self._request("GET", f"/repos/{self.repo}/pulls?state={state}&per_page=100") or []

    def close_pull(self, number: int) -> None:
        self._request("PATCH", f"/repos/{self.repo}/pulls/{number}", {"state": "closed"})

    def delete_branch(self, branch: str) -> None:
        try:
            self._request("DELETE", f"/repos/{self.repo}/git/refs/heads/{branch}")
        except GitHubError:
            pass  # already deleted

    def reopen_issue(self, number: int) -> None:
        self._request("PATCH", f"/repos/{self.repo}/issues/{number}", {"state": "open"})

    def set_labels(self, number: int, labels: list[str]) -> None:
        self._request("PUT", f"/repos/{self.repo}/issues/{number}/labels", {"labels": labels})

    def list_comments(self, number: int) -> list[dict]:
        return self._request("GET", f"/repos/{self.repo}/issues/{number}/comments?per_page=100") or []

    def delete_comment(self, comment_id: int) -> None:
        self._request("DELETE", f"/repos/{self.repo}/issues/comments/{comment_id}")

    def create_pull_request(self, title: str, body: str, head: str, base: str) -> dict:
        return self._request("POST", f"/repos/{self.repo}/pulls",
                             {"title": title, "body": body, "head": head, "base": base})


class Git:
    """Runs git in one working copy. The token is passed per command and never stored on disk."""

    def __init__(self, cwd: Path | None, token: str = ""):
        self.cwd, self.token = cwd, token

    def run(self, *args: str, check: bool = True, cwd: Path | None = None) -> str:
        cmd = ["git"]
        if self.token:
            basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            cmd += ["-c", f"http.extraheader=Authorization: Basic {basic}"]
        cmd += list(args)
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        proc = subprocess.run(cmd, cwd=cwd or self.cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300, env=env)
        output = (proc.stdout + proc.stderr).rstrip()  # keep leading spaces: porcelain lines start with one
        if self.token:
            output = output.replace(self.token, "***")
        if check and proc.returncode != 0:
            raise GitHubError(f"git {args[0]} failed: {output[:400]}")
        return output
