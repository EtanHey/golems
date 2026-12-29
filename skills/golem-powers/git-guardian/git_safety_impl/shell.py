"""Top-level and recursive shell policy moved from git_safety.py."""

from __future__ import annotations

import contextvars
import os
import re

from . import shell_parse, shell_scope


LISTING_ID = contextvars.ContextVar("guardian_listing_id", default=None)


def _listing_id(command, api):
    """Prove a single literal loop and its uses, without binding arbitrary argv."""
    if 'for ' not in command:
        return None
    try:
        tokens = api['_shell_operator_words'](command)
    except ValueError:
        return None
    if any(op and word not in (';', '&&') for word, op in tokens):
        return None
    segments, _ = shell_scope.split_segments(tokens)
    parts = [words for words, _, _ in segments]
    starts = [i for i, words in enumerate(parts) if words[0] == 'for']
    if len(starts) != 1:
        return None
    i = starts[0]
    header = parts[i]
    separate_do = parts[i + 1:i + 2] == [['do']]
    if separate_do and i + 2 < len(parts):
        parts[i + 1:i + 3] = [['do', *parts[i + 2]]]
    if (len(header) < 4 or header[2] != 'in' or i + 2 >= len(parts)
            or parts[i + 1][0] != 'do' or parts[i + 2] != ['done']):
        return None
    # Tokenization removes quotes. Require the actual loop header to be plain
    # shell words at a command boundary, not data inside another command.
    if any(before == '&&' and j != i for j, (_, before, _) in enumerate(segments)):
        return None
    plain = shell_parse._blank_quoted(command).replace('&&', ';')
    source = plain.replace('\n', ';').split(';')
    if i >= len(source) or source[i].split() != header:
        return None
    if separate_do and not re.match(r'[ \t]*do[ \t]*\n', re.split(r'[;\n]', plain, maxsplit=i + 1)[-1]):
        return None
    name = header[1]
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name):
        return None
    if not all(re.fullmatch(r'[0-9a-fA-F]{4,64}', value) for value in header[3:]):
        return None

    def listing(words):
        if words[:2] == ['git', '-C'] and len(words) > 3 and re.fullmatch(r'[./\w-]+', words[2]):
            words = words[:1] + words[3:]
        from .branch_move import listing_operand
        return words[:2] == ['git', 'branch'] and listing_operand(words[2:]) == '$' + name

    # Only simple neighbours with no shell state effects. A preceding listing
    # cannot borrow the final value. Keep nested shell text out of this proof.
    body = parts[i + 1][1:]
    if separate_do and not listing(body):
        return None
    for j, words in enumerate(parts):
        if i <= j <= i + 2 or (j > i + 2 and listing(words)):
            continue
        if words == ['git', 'status']:
            continue
        if words[0] not in {'echo', 'ssh', 'gh', 'ls'} or any(
                '$' in word or '`' in word for word in words):
            return None
    if not listing(body):
        payloads = list(api['dollar_paren_bodies'](command))
        if body[:1] != ['echo'] or len(payloads) != 1 or '$(' not in ' '.join(body):
            return None
        try:
            inner, _ = shell_scope.split_segments(api['_shell_operator_words'](payloads[0]))
        except ValueError:
            return None
        if not inner or not listing(inner[0][0]) or (len(inner) > 1 and not (
                len(inner) == 2 and inner[1][1] == '|' and inner[1][0][:1] == ['tr']
                and all('$' not in arg and '`' not in arg for arg in inner[1][0]))):
            return None
    # Every iteration has the same read-only classification. The last ID is
    # also the shell's value for a following listing.
    return '$' + name, header[-1]

# GO-5 PR-4 (#4): a whole command that is one `for V in <plain names>; do …; done`
# is checked once per value with V bound, so a loop-local target resolves. The
# body must not change directory (iterations share a cwd).
_LITERAL_FOR_LOOP_RE = re.compile(
    r"for\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+([^;\n]*?)\s*[;\n]\s*do\s+(.*?)\s*;?\s*done", re.DOTALL
)
_LITERAL_LOOP_VALUE_RE = re.compile(r"[A-Za-z0-9._+-]+")
# Anything that may change the shell's directory: cd/pushd/popd, or eval,
# source and `.`, which may run one. Quoted text also counts; that only makes
# executed payloads start from an unknown cwd.
_MAY_CHANGE_DIRECTORY_RE = re.compile(
    r"(?<![\w.-])(?:cd|pushd|popd|eval|source)(?![\w.-])|(?:^|[;&|(\s])\.(?=\s)")


def _literal_loop(command: str, *, api: dict):
    loop = api['_LITERAL_FOR_LOOP_RE'].fullmatch(command.strip())
    if loop is None or re.search(r"\b(?:cd|pushd|popd)\b", loop.group(3)):
        return None
    values = loop.group(2).split()
    try:
        segments, _ = shell_scope.split_segments(api['_shell_operator_words'](loop.group(3)))
    except ValueError:
        return None
    # The full match can span more than one loop. Never share its binding.
    if any(words[0] in {'do', 'done', 'for', 'while', 'until', 'select'} for words, _, _ in segments):
        return None
    if not values or not all(api['_LITERAL_LOOP_VALUE_RE'].fullmatch(value) for value in values):
        return None
    return loop.group(1), values, loop.group(3)


def dangerous_shell_reason(command: str, *, cwd: str | None = None, env=None, _depth: int = 0, api: dict):
    """Return the tracked git-guardian block reason, or None."""
    # AIDEV-NOTE: the execution-depth limit below currently shadows this on
    # recursive payload paths. Keep the wrapper cap as belt-and-braces so this
    # entry point preserves the shared policy invariant if that stricter limit
    # changes or a caller supplies an already-accumulated wrapper depth.
    if _depth > api['_MAX_WRAPPER_DEPTH']:
        return api['_wrapper_depth_reason']()
    if _depth > api['_MAX_EXECUTION_DEPTH']:
        return (
            f"Dangerous command: nested execution too deep to check "
            f"(more than {api['_MAX_EXECUTION_DEPTH']} levels of eval/$()/piped shells)"
        )
    loop = api['_literal_loop'](command)
    if loop is not None:
        name, values, body = loop
        base = dict(os.environ if env is None else env)
        for value in values:
            reason = api['dangerous_shell_reason'](body, cwd=cwd, env={**base, name: value}, _depth=_depth + 1)
            if reason:
                return reason
        return None
    binding = _listing_id(command, api) if _depth == 0 else None
    if binding is None:
        return _scan(command, cwd, env, _depth, api)
    token = LISTING_ID.set(binding)
    try:
        return _scan(command, cwd, env, _depth, api)
    finally:
        LISTING_ID.reset(token)


def _scan(command, cwd, env, _depth, api):
    active = api['shell_text_without_heredoc_bodies'](command)
    # Top-level backticks only: `$()` bodies are recursed into via
    # _executed_payloads, where their own quoted heredocs are stripped first.
    outer = api['without_dollar_paren_bodies'](active)
    # This layer does not follow cd. When the command may change directory
    # before a payload runs, the payload's cwd is unknown (""), never the
    # payload cwd: `cd; x="$(rm -r .config)"` really deletes ~/.config.
    nested_cwd = "" if _MAY_CHANGE_DIRECTORY_RE.search(command) else cwd
    for body in api['_backtick_bodies'](outer) + api['_executed_payloads'](command, active):
        nested_reason = api['dangerous_shell_reason'](body, cwd=nested_cwd, env=env, _depth=_depth + 1)
        if nested_reason:
            return nested_reason
    # An eval's own argument is rm-scanned by rm.py's eval branch with the
    # tracked cwd, exactly like `sh -c`. Rescanning it here from the payload
    # cwd measured it against the wrong directory (and the wrong repo).
    if getattr(command, "eval_argument", False):
        blocked, reason = False, None
    else:
        blocked, reason = api['_is_dangerous_rm_at_depth'](
            command, cwd=cwd, env=env, _depth=_depth
        )
    if blocked:
        return reason
    git_reason = api['_dangerous_git_reason_at_depth'](active, _depth=_depth)
    if git_reason:
        return git_reason
    return None
