"""Command line:  python -m agent check | run --issue N | watch"""
from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
import time

from . import demo, telemetry
from .config import ROOT, get_settings
from .github import Git, GitHub, GitHubError
from .llm import LLMError, LLMRouter, list_models
from .runner import Runner


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def cmd_check(args, settings) -> int:
    ok = True

    def line(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(("  [ok]   " if good else "  [FAIL] ") + text)

    print("FreshCart Fixer - setup check")
    line(shutil.which("git") is not None, "git is installed")
    missing = [m for m in ("fastapi", "sqlalchemy", "pytest", "httpx") if importlib.util.find_spec(m) is None]
    line(not missing, "store test dependencies installed" if not missing
         else f"missing in this Python: {', '.join(missing)} (run scripts\\step3-setup.ps1)")
    line(bool(settings.github_token) and "/" in settings.github_repo and "your-github" not in settings.github_repo,
         f"GITHUB_TOKEN and GITHUB_REPO set ({settings.github_repo or 'empty'})")
    if settings.github_token and settings.github_repo:
        try:
            info = GitHub(settings.github_repo, settings.github_token).repo_info()
            perms = info.get("permissions", {})
            line(True, f"GitHub repo reachable: {info['full_name']} (default branch {info['default_branch']})")
            line(perms.get("push", True), "token can push to the repo")
        except GitHubError as err:
            line(False, f"GitHub: {err}")
    router = LLMRouter.from_settings(settings)
    line(bool(router.providers), f"LLM providers: {router.describe()}")
    if settings.otel_endpoint:
        reachable, note = telemetry.ping(settings.otel_endpoint)
        print(("  [ok]   " if reachable else "  [note] ") + "telemetry: " + note
              + ("" if reachable else " - start the stack with `docker compose up -d`; the agent works without it"))
    else:
        print("  [note] telemetry is off (AGENT_OTEL_ENDPOINT is empty)")
    if args.ping and router.providers:
        try:
            reply = router.complete([{"role": "user", "content": "Reply with the single word OK."}], [
                {"name": "noop", "description": "unused", "parameters": {"type": "object", "properties": {}}}])
            line(True, f"LLM answered via {reply.provider} ({reply.model}) in {reply.latency_s:.1f}s: {reply.text.strip()[:40]!r}")
            for failure in reply.failures:
                print(f"         earlier provider failed: {failure['provider']}: {failure['error'][:90]}")
        except LLMError as err:
            line(False, f"LLM ping failed: {err}")
    print("\nAll good." if ok else "\nFix the [FAIL] lines above, then run check again.")
    return 0 if ok else 1


def cmd_models(args, settings) -> int:
    """List the model ids each configured key can use (to pick GROQ_MODEL / GEMINI_MODEL)."""
    for name in settings.provider_order:
        if not settings.keys.get(name):
            continue
        print(f"\n{name} (currently set to {settings.models[name]}):")
        try:
            for model in list_models(name, settings.keys[name]):
                print(f"  {model}")
        except LLMError as err:
            print(f"  could not list models: {err}")
    return 0


def build_runner(settings) -> Runner:
    if not settings.github_token or not settings.github_repo:
        sys.exit("Set GITHUB_TOKEN and GITHUB_REPO in .env first.")
    if settings.otel_endpoint:
        telemetry.configure(settings.otel_endpoint, scrub=settings.secrets())
        print(f"telemetry -> {settings.otel_endpoint} (service {telemetry.SERVICE_NAME}, "
              f"instance {telemetry.get().instance_id})")
    return Runner(settings, GitHub(settings.github_repo, settings.github_token), LLMRouter.from_settings(settings))


def cmd_run(args, settings) -> int:
    outcome = build_runner(settings).run_issue(args.issue, dry_run=args.dry_run)
    telemetry.shutdown()
    print(f"\nResult: {outcome.status}" + (f"  {outcome.pr_url}" if outcome.pr_url else ""))
    if outcome.record_path:
        print(f"Run record: {outcome.record_path}")
    return 0 if outcome.status in ("pr_opened", "dry_run") else 1


def cmd_demo_reset(args, settings) -> int:
    """Put the demo back to its starting state (bugs in store/, issues open, no agent PRs)."""
    if not settings.github_token or not settings.github_repo:
        sys.exit("Set GITHUB_TOKEN and GITHUB_REPO in .env first.")
    try:
        issues = demo.parse_issue_list(args.issues)
    except ValueError:
        sys.exit(f"--issues must look like 1-5 or 1,2,4 (got '{args.issues}')")
    git, gh = Git(ROOT, settings.github_token), GitHub(settings.github_repo, settings.github_token)
    try:
        baseline = args.baseline or demo.find_baseline(git)
    except GitHubError as err:
        sys.exit(f"ERROR: {err}")
    print(f"Demo reset for {settings.github_repo}. This will:")
    print(f"  1. restore store/ on '{args.branch}' to commit {baseline[:7]} (the planted bugs) as a new commit and push it")
    print(f"  2. reopen issues {issues}, set their labels back to {demo.DEMO_LABELS}, remove the agent's comments")
    print("  3. close the agent's pull requests and delete their agent/* branches")
    print("  4. " + ("rebuild the store container (skipped: --no-docker)" if args.no_docker else "rebuild the store container and start the load generator"))
    if args.wipe_workspace:
        print("  5. delete agent-workspace/ (old clones and run records)")
    if not args.yes and input("Type 'reset' to continue: ").strip().lower() != "reset":
        print("Cancelled. Nothing was changed.")
        return 1
    try:
        demo.reset_store(git, baseline, branch=args.branch)
        demo.reset_github(gh, issues)
    except GitHubError as err:
        print(f"\nERROR: {err}")
        return 1
    if args.wipe_workspace:
        demo.wipe_workspace(settings.workspace)
    if not args.no_docker:
        demo.redeploy(ROOT)
    print("\nDone. The store has its bugs again; give the 5xx box about 2 minutes to climb back to red.")
    print(f"To start the demo: add the 'agent-fix' label to issue #1 (or run:  python -m agent run --issue 1)")
    return 0


def cmd_watch(args, settings) -> int:
    runner = build_runner(settings)
    print(f"Watching {settings.github_repo} for open issues labelled '{settings.label}' every {args.interval}s. Ctrl+C to stop.")
    try:
        while True:
            try:
                issues = runner.gh.labelled_issues(settings.label)
            except GitHubError as err:
                print(f"GitHub error: {err}")
                issues = []
            pause = args.interval
            for issue in issues:
                outcome = runner.run_issue(issue["number"], dry_run=args.dry_run)
                if outcome.infra:
                    pause = max(pause, 180)  # no model available (quota/credit): do not hammer the APIs
                    print("  waiting 3 minutes before trying again ...")
            time.sleep(pause)
    except KeyboardInterrupt:
        print("\nStopped.")
        telemetry.shutdown()
        return 0


def main() -> int:
    _utf8()
    parser = argparse.ArgumentParser(prog="python -m agent", description="FreshCart Fixer: GitHub issue -> tested pull request")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check", help="verify setup (git, dependencies, GitHub, LLM keys)")
    p.add_argument("--ping", action="store_true", help="also send one tiny test message to the LLM")
    sub.add_parser("models", help="list the models your API keys can use")
    p = sub.add_parser("run", help="fix one issue")
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--dry-run", action="store_true", help="do everything except push / open the PR / comment")
    p = sub.add_parser("demo-reset", help="put the demo back to its starting state so it can be run again")
    p.add_argument("--issues", default="1-5", help="demo issue numbers to reopen (default 1-5)")
    p.add_argument("--branch", default="main")
    p.add_argument("--baseline", help="commit holding the planted bugs (default: the first commit)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--no-docker", action="store_true", help="do not rebuild the store container")
    p.add_argument("--wipe-workspace", action="store_true", help="also delete agent-workspace/")
    p = sub.add_parser("watch", help="poll GitHub for issues labelled agent-fix")
    p.add_argument("--interval", type=int, default=30)
    p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    return {"check": cmd_check, "models": cmd_models, "run": cmd_run, "watch": cmd_watch,
            "demo-reset": cmd_demo_reset}[args.command](args, settings)


if __name__ == "__main__":
    sys.exit(main())
