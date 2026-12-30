#!/usr/bin/env python3
"""Codex transport for existing policy gates; no command-classification policy."""
import os
import sys

# AIDEV-NOTE: no hook dir is ever FIRST on sys.path, even when this file runs
# without the launcher: the stdlib must win over anything planted beside it.
_HOOK_DIR = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HOOK_DIR] + [_HOOK_DIR]

import importlib.util
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import re
import runpy
from pathlib import Path
import subprocess
import signal
import shlex
import stat
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
# Policy children get the Claude launcher's import hardening (-I -B, runpy
# preload, hook dir last). Its fail-open exit 0 + stderr is a denial here.
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ISOLATED = ("-I", "-B")
TARGETS = {
    "m1-window-gate": "skills/golem-powers/m1-window-gate/hooks/m1-window-pretooluse.py",
    "heredoc-guard": "skills/golem-powers/heredoc-guard/hooks/heredoc-guard-pretooluse.py",
    "secret-read-guard": "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py",
    "tmp-block": "skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py",
    "git-guardian": "skills/golem-powers/git-guardian/hooks/pre_tool_use.py",
    "human-confirm": "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py",
}
# The human-confirm entry runs it for Bash; the merge-gate entry for T3's merge tool.
MERGE_GATE = "hooks/merge-gate.py"
# merge-gate's own T3_MERGE spelling. Codex names an MCP tool mcp__<server>__<tool>,
# with a server name's hyphens turned into underscores (0.180: mcp__t3_code__...).
T3_MERGE_TOOL = re.compile(r"^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge$")
MERGE_INPUT_REASON = (
    "Blocked: the merge check could not read this pull_request_merge call, and a merge it "
    "cannot read is never let through. Give repository, number and expectedHeadSha as plain values."
)
FAILURE = "Blocked: a golems safety check couldn't run."
REPAIR_REASON = FAILURE + " It could not start. Ask the lead to reinstall the hooks."
CRASH_REASON = FAILURE + " It crashed. Report this to the lead."
NO_ANSWER_REASON = FAILURE + " It gave no answer. Report this to the lead."
CWD_REASON = FAILURE + " Use an absolute working directory that exists."
UNATTENDED_REASON = (
    "Blocked: this command needs a person's approval and this session runs unattended. "
    "Avoid forced deletes (no rm -f/-rf; delete one named file at a time, or leave "
    "scratch and list it), or report the command to your lead."
)


def permission_denial():
    # Deliberately independent of stdin: even malformed approval input denies.
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
            "decision": {"behavior": "deny", "message": UNATTENDED_REASON}}}

BUDGET_SECONDS = 7
TIMEOUT_REASON = (FAILURE + " It ran out of time. Please run the same call once more. "
                  "If it still times out, split the patch or retry a smaller tool call.")
SIZE_REASON = "BLOCKED: input too large to check. Please split the patch or retry a smaller tool call."
PATCH_TRANSPORT_REASON = (
    "BLOCKED: shell-wrapped apply_patch requires a single literal patch with "
    "a resolvable cwd; use the native apply_patch tool."
)


class InputTooLarge(ValueError):
    """A fixed input limit will not improve on retry."""


class PatchTransportRefusal(ValueError):
    """Unsupported shell patch input, rather than a broken policy adapter."""


def denial(reason=CRASH_REASON):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
            "permissionDecision": "deny", "permissionDecisionReason": reason}}


def gate_result(proc):
    # Codex ignores stdout JSON at exit 2. Consume the Claude result ourselves
    # and emit a supported exit-0 decision, preserving deliberate policy reasons.
    if proc.returncode in (124, -signal.SIGALRM):
        return denial(TIMEOUT_REASON)
    if proc.returncode not in (0, 2) or proc.stderr:
        if proc.stderr.startswith("golems-fail-open: hook missing:"):
            return denial(REPAIR_REASON)
        raise ValueError("gate failed")
    if not proc.stdout.strip():
        return denial(NO_ANSWER_REASON)
    value = json.loads(proc.stdout)
    if not isinstance(value, dict):
        raise ValueError("invalid gate output")
    specific = value.get("hookSpecificOutput", {})
    if not isinstance(specific, dict):
        raise ValueError("invalid gate output")
    if any(k in value for k in ("continue", "stopReason", "suppressOutput")):
        raise ValueError("unsupported gate output")
    is_deny = value.get("decision") == "block" or specific.get("permissionDecision") == "deny"
    if is_deny:
        reason = specific.get("permissionDecisionReason") or value.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("missing denial reason")
        return denial(reason)
    if proc.returncode != 0 or value.get("decision") is not None or specific.get("permissionDecision") is not None:
        raise ValueError("inconsistent gate decision")
    # Only the existing empty allow / advisory protocol is accepted.
    if set(value) - {"hookSpecificOutput", "systemMessage"} or set(specific) - {"hookEventName", "additionalContext"}:
        raise ValueError("unknown gate output")
    if "systemMessage" in value and not isinstance(value["systemMessage"], str):
        raise ValueError("invalid system message")
    if specific and (specific.get("hookEventName") != "PreToolUse"
                     or not isinstance(specific.get("additionalContext"), str)):
        raise ValueError("invalid advisory")
    return value


def load_parser(relative, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    output, errors = StringIO(), StringIO()
    with redirect_stdout(output), redirect_stderr(errors):
        spec.loader.exec_module(module)
    if output.getvalue() or errors.getvalue():
        raise ValueError("parser emitted unexpected output")
    return module


def desynced_patch_head(command):
    """Refuse a complete trailing patch heredoc despite lost command positions."""
    lines = command.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) < 4:
        return False
    delimiter_line = lines[-1].lstrip("\t").rstrip("\r")
    end = len(lines) - 2
    while end >= 0 and not lines[end].strip():
        end -= 1
    # Codex's lenient parser also unwraps a literal EOF heredoc in the body.
    wrapped = (end > 0 and lines[end].rstrip().endswith("EOF")
               and lines[end - 1].strip() == "*** End Patch")
    if wrapped:
        end -= 1
    if end < 0 or lines[end].strip() != "*** End Patch":
        return False
    name = re.search(r"\bapply_?patch\b", command)
    if not name:
        return False
    # Match the intercepted body shape, not assignment or prefix grammar.
    # The caller enforces the shared 32 KiB limit; candidate count also bounds
    # delimiter decoding when quoted data contains many apparent operators.
    offset, previous, checked = 0, None, 0
    for index, line in enumerate(lines[:end]):
        start = line.strip() == "*** Begin Patch"
        if wrapped:
            start = (line.lstrip().rstrip("\r") in ("<<EOF", "<<'EOF'", '<<"EOF"')
                     and lines[index + 1].strip() == "*** Begin Patch")
        if start and previous is not None:
            head_offset, head = previous
            for op in re.finditer(r"(?<!<)<<-?(?!<)[ \t]*", head):
                if name.start() >= head_offset + op.start():
                    continue
                checked += 1
                if checked > 64:
                    raise InputTooLarge("heredoc scan budget exceeded")
                raw = head[op.end():]
                # ANSI-C delimiter spelling is also recognized conservatively.
                if raw.startswith("$'"):
                    raw = raw[1:]
                lexer = shlex.shlex(raw, posix=True)
                lexer.whitespace_split = True
                lexer.commenters = ""
                try:
                    delimiter = lexer.get_token()
                except ValueError:
                    continue
                if (delimiter and delimiter_line.startswith(delimiter)
                        and not delimiter_line[len(delimiter):].strip(" \t\r")):
                    return True
        if line.strip():
            previous = (offset, line)
        offset += len(line) + 1
    return False


def transport_inputs(payload):
    command = payload["tool_input"]["command"]
    raw_names = re.findall(r"\bapply_?patch\b", command)
    if payload["tool_name"] != "Bash" or (not raw_names and "*** Begin Patch" not in command):
        return [payload]
    parser = load_parser("skills/golem-powers/_shared/shell_parse.py", "codex_shell_parser")
    if parser.policy_command_size_reason(command):
        raise InputTooLarge("command size budget exceeded")
    tokens, positions, _, _ = parser._parse_bash(command)
    names = [token for i, token in enumerate(tokens)
             if positions[i] and token in ("apply_patch", "applypatch")]
    if not names:
        if desynced_patch_head(command):
            raise PatchTransportRefusal("unresolved patch command position")
        return [payload]
    # Codex intercepts shell heredocs after the Bash hook, without firing an
    # apply_patch hook. Decode transport only; both policies remain unchanged.
    if len(names) != 1 or command.count("*** Begin Patch") != 1 or command.count("*** End Patch") != 1:
        raise PatchTransportRefusal("ambiguous patch transport")
    cwd = payload["tool_input"]["cwd"]
    changes = [i for i, token in enumerate(tokens)
               if positions[i] and token in ("cd", "pushd", "popd", "chdir")]
    if changes:
        if changes != [0] or tokens[0] != "cd" or len(tokens) < 5 or tokens[2:4] != ["&", "&"]:
            raise PatchTransportRefusal("ambiguous patch cwd")
        target = tokens[1]
        # Codex's intercepted cd target is literal, not shell-expanded. Refuse
        # dynamic or escaped spellings instead of guessing another directory.
        prefix = command.split("&&", 1)[0]
        if not re.fullmatch(r"\s*cd[ \t]+(?:'[^'\n]+'|\"[^\"\n]+\"|[^\s;&|<>\"'()]+)[ \t]*", prefix):
            raise PatchTransportRefusal("ambiguous cd prefix")
        if target.startswith("-") or any(c in prefix for c in "$`\\~*?{["):
            raise PatchTransportRefusal("unresolved patch cwd")
        cwd = os.path.realpath(os.path.join(cwd, target))
        if not os.path.isdir(cwd):
            raise PatchTransportRefusal("invalid patch cwd")
    begin = command.index("*** Begin Patch")
    end = command.index("*** End Patch") + len("*** End Patch")
    prefix = command[:begin]
    # A heredoc body is literal in Codex's interceptor. Quoted multiline
    # arguments (here-string / printf pipe) use the existing shell tokenizer.
    head = prefix.rsplit("&&", 1)[-1] if changes else prefix
    heredoc = re.fullmatch(
        r"\s*apply_?patch[ \t]+<<-?[ \t]*(?P<quote>['\"]?)"
        r"(?P<delimiter>[A-Za-z_][A-Za-z0-9_]*)(?P=quote)[ \t]*\n[^\S\n]*", head)
    if heredoc:
        tail = command[end:]
        if not re.fullmatch(r"[ \t\r]*\n" + re.escape(heredoc["delimiter"]) + r"[ \t]*(?:\n\s*)?", tail):
            raise PatchTransportRefusal("ambiguous heredoc suffix")
        patch = command[begin:end]
    else:
        words = parser._shell_tokens(command)
        words = words[4:] if changes else words
        bodies = [token for token in words
                  if token.startswith("*** Begin Patch\n") and token.rstrip().endswith("*** End Patch")]
        if len(bodies) != 1 or any(c in bodies[0] for c in "$`\\"):
            raise PatchTransportRefusal("unresolved patch body")
        here_string = words == [names[0], "<<<", bodies[0]]
        printf_pipe = (len(words) == 5 and words[0] == "printf"
                       and words[1] in ("%s", "%s\\n", "%sn")
                       and words[2:] == [bodies[0], "|", names[0]])
        if not here_string and not printf_pipe:
            raise PatchTransportRefusal("ambiguous patch producer")
        patch = bodies[0].rstrip()
    lines = patch.split("\n")
    if len(lines) < 3 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        raise PatchTransportRefusal("invalid patch body")
    synthetic = {**payload, "tool_name": "apply_patch", "cwd": cwd,
                 "tool_input": {"command": patch, "cwd": cwd}}
    return [payload, synthetic]


def guardian_inputs(payload, *, native=True):
    if payload["tool_name"] != "apply_patch":
        return [payload]
    # Reuse tmp-block's existing patch header parser; project writes into the
    # guardian's existing Write path instead of inventing a second file policy.
    module = load_parser("skills/golem-powers/tmp-block/hooks/tmp_block_impl/tool_targets.py", "codex_patch_targets")
    command = payload["tool_input"]["command"]
    # Deleting a sensitive file is also a guardian file operation. tmp-block
    # still receives the original envelope and retains its delete allowance.
    command = re.sub(r"(?m)^([^\S\n]*\*\*\*[^\S\n]+)Delete File:", r"\1Update File:", command)
    paths = list(dict.fromkeys(m.group(2) for m in module._APPLY_PATCH_TARGET_RE.finditer(command)))
    if len(paths) > 64:
        raise InputTooLarge("patch budget exceeded")
    # A projected Write loses the distinction between updating and removing a
    # file. Keep it for each target, including both ends of moves and repeats.
    updates = {}
    for section in _patch_files(payload["tool_input"]["command"]):
        path, move = section["path"], section["move"]
        updates[path] = (updates.get(path, native) and section["op"] == "Update" and move is None
                         and not section["invalid"])
        if move:
            updates[move] = False
    # Codex names files relative to the patch's folder; the guardian's update exception needs the whole path.
    return [{**payload, "tool_name": "Write", "tool_input": {
        "file_path": os.path.join(payload["cwd"], p) if updates.get(p) else p,
        "patch_update": updates.get(p, False)}} for p in paths]


_PATCH_FILE = re.compile(r"\*\*\*[^\S\n]+(Add|Update|Delete) File:[^\S\n]*(.+?)[^\S\n]*")
_PATCH_MOVE = re.compile(r"\*\*\*[^\S\n]+Move to:[^\S\n]*(.+?)[^\S\n]*")
CONFIG_PATCH_REASON = (
    "BLOCKED: a patch must apply exactly to the current files (git config is "
    "judged on its real result); re-read them and send an exact patch."
)
_CONFIG_BYTES = 8 * 1024 * 1024


class ConfigPatchRefusal(ValueError):
    """A patch whose real, in-order result cannot be computed exactly."""


def _patch_files(text):
    """The patch's file sections, parsed the way Codex's apply_patch parses them."""
    files = []
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        marker = line.strip()
        header = _PATCH_FILE.fullmatch(marker)
        if header:
            files.append({"op": header.group(1), "path": header.group(2), "added": [], "move": None,
                          "chunks": [], "invalid": False})
            continue
        if not files or marker in ("*** Begin Patch", "*** End Patch"):
            continue
        f = files[-1]
        if f["op"] == "Add":
            if line.startswith("+"):
                f["added"].append(line[1:])
            continue
        if f["op"] != "Update":
            continue
        move = _PATCH_MOVE.fullmatch(marker)
        chunk = f["chunks"][-1] if f["chunks"] else None
        if move and not f["chunks"] and f["move"] is None:
            f["move"] = move.group(1)
        elif marker == "@@" or marker.startswith("@@ "):
            f["chunks"].append({"ctx": marker[3:] if marker != "@@" else None, "old": [], "new": [], "eof": False})
        elif marker == "*** End of File" and chunk:
            chunk["eof"] = True
        elif line == "" or line[0] in " +-":
            if chunk is None:
                chunk = {"ctx": None, "old": [], "new": [], "eof": False}
                f["chunks"].append(chunk)
            kind, body = (" ", "") if line == "" else (line[0], line[1:])
            if kind != "+":
                chunk["old"].append(body)
            if kind != "-":
                chunk["new"].append(body)
            f["added"].extend([body] if kind == "+" else [])
        else:
            f["invalid"] = True
    return files


_PUNCTUATION = {**{c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"},
                **{c: "'" for c in "\u2018\u2019\u201a\u201b"}, **{c: '"' for c in "\u201c\u201d\u201e\u201f"},
                **{c: " " for c in "\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"}}


def _normalise(line):
    return "".join(_PUNCTUATION.get(c, c) for c in line.strip())


_PASSES = (lambda line: line, str.rstrip, str.strip, _normalise)


def _seek(lines, pattern, start, eof):
    """Codex 0.160's seek_sequence: exact, then trim_end, then trim, then unicode
    punctuation normalised, each over the same window (#698 R1 FP-1)."""
    if not pattern:
        return start
    if len(pattern) > len(lines):
        return None
    begin = len(lines) - len(pattern) if eof else start
    for key in _PASSES:
        want = [key(p) for p in pattern]
        for i in range(begin, len(lines) - len(pattern) + 1):
            if [key(line) for line in lines[i:i + len(pattern)]] == want:
                return i
    return None


def _apply_chunks(text, chunks):
    """The real post-patch text (Codex's compute/apply_replacements), or None."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    replacements, index = [], 0
    for chunk in chunks:
        if chunk["ctx"] is not None:
            found = _seek(lines, [chunk["ctx"]], index, False)
            if found is None:
                return None
            index = found + 1
        if not chunk["old"]:
            replacements.append((len(lines) - 1 if lines and lines[-1] == "" else len(lines), 0, chunk["new"]))
            continue
        pattern, new = chunk["old"], chunk["new"]
        found = _seek(lines, pattern, index, chunk["eof"])
        if found is None and pattern[-1] == "":
            pattern = pattern[:-1]
            new = new[:-1] if new and new[-1] == "" else new
            found = _seek(lines, pattern, index, chunk["eof"])
        if found is None:
            return None
        replacements.append((found, len(pattern), new))
        index = found + len(pattern)
    for start, length, new in sorted(replacements, key=lambda r: r[0], reverse=True):
        lines[start:start + length] = new
    if not lines or lines[-1] != "":
        lines.append("")
    return "\n".join(lines)


def _read_text(path, limit):
    """File text; None if missing/unreadable; `...` (Ellipsis) if over the limit."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        return None
    return ... if len(data) > limit else data.decode("utf-8", errors="replace")


def confirm_inputs(payload):
    """Project an apply_patch onto the Write shapes human-confirm already judges.

    The gate would read a raw patch's text as a shell command, so a patch never
    reaches it as such. Codex applies a patch's sections IN ORDER, each reading
    what the previous one wrote (#693 R2-F1), so the whole patch is replayed over
    a virtual file map keyed by canonical path (`.git/../.git/config`, `./.git/
    config` and the absolute path are one key): Add sets content, Delete removes
    it, Update applies its chunks with Codex's own four seek passes (#698 R1),
    and Move writes the destination and removes the source. Every touched path is
    then judged ONCE: a git config file on its final content, anything else by
    path. An ordinary file whose chunks no pass can place gets UNKNOWN content
    and is never denied for it; a git config file, or UNKNOWN content reaching
    one, denies (as does a section Codex itself would fail: a missing file or
    an unparseable section)."""
    if payload["tool_name"] != "apply_patch":
        return [payload]
    cwd = payload["cwd"]
    files = _patch_files(payload["tool_input"]["command"])
    if len(files) > 64:
        raise InputTooLarge("patch budget exceeded")
    canon = lambda p: os.path.realpath(os.path.normpath(os.path.join(cwd, p)))
    config = load_parser("skills/golem-powers/human-confirm-gate/hooks/git_config.py", "codex_confirm_git_config")
    guarded = lambda path: config._config_file(path, cwd)
    virtual, order, unknown = {}, [], object()

    def read(path, deleting):
        if path in virtual:
            return virtual[path]
        if deleting:
            # A delete needs a readable source but never consumes its text.
            try:
                with open(path, "rb") as stream:
                    info = os.fstat(stream.fileno())
            except OSError:
                raise ConfigPatchRefusal("patch section targets a missing file")
            if stat.S_ISREG(info.st_mode):
                if guarded(path) and info.st_size > _CONFIG_BYTES:
                    raise ConfigPatchRefusal("git config file too large to judge")
                return unknown
        text = _read_text(path, _CONFIG_BYTES if guarded(path) else 64 * _CONFIG_BYTES)
        if text is ...:
            if guarded(path):
                raise ConfigPatchRefusal("git config file too large to judge")
            return unknown
        if text is None:
            raise ConfigPatchRefusal("patch section targets a missing file")
        return text

    def put(path, content):
        if content is unknown and guarded(path):
            raise ConfigPatchRefusal("git config content cannot be computed")
        virtual[path] = content
        if path not in order:
            order.append(path)

    for f in files:
        source = canon(f["path"])
        if f["op"] == "Add":
            put(source, "".join(t + "\n" for t in f["added"]))
            continue
        current = read(source, f["op"] == "Delete")
        if current is None:
            raise ConfigPatchRefusal("patch section targets a deleted file")
        if f["op"] == "Delete":
            put(source, None)
            continue
        if f["invalid"] or (not f["chunks"] and not f["move"]):
            raise ConfigPatchRefusal("unparseable patch section")
        result = current
        if f["chunks"] and current is not unknown:
            result = _apply_chunks(current, f["chunks"])
            if result is None:
                result = unknown  # Codex itself would fail; the content is not trusted either way
        if f["move"]:
            put(source, None)
            put(canon(f["move"]), result)
        else:
            put(source, result)
    items = []
    for path in order:
        content = virtual[path]
        judged = content if isinstance(content, str) and guarded(path) else ""
        items.append({**payload, "tool_name": "Write", "tool_input": {"file_path": path, "content": judged}})
    return items


def guardian_batch():
    """Amortize imports, retaining the existing entry point for every write."""
    raw = sys.stdin.read(1024 * 1024 + 1)
    items = json.loads(raw)
    if len(raw) > 1024 * 1024 or not isinstance(items, list) or not 1 <= len(items) <= 64:
        raise ValueError("invalid policy batch")
    os.environ.pop("GIT_GUARDIAN_LIB", None)
    gate = load_parser(TARGETS["git-guardian"], "codex_guardian")
    result = {}
    for item in items:
        if (not isinstance(item, dict) or item.get("tool_name") != "Write"
                or not isinstance(item.get("cwd"), str)
                or not os.path.samefile(item["cwd"], ".")):
            raise ValueError("invalid batch item")
        ti = item.get("tool_input")
        if not isinstance(ti, dict) or not isinstance(ti.get("file_path"), str):
            raise ValueError("invalid batch target")
        output, errors = StringIO(), StringIO()
        original_stdin = sys.stdin
        try:
            sys.stdin = StringIO(json.dumps(item))
            with redirect_stdout(output), redirect_stderr(errors):
                try:
                    gate.main()
                except SystemExit as exc:
                    code = exc.code
                else:
                    raise ValueError("gate did not exit")
        finally:
            sys.stdin = original_stdin
        result = gate_result(subprocess.CompletedProcess([], code, output.getvalue(), errors.getvalue()))
        if result.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
            break
    return result


def patch_write_denial(items):
    """secret-read-guard's value scan and secret-in-repo write check for a patch.

    Codex registers secret-read-guard on Bash only, and a new codex_hosts entry
    needs the owner's trust on each Mac, so a patch reaches the guard through
    tmp-block, which is registered on apply_patch. It runs here, in the adapter
    process, once per patch: no extra Python start per call
    (test_patch_policy_process_count_is_bounded).
    """
    patch = next((item for item in items if item["tool_name"] == "apply_patch"), None)
    if patch is None:
        return None
    raw = json.dumps(patch)
    module = load_parser(TARGETS["secret-read-guard"], "codex_patch_write")
    values = load_parser("skills/golem-powers/_shared/secret_values.py", "codex_patch_value_kinds")
    output = StringIO()
    with redirect_stdout(output):
        reason = values.input_value_reason(patch["tool_input"])
        if reason:
            module.deny(reason, raw, "secret-value", include_reader_hint=False)
        else:
            module.allow_unless_secret_write(patch, raw)
    result = json.loads(output.getvalue())
    return result if result.get("hookSpecificOutput", {}).get("permissionDecision") == "deny" else None


def needs_merge_check(command, started):
    # Use the gate's own screen, reading the script just as the launcher does.
    output, errors = StringIO(), StringIO()
    previous = sys.path[:]
    try:
        with redirect_stdout(output), redirect_stderr(errors):
            gate = runpy.run_path(str(ROOT / MERGE_GATE))
    finally:
        sys.path[:] = previous
    if output.getvalue() or errors.getvalue() or not callable(gate.get("main")):
        raise ValueError("invalid merge gate")
    candidate = gate["MERGEISH"].search(command)
    if time.monotonic() - started >= BUDGET_SECONDS - 1:
        raise TimeoutError("gate budget exceeded")
    return candidate


def t3_merge(raw, started):
    """T3's pull_request_merge, for the merge-gate entry only. --static: like Bash merges
    through human-confirm, a merge into the default branch needs the fresh green receipt
    an earlier merge-preflight call left; this never runs preflight itself."""
    if len(raw) > 1024 * 1024:  # a complete event can end inside the limit, junk after it
        raise ValueError("payload budget exceeded")
    p = json.loads(raw)
    if not T3_MERGE_TOOL.match(str(p.get("tool_name"))):  # not an object: .get raises, refused
        raise ValueError("invalid tool")
    cwd = p.get("cwd")
    if not isinstance(p.get("tool_input"), dict) or not isinstance(cwd, str) or not os.path.isabs(cwd):
        return denial(MERGE_INPUT_REASON)
    if not os.path.isdir(cwd):
        return denial("Blocked: the working directory doesn't exist, so the merge check cannot run there. "
                      "Use an existing working directory, then retry the merge.")
    command = [sys.executable, *ISOLATED, str(LAUNCHER), str(ROOT / MERGE_GATE), "--static"]
    return run_child(command, p, cwd, os.environ.copy(), started)


def native_patch_heredoc(payload, started):
    # The native branch never reads shell syntax. Run the short entry point
    # here so the launcher, expanded JSON size limit and error handling stay live.
    import runpy
    saved = sys.argv, sys.stdin, sys.path[:]
    output, errors = StringIO(), StringIO()
    try:
        sys.argv = [str(LAUNCHER), str(ROOT / TARGETS["heredoc-guard"])]
        sys.stdin = StringIO(json.dumps(payload))
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                runpy.run_path(str(LAUNCHER), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
            else:
                raise ValueError("launcher did not exit")
    finally:
        sys.argv, sys.stdin, sys.path[:] = saved
    if time.monotonic() - started >= BUDGET_SECONDS - 1:
        raise TimeoutError("gate budget exceeded")
    return gate_result(subprocess.CompletedProcess([], code, output.getvalue(), errors.getvalue()))


def evaluate():
    started = time.monotonic()
    args = sys.argv[1:]
    gate = args[0] if args else None
    if gate == "merge-gate" and not args[1:]:
        return t3_merge(sys.stdin.read(1024 * 1024 + 1), started)
    if gate not in TARGETS:
        raise ValueError("unknown gate")
    mode = args[1:]
    if mode and (gate != "m1-window-gate" or mode != ["--mode", "seat"]):
        raise ValueError("invalid gate mode")
    raw = sys.stdin.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("payload budget exceeded")
    p = json.loads(raw)
    if not isinstance(p, dict) or p.get("tool_name") not in ("Bash", "apply_patch"):
        raise ValueError("invalid tool")
    ti = p.get("tool_input")
    if not isinstance(ti, dict) or not isinstance(ti.get("command"), str):
        raise ValueError("invalid command")
    if gate == "secret-read-guard":
        # Classify the original envelope before replacing tool_input.cwd or
        # inspecting the filesystem. The later child still judges read paths.
        values = load_parser("skills/golem-powers/_shared/secret_values.py", "codex_value_kinds")
        value_reason = values.input_value_reason(ti)
        if value_reason:
            gate_module = load_parser(TARGETS[gate], "codex_value_denial")
            output = StringIO()
            with redirect_stdout(output):
                gate_module.deny(value_reason, raw, "secret-value", include_reader_hint=False)
            return json.loads(output.getvalue())
    cwd = p.get("cwd", os.getcwd())
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return denial(CWD_REASON)
    try:
        cwd_stat = os.stat(cwd)
    except NotADirectoryError:
        return denial(CWD_REASON)
    except FileNotFoundError:
        return denial(
            "Blocked: the working directory doesn't exist. "
            "Create it from an existing directory (mkdir -p) or use an existing "
            "working directory, then retry."
        )
    if not stat.S_ISDIR(cwd_stat.st_mode):
        return denial(CWD_REASON)
    # Native Codex Bash omits workdir from tool_input; tmp-block's patch path
    # resolver expects cwd there. Both child processes also start in that cwd.
    p = {**p, "cwd": cwd, "tool_input": {**ti, "cwd": cwd}}
    if gate == "heredoc-guard" and p["tool_name"] == "apply_patch" and os.access(cwd, os.X_OK):
        return native_patch_heredoc(p, started)
    env = os.environ.copy()
    # Preserve existing policy environment semantics, including the worker
    # exemption. Only the library source is fixed to hooks-live.
    env.pop("GIT_GUARDIAN_LIB", None)
    result = {}
    # The heredoc policy judges shell expansion before Codex patch projection.
    # secret-read-guard scans Bash input values and judges reads directly,
    # including literal patch text carried by a Bash command. The shared
    # secret_values module runs inside that gate, before its path checks.
    items = [p] if gate in ("m1-window-gate", "heredoc-guard", "secret-read-guard") else transport_inputs(p)
    if gate == "human-confirm":
        items = [projected for item in items for projected in confirm_inputs(item)]
        # A wrapped patch can have a Bash check first, in a different cwd.
        # Only its projected writes share a process and common metadata.
        writes = [item for item in items if item["tool_name"] == "Write"]
        if len(writes) > 1:
            items = items[:-len(writes)] + [{**writes[0], "tool_input": [w["tool_input"] for w in writes]}]
    if gate == "tmp-block":
        refused = patch_write_denial(items)
        if refused:
            return refused
    for item in items:
        command = [sys.executable, *ISOLATED, str(LAUNCHER), str(ROOT / TARGETS[gate]), *mode]
        data = item
        if gate == "human-confirm" and item["tool_name"] == "Write" and isinstance(item["tool_input"], list):
            command.append("--write-batch")
        if gate == "git-guardian" and item["tool_name"] == "apply_patch":
            data = guardian_inputs(item, native=item is p)
            if not data:
                continue
            command = [sys.executable, *ISOLATED, str(Path(__file__).resolve()), "--guardian-batch"]
        result = run_child(command, data, item["cwd"], env, started)
        if result.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
            return result
    if gate == "human-confirm" and p["tool_name"] == "Bash" and needs_merge_check(ti["command"], started):
        # Codex reaches merge-gate through this already-registered Bash entry, so
        # hooks.json gains no entry and needs no new owner trust step. --static:
        # preflight takes longer than the 10 s Codex hook (12-17 s on a ready
        # golems PR), so instead of running it, a merge into the default branch
        # needs the fresh green receipt a preflight run in an earlier call left
        # (see hooks/merge-gate.py). T3's merge tool comes in through the
        # merge-gate entry instead (t3_merge).
        command = [sys.executable, *ISOLATED, str(LAUNCHER), str(ROOT / MERGE_GATE), "--static"]
        result = run_child(command, p, p["cwd"], env, started) or result  # an empty allow keeps an advisory
    return result


def run_child(command, data, cwd, env, started):
    # Leave a cleanup margin: simultaneous child/global deadlines can throw
    # SIGALRM inside Popen.__del__, leaking an unraisable traceback to stderr.
    remaining = BUDGET_SECONDS - 1 - (time.monotonic() - started)
    if remaining <= 0:
        raise TimeoutError("gate budget exceeded")
    if not os.path.isfile(command[3]):
        return denial(REPAIR_REASON)
    proc = subprocess.Popen(command,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=cwd, env=env, start_new_session=True)
    try:
        stdout, stderr = proc.communicate(json.dumps(data), timeout=remaining)
    finally:
        # A broken gate must not leave descendants executing after denial.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    return gate_result(subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr))


if __name__ == "__main__":
    if sys.argv[1:] == ["secret-result-guard"]:
        # PostToolUse has a different fail-open contract and a 4 MiB prefix
        # budget. Do not send it through evaluate()/gate_result(): those are
        # fail-closed PreToolUse adapters limited to Bash and apply_patch.
        result_hook = load_parser(
            "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-posttooluse.py",
            "codex_mcp_result")
        sys.exit(result_hook.main())
    if sys.argv[1:2] == ["permission-request"]:
        print(json.dumps(permission_denial(), separators=(",", ":")))
        sys.exit(0)

    def timeout(_signum, _frame):
        raise TimeoutError("adapter budget exceeded")

    signal.signal(signal.SIGALRM, timeout)
    signal.setitimer(signal.ITIMER_REAL, BUDGET_SECONDS)
    try:
        result = guardian_batch() if sys.argv[1:] == ["--guardian-batch"] else evaluate()
    except InputTooLarge:
        result = denial(SIZE_REASON)
    except (TimeoutError, subprocess.TimeoutExpired):
        result = denial(TIMEOUT_REASON)
    except (FileNotFoundError, ImportError, SyntaxError):
        result = denial(REPAIR_REASON)
    except PatchTransportRefusal:
        result = denial(PATCH_TRANSPORT_REASON)
    except ConfigPatchRefusal:
        result = denial(CONFIG_PATCH_REASON)
    except BaseException:
        result = denial()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    print(json.dumps(result, separators=(",", ":")))
