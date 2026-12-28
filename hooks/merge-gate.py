#!/usr/bin/env python3
"""Refuse unchecked PR merges into the default branch of an EtanHey repo.

A merge passes only when it pins the head commit, deletes no branch, is not
auto-merge or merge-queue enrolment, and the INSTALLED merge-preflight prints
MERGE-READY (or READY-WITH-NOTE) for that repo, PR and commit. Every other
call passes silently: other commands, other owners, non-default bases, help,
and merge commands that only appear as text.

Recognition reuses human-confirm-gate's shell reader (commands.operations):
it already follows `&&` chains, `cd`, wrappers, `bash -c` and substitutions,
and treats echo/printf/grep/heredoc bodies as data. This hook only records the
gh argv that reader reaches; it adds no shell parser of its own. A `for` loop
over literal words is checked once per word.

--static (the Codex path, inside a 10 s hook): every rule, but preflight is not
run here, because it takes 12-17 s on a ready golems PR. Instead a merge into the
default branch needs the receipt the installed preflight leaves behind
(~/.golems/preflight-receipts/): this repo, PR and pinned head, MERGE-READY or
READY-WITH-NOTE, 0 to 15 minutes old, written by the installed script, and for
the PR's current base branch and base commit. So preflight runs first, in a
separate call: a call that both runs merge-preflight and merges is refused even
with a fresh green on disk, because this check runs before either. One call merges
at most one PR into a repo's default branch: that merge moves the branch, so a
second one's receipt would be for a base commit that is gone. The receipt
stops a skipped step, not a forger: any local process can write it.
On both paths a pin that is not the PR's current head is refused by name.
--admin stays refused on this path. The Claude path runs preflight itself and
never reads a receipt.
"""

import os
import sys

# AIDEV-NOTE: no hook dir is ever FIRST on sys.path: the stdlib must win over
# anything planted beside these sources. Gate modules rejoin last.
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
HC_HOOKS = os.path.join(ROOT, 'skills', 'golem-powers', 'human-confirm-gate', 'hooks')
_DROP = {os.path.realpath(p) for p in (HERE, HC_HOOKS, os.path.join(ROOT, 'skills', 'golem-powers', '_shared'))}
sys.dont_write_bytecode = True
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) not in _DROP]

import importlib.util  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import re  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from contextlib import redirect_stderr, redirect_stdout  # noqa: E402
from io import StringIO  # noqa: E402
from pathlib import Path  # noqa: E402

OWNER = 'etanhey'
# Measured 2026-12-23: installed preflight took 12.6-16.5 s on ready golems PRs and
# 0.75 s on a draft. The Claude manifest timeout is 45 s (watchdog 44 s).
BUDGET_SECONDS = 40.0
# Codex: the adapter shares 7 s (minus 1 s margin) between human-confirm and this check.
STATIC_BUDGET_SECONDS = 4.5
# Leave time for later PR reads or preflight when the event can have either.
LOOKUP_SECONDS, RESERVE_SECONDS = 4.0, 20.0  # Claude: preflight (12-17 s) needs the rest
STATIC_LOOKUP_SECONDS, STATIC_RESERVE_SECONDS = 1.5, 2.0
EVENT = {'defaults': {}, 'lookup_seconds': LOOKUP_SECONDS, 'reserve_seconds': RESERVE_SECONDS}
# With the default-branch lookup failing, these names are still treated as the default.
USUAL_DEFAULTS = ('master', 'main')
T3_MERGE = re.compile(r'^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge$')
# Cheap screen: a call without these words cannot be a merge, so it never pays for parsing.
MERGEISH = re.compile(r'merge|enqueue', re.IGNORECASE)
# When the shell reader cannot read a command, refuse only if gh plausibly merges in it.
STRICT = re.compile(r'\bgh\b(?:[^\n]|\\\n)*\b(?:merge|api)\b|mergePullRequest|mergeBranch|'
                    r'enablePullRequestAutoMerge|enqueuePullRequest')
SHA = re.compile(r'[0-9a-f]{40}')
MERGE_MUTATIONS = {'mergePullRequest': None, 'enablePullRequestAutoMerge': 'auto', 'enqueuePullRequest': 'queue'}
# Self-attested preflight flags, exactly as an agent would pass them to preflight by hand.
RULING_VAR = 'MERGE_PREFLIGHT_ADVISORY_RULING'
OWNER_VAR = 'MERGE_PREFLIGHT_CODEX_HOOKS_OWNER_PRESENT'
ENV_KEYS = (RULING_VAR, OWNER_VAR, 'GH_REPO', 'GH_HOST')
PREFLIGHT_HINT = '~/.golems/current/scripts/merge-preflight'
RECEIPT_MAX_AGE = 15 * 60
RECEIPT_MAX_BYTES = 4096
GREEN = ('MERGE-READY', 'READY-WITH-NOTE')
LOOP_HINT = ('Write the PR numbers out, one check per number: '
             'for n in 10 11; do gh pr merge "$n" -R <owner/repo> --merge; done '
             '(a merge into the default branch also needs its own --match-head-commit, so give it its own command)')


class Refuse(Exception):
    """A deliberate refusal; its text is the reason shown to the agent."""


class Merge:
    def __init__(self, kind, cwd, repo=None, selector=None, number=None, node=None, sha=None, delete=False,
                 auto=False, queue=False, admin=False, stack=False, problem=None, env=None, unknown=False,
                 branch_base=None, retarget=False, environment=None):
        self.kind, self.cwd, self.repo, self.selector, self.number, self.node = kind, cwd, repo, selector, number, node
        self.sha, self.delete, self.auto, self.queue, self.admin, self.stack = sha, delete, auto, queue, admin, stack
        self.problem, self.env, self.unknown, self.branch_base = problem, env or {}, unknown, branch_base
        self.retarget, self.environment = retarget, environment
        self.with_preflight = False  # the same call also runs merge-preflight


def dynamic(word):
    return isinstance(word, str) and ('$' in word or '`' in word or '\ue000' in word)


def unbrace(word):
    return word.replace('\ue000', '{').replace('\ue001', '}') if isinstance(word, str) else word


# ---- recognition -----------------------------------------------------------

def load_reader():
    """human-confirm-gate's own modules, loaded with its import hardening."""
    spec = importlib.util.spec_from_file_location('merge_gate_hc_entry', os.path.join(HC_HOOKS, 'human-confirm-pretooluse.py'))
    entry = importlib.util.module_from_spec(spec)
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        spec.loader.exec_module(entry)  # strips and re-appends HC_HOOKS/_shared last; no bytecode
        if entry.stray_importables():
            raise RuntimeError('stray importable files beside the gate sources')
        import commands
        import gh_policy
    return commands, gh_policy


def runs_preflight(base, args):
    """Is this command word merge-preflight, run directly or by a Python interpreter?"""
    if base == 'merge-preflight':
        return True
    return re.fullmatch(r'python[0-9.]*', base or '') is not None and any(
        isinstance(a, str) and os.path.basename(a) == 'merge-preflight' for a in args)


def gh_invocations(command, cwd):
    """([(argv after `gh`, cwd, literal bindings)] for every gh the shell would run, gh_policy,
    whether any command in it runs merge-preflight)."""
    commands, gh_policy = load_reader()
    seen, last, preflight = [], {}, []
    original = commands.assigned_bindings
    payload = commands.syntax.wrapper_payload

    def command_word(base, args):  # the reader calls this for every command word, wrappers included
        if runs_preflight(base, args):
            preflight.append(True)
        return payload(base, args)

    def bindings(*args, **kwargs):
        values = original(*args, **kwargs)
        last['values'] = values  # the gh call follows its own bindings with no recursion between
        return values

    def record(args, where, *rest, **kwargs):
        item = (list(args), where, {k: v for k, v in (last.get('values') or {}).items() if k in ENV_KEYS})
        if item not in seen:
            seen.append(item)
        return []

    commands.assigned_bindings, gh_policy.operations = bindings, record
    commands.syntax.wrapper_payload = command_word
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        with commands.shell.policy_evaluation_deadline(5):
            commands.operations(unroll_loops(command), cwd)
    return seen, gh_policy, bool(preflight)


# ---- literal loops ---------------------------------------------------------
# AIDEV-NOTE: a `for NAME in <literal words>` loop is unrolled into a brace group, one copy
# of its body per value with $NAME / ${NAME} written in, BEFORE the shell reader runs. Only
# when: `for` is at command position of the top-level shell (not in an argument, a quoted
# body, $(...) or a heredoc); the use is inside that loop's own do ... done; and nothing
# else in the command binds NAME. Anything else leaves $NAME as written: unknown, refused.

KEEPS_POSITION = {'do', 'then', 'else', 'elif', 'if', 'while', 'until', '{', '!', 'time'}
# Commands that bind a bare NAME argument ("for" covers a second loop header).
BINDERS = {'read', 'select', 'for', 'export', 'local', 'declare', 'typeset', 'readonly', 'mapfile', 'readarray',
           'unset', 'getopts', 'printf', 'let', 'eval', 'source', '.', 'wait'}
LOOP_COPIES = 64
RANGE_LIMIT = 50


def shell_words(command):
    """Top-level words as dicts {text, start, end, cmd, plain}, separators as {sep}.
    Quoted parts, $(...), backticks, comments and heredoc bodies are never split into
    words; `plain` is False for a word that has any of them."""
    out, i, n, cmd, heredocs, head = [], 0, len(command), True, [], None
    while i < n:
        c = command[i]
        if c == '\\' and command[i + 1:i + 2] == '\n':
            i += 2
            continue
        if c in ' \t\r':
            i += 1
            continue
        if c == '\n':
            out.append({'sep': '\n'})
            i, cmd = i + 1, True
            for strip, delimiter in heredocs:  # skip each pending heredoc body
                while i < n:
                    line_end = command.find('\n', i)
                    line_end = n if line_end < 0 else line_end
                    line = command[i:line_end]
                    i = line_end + 1
                    if (line.lstrip('\t') if strip else line) == delimiter:
                        break
            heredocs = []
            continue
        if c == '#':  # a word that starts with # is a comment
            end = command.find('\n', i)
            i = n if end < 0 else end
            continue
        two = command[i:i + 2]
        if two in ('&&', '||', ';;'):
            out.append({'sep': two})
            i, cmd = i + 2, True
            continue
        if c in ';&|()':
            out.append({'sep': c})
            i, cmd = i + 1, True
            continue
        if c in '<>':
            j = i
            while j < n and command[j] in '<>&-|':
                j += 1
            op = command[i:j]
            i = j
            if op.startswith('<<') and not op.startswith('<<<'):
                while i < n and command[i] in ' \t':
                    i += 1
                word, i = read_word(command, i)
                heredocs.append((op.startswith('<<-'), re.sub(r'[\'"\\]', '', word['text'])))
            else:
                while i < n and command[i] in ' \t':
                    i += 1
                if i < n and command[i] not in '\n;&|()<>':
                    _, i = read_word(command, i)  # a redirection target is never a command
            continue
        word, i = read_word(command, i)
        word['cmd'] = cmd
        if cmd and not (word['text'] in KEEPS_POSITION or re.match(r'[A-Za-z_]\w*\+?=', word['text'])):
            head = word['text']  # the command this word starts; later words belong to it
        word['head'] = head if not cmd or word['text'] not in KEEPS_POSITION else None
        out.append(word)
        if not (cmd and (word['text'] in KEEPS_POSITION or re.match(r'[A-Za-z_]\w*\+?=', word['text']))):
            cmd = False
    return out


def read_word(command, i):
    """One shell word from i: (word dict, next index)."""
    start, n, plain = i, len(command), True
    while i < n:
        c = command[i]
        if c in ' \t\r\n;&|()<>':
            break
        if c == '\\':
            i, plain = i + 2, False
            continue
        if c == "'":
            end = command.find("'", i + 1)
            i, plain = (n if end < 0 else end + 1), False
            continue
        if c == '"' or c == '`':
            i, plain = skip_quoted(command, i, c), False
            continue
        if c == '$' and command[i + 1:i + 2] in ('(', '{'):
            i, plain = skip_group(command, i + 1), False
            continue
        if c == '$':
            plain = False
        i += 1
    return {'text': command[start:i], 'start': start, 'end': i, 'plain': plain}, i


def skip_quoted(command, i, quote):
    i += 1
    while i < len(command) and command[i] != quote:
        if command[i] == '\\':
            i += 1
        elif quote == '"' and command[i] == '$' and command[i + 1:i + 2] in ('(', '{'):
            i = skip_group(command, i + 1)
            continue
        i += 1
    return i + 1


def skip_group(command, i):
    """From an opening ( or {, the index after its match (quotes respected)."""
    opening = command[i]
    closing = ')' if opening == '(' else '}'
    depth, i = 0, i
    while i < len(command):
        c = command[i]
        if c == '\\':
            i += 2
            continue
        if c == "'" and opening == '(':
            end = command.find("'", i + 1)
            i = len(command) if end < 0 else end + 1
            continue
        if c in '"`':
            i = skip_quoted(command, i, c)
            continue
        if c == opening:
            depth += 1
        elif c == closing:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def loop_values(words):
    """The loop's values, or None when any word is not a plain literal."""
    values = []
    for word in words:
        text = word['text']
        quoted = re.fullmatch(r'([\'"])([\w./@:+-]+)\1', text)
        span = re.fullmatch(r'\{(\d+)\.\.(\d+)\}', text)
        if quoted:
            values.append(quoted[2])
        elif span and word['plain']:
            low, high = int(span[1]), int(span[2])
            step = 1 if high >= low else -1
            if abs(high - low) + 1 > RANGE_LIMIT:
                return None
            values += [str(v) for v in range(low, high + step, step)]
        elif word['plain'] and re.fullmatch(r'[\w./@:+-]+', text):
            values.append(text)
        else:
            return None
    return values or None


def find_loops(stream):
    """Top-level `for` loops as dicts: name, values (None: not literal), name_start (where the
    header's NAME word starts), start, body_start, body_end, end (None: no matching done)."""
    loops = []
    for k, item in enumerate(stream):
        if item.get('text') != 'for' or not item.get('cmd') or not item.get('plain'):
            continue
        name = stream[k + 1] if k + 1 < len(stream) else {}
        if not re.fullmatch(r'[A-Za-z_]\w*', name.get('text') or ''):
            continue  # for ((...)): binds through its own arithmetic, which binds() reads
        loop = {'name': name['text'], 'values': None, 'name_start': name['start'], 'start': item['start'],
                'body_start': None, 'body_end': None, 'end': None}
        loops.append(loop)
        j, values = k + 2, None
        if j < len(stream) and stream[j].get('text') == 'in':
            j += 1
            header = []
            while j < len(stream) and 'sep' not in stream[j]:
                header.append(stream[j])
                j += 1
            values = loop_values(header)
        while j < len(stream) and stream[j].get('sep') in (';', '\n'):
            j += 1
        if j >= len(stream) or stream[j].get('text') != 'do' or not stream[j].get('cmd'):
            continue
        body_start, depth, m = stream[j]['end'], 1, j + 1
        while m < len(stream):
            word = stream[m]
            if word.get('cmd') and word.get('text') == 'do':
                depth += 1
            elif word.get('cmd') and word.get('text') == 'done':
                depth -= 1
                if depth == 0:
                    break
            m += 1
        if m < len(stream):
            loop.update(values=values, body_start=body_start, body_end=stream[m]['start'], end=stream[m]['end'])
    return loops


def binds(name, stream, headers):
    """Does any top-level word other than these loop headers bind NAME?"""
    for word in stream:
        text = word.get('text')
        if text is None or word['start'] in headers:
            continue
        if text == name and (word.get('head') or '').rsplit('/', 1)[-1] in BINDERS:
            return True  # read n, select n, export n, local n, mapfile n, printf -v n, for n, ...
        if re.match(re.escape(name) + r'(\[[^\]]*\])?\+?=', text):
            return True  # n=, n+=, n[0]= (also after export/declare/local)
        if re.search(r'(?<![\w$])' + re.escape(name) + r'\s*((<<|>>|[-+*/%&|^])?=(?!=)|\+\+|--)', text) or \
                re.search(r'(\+\+|--)' + re.escape(name) + r'\b', text):
            return True  # let n=n-5, ((n-=5)), $((n++))
    return False


def substitute(body, name, value):
    """$NAME and ${NAME} written in, outside single quotes and escapes."""
    out, i, n, double = [], 0, len(body), False
    pattern = re.compile(r'\$(?:\{' + re.escape(name) + r'\}|' + re.escape(name) + r'(?!\w))')
    while i < n:
        c = body[i]
        if c == '\\':
            out.append(body[i:i + 2])
            i += 2
            continue
        if c == "'" and not double:
            end = body.find("'", i + 1)
            end = n if end < 0 else end + 1
            out.append(body[i:end])
            i = end
            continue
        if c == '"':
            double = not double
        match = pattern.match(body, i) if c == '$' else None
        if match:
            out.append(value)
            i = match.end()
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def unroll_loops(command):
    """The command with every scoped literal `for` loop unrolled (see the note above)."""
    for _ in range(8):  # one loop per pass, outermost first; nested loops on later passes
        stream = shell_words(command)
        loops = find_loops(stream)
        target = None
        for loop in loops:
            name, values = loop['name'], loop['values']
            if not values or len(values) > LOOP_COPIES:
                continue
            same = [o for o in loops if o['name'] == name]
            if any(not o['values'] for o in same):
                continue  # a non-literal loop binds the same name
            if any(o is not loop and (o['start'] < loop['start'] < o['end'] or loop['start'] < o['start'] < loop['end'])
                   for o in same):
                continue  # the same name nested in itself
            if binds(name, stream, {o['name_start'] for o in same}):
                continue
            body = command[loop['body_start']:loop['body_end']]
            if '<<' in body:
                continue  # a heredoc may feed a child shell that never sees NAME
            if any(o['values'] and o['end'] and o['start'] < loop['start'] and loop['end'] <= o['end'] for o in loops):
                continue  # inside another literal loop: unrolled with it first
            target = (loop, body)
            break
        if target is None:
            break
        loop, body = target
        copies = '\n'.join(substitute(body, loop['name'], value) for value in loop['values'])
        command = command[:loop['start']] + '{ ' + copies + '\n}' + command[loop['end']:]
        if len(command) > 200_000:
            break
    return command


def truthy(value):
    if value in ('true', 'True', 'TRUE', '1', 't', 'T'):
        return True
    if value in ('false', 'False', 'FALSE', '0', 'f', 'F'):
        return False
    raise ValueError('invalid boolean')


PR_BOOL = {'admin', 'auto', 'delete-branch', 'disable-auto', 'merge', 'rebase', 'squash', 'help'}
PR_VALUE = {'author-email', 'body', 'body-file', 'match-head-commit', 'subject', 'repo'}
PR_SHORT_BOOL = {'d': 'delete-branch', 'm': 'merge', 'r': 'rebase', 's': 'squash', 'h': 'help'}
PR_SHORT_VALUE = {'A': 'author-email', 'b': 'body', 'F': 'body-file', 't': 'subject', 'R': 'repo'}


def pr_merge(args, repo, cwd, env, options):
    """`gh pr merge` argv (gh 2.103 grammar, pflag spelling) as a Merge, or None."""
    flags, values, positional, problem, i = {}, {}, [], None, 0
    while i < len(args):
        start, names = i, []
        arg = args[i]
        i += 1
        if arg == '--':
            options['--'] = args[i:]
            positional += args[i:]
            break
        if arg.startswith('--') and len(arg) > 2:
            name, eq, value = arg[2:].partition('=')
            names.append(name)
            if name in PR_VALUE:
                if not eq:
                    if i >= len(args):
                        problem = problem or f'{arg} has no value'
                        continue
                    value = args[i]
                    i += 1
                values[name] = value
            elif name in PR_BOOL:
                try:
                    flags[name] = truthy(value) if eq else True
                except ValueError:
                    problem = f'unreadable option {arg}'
            else:
                problem = f'unknown gh pr merge option {arg}'
        elif arg.startswith('-') and len(arg) > 1:
            cluster = arg[1:]
            while cluster:
                char, cluster = cluster[0], cluster[1:]
                if char in PR_SHORT_VALUE:
                    value = cluster[1:] if cluster.startswith('=') else cluster
                    if not cluster:
                        if i >= len(args):
                            problem = problem or f'-{char} has no value'
                            break
                        value = args[i]
                        i += 1
                    values[PR_SHORT_VALUE[char]] = value
                    names.append(PR_SHORT_VALUE[char])
                    break
                if char in PR_SHORT_BOOL:
                    names.append(PR_SHORT_BOOL[char])
                    if cluster.startswith('='):
                        try:
                            flags[PR_SHORT_BOOL[char]] = truthy(cluster[1:])
                        except ValueError:
                            problem = f'unreadable option {arg}'
                        break
                    flags[PR_SHORT_BOOL[char]] = True
                else:
                    problem = f'unknown gh pr merge option -{char}'
                    break
        else:
            positional.append(arg)
        # Keep each flag with its value and preserve the order of repeated flags.
        for name in names:
            options.setdefault(name, []).append(args[start:i])
    if flags.get('help') or flags.get('disable-auto'):
        return None  # help text, or turning auto-merge off: nothing merges
    repo = values.get('repo', repo)
    selector = positional[0] if positional else None
    if len(positional) > 1:
        problem = problem or 'more than one PR named'
    sha = values.get('match-head-commit')
    unknown = dynamic(selector)
    if dynamic(repo):
        problem = problem or 'the repository is not literal'
    elif dynamic(sha) and not problem:
        problem = 'the --match-head-commit value is not a literal SHA'
    return Merge('pr', cwd, repo=repo, selector=selector, sha=sha, delete=flags.get('delete-branch', False),
                 auto=flags.get('auto', False), admin=flags.get('admin', False), problem=problem, env=env,
                 unknown=unknown)


def field_values(fields):
    out = {}
    for _, value in fields:
        key, _, val = value.partition('=')
        out[key] = val
    return out


def graphql_input(document, name, values):
    """The literal value of one input field of the mutation, or None."""
    match = re.search(name + r'\s*:\s*(?:"([^"\\]*)"|\$([A-Za-z_]\w*))', document)
    if match:
        return match[1] if match[1] is not None else values.get(match[2])
    whole = re.search(r'\binput\s*:\s*\$([A-Za-z_]\w*)', document)
    if whole:
        return values.get(f'{whole[1]}[{name}]')
    return None


def rest_repo(owner, name):
    """owner/name of a REST path; None when gh fills {owner}/{repo} from the folder's repo."""
    owner, name = unbrace(owner), unbrace(name)
    if owner == '{owner}' or name == '{repo}':
        return None
    return f'{owner}/{name}'


def api_call(args, cwd, gh_policy):
    """`gh api` argv as a Merge (merge, auto-merge, enqueue, branch merge), 'retarget' for a
    base change, or None."""
    try:
        method, positional, fields, source = gh_policy.parse_api(args)
        path = unbrace(gh_policy.endpoint_path(positional[0]))
    except (ValueError, IndexError):
        if any(MERGEISH.search(a) for a in args):
            return Merge('api', cwd, problem='this gh api call could not be read')
        return None
    method = (method or ('POST' if fields or source is not None else 'GET')).upper()
    values = field_values(fields)
    rest = re.fullmatch(r'repos/([^/]+)/([^/]+)/pulls/([^/]+)/merge', path, re.IGNORECASE)
    if rest:
        if method in ('GET', 'HEAD') or not (method == 'PUT' or method.startswith('$')):
            return None  # only PUT merges; GET asks whether it merged
        owner, name, number = rest.groups()
        problem, repo = None, rest_repo(owner, name)
        if dynamic(repo):
            problem = 'the merge endpoint is not literal'
        elif source is not None:
            problem = 'a request body from --input cannot be checked'
        elif dynamic(values.get('sha')):
            problem = 'the sha field is not a literal SHA'
        return Merge('api', cwd, repo=repo, selector=number, number=int(number) if number.isdigit() else None,
                     sha=values.get('sha'), problem=problem, unknown=not number.isdigit())
    branch = re.fullmatch(r'repos/([^/]+)/([^/]+)/merges', path, re.IGNORECASE)
    if branch and method not in ('GET', 'HEAD'):
        repo = rest_repo(*branch.groups())
        problem = 'the merge endpoint is not literal' if dynamic(repo) else (
            'a request body from --input cannot be checked' if source is not None else None)
        base = values.get('base')
        return Merge('branch', cwd, repo=repo, branch_base=base, problem=problem or (
            'the base is not literal' if not base or dynamic(base) else None))
    if re.fullmatch(r'repos/[^/]+/[^/]+/pulls/[^/]+', path, re.IGNORECASE) and method not in ('GET', 'HEAD') \
            and 'base' in values:
        return 'retarget'
    if path.casefold() != 'graphql':
        return None
    documents = [unbrace(v) for k, v in values.items() if k == 'query']
    opaque = source is not None or any(v.startswith('@') for v in documents)
    if opaque:
        return Merge('graphql', cwd, problem='a GraphQL document read from a file cannot be checked')
    found = []
    for document in documents:
        names = gh_policy.mutation_fields(document)
        if names is None:
            if any(m in document for m in (*MERGE_MUTATIONS, 'mergeBranch')):
                return Merge('graphql', cwd, problem='this GraphQL document could not be read')
            continue
        if 'updatePullRequest' in names and 'baseRefName' in document:
            return 'retarget'
        hits = [n for n in names if n in MERGE_MUTATIONS or n == 'mergeBranch']
        if len(hits) > 1:
            return Merge('graphql', cwd, problem='one merge mutation per call')
        if hits:
            found.append((hits[0], document))
    if not found:
        return None
    if len(found) > 1:
        return Merge('graphql', cwd, problem='one merge mutation per call')
    name, document = found[0]
    if name == 'mergeBranch':
        node, base = graphql_input(document, 'repositoryId', values), graphql_input(document, 'base', values)
        problem = 'the repositoryId or base is not a literal' if not node or not base or dynamic(node) or dynamic(base) else None
        return Merge('branch', cwd, node=node, branch_base=base, problem=problem)
    node = graphql_input(document, 'pullRequestId', values)
    sha = graphql_input(document, 'expectedHeadOid', values)
    problem = None
    if not node or dynamic(node):
        problem = 'the pullRequestId is not a literal'
    elif dynamic(sha):
        problem = 'the expectedHeadOid is not a literal SHA'
    kind = MERGE_MUTATIONS[name]
    return Merge('graphql', cwd, node=node, sha=sha, auto=kind == 'auto', queue=kind == 'queue', problem=problem)


def strip_repo_flags(rest, options):
    """(repo, argv) with -R/--repo/--hostname words removed from the front."""
    repo = None
    while rest and (rest[0] in ('-R', '--repo', '--hostname') or rest[0].startswith(('--repo=', '--hostname=', '-R'))):
        flag = rest[0]
        name = 'hostname' if flag.startswith('--hostname') else 'repo'
        if '=' in flag or (flag.startswith('-R') and len(flag) > 2):
            options.setdefault(name, []).append(rest[:1])
            value, rest = (flag.split('=', 1)[1] if '=' in flag else flag[2:]), rest[1:]
        else:
            options.setdefault(name, []).append(rest[:2])
            value, rest = (rest[1] if len(rest) > 1 else None), rest[2:]
        if name == 'repo':
            repo = value
    return repo, rest


def is_retarget(rest):
    if rest[:2] != ['pr', 'edit']:
        return False
    return any(a in ('--base', '-B') or a.startswith(('--base=', '-B')) for a in rest[2:])


def bash_merges(command, cwd):
    invocations, gh_policy, preflight = gh_invocations(command, cwd)
    merges, retarget = [], False  # retarget: a base change seen BEFORE the merge, in shell order
    retries = []
    for args, where, env in invocations:
        options = {}
        repo, rest = strip_repo_flags(list(args), options)
        if rest[:1] == ['pr']:  # gh pr -R <repo> merge ...
            inner, tail = strip_repo_flags(rest[1:], options)
            repo, rest = inner or repo, ['pr', *tail]
        if 'GH_HOST' in env and (env['GH_HOST'] is None or env['GH_HOST'] not in ('github.com', 'api.github.com')):
            if env['GH_HOST'] is None and rest[:2] in (['pr', 'merge'], ['api']):
                merges.append(Merge('pr', where, problem='GH_HOST is not literal', env=env))
            continue  # another GitHub host: not ours to gate
        if repo is None and 'GH_REPO' in env:
            repo = env['GH_REPO'] if env['GH_REPO'] is not None else '$GH_REPO'
        if is_retarget(rest):
            retarget = True
            continue
        if rest[:2] == ['pr', 'merge']:
            merge = pr_merge(rest[2:], repo, where, env, options)
            if merge and not merge.problem and SHA.fullmatch(merge.sha or ''):
                key = (where, env, retarget, merge.repo, merge.selector, options)
                if key in retries:
                    continue
                retries.append(key)
        elif rest[:1] == ['api']:
            merge = api_call(rest[1:], where, gh_policy)
            if merge == 'retarget':
                retarget = True
                continue
        else:
            merge = None
        if merge:
            merge.retarget, merge.with_preflight = retarget, preflight
            merges.append(merge)
    return merges


def t3_merge(tool_input, cwd):
    if not isinstance(tool_input, dict):
        return Merge('t3', cwd, problem='unreadable tool input')
    number, repo = tool_input.get('number'), tool_input.get('repository')
    problem = None
    if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 1):
        problem = 'unreadable PR number'
    if repo is not None and not isinstance(repo, str):
        problem = 'unreadable repository'
    environment = tool_input.get('environmentId')
    sha = tool_input.get('expectedHeadSha')
    return Merge('t3', cwd, repo=repo or None, number=number if not problem else None, sha=sha if isinstance(sha, str) else None,
                 auto=tool_input.get('auto') is True, stack=tool_input.get('stack') is True, problem=problem,
                 environment=environment if environment else None)


# ---- target ----------------------------------------------------------------

class Unavailable(Refuse):
    """GitHub did not answer a lookup."""


def gh(args, cwd, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        error = Refuse if EVENT.get('static_t3') else Unavailable
        raise error('Blocked: the merge check ran out of time before starting the lookup. Retry the merge.')
    try:
        proc = subprocess.run(['gh', *args], cwd=cwd or None, capture_output=True, text=True, timeout=remaining)
    except subprocess.TimeoutExpired:
        raise Unavailable('Blocked: GitHub did not answer the merge check in time. A merge can wait a minute: retry it.')
    except OSError as exc:
        raise Refuse(f'Blocked: the merge check could not run gh ({exc.strerror or exc}). Fix gh, then retry the merge.')
    if proc.returncode:
        line = (proc.stderr.strip().splitlines() or ['no message'])[-1][:300]
        raise Unavailable(f'Blocked: the merge check could not read the PR from GitHub ({line}). '
                          'A merge can wait: retry once GitHub answers.')
    return proc.stdout


URL = re.compile(r'https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?', re.IGNORECASE)


def repo_owner(repo):
    if not repo or dynamic(repo):
        return None
    match = URL.fullmatch(repo) or re.fullmatch(r'(?:https?://github\.com/)?([^/\s]+)/([^/\s]+?)(?:\.git)?/?', repo)
    return match[1] if match else None


def default_branch(repo, cwd, deadline):
    """The repo's default branch, or None when GitHub cannot say. One lookup per repository
    per event, under its own limit, so a slow answer cannot use up the time the PR reads need
    (a side-branch PR passes without it; master/main is still treated as the default)."""
    key = repo.casefold()
    if key not in EVENT['defaults']:
        limit = min(time.monotonic() + EVENT['lookup_seconds'], deadline - EVENT['reserve_seconds'])
        try:
            name = gh(['api', f'repos/{repo}', '--jq', '.default_branch'], cwd, limit).strip()
        except Unavailable:
            name = ''
        EVENT['defaults'][key] = name if name and name != 'null' else None
    return EVENT['defaults'][key]


def into_default(base, default):
    """Does this base count as the default branch? Unknown base: yes (refused upstream)."""
    if default is None:
        return base in USUAL_DEFAULTS  # half outage: only the usual names are treated as default
    return base == default


def folder(merge, event_cwd, named):
    """Where the lookups run: the merge's folder, or the event's when that folder is not made yet."""
    if merge.cwd is None or os.path.isdir(merge.cwd):
        return merge.cwd
    if named:
        return event_cwd
    raise Refuse(f'Blocked: the folder this merge runs in ({merge.cwd}) does not exist yet when the check runs. '
                 'Name the repository: gh pr merge <N> -R <owner/repo> ..., or run the merge as its own command.')


def target(merge, deadline, event_cwd):
    """(repo, number, base, head, default, base commit) for an EtanHey merge, or None to allow."""
    selector, repo, number = merge.selector, merge.repo, merge.number
    url = URL.fullmatch(selector or '')
    if url:
        repo, number, selector = f'{url[1]}/{url[2]}', int(url[3]), None
    owner = repo_owner(repo)
    if owner and owner.casefold() != OWNER:
        return None  # another owner's repo: not ours to gate
    where = folder(merge, event_cwd, named=bool(repo))
    if merge.node:
        query = ('query($id:ID!){node(id:$id){... on PullRequest{number baseRefName headRefOid '
                 'repository{nameWithOwner defaultBranchRef{name}}}}}')
        data = json.loads(gh(['api', 'graphql', '-f', f'query={query}', '-f', f'id={merge.node}'], where, deadline))
        node = (data.get('data') or {}).get('node') or {}
        if not node.get('repository'):
            raise Refuse('Blocked: the merge check could not find that pullRequestId on GitHub. Check the id, then retry.')
        repo, number = node['repository']['nameWithOwner'], node['number']
        if (repo_owner(repo) or '').casefold() != OWNER:
            return None
        default = (node['repository'].get('defaultBranchRef') or {}).get('name') or None
        # No base commit here: on Codex a GraphQL merge is refused by human-confirm before this gate.
        return repo, number, node.get('baseRefName') or None, node.get('headRefOid'), default, None
    if not repo and where is None:
        raise Refuse('Blocked: the merge check cannot tell which repository this merge is in. '
                     'Name it: gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>.')
    view = ['pr', 'view'] + ([str(number)] if number else [selector] if selector else []) + (['-R', repo] if repo else [])
    data = json.loads(gh(view + ['--json', 'number,url,baseRefName,baseRefOid,headRefOid'], where, deadline))
    found = URL.fullmatch(data.get('url') or '')
    if not found:
        raise Refuse('Blocked: the merge check could not read the PR URL from GitHub. Retry the merge.')
    repo, number = f'{found[1]}/{found[2]}', int(data['number'])
    if found[1].casefold() != OWNER:
        return None
    return (repo, number, data.get('baseRefName') or None, data.get('headRefOid'),
            default_branch(repo, where, deadline), data.get('baseRefOid'))


def folder_repo(merge, deadline, event_cwd):
    """owner/name of the repo a merge with an unknown PR runs against, or None (other owner)."""
    if merge.repo:
        owner = repo_owner(merge.repo)
        if owner is None:
            raise Refuse(f'Blocked: the merge check cannot read the repository {merge.repo!r}. Write it literally.')
        return merge.repo if owner.casefold() == OWNER else None
    where = folder(merge, event_cwd, named=False)
    if where is None:
        raise Refuse('Blocked: the merge check cannot tell which repository this merge is in. ' + LOOP_HINT)
    name = gh(['repo', 'view', '--json', 'nameWithOwner', '--jq', '.nameWithOwner'], where, deadline).strip()
    return name if (repo_owner(name) or '').casefold() == OWNER else None


def branch_target(merge, deadline, event_cwd):
    """(repo, default) for a branch merge into an EtanHey repo, or None to allow."""
    if merge.node:
        query = 'query($id:ID!){node(id:$id){... on Repository{nameWithOwner defaultBranchRef{name}}}}'
        data = json.loads(gh(['api', 'graphql', '-f', f'query={query}', '-f', f'id={merge.node}'], merge.cwd, deadline))
        node = (data.get('data') or {}).get('node') or {}
        repo = node.get('nameWithOwner')
        if not repo:
            raise Refuse('Blocked: the merge check could not find that repositoryId on GitHub. Check the id, then retry.')
        if (repo_owner(repo) or '').casefold() != OWNER:
            return None
        return repo, (node.get('defaultBranchRef') or {}).get('name') or None
    owner = repo_owner(merge.repo)
    if owner and owner.casefold() != OWNER:
        return None
    repo = merge.repo or folder_repo(merge, deadline, event_cwd)
    if repo is None:
        return None
    return repo, default_branch(repo, folder(merge, event_cwd, named=True), deadline)


# ---- decision --------------------------------------------------------------

URL_OWNER = re.compile(r'https?://github\.com/([A-Za-z0-9][A-Za-z0-9-]*)/', re.IGNORECASE)


def literal_other_owner(merge):
    """True when the merge names, literally, a repo of another owner (checked before anything else,
    so a variable PR number in someone else's repo is not ours to refuse)."""
    url = URL_OWNER.match(merge.selector or '') if isinstance(merge.selector, str) else None
    owner = url[1] if url else repo_owner(merge.repo)
    return bool(owner) and owner.casefold() != OWNER


def next_merge(merge, repo, number, head):
    if merge.kind == 't3':
        return f'pull_request_merge with repository "{repo}", number {number}, expectedHeadSha "{head}", auto and stack off'
    return f'gh pr merge {number} -R {repo} --merge --match-head-commit {head}'


def installed_preflight():
    """The only merge-preflight the gate runs or trusts a receipt from."""
    return Path.home() / '.golems' / 'current' / 'scripts' / 'merge-preflight'


def receipt_path(repo, number):
    """The file scripts/merge-preflight writes for this repo and PR (same name there)."""
    owner, name = repo.lower().split('/')
    return Path.home() / '.golems' / 'preflight-receipts' / f'{owner}+{name}+{number}.json'


def read_receipt(path):
    """The receipt as a dict; OSError/ValueError for missing, a symlink, a folder, too big or not JSON.
    O_NONBLOCK: a FIFO in its place reads empty instead of hanging the hook."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        raw = handle.read(RECEIPT_MAX_BYTES + 1)
    if len(raw) > RECEIPT_MAX_BYTES:
        raise ValueError('too big')
    data = json.loads(raw.decode('utf-8'))
    if not isinstance(data, dict):
        raise ValueError('not an object')
    return data


def receipt_age(stamp):
    """Seconds since a receipt's time, or None when that is not a finite number."""
    if type(stamp) not in (int, float):
        return None
    try:
        stamp = float(stamp)  # an integer too large for a float is malformed, not a crash
    except OverflowError:
        return None
    return time.time() - stamp if math.isfinite(stamp) else None


def receipt_problem(repo, number, sha, base, base_commit):
    """None when a fresh green receipt covers this merge, else what is wrong with it.
    A clock set back can lengthen a receipt's life; nothing guards against that."""
    path = receipt_path(repo, number)
    try:
        receipt = read_receipt(path)
    except FileNotFoundError:
        return 'there is no preflight receipt for this PR'
    except (OSError, ValueError, RecursionError):
        return 'its receipt is unreadable (not a plain, small JSON file)'
    installed = installed_preflight()
    script = receipt.get('script')
    if receipt.get('repo') != repo.lower() or type(receipt.get('pr')) is not int or receipt['pr'] != number:
        return 'its receipt is for another PR'
    if receipt.get('head') != sha:
        return 'its receipt is for another head'
    if receipt.get('verdict') == 'RUNNING':
        return 'a preflight is still running or was killed: run it again'
    if receipt.get('verdict') not in GREEN:
        return f'its last run said {str(receipt.get("verdict"))[:40]}'
    age = receipt_age(receipt.get('time'))
    if age is None:
        return 'its receipt has no readable time'
    if age < 0:
        return 'its receipt is dated in the future'
    if age > RECEIPT_MAX_AGE:
        return f'its receipt is older than {RECEIPT_MAX_AGE // 60} minutes'
    if not installed.is_file() or script != os.path.realpath(installed):  # preflight records its real path
        return f'its receipt was not written by the installed merge-preflight ({PREFLIGHT_HINT})'
    if receipt.get('base') != base:  # base is GitHub's name, a string: anything else differs
        return 'its receipt is for another base branch'
    if receipt.get('base_commit') != base_commit:
        return 'its receipt is for an older base commit'
    return None


def run_preflight(repo, number, sha, env, deadline):
    preflight = installed_preflight()
    if not preflight.is_file():
        raise Refuse(f'Blocked: the installed merge-preflight is missing ({PREFLIGHT_HINT}). Ask the lead to reinstall golems, then retry.')
    extra = []
    if env.get(RULING_VAR):
        extra += ['--advisory-ruling', env[RULING_VAR]]
    if env.get(OWNER_VAR) == '1':
        extra.append('--codex-hooks-owner-present')
    scratch = Path.home() / '.golems' / 'merge-gate'  # preflight plans Codex hooks under <cwd>/docs.local
    scratch.mkdir(parents=True, exist_ok=True)
    remaining = deadline - time.monotonic()
    if remaining <= 1:
        raise Refuse('Blocked: the merge check ran out of time before preflight could run. A merge can wait a minute: retry it.')
    try:
        command = [sys.executable, '-B', str(preflight), repo, str(number), '--head', sha, *extra]
        with subprocess.Popen(command, cwd=scratch, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              start_new_session=True, env={**os.environ, 'GOLEMS_MERGE_GATE_PID': str(os.getpid())}) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=remaining)
            except subprocess.TimeoutExpired:
                # Signal our private group before reaping its leader, while
                # the child's PID still reserves the group ID.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise
    except subprocess.TimeoutExpired:
        raise Refuse(f'Blocked: merge-preflight did not finish within {BUDGET_SECONDS:.0f} s (a busy machine, no network, '
                     f'or GitHub is slow). A merge can wait a minute: run {PREFLIGHT_HINT} {repo} {number} --head {sha} '
                     'and retry the merge.')
    except OSError as exc:
        raise Refuse(f'Blocked: merge-preflight could not run ({exc.strerror or exc}). Ask the lead to reinstall golems.')
    return proc.returncode, (stdout + '\n' + stderr).splitlines()


def decide_branch(merge, deadline, event_cwd):
    found = branch_target(merge, deadline, event_cwd)
    if found is None:
        return
    repo, default = found
    if merge.problem:
        raise Refuse(f'Blocked: the merge check cannot read this branch merge in {repo} ({merge.problem}). '
                     'Open a PR and merge it with gh pr merge instead.')
    if into_default(merge.branch_base, default):
        raise Refuse(f'Blocked: a branch merge writes straight into {repo}\'s default branch with no PR, '
                     'so preflight cannot check it. Open a PR and merge it with gh pr merge.')


def decide(merge, deadline, static, event_cwd, landed):
    """Refuse or allow one merge. landed: the repos whose default branch an earlier merge in this call moves."""
    if literal_other_owner(merge):
        return  # another owner's repo, named literally: allowed before anything else
    if merge.kind == 'branch':
        return decide_branch(merge, deadline, event_cwd)
    if merge.kind == 't3' and merge.environment and not (merge.repo and merge.number):
        raise Refuse('Blocked: this merge runs on another machine (environmentId), so the PR cannot be read from '
                     'this folder. Give both repository and number.')
    if merge.problem and merge.kind == 'graphql' and not merge.node:
        raise Refuse(f'Blocked: this looks like a GitHub merge the check cannot read ({merge.problem}). '
                     'Use gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>.')
    if merge.problem and dynamic(merge.repo):
        raise Refuse(f'Blocked: the merge check cannot tell which repository this merges into ({merge.problem}). '
                     'Write the repository literally.')
    if merge.unknown:
        repo = folder_repo(merge, deadline, event_cwd)
        if repo is None:
            return
        raise Refuse(f'Blocked: the merge check cannot know which PR number this merges in {repo} (it comes from '
                     f'a variable, a read or another command). An unknown number is never let through. {LOOP_HINT}')
    if merge.problem and (merge.problem.startswith('more than') or merge.problem.endswith('has no value')):
        repo = folder_repo(merge, deadline, event_cwd)
        if repo is None:
            return
        raise Refuse(f'Blocked: the merge check cannot read which PR this merges in {repo} ({merge.problem}). '
                     'Name one PR per gh pr merge, and give every option its value.')
    found = target(merge, deadline, event_cwd)
    if found is None:
        return
    repo, number, base, head, default, base_commit = found
    if base is None:
        raise Refuse(f'Blocked: GitHub\'s answer for {repo}#{number} had no base branch, so the merge check cannot '
                     'tell where it merges. Retry once GitHub answers fully.')
    nxt = next_merge(merge, repo, number, head)
    if merge.retarget:  # before the base test: the base read now is not the one the merge will use
        raise Refuse(f'Blocked: this command changes a PR\'s base and merges in the same call, so the base the check '
                     f'reads is not the one the merge uses. Change the base first, then merge in a separate call. Next: {nxt}')
    if static and merge.kind == 't3' and default is None:
        # Codex T3 only: no side-branch pass on a guessed default (Bash and Claude keep USUAL_DEFAULTS).
        raise Refuse(f'Blocked: GitHub did not answer which branch is {repo}\'s default, so the merge check cannot '
                     f'tell whether {base} is a side branch. A merge can wait a minute: retry it. Next: {nxt}')
    if not into_default(base, default):
        return  # a stacked or side-branch merge: not into the default branch
    shown = default or base
    if merge.problem:
        raise Refuse(f'Blocked: the merge check cannot read this merge into {repo} {shown} ({merge.problem}). Next: {nxt}')
    if merge.auto or merge.queue:
        what = 'Auto-merge' if merge.auto else 'Merge-queue enrolment'
        raise Refuse(f'Blocked: {what} merges later, at a commit nobody checked. Wait for green, run '
                     f'{PREFLIGHT_HINT} {repo} {number} --head {head}, then: {nxt}')
    if merge.stack:
        raise Refuse('Blocked: a stack merge merges several PRs at once, outside the per-PR preflight. '
                     f'Merge each PR on its own. Next: {nxt}')
    if merge.delete:
        raise Refuse('Blocked: drop --delete-branch/-d. Deleting a base branch can close a stacked child PR for good; '
                     f'branch cleanup follows the workspace lifecycle contract. Next: {nxt}')
    if not merge.sha:
        flag = 'expectedHeadSha' if merge.kind == 't3' else 'sha' if merge.kind == 'api' else (
            'expectedHeadOid' if merge.kind == 'graphql' else '--match-head-commit')
        raise Refuse(f'Blocked: pin the commit you checked ({flag}). Run {PREFLIGHT_HINT} {repo} {number} --head {head}, '
                     f'then: {nxt}')
    if not SHA.fullmatch(merge.sha):
        raise Refuse(f'Blocked: the pinned commit must be the full 40-character lowercase SHA. Next: {nxt}')
    if not head or not SHA.fullmatch(head):
        raise Refuse(f'Blocked: GitHub\'s answer for {repo}#{number} had no readable head commit. '
                     'Retry once GitHub answers fully.')
    if merge.sha != head:  # from here on every refusal names one head: the pinned one, which is current
        raise Refuse(f'Blocked: {repo}#{number} moved from {merge.sha} to {head}. Look at what changed, then run '
                     f'{PREFLIGHT_HINT} {repo} {number} --head {head} and merge {head}: {nxt}')
    if static:
        if merge.admin:
            raise Refuse('Blocked: --admin needs merge-preflight to say ADMIN-ELIGIBLE, and this seat cannot run '
                         'preflight inside its hook time. Update the branch instead, or merge from a Claude seat.')
        if merge.with_preflight:
            raise Refuse(f'Blocked: this call runs merge-preflight and merges {repo}#{number} together. This check runs '
                         'before either, so it can only read an older receipt, never this run\'s. Run '
                         f'{PREFLIGHT_HINT} {repo} {number} --head {head} as its own call, then the merge alone in '
                         f'a separate call: {nxt}')
        if repo.casefold() in landed:
            raise Refuse(f'Blocked: this call merges more than one PR into {repo} {shown}. The first merge moves '
                         f'{shown}, so the preflight for #{number} no longer covers it. Merge one PR per call: '
                         f'after the first, run {PREFLIGHT_HINT} {repo} {number} --head {head} again, then: {nxt}')
        if not SHA.fullmatch(str(base_commit or '')):
            raise Refuse(f'Blocked: GitHub\'s answer for {repo}#{number} had no readable base commit, so nothing shows '
                         'that its preflight still covers the base. Retry once GitHub answers fully.')
        problem = receipt_problem(repo, number, merge.sha, base, base_commit)
        if problem:
            separate = ('as its own shell command' if merge.kind == 't3' else
                        'in a separate call (not chained with the merge: this check runs before either)')
            raise Refuse(f'Blocked: this seat cannot run merge-preflight inside its hook time, so a merge into {repo} '
                         f'{shown} needs a fresh MERGE-READY from it, and {problem}. Run {PREFLIGHT_HINT} {repo} '
                         f'{number} --head {merge.sha} {separate}, then repeat the merge: {nxt}')
        landed.add(repo.casefold())
        return
    code, lines = run_preflight(repo, number, merge.sha, merge.env, deadline)
    ready = code == 0 and any(line.startswith(('MERGE-READY', 'READY-WITH-NOTE')) for line in lines)
    if not ready:
        reasons = [line.strip().rstrip('.') for line in lines if line.startswith(('NOT READY', 'NOT-OK', 'NOTE'))]
        specific = [r for r in reasons if r != 'NOT READY'] or reasons or ['preflight did not print MERGE-READY']
        hint = ''
        if any('--advisory-ruling' in r for r in specific):
            hint = f' If the advisory failures have a ruling, repeat the merge prefixed {RULING_VAR}=<ruling URL>.'
        if any('OWNER-STEP' in r for r in specific):
            hint += f' With the owner present for /hooks, repeat the merge prefixed {OWNER_VAR}=1.'
        raise Refuse(f'Blocked: merge-preflight says {repo}#{number} is not ready at {merge.sha}: '
                     + ' | '.join(specific[:6]) + f'.{hint} Fix that, rerun {PREFLIGHT_HINT} {repo} {number} --head {merge.sha}, then: {nxt}')
    if merge.admin and 'ADMIN-ELIGIBLE: BEHIND only' not in [line.strip() for line in lines]:
        admin = next((line.strip() for line in lines if line.startswith('admin not allowed')), 'admin not allowed')
        raise Refuse(f'Blocked: --admin is allowed only when preflight says ADMIN-ELIGIBLE; it says "{admin}". '
                     f'Drop --admin. Next: {nxt}')


def evaluate(payload, static=False):
    started = time.monotonic()
    deadline = started + (STATIC_BUDGET_SECONDS if static else BUDGET_SECONDS)
    EVENT.update(defaults={}, static_t3=False, lookup_seconds=STATIC_LOOKUP_SECONDS if static else LOOKUP_SECONDS,
                 reserve_seconds=STATIC_RESERVE_SECONDS if static else RESERVE_SECONDS)
    name = payload.get('tool_name')
    cwd = payload.get('cwd') or os.getcwd()
    tool_input = payload.get('tool_input')
    if isinstance(name, str) and T3_MERGE.match(name):
        merges = [t3_merge(tool_input, cwd)]
        if static:  # one PR, no preflight, and a missing default must refuse
            EVENT.update(static_t3=True, reserve_seconds=0)
    elif name == 'Bash' and isinstance(tool_input, dict) and isinstance(tool_input.get('command'), str):
        command = tool_input['command']
        if not MERGEISH.search(command):
            return None
        try:
            merges = bash_merges(command, cwd)
        except Refuse:
            raise
        except BaseException:  # noqa: BLE001 - an unreadable command: refuse only a plausible merge
            if STRICT.search(command):
                raise Refuse('Blocked: this command may merge a PR, and the merge check could not read it. '
                             'Run the merge as its own plain, literal command: '
                             'gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>. ' + LOOP_HINT)
            return None
    else:
        return None
    landed = set()
    for merge in merges:
        decide(merge, deadline, static, cwd, landed)
    return None


def deny(reason):
    json.dump({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                      'permissionDecisionReason': reason}}, sys.stdout)
    return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    static = argv == ['--static']
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        json.dump({}, sys.stdout)
        return 0
    if not isinstance(payload, dict):
        json.dump({}, sys.stdout)
        return 0
    try:
        evaluate(payload, static)
    except Refuse as exc:
        return deny(str(exc))
    json.dump({}, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
