#!/usr/bin/env python3
"""merge-gate through its real entry points (the fail-closed launcher, and the Codex
adapter's human-confirm entry) with a fake gh and a fake INSTALLED merge-preflight."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Test-only override so the mutation runner can point the suite at a mutant copy.
HOOK = Path(os.environ.get('MERGE_GATE_HOOK') or REPO / 'hooks' / 'merge-gate.py')
LAUNCHER = REPO / 'scripts' / 'hooks' / 'fail-open.py'
CODEX = REPO / 'scripts' / 'hooks' / 'codex-policy-hook.py'
HEAD = '0123456789abcdef0123456789abcdef01234567'
OTHER = 'fedcba9876543210fedcba9876543210fedcba98'
BASE_OID = 'ba5e' * 10  # the default branch's commit, as GitHub reports it
READY = ['PR #5 head %s base master' % HEAD, 'OK ci app=1 source=1/1 completed/success', 'OK review-head',
         'admin not allowed', 'MERGE-READY (preflight passed, merge authority still required)']
NOT_READY = ['PR #5 head %s base master' % HEAD, 'NOT-OK ci app=1: MISSING', 'admin not allowed', 'NOT READY']

FAKE_GH = r'''#!{python}
import json, os, sys
state = json.load(open(os.environ['FAKE_GH_STATE']))
with open(state['log'], 'a') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\n')
if state.get('fail'):
    sys.stderr.write('error connecting to api.github.com\n'); sys.exit(1)
args = sys.argv[1:]
repo = None
while args and args[0] in ('-R', '--repo'):
    repo, args = args[1], args[2:]
if args[:2] == ['pr', 'view']:
    rest, sel, fields = args[2:], None, []
    i = 0
    while i < len(rest):
        if rest[i] in ('-R', '--repo'): repo = rest[i + 1]; i += 2; continue
        if rest[i] == '--json': fields = rest[i + 1].split(','); i += 2; continue
        sel = rest[i]; i += 1
    if sel and sel.startswith('https://'):
        parts = sel.split('/'); repo, number = parts[3] + '/' + parts[4], int(parts[6])
    elif sel and sel.isdigit():
        number = int(sel)
    else:
        number = state['branch_pr']
    repo = repo or state['cwd_repo']
    pr = state['prs'].get('%s#%d' % (repo, number))
    if pr is None:
        sys.stderr.write('no pull requests found\n'); sys.exit(1)
    answer = {'number': number, 'url': 'https://github.com/%s/pull/%d' % (repo, number),
              'baseRefName': pr['base'], 'headRefOid': pr['head'], 'baseRefOid': pr.get('base_oid')}
    print(json.dumps({k: v for k, v in answer.items() if k in fields}))  # gh answers only what --json asks
elif args[:2] == ['repo', 'view']:
    print(state['cwd_repo'])
elif args[:1] == ['api'] and args[1] == 'graphql':
    node_id = [a[3:] for a in args if a.startswith('id=')][0]
    if node_id in state.get('repo_nodes', {}):
        repo = state['repo_nodes'][node_id]
        print(json.dumps({'data': {'node': {'nameWithOwner': repo, 'defaultBranchRef': {'name': state['default'][repo]}}}}))
        sys.exit(0)
    key = state['nodes'].get(node_id)
    if key is None:
        print(json.dumps({'data': {'node': None}})); sys.exit(0)
    repo, number = key.split('#'); pr = state['prs'][key]
    print(json.dumps({'data': {'node': {'number': int(number), 'baseRefName': pr['base'], 'headRefOid': pr['head'],
        'repository': {'nameWithOwner': repo, 'defaultBranchRef': {'name': state['default'][repo]}}}}}))
elif args[:1] == ['api'] and args[1].startswith('repos/'):
    import time
    time.sleep(state.get('default_delay', 0))  # a slow repository endpoint
    if state.get('fail_default'):  # half outage: the PR reads, the repo lookup does not
        sys.stderr.write('HTTP 502: Bad Gateway\n'); sys.exit(1)
    print(state['default'][args[1][len('repos/'):]])
else:
    sys.stderr.write('fake gh: unexpected call\n'); sys.exit(1)
'''

FAKE_PREFLIGHT = r'''#!{python}
import json, os, sys, time
spec = json.load(open(os.environ['FAKE_PREFLIGHT']))
with open(spec['log'], 'a') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'who': spec.get('who', 'installed')}) + '\n')
time.sleep(spec.get('sleep', 0))
print('\n'.join(spec['out']))
sys.exit(spec['rc'])
'''


class Fixture:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root, self.home, self.bin, self.work = root, root / 'home', root / 'bin', root / 'work'
        for d in (self.home, self.bin, self.work):
            d.mkdir()
        self.gh_log, self.pf_log = root / 'gh.log', root / 'preflight.log'
        self.gh_log.write_text('')
        self.pf_log.write_text('')
        gh = self.bin / 'gh'
        gh.write_text(FAKE_GH.replace('{python}', sys.executable))
        gh.chmod(0o755)
        installed = self.home / '.golems' / 'current' / 'scripts' / 'merge-preflight'
        installed.parent.mkdir(parents=True)
        installed.write_text(FAKE_PREFLIGHT.replace('{python}', sys.executable))
        installed.chmod(0o755)
        # Decoys: a preflight on PATH and one in the working folder must never run.
        for decoy in (self.bin / 'merge-preflight', self.work / 'scripts' / 'merge-preflight', self.work / 'merge-preflight'):
            decoy.parent.mkdir(parents=True, exist_ok=True)
            decoy.write_text(FAKE_PREFLIGHT.replace('{python}', sys.executable).replace(
                "spec.get('who', 'installed')", "'decoy'"))
            decoy.chmod(0o755)
        self.state = {'log': str(self.gh_log), 'fail': False, 'cwd_repo': 'EtanHey/golems', 'branch_pr': 5,
                      'default': {'EtanHey/golems': 'master', 'EtanHey/brainlayer': 'main'},
                      'prs': {'EtanHey/golems#5': {'base': 'master', 'head': HEAD, 'base_oid': BASE_OID},
                              'EtanHey/golems#6': {'base': 'feat/parent', 'head': HEAD},
                              'EtanHey/brainlayer#7': {'base': 'main', 'head': HEAD, 'base_oid': BASE_OID},
                              'octo/widgets#3': {'base': 'main', 'head': HEAD}},
                      'nodes': {'PR_kw5': 'EtanHey/golems#5', 'PR_kw6': 'EtanHey/golems#6'},
                      'repo_nodes': {'R_golems': 'EtanHey/golems'}}
        self.state['default']['octo/widgets'] = 'main'
        self.preflight = {'log': str(self.pf_log), 'rc': 0, 'out': READY}

    def env(self):
        state, spec = self.root / 'state.json', self.root / 'preflight.json'
        state.write_text(json.dumps(self.state))
        spec.write_text(json.dumps(self.preflight))
        return {'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.home),
                'FAKE_GH_STATE': str(state), 'FAKE_PREFLIGHT': str(spec)}

    def receipt(self, number=5, repo='etanhey/golems', **fields):
        """The receipt merge-preflight leaves, fresh and green unless fields say otherwise."""
        path = self.home / '.golems' / 'preflight-receipts' / f'{repo.replace("/", "+")}+{number}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        receipt = {'repo': repo, 'pr': number, 'head': HEAD, 'base': 'master', 'base_commit': BASE_OID,
                   'verdict': 'MERGE-READY', 'time': time.time(),
                   'script': os.path.realpath(self.home / '.golems' / 'current' / 'scripts' / 'merge-preflight')}
        receipt.update(fields)
        path.write_text(json.dumps(receipt))
        return path

    def gh_calls(self):
        return [json.loads(line) for line in self.gh_log.read_text().splitlines()]

    def preflight_calls(self):
        return [json.loads(line) for line in self.pf_log.read_text().splitlines()]


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.tmp.cleanup)

    def claude(self, tool_name='Bash', tool_input=None, command=None, cwd=None, *, env=None):
        """The manifest's registration: python3 -I -B fail-open.py --fail-closed --budget 44 merge-gate.py."""
        event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(cwd or self.fx.work),
                 'tool_name': tool_name, 'tool_input': tool_input if tool_input is not None else {'command': command}}
        proc = subprocess.run([sys.executable, '-I', '-B', str(LAUNCHER), '--fail-closed', '--budget', '44', str(HOOK)],
                              input=json.dumps(event), capture_output=True, text=True, cwd=cwd or self.fx.work,
                              env=env or self.fx.env(), timeout=60)
        return self.verdict(proc)

    def codex(self, command, cwd=None, *, env=None):
        """Codex's Bash event, through the already-registered human-confirm entry."""
        event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(cwd or self.fx.work),
                 'tool_name': 'Bash', 'tool_input': {'command': command}, 'model': 'gpt', 'turn_id': '1'}
        proc = subprocess.run([sys.executable, '-I', '-B', str(CODEX), 'human-confirm'], input=json.dumps(event),
                              capture_output=True, text=True, cwd=cwd or self.fx.work, env=env or self.fx.env(), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        decision = out.get('hookSpecificOutput', {})
        return ('deny', decision['permissionDecisionReason']) if decision.get('permissionDecision') == 'deny' else ('allow', '')

    def verdict(self, proc):
        out = json.loads(proc.stdout or '{}')
        decision = out.get('hookSpecificOutput', {})
        if decision.get('permissionDecision') == 'deny':
            self.assertEqual(proc.returncode, 2, proc.stdout)
            return 'deny', decision['permissionDecisionReason']
        self.assertEqual((proc.returncode, proc.stderr), (0, ''), proc.stdout)
        return 'allow', ''

    def assertDenied(self, result, *needles):
        self.assertEqual(result[0], 'deny', result)
        for needle in needles:
            self.assertIn(needle, result[1])

    def assertAllowed(self, result):
        self.assertEqual(result, ('allow', ''))

    def assertNoPreflight(self):
        self.assertEqual(self.fx.preflight_calls(), [])

    def assertInstalledPreflight(self, *argv):
        calls = self.fx.preflight_calls()
        self.assertEqual([c['who'] for c in calls], ['installed'], calls)
        self.assertEqual(calls[0]['argv'], list(argv))


class GhPrMerge(Base):
    def test_unpinned_merge_is_refused_with_the_exact_next_command(self):
        result = self.claude(command='gh pr merge 5 --merge')
        self.assertDenied(result, 'pin the commit', f'merge-preflight EtanHey/golems 5 --head {HEAD}',
                          f'gh pr merge 5 -R EtanHey/golems --merge --match-head-commit {HEAD}')
        self.assertNoPreflight()

    def test_not_ready_pinned_merge_repeats_preflight_reason(self):
        self.fx.preflight.update(rc=1, out=NOT_READY)
        result = self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}')
        self.assertDenied(result, 'NOT-OK ci app=1: MISSING', 'not ready')
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_ready_pinned_merge_passes_and_runs_only_the_installed_preflight(self):
        self.assertAllowed(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)
        self.assertEqual(self.fx.preflight_calls()[0]['cwd'], os.path.realpath(self.fx.home / '.golems' / 'merge-gate'))

    def test_ready_output_without_exit_zero_is_still_refused(self):
        self.fx.preflight.update(rc=1)
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'), 'not ready')

    def test_spellings_url_repo_flag_root_repo_flag_chain_and_cd(self):
        spellings = [
            f'gh pr merge https://github.com/EtanHey/golems/pull/5 --merge --match-head-commit {HEAD}',
            f'gh pr merge 5 --repo EtanHey/golems -m --match-head-commit={HEAD}',
            f'gh -R EtanHey/golems pr merge 5 --squash --match-head-commit {HEAD}',
            f'git fetch origin && gh pr merge 5 --merge --match-head-commit {HEAD} && git log -1',
            f'cd {self.fx.work} && gh pr merge --merge --match-head-commit {HEAD}',
            f'timeout 60 gh pr merge 5 --merge --match-head-commit {HEAD}',
            f'bash -c "gh pr merge 5 --merge --match-head-commit {HEAD}"',
        ]
        for command in spellings:
            with self.subTest(command=command):
                self.fx.pf_log.write_text('')
                self.assertAllowed(self.claude(command=command))
                self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)
        for command in spellings:
            with self.subTest(unpinned=command):
                unpinned = command.replace(f' --match-head-commit {HEAD}', '').replace(f' --match-head-commit={HEAD}', '')
                self.assertDenied(self.claude(command=unpinned), 'pin the commit')

    def test_cd_changes_which_repository_is_resolved(self):
        self.claude(command=f'cd {self.fx.root} && gh pr merge 5 --merge')
        self.assertEqual(self.fx.gh_calls()[0]['cwd'], os.path.realpath(self.fx.root))

    def test_delete_branch_is_refused_in_every_spelling(self):
        for flag in ('--delete-branch', '-d', '-md', '--delete-branch=true'):
            with self.subTest(flag=flag):
                self.assertDenied(self.claude(command=f'gh pr merge 5 --merge {flag} --match-head-commit {HEAD}'),
                                  'drop --delete-branch/-d', 'stacked child PR')
        self.assertNoPreflight()
        self.fx.preflight.update(out=READY)
        self.assertAllowed(self.claude(command=f'gh pr merge 5 --merge --delete-branch=false --match-head-commit {HEAD}'))

    def test_auto_merge_is_refused(self):
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --auto --match-head-commit {HEAD}'),
                          'Auto-merge merges later')
        self.assertNoPreflight()

    def test_disable_auto_is_not_a_merge(self):
        self.assertAllowed(self.claude(command='gh pr merge 5 --disable-auto'))
        self.assertEqual(self.fx.gh_calls(), [])

    def test_admin_needs_admin_eligible_from_preflight(self):
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --admin --match-head-commit {HEAD}'),
                          'ADMIN-ELIGIBLE', 'admin not allowed')
        self.fx.preflight.update(out=READY[:3] + ['ADMIN-ELIGIBLE: BEHIND only', READY[-1]])
        self.assertAllowed(self.claude(command=f'gh pr merge 5 --merge --admin --match-head-commit {HEAD}'))

    def test_short_or_wrong_case_sha_is_refused(self):
        self.assertDenied(self.claude(command='gh pr merge 5 --merge --match-head-commit 0123456'), 'full 40-character')
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD.upper()}'), 'full 40-character')

    def test_a_stale_pin_is_refused_by_name_with_one_head(self):
        """The PR moved from OTHER to HEAD: refused before preflight, on both paths, and both printed
        commands carry the current head."""
        self.fx.receipt(head=OTHER)
        for path in ('claude', 'codex'):
            with self.subTest(path=path):
                command = f'gh pr merge 5 --merge --match-head-commit {OTHER}'
                result = self.claude(command=command) if path == 'claude' else self.codex(command)
                self.assertDenied(result, f'EtanHey/golems#5 moved from {OTHER} to {HEAD}', 'Look at what changed',
                                  f'merge-preflight EtanHey/golems 5 --head {HEAD} and merge {HEAD}',
                                  f'gh pr merge 5 -R EtanHey/golems --merge --match-head-commit {HEAD}')
                self.assertEqual(set(re.findall(r'\b[0-9a-f]{40}\b', result[1].split(' Look at')[1])), {HEAD})
        self.assertNoPreflight()

    def test_non_literal_pr_or_sha_is_refused(self):
        self.assertDenied(self.claude(command='gh pr merge $PR --merge'), 'never let through')
        self.assertDenied(self.claude(command='gh pr merge 5 --merge --match-head-commit "$(git rev-parse HEAD)"'),
                          'not a literal SHA')
        # A literal binding earlier in the same command is resolved, as the shell would.
        self.assertAllowed(self.claude(command=f'SHA={HEAD}; gh pr merge 5 --merge --match-head-commit $SHA'))

    def test_advisory_ruling_and_owner_present_reach_preflight(self):
        self.assertAllowed(self.claude(
            command=f'MERGE_PREFLIGHT_ADVISORY_RULING=https://example.test/r/1 MERGE_PREFLIGHT_CODEX_HOOKS_OWNER_PRESENT=1 '
                    f'gh pr merge 5 --merge --match-head-commit {HEAD}'))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD, '--advisory-ruling',
                                      'https://example.test/r/1', '--codex-hooks-owner-present')

    def test_owner_step_refusal_names_the_prefix(self):
        self.fx.preflight.update(rc=1, out=['NOT READY: OWNER-STEP: codex hook definitions change on mbp', 'NOT READY'])
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'),
                          'OWNER-STEP', 'MERGE_PREFLIGHT_CODEX_HOOKS_OWNER_PRESENT=1')


class Silent(Base):
    def test_non_default_base_passes_silently(self):
        self.assertAllowed(self.claude(command='gh pr merge 6 --merge -d'))
        self.assertNoPreflight()

    def test_other_owners_pass_without_any_github_call(self):
        for command in ('gh pr merge 3 -R octo/widgets --merge -d --auto',
                        'gh pr merge https://github.com/octo/widgets/pull/3 --auto',
                        'gh api -X PUT repos/octo/widgets/pulls/3/merge'):
            with self.subTest(command=command):
                self.assertAllowed(self.claude(command=command))
        self.assertEqual(self.fx.gh_calls(), [])

    def test_help_passes(self):
        for command in ('gh pr merge --help', 'gh pr merge 5 -h'):
            self.assertAllowed(self.claude(command=command))
        self.assertEqual(self.fx.gh_calls(), [])

    def test_merge_text_that_is_not_run_passes(self):
        texts = [
            'git commit -m "docs: use gh pr merge 5 --auto --delete-branch"',
            "grep -rn 'gh pr merge' skills/",
            'echo "next: gh pr merge 5 --merge"',
            "printf '%s\\n' 'gh pr merge 5'",
            'cat <<EOF > notes.md\ngh pr merge 5 --auto -d\nEOF',
            'rg "gh api -X PUT repos/EtanHey/golems/pulls/5/merge"',
            'gh pr view 5 --json mergeable,mergeStateStatus',
            'git merge --ff-only origin/master',
            'gh api repos/EtanHey/golems/pulls/5/merge',
        ]
        for command in texts:
            with self.subTest(command=command):
                self.assertAllowed(self.claude(command=command))
        self.assertNoPreflight()
        self.assertEqual(self.fx.gh_calls(), [])

    def test_other_tools_pass(self):
        self.assertAllowed(self.claude(tool_name='Write', tool_input={'file_path': 'x.md', 'content': 'gh pr merge 5'}))


class ApiMerges(Base):
    def test_rest_merge_needs_sha_and_ready_preflight(self):
        self.assertDenied(self.claude(command='gh api -X PUT repos/EtanHey/golems/pulls/5/merge -f merge_method=merge'),
                          'pin the commit you checked (sha)')
        self.assertAllowed(self.claude(command=f'gh api -X PUT repos/EtanHey/golems/pulls/5/merge -f sha={HEAD}'))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_rest_merge_from_an_input_file_is_refused(self):
        self.assertDenied(self.claude(command='gh api -X PUT repos/EtanHey/golems/pulls/5/merge --input body.json'),
                          '--input')

    def graphql(self, document, *fields):
        return "gh api graphql -f query='" + document + "' " + ' '.join(fields)

    def test_graphql_merge_needs_expected_head_and_ready_preflight(self):
        unpinned = self.graphql('mutation { mergePullRequest(input: {pullRequestId: "PR_kw5"}) { clientMutationId } }')
        self.assertDenied(self.claude(command=unpinned), 'expectedHeadOid')
        pinned = self.graphql('mutation($id: ID!, $sha: GitObjectID!) { mergePullRequest(input: {pullRequestId: $id, '
                              'expectedHeadOid: $sha}) { clientMutationId } }', '-f id=PR_kw5', f'-f sha={HEAD}')
        self.assertAllowed(self.claude(command=pinned))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_graphql_auto_merge_and_queue_are_refused(self):
        auto = self.graphql('mutation { enablePullRequestAutoMerge(input: {pullRequestId: "PR_kw5"}) { clientMutationId } }')
        self.assertDenied(self.claude(command=auto), 'Auto-merge merges later')
        queue = self.graphql('mutation { enqueuePullRequest(input: {pullRequestId: "PR_kw5"}) { clientMutationId } }')
        self.assertDenied(self.claude(command=queue), 'Merge-queue enrolment')
        self.assertNoPreflight()

    def test_graphql_merge_into_a_side_branch_passes(self):
        doc = 'mutation { mergePullRequest(input: {pullRequestId: "PR_kw6"}) { clientMutationId } }'
        self.assertAllowed(self.claude(command=self.graphql(doc)))

    def test_graphql_document_that_cannot_be_read_is_refused(self):
        self.assertDenied(self.claude(command='gh api graphql -F query=@merge.graphql'), 'cannot be checked')


class T3Tool(Base):
    TOOL = 'mcp__t3-code__pull_request_merge'

    def test_ready_pinned_t3_merge_passes(self):
        self.assertAllowed(self.claude(self.TOOL, {'repository': 'EtanHey/golems', 'number': 5, 'expectedHeadSha': HEAD}))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_t3_branch_pr_resolves_from_cwd(self):
        self.assertAllowed(self.claude(self.TOOL, {'expectedHeadSha': HEAD}))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_t3_short_pin_auto_and_stack_are_refused(self):
        base = {'repository': 'EtanHey/golems', 'number': 5}
        self.assertDenied(self.claude(self.TOOL, {**base, 'expectedHeadSha': HEAD[:7]}), 'full 40-character')
        self.assertDenied(self.claude(self.TOOL, {**base, 'expectedHeadSha': HEAD, 'auto': True}), 'Auto-merge')
        self.assertDenied(self.claude(self.TOOL, {**base, 'expectedHeadSha': HEAD, 'stack': True}), 'stack merge')
        self.assertNoPreflight()

    def test_t3_not_ready_is_refused_with_the_t3_next_step(self):
        self.fx.preflight.update(rc=1, out=NOT_READY)
        self.assertDenied(self.claude(self.TOOL, {'repository': 'EtanHey/golems', 'number': 5, 'expectedHeadSha': HEAD}),
                          'NOT-OK ci', f'expectedHeadSha "{HEAD}"')

    def test_t3_direct_server_name_is_gated_too(self):
        self.assertDenied(self.claude('mcp__t3_code_direct__pull_request_merge',
                                      {'repository': 'EtanHey/golems', 'number': 5, 'expectedHeadSha': HEAD, 'auto': True}),
                          'Auto-merge')

    def test_t3_other_owner_passes(self):
        self.assertAllowed(self.claude(self.TOOL, {'repository': 'octo/widgets', 'number': 3, 'expectedHeadSha': 'x', 'auto': True}))


class CannotAnswer(Base):
    def test_github_error_refuses_with_its_reason(self):
        self.fx.state['fail'] = True
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'),
                          'error connecting to api.github.com', 'retry')

    def test_preflight_error_refuses_with_its_reason(self):
        self.fx.preflight.update(rc=2, out=['NOT READY: HTTP 502 from api.github.com'])
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'), 'HTTP 502')

    def test_missing_installed_preflight_refuses(self):
        (self.fx.home / '.golems' / 'current' / 'scripts' / 'merge-preflight').unlink()
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {HEAD}'),
                          'installed merge-preflight is missing')
        self.assertEqual(self.fx.preflight_calls(), [])  # never falls back to PATH or the folder

    def test_preflight_time_out_refuses(self):
        spec = importlib.util.spec_from_file_location('merge_gate_under_test', HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        gate.BUDGET_SECONDS = 3
        self.fx.preflight.update(sleep=10)
        env = self.fx.env()
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            started = time.monotonic()
            with self.assertRaises(gate.Refuse) as caught:
                gate.evaluate({'tool_name': 'Bash', 'cwd': str(self.fx.work),
                               'tool_input': {'command': f'gh pr merge 5 --merge --match-head-commit {HEAD}'}})
            self.assertLess(time.monotonic() - started, 8)
        finally:
            for k, v in saved.items():
                os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
        self.assertIn('did not finish', str(caught.exception))
        self.assertIn('busy machine', str(caught.exception))
        self.assertNotIn('reinstall', str(caught.exception))

    def test_unreadable_command_refuses_only_a_plausible_merge(self):
        self.assertDenied(self.claude(command='gh pr merge 5 --merge "unterminated'), 'could not read it')
        self.assertAllowed(self.claude(command='echo "it merged" "unterminated'))


class OtherOwnerFirst(Base):
    """Item 1: a repo of another owner, named literally, passes before the PR number is read."""

    def test_variable_number_in_another_owners_repo_passes_without_github(self):
        for command in ('gh pr merge $PR -R octo/widgets --auto -d',
                        'gh pr merge "$(cat n.txt)" --repo=octo/widgets --merge',
                        'gh pr merge https://github.com/octo/widgets/pull/$N --auto',
                        'while read n; do gh pr merge "$n" -R octo/widgets --auto; done < prs.txt',
                        'GH_REPO=octo/widgets gh pr merge $PR --auto',
                        'gh pr merge 3 4 -R octo/widgets --merge'):
            with self.subTest(command=command):
                self.assertAllowed(self.claude(command=command))
        self.assertEqual(self.fx.gh_calls(), [])

    def test_another_owners_t3_merge_passes_even_with_an_environment(self):
        self.assertAllowed(self.claude(T3Tool.TOOL, {'repository': 'octo/widgets', 'environmentId': 'env-2',
                                                     'expectedHeadSha': 'x', 'auto': True}))

    def test_clone_of_another_owners_repo_passes_after_the_lookup(self):  # N4: owner check after the lookup
        self.fx.state['cwd_repo'] = 'octo/widgets'
        self.fx.state['branch_pr'] = 3
        self.assertAllowed(self.claude(command='gh pr merge 3 --auto -d'))
        self.assertAllowed(self.claude(command='gh pr merge --auto -d'))
        self.assertIn(['pr', 'view'], [c['argv'][:2] for c in self.fx.gh_calls()])
        self.assertNoPreflight()


class LiteralLoops(Base):
    """Item 2: a loop over literal numbers is checked once per number, each by its own base."""

    def test_each_value_is_checked_by_its_own_base(self):
        for command in ('for n in 6 5; do gh pr merge "$n" --merge; done',
                        'for n in 6 5\ndo\n  gh pr merge $n --squash\ndone',
                        'for n in {5..6}; do gh pr merge $n --merge; done'):
            with self.subTest(command=command):
                self.assertDenied(self.claude(command=command), 'pin the commit', 'EtanHey/golems 5')
        self.assertDenied(self.claude(command='for n in 6 5; do gh pr merge ${n} --merge -d; done'), 'drop --delete-branch')

    def test_a_loop_over_side_branch_prs_passes(self):
        self.assertAllowed(self.claude(command='for n in 6; do gh pr merge "$n" --merge -d; done'))
        self.assertIn(['pr', 'view', '6'], [c['argv'][:3] for c in self.fx.gh_calls()])

    def test_a_pinned_loop_runs_preflight_for_the_default_branch_pr(self):
        self.assertAllowed(self.claude(command=f'for n in 5 6; do gh pr merge "$n" --merge --match-head-commit {HEAD}; done'))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)


class LoopScope(Base):
    """A loop's values count only inside its own do ... done, for a `for` at command position,
    when nothing else in the command binds the name. Otherwise the number is unknown."""
    UNSCOPED = [
        'for n in 6 7; do gh pr merge $n --squash; done; gh pr list --base master | while read n; do gh pr merge $n --squash; done',
        'for n in 6; do gh pr merge $n -R EtanHey/golems --squash; done; gh pr list | while read n; do '
        'gh pr merge $n -R EtanHey/golems --squash; done',
        'for n in 6; do echo $n; done; while read n; do gh pr merge "$n" --squash; done < prs.txt',
        'for n in 6; do :; done; read n < pr.txt; gh pr merge $n --squash',
        'for n in 6; do :; done; n=5; gh pr merge $n --squash',
        'for n in 6 7; do n=5; gh pr merge $n --squash; done',
        'for n in 10 11; do n=$((n-5)); gh pr merge $n --squash; done',
        'for n in 10 11; do let n=n-5; gh pr merge $n --squash; done',
        'for n in 10 11; do ((n-=5)); gh pr merge $n --squash; done',
        'for n in 6 7; do read n < pr.txt; gh pr merge $n --squash; done',
        'for n in 6 7; do n=$(cat pr.txt); gh pr merge $n --squash; done',
        'for n in 6 7; do mapfile -t n < pr.txt; gh pr merge $n --squash; done',
        'for n in 6 7; do printf -v n %s 5; gh pr merge $n --squash; done',
        'for n in 6; do gh pr merge $n --squash; done; gh pr merge $n --squash',
        'echo for n in 6 7; gh pr list | while read n; do gh pr merge $n --squash; done',
        "git commit -m 'loop for n in 6 7' && cat prs.txt | while read n; do gh pr merge $n --squash; done",
        "bash -c 'for n in 6 7; do gh pr merge $n --squash; done'",
        'for n in 6 7; do bash <<EOF\ngh pr merge $n --squash\nEOF\ndone',
        'for n in {1..60}; do gh pr merge $n --squash; done',
        # `for` as an argument, then the do ... done of a while: not a for loop
        'cat prs.txt | while echo for n in 6; do gh pr merge $n --squash; done',
        # a second, non-literal loop binds the same name
        'for n in $(cat prs.txt); do :; done; for n in 6; do gh pr merge $n --squash; done',
    ]

    def setUp(self):
        super().setUp()
        self.fx.state['prs']['EtanHey/golems#7'] = {'base': 'feat/other', 'head': HEAD}

    def test_a_name_bound_outside_its_loop_is_unknown(self):
        for command in self.UNSCOPED:
            with self.subTest(command=command):
                self.assertDenied(self.claude(command=command), 'never let through')
        self.assertNoPreflight()

    def test_the_same_holds_for_codex(self):
        for command in self.UNSCOPED[:6] + self.UNSCOPED[14:16]:
            with self.subTest(command=command):
                self.assertDenied(self.codex(command), 'never let through')

    def test_scoped_literal_loops_still_pass(self):
        for command in ('for n in 6 7; do gh pr merge "$n" --squash; done',
                        'for n in {6..7}; do gh pr merge $n --squash; done | tail -1',
                        'for n in 6; do gh pr merge $n -d; done; for n in 7; do gh pr merge $n -d; done',
                        'for r in EtanHey/golems; do for n in 6 7; do gh pr merge $n -R $r --squash; done; done',
                        "for n in 6 7; do gh pr merge $n --squash --body 'merged $n'; done",
                        'for pr in 6 7; do gh pr view $pr --json number | head -n 1; gh pr merge "$pr" --squash; done'):
            with self.subTest(command=command):
                self.assertAllowed(self.claude(command=command))
                self.assertAllowed(self.codex(command))

    def test_a_brace_range_checks_each_number(self):
        self.assertDenied(self.claude(command='for n in {6..5}; do gh pr merge $n --squash; done'), 'pin the commit')


class SlowLookup(Base):
    """A slow default-branch lookup is made once per repository, under its own limit, so the PR
    reads keep their time; side-branch PRs pass even when that lookup never answers."""
    LOOP = 'for n in 80 81 82; do gh pr merge "$n" --merge; done'

    def setUp(self):
        super().setUp()
        for index, seat in enumerate(('a', 'b', 'c')):
            self.fx.state['prs'][f'EtanHey/golems#{80 + index}'] = {'base': f'bake/{seat}-main', 'head': HEAD}
        self.fx.state['fail_default'] = True

    def lookups(self):
        return [c for c in self.fx.gh_calls() if c['argv'][:2] == ['api', 'repos/EtanHey/golems']]

    def test_three_bake_prs_pass_with_a_slow_failing_lookup(self):
        for delay in (2.4, 6):
            self.fx.state['default_delay'] = delay
            for path in ('claude', 'codex'):
                with self.subTest(delay=delay, path=path):
                    self.fx.gh_log.write_text('')
                    verdict = self.claude(command=self.LOOP) if path == 'claude' else self.codex(self.LOOP)
                    self.assertAllowed(verdict)
                    self.assertEqual(len(self.lookups()), 1)  # once per repository and event
                    self.assertEqual(sum(c['argv'][:2] == ['pr', 'view'] for c in self.fx.gh_calls()), 3)

    def test_master_is_still_refused_and_an_unreadable_pr_too(self):
        self.fx.state['default_delay'] = 6
        self.assertDenied(self.codex('for n in 80 5; do gh pr merge "$n" --merge; done'), 'pin the commit')
        self.fx.state['fail'] = True
        self.assertDenied(self.codex(self.LOOP), 'retry once GitHub answers')


class UnknownNumber(Base):
    """Item 3: a PR number nobody can know is refused in our repos, with the safe form."""

    def test_unknown_numbers_are_refused_with_the_written_out_form(self):
        for command in ('while read n; do gh pr merge "$n" --merge; done < prs.txt',
                        'gh pr merge $PR --merge --match-head-commit ' + HEAD,
                        'for n in $(cat prs.txt); do gh pr merge "$n" --merge; done',
                        'xargs -n1 gh pr merge --merge < prs.txt',
                        'cat prs.txt | xargs -I{} gh pr merge {} --squash',
                        'gh pr merge $PR -R EtanHey/golems --merge'):
            with self.subTest(command=command):
                self.assertDenied(self.claude(command=command), 'for n in 10 11; do gh pr merge "$n"')
        self.assertNoPreflight()

    def test_unknown_number_in_another_owners_folder_passes(self):
        self.fx.state['cwd_repo'] = 'octo/widgets'
        self.assertAllowed(self.claude(command='while read n; do gh pr merge "$n" --auto; done < prs.txt'))


class HalfOutage(Base):
    """Item 4: the PR reads but the default-branch lookup fails."""

    def setUp(self):
        super().setUp()
        self.fx.state['fail_default'] = True

    def test_side_branch_merges_still_pass(self):
        self.assertAllowed(self.claude(command='gh pr merge 6 --merge -d'))
        self.assertAllowed(self.claude(command='gh pr merge 6 --auto'))

    def test_usual_default_names_are_still_refused(self):
        self.assertDenied(self.claude(command='gh pr merge 5 --merge'), 'pin the commit')
        self.assertDenied(self.claude(command='gh pr merge 7 -R EtanHey/brainlayer --auto'), 'Auto-merge')

    def test_a_pr_that_cannot_be_read_is_still_refused(self):
        self.fx.state['fail'] = True
        self.assertDenied(self.claude(command='gh pr merge 6 --merge'), 'retry once GitHub answers')


class IncompleteAnswer(Base):
    """A base or default branch missing from a successful answer is unknown, not a side branch."""

    def test_missing_base_is_refused(self):
        self.fx.state['prs']['EtanHey/golems#9'] = {'base': None, 'head': HEAD}
        self.assertDenied(self.claude(command='gh pr merge 9 --merge --auto'), 'no base branch')
        self.assertDenied(self.claude(T3Tool.TOOL, {'repository': 'EtanHey/golems', 'number': 9, 'expectedHeadSha': HEAD}),
                          'no base branch')

    def test_empty_default_counts_as_unknown(self):
        self.fx.state['default']['EtanHey/golems'] = ''
        self.assertDenied(self.claude(command='gh pr merge 5 --merge'), 'pin the commit')
        self.assertAllowed(self.claude(command='gh pr merge 6 --merge -d'))

    def test_missing_default_in_a_graphql_answer_counts_as_unknown(self):
        self.fx.state['default']['EtanHey/golems'] = None
        doc = 'mutation { mergePullRequest(input: {pullRequestId: "PR_kw5"}) { clientMutationId } }'
        self.assertDenied(self.claude(command=ApiMerges.graphql(None, doc)), 'expectedHeadOid')


class ContinuedLines(Base):
    """G1: continued lines are one command; a merge whose words cannot be read is refused."""

    def test_continued_merges_are_read_as_one_command(self):
        self.assertDenied(self.claude(command='gh pr \\\nmerge 5 --merge --auto'), 'Auto-merge')
        self.assertDenied(self.claude(command='gh \\\n  pr merge 5 --merge'), 'pin the commit')
        self.assertDenied(self.claude(command='gh pr merge 5 --mer\\\nge -\\\nd --match-head-commit ' + HEAD), 'drop --delete-branch')
        self.assertAllowed(self.claude(command=f'gh pr merge 5 --merge \\\n  --match-head-commit {HEAD}'))
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_unreadable_merge_words_are_refused(self):
        self.assertDenied(self.claude(command='gh pr merge 5 6 --merge'), 'more than one PR')
        self.assertDenied(self.claude(command='gh pr merge 5 --merge --match-head-commit'), 'has no value')
        self.assertNoPreflight()


class OtherSpellings(Base):
    def test_repo_flag_between_pr_and_merge(self):  # G2
        self.assertDenied(self.claude(command='gh pr --repo EtanHey/golems merge 5 --auto'), 'Auto-merge')
        self.assertDenied(self.claude(command='gh pr -R EtanHey/golems merge 5 --merge'), 'pin the commit')
        self.assertAllowed(self.claude(command='gh pr -R octo/widgets merge 3 --auto'))

    def test_owner_repo_placeholders_resolve_from_the_folder(self):  # G3
        self.assertDenied(self.claude(command='gh api -X PUT repos/{owner}/{repo}/pulls/5/merge'),
                          'pin the commit you checked (sha)')

    def test_gh_repo_and_gh_host(self):  # G4
        self.fx.state['cwd_repo'] = 'octo/widgets'
        self.assertDenied(self.claude(command='GH_REPO=EtanHey/golems gh pr merge 5 --auto'), 'Auto-merge')
        self.assertDenied(self.claude(command='export GH_REPO=EtanHey/golems; gh pr merge 5 --merge'), 'pin the commit')
        self.fx.state['cwd_repo'] = 'EtanHey/golems'
        self.assertAllowed(self.claude(command='GH_HOST=ghe.example.com gh pr merge 5 --auto'))

    def test_changing_the_base_and_merging_together_is_refused(self):  # G5
        for command in ('gh pr edit 6 --base master && gh pr merge 6 --merge',
                        'gh pr edit 6 -B master; gh pr merge 6 --merge -d',
                        'gh api -X PATCH repos/EtanHey/golems/pulls/6 -f base=master && gh pr merge 6 --merge',
                        "gh api graphql -f query='mutation { updatePullRequest(input: {pullRequestId: \"PR_kw6\", "
                        "baseRefName: \"master\"}) { clientMutationId } }' && gh pr merge 6 --merge"):
            with self.subTest(command=command):
                self.assertDenied(self.claude(command=command), 'separate call')
        self.assertAllowed(self.claude(command='gh pr edit 6 --base master'))
        # A base change after the merge cannot move it (a fleet corpus spelling).
        self.assertAllowed(self.claude(command='gh pr merge 6 --merge; gh pr view 6; gh pr edit 6 --base feat/next'))

    def test_branch_merges_into_the_default_branch(self):  # G9
        self.assertDenied(self.claude(command='gh api -X POST repos/EtanHey/golems/merges -f base=master -f head=feat/x'),
                          'branch merge')
        self.assertDenied(self.claude(command='gh api repos/{owner}/{repo}/merges -f base=master -f head=feat/x'),
                          'branch merge')
        doc = 'mutation { mergeBranch(input: {repositoryId: "R_golems", base: "master", head: "feat/x"}) { clientMutationId } }'
        self.assertDenied(self.claude(command=ApiMerges.graphql(None, doc)), 'branch merge')
        self.assertAllowed(self.claude(command='gh api -X POST repos/EtanHey/golems/merges -f base=feat/parent -f head=feat/x'))
        self.assertAllowed(self.claude(command='gh api -X POST repos/octo/widgets/merges -f base=main -f head=x'))
        self.fx.state['fail_default'] = True
        self.assertDenied(self.claude(command='gh api -X POST repos/EtanHey/golems/merges -f base=master -f head=x'),
                          'branch merge')
        self.assertAllowed(self.claude(command='gh api -X POST repos/EtanHey/golems/merges -f base=feat/parent -f head=x'))

    def test_t3_merge_on_another_machine_needs_repository_and_number(self):  # G10
        self.assertDenied(self.claude(T3Tool.TOOL, {'environmentId': 'env-2', 'expectedHeadSha': HEAD}), 'another machine')
        self.assertDenied(self.claude(T3Tool.TOOL, {'environmentId': 'env-2', 'number': 5, 'expectedHeadSha': HEAD}),
                          'another machine')
        self.assertAllowed(self.claude(T3Tool.TOOL, {'environmentId': 'env-2', 'repository': 'EtanHey/golems', 'number': 5,
                                                     'expectedHeadSha': HEAD}))


class MissingFolder(Base):
    """N1: a folder the command creates does not exist when the check runs."""

    def test_named_repo_is_looked_up_from_the_event_folder(self):
        result = self.claude(command='mkdir -p fresh && cd fresh && gh pr merge 5 -R EtanHey/golems --merge')
        self.assertDenied(result, 'pin the commit')
        self.assertEqual({c['cwd'] for c in self.fx.gh_calls()}, {os.path.realpath(self.fx.work)})

    def test_unnamed_repo_says_the_folder_does_not_exist_yet(self):
        self.assertDenied(self.claude(command='mkdir -p fresh && cd fresh && gh pr merge 5 --merge'), 'does not exist yet')


class BakeSeats(Base):
    """Three bake seats merge into bake/<seat>-main all night: none of their spellings is touched,
    healthy or with the default-branch lookup failing."""
    SEATS = ('a', 'b', 'c')

    def spellings(self, n):
        return [f'gh pr merge {n} --squash', f'gh pr merge {n} --merge --delete-branch', f'gh pr merge {n} --auto --squash',
                f'gh pr merge {n} -R EtanHey/golems -s -d', f'gh pr merge https://github.com/EtanHey/golems/pull/{n} --merge',
                f'cd {self.fx.work} && gh pr merge {n} --rebase', f'for n in {n}; do gh pr merge "$n" --squash; done',
                f'gh api -X PUT repos/EtanHey/golems/pulls/{n}/merge -f merge_method=squash',
                f'gh api -X PUT repos/{{owner}}/{{repo}}/pulls/{n}/merge']

    @contextmanager
    def check_spellings(self):
        # Publish the fixture once before launching readers. Only the append-only logs
        # are shared, and the next outage state waits for every launcher to finish.
        env = self.fx.env()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = []

            def check(case, launch, **args):
                results.append((case, pool.submit(launch, env=env, **args)))

            yield check
            for case, result in results:
                with self.subTest(**case):
                    self.assertAllowed(result.result())

    def test_every_bake_seat_spelling_passes_healthy_and_in_a_half_outage(self):
        for index, seat in enumerate(self.SEATS):
            self.fx.state['prs'][f'EtanHey/golems#{80 + index}'] = {'base': f'bake/{seat}-main', 'head': HEAD}
        for fail in (False, True):
            self.fx.state['fail_default'] = fail
            with self.check_spellings() as check:
                for index, seat in enumerate(self.SEATS):
                    n = 80 + index
                    for command in self.spellings(n):
                        check(dict(seat=seat, outage=fail, command=command), self.claude, command=command)
                    check(dict(seat=seat, outage=fail, tool='t3'), self.claude, tool_name=T3Tool.TOOL,
                          tool_input=dict(repository='EtanHey/golems', number=n, expectedHeadSha=HEAD, auto=True))
                    check(dict(seat=seat, outage=fail, codex=True), self.codex,
                          command=f'gh pr merge {n} --squash --delete-branch')
        self.assertNoPreflight()

    def test_bake_seat_spellings_pass_with_a_slow_lookup(self):
        for index, seat in enumerate(self.SEATS):
            self.fx.state['prs'][f'EtanHey/golems#{80 + index}'] = {'base': f'bake/{seat}-main', 'head': HEAD}
        self.fx.state.update(fail_default=True, default_delay=6)
        with self.check_spellings() as check:
            for command in ('for n in 80 81 82; do gh pr merge "$n" --squash --delete-branch; done',
                            'gh pr merge 81 -R EtanHey/golems --auto --squash',
                            'gh api -X PUT repos/{owner}/{repo}/pulls/82/merge -f merge_method=squash'):
                for launch in (self.claude, self.codex):
                    check(dict(command=command, path=launch.__name__), launch, command=command)
            check(dict(tool='t3'), self.claude, tool_name=T3Tool.TOOL,
                  tool_input=dict(repository='EtanHey/golems', number=80, expectedHeadSha=HEAD))


class Codex(Base):
    def test_fix_round_rules_hold_for_codex(self):
        self.assertDenied(self.codex('for n in 6 5; do gh pr merge "$n" --merge; done'), 'pin the commit')
        self.assertDenied(self.codex('while read n; do gh pr merge "$n" --merge; done < prs.txt'), 'never let through')
        self.assertAllowed(self.codex('gh pr merge $PR -R octo/widgets --auto'))
        self.assertDenied(self.codex('gh pr \\\nmerge 5 --auto'), 'Auto-merge')
        self.fx.state['fail_default'] = True
        self.assertAllowed(self.codex('gh pr merge 6 --merge -d'))

    def test_unpinned_merge_is_refused_for_codex(self):
        self.assertDenied(self.codex('gh pr merge 5 --merge'), 'pin the commit',
                          f'--match-head-commit {HEAD}')

    def test_delete_branch_and_auto_are_refused_for_codex(self):
        self.assertDenied(self.codex(f'gh pr merge 5 --merge -d --match-head-commit {HEAD}'), 'drop --delete-branch')
        self.assertDenied(self.codex(f'cd {self.fx.work} && gh pr merge 5 --auto --match-head-commit {HEAD}'), 'Auto-merge')

    def test_pinned_merge_passes_for_codex_without_running_preflight(self):
        self.fx.receipt()
        self.assertAllowed(self.codex(f'gh pr merge 5 --merge --match-head-commit {HEAD}'))
        self.assertNoPreflight()

    def test_admin_is_refused_for_codex(self):
        self.fx.receipt()
        self.assertDenied(self.codex(f'gh pr merge 5 --merge --admin --match-head-commit {HEAD}'), 'ADMIN-ELIGIBLE')


class CodexReceipt(Base):
    """The Codex path cannot run preflight in its hook time, so it merges into the default
    branch only on the installed preflight's fresh green receipt for this PR and head."""
    MERGE = f'gh pr merge 5 --merge --match-head-commit {HEAD}'

    def refused(self, *needles):
        result = self.codex(self.MERGE)
        self.assertDenied(result, 'fresh MERGE-READY', *needles)
        self.assertIn(f'merge-preflight EtanHey/golems 5 --head {HEAD} in a separate call', result[1])
        self.assertIn(f'gh pr merge 5 -R EtanHey/golems --merge --match-head-commit {HEAD}', result[1])
        self.assertNoPreflight()

    def test_a_fresh_green_receipt_is_allowed(self):
        for verdict in ('MERGE-READY', 'READY-WITH-NOTE'):
            with self.subTest(verdict=verdict):
                self.fx.receipt(verdict=verdict)
                self.assertAllowed(self.codex(self.MERGE))
        self.assertNoPreflight()

    def test_no_receipt(self):
        self.refused('no preflight receipt')

    def test_another_head(self):
        self.fx.receipt(head=OTHER)
        self.refused('another head')

    def test_not_ready(self):
        self.fx.receipt(verdict='NOT READY')
        self.refused('said NOT READY')

    def test_too_old(self):
        self.fx.receipt(time=time.time() - 15 * 60 - 5)
        self.refused('older than 15 minutes')

    def test_from_the_future(self):
        self.fx.receipt(time=time.time() + 60)
        self.refused('in the future')

    def test_another_pr(self):
        self.fx.receipt(number=6)  # only PR 6 has a receipt
        self.refused('no preflight receipt')
        self.fx.receipt(pr=6)  # PR 5's file, written for PR 6
        self.refused('another PR')
        self.fx.receipt(repo='etanhey/brainlayer', number=5).rename(
            self.fx.home / '.golems' / 'preflight-receipts' / 'etanhey+golems+5.json')
        self.refused('another PR')

    def test_malformed(self):
        path = self.fx.receipt()
        for text in ('{', '[]', '"MERGE-READY"', json.dumps({'verdict': 'MERGE-READY'}), '\xff\xfe',
                     '[' * 2000 + ']' * 2000, json.dumps(dict(json.loads(self.fx.receipt().read_text()), pr='5')),
                     json.dumps(dict(json.loads(self.fx.receipt().read_text()), pr=True)),
                     json.dumps(dict(json.loads(self.fx.receipt().read_text()), time='now')),
                     json.dumps(dict(json.loads(self.fx.receipt().read_text()), script=None))):
            with self.subTest(text=text[:40]):
                path.write_bytes(text.encode('latin-1') if text == '\xff\xfe' else text.encode())
                self.assertDenied(self.codex(self.MERGE), 'fresh MERGE-READY', 'in a separate call')

    def test_a_nan_time(self):
        self.fx.receipt(time=float('nan'))
        self.refused('no readable time')

    def test_a_boolean_pr_number_for_pr_1(self):
        self.fx.state['prs']['EtanHey/golems#1'] = {'base': 'master', 'head': HEAD, 'base_oid': BASE_OID}
        self.fx.receipt(number=1, pr=True)
        result = self.codex(f'gh pr merge 1 --merge --match-head-commit {HEAD}')
        self.assertDenied(result, 'another PR')
        self.fx.receipt(number=1)
        self.assertAllowed(self.codex(f'gh pr merge 1 --merge --match-head-commit {HEAD}'))

    def test_a_fifo_never_hangs_the_check(self):
        path = self.fx.receipt()
        path.unlink()
        os.mkfifo(path)
        started = time.monotonic()
        self.refused('unreadable')
        self.assertLess(time.monotonic() - started, 5)

    def test_oversized(self):
        path = self.fx.receipt()
        receipt = json.loads(path.read_text())
        for size, allowed in ((4096, True), (4097, False), (6000, False)):  # whole, valid JSON at each size
            with self.subTest(size=size):
                padding = size - len(json.dumps(dict(receipt, padding='')))
                path.write_text(json.dumps(dict(receipt, padding='x' * padding)))
                self.assertEqual(path.stat().st_size, size)
                if allowed:
                    self.assertAllowed(self.codex(self.MERGE))
                else:
                    self.refused('unreadable')

    def test_symlink(self):
        real = self.fx.receipt(number=9)
        path = real.with_name('etanhey+golems+5.json')
        real.write_text(real.read_text().replace('"pr": 9', '"pr": 5'))
        path.symlink_to(real)
        self.refused('unreadable')

    def test_not_a_file(self):
        (self.fx.home / '.golems' / 'preflight-receipts' / 'etanhey+golems+5.json').mkdir(parents=True)
        self.refused('unreadable')

    def test_written_by_another_copy_of_the_script(self):
        self.fx.receipt(script=str(self.fx.work / 'scripts' / 'merge-preflight'))
        self.refused('not written by the installed merge-preflight')

    def test_the_installed_script_is_gone(self):
        self.fx.receipt()
        (self.fx.home / '.golems' / 'current' / 'scripts' / 'merge-preflight').unlink()
        self.refused('not written by the installed merge-preflight')

    def test_an_older_base_commit(self):
        self.fx.state['prs']['EtanHey/golems#5']['base_oid'] = OTHER
        rest = f'gh api -X PUT repos/EtanHey/golems/pulls/5/merge -f sha={HEAD}'
        self.fx.receipt(base_commit='1' * 40)
        self.refused('older base commit')
        self.assertDenied(self.codex(rest), 'older base commit')
        self.fx.receipt(base_commit=OTHER)
        for command in (self.MERGE, rest):
            with self.subTest(command=command):
                self.assertAllowed(self.codex(command))

    def test_preflight_chained_with_the_merge_is_refused_even_with_a_green_on_disk(self):
        self.fx.receipt()  # an older green: the chain would merge on it whatever this run finds
        preflight = f'~/.golems/current/scripts/merge-preflight EtanHey/golems 5 --head {HEAD}'
        for command in (f'{preflight} && {self.MERGE}', f'{preflight} ; {self.MERGE}', f'{preflight}\n{self.MERGE}',
                        f'timeout 60 {preflight}; {self.MERGE}', f'bash -c "{preflight}" && {self.MERGE}',
                        f'python3 -B {preflight}; {self.MERGE}', f'{self.MERGE}; {preflight}'):
            with self.subTest(command=command):
                self.assertDenied(self.codex(command), 'runs merge-preflight and merges EtanHey/golems#5 together',
                                  f'merge-preflight EtanHey/golems 5 --head {HEAD} as its own call',
                                  'the merge alone in a separate call')
        self.assertNoPreflight()

    def test_age_edges_with_a_frozen_clock(self):
        """0 to 900 seconds, no grace for the future (in-process: a subprocess cannot freeze the clock)."""
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('merge_gate_clock', HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        now = 1_800_000_000.0
        for stamp, expected in ((now + 0.5, 'its receipt is dated in the future'), (now + 1e-6, 'its receipt is dated in the future'),
                                (now, None), (now - 900, None), (now - 900.5, 'its receipt is older than 15 minutes')):
            with self.subTest(age=now - stamp):
                self.fx.receipt(time=stamp)
                with patch.dict(os.environ, {'HOME': str(self.fx.home)}), patch.object(time, 'time', return_value=now):
                    self.assertEqual(gate.receipt_problem('EtanHey/golems', 5, HEAD, 'master', BASE_OID), expected)

    def test_a_merge_body_that_only_names_preflight_is_allowed(self):
        self.fx.receipt()
        for body in ('"checked with merge-preflight first"', 'merge-preflight'):
            with self.subTest(body=body):
                self.assertAllowed(self.codex(f'{self.MERGE} --body {body}'))
        self.assertAllowed(self.codex(f'echo merge-preflight && {self.MERGE}'))

    def test_no_head_in_githubs_answer(self):
        self.fx.receipt()
        self.fx.state['prs']['EtanHey/golems#5']['head'] = None
        for path in ('claude', 'codex'):
            with self.subTest(path=path):
                result = self.claude(command=self.MERGE) if path == 'claude' else self.codex(self.MERGE)
                self.assertDenied(result, 'had no readable head commit')
        self.assertNoPreflight()

    def test_no_base_commit_in_githubs_answer(self):
        """Without the base's current commit nothing shows that the receipt still covers it."""
        rest = f'gh api -X PUT repos/EtanHey/golems/pulls/5/merge -f sha={HEAD}'
        for current in (None, '', BASE_OID[:12], BASE_OID.upper()):
            self.fx.state['prs']['EtanHey/golems#5']['base_oid'] = current
            for recorded in (BASE_OID, current):
                self.fx.receipt(base_commit=recorded)
                for command in (self.MERGE, rest):
                    with self.subTest(current=current, recorded=recorded, command=command):
                        self.assertDenied(self.codex(command), 'had no readable base commit', 'Retry once GitHub answers fully')
        self.assertAllowed(self.claude(command=self.MERGE))  # the Claude path runs preflight itself
        self.fx.state['prs']['EtanHey/golems#6']['base_oid'] = None
        self.assertAllowed(self.codex('gh pr merge 6 --merge'))  # a side branch needs no receipt

    def test_a_receipt_with_no_base_commit(self):
        self.fx.receipt(base_commit=None)
        self.refused('older base commit')

    def test_live_preflight_needs_separate_calls_for_one_default_branch(self):
        repo = self.fx.state['cwd_repo']
        self.fx.state['prs'][f'{repo}#8'] = {'base': 'master', 'head': OTHER, 'base_oid': BASE_OID}
        second = f'gh pr merge 8 --merge --match-head-commit {OTHER}'
        self.assertDenied(self.claude(command=f'{self.MERGE} && {second}'),
                          'first merge moves', 'Merge one PR per call', '#8')
        self.assertInstalledPreflight(repo, '5', '--head', HEAD)
        self.assertAllowed(self.claude(command=second))

    def test_two_merges_into_one_default_branch_need_two_calls(self):
        """The first merge moves the branch, so the second one's receipt is for a commit that is gone."""
        self.fx.state['prs']['EtanHey/golems#8'] = {'base': 'master', 'head': OTHER, 'base_oid': BASE_OID}
        self.fx.receipt()
        self.fx.receipt(number=8, head=OTHER)
        second = f'gh pr merge 8 --merge --match-head-commit {OTHER}'
        self.assertAllowed(self.codex(second))  # each one alone is fine
        rest = f'gh api -X PUT repos/etanhey/GOLEMS/pulls/8/merge -f sha={OTHER}'
        self.fx.state['prs']['etanhey/GOLEMS#8'] = self.fx.state['prs']['EtanHey/golems#8']
        self.fx.state['default']['etanhey/GOLEMS'] = 'master'
        for command in (f'{self.MERGE} && {second}', f'{self.MERGE}; {second}', f'{self.MERGE}\n{second}',
                        f'{self.MERGE} && bash -c "{second}"', f'{self.MERGE} && {rest}'):
            with self.subTest(command=command):
                self.assertDenied(self.codex(command), 'merges more than one PR into', 'moves', 'Merge one PR per call')

    def test_merges_that_do_not_move_one_branch_twice_pass_together(self):
        self.fx.receipt()
        self.fx.receipt(number=7, repo='etanhey/brainlayer', base='main')
        side = 'gh pr merge 6 --merge'
        other_repo = f'gh pr merge 7 -R EtanHey/brainlayer --merge --match-head-commit {HEAD}'
        for command in (f'{side} && {self.MERGE}', f'{self.MERGE} && {side}', f'{side} && {side}', f'{self.MERGE} && {other_repo}',
                        f'{self.MERGE} || {self.MERGE}'):  # the same PR again: once merged, a repeat changes nothing
            with self.subTest(command=command):
                self.assertAllowed(self.codex(command))

    def test_retry_with_reordered_flags(self):
        self.fx.receipt()
        pin = f'--match-head-commit {HEAD}'
        repo = self.fx.state['cwd_repo']
        for first, retry in (
                (self.MERGE, f'gh pr merge 5 {pin} --merge'),
                (f'gh pr merge -R {repo} 5 --subject "two words" -m {pin}',
                 f'gh -R {repo} pr merge {pin} -m 5 --subject "two words"')):
            with self.subTest(retry=retry):
                self.assertAllowed(self.codex(f'{first} || {retry}'))

    def test_retry_with_different_options_is_a_separate_merge(self):
        self.fx.receipt()
        pin = f'--match-head-commit {HEAD}'
        for retry in (f'{pin} --squash', f'{pin} --merge --subject new', f'{pin} --merge --admin=false',
                      f'{pin} --merge --merge'):
            with self.subTest(retry=retry):
                self.assertDenied(self.codex(f'{self.MERGE} || gh pr merge 5 {retry}'), 'more than one PR')
        first = f'{self.MERGE} --subject title --body text'
        self.assertDenied(self.codex(f'{first} || {self.MERGE} --body title --subject text'), 'more than one PR')
        self.assertDenied(self.codex(f'{self.MERGE} || gh pr merge 5 --match-head-commit {OTHER} --merge'),
                          'moved from')
        repo = self.fx.state['cwd_repo']
        self.fx.state['prs'][f'{repo}#8'] = self.fx.state['prs'][f'{repo}#5']
        self.assertDenied(self.codex(f'{self.MERGE} || gh pr merge 8 {pin} --merge'), 'more than one PR')
        self.assertDenied(self.codex(f'{self.MERGE} || gh pr merge 5 {pin} --merge -R {repo}'), 'more than one PR')
        self.assertDenied(self.codex(f'{self.MERGE}; gh pr edit 5 --base main; gh pr merge 5 {pin} --merge'),
                          'changes a PR')

    def test_a_running_or_killed_preflight(self):
        self.fx.receipt(verdict='RUNNING')
        self.refused('a preflight is still running or was killed: run it again')

    def test_a_receipt_for_another_base_branch(self):
        """Same head and base commit; the PR was retargeted to master after preflight read a side branch."""
        self.fx.state['prs']['EtanHey/golems#5']['base_oid'] = OTHER
        for base in ('feat/side', ['master'], None):
            with self.subTest(base=base):
                self.fx.receipt(base=base, base_commit=OTHER)
                self.refused('another base branch')
        self.fx.receipt(base='master', base_commit=OTHER)
        self.assertAllowed(self.codex(self.MERGE))

    def test_numbers_that_are_not_a_time(self):
        for stamp in (10 ** 350, -10 ** 350, float('inf'), float('-inf')):
            with self.subTest(stamp=str(stamp)[:12]):
                self.fx.receipt(time=stamp)
                self.refused('no readable time')
        for stamp, needle in ((1e300, 'in the future'), (-1e300, 'older than 15 minutes')):
            with self.subTest(stamp=stamp):
                self.fx.receipt(time=stamp)
                self.refused(needle)

    def test_side_branch_and_other_owner_need_no_receipt(self):
        for command in (f'gh pr merge 6 --merge --match-head-commit {HEAD}',
                        f'gh pr merge 3 -R octo/widgets --merge --match-head-commit {HEAD}'):
            with self.subTest(command=command):
                self.assertAllowed(self.codex(command))

    def test_claude_runs_preflight_and_ignores_the_receipt(self):
        self.fx.receipt()
        self.fx.preflight.update(rc=1, out=NOT_READY)
        self.assertDenied(self.claude(command=self.MERGE), 'NOT-OK ci app=1: MISSING')
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', HEAD)

    def test_text_side_branch_and_other_owner_pass_for_codex(self):
        for command in ('git commit -m "gh pr merge 5 --auto"', 'gh pr merge 6 --merge -d',
                        'gh pr merge 3 -R octo/widgets --auto', 'ls -la'):
            with self.subTest(command=command):
                self.assertAllowed(self.codex(command))

    def test_human_confirm_still_runs_first_for_codex(self):
        verdict, reason = self.codex('git push --force origin master')
        self.assertEqual(verdict, 'deny')
        self.assertNotIn('merge', reason)  # human-confirm's own refusal, before merge-gate runs


class RegisteredChain(Base):
    """Every PreToolUse hook this checkout's manifest registers for the tool, run as the
    installer registers it. Checkout-agnostic: copied into a master export, the same class
    shows master letting unchecked merges through (the fail-first base run)."""

    def chain(self, tool_name, tool_input, host='mbp'):
        manifest = json.loads((REPO / 'scripts' / 'hooks' / 'manifest.json').read_text())
        verdicts = []
        for e in manifest['hosts'][host]:
            if e.get('kind') != 'golems' or e.get('event') != 'PreToolUse' or 'golems-fail-open.py' not in e.get('command', ''):
                continue
            if e['matcher'] != '*' and not re.fullmatch(e['matcher'], tool_name):
                continue
            command = e['command'].replace('{python}', sys.executable).replace(
                '{hooks}/golems-fail-open.py', str(LAUNCHER)).replace('{hooks}/' + e['link'], str(REPO / e['source']))
            if ' --fail-closed ' in command:  # install-hooks.mjs: watchdog budget = timeout - 1 s
                command = command.replace(' --fail-closed ', f" --fail-closed --budget {max(1, e['timeout'] - 1)} ")
            event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(self.fx.work),
                     'tool_name': tool_name, 'tool_input': tool_input}
            proc = subprocess.run(command.split(' '), input=json.dumps(event), capture_output=True, text=True,
                                  cwd=self.fx.work, env=self.fx.env(), timeout=e['timeout'] + 5)
            out = json.loads(proc.stdout or '{}')
            denied = proc.returncode == 2 or out.get('decision') == 'block' or \
                out.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
            verdicts.append((e['id'], 'deny' if denied else 'allow'))
        return verdicts

    def denied_by(self, verdicts):
        return [hook for hook, verdict in verdicts if verdict == 'deny']

    def test_unpinned_merge_is_refused_by_the_registered_chain_mbp(self):
        self.assertNotEqual(self.denied_by(self.chain('Bash', {'command': 'gh pr merge 5 --merge'}, 'mbp')), [])

    def test_unpinned_merge_is_refused_by_the_registered_chain_client(self):
        self.assertNotEqual(self.denied_by(self.chain('Bash', {'command': 'gh pr merge 5 --merge'}, 'client')), [])

    def test_not_ready_pinned_merge_is_refused_by_the_registered_chain(self):
        self.fx.preflight.update(rc=1, out=NOT_READY)
        verdicts = self.chain('Bash', {'command': f'gh pr merge 5 --merge --match-head-commit {HEAD}'})
        self.assertNotEqual(self.denied_by(verdicts), [])

    def test_unpinned_t3_merge_is_refused_by_the_registered_chain(self):
        verdicts = self.chain('mcp__t3-code__pull_request_merge',
                              {'repository': 'EtanHey/golems', 'number': 5, 'expectedHeadSha': HEAD[:7]})
        self.assertNotEqual(self.denied_by(verdicts), [])

    def test_ready_pinned_merge_passes_the_registered_chain(self):
        verdicts = self.chain('Bash', {'command': f'gh pr merge 5 --merge --match-head-commit {HEAD}'})
        self.assertEqual(self.denied_by(verdicts), [], verdicts)
        self.assertGreater(len(verdicts), 5)  # the whole Bash chain ran, not an empty selection


GATE_SH = REPO / 'scripts' / 'hooks' / 'codex-gate.sh'
T3_PIN = {'repository': 'EtanHey/golems', 'number': 5, 'expectedHeadSha': HEAD}


class CodexT3Tool(Base):
    """T3's merge tool on a Codex seat, through the adapter's merge-gate entry as the installer
    registers it (codex-gate.sh), with Codex 0.180's payload: an MCP tool's server name has its
    hyphens turned into underscores, and tool_input is the call's own arguments."""
    TOOL = 'mcp__t3_code__pull_request_merge'

    def t3(self, tool_input, tool=None, cwd=None, raw=None, gate=('merge-gate',)):
        event = {'session_id': 't', 'turn_id': '1', 'hook_event_name': 'PreToolUse', 'model': 'gpt',
                 'permission_mode': 'bypassPermissions', 'cwd': str(self.fx.work) if cwd is None else cwd,
                 'tool_name': tool or self.TOOL, 'tool_input': tool_input, 'tool_use_id': 'exec-1'}
        proc = subprocess.run(['/bin/sh', str(GATE_SH), gate[0], sys.executable, CODEX.name, *gate[1:]],
                              input=json.dumps(event) if raw is None else raw, capture_output=True, text=True,
                              cwd=self.fx.work, env=self.fx.env(), timeout=30)
        self.assertEqual((proc.returncode, proc.stderr), (0, ''), proc.stdout)
        decision = json.loads(proc.stdout).get('hookSpecificOutput', {})
        return ('deny', decision['permissionDecisionReason']) if decision.get('permissionDecision') == 'deny' else ('allow', '')

    def refused(self, *needles, tool_input=T3_PIN):
        result = self.t3(tool_input)
        self.assertDenied(result, 'fresh MERGE-READY', *needles)
        self.assertIn(f'merge-preflight EtanHey/golems 5 --head {HEAD} as its own shell command, then repeat the merge', result[1])
        self.assertIn(f'pull_request_merge with repository "EtanHey/golems", number 5, expectedHeadSha "{HEAD}"', result[1])
        self.assertNoPreflight()

    def test_no_receipt_is_refused_with_the_shell_step(self):
        self.refused('no preflight receipt')

    def test_red_old_other_head_and_other_base_are_refused(self):
        self.fx.state['prs']['EtanHey/golems#5']['base_oid'] = OTHER
        for fields, needle in (({'verdict': 'NOT READY'}, 'said NOT READY'), ({'time': time.time() - 901}, 'older than 15 minutes'),
                               ({'head': OTHER}, 'another head'), ({'base': 'feat/side'}, 'another base branch'),
                               ({'base_commit': BASE_OID}, 'older base commit')):
            with self.subTest(fields=fields):
                self.fx.receipt(**{'base_commit': OTHER, **fields})
                self.refused(needle)

    def test_a_fresh_green_receipt_is_allowed_for_every_server_spelling(self):
        for verdict in ('MERGE-READY', 'READY-WITH-NOTE'):
            self.fx.receipt(verdict=verdict)
            for server in ('t3_code', 't3-code', 't3_code_direct', 't3-code-direct', 't3code'):
                with self.subTest(verdict=verdict, server=server):
                    self.assertAllowed(self.t3(T3_PIN, tool=f'mcp__{server}__pull_request_merge'))
        self.assertNoPreflight()

    def test_side_branches_other_owners_and_missing_fields_decide_as_on_claude(self):
        """Same verdict and reason both ways; the one difference is where green comes from: Claude runs
        preflight, Codex reads its receipt (so the default-branch cases below get one)."""
        self.fx.receipt()
        cases = [{'repository': 'EtanHey/golems', 'number': 6, 'expectedHeadSha': HEAD},  # side branch
                 {'repository': 'EtanHey/golems', 'number': 6},
                 {'repository': 'octo/widgets', 'number': 3, 'expectedHeadSha': 'x', 'auto': True},  # other owner
                 {'repository': 'octo/widgets', 'number': 3, 'environmentId': 'env-1'},
                 T3_PIN, {'expectedHeadSha': HEAD}, {'number': 5, 'expectedHeadSha': HEAD},  # missing fields
                 {'repository': 'EtanHey/golems', 'number': 5}, {},
                 {**T3_PIN, 'expectedHeadSha': HEAD[:7]}, {**T3_PIN, 'expectedHeadSha': OTHER},
                 {**T3_PIN, 'auto': True}, {**T3_PIN, 'stack': True}, {**T3_PIN, 'number': '5'},
                 {**T3_PIN, 'repository': 7}, {'environmentId': 'env-1', 'expectedHeadSha': HEAD}]
        codex = [self.t3(case) for case in cases]
        self.assertNoPreflight()
        claude = [self.claude('mcp__t3-code__pull_request_merge', case) for case in cases]
        # A repository that is not text crashes the check; each launcher has its own words for that.
        crashed = next(i for i, case in enumerate(cases) if case.get('repository') == 7)
        self.assertEqual(codex[crashed][0], claude[crashed][0])
        self.assertIn('It crashed. Report this to the lead.', codex[crashed][1])
        self.assertIn("a golems safety check couldn't run.", claude[crashed][1])
        codex[crashed] = claude[crashed]
        self.assertEqual(codex, claude)
        self.assertEqual([verdict for verdict, _ in codex].count('allow'), 7, codex)

    def test_an_input_it_cannot_read_is_refused(self):
        self.fx.receipt()
        for tool_input in ('{"number": 5}', ['EtanHey/golems', 5], None, 5):
            with self.subTest(tool_input=tool_input):
                self.assertDenied(self.t3(tool_input), 'could not read this pull_request_merge')
        for cwd in ('', 'work', 7, None):
            with self.subTest(cwd=cwd):
                event = {'tool_name': self.TOOL, 'tool_input': T3_PIN, **({} if cwd is None else {'cwd': cwd})}
                self.assertDenied(self.t3(None, raw=json.dumps(event)), 'could not read this pull_request_merge')
        self.assertDenied(self.t3(T3_PIN, cwd=str(self.fx.work / 'gone')), "working directory doesn't exist")
        for raw in ('{', '[]', '"x"', json.dumps({'tool_input': T3_PIN, 'cwd': str(self.fx.work)})):
            with self.subTest(raw=raw):
                self.assertDenied(self.t3(None, raw=raw), "couldn't run")
        self.assertDenied(self.t3(None, raw=json.dumps({'tool_name': self.TOOL, 'cwd': str(self.fx.work),
                                                        'tool_input': T3_PIN, 'x': 'y' * (1024 * 1024)})), "input too large to check")
        self.assertEqual(self.fx.gh_calls(), [])

    def test_a_complete_event_padded_past_the_limit_is_refused(self):
        self.fx.receipt()  # green: only the length can refuse
        event = json.dumps({'tool_name': self.TOOL, 'tool_input': T3_PIN, 'cwd': str(self.fx.work)})
        limit = 1024 * 1024
        self.assertAllowed(self.t3(None, raw=event + ' ' * (limit - len(event))))  # exactly the limit: judged
        # One past it, still a complete event up to the read's cut, junk only after: refused on length.
        self.assertDenied(self.t3(None, raw=event + ' ' * (limit + 1 - len(event)) + 'junk'), "input too large to check")

    def test_static_single_pr_lookup_budget(self):
        from io import StringIO
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('merge_gate_budget', HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        event = {'tool_name': self.TOOL, 'tool_input': dict(T3_PIN, number=6), 'cwd': str(self.fx.work)}
        repo = T3_PIN['repository']
        pr = dict(number=6, url=f'https://github.com/{repo}/pull/6', baseRefName='side', headRefOid=HEAD)
        for elapsed, code in ((2.6, 0), (4.6, 2)):
            with self.subTest(elapsed=elapsed), patch.object(gate, 'time') as clock, \
                    patch.object(gate.subprocess, 'run') as run, patch.object(sys, 'stdin', StringIO(json.dumps(event))), \
                    patch.object(sys, 'stdout', StringIO()) as output:
                clock.monotonic.side_effect = lambda: elapsed if run.called else 0
                run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(pr)),
                                   subprocess.CompletedProcess([], 0, 'main')]
                self.assertEqual(gate.main(['--static']), code, output.getvalue())
                if code:
                    self.assertEqual(run.call_count, 1)
                    self.assertIn('before starting the lookup', output.getvalue())
                else:
                    self.assertEqual(run.call_args.args[0][1], 'api')
                    self.assertAlmostEqual(run.call_args.kwargs['timeout'], gate.STATIC_LOOKUP_SECONDS)

    def test_no_side_branch_pass_without_githubs_default_branch(self):
        """Codex T3 only: a base counts as a side branch only when the default branch was really read."""
        self.fx.state['default']['EtanHey/golems'] = 'trunk'
        self.fx.state['prs']['EtanHey/golems#5']['base'] = 'trunk'
        self.fx.state['fail_default'] = True  # the PR reads; only the default-branch lookup fails
        self.assertDenied(self.t3(T3_PIN), 'GitHub did not answer which branch is EtanHey/golems\'s default',
                          'retry it')
        side = {'repository': 'EtanHey/golems', 'number': 6, 'expectedHeadSha': HEAD}
        self.assertDenied(self.t3(side), 'did not answer which branch')
        for empty in ('', 'null'):  # an incomplete answer counts as none
            with self.subTest(default=empty):
                self.fx.state.update(fail_default=False)
                self.fx.state['default']['EtanHey/golems'] = empty
                self.assertDenied(self.t3(T3_PIN), 'did not answer which branch')
        self.fx.state['default']['EtanHey/golems'] = 'trunk'
        self.assertDenied(self.t3(T3_PIN), 'no preflight receipt')  # healthy lookup: the receipt rule
        self.assertAllowed(self.t3(side))  # a real side branch, healthy lookup
        self.assertNoPreflight()

    def test_bash_and_claude_keep_todays_answer_when_only_the_default_lookup_fails(self):
        """The older fallback, unchanged here: an unusual base name passes as a side branch."""
        self.fx.state['default']['EtanHey/golems'] = 'trunk'
        self.fx.state['prs']['EtanHey/golems#5']['base'] = 'trunk'
        self.fx.state['fail_default'] = True
        merge = f'gh pr merge 5 --merge --match-head-commit {HEAD}'
        self.assertAllowed(self.codex(merge))
        self.assertAllowed(self.claude(command=merge))
        self.assertAllowed(self.claude('mcp__t3-code__pull_request_merge', T3_PIN))
        self.assertNoPreflight()

    def test_other_tools_stay_an_error(self):
        self.fx.receipt()
        for tool, tool_input in (('Bash', {'command': f'gh pr merge 5 --merge --match-head-commit {HEAD}'}),
                                 ('apply_patch', {'command': '*** Begin Patch\n*** End Patch'}),
                                 ('mcp__t3_code__pull_request_read', T3_PIN), ('mcp__other__pull_request_merge', T3_PIN),
                                 (f'{self.TOOL}x', T3_PIN), (f'x{self.TOOL}', T3_PIN)):
            with self.subTest(tool=tool):
                self.assertDenied(self.t3(tool_input, tool=tool), "couldn't run")
        self.assertDenied(self.t3(T3_PIN, gate=('merge-gate', '--static')), "couldn't run")
        self.assertDenied(self.t3(T3_PIN, gate=('human-confirm',)), "couldn't run")  # only its own entry takes it
        self.assertEqual(self.fx.gh_calls(), [])


class CodexRegisteredChain(Base):
    """Every Codex PreToolUse entry this checkout's manifest registers for T3's merge tool, run
    as the installer registers it. Copied into a base export, it shows the merge let through."""

    def chain(self, tool_input, host):
        manifest = json.loads((REPO / 'scripts' / 'hooks' / 'manifest.json').read_text())
        tool, verdicts = 'mcp__t3_code__pull_request_merge', []
        for e in manifest['codex_hosts'][host]:
            if e.get('event', 'PreToolUse') != 'PreToolUse' or not re.search(e['matcher'], tool):
                continue
            mode = ['--mode', e['mode']] if e.get('mode') else []
            event = {'session_id': 't', 'turn_id': '1', 'hook_event_name': 'PreToolUse', 'cwd': str(self.fx.work),
                     'tool_name': tool, 'tool_input': tool_input, 'tool_use_id': 'exec-1'}
            proc = subprocess.run(['/bin/sh', str(GATE_SH), e['gate'], sys.executable, CODEX.name, *mode],
                                  input=json.dumps(event), capture_output=True, text=True, cwd=self.fx.work,
                                  env=self.fx.env(), timeout=e['timeout'] + 5)
            denied = proc.returncode == 2 or json.loads(proc.stdout or '{}').get(
                'hookSpecificOutput', {}).get('permissionDecision') == 'deny'
            verdicts.append((e['gate'], 'deny' if denied else 'allow'))
        return verdicts

    def test_an_unchecked_t3_merge_is_refused_on_every_codex_host(self):
        for host in ('mbp', 'client'):
            with self.subTest(host=host):
                self.assertEqual(self.chain(T3_PIN, host), [('merge-gate', 'deny')])

    def test_a_checked_t3_merge_passes_on_every_codex_host(self):
        self.fx.receipt()
        for host in ('mbp', 'client'):
            with self.subTest(host=host):
                self.assertEqual(self.chain(T3_PIN, host), [('merge-gate', 'allow')])


if __name__ == '__main__':
    unittest.main()
