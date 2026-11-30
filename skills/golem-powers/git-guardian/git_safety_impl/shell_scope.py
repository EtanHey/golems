"""Shell scope for the rm and git scanners: cwd, subshells and function bodies.

The scanner follows `cd` through a command line. A cd it cannot follow makes
the shell's directory unknown (`UNKNOWN`, the empty string), which is distinct
from a cwd that was never given (None). A cd inside a subshell, a pipeline or a
background job never moves the outer shell, so it must not repair an unknown
outer cwd or move a known one.
"""

from __future__ import annotations

UNKNOWN = ""


def split_segments(tokens):
    """Split operator words into `(words, before, after)` segments.

    Also return, per segment, the parentheses seen since the previous segment,
    in order, so the caller can save and restore the cwd around subshells.
    """
    segments, scopes, segment, parens, preceding_operator = [], [], [], "", None
    for token, is_operator in tokens:
        if is_operator and (all(char in ';&|()' for char in token)
                            or token.startswith((')$', ')`'))):
            if segment:
                segments.append((segment, preceding_operator, token))
                scopes.append(parens)
                segment, parens = [], ""
            parens += "".join(char for char in token if char in "()")
            preceding_operator = token
            continue
        if token == "$" and not segment:
            continue
        segment.append(token)
    if segment:
        segments.append((segment, preceding_operator, None))
        scopes.append(parens)
    return segments, scopes


def enter(parens, stack, current, previous):
    """Apply the subshell opens and closes seen before a segment.

    `(` saves the cwd and `)` restores it, so a subshell's cd never leaks out.
    An unmatched `)` (a case pattern, or one this scan cannot pair) leaves the
    cwd unknown rather than trusting whatever an inner cd left behind.
    """
    for paren in parens:
        if paren == "(":
            stack.append((current, previous))
        elif stack:
            current, previous = stack.pop()
        else:
            current = UNKNOWN
    return current, previous


def detached(operator_before, operator_after):
    """Whether a cd here may not move the outer shell, leaving its cwd unknown.

    bash runs each pipeline or background command in a subshell, while zsh runs
    a pipeline's last command in the current shell. Words straight after a `)`
    are a case arm, which may not run, or operands of the command whose `$(...)`
    just closed (`echo $(true) cd /x`), which is not a cd at all.
    """
    return (operator_before in {"|", "|&"} or operator_after in {"|", "|&", "&"}
            or ")" in (operator_before or ""))


def function_body(previous, parens, words):
    """Whether `words` open the body of a function definition (`name() {`).

    A definition does not run its body, so its commands are not inspected
    here; a later call is inspected through the executed-payload path. A zsh
    anonymous function (`() { ... }`) has no name and runs at once.
    """
    if previous is None or parens != "()" or not words or words[0] != "{":
        return False
    name_words, _before, after = previous
    return after == "(" and (len(name_words) == 1
                             or (len(name_words) == 2 and name_words[0] == "function"))
