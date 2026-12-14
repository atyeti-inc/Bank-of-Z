#!/usr/bin/env python3
"""eval-ci-flake.py — Evaluates CI failure for flake characteristics vs causal PR diff defects.

Checks whether failing tests intersect with files touched by the PR diff.
If disjoint and not previously rerun, issues a targeted `gh run rerun <run_id> --failed`.
If already rerun or intersecting, outputs action: "remediate" and writes failure context.
"""

import argparse
import json
import os
import re
import subprocess
import sys


def parse_failing_test_names(logs: str) -> list[str]:
    """Extract test file, class, or suite names from failure logs."""
    found: set[str] = set()
    if not logs:
        return []

    # Java / Kotlin: [ERROR] Failures: / [ERROR] Tests run: ... Failures: 1 ...
    # e.g., TestTrinoCluster, com.example.FooTest, FooTest.java
    for m in re.finditer(r"\b([A-Z][a-zA-Z0-9_]+Test(?:Case)?)\b", logs):
        found.add(m.group(1))
    for m in re.finditer(r"\b([A-Z][a-zA-Z0-9_]+Spec)\b", logs):
        found.add(m.group(1))

    # Python: test_foo.py, tests/test_foo.py::test_func, FAILED test_*.py
    for m in re.finditer(r"([a-zA-Z0-9_/\\-]+\btest_[a-zA-Z0-9_]+\.py)\b", logs):
        found.add(os.path.basename(m.group(1)))
    for m in re.finditer(r"([a-zA-Z0-9_/\\-]+_test\.py)\b", logs):
        found.add(os.path.basename(m.group(1)))

    # TypeScript / JavaScript: foo.test.ts, foo.spec.js
    for m in re.finditer(r"([a-zA-Z0-9_/\\-]+\.(?:test|spec)\.[jt]sx?)\b", logs):
        found.add(os.path.basename(m.group(1)))

    # Go: foo_test.go
    for m in re.finditer(r"([a-zA-Z0-9_/\\-]+_test\.go)\b", logs):
        found.add(os.path.basename(m.group(1)))

    # Rust: tests/foo.rs
    for m in re.finditer(r"([a-zA-Z0-9_/\\-]+\.rs)\b", logs):
        base = os.path.basename(m.group(1))
        if "test" in base.lower():
            found.add(base)

    return sorted(list(found))


def get_touched_files(base_branch: str | None) -> list[str]:
    """Retrieve list of modified files in PR branch vs base."""
    target_base = base_branch or "main"
    diff_targets = [f"origin/{target_base}...HEAD", f"{target_base}...HEAD", "HEAD~1...HEAD"]
    for target in diff_targets:
        try:
            res = subprocess.run(
                ["git", "diff", "--name-only", target],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0:
                lines = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
                if lines:
                    return lines
        except Exception:
            pass

    # Fallback to gh pr diff
    try:
        res = subprocess.run(
            ["gh", "pr", "diff", "--name-only"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode == 0:
            lines = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
            if lines:
                return lines
    except Exception:
        pass

    return []


def normalize_stem(name: str) -> str:
    """Normalize a filename or class name to stem for comparison."""
    # Strip extension
    base = os.path.basename(name)
    stem, _ = os.path.splitext(base)
    # Strip common suffixes/prefixes
    stem = re.sub(r"\.(?:test|spec)$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"(?:_test|Test|Spec)$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"^test_", "", stem, flags=re.IGNORECASE)
    return stem.lower()


def check_intersection(failing_tests: list[str], touched_files: list[str]) -> bool:
    """Return True if any failing test intersects with touched files."""
    if not failing_tests or not touched_files:
        return False

    touched_stems = set()
    touched_basenames = set()
    for f in touched_files:
        touched_basenames.add(os.path.basename(f).lower())
        touched_stems.add(normalize_stem(f))

    for test in failing_tests:
        test_base = os.path.basename(test).lower()
        test_stem = normalize_stem(test)
        if test_base in touched_basenames:
            return True
        if test_stem and test_stem in touched_stems:
            return True
        # Check substring matches if stem is substantial (> 4 chars)
        if len(test_stem) >= 4:
            for ts in touched_stems:
                if len(ts) >= 4 and (test_stem in ts or ts in test_stem):
                    return True

    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="eval-ci-flake.py: Evaluate CI failure for flake vs causal PR defect")
    parser.add_argument("--pr", dest="pr", help="Pull request number")
    parser.add_argument("--repo", dest="repo", help="Target repository owner/name")
    parser.add_argument("--base-branch", dest="base_branch", help="Target base branch")
    args = parser.parse_args()

    artifacts_dir = os.environ.get("ARTIFACTS_DIR") or "."
    poll_result_file = os.path.join(artifacts_dir, "ci-poll-result.json")
    rerun_state_file = os.path.join(artifacts_dir, "ci-flake-rerun.json")
    context_file = os.path.join(artifacts_dir, "ci-remediation-context.json")

    poll_data = {}
    if os.path.exists(poll_result_file):
        try:
            with open(poll_result_file, "r", encoding="utf-8") as f:
                poll_data = json.load(f)
        except Exception:
            pass

    failing_checks = poll_data.get("failing") or []
    failing_logs = poll_data.get("failing_logs") or ""
    failing_run_ids = poll_data.get("failing_run_ids") or []
    base_branch = args.base_branch or poll_data.get("base_branch") or "main"
    repo = args.repo or os.environ.get("INPUTS_REPO") or os.environ.get("GITHUB_REPOSITORY")

    # If merge conflict, it's not a flake
    if "merge_conflict" in failing_checks:
        result = {
            "action": "remediate",
            "is_flake": False,
            "reason": "Merge conflict detected against base branch",
            "failing_checks": failing_checks,
        }
        with open(context_file, "w", encoding="utf-8") as f:
            json.dump({**poll_data, **result}, f)
        print(json.dumps(result))
        return 0

    touched_files = get_touched_files(base_branch)
    failing_tests = parse_failing_test_names(failing_logs)

    intersects = check_intersection(failing_tests, touched_files)

    # Check if rerun was already attempted
    rerun_attempted = False
    if os.path.exists(rerun_state_file):
        try:
            with open(rerun_state_file, "r", encoding="utf-8") as f:
                rerun_info = json.load(f)
                if rerun_info.get("attempted"):
                    rerun_attempted = True
        except Exception:
            pass

    # If tests are disjoint (flake candidate) and not previously rerun
    if not intersects and failing_run_ids and not rerun_attempted:
        rerun_success = False
        dispatched_ids: list[int] = []
        for run_id in failing_run_ids:
            cmd = ["gh", "run", "rerun", str(run_id), "--failed"]
            if repo:
                cmd.extend(["--repo", repo])
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                if res.returncode == 0:
                    rerun_success = True
                    dispatched_ids.append(run_id)
            except Exception:
                pass

        if rerun_success:
            try:
                with open(rerun_state_file, "w", encoding="utf-8") as f:
                    json.dump({"attempted": True, "dispatched_run_ids": dispatched_ids}, f)
            except Exception:
                pass

            result = {
                "action": "rerun",
                "is_flake": True,
                "reason": f"Failing tests ({', '.join(failing_tests) or 'external check'}) are disjoint from PR diff; rerun dispatched",
                "failing_checks": failing_checks,
                "dispatched_run_ids": dispatched_ids,
            }
            print(json.dumps(result))
            return 0

    # Otherwise, either it intersects, has no run IDs to rerun, or rerun already failed -> remediate
    reason = "Failing checks intersect with PR diff" if intersects else (
        "Flake rerun did not clear failure; escalating to agent remediation" if rerun_attempted else
        "Failing checks require remediation"
    )

    result = {
        "action": "remediate",
        "is_flake": not intersects,
        "reason": reason,
        "failing_checks": failing_checks,
        "failing_tests": failing_tests,
        "touched_files": touched_files,
    }

    try:
        with open(context_file, "w", encoding="utf-8") as f:
            json.dump({**poll_data, **result}, f)
    except Exception:
        pass

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
