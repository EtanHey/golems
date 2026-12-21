"""guardcount: the launcher and the Codex adapter write one value-free record per denial.

Fail-first: before guardcount, scripts/hooks/fail-open.py wrote no record, so
every "exactly one line" assertion below failed on master.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
SECRET_COMMAND = "git reset --hard HEAD~1 # guardcount-marker-text"
DENY_HOOK = (
    "import json, sys\n"
    "json.load(sys.stdin)\n"
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',"
    " 'permissionDecisionReason': 'Blocked: this git command can destroy work (reset --hard). Use a safe alternative, or ask the lead.'}}))\n"
    "sys.exit(2)\n"
)
ALLOW_HOOK = "import json, sys\njson.load(sys.stdin)\nprint('{}')\nsys.exit(0)\n"
ECHO_HOOK = "import sys\nsys.stdout.write(sys.stdin.read())\n"


def load_launcher():
    spec = importlib.util.spec_from_file_location("guardcount_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuardDecisions(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix="guardcount-"))
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.records = self.scratch / "records"
        self.home = self.scratch / "home"
        self.home.mkdir()
        self.cwd = self.scratch / "private-project-segment"
        self.cwd.mkdir()

    def env(self, records=True, **extra):
        """An explicit short list, never a copy of the parent environment: PATH (the real
        hooks run git), locale, and this test's own HOME, ledger and record folder."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
               "HOME": str(self.home), "TMP_BLOCK_LEDGER": str(self.scratch / "tmp-ledger.jsonl")}
        if records:
            env["GOLEMS_GUARD_DECISIONS_DIR"] = str(records if records is not True else self.records)
        env.update(extra)
        return env

    def hook(self, name, body):
        path = self.scratch / "skills/golem-powers" / name / "hooks" / f"{name}-pretooluse.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        return path

    def payload(self, command=SECRET_COMMAND, event="PreToolUse"):
        return json.dumps({"hook_event_name": event, "tool_name": "Bash", "cwd": str(self.cwd),
                           "tool_input": {"command": command}})

    def launch(self, target, data, closed=True, launcher=LAUNCHER, env=None, extra=()):
        argv = [sys.executable, "-I", "-B", str(launcher), *(["--fail-closed"] if closed else []), *extra, str(target)]
        return subprocess.run(argv, input=data, capture_output=True, text=True, cwd=self.cwd,
                              env=env or self.env(), timeout=30)

    def lines(self, directory=None):
        directory = directory or self.records
        if not directory.exists():
            return []
        out = []
        for name in sorted(os.listdir(directory)):
            out += [json.loads(line) for line in (directory / name).read_text().splitlines() if line]
        return out

    def raw_text(self, directory=None):
        directory = directory or self.records
        return "".join((directory / n).read_text() for n in os.listdir(directory)) if directory.exists() else ""

    def assert_value_free(self):
        text = self.raw_text()
        for leaked in ("SECRET", "guardcount-marker-text", "reset --hard HEAD", "private-project-segment", str(self.scratch)):
            self.assertNotIn(leaked, text)

    # --- the three contract cases -------------------------------------------------

    def test_deny_writes_exactly_one_value_free_line(self):
        target = self.hook("git-guardian", DENY_HOOK)
        plain = self.launch(target, self.payload(), env=self.env(records=False))
        result = self.launch(target, self.payload())
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (plain.returncode, plain.stdout, plain.stderr))
        rows = self.lines()
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertEqual(set(row), {"ts", "host", "guard", "rule", "harness", "tool", "input_sha256"})
        self.assertEqual((row["guard"], row["rule"], row["harness"], row["tool"]),
                         ("git-guardian", "gg.reset-hard", "claude", "Bash"))
        self.assertIn(row["host"], ("mbp", "m1", "other"))
        import hashlib
        self.assertEqual(row["input_sha256"], hashlib.sha256(SECRET_COMMAND.encode()).hexdigest())
        self.assert_value_free()
        files = os.listdir(self.records)
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^\d{4}-\d{2}-\d{2}\.jsonl$")

    def test_allow_writes_nothing(self):
        result = self.launch(self.hook("git-guardian", ALLOW_HOOK), self.payload())
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "{}"))
        self.assertEqual(self.lines(), [])

    def test_write_failure_keeps_the_decision(self):
        target = self.hook("git-guardian", DENY_HOOK)
        expected = self.launch(target, self.payload(), env=self.env(records=False))
        blocker = self.scratch / "not-a-dir"
        blocker.write_text("a file where the record dir should be\n")
        for records in (blocker, blocker / "nested"):
            result = self.launch(target, self.payload(), env=self.env(records=records))
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (expected.returncode, expected.stdout, expected.stderr))
        # A record dir whose day file is a dangling symlink: O_NOFOLLOW refuses it, decision unchanged.
        self.records.mkdir()
        from datetime import datetime
        (self.records / (datetime.now().astimezone().strftime("%Y-%m-%d") + ".jsonl")).symlink_to(self.scratch / "elsewhere")
        result = self.launch(target, self.payload())
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (expected.returncode, expected.stdout, expected.stderr))
        self.assertFalse((self.scratch / "elsewhere").exists())

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_unwritable_folder_keeps_the_decision(self):
        target = self.hook("git-guardian", DENY_HOOK)
        expected = self.launch(target, self.payload(), env=self.env(records=False))
        self.records.mkdir(mode=0o500)
        self.addCleanup(os.chmod, self.records, 0o700)
        result = self.launch(target, self.payload())
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (expected.returncode, expected.stdout, expected.stderr))
        self.assertEqual(os.listdir(self.records), [])

    def in_process(self, write):
        """record_denial in this process with os.write replaced; returns (seconds, raised)."""
        import signal
        import time
        from unittest import mock
        launcher = load_launcher()
        handler = signal.getsignal(signal.SIGALRM)
        started = time.monotonic()
        raised = None
        with mock.patch.dict(os.environ, {"GOLEMS_GUARD_DECISIONS_DIR": str(self.records)}), \
             mock.patch("os.write", side_effect=write):
            try:
                launcher.record_denial("git-guardian", "Blocked: x", self.payload().encode())
            except BaseException as exc:  # noqa: BLE001
                raised = exc
        self.assertIs(signal.getsignal(signal.SIGALRM), handler)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)
        return time.monotonic() - started, raised

    def test_disk_full_is_swallowed(self):
        import errno
        _, raised = self.in_process(OSError(errno.ENOSPC, "No space left on device"))
        self.assertIsNone(raised)
        self.assertEqual(self.lines(), [])

    def test_slow_write_is_cut_off_within_the_record_budget(self):
        import time
        elapsed, raised = self.in_process(lambda *_: time.sleep(10))
        self.assertIsNone(raised)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(self.lines(), [])

    # --- shape and scope ----------------------------------------------------------

    def test_hook_reads_identical_stdin(self):
        data = (self.payload("printf 'a\\r\\nb'\r\nnext") + "\r\n\u00e9").encode()
        target = self.hook("echo", ECHO_HOOK)
        for closed in (True, False):
            argv = [sys.executable, "-I", "-B", str(LAUNCHER), *(["--fail-closed"] if closed else []), str(target)]
            result = subprocess.run(argv, input=data, capture_output=True, cwd=self.cwd, env=self.env(), timeout=30)
            self.assertEqual(result.stdout, data)

    def test_non_fail_closed_block_records_and_replays(self):
        hook = ("import json, sys\njson.load(sys.stdin)\n"
                "json.dump({'decision': 'block', 'reason': 'Use Helium, not Chrome/Brave. Try: open -a Helium'}, sys.stdout)\n"
                "sys.exit(2)\n")
        target = self.scratch / "block-dangerous-commands.py"
        target.write_text(hook)
        result = self.launch(target, self.payload(), closed=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Use Helium", result.stdout)
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()], [("block-dangerous-commands", "bdc.browser")])

    def test_post_tool_use_block_is_not_a_refusal(self):
        result = self.launch(self.hook("secret-read-guard", DENY_HOOK), self.payload(event="PostToolUse"), closed=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.lines(), [])

    def test_launcher_own_denials_are_recorded(self):
        missing = self.scratch / "skills/golem-powers/tmp-block/hooks/gone.py"
        missing.parent.mkdir(parents=True)
        result = self.launch(missing, self.payload())
        self.assertEqual(result.returncode, 2)
        slow = self.hook("heredoc-guard", "import time\ntime.sleep(20)\n")
        result = self.launch(slow, self.payload(), extra=("--budget", "0.5"))
        self.assertEqual(result.returncode, 2)
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()],
                         [("tmp-block", "tb.hook-failed"), ("heredoc-guard", "hd.timeout")])

    def test_repo_copy_never_records_without_the_env_dir(self):
        target = self.hook("git-guardian", DENY_HOOK)
        state = self.home / ".local/state/golems/guard-decisions"
        self.launch(target, self.payload(), env=self.env(records=False))
        self.assertEqual(self.lines(state), [])
        installed = self.home / ".claude/hooks/golems-fail-open.py"
        installed.parent.mkdir(parents=True)
        shutil.copyfile(LAUNCHER, installed)
        self.launch(target, self.payload(), launcher=installed, env=self.env(records=False))
        self.assertEqual([r["rule"] for r in self.lines(state)], ["gg.reset-hard"])

    def test_real_guards_name_their_rules(self):
        guardian = ROOT / "skills/golem-powers/git-guardian/hooks/pre_tool_use.py"
        result = self.launch(guardian, self.payload("git reset --hard HEAD~1"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        dangerous = ROOT / ".claude/hooks/block-dangerous-commands.py"
        result = self.launch(dangerous, self.payload("open -a 'Google Chrome'"), closed=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()],
                         [("git-guardian", "gg.reset-hard"), ("block-dangerous-commands", "bdc.browser")])

    def test_codex_adapter_records_once(self):
        env = self.env()
        data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(self.cwd),
                           "tool_input": {"command": "git reset --hard HEAD~1 # SECRET"}})
        result = subprocess.run([sys.executable, str(ADAPTER), "git-guardian"], input=data, capture_output=True,
                                text=True, cwd=self.cwd, env=env, timeout=30)
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        rows = self.lines()
        self.assertEqual([(r["guard"], r["rule"], r["harness"]) for r in rows],
                         [("git-guardian", "gg.reset-hard", "codex")])
        self.assert_value_free()
        allowed = subprocess.run([sys.executable, str(ADAPTER), "git-guardian"],
                                 input=data.replace("git reset --hard HEAD~1", "git status"),
                                 capture_output=True, text=True, cwd=self.cwd, env=env, timeout=30)
        self.assertNotIn("deny", allowed.stdout)
        self.assertEqual(len(self.lines()), 1)

    def test_rule_ids(self):
        launcher = load_launcher()
        cases = [
            ("git-guardian", "Blocked: this git command can destroy work (deleting a local branch). Use a safe alternative, or ask the lead.", "gg.deleting-local-branch"),
            ("git-guardian", "Blocked: the golems safety check couldn't parse this command, so it can't confirm it's safe.", "gg.unparseable"),
            ("human-confirm-gate", "Blocked: an ordinary push's PATH or other Git environment value must be literal. Example", "hc.push-env-literal"),
            ("human-confirm-gate", "Blocked: force-pushing can't be undone, so the owner has to approve it.", "hc.force-pushing"),
            ("human-confirm-gate", "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command.", "hc.unchecked"),
            ("block-dangerous-commands", "Name the branch: git push origin <your-feature-branch>. This checkout", "bdc.push-unnamed-branch"),
            ("tmp-block", "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.", "tb.hook-failed"),
        ]
        for guard, reason, rule in cases:
            self.assertEqual(launcher.rule_id(guard, reason), rule)
        fallback = launcher.rule_id("collab-guard", "Blocked: fixtures/private/path shrank")
        self.assertRegex(fallback, r"^cg\.r-[0-9a-f]{8}$")
        self.assertEqual(fallback, launcher.rule_id("collab-guard", "Blocked: fixtures/private/path shrank"))
        self.assertEqual(launcher.guard_name(str(ROOT / "hooks/daemon-gate-precheck.py")), "daemon-gate-precheck")
        self.assertEqual(launcher.guard_name(str(ROOT / "scripts/hooks/claude-worker-permission.py")), "claude-worker-permission")


if __name__ == "__main__":
    unittest.main()
