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
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# Test-only override so the mutation runner can point the suite at a mutant copy.
HOOK = Path(os.environ.get('MERGE_GATE_HOOK') or REPO / 'hooks' / 'merge-gate.py')
LAUNCHER = REPO / 'scripts' / 'hooks' / 'fail-open.py'
CODEX = REPO / 'scripts' / 'hooks' / 'codex-policy-hook.py'
HEAD = '0123456789abcdef0123456789abcdef01234567'
OTHER = 'fedcba9876543210fedcba9876543210fedcba98'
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
    rest, sel = args[2:], None
    i = 0
    while i < len(rest):
        if rest[i] in ('-R', '--repo'): repo = rest[i + 1]; i += 2; continue
        if rest[i] == '--json': i += 2; continue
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
    print(json.dumps({'number': number, 'url': 'https://github.com/%s/pull/%d' % (repo, number),
                      'baseRefName': pr['base'], 'headRefOid': pr['head']}))
elif args[:1] == ['api'] and args[1] == 'graphql':
    node_id = [a[3:] for a in args if a.startswith('id=')][0]
    key = state['nodes'].get(node_id)
    if key is None:
        print(json.dumps({'data': {'node': None}})); sys.exit(0)
    repo, number = key.split('#'); pr = state['prs'][key]
    print(json.dumps({'data': {'node': {'number': int(number), 'baseRefName': pr['base'], 'headRefOid': pr['head'],
        'repository': {'nameWithOwner': repo, 'defaultBranchRef': {'name': state['default'][repo]}}}}}))
elif args[:1] == ['api'] and args[1].startswith('repos/'):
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
                      'prs': {'EtanHey/golems#5': {'base': 'master', 'head': HEAD},
                              'EtanHey/golems#6': {'base': 'feat/parent', 'head': HEAD},
                              'EtanHey/brainlayer#7': {'base': 'main', 'head': HEAD}},
                      'nodes': {'PR_kw5': 'EtanHey/golems#5', 'PR_kw6': 'EtanHey/golems#6'}}
        self.preflight = {'log': str(self.pf_log), 'rc': 0, 'out': READY}

    def env(self):
        state, spec = self.root / 'state.json', self.root / 'preflight.json'
        state.write_text(json.dumps(self.state))
        spec.write_text(json.dumps(self.preflight))
        return {'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.home),
                'FAKE_GH_STATE': str(state), 'FAKE_PREFLIGHT': str(spec)}

    def gh_calls(self):
        return [json.loads(line) for line in self.gh_log.read_text().splitlines()]

    def preflight_calls(self):
        return [json.loads(line) for line in self.pf_log.read_text().splitlines()]


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.tmp.cleanup)

    def claude(self, tool_name='Bash', tool_input=None, command=None, cwd=None):
        """The manifest's registration: python3 -I -B fail-open.py --fail-closed --budget 44 merge-gate.py."""
        event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(cwd or self.fx.work),
                 'tool_name': tool_name, 'tool_input': tool_input if tool_input is not None else {'command': command}}
        proc = subprocess.run([sys.executable, '-I', '-B', str(LAUNCHER), '--fail-closed', '--budget', '44', str(HOOK)],
                              input=json.dumps(event), capture_output=True, text=True, cwd=cwd or self.fx.work,
                              env=self.fx.env(), timeout=60)
        return self.verdict(proc)

    def codex(self, command, cwd=None):
        """Codex's Bash event, through the already-registered human-confirm entry."""
        event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(cwd or self.fx.work),
                 'tool_name': 'Bash', 'tool_input': {'command': command}, 'model': 'gpt', 'turn_id': '1'}
        proc = subprocess.run([sys.executable, '-I', '-B', str(CODEX), 'human-confirm'], input=json.dumps(event),
                              capture_output=True, text=True, cwd=cwd or self.fx.work, env=self.fx.env(), timeout=60)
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

    def test_stale_pin_is_preflights_to_refuse(self):
        self.fx.preflight.update(rc=1, out=['NOT READY: expected open, ready PR at pinned head'])
        self.assertDenied(self.claude(command=f'gh pr merge 5 --merge --match-head-commit {OTHER}'),
                          'expected open, ready PR at pinned head')
        self.assertInstalledPreflight('EtanHey/golems', '5', '--head', OTHER)

    def test_non_literal_pr_or_sha_is_refused(self):
        self.assertDenied(self.claude(command='gh pr merge $PR --merge'), 'cannot tell which PR')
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

    def test_unreadable_command_refuses_only_a_plausible_merge(self):
        self.assertDenied(self.claude(command='gh pr merge 5 --merge "unterminated'), 'could not read it')
        self.assertAllowed(self.claude(command='echo "it merged" "unterminated'))


class Codex(Base):
    def test_unpinned_merge_is_refused_for_codex(self):
        self.assertDenied(self.codex('gh pr merge 5 --merge'), 'pin the commit',
                          f'--match-head-commit {HEAD}')

    def test_delete_branch_and_auto_are_refused_for_codex(self):
        self.assertDenied(self.codex(f'gh pr merge 5 --merge -d --match-head-commit {HEAD}'), 'drop --delete-branch')
        self.assertDenied(self.codex(f'cd {self.fx.work} && gh pr merge 5 --auto --match-head-commit {HEAD}'), 'Auto-merge')

    def test_pinned_merge_passes_for_codex_without_running_preflight(self):
        self.assertAllowed(self.codex(f'gh pr merge 5 --merge --match-head-commit {HEAD}'))
        self.assertNoPreflight()

    def test_admin_is_refused_for_codex(self):
        self.assertDenied(self.codex(f'gh pr merge 5 --merge --admin --match-head-commit {HEAD}'), 'ADMIN-ELIGIBLE')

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


if __name__ == '__main__':
    unittest.main()
