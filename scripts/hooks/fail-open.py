#!/usr/bin/env python3
"""Launcher for golems Python hooks; policy gates opt into fail-closed.

Usage (as registered by scripts/hooks/install-hooks.mjs):
    <pinned python3> -I -B ~/.claude/hooks/golems-fail-open.py <hook.py> [args...]
    <pinned python3> -I -B ~/.claude/hooks/golems-fail-open.py --fail-closed [--client] [--budget <s>] <hook.py> [args...]

Imports: hooks live in a same-UID tree, so nothing planted beside a hook may
stand in for the stdlib. The launcher preloads runpy's lazy imports, then adds
the hook's dir LAST on sys.path (never first). -I drops PYTHONPATH and user
site; -B keeps hooks from writing bytecode into the tree. The Codex adapter
(codex-policy-hook.py) runs each policy child through this launcher the same
way; there, the launcher's exit 0 + stderr line is a denial, never an allow.

Claude Code treats exit 2 as a block, and `python3 missing.py` exits 2, so a
hook whose file vanished (hooks-live moved, a link dangles) would block every
matching tool call. This launcher turns every infrastructure or harness failure
that is not the hook's own decision into exit 0 plus ONE stderr line:
  - target missing            -> exit 0
  - import / syntax / runtime -> exit 0
  - the hook's own sys.exit() -> passed through unchanged (a deliberate block
    stays a block)

With --fail-closed, missing/unreadable/broken hooks, unexpected exit statuses
and a crash of this launcher itself deny with a static recovery hint. --client
selects the release repair command instead of the owner checkout command. Output
from a failed hook is discarded so partial JSON, target paths and exception
values cannot leak into that denial. Successful allow (0) and deliberate block
(2) retain their output and status. --budget <s> adds a watchdog: the hook
runs in a forked child in its own process group, and if it has not finished
within <s> seconds the whole group is SIGKILLed and the static denial is
emitted. A harness hook timeout does not block (Claude Code), so the installer
registers budget = manifest timeout - 1 s. The policy gates opt in via the
host manifest (#488): tmp-block, heredoc-guard, secret-read-guard, git-guardian pre_tool_use, human-confirm. A failure before this file
runs (interpreter missing, launcher unparseable) is the installer's /bin/sh
guard's to deny (install-hooks.mjs failClosedCommand).

Deny records (guardcount): a PreToolUse/PermissionRequest refusal this launcher
passes on (or makes itself) becomes ONE JSON line in
~/.local/state/golems/guard-decisions/<local YYYY-MM-DD>.jsonl: time, host
(mbp|m1|other), guard, rule, harness and tool, each from a fixed vocabulary
(unknown values become `unknown` / `<prefix>.unmatched`). Never the command, a
path or any value. Recording stays out of the decision's way:
  - stdout/stderr and stdin stay the hook's own streams (same objects, buffering,
    flush timing and read limits); thin proxies keep a capped copy of what the
    hook itself wrote and read. Fail-closed mode holds output as before;
  - once the hook is done, a detached child (fds 0-2 on /dev/null, every other
    fd closed, own session, SIGALRM after 1 s) writes the line while the
    launcher exits at once. The launcher's output still flushes at interpreter
    exit, exactly where master flushes it (after the hook's atexit handlers);
    the child leaves with os._exit and never flushes its copy of the buffer;
  - with --budget, only the watchdog parent records, after the final outcome.
Known gap: a refusal a hook writes straight to fd 1 or through a child process,
or a hook that ends the process itself (os._exit, a signal, a hang), is
delivered as on master but not counted. Only the installed copy
(~/.claude/hooks/golems-fail-open.py) records, or any copy when
GOLEMS_GUARD_DECISIONS_DIR names the directory (tests); the Codex adapter sets
GOLEMS_GUARD_DECISIONS_OFF for its launcher children and records itself.
scripts/guards/refusal-count.mjs counts the files.

AIDEV-NOTE: this file is installed as a COPY on purpose (every other hook is a
symlink into hooks-live). It must still run when hooks-live is missing, and it
holds no command-classification policy. --status compares it byte-for-byte
with this source; a missing or broken launcher itself cannot enforce a gate.
"""

import json
import os
import pkgutil  # noqa: F401  runpy imports these lazily; load them before a hook dir joins sys.path
import re
import runpy
import signal
import stat
import sys
import time
import warnings
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO

FAIL_CLOSED_PROTOCOL = 2  # 2: --budget watchdog
REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
CLIENT_REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
TIMEOUT_NOTE = "policy check timed out"
# Read before main() rewrites sys.argv, so a launcher crash still knows its mode.
FAIL_CLOSED = sys.argv[1:2] == ["--fail-closed"]
CLIENT_INSTALL = sys.argv[1:3] == ["--fail-closed", "--client"]


DECISIONS_DIR_ENV = "GOLEMS_GUARD_DECISIONS_DIR"
DECISIONS_OFF_ENV = "GOLEMS_GUARD_DECISIONS_OFF"
# Tests only: an fd the recorder keeps open until it exits (a latch), and a
# simulated hang, honoured only together with that latch.
LATCH_FD_ENV = "GOLEMS_GUARD_DECISIONS_LATCH_FD"
TEST_HANG_ENV = "GOLEMS_GUARD_DECISIONS_TEST_HANG"
RECORDER_LIFE_SECONDS = 1.0
COPY_CAP = 64 * 1024
RECORDED_EVENTS = ("PreToolUse", "PermissionRequest", "unknown")
EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit",
          "Stop", "SubagentStop", "SessionStart", "SessionEnd", "Notification", "PreCompact")
TOOLS = ("Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Grep", "Glob", "Monitor", "Task",
         "Agent", "Workflow", "WebFetch", "WebSearch", "apply_patch")
HOSTS = {"MacBook-Pro": "mbp", "Locals-MacBook-Pro": "m1"}
GUARD_PREFIX = {
    "git-guardian": "gg", "human-confirm-gate": "hc", "secret-read-guard": "srg", "tmp-block": "tb",
    "heredoc-guard": "hd", "block-dangerous-commands": "bdc", "collab-guard": "cg", "m1-window-gate": "m1",
    "daemon-gate-precheck": "dg", "antigravity-brief-gate": "ab", "thread-group-gate": "tg",
    "claude-worker-permission": "wp", "codex-permission-request": "cpr",
}
# A captured operation becomes part of a rule only when it is one of these words.
RULE_OPS = {
    "gg": {"deleting-local-branch", "force-push", "reset-hard", "deleting-remote-branch", "clean",
           "deleting-branch", "discarding-changes", "deleting-files", "deleting-database-data",
           "stopping-service", "changing-secret-files", "stopping-processes", "destructive-operation"},
    "hc": {"force-pushing", "rewriting-git-history", "changing-repo-settings", "deleting-local-branch",
           "changing-github-secrets-or-keys", "disabling-workflow", "changing-github-variables"},
}
# Ordered (prefix, pattern, rule): the first match on the refusal reason names
# the rule; anything else is "<prefix>.unmatched". Extend this table, never log text.
RULES = (
    ("*", r"safety check couldn't run", "hook-failed"),
    ("*", TIMEOUT_NOTE, "timeout"),
    ("*", r"shell-wrapped apply_patch", "patch-transport"),
    ("*", r"git config is judged on its real result", "config-patch"),
    ("*", r"working directory doesn't exist", "missing-cwd"),
    ("gg", r"forced worktree removal", "worktree-remove-force"),
    ("gg", r"git symbolic-ref can repoint", "symbolic-ref"),
    ("gg", r"protected root move", "protected-root-move"),
    ("gg", r"couldn't parse this command", "unparseable"),
    ("gg", r"wildcard or other expanded path", "unchecked-write-target"),
    ("gg", r"can destroy work \((?P<op>[a-z -]+)\)", None),
    ("hc", r"couldn't be checked safely", "unchecked"),
    ("hc", r"push's PATH or other Git environment value must be literal", "push-env-literal"),
    ("hc", r"pushes take no PATH or Git environment prefix", "push-env-prefix"),
    ("hc", r"approval trust anchor", "trust-anchor"),
    ("hc", r"under ~/\.config/golems", "config-golems-write"),
    ("hc", r"approval settings", "approval-settings"),
    ("hc", r"destructive push settings", "push-settings"),
    ("hc", r"gh stack", "gh-stack"),
    ("hc", r"shared branch of", "shared-branch"),
    ("hc", r"couldn't confirm", "github-unconfirmed"),
    ("hc", r"protected branch|force-pushing it needs ", "protected-branch"),
    ("hc", r"bundle|branch deletion receipt", "archive-delete"),
    ("hc", r"Blocked: deleting a remote branch can't be undone", "remote-branch-delete"),
    ("hc", r"Blocked: (?P<op>[A-Za-z -]+) can't be undone", None),
    ("srg", r"could not check this call|fails closed", "unchecked"),
    ("srg", r"cannot be checked safely", "unchecked"),
    ("srg", r"print (lines of )?(a )?files? (that hold|matching|holds?)|search a listed secret file", "secret-read"),
    ("tb", r"files in /tmp get wiped", "tmp-write"),
    ("tb", r"worktrees belong in", "worktree-location"),
    ("hd", r"here-document|heredoc", "heredoc-substitution"),
    ("bdc", r"Name the branch: git push", "push-unnamed-branch"),
    ("bdc", r"git push blocked on main/master", "push-main"),
    ("bdc", r"git commit blocked on main/master", "commit-main"),
    ("bdc", r"not Chrome/Brave", "browser"),
    ("bdc", r"DDL must use", "supabase-ddl"),
    ("bdc", r"Kilo blocked", "kilo"),
    ("m1", r"install is running|middle of an install", "install-window"),
    ("m1", r"couldn't read its settings", "config"),
    ("wp", r"runs unattended", "unattended"),
    ("cpr", r"runs unattended", "unattended"),
)


def _slug(text):
    words = [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w and w not in ("a", "an", "the")]
    return "-".join(words)


def guard_name(target):
    """The guard a hook file belongs to (its skill under golem-powers/, else the
    file's own name), or "unknown" when that name is not a known guard."""
    real = os.path.realpath(target)
    hooks = os.path.dirname(real)
    skill = os.path.dirname(hooks)
    if os.path.basename(hooks) == "hooks" and os.path.basename(os.path.dirname(skill)) == "golem-powers":
        name = os.path.basename(skill)
    else:
        name = os.path.splitext(os.path.basename(real))[0]
    return name if name in GUARD_PREFIX else "unknown"


def rule_id(guard, reason):
    prefix = GUARD_PREFIX.get(guard, "unknown")
    text = reason if isinstance(reason, str) else ""
    for owner, pattern, rule in RULES:
        if owner not in ("*", prefix):
            continue
        match = re.search(pattern, text)
        if match:
            if rule is None:
                op = _slug(match.group("op"))
                rule = op if op in RULE_OPS.get(prefix, ()) else "unmatched"
            return f"{prefix}.{rule}"
    return f"{prefix}.unmatched"


def tool_class(name):
    if not isinstance(name, str):
        return "unknown"
    if name.startswith("mcp__"):
        return "mcp"
    return name if name in TOOLS else "unknown"


def denial_reason(stdout_text, code, stderr_text=""):
    """The refusal reason in a hook's result, or None when it allowed."""
    try:
        value = json.loads(stdout_text) if stdout_text.strip() else {}
    except ValueError:
        value = {}
    if isinstance(value, dict):
        specific = value.get("hookSpecificOutput")
        specific = specific if isinstance(specific, dict) else {}
        if specific.get("permissionDecision") == "deny":
            return str(specific.get("permissionDecisionReason") or value.get("reason") or "")
        decision = specific.get("decision")
        if isinstance(decision, dict) and decision.get("behavior") == "deny":
            return str(decision.get("message") or "")
        if value.get("decision") == "block":
            return str(value.get("reason") or "")
    if code == 2:
        return stderr_text.strip() or "exit 2"
    return None


def payload_facts(raw):
    """(event, tool class) from the hook input the hook itself read; "unknown"
    when the capped copy can't tell. Never any of the input's text."""
    if not raw:
        return "unknown", "unknown"
    text = raw.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        event, tool = payload.get("hook_event_name"), payload.get("tool_name")
    else:  # a capped copy: the top-level keys come before tool_input
        event = re.search(r'"hook_event_name"\s*:\s*"([A-Za-z]{1,40})"', text)
        tool = re.search(r'"tool_name"\s*:\s*"([^"\\]{1,200})"', text)
        event, tool = event and event.group(1), tool and tool.group(1)
    return (event if event in EVENTS else "unknown"), tool_class(tool)


def record_facts(guard, reason, raw, harness="claude"):
    event, tool = payload_facts(raw)
    guard = guard if guard in GUARD_PREFIX else "unknown"
    return {"event": event, "guard": guard, "rule": rule_id(guard, reason),
            "harness": harness if harness in ("claude", "codex") else "unknown", "tool": tool}


def _host():
    import subprocess
    try:
        out = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True,
                             text=True, timeout=0.5, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "other"
    return HOSTS.get(out, "other")


def decisions_dir(installed):
    """Where deny records go, or None when this run must not record."""
    if os.environ.get(DECISIONS_OFF_ENV):
        return None
    explicit = os.environ.get(DECISIONS_DIR_ENV)
    if explicit:
        return explicit
    return os.path.expanduser("~/.local/state/golems/guard-decisions") if installed else None


def _installed_launcher():
    here = os.path.abspath(__file__)
    return here == os.path.join(os.path.expanduser("~"), ".claude", "hooks", "golems-fail-open.py")


def write_record(facts, directory):
    """Append one line (runs inside the detached recorder)."""
    if facts.get("event") not in RECORDED_EVENTS:
        return
    now = datetime.now().astimezone()
    entry = {"ts": now.isoformat(timespec="seconds"), "host": _host(), "guard": facts["guard"],
             "rule": facts["rule"], "harness": facts["harness"], "tool": facts["tool"]}
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, now.strftime("%Y-%m-%d") + ".jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            os.write(fd, (json.dumps(entry, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)


def _latch_fd():
    try:
        value = os.environ.get(LATCH_FD_ENV)
        return int(value) if value else None
    except ValueError:
        return None


def spawn_recorder(job, directory):
    """Run job(directory) in a detached child and return at once. The child
    holds none of the caller's streams, so no wrapper waits for it, and dies
    after RECORDER_LIFE_SECONDS. A failed fork skips the record."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pid = os.fork()
    except BaseException:  # noqa: BLE001 - no recorder, no record
        return
    if pid:
        return
    try:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, RECORDER_LIFE_SECONDS)
        try:
            os.setsid()
        except OSError:
            pass
        latch = _latch_fd()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        try:
            limit = min(os.sysconf("SC_OPEN_MAX"), 65536)
        except (ValueError, OSError):
            limit = 4096
        for low, high in (((3, latch), (latch + 1, limit)) if latch is not None and latch >= 3 else ((3, limit),)):
            os.closerange(low, high)
        hang = os.environ.get(TEST_HANG_ENV) if latch is not None else None
        if hang:
            time.sleep(float(hang))
        job(directory)
    except BaseException:  # noqa: BLE001 - the recorder never reports anything
        pass
    finally:
        os._exit(0)


# One pending record per launcher process, settled by _record_after().
_RECORD = {"own": None, "ctx": None, "facts": None, "report_fd": None}


class _Copy:
    """At most COPY_CAP bytes of what passed through a proxy; never raises."""

    def __init__(self):
        self.data = bytearray()

    def add(self, chunk):
        try:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", "surrogatepass")
            room = COPY_CAP - len(self.data)
            if room > 0 and chunk:
                self.data += bytes(memoryview(chunk)[:room])
        except BaseException:  # noqa: BLE001
            pass

    def text(self):
        return self.data.decode("utf-8", "replace")


class _Tee:
    """The hook's own stream with a copy on the side: every call goes to the
    original object (same fd, buffering, flush timing and read limits)."""

    def __init__(self, stream, copy):
        object.__setattr__(self, "_stream", stream)
        object.__setattr__(self, "_copy", copy)

    def __getattr__(self, name):
        value = getattr(self._stream, name)
        return _Tee(value, self._copy) if name == "buffer" else value

    def __setattr__(self, name, value):
        setattr(self._stream, name, value)

    def __iter__(self):
        return self

    def __next__(self):
        line = next(self._stream)
        self._copy.add(line)
        return line

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self._stream.__exit__(*exc)

    def read(self, *args, **kwargs):
        data = self._stream.read(*args, **kwargs)
        self._copy.add(data)
        return data

    def read1(self, *args, **kwargs):
        data = self._stream.read1(*args, **kwargs)
        self._copy.add(data)
        return data

    def readline(self, *args, **kwargs):
        data = self._stream.readline(*args, **kwargs)
        self._copy.add(data)
        return data

    def readlines(self, *args, **kwargs):
        lines = self._stream.readlines(*args, **kwargs)
        for line in lines:
            self._copy.add(line)
        return lines

    def readinto(self, buffer):
        count = self._stream.readinto(buffer)
        if count:
            self._copy.add(bytes(memoryview(buffer)[:count]))
        return count

    def write(self, data):
        count = self._stream.write(data)
        self._copy.add(data)
        return count

    def writelines(self, lines):
        lines = list(lines)
        self._stream.writelines(lines)
        for line in lines:
            self._copy.add(line)


def _tee_streams():
    """Copies of the hook's stdin, stdout and stderr; None where a stream is missing."""
    copies = []
    for name in ("stdin", "stdout", "stderr"):
        stream, copy = getattr(sys, name), _Copy()
        if stream is not None:
            setattr(sys, name, _Tee(stream, copy))
        copies.append(copy)
    return copies


def _record_after(code):
    """Settle this process's one pending record once the hook is done: hand it
    to a detached recorder (or, in a watched child, to the watchdog parent).
    Output is not flushed here; interpreter exit flushes it as on master.
    Nothing here can change the decision."""
    try:
        directory = decisions_dir(_installed_launcher())
        if not directory:
            return
        facts, report = _RECORD["facts"], _RECORD["report_fd"]
        if facts is None:
            own, ctx = _RECORD["own"], _RECORD["ctx"]
            if own is not None:
                guard, reason, raw = own
            elif ctx is not None:
                guard, raw, out, err = ctx
                reason = denial_reason(out.text(), code if isinstance(code, int) else None, err.text())
                if reason is None:
                    return
                raw = bytes(raw.data)
            else:
                return
            facts = record_facts(guard, reason, raw)
        if report is not None:
            os.write(report, json.dumps(facts, separators=(",", ":")).encode()[:512])
            return
        spawn_recorder(lambda d: write_record(facts, d), directory)
    except BaseException:  # noqa: BLE001 - recording never changes a decision
        pass


def _warn(message):
    print(f"golems-fail-open: {message} (allowing)".replace("\n", " "), file=sys.stderr)


def _block(guard=None, why=REPAIR_REASON):
    # The static denial replaces whatever the hook wrote; record the denial itself.
    _RECORD["ctx"] = None
    if guard and _RECORD["own"] is None:
        _RECORD["own"] = (guard, why, None)
    reason = CLIENT_REPAIR_REASON if CLIENT_INSTALL else REPAIR_REASON
    print(json.dumps({"decision": "block", "reason": reason, "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}, separators=(",", ":")))
    return 2


def _scrub_path(hook_dir):
    """Put the hook's dir LAST on sys.path and drop the launcher's own dir.

    AIDEV-NOTE: no hook dir is ever FIRST on sys.path. Sibling imports still
    resolve from the real file's dir, but the stdlib always wins over anything
    planted beside a hook. Without -I, sys.path[0] is this launcher's own dir
    (the hooks dir of links). The scrub is by value, not by flag: the launcher
    must run on any Python >= 3.9 (legacy bare-python3 seats; the installer
    pins >= 3.11), and sys.flags.safe_path (-P) only exists on 3.11+. Under
    3.9 -I there is no script dir to drop, so popping sys.path[0] there would
    remove the stdlib zip instead.
    """
    here = os.path.abspath(__file__)
    drop = {hook_dir, os.path.dirname(here), os.path.dirname(os.path.realpath(here))}
    sys.path[:] = [p for p in sys.path
                   if os.path.abspath(p) not in drop and os.path.realpath(p) not in drop]
    sys.path.append(hook_dir)


def _budget(args):
    """Parse a leading `--budget <seconds>`; returns (seconds or None, rest)."""
    if args[:1] != ["--budget"]:
        return None, args
    try:
        seconds = float(args[1])
    except (IndexError, ValueError):
        raise ValueError("invalid --budget")
    if not 0 < seconds <= 120:
        raise ValueError("invalid --budget")
    return seconds, args[2:]


def _read_report(fd):
    try:
        os.set_blocking(fd, False)
        data = os.read(fd, 4096)
        facts = json.loads(data) if data else None
        return facts if isinstance(facts, dict) else None
    except BaseException:  # noqa: BLE001
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _watch(seconds, guard=None):
    """Fork: the child runs the hook in its own process group and returns None;
    the parent waits at most `seconds`, then kills the group and denies. The
    parent alone records, once the final outcome is known: the child reports
    its refusal's facts through a pipe and records nothing itself."""
    try:
        report_r, report_w = os.pipe()
    except OSError:
        report_r = report_w = None
    pid = os.fork()
    if pid == 0:
        # Both sides set the group; whichever loses the race gets EPERM/ESRCH,
        # which is harmless. Unguarded here, it turned ~0.6% of legitimate
        # calls into the crash deny (#656 R2 B1).
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
        if report_r is not None:
            os.close(report_r)
            _RECORD["report_fd"] = report_w
        return None
    if report_w is not None:
        os.close(report_w)
    try:
        os.setpgid(pid, pid)
    except OSError:
        pass
    deadline = time.monotonic() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            break
        if time.monotonic() >= deadline:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:  # no group after all: never wait on a live hung child
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            os.waitpid(pid, 0)
            if report_r is not None:
                os.close(report_r)
            return _block(guard, TIMEOUT_NOTE)
        time.sleep(0.01)
    code = os.waitstatus_to_exitcode(status)
    facts = _read_report(report_r) if report_r is not None else None
    if code not in (0, 2):
        return _block(guard)
    _RECORD["facts"] = facts
    return code


def main():
    args = sys.argv[1:]
    fail_closed = args[:1] == ["--fail-closed"]
    if fail_closed:
        args = args[1:]
        if args[:1] == ["--client"]:
            args = args[1:]
        budget, args = _budget(args)
        if budget is not None:
            code = _watch(budget, guard_name(args[0]) if args else None)
            if code is not None:
                return code
    if not args:
        if fail_closed:
            return _block()
        _warn("no hook path given")
        return 0
    target = args[0]
    guard = guard_name(target)
    sys.argv = args
    output, errors = StringIO(), StringIO()
    try:
        if not os.path.isfile(target):
            if fail_closed:
                return _block(guard)
            _warn(f"hook missing: {target}")
            return 0
        _scrub_path(os.path.dirname(os.path.realpath(target)))
        copy_in, copy_out, copy_err = _tee_streams()
        if fail_closed:
            # Fail-closed holds output exactly as before; the record reads the held text.
            copy_out, copy_err = _Held(output), _Held(errors)
        _RECORD["ctx"] = (guard, copy_in, copy_out, copy_err)
        if fail_closed:
            with redirect_stdout(output), redirect_stderr(errors):
                runpy.run_path(target, run_name="__main__")
        else:
            runpy.run_path(target, run_name="__main__")
    except SystemExit as exc:
        if fail_closed:
            if exc.code not in (None, 0, 2):
                return _block(guard)
            sys.stdout.write(output.getvalue())
            sys.stderr.write(errors.getvalue())
        raise
    except BaseException as exc:  # noqa: BLE001 - mode is explicit in registration
        if fail_closed:
            return _block(guard)
        _warn(f"{os.path.basename(target)} failed: {type(exc).__name__}: {exc}")
    else:
        if fail_closed:
            sys.stdout.write(output.getvalue())
            sys.stderr.write(errors.getvalue())
    return 0


class _Held:
    """The held fail-closed output, read only after the hook is done."""

    def __init__(self, buffer):
        self.buffer = buffer

    def text(self):
        return self.buffer.getvalue()[:COPY_CAP]


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as exc:
        _record_after(exc.code)
        raise
    except BaseException:  # noqa: BLE001 - the launcher's own crash: a policy gate denies
        if not FAIL_CLOSED:
            raise
        code = _block()
    _record_after(code)
    sys.exit(code)
