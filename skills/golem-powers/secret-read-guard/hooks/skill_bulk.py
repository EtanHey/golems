"""One shell call may not print several whole SKILL.md files.

A tool result over about 30,000 characters reaches the agent as a short
preview, so a call that dumps several large skill files leaves the agent
working without the text it thinks it read. This saves tokens; it guards no
secret, so whenever a reading is unsure the call passes.

secret_shell.py calls note() for every printer command it has already cleared
and reason() once the whole command is judged.
"""
from __future__ import annotations

import os
import re

NAME = "SKILL.md"
LIMIT = 30000
_COUNT_MAX = 4 * 1024 * 1024
RULE = "skill-bulk-read"
WHOLE = frozenset("cat gcat tac nl bat batcat more less".split())
_FILE_OUT = re.compile(r"^1?(>|>>|>\||&>|&>>)$")
_STDOUT = re.compile(r"^/dev/(stdout|stderr|tty|fd/[12])$")

_STDERR_NULL = re.compile(r"(?<![^\s;)}])2>>?[ \t]*/dev/null(?![^\s;)&|])")


class BulkRead(str):
    """A refusal from this rule, so the hook files it under its own rule."""


def reset(ctx):
    ctx.skill_dumps = {}
    ctx.skill_unsure = False


_GROUP_WORDS = frozenset(("{", "}", "do", "done", "then", "fi", "esac"))


def compound_output(ctx, tokens):
    """A group, loop or subshell whose output is piped or redirected as a whole
    (`{ cat a; cat b; } | head`, `for ...; done > out`): its inner commands
    look unredirected, so the reading is unsure."""
    grouped = any((isinstance(t, ctx.operator) and str(t) in ("(", ")"))
                  or (not isinstance(t, ctx.operator) and str(t) in _GROUP_WORDS) for t in tokens)
    if not grouped:
        return False
    return any(isinstance(t, ctx.operator)
               and (str(t) in ("|", "|&")
                    or (_FILE_OUT.match(str(t)) and not _stderr_to_null(ctx, "".join(map(str, tokens[i + 1:i + 2])))))
               for i, t in enumerate(tokens))


def _stderr_to_null(ctx, target):
    """`2>/dev/null` hides errors, not the files. The shared reader drops the 2,
    so read it from the command text: with every plain `2>/dev/null` taken out,
    no other `>` may be left, else the reading stays unsure."""
    rest, count = _STDERR_NULL.subn(" ", getattr(ctx, "raw", None) or "")
    return target == "/dev/null" and count > 0 and ">" not in rest


def _lines(data):
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _head_tail(cmd, args):
    """('lines'|'bytes', N, from_start) or None when unsure."""
    kind, value, start, i = "lines", "10", False, 0
    while i < len(args):
        word = args[i]
        if not isinstance(word, str):
            return None
        if word in ("-n", "-c", "--lines", "--bytes"):
            if i + 1 >= len(args) or not isinstance(args[i + 1], str):
                return None
            kind, value = ("bytes" if word in ("-c", "--bytes") else "lines"), args[i + 1]
            i += 2
            continue
        if word.startswith(("--lines=", "--bytes=")):
            kind, value = ("bytes" if word.startswith("--bytes") else "lines"), word.split("=", 1)[1]
        elif re.fullmatch(r"-[nc].+", word):
            kind, value = ("bytes" if word[1] == "c" else "lines"), word[2:]
        elif re.fullmatch(r"[-+]\d+", word):
            value = word if word.startswith("+") else word[1:]
        elif word == "--":
            pass
        elif word.startswith("-") and len(word) > 1:
            if word not in ("-q", "-v", "--quiet", "--silent", "--verbose"):
                return None  # -f, -r, -F and the rest: unsure
        i += 1
    if cmd.endswith("tail") and value.startswith("+"):
        start, value = True, value[1:]
    if not value.isdigit():
        return None  # head -n -5 and similar: unsure
    return kind, int(value), start


def _sed(args):
    """(last line printed, separate) for `sed -n 'p'` / `sed -n '1,Np'`, else None."""
    quiet, separate, program, i = False, False, None, 0
    while i < len(args):
        word = args[i]
        if not isinstance(word, str):
            return None
        if word in ("-n", "--quiet", "--silent"):
            quiet = True
        elif word in ("-s", "--separate"):
            separate = True
        elif word in ("-e", "--expression"):
            if program is not None or i + 1 >= len(args):
                return None
            program = args[i + 1]
            i += 1
        elif re.fullmatch(r"-[nEsr]+", word):
            quiet = quiet or "n" in word
            separate = separate or "s" in word
        elif word.startswith("-"):
            return None  # -i writes in place, -f reads a script: not a dump
        elif program is None:
            program = word
        i += 1
    if not quiet or not isinstance(program, str):
        return None
    match = re.fullmatch(r"\s*(?:(1)\s*,\s*(\d+|\$)\s*)?p\s*;?\s*", program)
    if not match:
        return None
    end = match.group(2)
    return (None if end in (None, "$") else int(end)), separate


def _output_shown(ctx, redirects, depth):
    """True only when stdout reaches the tool result for sure."""
    if depth or getattr(ctx, "skill_piped", False) or getattr(ctx, "skill_unsure", False):
        return False
    for op, target in redirects:
        if _FILE_OUT.match(str(op)) and not (_STDOUT.match(str(target)) or _stderr_to_null(ctx, str(target))):
            return False
    return True


def note(ctx, cmd, args, files, paths_of, redirects, depth):
    """Record the SKILL.md files this printer prints whole."""
    if not hasattr(ctx, "skill_dumps") or not _output_shown(ctx, redirects, depth):
        return
    if cmd in ("bat", "batcat") and any(isinstance(a, str) and a.startswith(("-r", "--line-range")) for a in args):
        return
    real, others = [], False
    for word in files:
        for path in paths_of(word) or []:
            if os.path.basename(path) == NAME and os.path.isfile(path):
                real.append(os.path.realpath(path))
            elif os.path.isfile(path):
                others = True
    if not real:
        return
    if cmd in WHOLE:
        whole = real
    elif cmd in ("head", "ghead", "tail", "gtail"):
        shape = _head_tail(cmd, args)
        if shape is None:
            return
        kind, count, from_start = shape
        whole = real if from_start and count <= 1 else []
        for path in () if from_start else real:
            size = _size(path) if kind == "bytes" else _line_count(path)
            if size is not None and size <= count:
                whole.append(path)
    elif cmd in ("sed", "gsed"):
        shape = _sed(args)
        if shape is None:
            return
        end, separate = shape
        if others and end is not None and not separate:
            return  # one line range runs over all inputs, and not all are known
        whole, used = (real if end is None else []), 0
        for path in () if end is None else real:
            lines = _line_count(path)
            if lines is None:
                return
            used = lines if separate else used + lines
            if used <= end:
                whole.append(path)
    else:
        return
    for path in whole:
        try:
            ctx.skill_dumps[path] = os.path.getsize(path)
        except OSError:
            pass


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def _line_count(path):
    """Lines of the whole file, or None when it can't be read or is too large to count here."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(_COUNT_MAX + 1)
    except OSError:
        return None
    return None if len(data) > _COUNT_MAX else _lines(data)


def reason(ctx):
    dumps = getattr(ctx, "skill_dumps", None) or {}
    total = sum(dumps.values())
    if len(dumps) < 2 or total <= LIMIT:
        return None
    names = ", ".join(os.path.basename(os.path.dirname(path)) + "/" + NAME for path in dumps)
    return BulkRead(
        f"it would print {len(dumps)} whole {NAME} files in one call ({total} bytes: {names}). "
        f"A tool result over {LIMIT:,} characters arrives cut to a short preview, so most of these rules would "
        "never reach you. Read one file per call with the Read tool (Codex: one file per call, in line ranges "
        f"such as sed -n '1,200p' <file>), and only the section your brief names")
