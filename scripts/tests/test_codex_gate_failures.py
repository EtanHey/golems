"""Exercise the registered shell entry with isolated hook trees."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / "scripts/hooks"


class GateFailures(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "docs.local"
        scratch.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.hooks = self.home / "scripts/hooks"
        self.hooks.mkdir(parents=True)
        self.shell = self.hooks / "codex-gate.sh"
        shutil.copyfile(HOOKS / self.shell.name, self.shell)
        self.adapter = self.hooks / "codex-policy-hook.py"
        self.log = self.home / ".claude/logs/codex-gate.jsonl"

    def invoke(self, body, **kwargs):
        self.adapter.write_text(body)
        return self.call(**kwargs)

    def call(self, gate="tmp-block", python=sys.executable):
        event = {"tool_name": "Bash", "tool_input": {"command": "cat /PRIVATE/input"}}
        result = subprocess.run(
            ["/bin/sh", str(self.shell), gate, str(python), self.adapter.name],
            cwd=self.home, env={"HOME": str(self.home), "PATH": os.defpath},
            input=json.dumps(event), capture_output=True, text=True, timeout=30)
        return result

    def blocked(self, cause, **kwargs):
        result = self.call(**kwargs)
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertNotIn("PRIVATE", result.stderr)
        self.assertIn(cause, result.stderr)
        self.assertEqual("reinstall" in result.stderr, cause == "could not start")
        return result.stderr

    def test_timeout_recommends_one_retry(self):
        for body in ("raise SystemExit(124)", "import signal; signal.raise_signal(signal.SIGALRM)"):
            with self.subTest(body=body):
                self.adapter.write_text(body)
                self.assertIn("run the same call once more", self.blocked("out of time"))

    def test_crash_discards_partial_output(self):
        self.adapter.write_text("print('PRIVATE'); raise RuntimeError('PRIVATE')")
        self.assertIn("lead", self.blocked("crashed"))

    def test_blank_success_has_no_answer(self):
        for body in ("pass", "print('  \\t')"):
            with self.subTest(body=body):
                self.adapter.write_text(body)
                self.assertIn("lead", self.blocked("no answer"))

    def test_missing_files_need_repair(self):
        self.blocked("could not start")
        self.adapter.write_text("print('{}')")
        self.blocked("could not start", python=self.home / "PRIVATE")

    def test_other_events_keep_their_contracts(self):
        self.adapter.write_text("pass")
        permission = self.call("permission-request")
        self.assertEqual((permission.returncode, permission.stderr), (0, ""))
        decision = json.loads(permission.stdout)["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "deny")
        self.assertIn("no answer", decision["message"])
        post = self.call("secret-result-guard")
        self.assertEqual((post.returncode, post.stdout, post.stderr), (0, "{}\n", ""))

    def child(self, body):
        for name in (self.adapter.name, "fail-open.py"):
            shutil.copyfile(HOOKS / name, self.hooks / name)
        hook = self.home / "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(body)
        result = self.call()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("PRIVATE", result.stdout)
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        return decision["permissionDecisionReason"]

    def test_real_deadlines_preserve_json_denial(self):
        for body in ("import time; time.sleep(30)",
                     "import os, signal; os.kill(os.getppid(), signal.SIGALRM)"):
            with self.subTest(body=body):
                reason = self.child(body)
                self.assertIn("out of time", reason)
                self.assertIn("run the same call once more", reason)
                self.assertNotIn("reinstall", reason)

    def test_child_exception_and_silence(self):
        for body, cause in (("raise RuntimeError('PRIVATE')", "crashed"), ("pass", "no answer"),
                            ("raise SystemExit(124)", "out of time")):
            with self.subTest(body=body):
                reason = self.child(body)
                self.assertIn(cause, reason)
                self.assertNotIn("reinstall", reason)

    def test_missing_child_needs_repair(self):
        for name in (self.adapter.name, "fail-open.py"):
            shutil.copyfile(HOOKS / name, self.hooks / name)
        result = self.call()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("could not start", reason)
        self.assertIn("reinstall", reason)

    def test_one_safe_line_per_failure(self):
        self.invoke("print('PRIVATE'); raise RuntimeError('PRIVATE')")
        self.invoke("pass", gate="PRIVATE\ninjected")
        self.invoke("pass", gate="permission-request", python=self.home / "PRIVATE")
        self.invoke("raise SystemExit(124)", gate="secret-result-guard")
        lines = self.log.read_text().splitlines()
        self.assertNotIn("PRIVATE", self.log.read_text())
        rows = [json.loads(line) for line in lines]
        self.assertEqual([(row["hook"], row["cause"], row["exit"]) for row in rows], [
            ("tmp-block", "crashed", 1), ("unknown", "no answer", 0),
            ("permission-request", "could not start", 127), ("secret-result-guard", "out of time", 124)])
        for row in rows:
            self.assertEqual(set(row), {"time", "hook", "cause", "exit", "seconds", "load"})
            self.assertGreater(row["time"], 0)
            self.assertGreaterEqual(row["seconds"], 0)
            self.assertGreaterEqual(row["load"], 0)

    def test_caught_child_failures_are_logged_once(self):
        shutil.copyfile(HOOKS / "fail-open.py", self.hooks / "fail-open.py")
        hook = self.home / "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py"
        hook.parent.mkdir(parents=True)
        adapter = (HOOKS / self.adapter.name).read_text()
        self.invoke(adapter)
        for body in ("raise SystemExit(124)", "raise RuntimeError('PRIVATE')", "pass"):
            hook.write_text(body)
            result = self.invoke(adapter)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual([json.loads(line)["cause"] for line in self.log.read_text().splitlines()],
                         ["could not start", "out of time", "crashed", "no answer"])

    def test_regular_decisions_are_not_failures(self):
        for output in ("{}", '{"hookSpecificOutput":{"permissionDecision":"deny","permissionDecisionReason":"PRIVATE"}}'):
            result = self.invoke(f"print({output!r})")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, output + "\n", ""))
        self.assertFalse(self.log.exists())

    def test_rotate_before_crossing_limit(self):
        self.log.parent.mkdir(parents=True)
        previous = self.log.with_suffix(".jsonl.1")
        previous.write_text("old")
        self.log.write_bytes(b"x" * (1024 * 1024 - 1))
        self.invoke("raise SystemExit(3)")
        self.assertEqual(previous.stat().st_size, 1024 * 1024 - 1)
        self.assertEqual(json.loads(self.log.read_text())["exit"], 3)
        self.assertFalse(self.log.with_suffix(".jsonl.2").exists())

    def test_log_failure_preserves_denial(self):
        self.log.parent.mkdir(parents=True)
        target = self.home / "unrelated"
        target.write_text("untouched")
        self.log.symlink_to(target)
        result = self.invoke("raise SystemExit(3)")
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertEqual(target.read_text(), "untouched")
        self.assertNotIn(str(self.home), result.stderr)


if __name__ == "__main__":
    unittest.main()
