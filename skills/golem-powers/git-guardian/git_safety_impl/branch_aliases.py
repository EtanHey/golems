"""Read alias definitions without executing them; retain invocation cwd in the caller."""
from __future__ import annotations

import contextvars
from functools import lru_cache
import re
import os
import shlex
import subprocess

from . import shell_parse
from .update_ref_stdin import RAW_COMMAND


_ALIAS_INPUT = contextvars.ContextVar("branch_alias_input_unseen", default=False)
_ALIAS_LISTING_LITERAL = contextvars.ContextVar("branch_alias_listing_literal", default=None)

# Git never expands aliases over builtins. Check this subset against both Mac Gits.
COMMON_BUILTINS = frozenset("""
    status log diff show add commit push pull fetch merge rebase reset restore clean
    rm mv stash tag remote rev-parse rev-list worktree config ls-files cat-file
""".split())


class AliasUnknown(ValueError):
    """The alias expansion cannot be inspected safely."""


def _git(*arguments):
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    try:
        return subprocess.run(['/usr/bin/git', '-c', 'core.fsmonitor=false', *arguments],
                              env=environment, capture_output=True, timeout=1, check=False)
    except subprocess.TimeoutExpired:
        raise
    except (OSError, subprocess.SubprocessError) as error:
        raise AliasUnknown from error


@lru_cache(maxsize=1)
def _builtins():
    # Builtin names do not depend on repository discovery or the caller's gitdir.
    result = _git('-C', '/', '--list-cmds=builtins')
    if result.returncode:
        raise AliasUnknown
    return set(os.fsdecode(result.stdout).splitlines())


def git_alias(family, arguments, directory, configs, *, config_unknown=False):
    """Expanded builtin argv, or None for a builtin/nonalias; cycles/errors deny."""
    if family in COMMON_BUILTINS:
        return None
    builtins = _builtins()
    if family in builtins:
        return None
    if not directory or config_unknown or any("$" in value or "`" in value for value in configs):
        raise AliasUnknown
    seen = set()
    options = [word for value in configs for word in ('-c', value)]
    for _ in range(16):
        if family in seen:
            raise AliasUnknown("the Git alias chain contains a cycle")
        seen.add(family)
        result = _git('-C', directory, *options, 'config', '--get', 'alias.' + family)
        if result.returncode == 1:
            return None if len(seen) == 1 else [family, *arguments]
        if result.returncode:
            raise AliasUnknown
        definition = os.fsdecode(result.stdout).strip()
        if definition.startswith('!'):
            # Visible shell Git aliases are already inspected by the payload pass.
            # Configured shell programs are outside ordinary argv alias expansion.
            if any(value.startswith('alias.' + family + '=!') for value in configs):
                return None
            raise AliasUnknown("the Git alias runs a shell command")
        try:
            words = shlex.split(definition)
        except ValueError as error:
            raise AliasUnknown from error
        if not words:
            raise AliasUnknown
        family, arguments = words[0], words[1:] + arguments
        if family in builtins:
            return [family, *arguments]
    raise AliasUnknown


def shell_alias_bodies(name):
    """Expanded bodies that can run at this command name, not inert definitions.

    The shared parser supplies invocation identities. Taking all possible bodies
    at a repeated name is conservative; the caller retains its tracked cwd/env.
    Recursive substitutions are inspected separately in their own command pass.
    """
    command = RAW_COMMAND.get()
    if not command or 'alias' not in command:
        return []
    tokens, positions, segments, _scopes = shell_parse._parse_bash(command)
    bodies = []
    for body, segment, _invocation in shell_parse._invoked_alias_bodies(command):
        if isinstance(segment, int) and any(
            token == name and active and owner == segment
            for token, active, owner in zip(tokens, positions, segments)
        ):
            bodies.append(body)
    return bodies


def alias_input_is_unseen():
    return _ALIAS_INPUT.get()


def shell_alias_context_uncertain():
    """Alias state effects are not applied to the outer scanner; fail closed."""
    command = RAW_COMMAND.get()
    if not command or 'alias' not in command:
        return False
    for body, _segment, _invocation in shell_parse._invoked_alias_bodies(command):
        tokens, positions, _segments, _scopes = shell_parse._parse_bash(body)
        if any((active and token in {'cd', 'pushd', 'popd', 'export', 'readonly',
                                     'declare', 'typeset', 'eval', 'source', '.'})
               or (active and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', token))
               for token, active in zip(tokens, positions)):
            return True
    return False


def inspect_shell_alias(api, body, cwd, variables, depth):
    # The shared expansion reconstructs argv and may lose redirect quoting.
    # Treat alias-fed update-ref stdin as unseen rather than trusting that text.
    tokens, positions, _segments, _scopes = shell_parse._parse_bash(body)
    if any(active and (token in {'eval', 'source', '.'} or '$' in token or '`' in token)
           for token, active in zip(tokens, positions)):
        raise AliasUnknown
    literal = literal_listing_patterns(api)
    token = _ALIAS_INPUT.set(True)
    listing_token = _ALIAS_LISTING_LITERAL.set(None)
    try:
        if shell_alias_context_uncertain():
            variables = {**variables, '__GUARDIAN_ALIAS_CWD': None}
            body = 'cd "$__GUARDIAN_ALIAS_CWD"; ' + body
        _ALIAS_LISTING_LITERAL.set((body, literal))
        return api['_is_dangerous_rm_at_depth'](body, cwd=cwd, env=variables, _depth=depth + 1)
    finally:
        _ALIAS_LISTING_LITERAL.reset(listing_token)
        _ALIAS_INPUT.reset(token)


def literal_listing_patterns(api):
    """A listing waiver never admits an unquoted glob that can become options."""
    inherited = _ALIAS_LISTING_LITERAL.get()
    command = RAW_COMMAND.get()
    if inherited is not None and command is inherited[0]:
        return inherited[1]
    if command is None:
        return False
    active = api["_shell_text_with_comments_blanked"](shell_parse.shell_text_without_heredoc_bodies(command))
    globbed = any(char in shell_parse._blank_quoted(active) for char in '*?[')
    # Alias definition quotes protect definition text, not its later execution.
    tokens, positions, segments, _scopes = shell_parse._parse_bash(active)
    if not _may_define_alias(tokens, positions, segments, _python_programs(active, tokens)):
        # `x=[1]` in inline Python is data, not a definition
        return not globbed or _globs_miss_git(active)
    return not globbed and not any(
        '=' in token and any(char in shell_parse._blank_quoted(token.split('=', 1)[1])
                             for char in '*?[') for token in tokens)


# One command of a line: an escape, or a redirection such as `2>&1`, `&>f` and `>|`, does not end it.
_ONE_COMMAND = re.compile(r'(?:\\[\s\S]|&?[<>]+[&|]*|[^;|&\n])+')
# Commands that only read or print their words, and the git subcommands that do.
_READS_WORDS = frozenset(('grep', 'egrep', 'fgrep', 'rg', 'ls', 'cat', 'head', 'tail', 'wc', 'echo'))
_GIT_READS_WORDS = frozenset(('log', 'show', 'diff', 'status', 'grep', 'ls-files'))


def _globs_miss_git(active):
    """Does every unquoted glob belong to a command that cannot be the listing?

    A glob adds words only to its own command. Anything this split cannot follow
    (parentheses, a function, git run by another command such as xargs) says no.
    """
    blank = shell_parse._blank_quoted(active)
    if re.search(r'\(\s*\)|\bfunction\b', blank):
        return False
    for match in _ONE_COMMAND.finditer(blank):
        words = shell_parse._shell_tokens(active[match.start():match.end()])
        while words and words[0] in _STARTS_COMMAND:
            words = words[1:]
        if not words:
            continue
        globbed = any(char in match.group() for char in '*?[')
        if globbed and re.search(r'[()`]', match.group()):
            return False
        if words[0] in _READS_WORDS or words[0] == 'git' and words[1:2] and words[1] in _GIT_READS_WORDS:
            continue
        runs_git = any(os.path.basename(part).lower() == 'git' or part.lower().startswith('git-')
                       for word in words for part in word.split())
        if runs_git and words[0] != 'git':
            return False  # its words may come from a glob in another command
        if globbed and (runs_git or any(re.search(r'[$`{]', word) for word in words)):
            return False
    return True


# Commands that run other words as shell text, or run a builtin under another word.
_RUNS_WORDS = frozenset(('eval', 'source', 'trap', 'builtin', 'noglob', 'nocorrect'))
# After these a new command starts, also in a function body nothing calls yet.
_STARTS_COMMAND = frozenset((';', '&', '|', '(', '{', '!', 'then', 'else', 'elif', 'do', 'if', 'while', 'until'))
# Commands that give a value to a name, which may be an entry of the alias table.
_ASSIGNS = frozenset(('declare', 'typeset', 'local', 'export', 'readonly', 'integer', 'float', 'private', 'nameref',
                      'read', 'mapfile', 'readarray', 'getopts', 'printf', 'print', 'set', 'let', 'vared', 'zparseopts',
                      'zstyle', 'zformat', 'zstat', 'sysread', 'strftime', 'wait'))


def _python_programs(command, tokens):
    """Indexes of the wholly single-quoted programs in `python3 -c '...'`.

    The shell changes nothing in such a word, so it holds no name built at run time.
    """
    quoted = shell_parse._shell_tokens(command, _quote_origin=True)
    if list(map(str, quoted)) != list(map(str, tokens)):
        return frozenset()  # the two readings differ: exempt nothing
    literal = shell_parse._tokens._SingleQuotedWord
    return frozenset(index for index in range(2, len(tokens))
                     if isinstance(quoted[index], literal) and tokens[index - 1] == '-c'
                     and re.fullmatch(r'(?:[\w./-]*/)?python[\d.]*', tokens[index - 2]))


def _may_define_alias(tokens, positions, segments, programs=frozenset()):
    """Can this command define an alias, or hide that it does?

    It can when a word spells `alias`, when a command name is only known once it
    runs (a variable, a substitution, a glob), when the name a word assigns is not
    one plain name, when a command that assigns names takes one from a variable or
    a substitution, or when a command runs its words as shell text. An alias
    argument may come from any word, so none is singled out.
    """
    assigning = {segment for token, segment in zip(tokens, segments) if token in _ASSIGNS}
    for index, (token, active) in enumerate(zip(tokens, positions)):
        previous = tokens[index - 1] if index else ';'
        if 'alias' in re.sub(r"['\"\\]", '', token).lower() or token in _RUNS_WORDS:
            return True
        if index not in programs:
            name, equals, _value = token.partition('=')
            # `--include=*.py` is an option of its command, not a name it assigns.
            option = segments[index] not in assigning and re.fullmatch(r'--[A-Za-z][A-Za-z-]*', name)
            if equals and not option and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\+?', name):
                return True
            if segments[index] in assigning and re.search(r'[$`]', token):
                return True
        if active or previous in _STARTS_COMMAND:
            if token == '.' or previous in (')$', ')`'):
                return True
            assignment = re.match(r'[A-Za-z_][A-Za-z0-9_]*\+?=', token)
            if not assignment and token not in ('[', '[[', '{') and re.search(r'[$`*?\[{]', token):
                return True
    return False
