"""The one command shape in which Python surely runs the text the guard sees.

    [cd DIR &&] python3 [-BEIPSqsu] -c 'PROGRAM' | - <<'PY' | SCRIPT | -m MODULE

Python is the first command of the line, spelled out, with nothing in front of it
but one `cd`. The program is one single-quoted word, a here-document with a quoted
delimiter, or a script file. Everything is read from the tokens' own quote origin,
never by looking a text up in the command. Any other shape is None, and the caller
judges the code as text.
"""
from __future__ import annotations

import re
from typing import NamedTuple

_INTERPRETER = re.compile(r"(?:/(?:[\w.+-]+/)*)?python(?:3(?:\.\d+)?)?")
_FLAGS = re.compile(r"-[BEIPSqsu]+")
# Words that can change what a later word means, or what a command name runs.
_CHANGES_SHELL = frozenset((
    "function", "alias", "eval", "source", ".", "trap", "enable", "hash", "shopt", "set", "exec", "command", "builtin"))
# The tokenizer ends a word at any Unicode space, the shell only at a blank; it
# also drops the number of a redirected descriptor.
_UNSURE_TEXT = re.compile(r"[^\S \t\n]|\d<")


class Plain(NamedTuple):
    word: str  # the interpreter's own token
    program: str | None = None  # the `-c` token
    document: str | None = None  # the here-document on its stdin
    script: bool = False  # it runs a file or a module


def plain_python(command, tokens, documents, operator, literal):
    """What the top-level `command` (here-document bodies removed) runs, or None."""
    def is_word(token):
        return not isinstance(token, operator)

    if _UNSURE_TEXT.search(command):
        return None
    for token in tokens:
        # A parenthesis is a function, a subshell, a substitution, an array or a glob.
        if token in _CHANGES_SHELL if is_word(token) else "(" in token or ")" in token:
            return None
    start = 0
    while start < len(tokens) and not is_word(tokens[start]) and tokens[start] == ";":
        start += 1  # blank and comment lines
    head = tokens[start:start + 4]
    if (len(head) == 4 and [is_word(token) for token in head] == [True, True, False, False]
            and head[0] == "cd" and head[2:] == ["&", "&"] and not re.search(r"^-|[$`*?\[{]", head[1])):
        start += 4
    if start >= len(tokens) or not is_word(tokens[start]) or not _INTERPRETER.fullmatch(tokens[start]):
        return None
    word, args, inputs, index = tokens[start], [], [], start + 1
    while index < len(tokens):
        token = tokens[index]
        if is_word(token):
            args.append(token)
        elif "<" in token or ">" in token:
            inputs += [token] if "<" in token else []
            index += 1  # its target
        else:
            break
        index += 1
    while args and _FLAGS.fullmatch(args[0]):
        args = args[1:]
    if args[:1] == ["-c"]:
        return Plain(word, program=args[1]) if len(args) > 1 and isinstance(args[1], literal) else None
    if args[:1] in ([], ["-"]):
        alone = inputs == ["<<"] and len(documents) == 1 and not any(arg.startswith("{") for arg in args)
        return Plain(word, document=documents[0][2]) if alone and not documents[0][1] else None
    return Plain(word, script=True) if args[0] == "-m" or not args[0].startswith("-") else None
