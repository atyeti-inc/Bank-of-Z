#!/usr/bin/env python3
"""gate-dco.py — Deterministic Developer Certificate of Origin (DCO) commit trailer verification gate."""

import json
import os
import re
import subprocess
import sys


def find_merge_base(current_branch: str, upstream_base: str, staging_branch: str, base_branch: str) -> str | None:
    """Find the best merge-base commit against known base branches."""
    candidates = []
    if upstream_base:
        candidates.extend([f"upstream/{upstream_base}", f"origin/{upstream_base}", upstream_base])
    if staging_branch:
        candidates.extend([f"origin/{staging_branch}", staging_branch])
    if base_branch:
        candidates.extend([f"origin/{base_branch}", base_branch])

    candidates.extend([
        "refs/remotes/origin/HEAD",
        "origin/main",
        "origin/master",
        "origin/dev",
        "main",
        "master",
        "dev",
    ])

    for cand in candidates:
        if cand == current_branch:
            continue
        res = subprocess.run(
            ["git", "merge-base", cand, "HEAD"],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()

    return None


def main() -> int:
    dco_setting = os.environ.get("INPUTS_DCO", "auto").strip().lower()
    upstream_repo = os.environ.get("INPUTS_UPSTREAM_REPO", "").strip()
    upstream_base = os.environ.get("INPUTS_UPSTREAM_BASE", "").strip()
    staging_branch = os.environ.get("INPUTS_STAGING_BRANCH", "").strip()
    base_branch = os.environ.get("INPUTS_BASE_BRANCH", "").strip()

    if dco_setting == "false":
        print(json.dumps({
            "dco_enforced": False,
            "dco_compliant": True,
            "reason": "explicitly_disabled",
        }, separators=(",", ":")))
        return 0

    enforce_dco = False
    if dco_setting == "true":
        enforce_dco = True
    else:  # "auto" or empty
        # Marker 1: upstream_repo set
        if upstream_repo:
            enforce_dco = True
        # Marker 2: git remote upstream exists
        if not enforce_dco:
            res = subprocess.run(["git", "remote", "get-url", "upstream"], capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip():
                enforce_dco = True
        # Marker 3: DCO config file exists
        if not enforce_dco:
            for p in [".github/dco.yml", ".github/dco.yaml", "dco.yml", "dco.yaml"]:
                if os.path.exists(p):
                    enforce_dco = True
                    break
        # Marker 4: PR template or CONTRIBUTING contains DCO / Signed-off-by
        if not enforce_dco:
            dco_pattern = re.compile(r"\b(DCO|Developer Certificate of Origin|Signed-off-by)\b", re.IGNORECASE)
            for doc in [
                ".github/pull_request_template.md",
                ".github/PULL_REQUEST_TEMPLATE.md",
                ".github/pull_request_template/pull_request_template.md",
                "pull_request_template.md",
                ".github/PULL_REQUEST_TEMPLATE",
                "CONTRIBUTING.md",
                "contributing.md",
                ".github/CONTRIBUTING.md",
            ]:
                if os.path.exists(doc):
                    try:
                        with open(doc, "r", encoding="utf-8", errors="ignore") as f:
                            if dco_pattern.search(f.read()):
                                enforce_dco = True
                                break
                    except Exception:
                        pass

    if not enforce_dco:
        print(json.dumps({
            "dco_enforced": False,
            "dco_compliant": True,
            "reason": "auto_detected_no_dco_policy",
        }, separators=(",", ":")))
        return 0

    # Enforcement is active. Determine merge-base.
    current_branch_res = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True)
    current_branch = current_branch_res.stdout.strip() if current_branch_res.returncode == 0 else ""

    merge_base = find_merge_base(current_branch, upstream_base, staging_branch, base_branch)
    log_args = ["git", "log", "--no-merges", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B%x1e"]

    current_head_res = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
    current_head = current_head_res.stdout.strip() if current_head_res.returncode == 0 else ""

    if not current_head:
        sys.stderr.write("gate-dco: Repository has no commits or HEAD cannot be read.\n")
        return 1

    if merge_base:
        if merge_base == current_head:
            # No commits ahead of base
            print(json.dumps({
                "dco_enforced": True,
                "dco_compliant": True,
                "verified_commits": 0,
            }, separators=(",", ":")))
            return 0
        log_args.append(f"{merge_base}..HEAD")
    else:
        # Avoid walking unbounded history when merge base cannot be resolved
        res_om = subprocess.run(["git", "rev-parse", "--verify", "origin/main"], capture_output=True, text=True)
        if res_om.returncode == 0:
            log_args.append("origin/main..HEAD")
        else:
            # Fallback to inspecting only the single tip commit (HEAD)
            log_args.extend(["-1", "HEAD"])

    res = subprocess.run(log_args, capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write(f"gate-dco: Failed to inspect git log: {res.stderr}\n")
        return 1

    raw_records = res.stdout.split("\x1e")
    commits = []
    for rec in raw_records:
        rec = rec.strip()
        if not rec:
            continue
        parts = rec.split("\x1f")
        if len(parts) >= 6:
            commits.append({
                "sha": parts[0].strip(),
                "author_name": parts[1].strip(),
                "author_email": parts[2].strip(),
                "committer_name": parts[3].strip(),
                "committer_email": parts[4].strip(),
                "body": parts[5],
            })

    if not commits:
        print(json.dumps({
            "dco_enforced": True,
            "dco_compliant": True,
            "verified_commits": 0,
        }, separators=(",", ":")))
        return 0

    dco_trailer_re = re.compile(
        r"^Signed-off-by:\s+(?P<name>[^<>\n\r]+?)\s+<(?P<email>[^<>@\s]+@[^<>@\s]+)>\s*$",
        re.MULTILINE,
    )

    violations = []
    for c in commits:
        body = c["body"]
        author_name = c["author_name"]
        author_email = c["author_email"]
        committer_name = c["committer_name"]
        committer_email = c["committer_email"]

        matches = list(dco_trailer_re.finditer(body))
        is_compliant = False
        for m in matches:
            t_name = m.group("name").strip()
            t_email = m.group("email").strip()
            if (t_name.lower() == author_name.lower() and t_email.lower() == author_email.lower()) or \
               (t_name.lower() == committer_name.lower() and t_email.lower() == committer_email.lower()):
                is_compliant = True
                break

        if not is_compliant:
            subject = body.strip().splitlines()[0] if body.strip() else "(no subject)"
            violations.append({
                "sha": c["sha"][:10],
                "subject": subject,
                "author": f"{author_name} <{author_email}>",
                "committer": f"{committer_name} <{committer_email}>",
                "found_trailers": [f"{m.group('name').strip()} <{m.group('email').strip()}>" for m in matches],
            })

    if violations:
        sys.stderr.write(f"gate-dco: Developer Certificate of Origin (DCO) validation failed for {len(violations)} commit(s):\n")
        for v in violations:
            sys.stderr.write(
                f"\n  Commit {v['sha']}: {v['subject']}\n"
                f"    Author:    {v['author']}\n"
                f"    Committer: {v['committer']}\n"
                f"    Expected:  Signed-off-by: {v['author']}\n"
            )
            if v["found_trailers"]:
                sys.stderr.write(f"    Found invalid/mismatched trailer(s): {', '.join(v['found_trailers'])}\n")
            else:
                sys.stderr.write("    No Signed-off-by trailer found.\n")
        sys.stderr.write(
            "\nRemediation:\n"
            "  Ensure all commits are signed with 'git commit -s' matching the committer or author identity.\n"
        )
        return 1

    print(json.dumps({
        "dco_enforced": True,
        "dco_compliant": True,
        "verified_commits": len(commits),
    }, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
