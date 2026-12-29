#!/usr/bin/env python3
"""Fail-closed PreToolUse gate: refuse tool calls that would print a secret.

Claude scans values on every tool, with path checks on Bash/Monitor/Read/Grep;
Codex runs it on Bash through
scripts/hooks/codex-policy-hook.py. The secret list is data
(../secret-files.json); the masked reader (../scripts/masked-read.py) is the
only sanctioned way to look at a listed file.
"""
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HERE] + [_HERE]

import fnmatch
import json
import re
import stat
import selectors
import shutil
import subprocess
import time
from datetime import datetime
from hashlib import sha256
from pathlib import Path

sys.path.append(str(Path(_HERE).parents[1] / "_shared"))
from secret_values import (InspectionLimit, MAX_INPUT_BYTES, check_json_depth,
                           input_value_reason, mask_values)


def masked_reader_hint():
    from secret_paths import MASKED_READER
    return (f"To look at such a file, use the masked reader: python3 {MASKED_READER} <file> "
            "(it prints the file's structure with every value replaced by <redacted len=N sha=...>).")


def deny(reason, text=None, rule="secret-read", include_reader_hint=True):
    entry = {"ts": datetime.now().astimezone().isoformat(),
             "input_sha256": sha256((text or "").encode("utf-8", errors="surrogatepass")).hexdigest(),
             "rule": rule}
    try:
        ledger = os.path.expanduser(os.environ.get(
            "SECRET_READ_GUARD_LEDGER", "~/.claude/logs/secret-read-guard-ledger.jsonl"))
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        fd = os.open(ledger, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("ledger must be a regular file")
            line = (json.dumps(entry) + "\n").encode()
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass
    try:
        hint = masked_reader_hint()
    except Exception:
        hint = "Use the golems masked reader (secret-read-guard/scripts/masked-read.py) instead."
    # A reason that already names the reader (the process-listing rule) or the
    # per-command key load (a token printer) needs no file hint.
    own_hint = "masked-read.py" in reason or "( set -a; . ~/.config/golems/" in reason
    message = f"Blocked: {reason}." if not include_reader_hint or own_hint else f"Blocked: {reason}. {hint}"
    message = mask_values(message)
    print(json.dumps({"decision": "block", "reason": message, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": message}}))
    return 2


def allow_unless_secret_write(payload, raw):
    """The last check before an allow: a secret written inside a repo folder
    (secret_write.py). Read rules run first, so their refusals are unchanged."""
    import secret_write
    reason = secret_write.reason_for(payload)
    if reason:
        return deny(reason, raw, secret_write.RULE, include_reader_hint=False)
    print("{}")
    return 0


def judge_bash(command, cwd, secrets, home):
    sys.path.append(str(Path(_HERE).parents[1] / "_shared"))
    import shell_parse
    import secret_shell
    ctx = secret_shell.Context(shell_parse, secrets, home)
    if shell_parse.policy_command_size_reason(command):
        # Fail closed: a keyword precheck can't cover name-based, process and
        # env rules soundly (a padded `ps aux` names no file). git-guardian
        # already refuses over-limit commands, so this costs nothing new.
        return secret_shell.REASON_SIZE
    with shell_parse.policy_evaluation_deadline():
        return secret_shell.judge(ctx, command, [cwd]) or secret_shell.skill_bulk.reason(ctx)


PRIVATE_MARK = "agent session folder"
PRIVATE_RULE = "private-dir"


def _private_reasons():
    from secret_shell import REASON_PRIVATE, REASON_PRIVATE_SEARCH
    return REASON_PRIVATE, REASON_PRIVATE_SEARCH


def judge_read(path, cwd, secrets):
    absolute = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    folder = secrets.private_dir(absolute)
    if folder:
        return _private_reasons()[0].format(folder=folder, what=f"Read {absolute}")
    if secrets.is_secret(absolute, assume_exists=True):
        from secret_write import shown_text
        return f"it would print a file that holds a secret ({shown_text(absolute)})"
    return None


def judge_glob(tool_input, cwd, secrets):
    """Glob lists file names: refused inside a session folder, and from a folder
    above one when the pattern can reach into it (`**`, or parts that match)."""
    path = tool_input.get("path") or cwd
    pattern = tool_input.get("pattern") or ""
    if not isinstance(path, str) or not isinstance(pattern, str):
        raise ValueError("Glob path and pattern must be strings")
    base = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    full = os.path.normpath(os.path.join(base, os.path.expanduser(pattern)))
    fixed = re.split(r"[*?\[{]", full, maxsplit=1)[0]
    root = fixed if fixed.endswith("/") or fixed == full else os.path.dirname(fixed)
    root = os.path.normpath(root or "/")
    private, private_search = _private_reasons()
    folder = secrets.private_dir(root)
    if folder:
        return private.format(folder=folder, what=f"Glob {full}")
    # Glob lists files, so it reaches inside only with a part beyond the folder.
    # Every session folder below the root is tried (~/.codex holds two).
    below = secrets.glob_private(full, itself=False, shell=False)
    return private_search.format(path=root, folder=below) if below else None


def judge_grep(tool_input, cwd, secrets, home):
    path = tool_input.get("path") or cwd
    if not isinstance(path, str):
        raise ValueError("Grep path must be a string")
    absolute = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
    # Any mode: even file names and counts say which sessions mention what.
    private, private_search = _private_reasons()
    folder = secrets.private_dir(absolute)
    if folder:
        return private.format(folder=folder, what=f"Grep {absolute}")
    below = secrets.private_below(absolute)
    if below and os.path.isdir(absolute):
        return private_search.format(path=absolute, folder=below)
    if (tool_input.get("output_mode") or "files_with_matches") != "content":
        return None  # file names and counts only
    sys.path.append(str(Path(_HERE).parents[1] / "_shared"))
    import shell_parse
    import secret_shell
    from secret_write import shown_text
    ctx = secret_shell.Context(shell_parse, secrets, home)
    if secrets.is_secret(absolute, assume_exists=True):
        return f"it would print lines of a file that holds a secret ({shown_text(absolute)})"
    if secret_shell._search_hits_root(ctx, absolute):
        return secret_shell.REASON_SEARCH.format(path=absolute)
    pattern = tool_input.get("glob")
    if pattern is not None and not isinstance(pattern, str):
        raise ValueError("Grep glob must be a string")
    if os.path.isdir(absolute):
        return directory_grep_reason(tool_input, absolute, cwd, secrets)
    if pattern:
        if "{" in pattern or "[" in pattern:
            return "Grep glob uses braces or character classes that cannot be checked safely"
        from secret_paths import canon
        base = canon(os.path.basename(pattern))
        names = [".env", "x.env", ".env.local", "auth.json", "auth.json.bak-1",
                 "settings.json", "settings.local.json", *secrets.names, *secrets.json_env_names]
        if (secrets.name_mentioned(base)
                or any(fnmatch.fnmatchcase(canon(name), base) for name in names)):
            return f"it would print lines of files matching {shown_text(pattern)}, which hold secrets"
    return None


# Bound both time and output, rather than buffering an unbounded `rg --files`.
_GREP_SECONDS = 2.0
_GREP_FILES = 40000
_GREP_BYTES = 2 * 1024 * 1024


def directory_grep_reason(tool_input, absolute, cwd, secrets):
    from secret_write import shown_text
    vcs = (".git", ".svn", ".hg", ".bzr", ".jj", ".sl")
    argv = ["rg", "--no-config", "--files", "--null", "--hidden", "--no-follow"]
    for name in vcs:
        argv += ["--glob", "!" + name]
    for field in ("glob", "type"):
        value = tool_input.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Grep {field} must be a string")
        if not value:
            continue
        if field == "type":
            argv += ["--type", value]
        else:
            # Claude Grep preserves brace alternations, but splits other
            # whitespace/comma-separated patterns into distinct rg arguments.
            for token in value.split():
                pieces = [token] if "{" in token and "}" in token else token.split(",")
                for piece in pieces:
                    argv += ["--glob", piece]

    def executable(path):
        return bool(path and os.path.isfile(path) and os.access(path, os.X_OK))

    binary = shutil.which("rg")
    claude = os.environ.get("CLAUDE_CODE_EXECPATH")
    if not binary and executable(claude):
        # Claude's native binary selects embedded ripgrep through argv[0].
        binary = claude
    if not binary:
        # Standard optional installation prefixes; no developer-home paths.
        candidates = [os.path.join(prefix, "bin", "rg")
                      for prefix in ("/opt/homebrew", "/usr/local")]
        installed_claude = claude or shutil.which("claude")
        install = os.path.dirname(os.path.realpath(installed_claude)) if installed_claude else None
        if install:
            for platform in ("arm64-darwin", "x64-darwin", "arm64-linux", "x64-linux"):
                candidates.append(os.path.join(install, "vendor", "ripgrep", platform, "rg"))
            candidates.append(os.path.join(install, "vendor", "ripgrep", "rg"))
        binary = next((candidate for candidate in candidates if executable(candidate)), None)
    if not binary:
        # Deliberately broader than rg: hidden and gitignored files count,
        # filters are ignored, VCS directories are pruned, links never followed.
        deadline = time.monotonic() + _GREP_SECONDS
        count, size, directories = 0, 0, [absolute]
        try:
            while directories:
                with os.scandir(directories.pop()) as entries:
                    for entry in entries:
                        if time.monotonic() >= deadline:
                            return "Grep fallback enumeration timed out, so it fails closed"
                        count += 1
                        size += len(os.fsencode(entry.path)) + 1
                        if count > _GREP_FILES:
                            return "Grep fallback enumeration exceeded its file limit, so it fails closed"
                        if size > _GREP_BYTES:
                            return "Grep fallback enumeration exceeded its byte limit, so it fails closed"
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in vcs:
                                directories.append(entry.path)
                        elif entry.is_file(follow_symlinks=False) and secrets.is_secret(entry.path, assume_exists=True):
                            return f"Grep fallback would search a listed secret file ({shown_text(entry.path)})"
            if time.monotonic() >= deadline:
                return "Grep fallback enumeration timed out, so it fails closed"
            return None
        except OSError:
            return "Grep fallback enumeration failed, so it fails closed"
    argv += ["--", absolute]
    try:
        proc = subprocess.Popen(argv, executable=binary, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return "Grep file enumeration could not start, so it fails closed"
    deadline = time.monotonic() + _GREP_SECONDS
    count, size, pending = 0, 0, b""
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return "Grep file enumeration timed out, so it fails closed"
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > _GREP_BYTES:
                    return "Grep file enumeration exceeded its byte limit, so it fails closed"
                entries = (pending + chunk).split(b"\0")
                pending = entries.pop()
                for entry in entries:
                    if time.monotonic() >= deadline:
                        return "Grep file enumeration timed out, so it fails closed"
                    count += 1
                    if count > _GREP_FILES:
                        return "Grep file enumeration exceeded its file limit, so it fails closed"
                    path = os.path.join(cwd, os.fsdecode(entry))
                    if secrets.is_secret(path, assume_exists=True):
                        return f"Grep would search a listed secret file ({shown_text(path)})"
        if pending:
            return "Grep file enumeration returned incomplete output, so it fails closed"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "Grep file enumeration timed out, so it fails closed"
        try:
            status = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            return "Grep file enumeration timed out, so it fails closed"
        if status not in (0, 1):  # rg uses 1 for no files matched
            return "Grep file enumeration failed, so it fails closed"
        return None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()


def main():
    text, stage = None, "payload"
    tool = None
    try:
        # Large Write/Edit payloads need value inspection too. Keep a hard cap
        # (and the launcher's four-second watchdog), above the 2 MiB proof case.
        stream = getattr(sys.stdin, "buffer", None)
        raw_bytes = (stream.read(MAX_INPUT_BYTES + 1) if stream is not None else
                     sys.stdin.read(MAX_INPUT_BYTES + 1).encode("utf-8", errors="surrogatepass"))
        # Only selects recovery advice; this partial envelope is never trusted
        # as policy input. The byte/depth limits apply before JSON decoding.
        if b'"Write"' in raw_bytes[:1024] or b'"Edit"' in raw_bytes[:1024] or b'"MultiEdit"' in raw_bytes[:1024]:
            tool = "Write"
        if len(raw_bytes) > MAX_INPUT_BYTES:
            raise InspectionLimit("payload exceeds inspection limit")
        raw = raw_bytes.decode("utf-8")
        check_json_depth(raw)
        stage = "JSON"
        payload = json.loads(raw)
        stage = "payload"
        if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
            raise ValueError("invalid tool payload")
        tool = payload["tool_name"]
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            raise ValueError("tool_input must be an object")
        stage = "secret values"
        value_reason = input_value_reason(tool_input)
        if value_reason:
            return deny(value_reason, raw, "secret-value", include_reader_hint=False)
        if tool not in ("Bash", "Monitor", "Read", "Grep", "Glob"):
            stage = "secret write"
            return allow_unless_secret_write(payload, raw)
        cwd = payload.get("cwd") or tool_input.get("cwd") or os.getcwd()
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise ValueError("cwd must be an absolute path")
        home = os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~"))
        stage = "secret list"
        import secret_paths
        secrets = secret_paths.load(home)
        # Session folders: the payload names the one transcript this session may
        # read. A sub-agent's payload carries agent_id and agent_type (Claude Code
        # 2.1.353); a main session started with --agent carries agent_type alone,
        # so the exemption needs both.
        secrets.allow_private(payload.get("transcript_path"))
        secrets.private_exempt = secrets.exempt_agent(payload.get("agent_type"), payload.get("agent_id"))
        stage = tool
        if tool == "Glob":
            text = json.dumps(tool_input, sort_keys=True)
            reason = judge_glob(tool_input, cwd, secrets)
            if reason:
                return deny(reason, text, PRIVATE_RULE, include_reader_hint=False)
            print("{}")
            return 0
        if tool in ("Bash", "Monitor"):
            text = tool_input.get("command")
            if not isinstance(text, str):
                raise ValueError("command must be a string")
            reason = judge_bash(text, cwd, secrets, home)
        elif tool == "Read":
            text = tool_input.get("file_path")
            if not isinstance(text, str):
                raise ValueError("file_path must be a string")
            reason = judge_read(text, cwd, secrets)
        else:
            text = json.dumps(tool_input, sort_keys=True)
            reason = judge_grep(tool_input, cwd, secrets, home)
        if reason:
            if type(reason).__name__ == "BulkRead":
                return deny(reason, text, "skill-bulk-read", include_reader_hint=False)
            if PRIVATE_MARK in reason:
                return deny(reason, text, PRIVATE_RULE, include_reader_hint=False)
            return deny(reason, text)
        stage = "secret write"
        return allow_unless_secret_write(payload, raw)
    except BaseException as exc:  # noqa: BLE001 - fail closed, including the policy deadline
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        # Exception text can carry input, so only the fixed InspectionLimit texts are repeated.
        cause = str(exc) if type(exc) is InspectionLimit else type(exc).__name__
        advice = ("Split the content or use a smaller tool call" if tool in ("Write", "Edit", "MultiEdit")
                  else "Split the command or name files literally")
        return deny(f"secret-read-guard could not check this call ({stage}: {cause}), so it fails closed. "
                    + advice, text, "parse-error")


if __name__ == "__main__":
    sys.exit(main())
