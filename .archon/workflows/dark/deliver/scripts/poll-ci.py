#!/usr/bin/env python3
"""poll-ci.py — Fast adaptive CI polling & fail-fast PR preflight engine.

3-Tier Fast Adaptive Polling with a 42-Minute Hard Ceiling:
  - Minutes 0 to 2 (0-120s):   Interval = 15s
  - Minutes 2 to 4 (120-240s): Interval = 30s
  - Minutes 4+ (>240s):        Interval = 60s
  - Hard cutoff at 42 minutes (2520s): Immediately fails fast and aborts with exit code 1.
    Error: "CI poll timed out after 2520s (hard ceiling reached)"

Fail-Fast Remote PR Preflight:
  - If PR inspection cannot locate an active PR on the remote branch within 30s:
    Immediately aborts with exit code 1:
    "Fail-fast: No active pull request located on remote branch within 30s"

Check Classification & Conflict Inspection:
  - Green when all required checks have bucket == "pass" or "skipping", or clean PR with no checks.
  - Red when any check fails or PR has merge conflicts (failing: ["merge_conflict"]).
  - Captures failed step logs from gh for direct LLM remediation.
  - In-memory attempt tracking: ZERO disk-serialized state JSON files (no ci-remediation-state.json).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time


def get_poll_interval(elapsed_seconds: float) -> int:
    """Return the polling interval in seconds based on elapsed time.

    Tier 1 (0s - 120s): 15s
    Tier 2 (120s - 240s): 30s
    Tier 3 (240s - 360s): 60s
    """
    if elapsed_seconds < 120:
        return 15
    elif elapsed_seconds < 240:
        return 30
    else:
        return 60


def resolve_pr_number(cli_arg: str | None = None) -> str | None:
    """Resolve PR number across in-memory precedence tiers.

    Precedence:
      1. Explicit CLI argument
      2. INPUTS_PR_NUMBER / INPUTS_PR
      3. PR_NUMBER / PR
      4. gh pr view (current branch PR)
    """
    if cli_arg and cli_arg.strip():
        val = cli_arg.strip()
        if re.match(r"^\d+$", val):
            return val

    for env_var in ("INPUTS_PR_NUMBER", "INPUTS_PR", "PR_NUMBER", "PR"):
        val = os.environ.get(env_var, "").strip()
        if val and re.match(r"^\d+$", val):
            return val

    # Dynamic fallback: check current branch PR
    try:
        res = subprocess.run(
            ["gh", "pr", "view", "--json", "number", "-q", ".number"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip().isdigit():
            return res.stdout.strip()
    except Exception:
        pass

    return None


def resolve_repo(cli_repo: str | None = None) -> str | None:
    """Resolve target repository owner/name.

    Precedence:
      1. Explicit CLI argument
      2. INPUTS_REPO
      3. GITHUB_REPOSITORY / ORIGIN_REPO
      4. git remote get-url origin
    """
    if cli_repo and cli_repo.strip():
        return cli_repo.strip()

    for env_var in ("INPUTS_REPO", "GITHUB_REPOSITORY", "ORIGIN_REPO"):
        val = os.environ.get(env_var, "").strip()
        if val:
            return val

    try:
        res = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            url = res.stdout.strip()
            m = re.search(r"[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
            if m:
                return m.group(1)
    except Exception:
        pass

    return None


def resolve_branch(cli_branch: str | None = None) -> str | None:
    """Resolve current branch name."""
    if cli_branch and cli_branch.strip():
        return cli_branch.strip()

    for env_var in ("HEAD_BRANCH", "BRANCH", "INPUTS_BRANCH"):
        val = os.environ.get(env_var, "").strip()
        if val:
            return val

    try:
        res = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass

    return None


def run_preflight(
    pr_number: str | None,
    repo: str | None,
    branch: str | None,
    timeout_seconds: float = 30.0,
) -> dict:
    """Fail-fast preflight validation that PR exists on remote branch.

    If no active PR can be located within timeout_seconds, fails fast immediately.
    """
    deadline = time.time() + timeout_seconds

    while time.time() <= deadline:
        if pr_number:
            cmd = [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--json",
                "number,state,headRefName,mergeable,mergeStateStatus,baseRefName",
            ]
            if repo:
                cmd.extend(["--repo", repo])
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                try:
                    data = json.loads(res.stdout)
                    if data.get("state") in ("OPEN", None):
                        return data
                except json.JSONDecodeError:
                    pass

        if branch:
            cmd = [
                "gh",
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "open",
                "--json",
                "number,state,headRefName,mergeable,mergeStateStatus,baseRefName",
            ]
            if repo:
                cmd.extend(["--repo", repo])
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                try:
                    prs = json.loads(res.stdout)
                    if isinstance(prs, list) and len(prs) > 0:
                        return prs[0]
                except json.JSONDecodeError:
                    pass

        if time.time() + 0.5 >= deadline:
            break
        time.sleep(min(1.0, max(0.1, deadline - time.time())))

    sys.stderr.write("Fail-fast: No active pull request located on remote branch within 30s\n")
    sys.exit(1)


def check_merge_status(pr_number: str, repo: str | None) -> tuple[str, str | None, str]:
    """Check PR mergeability: returns (status, failing_check, base_branch)."""
    cmd = ["gh", "pr", "view", str(pr_number), "--json", "mergeable,mergeStateStatus,baseRefName"]
    if repo:
        cmd.extend(["--repo", repo])
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return "UNKNOWN", None, "main"
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return "UNKNOWN", None, "main"

    mergeable = (data.get("mergeable") or "").upper()
    merge_status = (data.get("mergeStateStatus") or "").upper()
    base_branch = data.get("baseRefName") or "main"

    if mergeable == "CONFLICTING" or merge_status == "DIRTY":
        return "CONFLICT", "merge_conflict", base_branch
    if mergeable == "MERGEABLE" or merge_status in ("CLEAN", "BLOCKED", "UNSTABLE", "HAS_HOOKS"):
        return "CLEAN", None, base_branch
    if mergeable == "UNKNOWN":
        return "UNKNOWN", None, base_branch
    return "CLEAN", None, base_branch


def check_ci_status(pr_number: str, repo: str | None) -> dict:
    """Inspect CI status for PR in a single probe."""
    # 1. Inspect merge conflicts
    merge_stat, conflict_name, base_branch = check_merge_status(pr_number, repo)
    if merge_stat == "UNKNOWN":
        time.sleep(2)
        merge_stat, conflict_name, base_branch = check_merge_status(pr_number, repo)
        if merge_stat == "UNKNOWN":
            return {
                "state": "pending",
                "detail": "PR mergeable status UNKNOWN; GitHub is computing merge status",
                "failing": [],
                "failing_run_ids": [],
                "completed_checks": [],
                "pending_checks": [],
                "pr_number": int(pr_number),
                "base_branch": base_branch,
            }

    if merge_stat == "CONFLICT":
        return {
            "state": "red",
            "detail": f"PR #{pr_number} has merge conflicts against base '{base_branch}'",
            "failing": ["merge_conflict"],
            "failing_run_ids": [],
            "completed_checks": [],
            "pending_checks": [],
            "base_branch": base_branch,
            "pr_number": int(pr_number),
            "failing_logs": f"Merge conflict detected against {base_branch}. Conflicting branch must be rebased.",
        }

    # 2. Inspect checks via gh pr checks
    cmd = ["gh", "pr", "checks", str(pr_number)]
    if repo:
        cmd.extend(["--repo", repo])
    cmd.extend(["--json", "name,bucket,state,link"])
    res = subprocess.run(cmd, capture_output=True, text=True)

    if res.returncode != 0 and "no checks reported" in (res.stdout + res.stderr).lower():
        api_cmd = [
            "gh",
            "api",
            f"repos/{repo}/actions/workflows" if repo else "repos/{owner}/{repo}/actions/workflows",
            "--jq",
            '[.workflows[] | select(.state == "active")] | length',
        ]
        api_res = subprocess.run(api_cmd, capture_output=True, text=True)
        active_count = None
        if api_res.returncode == 0:
            try:
                active_count = int(api_res.stdout.strip())
            except ValueError:
                pass
        if active_count == 0:
            return {
                "state": "green",
                "detail": "no checks configured on this repository — nothing to await",
                "failing": [],
                "failing_run_ids": [],
                "completed_checks": [],
                "pending_checks": [],
                "pr_number": int(pr_number),
                "base_branch": base_branch,
            }
        else:
            return {
                "state": "pending",
                "detail": "PR check preflight: active workflows exist but checks have not yet registered",
                "failing": [],
                "failing_run_ids": [],
                "completed_checks": [],
                "pending_checks": [],
                "pr_number": int(pr_number),
                "base_branch": base_branch,
            }

    try:
        checks = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {
            "state": "pending",
            "detail": f"Awaiting check status from GitHub: {res.stderr.strip()}",
            "failing": [],
            "failing_run_ids": [],
            "completed_checks": [],
            "pending_checks": [],
            "pr_number": int(pr_number),
            "base_branch": base_branch,
        }

    if not isinstance(checks, list):
        return {
            "state": "pending",
            "detail": "Unexpected check output format",
            "failing": [],
            "failing_run_ids": [],
            "completed_checks": [],
            "pending_checks": [],
            "pr_number": int(pr_number),
            "base_branch": base_branch,
        }

    if len(checks) == 0:
        return {
            "state": "green",
            "detail": "clean mergeable PR with zero checks",
            "failing": [],
            "failing_run_ids": [],
            "completed_checks": [],
            "pending_checks": [],
            "pr_number": int(pr_number),
            "base_branch": base_branch,
        }

    completed_checks = [c.get("name") or c.get("link") or "unknown" for c in checks if c.get("bucket") != "pending"]
    pending_checks = [c.get("name") or c.get("link") or "unknown" for c in checks if c.get("bucket") == "pending"]

    failing = [c for c in checks if c.get("bucket") not in ("pass", "skipping", "pending")]
    if failing:
        fail_names = [c.get("name", "unknown") for c in failing]
        run_ids: list[int] = []
        for c in failing:
            link = c.get("link") or ""
            m = re.search(r"/actions/runs/(\d+)", link)
            if m:
                try:
                    run_ids.append(int(m.group(1)))
                except ValueError:
                    pass

        logs = ""
        log_res = None
        # Try targeted log retrieval for failing run IDs first
        for run_id in run_ids:
            target_cmd = ["gh", "run", "view", str(run_id), "--log-failed"]
            if repo:
                target_cmd.extend(["--repo", repo])
            log_res = subprocess.run(target_cmd, capture_output=True, text=True)
            if log_res.returncode == 0 and log_res.stdout.strip():
                logs = log_res.stdout.strip()[:4000]
                break

        if not logs:
            log_cmd = ["gh", "run", "view", "--log-failed"]
            if repo:
                log_cmd.extend(["--repo", repo])
            log_res = subprocess.run(log_cmd, capture_output=True, text=True)
            if log_res.returncode == 0 and log_res.stdout.strip():
                logs = log_res.stdout.strip()[:4000]
            else:
                logs = f"Failed checks: {', '.join(fail_names)}. Inspect links:\n" + "\n".join(
                    f"- {c.get('name')}: {c.get('link', '')}" for c in failing
                )

        return {
            "state": "red",
            "detail": f"checks failed: {', '.join(fail_names)}",
            "failing": fail_names,
            "failing_run_ids": run_ids,
            "failing_logs": logs,
            "completed_checks": completed_checks,
            "pending_checks": pending_checks,
            "pr_number": int(pr_number),
            "base_branch": base_branch,
        }

    pending = [c for c in checks if c.get("bucket") == "pending"]
    if pending:
        return {
            "state": "pending",
            "detail": f"{len(pending)} check(s) running ({', '.join(c.get('name', '') for c in pending[:3])})",
            "failing": [],
            "failing_run_ids": [],
            "completed_checks": completed_checks,
            "pending_checks": pending_checks,
            "pr_number": int(pr_number),
            "base_branch": base_branch,
        }

    passed = [c for c in checks if c.get("bucket") == "pass"]
    skipped = [c for c in checks if c.get("bucket") == "skipping"]
    note = f"; skipped: {len(skipped)}" if skipped else ""
    return {
        "state": "green",
        "detail": f"all {len(passed)} required check(s) green{note}",
        "failing": [],
        "failing_run_ids": [],
        "completed_checks": completed_checks,
        "pending_checks": pending_checks,
        "pr_number": int(pr_number),
        "base_branch": base_branch,
    }


def poll_loop(
    pr_number: str,
    repo: str | None,
    branch: str | None,
    timeout_seconds: float = 2520.0,
    preflight_timeout: float = 30.0,
    window_seconds: float = 360.0,
) -> dict:
    """Run 3-tier adaptive polling with dynamic activity windowing until terminal green, red, or hard ceiling."""
    # Preflight check (< 30s)
    pr_data = run_preflight(pr_number, repo, branch, timeout_seconds=preflight_timeout)
    if pr_data and not pr_number:
        pr_number = str(pr_data.get("number"))

    start_time = time.time()
    current_window_deadline = start_time + window_seconds

    override_env = os.environ.get("FAST_POLL_INTERVALS") or os.environ.get("CHECK_CI_FAST_INTERVALS")
    custom_intervals = [float(x.strip()) for x in override_env.split(",") if x.strip()] if override_env else None
    poll_count = 0

    # Initial probe at t=0
    init_result = check_ci_status(pr_number, repo)
    poll_count += 1
    if init_result["state"] in ("green", "red"):
        init_result["elapsed_seconds"] = round(time.time() - start_time, 2)
        init_result["poll_count"] = poll_count
        return init_result

    # Baseline seeding: seed completed checks from initial probe
    completed_at_window_start = set(init_result.get("completed_checks", []))

    while True:
        elapsed = time.time() - start_time
        if elapsed >= timeout_seconds:
            sys.stderr.write(f"CI poll timed out after {int(timeout_seconds)}s (hard ceiling reached)\n")
            sys.exit(1)

        if custom_intervals is not None:
            interval = custom_intervals[poll_count - 1] if poll_count - 1 < len(custom_intervals) else custom_intervals[-1]
        else:
            interval = get_poll_interval(elapsed)

        remaining_ceiling = timeout_seconds - elapsed
        if remaining_ceiling <= 0:
            sys.stderr.write(f"CI poll timed out after {int(timeout_seconds)}s (hard ceiling reached)\n")
            sys.exit(1)

        remaining_window = current_window_deadline - time.time()
        if remaining_window > 0:
            sleep_time = min(float(interval), remaining_ceiling, remaining_window)
            time.sleep(max(0.01, sleep_time))

        elapsed = time.time() - start_time
        if elapsed >= timeout_seconds:
            sys.stderr.write(f"CI poll timed out after {int(timeout_seconds)}s (hard ceiling reached)\n")
            sys.exit(1)

        result = check_ci_status(pr_number, repo)
        poll_count += 1

        if result["state"] in ("green", "red"):
            result["elapsed_seconds"] = round(elapsed, 2)
            result["poll_count"] = poll_count
            return result

        # Pending checks: evaluate window boundary
        current_completed = set(result.get("completed_checks", []))
        now = time.time()
        if now >= current_window_deadline:
            newly_in_window = current_completed - completed_at_window_start
            if len(newly_in_window) > 0:
                current_window_deadline = now + window_seconds
                completed_at_window_start = set(current_completed)
                sys.stderr.write(
                    f"CI poll progress: {len(newly_in_window)} check(s) completed in window; extended deadline by {int(window_seconds)}s\n"
                )
            else:
                elapsed_total = int(now - start_time)
                sys.stderr.write(
                    f"CI poll timed out after {elapsed_total}s (inactivity timeout: zero checks completed in {int(window_seconds)}s window)\n"
                )
                sys.exit(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="poll-ci.py: Fast adaptive CI polling & fail-fast preflight")
    parser.add_argument("pr_pos", nargs="?", help="Pull request number (positional)")
    parser.add_argument("--pr", dest="pr_flag", help="Pull request number")
    parser.add_argument("--repo", help="Target repository owner/name")
    parser.add_argument("--branch", help="Target branch name")
    parser.add_argument("--preflight-timeout", type=float, default=30.0, help="Preflight timeout in seconds (default 30)")
    parser.add_argument("--timeout", type=float, default=2520.0, help="Hard ceiling timeout in seconds (default 2520)")
    parser.add_argument("--window", type=float, default=360.0, help="Activity window timeout in seconds (default 360)")
    parser.add_argument("--once", action="store_true", help="Execute single-shot probe without polling loop")
    parser.add_argument("--poll", action="store_true", help="Execute full adaptive polling loop")
    parser.add_argument("--preflight-only", action="store_true", help="Execute preflight check only")

    args = parser.parse_args()

    cli_pr = args.pr_flag or args.pr_pos
    pr_number = resolve_pr_number(cli_pr)
    repo = resolve_repo(args.repo)
    branch = resolve_branch(args.branch)

    preflight_timeout = float(os.environ.get("PREFLIGHT_TIMEOUT", args.preflight_timeout))
    total_timeout = float(os.environ.get("CI_POLL_TIMEOUT", args.timeout))
    window_seconds = float(os.environ.get("CI_POLL_WINDOW", os.environ.get("INPUTS_WINDOW", args.window)))

    is_engine_run = bool(os.environ.get("WORKFLOW_ID") or os.environ.get("INPUTS_POLL"))
    is_poll = args.poll or os.environ.get("INPUTS_POLL", "").lower() in ("true", "1", "yes")

    if args.preflight_only:
        pr_data = run_preflight(pr_number, repo, branch, timeout_seconds=preflight_timeout)
        print(json.dumps({"preflight": "passed", "pr_number": pr_data.get("number")}))
        return 0

    if is_poll:
        result = poll_loop(
            pr_number=pr_number or "",
            repo=repo,
            branch=branch,
            timeout_seconds=total_timeout,
            preflight_timeout=preflight_timeout,
            window_seconds=window_seconds,
        )
        artifacts_dir = os.environ.get("ARTIFACTS_DIR")
        if artifacts_dir and os.path.isdir(artifacts_dir):
            try:
                with open(os.path.join(artifacts_dir, "ci-poll-result.json"), "w", encoding="utf-8") as f:
                    json.dump(result, f)
            except Exception:
                pass
        print(json.dumps(result))
        if is_engine_run:
            return 0
        return 0 if result.get("state") == "green" else 1

    # Default / --once: single-shot probe
    pr_data = run_preflight(pr_number, repo, branch, timeout_seconds=preflight_timeout)
    if not pr_number and pr_data:
        pr_number = str(pr_data.get("number"))

    result = check_ci_status(pr_number, repo)
    artifacts_dir = os.environ.get("ARTIFACTS_DIR")
    if artifacts_dir and os.path.isdir(artifacts_dir):
        try:
            with open(os.path.join(artifacts_dir, "ci-poll-result.json"), "w", encoding="utf-8") as f:
                json.dump(result, f)
        except Exception:
            pass
    print(json.dumps(result))
    if is_engine_run:
        return 0
    return 0 if result.get("state") in ("green", "pending") else 1


if __name__ == "__main__":
    sys.exit(main())
