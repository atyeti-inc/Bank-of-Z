"""tests/test_dco_gate.py — Unit and integration tests for repo-local DCO verification gate and hook installer."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_DCO_SCRIPT = REPO_ROOT / ".archon" / "workflows" / "dark" / "deliver" / "scripts" / "gate-dco.py"
INSTALL_HOOKS_SCRIPT = REPO_ROOT / ".archon" / "scripts" / "install-dco-hooks.sh"


class TestDcoGate(unittest.TestCase):
    """Behavioral tests for gate-dco.py and install-dco-hooks.sh."""

    def _init_repo(self, user_name="Alice Smith", user_email="alice@example.com"):
        td = tempfile.TemporaryDirectory()
        repo = Path(td.name)
        subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", user_name], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", user_email], cwd=repo, check=True, capture_output=True)
        return td, repo

    def test_gate_dco_signed_commit_passes(self):
        """Repository with valid Signed-off-by commit exits 0 and outputs compliant JSON."""
        td, repo = self._init_repo()
        try:
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-s", "-m", "feat: signed commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "true"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 0, f"Expected 0, got {res.returncode}. Stderr: {res.stderr}")
            payload = json.loads(res.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
            self.assertEqual(payload.get("verified_commits"), 1)
        finally:
            td.cleanup()

    def test_gate_dco_unsigned_commit_fails(self):
        """Repository with unsigned commit exits 1 and writes violation to stderr."""
        td, repo = self._init_repo()
        try:
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: unsigned commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "true"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 1, f"Expected 1, got {res.returncode}")
            self.assertIn("Developer Certificate of Origin (DCO) validation failed", res.stderr)
            self.assertIn("No Signed-off-by trailer found", res.stderr)
        finally:
            td.cleanup()

    def test_gate_dco_mismatched_trailer_fails(self):
        """Commit signed with different name/email than committer/author exits 1."""
        td, repo = self._init_repo()
        try:
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            msg = "feat: mismatched trailer\n\nSigned-off-by: Bob Jones <bob@example.com>"
            subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "true"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 1, f"Expected 1, got {res.returncode}")
            self.assertIn("Found invalid/mismatched trailer(s)", res.stderr)
            self.assertIn("Bob Jones <bob@example.com>", res.stderr)
        finally:
            td.cleanup()

    def test_gate_dco_explicitly_disabled(self):
        """Setting INPUTS_DCO=false bypasses verification and exits 0."""
        td, repo = self._init_repo()
        try:
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: unsigned commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "false"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 0, f"Expected 0, got {res.returncode}. Stderr: {res.stderr}")
            payload = json.loads(res.stdout)
            self.assertFalse(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
            self.assertEqual(payload.get("reason"), "explicitly_disabled")
        finally:
            td.cleanup()

    def test_gate_dco_auto_detection_upstream_remote(self):
        """Setting up upstream remote triggers enforcement under auto mode."""
        td, repo = self._init_repo()
        try:
            subprocess.run(["git", "remote", "add", "upstream", "https://github.com/IBM/Bank-of-Z.git"], cwd=repo, check=True, capture_output=True)
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: unsigned commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "auto"}
            res_fail = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_fail.returncode, 1)
            self.assertIn("Developer Certificate of Origin (DCO) validation failed", res_fail.stderr)

            # Amending commit with valid -s sign-off passes under auto mode
            subprocess.run(["git", "commit", "--amend", "-s", "-C", "HEAD"], cwd=repo, check=True, capture_output=True)
            res_pass = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_pass.returncode, 0)
            payload = json.loads(res_pass.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
        finally:
            td.cleanup()

    def test_gate_dco_auto_detection_config_file(self):
        """Presence of .github/dco.yml config file triggers enforcement under auto mode."""
        td, repo = self._init_repo()
        try:
            dco_config_dir = repo / ".github"
            dco_config_dir.mkdir(parents=True, exist_ok=True)
            (dco_config_dir / "dco.yml").write_text("require: true\n")
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: unsigned commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "auto"}
            res_fail = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_fail.returncode, 1)
            self.assertIn("Developer Certificate of Origin (DCO) validation failed", res_fail.stderr)

            # Amending commit with valid -s sign-off passes under auto mode
            subprocess.run(["git", "commit", "--amend", "-s", "-C", "HEAD"], cwd=repo, check=True, capture_output=True)
            res_pass = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_pass.returncode, 0)
            payload = json.loads(res_pass.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
        finally:
            td.cleanup()

    def test_gate_dco_auto_detection_contributing_doc(self):
        """Presence of CONTRIBUTING.md with DCO policy triggers enforcement under auto mode."""
        td, repo = self._init_repo()
        try:
            (repo / "CONTRIBUTING.md").write_text("All contributions must adhere to the Developer Certificate of Origin (DCO).\n")
            test_file = repo / "sample.txt"
            test_file.write_text("content\n")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "feat: unsigned commit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "auto"}
            res_fail = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_fail.returncode, 1)
            self.assertIn("Developer Certificate of Origin (DCO) validation failed", res_fail.stderr)

            # Amending commit with valid -s sign-off passes under auto mode
            subprocess.run(["git", "commit", "--amend", "-s", "-C", "HEAD"], cwd=repo, check=True, capture_output=True)
            res_pass = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)
            self.assertEqual(res_pass.returncode, 0)
            payload = json.loads(res_pass.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
        finally:
            td.cleanup()

    def test_gate_dco_zero_commits_ahead(self):
        """When HEAD matches merge-base, exits 0 with verified_commits: 0."""
        td, repo = self._init_repo()
        try:
            test_file = repo / "sample.txt"
            test_file.write_text("initial\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-s", "-m", "feat: initial"], cwd=repo, check=True, capture_output=True)

            subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "true", "INPUTS_BASE_BRANCH": "main"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 0, f"Expected 0, got {res.returncode}. Stderr: {res.stderr}")
            payload = json.loads(res.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
            self.assertEqual(payload.get("verified_commits"), 0)
        finally:
            td.cleanup()

    def test_gate_dco_ignores_merge_commits(self):
        """Merge commits without DCO trailers do not cause validation failure."""
        td, repo = self._init_repo()
        try:
            # 1. Initial signed commit on main
            (repo / "base.txt").write_text("base\n")
            subprocess.run(["git", "add", "base.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-s", "-m", "feat: base commit"], cwd=repo, check=True, capture_output=True)

            # 2. Branch feature and make a signed commit
            subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True, capture_output=True)
            (repo / "feature.txt").write_text("feature\n")
            subprocess.run(["git", "add", "feature.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-s", "-m", "feat: feature work"], cwd=repo, check=True, capture_output=True)

            # 3. Main makes a signed commit
            subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
            (repo / "main_update.txt").write_text("main update\n")
            subprocess.run(["git", "add", "main_update.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-s", "-m", "chore: main update"], cwd=repo, check=True, capture_output=True)

            # 4. Merge main into feature (default merge commit, no -s trailer)
            subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "merge", "main", "--no-edit"], cwd=repo, check=True, capture_output=True)

            env = {**os.environ, "INPUTS_DCO": "true", "INPUTS_BASE_BRANCH": "main"}
            res = subprocess.run([sys.executable, str(GATE_DCO_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True)

            self.assertEqual(res.returncode, 0, f"Expected 0 with merge commit ignored, got {res.returncode}. Stderr: {res.stderr}")
            payload = json.loads(res.stdout)
            self.assertTrue(payload.get("dco_enforced"))
            self.assertTrue(payload.get("dco_compliant"))
            self.assertEqual(payload.get("verified_commits"), 1)
        finally:
            td.cleanup()

    def test_install_dco_hooks_installs_executable(self):
        """Running install-dco-hooks.sh creates executable prepare-commit-msg."""
        td, repo = self._init_repo()
        try:
            res = subprocess.run(["bash", str(INSTALL_HOOKS_SCRIPT), str(repo)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Expected 0, got {res.returncode}. Stderr: {res.stderr}")

            hook_file = repo / ".git" / "hooks" / "prepare-commit-msg"
            self.assertTrue(hook_file.is_file(), f"Expected {hook_file} to exist")
            self.assertTrue(os.access(hook_file, os.X_OK), "Expected hook to be executable")
        finally:
            td.cleanup()

    def test_installed_hook_auto_signs_commit(self):
        """Creating a commit with hook installed automatically appends valid DCO trailer."""
        td, repo = self._init_repo()
        try:
            subprocess.run(["bash", str(INSTALL_HOOKS_SCRIPT), str(repo)], check=True, capture_output=True)

            test_file = repo / "sample.txt"
            test_file.write_text("hook content\n")
            subprocess.run(["git", "add", "sample.txt"], cwd=repo, check=True, capture_output=True)
            # Regular commit without -s
            subprocess.run(["git", "commit", "-m", "feat: commit via hook"], cwd=repo, check=True, capture_output=True)

            log_res = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=repo, check=True, capture_output=True, text=True)
            self.assertIn("Signed-off-by: Alice Smith <alice@example.com>", log_res.stdout)
        finally:
            td.cleanup()

    def test_install_dco_hooks_non_git_repo(self):
        """Running hook installer outside a git repo exits 1 with error."""
        with tempfile.TemporaryDirectory() as td:
            non_git = Path(td)
            res = subprocess.run(["bash", str(INSTALL_HOOKS_SCRIPT), str(non_git)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1, f"Expected 1, got {res.returncode}")
            self.assertIn("install-dco-hooks: Not a git repository.", res.stderr)


if __name__ == "__main__":
    unittest.main()
