"""Exercise both ready gates with synthetic comments and real Git objects."""
from contextlib import redirect_stdout
import io
from itertools import combinations
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

# Dotted unittest imports start at the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from node_home import node_path

ROOT = Path(__file__).resolve().parents[2]
RECORD = 'Loop-record: implementer=codex/model/medium reviewer=claude/model rounds=1/0 defects=0 role=worker'
PULL = 'https://github.com/EtanHey/golems/pull'
# The refusal is always the first comment, so its id is 100.
SAME_VENDOR = RECORD.replace('codex/', 'claude/')
ALLOWANCE = f'Same-vendor-allowance: pr=1 allowed-by=orc evidence={PULL}/1#issuecomment-100 reason=codex refused the diff'
REFUSAL = 'Vendor-refusal: pr=1 vendor=codex category=content-filter'


class ReviewHead(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.env = {'HOME': temp.name, 'PATH': node_path()}
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.org')
        self.git('config', 'uploadpack.allowAnySHA1InWant', 'true')  # as GitHub does; preflight fetches from here
        self.base = self.commit('base')
        self.git('switch', '-qc', 'topic')
        self.head = self.commit('feature')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, path):
        (self.repo / path).write_text(path)
        self.git('add', path)
        self.git('commit', '-qm', path)
        return self.git('rev-parse', 'HEAD')

    def verdict(self, kind='APPROVE', n=1, head=None):
        return f'Review-verdict: {kind} head={head or self.head} reviewer=claude/model round={n}'

    def check(self, *lines, body=RECORD, association='OWNER', error=None, failure=False, preflight_error=None):
        comments = [dict(dict(author_association=association, html_url=f'{PULL}/1#issuecomment-{100 + i}',
                              created_at=f'2026-01-01T00:00:0{i}Z'),
                         **(line if isinstance(line, dict) else dict(body=line))) for i, line in enumerate(lines)]
        data = dict(body=body, comments=comments[::-1], head=self.head, base=self.base)
        script = ROOT / 'scripts/ci/review-head.mjs'
        result = subprocess.run(['node', str(script)],
                                cwd=self.repo, env={**self.env, 'PR_BODY': body}, text=True,
                                input=json.dumps(data), capture_output=True)
        preflight = runpy.run_path(str(ROOT / 'scripts/merge-preflight'))['preflight']
        scope = preflight.__globals__
        before = dict(headRefOid=self.head, baseRefOid=self.base, baseRefName='main',
                      state='OPEN', isDraft=False, body=body, author={'login': 'builder'},
                      url=f'{self.repo.as_uri()}/pull/1')
        def api(*args):
            if failure:
                raise ValueError('offline')
            return data['comments']
        scope['watch'].update(gh_json=lambda *a, **kw: before, api_list=api,
                              read_required_policy=lambda *a: ([], False),
                              read_checks=lambda *a: [], latest_checks=lambda rows: rows)
        scope.update(ui_skills_gate=lambda *a: True, classify_checks=lambda *a: (True, []),
                     codex_hooks_gate=lambda *a: True)
        out = io.StringIO()
        previous = Path.cwd()
        try:
            os.chdir(self.repo)
            with redirect_stdout(out), patch.dict(os.environ, self.env, clear=True):
                status = preflight('EtanHey/golems', 1, self.head)
        finally:
            os.chdir(previous)
        print(self._testMethodName, result.stdout.strip() or result.stderr.strip(), out.getvalue().splitlines()[-1])
        if not failure:
            self.assertEqual(result.returncode, int(bool(error)), result.stderr)
            if error:
                self.assertIn(error, result.stderr)
        self.assertEqual(status, int(bool(error)), out.getvalue())
        if error:
            self.assertIn(preflight_error or error, out.getvalue())

    def test_merge_count(self):
        trace = self.repo / 'trace.jsonl'
        self.env['GIT_TRACE2_EVENT'] = str(trace)
        approval = self.verdict()
        for count in (1, 2):
            trace.write_text('')
            self.check(approval, error='diff changed' if count == 2 else None)
            events = map(json.loads, trace.read_text().splitlines())
            merges = [e for e in events if e['event'] == 'start' and e['argv'][1:2] == ['merge-tree']]
            self.assertEqual(len(merges), count)
            if count == 1:
                self.head = self.commit('another')

    def test_tests_only(self):
        approval = self.verdict()
        self.head = self.commit('tests')
        self.check(approval, error='diff changed')

    def test_none(self):
        self.check(self.verdict(), body=RECORD.replace('claude/model', 'none').replace('1/0', '0/0'),
                   error='Name a reviewer')

    def test_zero(self):
        self.check(self.verdict(), body=RECORD.replace('1/0', '0/0'), error='at least one')

    def test_approval(self):
        self.check(self.verdict(), association='COLLABORATOR')

    def test_extra_reader_cannot_approve(self):
        for name in ('cursor', 'grok', 'grok-build', 'xai', 'gemini', 'google', 'antigravity'):
            with self.subTest(name=name):
                self.check(self.verdict().replace('claude', name), body=RECORD.replace('claude', name),
                           error='Claude or Codex')

    def test_extra_reader_cannot_clear_changes(self):
        for name in ('grok', 'antigravity'):
            with self.subTest(name=name):
                self.check(self.verdict('CHANGES', 2), self.verdict('LEAD-CHECK', 2).replace('claude', name),
                           body=RECORD.replace('1/0', '2/0'), error='Claude or Codex')

    def test_extra_reader_comments(self):
        self.check(self.verdict(), 'Grok read the diff.')
        self.check(self.verdict(), self.verdict().replace('claude', 'grok'), error='reviewer named')
        self.check(self.verdict().replace('claude', 'grok'), self.verdict())
        self.check(self.verdict(), body=RECORD.replace('codex', 'cursor'))
        self.allowed(REFUSAL.replace('codex', 'xai'), self.verdict(), allowance=ALLOWANCE.replace('codex', 'xai'))

    def test_automation_only_implements(self):
        body = RECORD.replace('codex/model/medium', 'automation/upstream-sync/default')
        for reviewer in ('codex', 'claude'):
            with self.subTest(reviewer=reviewer):
                self.check(self.verdict().replace('claude', reviewer), body=body.replace('claude', reviewer))
        self.check(self.verdict().replace('claude', 'automation'),
                   body=RECORD.replace('claude', 'automation'), error='Unknown vendor')
        self.check(self.verdict(), body=body.replace('automation', 'unknown'), error='Unknown vendor')

    def test_missing_reviewed_commit(self):
        self.check(self.verdict(head='f' * 40), error='get a fresh review of the current head',
                   preflight_error=f'Commit {"f" * 40} is not on GitHub')

    def test_workflow_missing_checker(self):
        workflow = (ROOT / '.github/workflows/ratchet.yml').read_text()
        step = workflow.split('- name: Check the reviewed change', 1)[1].split('run: |', 1)[1].split('\n\n', 1)[0]
        result = subprocess.run(['bash', '-c', step], cwd=self.repo, text=True, capture_output=True,
                                env={**self.env, 'BASE_SHA': self.base, 'HEAD_SHA': self.head,
                                     'RUNNER_TEMP': str(self.repo)})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.splitlines(), [
            'The review checker is unavailable, so restore it and get a fresh review of the current head.'])

    def test_flattened_head_restores_reverted_base_change(self):
        self.git('switch', '-q', 'main')
        upstream = self.commit('upstream')
        self.git('switch', '-q', 'topic')
        self.git('merge', '--no-edit', 'main')
        self.head = self.commit('reviewed')
        approval = self.verdict()
        self.git('switch', '-q', 'main')
        self.git('revert', '--no-edit', upstream)
        self.git('switch', '-qc', 'flat', self.base)
        self.git('merge', '--squash', 'topic')
        self.git('commit', '-qm', 'flatten onto original base')
        self.base = self.git('rev-parse', 'main')
        self.head = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.git('rev-parse', 'topic^{tree}'), self.git('rev-parse', 'HEAD^{tree}'))
        self.check(approval, error='diff changed')

    def test_head_repeats_base_change_without_merge(self):
        approval = self.verdict()
        self.git('switch', '-q', 'main')
        self.base = self.commit('upstream')
        self.git('switch', '-q', 'topic')
        self.head = self.commit('upstream')
        self.check(approval)

    def test_head_already_landed(self):
        self.git('switch', '-q', 'main')
        self.commit('other')
        self.base = self.commit('feature')
        self.check(self.verdict(), error='empty')

    def test_head_conflicts_with_base(self):
        approval = self.verdict()
        self.git('switch', '-q', 'main')
        self.base = self.commit('upstream')
        self.git('switch', '-q', 'topic')
        (self.repo / 'upstream').write_text('different')
        self.git('add', 'upstream')
        self.git('commit', '-qm', 'conflicting edit')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(approval, error='conflicts')

    def test_base_merge(self):
        approval = self.verdict()
        self.git('switch', '-q', 'main')
        self.base = self.commit('other')
        self.git('switch', '-q', 'topic')
        self.git('merge', '--no-commit', 'main')
        self.git('commit', '-qm', 'clean')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(approval)
        (self.repo / 'feature').write_text('edited during merge')
        self.git('commit', '-qam', 'edited', '--amend')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(approval, error='diff changed')

    def test_lead(self):
        old = self.head
        self.head = self.commit('fix')
        changes = self.verdict('CHANGES', 2, old)
        lead = self.verdict('LEAD-CHECK', 2)
        body = RECORD.replace('1/0', '2/0')
        self.check(changes, lead, body=body)
        self.check(changes, self.verdict('LEAD-CHECK', 2, old), body=body, error='diff changed')
        self.check(self.verdict('CHANGES'), lead, body=body, error='only after')
        self.check(lead, body=body, error='only after')

    def test_invalid_approvals(self):
        approval = self.verdict()
        self.check(approval, self.verdict('CHANGES'), error='latest CHANGES')
        self.check(approval, association='NONE', error='owner or a collaborator')
        self.check(approval.replace('claude/model', 'claude/other'), error='reviewer named')
        self.check(approval, failure=True, error='read all PR comments')
        self.check(approval, body=RECORD.replace('1/0', '3/0'), error='only one or two')
        for a, b in [('codex', 'openai'), ('anthropic', 'claude'), ('cursor', 'grok')]:
            self.check(approval, body=RECORD.replace('codex', a).replace('claude', b), error='shares')

    def allowed(self, *lines, allowance=ALLOWANCE, **kwargs):
        self.check(*(lines or (REFUSAL, self.verdict())), body=f'{SAME_VENDOR}\n{allowance}', **kwargs)

    def test_allowance_complete(self):
        self.allowed()
        self.allowed(association='COLLABORATOR')
        self.allowed(allowance=ALLOWANCE.replace('=orc', '=owner'))
        self.allowed(REFUSAL + '\n\nThe other vendor refused.', self.verdict())
        self.allowed(allowance=ALLOWANCE.replace('codex refused', 'none of the text was read: codex refused'))
        for reason in ('codex refused it, not a TODO', 'todos app diff refused by codex', 'text filter refused the diff'):
            self.allowed(allowance=ALLOWANCE.replace('codex refused the diff', reason))
        for before in ('Write `<!--` first.', 'Write ``a ` <!--`` first.', r'Write \<!-- first.', '<!-- one line -->',
                       '<!--\n```\n-->', '```\n<!--\n```', '~~~\n```\n~~~'):
            with self.subTest(before):
                self.allowed(allowance=f'{before}\n{ALLOWANCE}')
        self.allowed(allowance=f'```\n{ALLOWANCE}\n```\n<!-- {ALLOWANCE} -->\n{ALLOWANCE}')

    def test_allowance_line(self):
        for name, allowance, error in [
            ('none', '', 'shares'),
            ('two', f'{ALLOWANCE}\n{ALLOWANCE}', 'exactly one Same-vendor'),
            ('inside other text', f'Note: {ALLOWANCE}', 'shares'),
            ('another PR', ALLOWANCE.replace('pr=1', 'pr=2'), 'allowance names another PR'),
            ('no PR number', ALLOWANCE.replace('pr=1', 'pr=<N>'), 'Write the Same-vendor'),
            ('another approver', ALLOWANCE.replace('=orc', '=lead'), 'Write the Same-vendor'),
            ('empty reason', ALLOWANCE.split('codex refused')[0], 'real reason'),
            ('template reason', ALLOWANCE.replace('codex refused the diff', '<text>'), 'real reason'),
            *[(f'reason {word}', ALLOWANCE.replace('codex refused the diff', word), 'real reason') for word in
              ('placeholder', 'Placeholder', 'TODO', 'tbd', 'reason', 'text', 'None', 'N/A', '...', '[why]',
               'TODO fill this in', 'todo: later', 'TBD, ask the lead', 'tbd-later')],
            *[(f'hidden by {start!r}', f'{start}\n{ALLOWANCE}\n{end}', 'shares') for start, end in
              (('```', '```'), ('~~~text', '~~~'), ('<!--', '-->'), ('```', ''), ('<!--', ''),
               # Comment marks inside a fence are text, and so are fence marks inside a comment.
               ('```\n<!--\n```\n-->\n```', '```'), ('<!--\n```\n', '```\n-->'),
               ('```a```\n```', '```'), ('<!-->\n```\n-->', '```'),
               # Unclear: the comment starts inside a line or an open code span, so the rest is not visible.
               ('text <!--\n```\n-->', '```'), ('    <!--\n```\n-->', '```'),
               ('`a\n` <!-- `', '-->'), (r'\` <!-- \`', '-->'))],
            ('no evidence', ALLOWANCE.replace(f'evidence={PULL}/1#issuecomment-100 ', ''), 'Write the Same-vendor'),
            ('evidence on another PR', ALLOWANCE.replace('pull/1#', 'pull/2#'), 'comment on this PR'),
            ('all of another PR', ALLOWANCE.replace('pull/1#', 'pull/2#').replace('pr=1', 'pr=2'), 'comment on this PR'),
            ('unknown comment', ALLOWANCE.replace('-100', '-999'), 'comment on this PR'),
        ]:
            with self.subTest(name):
                self.allowed(allowance=allowance, error=error)

    def test_allowance_refusal(self):
        for name, comment, error in [
            ('outsider', dict(body=REFUSAL, author_association='NONE'), 'owner or a collaborator to post the Vendor-refusal'),
            ('ordinary comment', 'Codex refused this.', 'Start the evidence comment'),
            ('not the first line', f'Codex refused this.\n{REFUSAL}', 'Start the evidence comment'),
            ('quoted', f'> {REFUSAL}', 'Start the evidence comment'),
            ('more than one word', f'{REFUSAL} and more', 'Start the evidence comment'),
            ('no PR', REFUSAL.replace('pr=1 ', ''), 'Start the evidence comment'),
            ('earlier PR', REFUSAL.replace('pr=1', 'pr=2'), 'Vendor-refusal names another PR'),
            ('own vendor', REFUSAL.replace('codex', 'anthropic'), 'other than the implementer'),
            ('unknown vendor', REFUSAL.replace('codex', 'unknown'), 'Unknown vendor in Vendor-refusal'),
        ]:
            with self.subTest(name):
                self.allowed(comment, self.verdict(), error=error)

    def test_allowance_keeps_the_other_rules(self):
        self.allowed(REFUSAL, error='owner or a collaborator to post Review-verdict')
        self.allowed(REFUSAL, self.verdict('CHANGES'), error='latest CHANGES')
        self.allowed(REFUSAL, self.verdict().replace('claude/model', 'claude/other'), error='reviewer named')
        self.allowed(REFUSAL, self.verdict(n=2), error='Match the verdict round')
        self.allowed(REFUSAL, self.verdict('LEAD-CHECK'), error='only after')
        self.allowed(failure=True, error='read all PR comments')
        approval = self.verdict()
        self.head = self.commit('later')
        self.allowed(REFUSAL, approval, error='diff changed')

    def test_allowance_without_readable_comments(self):
        # Call the function itself: the command line turns any thrown error into the same sentence.
        code = ('import(process.argv[1]).then(({ reviewHead }) => '
                'console.log(reviewHead(JSON.parse(process.argv[2]), () => null)))')
        for comments in (None, {}, 'text'):
            data = json.dumps(dict(body=f'{SAME_VENDOR}\n{ALLOWANCE}', comments=comments))
            result = subprocess.run(['node', '-e', code, (ROOT / 'scripts/ci/review-head.mjs').as_uri(), data],
                                    cwd=self.repo, env=self.env, text=True, capture_output=True)
            self.assertEqual(result.stdout.strip(), 'Could not read all PR comments, so restore comment access and retry.',
                             result.stderr)

    def test_allowance_unneeded_for_another_vendor(self):
        for line in (ALLOWANCE, ALLOWANCE.replace('pr=1', 'pr=2'), 'Same-vendor-allowance: nonsense'):
            self.check(self.verdict(), body=f'{RECORD}\n{line}')

    def test_allowance_through_gh(self):
        """merge-preflight reads the PR and its comments with its own gh calls; only `gh` is fake here."""
        gh = self.repo / 'gh'
        gh.write_text('#!/bin/sh\ncase "$*" in\n  *"pr view 1 "*) cat pr.json ;;\n'
                      '  "api repos/EtanHey/golems/issues/1/comments?"*) cat comments.json ;;\n  *) exit 1 ;;\nesac\n')
        gh.chmod(0o755)
        (self.repo / 'pr.json').write_text(json.dumps(dict(
            headRefOid=self.head, baseRefOid=self.base, baseRefName='main', state='OPEN', isDraft=False,
            body=f'{SAME_VENDOR}\n{ALLOWANCE}', author={'login': 'builder'}, url=f'{self.repo.as_uri()}/pull/1')))
        verdict, refusal = [
            dict(id=number, body=body, author_association='OWNER', created_at='2026-01-01T00:00:00Z',
                 html_url=f'{PULL}/1#issuecomment-{number}') for number, body in ((101, self.verdict()), (100, REFUSAL))]
        preflight = runpy.run_path(str(ROOT / 'scripts/merge-preflight'))['preflight']
        scope = preflight.__globals__
        scope['watch'].update(read_required_policy=lambda *a: ([], False), read_checks=lambda *a: [],
                              latest_checks=lambda rows: rows)
        scope.update(ui_skills_gate=lambda *a: True, classify_checks=lambda *a: (True, []),
                     codex_hooks_gate=lambda *a: True)
        env = {**self.env, 'PATH': f'{self.repo}:{self.env["PATH"]}'}
        previous = Path.cwd()
        for comments, status, line in [
            ([refusal, verdict], 0, 'OK review-head'),
            ([verdict], 1, 'NOT READY: Link the Same-vendor-allowance evidence to a Vendor-refusal comment on this PR.'),
        ]:
            (self.repo / 'comments.json').write_text(json.dumps(comments))
            out = io.StringIO()
            try:
                os.chdir(self.repo)
                with redirect_stdout(out), patch.dict(os.environ, env, clear=True):
                    self.assertEqual(preflight('EtanHey/golems', 1, self.head), status, out.getvalue())
            finally:
                os.chdir(previous)
            self.assertIn(line, out.getvalue().splitlines())

    def test_examples_are_not_verdicts(self):
        approval = self.verdict()
        for line in ['> ' + approval, '    ' + approval, f'```text\n{approval}\n```', f'~~~\n{approval}\n~~~',
                     f'<pre>\n{approval}\n</pre>', f'<!--\n{approval}\n-->']:
            self.check(line, error='owner or a collaborator')
        self.check(approval + '\n' + approval, error='exactly one')

    def test_same_file(self):
        path = self.repo / 'shared'
        lines = [f'{i}\n' for i in range(40)]
        path.write_text(''.join(lines))
        self.git('add', 'shared')
        self.git('commit', '-qm', 'shared baseline')
        self.git('branch', '-f', 'main')
        path.write_text(''.join(lines[:-1] + ['topic\n']))
        self.git('commit', '-qam', 'topic edit')
        self.head = self.git('rev-parse', 'HEAD')
        approval = self.verdict()
        changes = self.verdict('CHANGES', 2, self.git('rev-parse', 'HEAD^'))
        lead = self.verdict('LEAD-CHECK', 2)
        body = RECORD.replace('1/0', '2/0')
        self.git('switch', '-q', 'main')
        path.write_text(''.join(['base\n'] + lines[1:]))
        self.git('commit', '-qam', 'base edit')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', 'topic')
        self.git('merge', '--no-edit', 'main')
        self.head = self.git('rev-parse', 'HEAD')
        with self.subTest('approval'):
            self.check(approval)
        with self.subTest('lead'):
            self.check(changes, lead, body=body)
        with self.subTest('repeat'):
            self.check(changes, lead, self.verdict('LEAD-CHECK', 2), body=body)
        path.write_text('hidden edit')
        self.git('commit', '--amend', '-qam', 'extra change')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(approval, error='diff changed')
        self.check(changes, lead, body=body, error='diff changed')

    def test_aliases(self):
        for group in ['codex openai gpt chatgpt', 'claude anthropic claude-code',
                      'cursor grok grok-build xai', 'gemini google antigravity']:
            for a, b in combinations(group.split(), 2):
                with self.subTest(a=a, b=b):
                    self.check(self.verdict().replace('claude', b), error='shares',
                               body=RECORD.replace('claude', b).replace('codex', a))
        self.check(self.verdict(), body=RECORD.replace('codex', 'unknown'), error='Unknown vendor')

    def test_hidden(self):
        self.check(f'Looks fine <!--\n{self.verdict()}\n-->', error='owner or a collaborator')

    def test_empty(self):
        self.git('switch', '-q', 'main')
        self.git('commit', '--allow-empty', '-qm', 'empty')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(self.verdict(head=self.base), error='empty')

    def test_conflict(self):
        approval = self.verdict()
        self.git('switch', '-q', 'main')
        path = self.repo / 'feature'
        path.write_text('upstream')
        self.git('add', 'feature')
        self.git('commit', '-qm', 'upstream version')
        self.base = self.git('rev-parse', 'HEAD')
        path.write_text('resolved')
        self.git('commit', '-qam', 'resolution')
        self.head = self.git('rev-parse', 'HEAD')
        self.check(approval, error='conflicts')
