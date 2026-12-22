"""guardcount: one value-free record per refusal, written outside the decision's way.

The launcher (scripts/hooks/fail-open.py) delivers a hook's decision exactly as
master does; a detached recorder writes the line afterwards. Every test that reads
records first waits on a latch: a pipe whose write end the launcher passes down
and the recorder holds until it exits (GOLEMS_GUARD_DECISIONS_LATCH_FD), so EOF on
the read end means every writer is gone. Orderings are forced with that latch, an
atexit handler or a never-ending pipe, never with sleeps.
"""
import importlib.util
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
CODEX_GATE = ROOT / "scripts/hooks/codex-gate.sh"
COMMAND_GUARDS = ROOT / "scripts/hooks/command-guards.mjs"
MARKER = "guardcount-marker-text"
SECRET_COMMAND = f"git reset --hard HEAD~1 # {MARKER}"
GG_REASON = "Blocked: this git command can destroy work (reset --hard). Use a safe alternative, or ask the lead."
DENY_HOOK = (
    "import json, sys\n"
    "json.load(sys.stdin)\n"
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',"
    f" 'permissionDecisionReason': {GG_REASON!r}}}}}))\n"
    "sys.exit(2)\n"
)
ALLOW_HOOK = "import json, sys\njson.load(sys.stdin)\nprint('{}')\nsys.exit(0)\n"
ECHO_HOOK = "import sys\nsys.stdout.write(sys.stdin.read())\n"
BDC_DENY = '{"decision":"block","reason":"Use Helium, not Chrome/Brave. Try: open -a Helium"}'
PERMISSION_DENY = json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
    "behavior": "deny", "message": "Blocked: this command needs a person and this session runs unattended."}}})
LATCH_ENV = "GOLEMS_GUARD_DECISIONS_LATCH_FD"
HANG_ENV = "GOLEMS_GUARD_DECISIONS_TEST_HANG"


def load_launcher():
    spec = importlib.util.spec_from_file_location("guardcount_launcher", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Latch:
    """A pipe: the child gets the write end; EOF on the read end means every
    process that held it (launcher, recorder) has exited."""

    def __init__(self):
        self.r, self.w = os.pipe()

    def env(self):
        return {LATCH_ENV: str(self.w)}

    def started(self):
        os.close(self.w)
        self.w = None

    def held(self):
        """True while some process still holds the write end."""
        ready, _, _ = select.select([self.r], [], [], 0)
        return not ready

    def wait(self, deadline=10.0):
        """Seconds until EOF; fails the run if nothing lets go within `deadline`."""
        started = time.monotonic()
        ready, _, _ = select.select([self.r], [], [], deadline)
        if not ready:
            raise AssertionError(f"latch still held after {deadline}s")
        os.read(self.r, 1)
        return time.monotonic() - started

    def close(self):
        for fd in (self.r, self.w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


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

    def flat_hook(self, name, body):
        path = self.scratch / "flat" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        return path

    def payload(self, command=SECRET_COMMAND, event="PreToolUse", tool="Bash"):
        return json.dumps({"hook_event_name": event, "tool_name": tool, "cwd": str(self.cwd),
                           "tool_input": {"command": command}})

    def argv(self, target, closed=True, launcher=LAUNCHER, extra=()):
        return [sys.executable, "-I", "-B", str(launcher), *(["--fail-closed"] if closed else []), *extra, str(target)]

    def run_latched(self, argv, data, env, shell=False, hang=None):
        """Run, then wait for every holder of the latch (the recorder too) to exit.
        Returns (result, seconds the run took, latch still held when it returned)."""
        latch = Latch()
        self.addCleanup(latch.close)
        env = {**env, **latch.env(), **({HANG_ENV: str(hang)} if hang else {})}
        data = data.encode() if isinstance(data, str) else data
        started = time.monotonic()
        result = subprocess.run(argv, input=data, capture_output=True, cwd=self.cwd, env=env, timeout=60,
                                shell=shell, pass_fds=(latch.w,))
        elapsed = time.monotonic() - started
        latch.started()
        held = latch.held()
        latch.wait()
        return result, elapsed, held

    def launch(self, target, data, closed=True, launcher=LAUNCHER, env=None, extra=()):
        result, _, _ = self.run_latched(self.argv(target, closed, launcher, extra), data, env or self.env())
        return result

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
        for leaked in ("SECRET", MARKER, "reset --hard HEAD", "private-project-segment", str(self.scratch)):
            self.assertNotIn(leaked, text)

    def same(self, a, b):
        self.assertEqual((a.returncode, a.stdout, a.stderr), (b.returncode, b.stdout, b.stderr))

    # --- the record itself ----------------------------------------------------------

    def test_deny_writes_exactly_one_value_free_line(self):
        target = self.hook("git-guardian", DENY_HOOK)
        plain = self.launch(target, self.payload(), env=self.env(records=False))
        result = self.launch(target, self.payload())
        self.same(result, plain)
        rows = self.lines()
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertEqual(set(row), {"ts", "host", "guard", "rule", "harness", "tool"})
        self.assertEqual((row["guard"], row["rule"], row["harness"], row["tool"]),
                         ("git-guardian", "gg.reset-hard", "claude", "Bash"))
        self.assertIn(row["host"], ("mbp", "m1", "other"))
        self.assert_value_free()
        files = os.listdir(self.records)
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^\d{4}-\d{2}-\d{2}\.jsonl$")

    def test_allow_writes_nothing(self):
        result = self.launch(self.hook("git-guardian", ALLOW_HOOK), self.payload())
        self.assertEqual((result.returncode, result.stdout.strip()), (0, b"{}"))
        self.assertEqual(self.lines(), [])

    def test_unlisted_tool_guard_and_reason_leave_no_text(self):
        reason_hook = DENY_HOOK.replace(GG_REASON, f"Blocked: {MARKER} is not allowed here.")
        target = self.hook("git-guardian", reason_hook)
        self.launch(target, self.payload(tool=f"Tool-{MARKER}"))
        self.launch(target, self.payload(tool=f"mcp__{MARKER}__send"))
        self.launch(self.flat_hook(f"guard-{MARKER}", DENY_HOOK), self.payload())
        capture_hook = DENY_HOOK.replace("(reset --hard)", f"({MARKER})")
        self.launch(self.hook("git-guardian", capture_hook), self.payload())
        self.assertEqual([(r["guard"], r["rule"], r["tool"]) for r in self.lines()], [
            ("git-guardian", "gg.unmatched", "unknown"),
            ("git-guardian", "gg.unmatched", "mcp"),
            ("unknown", "unknown.unmatched", "Bash"),
            ("git-guardian", "gg.unmatched", "Bash"),
        ])
        self.assert_value_free()

    def test_write_failure_keeps_the_decision(self):
        target = self.hook("git-guardian", DENY_HOOK)
        expected = self.launch(target, self.payload(), env=self.env(records=False))
        blocker = self.scratch / "not-a-dir"
        blocker.write_text("a file where the record dir should be\n")
        for records in (blocker, blocker / "nested"):
            self.same(self.launch(target, self.payload(), env=self.env(records=records)), expected)
        # A day file that is a dangling symlink: O_NOFOLLOW refuses it, decision unchanged.
        self.records.mkdir()
        from datetime import datetime
        (self.records / (datetime.now().astimezone().strftime("%Y-%m-%d") + ".jsonl")).symlink_to(self.scratch / "elsewhere")
        self.same(self.launch(target, self.payload()), expected)
        self.assertFalse((self.scratch / "elsewhere").exists())

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_unwritable_folder_keeps_the_decision(self):
        target = self.hook("git-guardian", DENY_HOOK)
        expected = self.launch(target, self.payload(), env=self.env(records=False))
        self.records.mkdir(mode=0o500)
        self.addCleanup(os.chmod, self.records, 0o700)
        self.same(self.launch(target, self.payload()), expected)
        self.assertEqual(os.listdir(self.records), [])

    # --- delivery: the same bytes and exit code as master ---------------------------

    PARITY = {
        # row: (hook body, {fail_closed: (stdout, stderr, returncode)}) as master's launcher gives them
        "flush-then-os-exit": (
            f"import os, sys\nprint({BDC_DENY!r})\nsys.stdout.flush()\nos._exit(0)\n",
            {False: (BDC_DENY + "\n", "", 0), True: ("", "", 0)}),
        "flush-then-killed": (
            f"import os, signal, sys\nprint({BDC_DENY!r})\nsys.stdout.flush()\nos.kill(os.getpid(), signal.SIGKILL)\n",
            {False: (BDC_DENY + "\n", "", -9), True: ("", "", -9)}),
        "raise-after-refusing": (
            f"print({BDC_DENY!r})\nraise RuntimeError('boom')\n",
            {False: (BDC_DENY + "\n", "golems-fail-open: block-dangerous-commands.py failed: RuntimeError: boom (allowing)\n", 0),
             True: (None, "", 2)}),
        "direct-fd-1-write": (
            f"import os\nprint('progress', flush=True)\nos.write(1, ({BDC_DENY!r} + '\\n').encode())\n",
            {False: ("progress\n" + BDC_DENY + "\n", "", 0), True: (BDC_DENY + "\nprogress\n", "", 0)}),
    }

    def test_delivery_matches_master(self):
        # The launcher's own static denial, as master prints it for a missing hook.
        block = self.launch(self.scratch / "missing.py", self.payload(), env=self.env(records=False)).stdout.decode()
        for row, (body, modes) in self.PARITY.items():
            target = self.flat_hook("block-dangerous-commands", body)
            for closed, (out, err, code) in modes.items():
                out = block if out is None else out
                with self.subTest(row=row, fail_closed=closed):
                    for env in (self.env(records=False), self.env()):
                        result = self.launch(target, self.payload(), closed=closed, env=env)
                        self.assertEqual((result.stdout.decode(), result.stderr.decode(), result.returncode),
                                         (out, err, code))
        # Counted: the refusal that was raised after; the rest are the documented gap
        # (a hook that ends the process itself, or writes fd 1 directly).
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()],
                         [("block-dangerous-commands", "bdc.browser"), ("block-dangerous-commands", "bdc.hook-failed")])

    def test_flushed_refusal_reaches_the_harness_before_a_hang(self):
        body = f"import signal, sys\nprint({BDC_DENY!r})\nsys.stdout.flush()\nsignal.pause()\n"
        target = self.flat_hook("block-dangerous-commands", body)
        proc = subprocess.Popen(self.argv(target, closed=False), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, cwd=self.cwd, env=self.env())
        self.addCleanup(proc.kill)
        proc.stdin.write(self.payload().encode())
        proc.stdin.close()
        ready, _, _ = select.select([proc.stdout], [], [], 10)
        line = proc.stdout.readline() if ready else b""
        proc.kill()
        proc.wait()
        proc.stdout.close()
        self.assertEqual(line, (BDC_DENY + "\n").encode())

    def test_hook_reads_identical_stdin(self):
        data = (self.payload("printf 'a\\r\\nb'\r\nnext") + "\r\n\u00e9").encode()
        target = self.hook("echo", ECHO_HOOK)
        for closed in (True, False):
            self.assertEqual(self.launch(target, data, closed=closed).stdout, data)

    def test_capped_read_from_an_endless_input_decides_as_on_master(self):
        body = ("import json, re, sys\n"
                "head = sys.stdin.buffer.read(65536)\n"
                "if not re.match(rb'\\{\"hook_event_name\": \"PreToolUse\", \"tool_name\": \"Bash\"', head):\n"
                "    sys.exit(0)\n"
                f"print({BDC_DENY!r})\n"
                "sys.exit(2)\n")
        target = self.flat_hook("block-dangerous-commands", body)
        head = self.payload("x" * 200000)[:100].encode()
        for closed in (False, True):
            with self.subTest(fail_closed=closed):
                latch = Latch()
                self.addCleanup(latch.close)
                proc = subprocess.Popen(self.argv(target, closed=closed), bufsize=0,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, cwd=self.cwd, env={**self.env(), **latch.env()},
                                        pass_fds=(latch.w,))
                self.addCleanup(proc.kill)
                latch.started()

                def feed():  # an input that never ends: write until the reader is gone
                    try:
                        proc.stdin.write(head)
                        while True:
                            proc.stdin.write(b" " * 4096)
                    except (BrokenPipeError, OSError, ValueError):
                        pass

                writer = threading.Thread(target=feed, daemon=True)
                writer.start()
                try:
                    code = proc.wait(timeout=10)  # a launcher that reads ahead to EOF never gets here
                    out, err = proc.stdout.read(), proc.stderr.read()
                finally:
                    proc.kill()
                    proc.stdout.close()
                    proc.stderr.close()
                self.assertEqual((out, err, code), ((BDC_DENY + "\n").encode(), b"", 2))
                latch.wait()
        self.assertEqual([(r["guard"], r["rule"], r["tool"]) for r in self.lines()],
                         [("block-dangerous-commands", "bdc.browser", "Bash")] * 2)

    # --- time: the launcher never waits for a record --------------------------------

    def wrappers(self, run):
        if shutil.which("node") is None:
            self.skipTest("node renders the registered wrappers")
        script = ("const m = await import(process.argv[1]);"
                  "process.stdout.write(JSON.stringify([m.failClosedCommand(process.argv[2]),"
                  " m.permissionGuardCommand(process.argv[2])]));")
        out = subprocess.run(["node", "--input-type=module", "-e", script, COMMAND_GUARDS.as_uri(), run],
                             capture_output=True, text=True, check=True, timeout=30,
                             env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}).stdout
        return json.loads(out)

    def assert_no_wait(self, name, argv, data, shell=False, rule=None):
        base, base_time, _ = self.run_latched(argv, data, self.env(records=False), shell=shell)
        hung, hung_time, held = self.run_latched(argv, data, self.env(), shell=shell, hang=10)
        with self.subTest(path=name):
            self.same(hung, base)
            self.assertTrue(held, "the record was written before the run returned")
            self.assertLess(hung_time, base_time + 0.5)
            self.assertEqual(self.lines(), [])  # the hung recorder died at its 1 s limit
        if rule:
            self.run_latched(argv, data, self.env(), shell=shell)
            with self.subTest(path=name, part="records once unhung"):
                self.assertEqual([r["rule"] for r in self.lines()], [rule])
            shutil.rmtree(self.records)

    def test_hung_recorder_adds_no_delay(self):
        guard = self.hook("git-guardian", DENY_HOOK)
        permission = self.flat_hook("claude-worker-permission",
                                    f"import sys\nsys.stdin.read()\nprint({PERMISSION_DENY!r})\n")
        fc_run = " ".join(shlex.quote(a) for a in self.argv(guard, closed=True))
        perm_run = " ".join(shlex.quote(a) for a in self.argv(permission, closed=False))
        fc_wrapper, _ = self.wrappers(fc_run)
        _, perm_wrapper = self.wrappers(perm_run)
        perm_payload = self.payload(event="PermissionRequest")
        self.assert_no_wait("plain launcher", self.argv(guard, closed=False), self.payload(), rule="gg.reset-hard")
        self.assert_no_wait("fail-closed launcher", self.argv(guard), self.payload(), rule="gg.reset-hard")
        self.assert_no_wait("failClosedCommand", fc_wrapper, self.payload(), shell=True, rule="gg.reset-hard")
        self.assert_no_wait("permissionGuardCommand", perm_wrapper, perm_payload, shell=True, rule="wp.unattended")
        gate = ["/bin/sh", str(CODEX_GATE), "git-guardian", sys.executable, ADAPTER.name]
        self.assert_no_wait("codex-gate.sh", gate, self.payload("git reset --hard HEAD~1"), rule="gg.reset-hard")
        permission_gate = ["/bin/sh", str(CODEX_GATE), "permission-request", sys.executable, ADAPTER.name]
        self.assert_no_wait("codex-gate.sh permission-request", permission_gate, perm_payload, rule="cpr.unattended")

    # --- one owner per refusal --------------------------------------------------------

    def test_watchdog_kill_after_the_hook_refused_writes_one_line(self):
        # The hook refuses, then blocks in an atexit handler, i.e. after the launcher's
        # record point and before the process exits: the watchdog kills it there.
        body = ("import atexit, json, signal, sys\n"
                "json.load(sys.stdin)\n"
                "atexit.register(signal.pause)\n"
                f"print({BDC_DENY!r})\n"
                "sys.exit(2)\n")
        target = self.hook("heredoc-guard", body)
        result = self.launch(target, self.payload(), extra=("--budget", "1"))
        self.assertEqual(result.returncode, 2)
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()], [("heredoc-guard", "hd.timeout")])

    def test_launcher_own_denials_are_recorded(self):
        missing = self.scratch / "skills/golem-powers/tmp-block/hooks/gone.py"
        missing.parent.mkdir(parents=True)
        self.assertEqual(self.launch(missing, self.payload()).returncode, 2)
        slow = self.hook("heredoc-guard", "import signal\nsignal.pause()\n")
        self.assertEqual(self.launch(slow, self.payload(), extra=("--budget", "0.5")).returncode, 2)
        refused = self.hook("heredoc-guard", DENY_HOOK.replace(GG_REASON, "Blocked: a here-document can hide a command."))
        self.assertEqual(self.launch(refused, self.payload(), extra=("--budget", "5")).returncode, 2)
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()],
                         [("tmp-block", "tb.hook-failed"), ("heredoc-guard", "hd.timeout"),
                          ("heredoc-guard", "hd.heredoc-substitution")])

    # --- scope ----------------------------------------------------------------------

    def test_non_fail_closed_block_records_and_delivers(self):
        hook = f"import json, sys\njson.load(sys.stdin)\nprint({BDC_DENY!r})\nsys.exit(2)\n"
        result = self.launch(self.flat_hook("block-dangerous-commands", hook), self.payload(), closed=False)
        self.assertEqual((result.returncode, result.stdout), (2, (BDC_DENY + "\n").encode()))
        self.assertEqual([(r["guard"], r["rule"]) for r in self.lines()], [("block-dangerous-commands", "bdc.browser")])

    def test_post_tool_use_block_is_not_a_refusal(self):
        result = self.launch(self.hook("secret-read-guard", DENY_HOOK), self.payload(event="PostToolUse"), closed=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.lines(), [])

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

    # --- Codex ------------------------------------------------------------------------

    def codex(self, gate, data):
        result, _, _ = self.run_latched([sys.executable, str(ADAPTER), gate], data, self.env())
        return result

    def test_codex_adapter_records_once(self):
        data = self.payload("git reset --hard HEAD~1 # SECRET")
        result = self.codex("git-guardian", data)
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual([(r["guard"], r["rule"], r["harness"]) for r in self.lines()],
                         [("git-guardian", "gg.reset-hard", "codex")])
        self.assert_value_free()
        allowed = self.codex("git-guardian", data.replace("git reset --hard HEAD~1", "git status"))
        self.assertNotIn(b"deny", allowed.stdout)
        self.assertEqual(len(self.lines()), 1)

    def test_codex_permission_request_records_once(self):
        result = self.codex("permission-request", self.payload(event="PermissionRequest"))
        decision = json.loads(result.stdout)["hookSpecificOutput"]["decision"]
        self.assertEqual((result.returncode, decision["behavior"]), (0, "deny"))
        self.assertEqual([(r["guard"], r["rule"], r["harness"], r["tool"]) for r in self.lines()],
                         [("codex-permission-request", "cpr.unattended", "codex", "unknown")])

    # --- vocabulary -------------------------------------------------------------------

    def test_rule_ids_and_classes(self):
        launcher = load_launcher()
        cases = [
            ("git-guardian", "Blocked: this git command can destroy work (deleting a local branch). Use a safe alternative, or ask the lead.", "gg.deleting-local-branch"),
            ("git-guardian", "Blocked: this git command can destroy work (rm -rf of a private dir). Use a safe alternative.", "gg.unmatched"),
            ("git-guardian", "Blocked: the golems safety check couldn't parse this command, so it can't confirm it's safe.", "gg.unparseable"),
            ("human-confirm-gate", "Blocked: an ordinary push's PATH or other Git environment value must be literal. Example", "hc.push-env-literal"),
            ("human-confirm-gate", "Blocked: force-pushing can't be undone, so a person has to approve it.", "hc.force-pushing"),
            ("human-confirm-gate", "Blocked: renaming a private repo can't be undone, so a person has to approve it.", "hc.unmatched"),
            ("human-confirm-gate", "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command.", "hc.unchecked"),
            ("block-dangerous-commands", "Name the branch: git push origin <your-feature-branch>. This checkout", "bdc.push-unnamed-branch"),
            ("tmp-block", "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks.", "tb.hook-failed"),
            ("collab-guard", "Blocked: fixtures/private/path shrank", "cg.unmatched"),
            ("not-a-guard", "Blocked: anything", "unknown.unmatched"),
        ]
        for guard, reason, rule in cases:
            self.assertEqual(launcher.rule_id(guard, reason), rule)
        self.assertEqual([launcher.tool_class(t) for t in ("Bash", "mcp__x__y", "Bash ", "Secret", None)],
                         ["Bash", "mcp", "unknown", "unknown", "unknown"])
        self.assertEqual(launcher.guard_name(str(ROOT / "hooks/daemon-gate-precheck.py")), "daemon-gate-precheck")
        self.assertEqual(launcher.guard_name(str(ROOT / "scripts/hooks/claude-worker-permission.py")), "claude-worker-permission")
        self.assertEqual(launcher.guard_name(str(self.scratch / "private-name.py")), "unknown")
        self.assertEqual(launcher.payload_facts(b'{"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"x": "'),
                         ("PreToolUse", "Edit"))


if __name__ == "__main__":
    unittest.main()
