"""Turns one GitHub issue into a pull request, with safety checks before anything is pushed."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import telemetry as otel
from .agent import AgentResult, run_agent
from .github import Git, GitHub, GitHubError
from .tools import Sandbox


@dataclass
class RunOutcome:
    issue: int
    status: str  # pr_opened | dry_run | failed
    detail: str = ""
    pr_url: str = ""
    branch: str = ""
    record_path: str = ""
    infra: bool = False  # failed because no LLM was available (quota, credit) - not the issue's fault


def summarize_tests(output: str) -> str:
    """The 'N passed ...' line from pytest output (not the last line, which can be a warnings link)."""
    for line in reversed(output.splitlines()):
        if re.search(r"\b\d+ (passed|failed|error)", line):
            return line.strip(" =")
    return "see run record"


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit] or "fix"


class Runner:
    def __init__(self, settings, gh: GitHub, llm, remote_url: str | None = None, python: str | None = None, log=print):
        self.s, self.gh, self.llm, self.python, self.log = settings, gh, llm, python, log
        self._announced: set[int] = set()  # issues we already commented on "picked up" (watch mode retries)
        self.remote_url = remote_url or f"https://github.com/{settings.github_repo}.git"
        # A local path/URL used in tests needs no token; github.com does.
        self.token = settings.github_token if self.remote_url.startswith("https://github.com/") else ""

    # ------------------------------------------------------------------ helpers
    def _scrub(self, text: str) -> str:
        for secret in self.s.secrets():
            text = text.replace(secret, "***")
        return text

    def _comment(self, number: int, body: str, dry_run: bool) -> None:
        if dry_run:
            return
        try:
            self.gh.comment(number, body)
        except GitHubError as err:
            self.log(f"  (could not comment on #{number}: {err})")

    def _fail(self, number: int, reason: str, dry_run: bool, record: dict, record_path: Path,
              infra: bool = False) -> RunOutcome:
        reason = self._scrub(reason)
        self.log(f"  FAILED: {reason}")
        record["outcome"] = {"status": "failed", "detail": reason, "infra": infra}
        record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        if infra:
            self.log("  (no model was available, so the issue was left untouched on GitHub; run it again later)")
            return RunOutcome(number, "failed", reason, record_path=str(record_path), infra=True)
        if not dry_run:
            self._comment(number, f"**FreshCart Fixer could not produce a safe fix.**\n\n{reason}\n\nA human should take a look.", dry_run)
            try:
                self.gh.remove_label(number, self.s.label)
                self.gh.add_labels(number, ["agent-failed"])
            except GitHubError:
                pass
        return RunOutcome(number, "failed", reason, record_path=str(record_path))

    # ------------------------------------------------------------------ main flow
    def run_issue(self, number: int, dry_run: bool = False) -> RunOutcome:
        """One issue, start to finish, recorded as one trace (agent.run) plus run metrics."""
        started = time.time()
        with otel.span("agent.run", {"agent.issue": number, "agent.dry_run": dry_run,
                                     "agent.providers": self.llm.describe()}, otel.SERVER) as span:
            outcome = self._run_issue(number, dry_run, span)
            label = "infra_failed" if outcome.infra else outcome.status
            span.set("agent.outcome", label)
            if outcome.pr_url:
                span.set("agent.pr_url", outcome.pr_url)
            if outcome.status == "failed":
                span.fail(outcome.detail[:300])
            otel.log("INFO" if outcome.status != "failed" else "WARN",
                     f"issue #{number}: {label}" + (f" ({outcome.pr_url})" if outcome.pr_url else ""),
                     {"agent.issue": number, "agent.outcome": label})
        elapsed = time.time() - started
        otel.count("agent.runs", 1, {"outcome": label}, description="Agent runs by outcome")
        otel.observe("agent.run.duration", elapsed, {"outcome": label}, unit="s", bounds=otel.RUN_BOUNDS,
                     description="Wall-clock time of a whole agent run")
        otel.flush()  # a finished run should show up in Grafana right away
        return outcome

    def _run_issue(self, number: int, dry_run: bool, run_span) -> RunOutcome:
        started = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.s.workspace.mkdir(parents=True, exist_ok=True)
        runs_dir = self.s.workspace / "runs"
        runs_dir.mkdir(exist_ok=True)
        record_path = runs_dir / f"issue-{number}-{stamp}-{time.time_ns() % 10**6:06d}.json"

        issue = self.gh.get_issue(number)
        self.log(f"\n=== Issue #{number}: {issue['title']} ===")
        record: dict = {"issue": number, "title": issue["title"], "started": stamp, "dry_run": dry_run,
                        "providers": self.llm.describe()}

        if number not in self._announced:
            self._announced.add(number)
            self._comment(number, "**FreshCart Fixer picked this up.** I'll reproduce it with a test, fix it and open a pull request.", dry_run)

        # 1. fresh clone + branch
        work = self.s.workspace / f"issue-{number}-{stamp}"
        extra = 1
        while work.exists():  # two runs in the same second (tests, quick retries)
            extra += 1
            work = self.s.workspace / f"issue-{number}-{stamp}-{extra}"
        git = Git(None, self.token)
        try:
            with otel.span("git.clone"):
                git.run("clone", "--quiet", "--depth", "50", self.remote_url, str(work), cwd=self.s.workspace)
        except GitHubError as err:
            return self._fail(number, f"Could not clone the repository: {err}", dry_run, record, record_path)
        git = Git(work, self.token)
        git.run("config", "user.name", "FreshCart Fixer (AI agent)")
        git.run("config", "user.email", "fixer-agent@users.noreply.github.com")
        base_branch = git.run("rev-parse", "--abbrev-ref", "HEAD")
        branch = f"agent/issue-{number}-{_slug(issue['title'])}-{time.strftime('%H%M%S')}"
        git.run("checkout", "-q", "-b", branch)
        self.log(f"  workspace: {work}\n  branch:    {branch}")

        sandbox = Sandbox(work / "store", python=self.python)

        # 2. baseline: the suite should be green before we touch anything
        with otel.span("tests.baseline") as baseline_span:
            baseline = sandbox.run_tests()
            baseline_ok = baseline.startswith("exit code: 0")
            baseline_span.set("agent.tests.passed", baseline_ok)
        self.log(f"  baseline tests: {'pass' if baseline_ok else 'FAIL'}")
        if not baseline_ok:
            return self._fail(number, "The existing test suite does not pass before any change, so I cannot verify a fix.\n\n```\n" + baseline[-800:] + "\n```", dry_run, record, record_path)

        # 3. the agent works
        self.log(f"  models: {self.llm.describe()}")
        with otel.span("agent.loop") as loop_span:
            result: AgentResult = run_agent(self.llm, sandbox, issue, self.s.max_steps, self.log)
            loop_span.update({"agent.status": result.status, "agent.steps": len(result.steps),
                              "agent.llm_calls": len(result.llm_calls),
                              "gen_ai.usage.input_tokens": result.input_tokens,
                              "gen_ai.usage.output_tokens": result.output_tokens})
            if result.status != "fixed":
                loop_span.fail(result.error or result.summary or "agent did not fix the issue")
        run_span.update({"gen_ai.usage.input_tokens": result.input_tokens,
                         "gen_ai.usage.output_tokens": result.output_tokens,
                         "agent.llm_calls": len(result.llm_calls),
                         "agent.fallbacks": sum(len(c["fallbacks"]) for c in result.llm_calls)})
        record["agent"] = {"status": result.status, "root_cause": result.root_cause, "summary": result.summary,
                           "input_tokens": result.input_tokens, "output_tokens": result.output_tokens,
                           "rate_limit_wait_s": round(getattr(self.llm, "total_wait_s", 0)),
                           "llm_calls": result.llm_calls, "steps": result.steps, "error": result.error}
        if result.status != "fixed":
            why = result.error or result.summary or "The agent gave up."
            infra = result.error.startswith("All LLM providers failed")
            return self._fail(number, f"Agent status: {result.status}. {why}", dry_run, record, record_path, infra=infra)

        # 4. independent verification (never trust the model's own claim)
        with otel.span("verify.independent_tests") as verify_span:
            final = sandbox.run_tests()
            verify_span.set("agent.tests.passed", final.startswith("exit code: 0"))
        if not final.startswith("exit code: 0"):
            return self._fail(number, "The agent said it was fixed, but the full test suite fails:\n\n```\n" + final[-800:] + "\n```", dry_run, record, record_path)

        status_lines = git.run("status", "--porcelain").splitlines()
        changed = [line[3:].strip().strip('"') for line in status_lines]
        outside = [p for p in changed if not p.startswith("store/")]
        if outside:
            return self._fail(number, f"Refusing to push: files changed outside store/: {', '.join(outside)}", dry_run, record, record_path)
        src_changed = [p for p in changed if p.startswith("store/app/")]
        tests_changed = [p for p in changed if p.startswith("store/tests/")]
        if not src_changed:
            return self._fail(number, "The agent made no change to the application code.", dry_run, record, record_path)

        warnings = []
        if not tests_changed:
            warnings.append("No test was added or changed. Review carefully.")
        removed = re.findall(r"^-\s*def test_", git.run("diff", "HEAD", "-U0"), flags=re.M)
        if removed:
            warnings.append(f"{len(removed)} existing test function(s) were removed or renamed. Review carefully.")

        diff_stat = git.run("diff", "HEAD", "--stat") or "(new files only)"
        record["verification"] = {"changed_files": changed, "warnings": warnings, "final_tests": summarize_tests(final)}

        if dry_run:
            self.log("\n  DRY RUN - nothing pushed. Changes are in the workspace folder above.")
            self.log("  changed: " + ", ".join(changed))
            record["outcome"] = {"status": "dry_run"}
            record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
            return RunOutcome(number, "dry_run", "ok", branch=branch, record_path=str(record_path))

        # 5. commit, push, open the PR
        git.run("add", "-A", "store")
        git.run("commit", "-q", "-m", f"Fix #{number}: {issue['title']}\n\n{result.summary}")
        try:
            with otel.span("git.push"):
                git.run("push", "--quiet", "-u", "origin", branch)
            providers_used = sorted({c["provider"] + "/" + c["model"] for c in result.llm_calls})
            fallbacks = sum(len(c["fallbacks"]) for c in result.llm_calls)
            body = "\n".join([
                f"Fixes #{number}", "",
                "## Root cause", result.root_cause or "(not stated)", "",
                "## What changed", result.summary, "",
                "## Files", "```", diff_stat, "```", "",
                "## Verification",
                f"- Full test suite passes ({summarize_tests(final)}) on a clean clone, checked by the runner, not just by the model.",
                f"- Baseline before the change: passing.",
                *([f"- WARNING: {w}" for w in warnings] or []), "",
                "## How the AI did it",
                f"- Models used: {', '.join(providers_used)}",
                f"- {len(result.llm_calls)} model calls, {result.input_tokens:,} input / {result.output_tokens:,} output tokens, "
                f"{fallbacks} provider fallback(s), {len(result.steps)} tool steps, {time.time() - started:.0f}s total",
                "", "_Opened automatically by FreshCart Fixer. Please review before merging._",
            ])
            with otel.span("github.pull_request"):
                pr = self.gh.create_pull_request(f"Fix #{number}: {issue['title']}", self._scrub(body), branch, base_branch)
        except GitHubError as err:
            return self._fail(number, f"Could not push or open the pull request: {err}", dry_run, record, record_path)

        self._comment(number, f"**FreshCart Fixer opened a pull request:** {pr['html_url']}\n\nRoot cause: {result.root_cause or 'see PR'}", dry_run)
        try:
            self.gh.remove_label(number, self.s.label)
            self.gh.add_labels(number, ["agent-pr-opened"])
        except GitHubError:
            pass
        self.log(f"\n  PR opened: {pr['html_url']}")
        record["outcome"] = {"status": "pr_opened", "pr_url": pr["html_url"], "seconds": round(time.time() - started)}
        record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return RunOutcome(number, "pr_opened", "ok", pr["html_url"], branch, str(record_path))
