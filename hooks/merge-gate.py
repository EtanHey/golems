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
gh argv that reader reaches; it adds no shell parser of its own.

--static (the Codex path, inside a 10 s hook): every rule except running
preflight, because preflight takes 12-17 s on a ready golems PR.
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
import re  # noqa: E402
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
T3_MERGE = re.compile(r'^mcp__(t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__pull_request_merge$')
# Cheap screen: a call without these words cannot be a merge, so it never pays for parsing.
MERGEISH = re.compile(r'merge|enqueue', re.IGNORECASE)
# When the shell reader cannot read a command, refuse only if gh plausibly merges in it.
STRICT = re.compile(r'\bgh\b[^\n]*\b(?:merge|api)\b|mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest')
SHA = re.compile(r'[0-9a-f]{40}')
MERGE_MUTATIONS = {'mergePullRequest': None, 'enablePullRequestAutoMerge': 'auto', 'enqueuePullRequest': 'queue'}
# Self-attested preflight flags, exactly as an agent would pass them to preflight by hand.
RULING_VAR = 'MERGE_PREFLIGHT_ADVISORY_RULING'
OWNER_VAR = 'MERGE_PREFLIGHT_CODEX_HOOKS_OWNER_PRESENT'
PREFLIGHT_HINT = '~/.golems/current/scripts/merge-preflight'


class Refuse(Exception):
    """A deliberate refusal; its text is the reason shown to the agent."""


class Merge:
    def __init__(self, kind, cwd, repo=None, selector=None, number=None, node=None, sha=None,
                 delete=False, auto=False, queue=False, admin=False, stack=False, problem=None, env=None):
        self.kind, self.cwd, self.repo, self.selector, self.number, self.node = kind, cwd, repo, selector, number, node
        self.sha, self.delete, self.auto, self.queue, self.admin, self.stack = sha, delete, auto, queue, admin, stack
        self.problem, self.env = problem, env or {}


def dynamic(word):
    return isinstance(word, str) and ('$' in word or '`' in word or '\ue000' in word)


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


def gh_invocations(command, cwd):
    """[(argv after `gh`, cwd, literal bindings)] for every gh the shell would run."""
    commands, gh_policy = load_reader()
    seen, last = [], {}
    original = commands.assigned_bindings

    def bindings(*args, **kwargs):
        values = original(*args, **kwargs)
        last['values'] = values  # the gh call follows its own bindings with no recursion between
        return values

    def record(args, where, *rest, **kwargs):
        item = (list(args), where, {k: v for k, v in (last.get('values') or {}).items() if k in (RULING_VAR, OWNER_VAR)})
        if item not in seen:
            seen.append(item)
        return []

    commands.assigned_bindings, gh_policy.operations = bindings, record
    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        with commands.shell.policy_evaluation_deadline(5):
            commands.operations(command, cwd)
    return seen, gh_policy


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


def pr_merge(args, repo, cwd, env):
    """`gh pr merge` argv (gh 2.103 grammar, pflag spelling) as a Merge, or None."""
    flags, values, positional, problem, i = {}, {}, [], None, 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == '--':
            positional += args[i:]
            break
        if arg.startswith('--') and len(arg) > 2:
            name, eq, value = arg[2:].partition('=')
            if name in PR_VALUE:
                if not eq:
                    if i >= len(args):
                        return None  # gh refuses a missing value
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
                            return None
                        value = args[i]
                        i += 1
                    values[PR_SHORT_VALUE[char]] = value
                    break
                if char in PR_SHORT_BOOL:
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
    if flags.get('help') or flags.get('disable-auto'):
        return None  # help text, or turning auto-merge off: nothing merges
    if len(positional) > 1:
        return None  # gh accepts at most one selector and refuses the call
    repo = values.get('repo', repo)
    selector = positional[0] if positional else None
    sha = values.get('match-head-commit')
    if dynamic(repo) or dynamic(selector):
        problem = problem or 'the PR or repository is not literal'
    elif dynamic(sha):
        problem = problem or 'the --match-head-commit value is not a literal SHA'
    return Merge('pr', cwd, repo=repo, selector=selector, sha=sha, delete=flags.get('delete-branch', False),
                 auto=flags.get('auto', False), admin=flags.get('admin', False), problem=problem, env=env)


def field_values(fields):
    out = {}
    for _, value in fields:
        key, _, val = value.partition('=')
        out[key] = val
    return out


def graphql_input(document, name, values):
    """The literal value of one input field of the merge mutation, or None."""
    match = re.search(name + r'\s*:\s*(?:"([^"\\]*)"|\$([A-Za-z_]\w*))', document)
    if match:
        return match[1] if match[1] is not None else values.get(match[2])
    whole = re.search(r'\binput\s*:\s*\$([A-Za-z_]\w*)', document)
    if whole:
        return values.get(f'{whole[1]}[{name}]')
    return None


def api_merge(args, cwd, gh_policy):
    """`gh api` argv as a Merge when it merges, enables auto-merge or enqueues; else None."""
    try:
        method, positional, fields, source = gh_policy.parse_api(args)
        path = gh_policy.endpoint_path(positional[0])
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
        problem = None
        if any(dynamic(w) for w in (owner, name, number)) or not number.isdigit():
            problem = 'the merge endpoint is not literal'
        elif source is not None:
            problem = 'a request body from --input cannot be checked'
        elif dynamic(values.get('sha')):
            problem = 'the sha field is not a literal SHA'
        return Merge('api', cwd, repo=f'{owner}/{name}', number=int(number) if number.isdigit() else None,
                     sha=values.get('sha'), problem=problem)
    if path.casefold() != 'graphql':
        return None
    documents = [v.replace('\ue000', '{').replace('\ue001', '}') for k, v in values.items() if k == 'query']
    opaque = source is not None or any(v.startswith('@') for v in documents)
    if opaque:
        return Merge('graphql', cwd, problem='a GraphQL document read from a file cannot be checked')
    found = []
    for document in documents:
        names = gh_policy.mutation_fields(document)
        if names is None:
            if any(m in document for m in MERGE_MUTATIONS):
                return Merge('graphql', cwd, problem='this GraphQL document could not be read')
            continue
        hits = [n for n in names if n in MERGE_MUTATIONS]
        if len(hits) > 1:
            return Merge('graphql', cwd, problem='one merge mutation per call')
        if hits:
            found.append((hits[0], document))
    if not found:
        return None
    if len(found) > 1:
        return Merge('graphql', cwd, problem='one merge mutation per call')
    name, document = found[0]
    node = graphql_input(document, 'pullRequestId', values)
    sha = graphql_input(document, 'expectedHeadOid', values)
    problem = None
    if not node or dynamic(node):
        problem = 'the pullRequestId is not a literal'
    elif dynamic(sha):
        problem = 'the expectedHeadOid is not a literal SHA'
    kind = MERGE_MUTATIONS[name]
    return Merge('graphql', cwd, node=node, sha=sha, auto=kind == 'auto', queue=kind == 'queue', problem=problem)


def bash_merges(command, cwd):
    invocations, gh_policy = gh_invocations(command, cwd)
    merges = []
    for args, where, env in invocations:
        repo, rest = None, list(args)
        while rest and (rest[0] in ('-R', '--repo', '--hostname') or rest[0].startswith(('--repo=', '--hostname='))):
            flag = rest[0]
            value = flag.split('=', 1)[1] if '=' in flag else (rest[1] if len(rest) > 1 else None)
            rest = rest[1:] if '=' in flag else rest[2:]
            if flag.startswith(('-R', '--repo')):
                repo = value
        if rest[:2] == ['pr', 'merge']:
            merge = pr_merge(rest[2:], repo, where, env)
        elif rest[:1] == ['api']:
            merge = api_merge(rest[1:], where, gh_policy)
        else:
            merge = None
        if merge:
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
    sha = tool_input.get('expectedHeadSha')
    return Merge('t3', cwd, repo=repo or None, number=number if not problem else None, sha=sha if isinstance(sha, str) else None,
                 auto=tool_input.get('auto') is True, stack=tool_input.get('stack') is True, problem=problem)


# ---- target ----------------------------------------------------------------

def gh(args, cwd, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Refuse('Blocked: the merge check ran out of time before GitHub answered. A merge can wait a minute: retry it.')
    try:
        proc = subprocess.run(['gh', *args], cwd=cwd or None, capture_output=True, text=True, timeout=remaining)
    except subprocess.TimeoutExpired:
        raise Refuse('Blocked: GitHub did not answer the merge check in time. A merge can wait a minute: retry it.')
    except OSError as exc:
        raise Refuse(f'Blocked: the merge check could not run gh ({exc.strerror or exc}). Fix gh, then retry the merge.')
    if proc.returncode:
        line = (proc.stderr.strip().splitlines() or ['no message'])[-1][:300]
        raise Refuse(f'Blocked: the merge check could not read the PR from GitHub ({line}). A merge can wait: retry once GitHub answers.')
    return proc.stdout


URL = re.compile(r'https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?', re.IGNORECASE)


def repo_owner(repo):
    if not repo:
        return None
    match = URL.fullmatch(repo) or re.fullmatch(r'(?:https?://github\.com/)?([^/\s]+)/([^/\s]+?)(?:\.git)?/?', repo)
    return match[1] if match else None


def target(merge, deadline):
    """(repo, number, base, head, default) for an EtanHey merge, or None to allow."""
    selector, repo, number = merge.selector, merge.repo, merge.number
    url = URL.fullmatch(selector or '')
    if url:
        repo, number, selector = f'{url[1]}/{url[2]}', int(url[3]), None
    owner = repo_owner(repo)
    if owner and owner.casefold() != OWNER:
        return None  # another owner's repo: not ours to gate
    if merge.node:
        query = ('query($id:ID!){node(id:$id){... on PullRequest{number baseRefName headRefOid '
                 'repository{nameWithOwner defaultBranchRef{name}}}}}')
        data = json.loads(gh(['api', 'graphql', '-f', f'query={query}', '-f', f'id={merge.node}'], merge.cwd, deadline))
        node = (data.get('data') or {}).get('node') or {}
        if not node.get('repository'):
            raise Refuse('Blocked: the merge check could not find that pullRequestId on GitHub. Check the id, then retry.')
        repo, number = node['repository']['nameWithOwner'], node['number']
        if repo_owner(repo).casefold() != OWNER:
            return None
        default = (node['repository'].get('defaultBranchRef') or {}).get('name')
        return repo, number, node['baseRefName'], node['headRefOid'], default
    if not repo and merge.cwd is None:
        raise Refuse('Blocked: the merge check cannot tell which repository this merge is in. '
                     'Name it: gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>.')
    view = ['pr', 'view'] + ([str(number)] if number else [selector] if selector else []) + (['-R', repo] if repo else [])
    data = json.loads(gh(view + ['--json', 'number,url,baseRefName,headRefOid'], merge.cwd, deadline))
    found = URL.fullmatch(data.get('url') or '')
    if not found:
        raise Refuse('Blocked: the merge check could not read the PR URL from GitHub. Retry the merge.')
    repo, number = f'{found[1]}/{found[2]}', int(data['number'])
    if found[1].casefold() != OWNER:
        return None
    default = gh(['api', f'repos/{repo}', '--jq', '.default_branch'], merge.cwd, deadline).strip()
    return repo, number, data.get('baseRefName'), data.get('headRefOid'), default


# ---- decision --------------------------------------------------------------

def next_merge(merge, repo, number, head):
    if merge.kind == 't3':
        return f'pull_request_merge with repository "{repo}", number {number}, expectedHeadSha "{head}", auto and stack off'
    return f'gh pr merge {number} -R {repo} --merge --match-head-commit {head}'


def run_preflight(repo, number, sha, env, deadline):
    preflight = Path.home() / '.golems' / 'current' / 'scripts' / 'merge-preflight'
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
        proc = subprocess.run([sys.executable, '-B', str(preflight), repo, str(number), '--head', sha, *extra],
                              cwd=scratch, capture_output=True, text=True, timeout=remaining)
    except subprocess.TimeoutExpired:
        raise Refuse(f'Blocked: merge-preflight did not finish within {BUDGET_SECONDS:.0f} s (no network, or GitHub is slow). '
                     f'A merge can wait a minute: run {PREFLIGHT_HINT} {repo} {number} --head {sha} and retry the merge.')
    except OSError as exc:
        raise Refuse(f'Blocked: merge-preflight could not run ({exc.strerror or exc}). Ask the lead to reinstall golems.')
    return proc.returncode, (proc.stdout + '\n' + proc.stderr).splitlines()


def decide(merge, deadline, static):
    if merge.problem and merge.kind == 'graphql' and not merge.node:
        raise Refuse(f'Blocked: this looks like a GitHub merge the check cannot read ({merge.problem}). '
                     'Use gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>.')
    if merge.problem and (dynamic(merge.repo) or dynamic(merge.selector) or merge.problem.startswith(('the PR', 'the merge endpoint'))):
        raise Refuse(f'Blocked: the merge check cannot tell which PR this merges ({merge.problem}). '
                     'Write the PR number, repository and head SHA literally.')
    found = target(merge, deadline)
    if found is None:
        return
    repo, number, base, head, default = found
    if not default or base != default:
        return  # a stacked or side-branch merge: not into the default branch
    nxt = next_merge(merge, repo, number, head)
    if merge.problem:
        raise Refuse(f'Blocked: the merge check cannot read this merge into {repo} {default} ({merge.problem}). Next: {nxt}')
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
    if static:
        if merge.admin:
            raise Refuse('Blocked: --admin needs merge-preflight to say ADMIN-ELIGIBLE, and this seat cannot run '
                         'preflight inside its hook time. Update the branch instead, or merge from a Claude seat.')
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
    name = payload.get('tool_name')
    cwd = payload.get('cwd') or os.getcwd()
    tool_input = payload.get('tool_input')
    if isinstance(name, str) and T3_MERGE.match(name):
        merges = [t3_merge(tool_input, cwd)]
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
                             'gh pr merge <N> -R <owner/repo> --merge --match-head-commit <head SHA>.')
            return None
    else:
        return None
    for merge in merges:
        decide(merge, deadline, static)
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
