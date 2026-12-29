"""A guard's own refusal record: one appended line per refusal (guardcount2).

git-guardian, human-confirm-gate and block-dangerous-commands print and flush
their refusal, then fork a short-lived child (each guard's _record_in_child)
and return without waiting. Only that child loads this file and calls record(),
with fds 0-2 on /dev/null, every other inherited fd closed and its own 5 s
alarm. So nothing here can delay or change the decision, and the guard process
sets no alarm, handler or signal mask for recording.

The line: schema version, time, guard, rule id, harness, tool family. Every
value comes from a fixed list (an unknown one becomes "other"). No command
text, path, reason text or hash of the input is ever written.

Where it goes: $<GUARD>_LEDGER, else ~/.claude/logs/<guard>-ledger.jsonl (the
naming secret-read-guard, heredoc-guard and antigravity-brief-gate already use).
GOLEMS_GUARD_LEDGER_OFF=1 turns every guard's record off (the lead's probes set
it). Without an explicit path, only an installed tree records (installed()):
the owner's <repo>/.worktrees/hooks-live/, or a client release under any
install prefix. A repo checkout, another worktree, a scratch copy or an
unpacked release that was never installed adds no lines to the real ledgers.
Counter: scripts/guards/refusal-count.mjs.
"""
import json
import os
import stat
from datetime import datetime

SCHEMA = 1
OFF = "GOLEMS_GUARD_LEDGER_OFF"
OWNER = "/.worktrees/hooks-live/"

# guard -> (path override variable, file name under ~/.claude/logs)
LEDGERS = {
    "git-guardian": ("GIT_GUARDIAN_LEDGER", "git-guardian-ledger.jsonl"),
    "human-confirm-gate": ("HUMAN_CONFIRM_GATE_LEDGER", "human-confirm-gate-ledger.jsonl"),
    "block-dangerous-commands": ("BLOCK_DANGEROUS_COMMANDS_LEDGER", "block-dangerous-commands-ledger.jsonl"),
}

RULES = {
    "git-guardian": frozenset({
        "gg.import-failure", "gg.deadline", "gg.size-limit", "gg.unparseable", "gg.git-read-timeout",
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


def _regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def installed(hook_file):
    """The hook's real path is in an owner hooks-live worktree, or in a client release:
    <prefix>/releases/<version>/ holding a regular MANIFEST.json, with a regular
    <prefix>/release.json (scripts/release/install.sh, any --prefix)."""
    real = os.path.realpath(hook_file)
    if OWNER in real.replace(os.sep, "/"):
        return True
    parts = real.split(os.sep)
    for i in range(1, len(parts) - 2):
        if parts[i] == "releases":
            prefix, version = os.sep.join(parts[:i]) or os.sep, os.sep.join(parts[:i + 2])
            if _regular(os.path.join(version, "MANIFEST.json")) and _regular(os.path.join(prefix, "release.json")):
                return True
    return False


def _append(path, line):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                 | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            os.write(fd, line)
    finally:
        os.close(fd)


def record(guard, rule, payload, hook_file):
    """Append one line; any failure leaves no line and raises nothing. Runs in the recording child."""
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
        _append(path, line)
    except BaseException:  # noqa: BLE001 - the refusal is already out; a record never changes it
        pass
