"""Quoted and inert-body masks for shell source."""

from __future__ import annotations

import re
from .quotes import ansi_c_quote, ansi_c_opens_at


def _blank_quoted(line):
    """Length-preserving copy of `line` with quoted contents blanked, so regex
    scans don't fire on text inside string literals (spans still line up)."""
    out = []
    in_quote = None
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_quote is None and ansi_c_opens_at(line, i):
            _value, end = ansi_c_quote(line, i)
            # Keep the opener visible: heredoc-start regexes must stop their
            # whitespace scan before this quoted delimiter, not at EOF.
            out.append("$'" + ' ' * (end - i - 2))
            i = end
            continue
        if in_quote is None and c == '\\' and i + 1 < n:
            out.append(line[i:i + 2])
            i += 2
            continue
        if in_quote is not None:
            if in_quote == '"' and c == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if c == in_quote:
                in_quote = None
                out.append(c)
            else:
                out.append(" ")
            i += 1
            continue
        if c in "\"'":
            in_quote = c
        out.append(c)
        i += 1
    return "".join(out)


def _mask_quoted_operator_words(command):
    """Keep quoted shell operators from becoming redirect/separator tokens."""
    def mask_ansi(match):
        if not ansi_c_opens_at(command, match.start()):
            return match.group()
        value, _end = ansi_c_quote(match.group(), 0)
        if value and all(char in '<>|&;()' for char in value):
            return "$'" + '_' * (len(match.group()) - 3) + "'"
        return match.group()

    command = re.sub(r"\$'(?:\\[\s\S]|[^'\\])*'", mask_ansi, command)

    def mask(match):
        return f"{match.group('quote')}{'_' * len(match.group('body'))}{match.group('quote')}"

    return re.sub(
        r"(?P<quote>['\"])(?P<body>[<>|&;()]+)(?P=quote)",
        mask,
        command,
    )


def _brace_ends(items):
    """Map each paired opening brace to the position after its closing brace."""
    opens = []
    ends = {}
    for index, item in enumerate(items):
        if item == "{":
            opens.append(index)
        elif item == "}" and opens:
            ends[opens.pop()] = index + 1
    return ends


def _mask_function_definition_bodies(command):
    """Blank non-executed function bodies while preserving offsets/newlines."""
    structural = _blank_quoted(command)
    masked = list(command)
    signature = re.compile(
        r"(?:^|[;|&\n])\s*(?:function\s+[A-Za-z_][A-Za-z0-9_]*"
        r"(?:\s*\(\s*\))?|[A-Za-z_][A-Za-z0-9_]*\s*\(\s*\))\s*\{",
        re.MULTILINE,
    )
    ends = None
    masked_until = 0
    for match in signature.finditer(structural):
        body_start = match.end()
        # A nested body is already blank if its enclosing body was closed.
        if body_start < masked_until:
            continue
        if ends is None:
            ends = _brace_ends(structural)
        body_end = ends.get(body_start - 1)
        if body_end is None:
            continue
        masked_until = body_end
        for index in range(body_start, body_end - 1):
            if masked[index] not in "\r\n":
                masked[index] = " "
    return "".join(masked)
