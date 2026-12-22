"""A guard's own refusal record: one appended line per refusal (guardcount2).

git-guardian, human-confirm-gate and block-dangerous-commands call record()
only after they have printed AND flushed their refusal, so nothing here can
delay or change the decision; the caller also swallows every error.

The line: schema version, time, guard, rule id, harness, tool family. Every
value comes from a fixed list (an unknown one becomes "other"). No command
text, path, reason text or hash of the input is ever written.

Where it goes: $<GUARD>_LEDGER, else ~/.claude/logs/<guard>-ledger.jsonl (the
naming secret-read-guard, heredoc-guard and antigravity-brief-gate already use).
GOLEMS_GUARD_LEDGER_OFF=1 turns every guard's record off (the lead's probes set
it). Without an explicit path, only an installed tree records: the owner's
<repo>/.worktrees/hooks-live/ or a client's ~/.golems/releases/<version>/
(reached through ~/.golems/current or a legacy hooks-live alias). A repo
checkout, another worktree or a scratch copy never adds lines to the real ledgers.

The whole write (folder creation included) has one limit, LIMIT_SECONDS, kept
by a SIGALRM timer; the caller's earlier handler and timer are put back. A disk
call the system will not interrupt cannot be cut by a timer.
Counter: scripts/guards/refusal-count.mjs.
"""
import json
import os
import re
import signal
import stat
import time
from datetime import datetime

SCHEMA = 1
OFF = "GOLEMS_GUARD_LEDGER_OFF"
LIMIT_SECONDS = 1.0
# Owner install (a hooks-live worktree) and client install (a versioned release folder).
INSTALLED = re.compile(r"/\.worktrees/hooks-live/|/\.golems/releases/[^/]+/")

# guard -> (path override variable, file name under ~/.claude/logs)
LEDGERS = {
    "git-guardian": ("GIT_GUARDIAN_LEDGER", "git-guardian-ledger.jsonl"),
    "human-confirm-gate": ("HUMAN_CONFIRM_GATE_LEDGER", "human-confirm-gate-ledger.jsonl"),
    "block-dangerous-commands": ("BLOCK_DANGEROUS_COMMANDS_LEDGER", "block-dangerous-commands-ledger.jsonl"),
}

RULES = {
    "git-guardian": frozenset({
        "gg.import-failure", "gg.deadline", "gg.size-limit", "gg.unparseable",
        "gg.unchecked-write-target", "gg.worktree-remove-force", "gg.symbolic-ref",
        "gg.protected-root-move", "gg.local-branch-delete", "gg.force-push", "gg.reset-hard",
        "gg.remote-branch-delete", "gg.clean", "gg.branch-delete", "gg.discard-changes",
        "gg.delete-files", "gg.sql-destructive", "gg.service-stop", "gg.secret-file-write",
        "gg.kill", "gg.destructive"}),
    "human-confirm-gate": frozenset({
        "hc.unchecked", "hc.policy-file", "hc.push-config", "hc.policy-write",
        "hc.push-env-literal", "hc.push-env-prefix", "hc.lease-scope", "hc.force", "hc.lease",
        "hc.rewrite", "hc.settings", "hc.delete-remote", "hc.delete-local", "hc.stack-push",
        "hc.stack-sync", "hc.stack-submit", "hc.stack-rebase", "hc.stack-modify",
        "hc.stack-merge", "hc.stack-feedback"}),
    "block-dangerous-commands": frozenset({
        "bdc.push-unnamed-branch", "bdc.push-protected", "bdc.commit-protected",
        "bdc.browser", "bdc.kilo-dir", "bdc.supabase-ddl"}),
}

TOOLS = {"Bash": "shell", "Write": "write", "Edit": "write", "MultiEdit": "write",
         "NotebookEdit": "write", "apply_patch": "write", "Read": "read", "Grep": "read", "Glob": "read"}


def harness(payload):
    """Codex puts a turn_id in every hook payload; Claude Code never does."""
    if not isinstance(payload, dict):
        return "other"
    if isinstance(payload.get("turn_id"), str):
        return "codex"
    return "claude" if isinstance(payload.get("session_id"), str) else "other"


def tool_family(payload):
    name = payload.get("tool_name") if isinstance(payload, dict) else None
    if not isinstance(name, str):
        return "other"
    if name.startswith("mcp__"):
        return "mcp"
    return TOOLS.get(name, "other")


def entry(guard, rule, payload):
    return {"v": SCHEMA, "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "guard": guard, "rule": rule if rule in RULES.get(guard, ()) else "other",
            "harness": harness(payload), "tool": tool_family(payload)}


def installed(hook_file):
    return bool(INSTALLED.search(os.path.realpath(hook_file).replace(os.sep, "/")))


class _Expired(Exception):
    """The ledger write ran past LIMIT_SECONDS."""


def _expire(_signum, _frame):
    raise _Expired()


def _append(path, line):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                 | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            os.write(fd, line)
    finally:
        os.close(fd)


def _within_limit(work):
    """Run work() under one SIGALRM timer, then put back the caller's handler and timer.

    A shorter earlier timer bounds the write instead; it is re-armed with whatever time it had left.
    """
    previous_handler = signal.getsignal(signal.SIGALRM)
    if previous_handler is None:  # installed outside Python: it could not be put back, so no write
        return
    previous_delay, previous_interval = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()
    signal.signal(signal.SIGALRM, _expire)  # outside the main thread this raises: no write
    try:
        signal.setitimer(signal.ITIMER_REAL, min(LIMIT_SECONDS, previous_delay or LIMIT_SECONDS))
        work()
    finally:
        while True:  # a timer that fires inside this block is disarmed on the next pass
            try:
                signal.setitimer(signal.ITIMER_REAL, 0)
                break
            except _Expired:
                continue
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_delay > 0:
            remaining = previous_delay - (time.monotonic() - started)
            signal.setitimer(signal.ITIMER_REAL, max(remaining, 1e-6), previous_interval)


def record(guard, rule, payload, hook_file):
    """Append one line within LIMIT_SECONDS; any failure leaves no line and raises nothing."""
    try:
        if os.environ.get(OFF) == "1" or guard not in LEDGERS:
            return
        variable, name = LEDGERS[guard]
        path = os.environ.get(variable)
        if not path:
            if not installed(hook_file):
                return
            path = os.path.join("~", ".claude", "logs", name)
        path = os.path.expanduser(path)
        # The leading newline ends any earlier line a crash cut short, so it
        # cannot swallow this one; the counter skips the blank lines.
        line = ("\n" + json.dumps(entry(guard, rule, payload), separators=(",", ":")) + "\n").encode()
        _within_limit(lambda: _append(path, line))
    except BaseException:  # noqa: BLE001 - the refusal is already out; a record never changes it
        pass
