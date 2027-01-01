#!/usr/bin/env python3
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "daemon-gate-precheck.py"


def run(cmd, cwd, **kwargs):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(cwd),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        **kwargs.pop("env", {}),
    }
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, check=False, **kwargs)


class DaemonGatePrecheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.gh = self.repo / "gh"
        self.gh.write_text("#!/bin/sh\nexit 1\n")
        self.gh.chmod(0o755)
        run(["git", "init", "-b", "main"], self.repo)
        run(["git", "config", "user.email", "test@example.com"], self.repo)
        run(["git", "config", "user.name", "Test User"], self.repo)
        (self.repo / "README.md").write_text("base\n")
        run(["git", "add", "."], self.repo)
        run(["git", "commit", "-m", "base"], self.repo)
        run(["git", "checkout", "-b", "feature"], self.repo)
        # The gate is scoped to VoiceLayer by its origin remote (is_voicelayer_repo).
        run(["git", "remote", "add", "origin", "https://github.com/example/voicelayer.git"], self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, command, **env):
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "test-session",
        }
        return run(
            ["python3", str(HOOK)],
            cwd=self.repo,
            env={"PATH": f"{self.repo}{os.pathsep}{os.environ['PATH']}", "CLAUDE_PROJECT_DIR": str(self.repo), **env},
            input=json.dumps(payload),
        )

    def commit_file(self, relative_path, body="change\n"):
        path = self.repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        run(["git", "add", relative_path], self.repo)
        run(["git", "commit", "-m", f"touch {relative_path}"], self.repo)

    def test_blocks_admin_merge_when_daemon_change_has_no_runtime_artifact(self):
        self.commit_file("src/paths.ts")

        result = self.invoke("gh pr merge 123 --squash --delete-branch --admin")

        self.assertNotEqual(result.returncode, 0)
        body = json.loads(result.stdout)
        self.assertEqual(body["decision"], "block")
        self.assertIn("NON-NEGOTIABLE DAEMON VERIFICATION GATE", body["reason"])
        self.assertIn("./scripts/voicelayer-verify.sh", body["reason"])

    def test_blocks_repository_named_in_the_environment(self):
        command = f"cd {self.repo.parent} && gh pr merge 123 --admin"

        self.assertEqual(self.invoke(command).returncode, 0)
        self.assertEqual(self.invoke(command, GH_REPO="example/other").returncode, 0)
        result = self.invoke(command, GH_REPO="example/voicelayer")

        self.assertEqual(result.returncode, 2)
        self.assertIn("example/voicelayer PR 123", json.loads(result.stdout)["reason"])

    def test_blocks_when_github_does_not_answer(self):
        self.gh.write_text("#!/bin/sh\nexec sleep 60\n")

        result = self.invoke("gh pr merge 123 --squash")

        self.assertEqual(result.returncode, 2)
        self.assertIn("did not answer within 10 seconds", json.loads(result.stdout)["reason"])

    def test_allows_admin_merge_when_matching_runtime_artifact_exists(self):
        self.commit_file("src/socket-handlers.ts")
        sha = run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip()
        short = run(["git", "rev-parse", "--short", "HEAD"], self.repo).stdout.strip()
        verified = self.repo / ".verified"
        verified.mkdir()
        (verified / f"verified-runtime-feature-{short}.txt").write_text(f"Verified-Runtime: {sha}\n")

        result = self.invoke("gh pr merge 123 --squash --delete-branch --admin")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})

    def test_finds_pr_proof_in_linked_worktree(self):
        linked = self.repo / "PR [123]\ncheckout"
        run(["git", "worktree", "add", "--detach", str(linked)], self.repo).check_returncode()
        (linked / "src").mkdir()
        (linked / "src/daemon.ts").write_text("change\n")
        run(["git", "add", "src/daemon.ts"], linked).check_returncode()
        run(["git", "commit", "-m", "change daemon"], linked).check_returncode()
        sha = run(["git", "rev-parse", "HEAD"], linked).stdout.strip()
        self.gh.write_text(
            "#!/bin/sh\n"
            'case "$2" in\n'
            "  diff) echo src/daemon.ts ;;\n"
            f"  view) echo {sha} ;;\nesac\n"
        )
        verified = linked / ".verified"
        verified.mkdir()
        artifact = verified / f"verified-runtime-pr-{sha[:7]}.txt"
        artifact.write_text(f"Verified-Runtime: {sha[:7]}\n")
        command = "gh pr merge 123 --squash"
        self.assertEqual(self.invoke(command).returncode, 2)
        artifact.write_text(f"Verified-Runtime: {sha}\n")
        self.assertEqual(self.invoke(command).returncode, 0)
        linked.rename(self.repo / "moved")
        self.assertEqual(self.invoke(command).returncode, 2)

    def test_allows_admin_merge_when_branch_does_not_touch_daemon_files(self):
        self.commit_file("docs/readme.md")

        result = self.invoke("gh pr merge 123 --squash --delete-branch --admin")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})

    def test_allows_swift_tests_only(self):
        self.commit_file("flow-bar/Tests/VoiceBarTests/DaemonTests.swift")
        self.assertEqual(self.invoke("gh pr merge 123").returncode, 0)

    def test_blocks_daemon_change_alongside_swift_tests(self):
        self.commit_file("flow-bar/Tests/VoiceBarTests/DaemonTests.swift")
        self.commit_file("src/daemon.ts")
        result = self.invoke("gh pr merge 123")
        self.assertEqual(result.returncode, 2)
        reason = json.loads(result.stdout)["reason"]
        self.assertIn("src/daemon.ts", reason)
        self.assertNotIn("flow-bar/Tests/", reason)

    def test_blocks_squash_without_proof(self):
        self.commit_file("src/mcp-server.ts")

        result = self.invoke("gh pr merge 123 --squash --delete-branch")

        self.assertEqual(result.returncode, 2)
        self.assertIn("src/mcp-server.ts", json.loads(result.stdout)["reason"])

    def test_refusal_explains_unattended_corpus_verification(self):
        self.commit_file("src/daemon.ts")
        sha = run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip()
        result = self.invoke("gh pr merge 123")
        self.assertEqual(result.returncode, 2)
        reason = json.loads(result.stdout)["reason"]
        self.assertIn("scripts/voicelayer-verify.sh --corpus", reason)
        self.assertIn("PR's own checkout", reason)
        self.assertIn("2 to 3 minutes", reason)
        self.assertIn(f"Add `Verified-Runtime: {sha}` to the PR body", reason)
        self.assertNotRegex(reason.lower(), r"\b(press|speak|f5)\b")

    def test_blocks_pinned_merge_without_proof(self):
        self.commit_file("src/daemon.ts")
        sha = run(["git", "rev-parse", "HEAD"], self.repo).stdout.strip()
        result = self.invoke(f"gh pr merge 123 --merge --match-head-commit {sha}")
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"Verified-Runtime: {sha}", json.loads(result.stdout)["reason"])

    def test_blocks_auto_without_proof(self):
        self.commit_file("src/daemon.ts")
        self.assertEqual(self.invoke("gh pr merge 123 --auto").returncode, 2)

    def test_checks_each_merge_in_its_own_context(self):
        self.commit_file("src/daemon.ts")
        for command in [
            "gh pr merge",
            "cd . && MODE=test gh pr merge 123 --rebase",
            f'"{self.gh}" pr merge 123',
            "gh pr merge 42 -R example/other;gh pr merge 123",
            "gh pr merge --help\ngh pr merge 123 && gh pr merge --disable-auto",
            "gh pr merge 123 --admin && gh pr view 42 --repo example/other",
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command).returncode, 2)

    def test_merge_command_forms(self):
        self.commit_file("src/daemon.ts")
        for form in [
            "( gh pr merge 5 --admin )",
            "! gh pr merge 5 --admin",
            "timeout 60 gh pr merge 5 --admin",
            "sudo -u x gh pr merge 5 --admin",
            "nice -n 5 gh pr merge 5 --admin",
            "env -i gh pr merge 5 --admin",
            "nohup gh pr merge 5 --admin",
            "time -p gh pr merge 5 --admin",
            "command -p gh pr merge 5 --admin",
            "stdbuf -oL gh pr merge 5 --admin",
            "xargs -n1 gh pr merge --admin",
            "if true; then gh pr merge 5 --admin; fi",
            'for n in 5; do gh pr merge "$n" --admin; done',
            "if false; then true; else gh pr merge 5 --admin; fi",
            "{ gh pr merge --admin; }",
            "(gh pr merge --admin)",
            "env TOOL=gh gh pr merge 5 --admin",
        ]:
            for command in (form, form.replace("--admin", "--squash")):
                with self.subTest(command=command):
                    result = self.invoke(command)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("src/daemon.ts", json.loads(result.stdout)["reason"])

    def test_merge_text_commands(self):
        self.commit_file("src/daemon.ts")
        for program in ("echo", "printf", "rg", "grep"):
            with self.subTest(program=program):
                command = f"{program} gh pr merge 5"
                self.assertEqual(self.invoke(command + " --squash").returncode, 0)
                self.assertEqual(self.invoke(command + " --admin").returncode, 2)
        self.assertEqual(self.invoke("gh pr merge 5 --admin '").returncode, 0)

    def test_skips_non_merges_and_other_targets(self):
        self.commit_file("src/daemon.ts")
        for command in [
            "gh pr merge 123 --disable-auto", "gh pr merge --help", "gh pr merge -h",
            "gh pr merge 123 --squash -R example/other", "gh --repo=example/other pr merge 123",
            "echo gh pr merge 123",
        ]:
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command).returncode, 0)

    def test_allows_plain_merge_outside_daemon_files(self):
        self.commit_file("docs/readme.md")
        self.assertEqual(self.invoke("gh pr merge 123").returncode, 0)

    def test_cd_selects_the_merge_checkout(self):
        self.commit_file("src/daemon.ts")
        other = self.repo / "other checkout"
        other.mkdir()
        run(["git", "init", "-b", "main"], other)
        run(["git", "remote", "add", "origin", "https://github.com/example/other.git"], other)
        self.assertEqual(self.invoke('cd "other checkout" && gh pr merge 123 --admin').returncode, 0)
        self.assertEqual(self.invoke('cd "other checkout" && cd .. && gh pr merge 123').returncode, 2)

    def test_explicit_target_uses_its_own_diff_and_head(self):
        run(["git", "remote", "set-url", "origin", "https://github.com/example/other.git"], self.repo)
        sha = "a" * 40
        self.gh.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  "pr diff 123 --name-only --repo example/voicelayer") cat changed ;;\n'
            f'  "pr view 123 --json headRefOid --jq .headRefOid --repo example/voicelayer") echo {sha} ;;\n'
            "  *) exit 1 ;;\nesac\n"
        )
        changed = self.repo / "changed"
        changed.write_text("src/daemon.ts\n")
        pinned = self.invoke(f"gh -R example/voicelayer pr merge --match-head-commit {sha} 123")
        self.assertEqual(pinned.returncode, 2)
        self.assertIn(f"Verified-Runtime: {sha}", json.loads(pinned.stdout)["reason"])
        for option in ["--repo example/voicelayer", "-R example/voicelayer", "--repo=example/voicelayer"]:
            command = f"gh pr merge {option} 123 --admin"
            result = self.invoke(command)
            self.assertEqual(result.returncode, 2)
            self.assertIn(f"Verified-Runtime: {sha}", json.loads(result.stdout)["reason"])
        changed.write_text("docs/readme.md\n")
        self.assertEqual(self.invoke(command).returncode, 0)
        changed.write_text("src/daemon.ts\n")
        verified = self.repo / ".verified"
        verified.mkdir()
        artifact = verified / "verified-runtime-branch.txt"
        artifact.write_text(f"Verified-Runtime: {'b' * 40}\n")
        self.assertEqual(self.invoke(command).returncode, 2)
        artifact.write_text(f"Verified-Runtime: {sha}\n")
        self.assertEqual(self.invoke(command).returncode, 0)

    def test_explicit_target_cannot_substitute_local_history(self):
        run(["git", "remote", "set-url", "origin", "https://github.com/example/other.git"], self.repo)
        for selector in ["123", ""]:
            result = self.invoke(f"gh pr merge {selector} --admin --repo example/voicelayer")
            self.assertEqual(result.returncode, 2)
            self.assertIn("example/voicelayer", json.loads(result.stdout)["reason"])

    def test_explicit_other_target_stays_out_of_scope(self):
        self.commit_file("src/daemon.ts")
        self.assertEqual(self.invoke("gh pr merge 123 --admin -R example/other").returncode, 0)

    def test_other_repos_are_never_gated(self):
        run(["git", "remote", "set-url", "origin", "https://github.com/example/mcplayer.git"], self.repo)
        self.commit_file("launchd/com.example.bus.plist")

        result = self.invoke("gh pr merge 123 --squash --admin")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})


if __name__ == "__main__":
    unittest.main()
