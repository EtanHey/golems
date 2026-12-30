#!/usr/bin/env python3
"""
Golems project hook: block dangerous and incorrect commands.

Deterministic enforcement of rules that were previously in CLAUDE.md / .claude/rules/*.md.
Hooks can't be bypassed by the LLM — they run before the tool executes.

Exit codes:
  0 = allow
  2 = block (with JSON reason on stdout)

Environment:
  AUTONOMOUS=1  — bypasses git push/commit blocks even on main/master

Branch safety:
  Feature branches: commits and pushes to feature destinations are allowed
  Protected destinations: main/master are protected regardless of checkout
  main/master: git push/commit BLOCKED unless AUTONOMOUS=1
  Detached HEAD: a push must name a single feature destination for HEAD

Rules enforced:
  1. git push on main/master without AUTONOMOUS=1 → BLOCK
  2. git commit on main/master without AUTONOMOUS=1 → BLOCK
  5. Chrome/Brave → BLOCK (use Helium; Safari allowed for OAuth popups)
  7. Supabase DDL via execute_sql → BLOCK (use apply_migration)
  8. Kilo in blocked directories → BLOCK
  (3 npm, 4 python, 6 `git status -uall` were removed in GO-5 E2: style, not safety.)

Source rules (now enforced by hook, removed from rule files):
  - ~/.claude/CLAUDE.md: commit rules, tool preferences
  - .claude/rules/tech-supabase.md: DDL rule
  - Kilo safety policy: directory blocks
"""

import os
import sys

# AIDEV-NOTE: no hook dir is ever FIRST on sys.path, even when this file runs
# without the launcher: the stdlib must win over anything planted beside it.
_HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HOOK_DIR] + [_HOOK_DIR]

import json
import sys
import os
import re


AUTONOMOUS = os.environ.get("AUTONOMOUS") == "1"

_branch_cache = {"branch": None, "checked": 0, "cwd": None}

def _current_branch(cwd=None):
    """An empty branch means detached HEAD. Propagate timeouts for retry advice."""
    import time
    now = time.time()
    cwd = cwd if cwd is not None else os.getcwd()
    if _branch_cache["cwd"] == cwd and _branch_cache["branch"] is not None and (now - _branch_cache["checked"]) < 30:
        return _branch_cache["branch"]
    try:
        import subprocess
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, timeout=5, cwd=cwd, check=True
        )
        branch = result.stdout.strip()
        _branch_cache["branch"] = branch
        _branch_cache["cwd"] = cwd
        _branch_cache["checked"] = now
        return branch
    except subprocess.TimeoutExpired:
        raise
    except Exception:
        return None


def _on_protected_branch(cwd=None, *, push=None):
    import subprocess
    try:
        branch = _current_branch(cwd)
        if branch == "" and push is not None:
            return not _explicit_feature_push(push.strip(), cwd)
    except subprocess.TimeoutExpired:
        if push is None:
            return True
        if _verified_branch_cleanup(push, cwd):
            return False
        block("Push blocked because the branch check timed out. Retry the push.", "bdc.push-protected")
    if branch in (None, "main", "master", ""):
        return True
    return push is not None and any(_protected_destination(ref) for ref in _push_refspecs(push.strip()))

# Directories where Kilo is blocked (matches any path component)
KILO_BLOCKED_PATTERNS = [
    "golems", "brainlayer", ".claude", ".golems-zikaron",
    "zikaron", ".local/share/brainlayer",
]


_PAYLOAD = None  # the hook input, kept only to name the harness and tool family


def _record_in_child(guard, rule, payload, helper, hook_file):
    """Record one refusal from a short-lived child (same text in all three guards).

    The guard never waits for it and sets no alarm, handler or signal mask for it. The
    parent puts it in its own process group, so a caller that kills the hook's group as
    soon as the hook answers (the Codex adapter) does not take the record with it.
    The child lets go of the caller's pipes first, ends itself after 5 s, and always
    leaves through os._exit, so it never returns into guard code or flushes a buffer.
    """
    try:
        child = os.fork()
        if child:
            try:
                os.setpgid(child, child)
            except OSError:
                pass
            return
    except BaseException:  # noqa: BLE001 - no child, no record; the refusal stands
        return
    try:
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        for name in os.listdir('/dev/fd'):
            if int(name) > 2:
                try:
                    os.close(int(name))
                except OSError:
                    pass
        import signal
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.alarm(5)
        import importlib.util
        spec = importlib.util.spec_from_file_location('_refusal_ledger', helper)
        ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ledger)
        ledger.record(guard, rule, payload, hook_file)
    finally:
        os._exit(0)


def _record_refusal(rule):
    """After the refusal is out: one line in this guard's own ledger (_shared/refusal_ledger.py)."""
    try:
        from pathlib import Path
        helper = str(Path(__file__).resolve().parents[2] / 'skills/golem-powers/_shared/refusal_ledger.py')
    except BaseException:  # noqa: BLE001 - a record never changes the refusal
        return
    _record_in_child('block-dangerous-commands', rule, _PAYLOAD, helper, __file__)


def block(reason, rule):
    """Output block JSON and exit with code 2; the refusal is flushed before it is recorded."""
    json.dump({
        "decision": "block",
        "reason": reason,
    }, sys.stdout)
    try:
        sys.stdout.flush()
    except BaseException:  # noqa: BLE001 - exit flushes again, exactly as before
        pass
    _record_refusal(rule)
    sys.exit(2)


def _verified_branch_cleanup(command, cwd=None):
    # A default-checkout lead may delete a separately verified merged branch.
    # Resolve only this hook's own release tree, never a main-checkout import.
    import importlib.util
    from pathlib import Path
    try:
        source = Path(__file__).resolve().parents[2] / 'skills/golem-powers/_shared/branch_cleanup.py'
        spec = importlib.util.spec_from_file_location('_branch_cleanup', source)
        policy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(policy)
        return policy.allowed(command, cwd if cwd is not None else os.getcwd())
    except Exception:
        pass  # Retain the existing denial if the verifier cannot load.
    return False


_PUSH_VALUE_OPTIONS = {"--repo", "-o", "--push-option", "--receive-pack", "--exec"}


def _protected_destination(refspec):
    target = refspec.removeprefix("+").rpartition(":")[2].lower()
    return re.fullmatch(r"(?:(?:refs/)?heads/)?(?:main|master)", target) is not None


def _explicit_feature_push(command, cwd):
    """Require a literal remote and one HEAD refspec, with no other shell input."""
    import subprocess
    match = re.fullmatch(
        r"git[ \t]+push[ \t]+(?:(?:-u|--set-upstream)[ \t]+)?"
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*[ \t]+HEAD:([A-Za-z0-9_./-]+)",
        command,
    )
    if not match:
        return False
    branch = match[1].removeprefix("refs/heads/")
    if _protected_destination(match[1]) or branch.lower() == "head":
        return False
    if branch.startswith(("refs/", "heads/", "tags/", "remotes/")):
        return False
    try:
        return subprocess.run(
            ["git", "check-ref-format", "--branch", branch],
            capture_output=True, timeout=5, cwd=cwd,
        ).returncode == 0
    except OSError:
        return False


def _push_refspecs(command):
    """Return explicit refspecs, excluding options and the remote."""
    import shlex
    try:
        # The push ends at a new line, a shell operator, a redirection or a comment.
        command = command.replace("\\\n", "")
        lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
        words = []
        for word in lexer:
            if word and not word.strip(lexer.punctuation_chars):
                break
            end = lexer.instream.tell()  # just past the character after the word
            words.append((word, command[end - 1] in "<>"))
            if command[end:].lstrip(" \t\r").startswith("#"):
                break
        words = words[2:]
    except ValueError:
        return []
    positional, remote, i = [], False, 0
    while i < len(words):
        word, touches_redirect = words[i]
        if not word:  # an empty quoted argument ("") would crash word[0]
            i += 1
            continue
        if word in _PUSH_VALUE_OPTIONS:
            remote |= word == "--repo"
            i += 2
            continue
        if word.startswith("--repo="):
            remote = True
        elif not word.startswith("-") and not (word.isdigit() and touches_redirect):
            positional.append(word)
        i += 1
    return positional if remote else positional[1:]


def check_bash(command, cwd=None):
    """Check Bash commands for blocked patterns."""
    stripped = command.strip()

    # 1. Check both the checkout and the named destinations.
    if re.match(r"git\s+push\b", stripped) and not AUTONOMOUS and _on_protected_branch(cwd, push=command):
        if _verified_branch_cleanup(command, cwd): return
        if not _push_refspecs(stripped):
            # No refspec: git picks the target, which can be the default branch.
            block(
                "Name the branch: git push origin <your-feature-branch>. "
                "This checkout is on main/master or a detached HEAD. To keep the commits here, run "
                "git switch -c <new-feature-branch> (a new branch at this commit). "
                "Otherwise ask your lead.",
                "bdc.push-unnamed-branch",
            )
        block(
            "git push blocked on main/master — need explicit permission or AUTONOMOUS=1. "
            "Feature branches are allowed automatically.",
            "bdc.push-protected",
        )

    # 2. git commit — block on main/master only (feature branches are autonomous)
    if re.match(r"git\s+commit\b", stripped) and not AUTONOMOUS and _on_protected_branch(cwd):
        block(
            "git commit blocked on main/master — need explicit permission or AUTONOMOUS=1. "
            "Feature branches are allowed automatically.",
            "bdc.commit-protected",
        )

    # GO-5 E2: the npm / python / `git status -uall` style rules are gone. They
    # blocked `npm run smoke:gate`, which skill-creator/AGENTS.md instructs, and
    # a style preference is not worth a retry loop.

    # 5. Chrome/Brave → Helium (Etan's standing browser law; Safari allowed for OAuth popups)
    # Anchored to a command boundary — start of string, or after a shell separator
    # (; & | or a newline; the single-char class also covers the last char of && / ||) —
    # so that merely MENTIONING the invocation (commit message, echo, test fixture) is not
    # blocked, while a real launch on any line of a multi-line script still is.
    if re.search(r'(?:^|[;&|\n]\s*)open\s+-a\s+["\']?(Google Chrome|Brave Browser|Brave)\b', stripped):
        block("Use Helium, not Chrome/Brave. Try: open -a Helium", "bdc.browser")

    # 8. Kilo in blocked directories
    if re.match(r"kilo\b", stripped) or "run.sh kilo" in stripped:
        cwd = os.getcwd()
        for pattern in KILO_BLOCKED_PATTERNS:
            if pattern in cwd:
                block(
                    f"Kilo blocked in {cwd}. "
                    "Only use Kilo in: songscript, taskowl, union, rudy",
                    "bdc.kilo-dir",
                )


def check_supabase_ddl(tool_input):
    """7. Block DDL statements via execute_sql — must use apply_migration."""
    sql = tool_input.get("sql", "")
    if re.search(r"\b(CREATE|ALTER|DROP|TRUNCATE)\b", sql, re.IGNORECASE):
        block(
            "DDL must use mcp__supabase__apply_migration, not execute_sql. "
            "Migrations are tracked and reversible.",
            "bdc.supabase-ddl",
        )


def main():
    global _PAYLOAD
    try:
        hook_input = json.load(sys.stdin)
    except json.JSONDecodeError:
        json.dump({}, sys.stdout)
        sys.exit(0)
    _PAYLOAD = hook_input

    tool_name = hook_input.get("tool_name", "")
    tool_input = hook_input.get("tool_input", {})

    is_worker = bool(os.environ.get("CLAUDE_WORKER"))

    # Bash commands — skip for workers (auto-approve-worker.sh handles these)
    if tool_name == "Bash" and not is_worker:
        check_bash(tool_input.get("command", ""), hook_input.get("cwd", os.getcwd()))

    # Supabase execute_sql DDL check — ALWAYS active, even for workers
    if tool_name == "mcp__supabase__execute_sql":
        check_supabase_ddl(tool_input)

    # Allow by default
    json.dump({}, sys.stdout)
    sys.exit(0)


if __name__ == "__main__":
    main()
