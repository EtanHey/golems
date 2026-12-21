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

Deny records (guardcount): every PreToolUse/PermissionRequest denial this
launcher passes on (or makes itself) appends ONE JSON line to
~/.local/state/golems/guard-decisions/<local YYYY-MM-DD>.jsonl: time, host
(mbp|m1|other), guard, rule id, harness, tool name and the sha256 of the
command. Never the command, a path or any value. Only the installed copy
(~/.claude/hooks/golems-fail-open.py) records, or any copy when
GOLEMS_GUARD_DECISIONS_DIR names the directory (tests), so repo test runs
never count. Codex records once in codex-policy-hook.py, which sets
GOLEMS_GUARD_DECISIONS_OFF for its launcher children. A recording failure is
swallowed: it never changes a decision. scripts/guards/refusal-count.mjs
counts the files.

AIDEV-NOTE: this file is installed as a COPY on purpose (every other hook is a
symlink into hooks-live). It must still run when hooks-live is missing, and it
holds no command-classification policy. --status compares it byte-for-byte
with this source; a missing or broken launcher itself cannot enforce a gate.
"""

import hashlib
import json
import os
import pkgutil  # noqa: F401  runpy imports these lazily; load them before a hook dir joins sys.path
import re
import runpy
import signal
import stat
import sys
import time
import warnings  # noqa: F401
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import BytesIO, StringIO, TextIOWrapper

FAIL_CLOSED_PROTOCOL = 2  # 2: --budget watchdog
REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
CLIENT_REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
# Read before main() rewrites sys.argv, so a launcher crash still knows its mode.
FAIL_CLOSED = sys.argv[1:2] == ["--fail-closed"]
CLIENT_INSTALL = sys.argv[1:3] == ["--fail-closed", "--client"]


DECISIONS_DIR_ENV = "GOLEMS_GUARD_DECISIONS_DIR"
DECISIONS_OFF_ENV = "GOLEMS_GUARD_DECISIONS_OFF"
RECORDED_EVENTS = (None, "PreToolUse", "PermissionRequest")
GUARD_PREFIX = {
    "git-guardian": "gg", "human-confirm-gate": "hc", "secret-read-guard": "srg", "tmp-block": "tb",
    "heredoc-guard": "hd", "block-dangerous-commands": "bdc", "collab-guard": "cg", "m1-window-gate": "m1",
    "daemon-gate-precheck": "dg", "antigravity-brief-gate": "ab", "thread-group-gate": "tg",
    "claude-worker-permission": "wp",
}
# Ordered (prefix, pattern, rule): the first match on the refusal reason names
# the rule. An unmatched reason gets "<prefix>.r-<sha256(reason)[:8]>": stable
# for one reason and free of its text. Extend this table, never log the text.
RULES = (
    ("*", r"safety check couldn't run", "hook-failed"),
    ("*", r"policy check timed out", "timeout"),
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
)


def _slug(text):
    words = [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w and w not in ("a", "an", "the")]
    return "-".join(words)[:40] or "unnamed"


def guard_name(target):
    """The guard a hook file belongs to: its skill (golem-powers/<skill>/hooks/),
    else the file's own name (block-dangerous-commands, daemon-gate-precheck)."""
    real = os.path.realpath(target)
    hooks = os.path.dirname(real)
    skill = os.path.dirname(hooks)
    if os.path.basename(hooks) == "hooks" and os.path.basename(os.path.dirname(skill)) == "golem-powers":
        return os.path.basename(skill)
    return os.path.splitext(os.path.basename(real))[0]


def rule_id(guard, reason):
    prefix = GUARD_PREFIX.get(guard, _slug(guard))
    text = reason if isinstance(reason, str) else ""
    for owner, pattern, rule in RULES:
        if owner not in ("*", prefix):
            continue
        match = re.search(pattern, text)
        if match:
            return f"{prefix}.{rule or _slug(match.group('op'))}"
    return f"{prefix}.r-{hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:8]}"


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


def _payload_facts(raw):
    """(event, tool, sha256 of the command) from the raw hook input; never its text."""
    try:
        payload = json.loads(raw.decode("utf-8", "surrogatepass"))
    except (ValueError, UnicodeError, AttributeError):
        payload = None
    if not isinstance(payload, dict):
        return None, None, hashlib.sha256(raw or b"").hexdigest() if raw is not None else None
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, str):
        data = command.encode("utf-8", "surrogatepass")
    else:
        data = json.dumps(tool_input, sort_keys=True, separators=(",", ":")).encode("utf-8", "surrogatepass")
    tool = payload.get("tool_name")
    event = payload.get("hook_event_name")
    return (event if isinstance(event, str) else None, tool if isinstance(tool, str) else None,
            hashlib.sha256(data).hexdigest())


def _host():
    import subprocess
    try:
        out = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True,
                             text=True, timeout=0.5, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "other"
    return {"MacBook-Pro": "mbp", "Locals-MacBook-Pro": "m1"}.get(out, "other")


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


RECORD_BUDGET_SECONDS = 1.0


class _RecordTimeout(Exception):
    pass


def _record_alarm(_signum, _frame):
    raise _RecordTimeout()


def _write_record(guard, reason, raw, harness, installed):
    directory = decisions_dir(_installed_launcher() if installed is None else installed)
    if not directory:
        return
    event, tool, digest = _payload_facts(raw)
    if event not in RECORDED_EVENTS:
        return
    now = datetime.now().astimezone()
    entry = {"ts": now.isoformat(timespec="seconds"), "host": _host(), "guard": guard,
             "rule": rule_id(guard, reason), "harness": harness, "tool": tool, "input_sha256": digest}
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, now.strftime("%Y-%m-%d") + ".jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        os.write(fd, (json.dumps(entry, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)


def record_denial(guard, reason, raw, harness="claude", installed=None):
    """Append one deny record. Every failure is swallowed: never a decision change.

    A hung write (slow disk, network home) is cut off after RECORD_BUDGET_SECONDS
    by SIGALRM, so a non-budgeted hook can't drift into the harness timeout,
    which lets the tool call through. The host lookup has its own 0.5 s limit."""
    try:
        old_handler = signal.signal(signal.SIGALRM, _record_alarm)
    except BaseException:  # noqa: BLE001 - not the main thread: write unbounded
        old_handler = None
    old_timer = (0.0, 0.0)
    try:
        try:
            if old_handler is not None:
                old_timer = signal.setitimer(signal.ITIMER_REAL, RECORD_BUDGET_SECONDS)
            _write_record(guard, reason, raw, harness, installed)
        finally:
            if old_handler is not None:
                signal.setitimer(signal.ITIMER_REAL, 0)
    except BaseException:  # noqa: BLE001 - recording never changes a decision
        pass
    if old_handler is not None:
        try:
            signal.signal(signal.SIGALRM, old_handler)
            if old_timer[0] > 0:
                signal.setitimer(signal.ITIMER_REAL, *old_timer)
        except BaseException:  # noqa: BLE001
            pass


def _take_stdin():
    """Read the hook input once and hand the hook an identical sys.stdin."""
    stream = sys.stdin
    if stream is None:
        return None
    try:
        raw = stream.buffer.read()
    except (AttributeError, OSError, ValueError):
        return None
    try:  # the std streams' own settings: no newline translation
        sys.stdin = TextIOWrapper(BytesIO(raw), encoding=stream.encoding or "utf-8",
                                  errors=stream.errors or "strict", newline="\n")
    except (LookupError, ValueError, TypeError):
        sys.stdin = TextIOWrapper(BytesIO(raw), encoding="utf-8", errors="surrogateescape", newline="\n")
    return raw


def _warn(message):
    print(f"golems-fail-open: {message} (allowing)".replace("\n", " "), file=sys.stderr)


def _block(guard=None, raw=None, why=REPAIR_REASON):
    if guard:
        record_denial(guard, why, raw)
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


def _watch(seconds, guard=None):
    """Fork: the child runs the hook in its own process group and returns None;
    the parent waits at most `seconds`, then kills the group and denies. The
    parent records only its own denials; the child records the hook's."""
    pid = os.fork()
    if pid == 0:
        # Both sides set the group; whichever loses the race gets EPERM/ESRCH,
        # which is harmless. Unguarded here, it turned ~0.6% of legitimate
        # calls into the crash deny (#656 R2 B1).
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
        return None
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
            return _block(guard, None, "policy check timed out")
        time.sleep(0.01)
    code = os.waitstatus_to_exitcode(status)
    return code if code in (0, 2) else _block(guard)


def main():
    args = sys.argv[1:]
    fail_closed = args[:1] == ["--fail-closed"]
    if fail_closed:
        args = args[1:]
        if args[:1] == ["--client"]:
            args = args[1:]
        budget, args = _budget(args)
        guard = guard_name(args[0]) if args else None
        if budget is not None:
            code = _watch(budget, guard)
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
    # Both modes capture, so a denial can be recorded; output is replayed
    # unchanged. Fail-closed still discards a failed hook's output.
    output, errors = StringIO(), StringIO()
    raw = None
    try:
        if not os.path.isfile(target):
            if fail_closed:
                return _block(guard)
            _warn(f"hook missing: {target}")
            return 0
        _scrub_path(os.path.dirname(os.path.realpath(target)))
        raw = _take_stdin()
        with redirect_stdout(output), redirect_stderr(errors):
            runpy.run_path(target, run_name="__main__")
    except SystemExit as exc:
        if fail_closed and exc.code not in (None, 0, 2):
            return _block(guard, raw)
        _replay(output, errors, guard, raw, exc.code)
        raise
    except BaseException as exc:  # noqa: BLE001 - mode is explicit in registration
        if fail_closed:
            return _block(guard, raw)
        sys.stdout.write(output.getvalue())
        sys.stderr.write(errors.getvalue())
        _warn(f"{os.path.basename(target)} failed: {type(exc).__name__}: {exc}")
    else:
        _replay(output, errors, guard, raw, 0)
    return 0


def _replay(output, errors, guard, raw, code):
    reason = denial_reason(output.getvalue(), code if isinstance(code, int) else None, errors.getvalue())
    if reason is not None:
        record_denial(guard, reason, raw)
    sys.stdout.write(output.getvalue())
    sys.stderr.write(errors.getvalue())


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - the launcher's own crash: a policy gate denies
        if not FAIL_CLOSED:
            raise
        code = _block()
    sys.exit(code)
