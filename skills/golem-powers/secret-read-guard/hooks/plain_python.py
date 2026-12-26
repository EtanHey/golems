"""The one command shape in which Python surely runs the text the guard sees.

    [cd DIR &&] python3 [-BEIPSqsu] -c 'PROGRAM' | - <<'PY' | SCRIPT | -m MODULE

Python comes first or after one cd. A quoted document may also follow
literal external commands after cd. The program is one single-quoted word,
a here-document with a quoted delimiter, or a script file.
Everything is read from the tokens' own quote origin,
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
_LITERAL = re.compile(r"[-./\w@:+]+")


def _after_external_commands(tokens, operator):
    """Only 'cd DIR; /absolute/program args; ...; python'. An external
    process cannot change the parent's shell. Never trust a script on disk
    after this prefix, only the one quoted document supplied by the shell.
    """
    if len(tokens) < 6 or tokens[0] != "cd" or tokens[1].startswith("-") or not _LITERAL.fullmatch(tokens[1]):
        return 0
    i = 2
    while i + 1 < len(tokens) and isinstance(tokens[i], operator) and tokens[i] == ";":
        i += 1
        if i > 3 and _INTERPRETER.fullmatch(tokens[i]):
            return i
        if not tokens[i].startswith("/"):
            break
        while i < len(tokens) and not isinstance(tokens[i], operator) and _LITERAL.fullmatch(tokens[i]):
            i += 1
    return 0


class Plain(NamedTuple):
    word: str  # the interpreter's own token
    standalone: bool  # documentation may only be treated as data in this form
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
    prefix = _after_external_commands(tokens, operator)
    if prefix:
        start = prefix
    elif (len(head) == 4 and [is_word(token) for token in head] == [True, True, False, False]
          and head[0] == "cd" and head[2:] == ["&", "&"] and not re.search(r"^-|[$`*?\[{]", head[1])):
        start += 4
    if start >= len(tokens) or not is_word(tokens[start]) or not _INTERPRETER.fullmatch(tokens[start]):
        return None
    word, args, inputs, index = tokens[start], [], [], start + 1
    output = False
    while index < len(tokens):
        token = tokens[index]
        if is_word(token):
            args.append(token)
        elif "<" in token or ">" in token:
            output |= ">" in token
            inputs += [token] if "<" in token else []
            index += 1  # its target
        else:
            break
        index += 1
    while args and _FLAGS.fullmatch(args[0]):
        args = args[1:]
    if prefix and args != ["-"]:
        return None
    # A pipe, redirect or later command can consume printed or written text.
    # Only division may use the longer external-command prefix.
    standalone = (not prefix and not output
                  and all(not is_word(t) and t == ";" for t in tokens[index:]))
    if args[:1] == ["-c"]:
        return Plain(word, standalone, program=args[1]) if len(args) > 1 and isinstance(args[1], literal) else None
    if args[:1] in ([], ["-"]):
        alone = inputs == ["<<"] and len(documents) == 1 and not any(arg.startswith("{") for arg in args)
        return Plain(word, standalone, document=documents[0][2]) if alone and not documents[0][1] else None
    return Plain(word, standalone, script=True) if args[0] == "-m" or not args[0].startswith("-") else None
