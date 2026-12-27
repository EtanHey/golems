"""Exercise the preflight CLI, its receipt, and the real pr-watch joins with synthetic GitHub reads."""
import io
import json
import os
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
load_preflight = runpy.run_path(str(HERE / 'test_merge_required.py'))['load_preflight']
HEAD = 'a' * 40
ROOT = 'repos/sample/project'
FLAG = ['--reviewed-unstarted', 'Tests', '51', '52']
LABEL = f'Tests @ {HEAD} run 27/1 check 81'


def fixture():
    check = dict(id=81, name='Tests', app=dict(id=15368, slug='github-actions'),
                 head_sha=HEAD, status='completed', conclusion='failure', started_at=None,
                 check_suite=dict(id=44), output=dict(annotations_count=1))
    run = dict(id=27, name='CI', workflow_id=13, run_attempt=1, check_suite_id=44,
               event='pull_request', status='completed', conclusion='failure', head_sha=HEAD,
               repository=dict(full_name='sample/project'), head_repository=dict(full_name='sample/project'),
               pull_requests=[dict(number=7, head=dict(sha=HEAD), base=dict(ref='main'))])
    hand = dict(fullDatabaseId='51', body=f'Hand-run passed: {LABEL}\nCommand: bun test',
                lastEditedAt=None, isMinimized=False, author=dict(login='tester', __typename='User'),
                createdAt='2026-01-01T01:00:00Z')
    owner = dict(hand, fullDatabaseId='52', author=dict(login='EtanHey', __typename='User'),
                 body=f'Approve reviewed unstarted check: {LABEL} evidence 51', createdAt='2026-01-01T02:00:00Z')
    pr = dict(headRefOid=HEAD, baseRefOid='b'*40, baseRefName='main', state='OPEN', isDraft=False,
              changedFiles=0, mergeStateStatus='UNSTABLE', mergeable='MERGEABLE')
    comments = dict(nodes=[hand, owner], totalCount=2)
    pull = dict(number=7, headRefOid=HEAD, comments=comments,
                reviewThreads=dict(nodes=[], pageInfo=dict(hasNextPage=False, endCursor=None)))
    repo = dict(nameWithOwner='sample/project', visibility='PRIVATE', isPrivate=True, pullRequest=pull)
    annotation = dict(annotation_level='failure', message='The job was not started because recent account '
                      'payments have failed or your spending limit needs to be increased.')
    return dict(check=check, run=run, hand=hand, owner=owner, pr=pr, after=pr.copy(), repo=repo,
                comments=comments, pull=pull, annotation=annotation, flags=FLAG, statuses=[], rules=[],
                protection=dict(required_status_checks=None), graphql=dict(data=dict(repository=repo)),
                jobs=dict(total_count=0, jobs=[]), runs=dict(total_count=1, workflow_runs=[run]),
                checks=dict(total_count=1, check_runs=[check]), annotations=[annotation])


def unassigned_job():
    f = fixture()
    start, end = '2026-01-01T00:00:10Z', '2026-01-01T00:00:15Z'
    f['check'].update(started_at=start, completed_at=end)
    f['job'] = dict(id=81, name='Tests', run_id=27, run_attempt=1, head_sha=HEAD,
                    status='completed', conclusion='failure', created_at=start, started_at=start,
                    completed_at=end, runner_id=0, runner_group_id=0, runner_name='',
                    runner_group_name='', steps=[])
    f['jobs'].update(total_count=1, jobs=[f['job']])
    f['annotation']['message'] += " Please check the 'Billing & plans' section in your settings"
    return f


class ReviewedUnstarted(unittest.TestCase):
    def setUp(self):
        self.cli = load_preflight(self)

    def gate(self, f):
        watch = self.cli['watch']
        views = iter([f['pr'], f['after']])
        comments = iter([f['graphql'], f.get('final', f['graphql'])])
        routes = {
            '/rules/branches/main': 'rules', '/branches/main/protection': 'protection',
            f'/commits/{HEAD}/check-runs?filter=all': 'checks', f'/commits/{HEAD}/statuses': 'statuses',
            f'/actions/runs?head_sha={HEAD}': 'runs', '/actions/runs/27/jobs?filter=all': 'jobs',
            '/check-runs/81/annotations': 'annotations', '/pulls/7/files': 'files',
        }
        f['files'] = []

        def read(argv, **kwargs):
            if argv[0] == 'pr':
                return next(views)
            endpoint = argv[1]
            if endpoint == 'graphql':
                self.assertIn('pr=7', argv)
                key = 'graphql'
                if 'fullDatabaseId' in argv[3] and f.get('unavailable') != key:
                    return deepcopy(next(comments))
            else:
                self.assertTrue(endpoint.startswith(ROOT + '/'))
                path = endpoint[len(ROOT):].split('&per_page=')[0].split('?per_page=')[0]
                key = routes[path]
            if key == f.get('unavailable'):
                raise watch['GhCommandError']('lookup failed')
            if endpoint.endswith('per_page=100') and key in f.get('refresh', {}):
                return f['refresh'][key]
            return deepcopy(f[key])

        argv = ['merge-preflight', 'sample/project', '7', '--head', HEAD, *f['flags']]
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}), \
                patch.dict(watch, gh_json=read), patch.dict(watch['read_checks'].__globals__, gh_json=read), \
                patch('sys.argv', argv), redirect_stdout(out), redirect_stderr(out):
            rc = self.cli['main']()
            receipt = json.loads(self.cli['receipt_path']('sample/project', 7).read_text())
        self.assertEqual(receipt['verdict'], 'MERGE-READY' if rc == 0 else 'NOT READY')
        self.assertNotIn('ADMIN-ELIGIBLE', out.getvalue())
        self.assertNotIn('bun test', out.getvalue())
        return rc, out.getvalue()

    def refused(self, f):
        rc, out = self.gate(f)
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn('AUDIT', out)

    def test_unassigned_job_with_github_timestamps(self):
        rc, out = self.gate(unassigned_job())
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count('AUDIT reviewed-unstarted'), 1)
        self.assertIn('run=27/1 check=81', out)

    def test_unassigned_job_needs_complete_and_consistent_evidence(self):
        for key, value in [
            ('runner_id', 71), ('runner_group_id', 11), ('runner_id', False), ('runner_group_id', None),
            ('runner_name', 'worker'), ('runner_group_name', 'default'), ('steps', [dict(name='Checkout')]),
            ('steps', None), ('started_at', '2026-01-01T00:00:11Z'), ('created_at', '2026-01-01T00:00:09Z'),
            ('completed_at', None), ('run_id', 28), ('run_attempt', 2), ('run_attempt', True),
            ('head_sha', 'b'*40), ('id', 82), ('name', 'Other'), ('conclusion', 'cancelled'), ('status', 'queued'),
        ]:
            for phase in ('both', 'initial', 'fresh'):
                with self.subTest(key=key, value=value, phase=phase):
                    f = unassigned_job()
                    if phase != 'both':
                        f['refresh'] = dict(jobs=deepcopy(f['jobs']))
                    if phase == 'fresh':
                        f['refresh']['jobs']['jobs'][0][key] = value
                    else:
                        f['job'][key] = value
                    self.refused(f)
        for key in unassigned_job()['job']:
            with self.subTest(missing=key):
                f = unassigned_job()
                del f['job'][key]
                self.refused(f)

    def test_raw_check_independent_of_job_and_other_gates(self):
        for key, value in [
            ('id', 82), ('name', 'Other'), ('head_sha', 'b'*40), ('check_suite', dict(id=45)),
            ('app', dict(id=33, slug='github-actions')), ('status', 'pending'), ('conclusion', 'cancelled'),
            ('started_at', None), ('completed_at', '2026-01-01T00:00:16Z'), ('output', dict(annotations_count=0)),
        ]:
            with self.subTest(fresh_check=key):
                f = unassigned_job()
                f['refresh'] = dict(checks=dict(total_count=1, check_runs=[dict(f['check'], **{key: value})]))
                self.refused(f)
        for area, key, value in [
            ('annotation', 'message', 'The job failed'), ('annotation', 'annotation_level', 'warning'),
            ('run', 'run_attempt', 2), ('run', 'pull_requests', []), ('run', 'check_suite_id', 45),
            ('owner', 'lastEditedAt', '2026-01-01T03:00:00Z'), ('repo', 'isPrivate', False),
            ('after', 'mergeStateStatus', 'BLOCKED'), ('after', 'headRefOid', 'b'*40),
            ('protection', 'required_status_checks', dict(contexts=['Tests'])),
        ]:
            with self.subTest(area=area, key=key):
                f = unassigned_job()
                f[area][key] = value
                self.refused(f)
        f = unassigned_job()
        f['jobs'].update(total_count=2, jobs=[f['job'], dict(f['job'])])
        self.refused(f)
        f = unassigned_job()
        f['refresh'] = dict(jobs=dict(total_count=0, jobs=[]))
        self.refused(f)
        f = unassigned_job()
        f['annotation']['message'] += ' unrelated text'
        self.refused(f)
        self.refused(dict(unassigned_job(), flags=[]))

    def test_reviewed_only(self):
        rc, out = self.gate(fixture())
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count('AUDIT reviewed-unstarted'), 1)
        self.assertIn(f'head={HEAD} run=27/1 check=81', out)
        self.assertIn('evidence=51 approval=52 account=EtanHey', out)
        for flags in ([], ['--advisory-ruling', 'approved'], FLAG + FLAG, FLAG[:-1]+['51'],
                      [FLAG[0], 'Other', '51', '52']):
            with self.subTest(flags=flags):
                self.refused(dict(fixture(), flags=flags))
        green = fixture()
        green['flags'] = []
        green['run']['conclusion'] = green['check']['conclusion'] = 'success'
        rc, out = self.gate(green)
        self.assertEqual(rc, 0, out)
        self.assertNotIn('AUDIT', out)

    def test_each_boundary(self):
        for area, key, values in [
            ('repo', 'visibility', ['PUBLIC', 'INTERNAL']), ('repo', 'isPrivate', [False]),
            ('repo', 'nameWithOwner', ['sample/other']), ('pull', 'number', [8]),
            ('pull', 'headRefOid', ['b'*40]), ('after', 'headRefOid', ['b'*40]),
            ('after', 'baseRefOid', ['a'*40]), ('after', 'isDraft', [True]),
            ('after', 'mergeable', ['UNKNOWN']), ('after', 'mergeStateStatus', ['BLOCKED', 'BEHIND']),
            ('pr', 'mergeStateStatus', ['BLOCKED', 'UNKNOWN']), ('pr', 'mergeable', ['CONFLICTING']),
            ('check', 'started_at', ['2026-01-01T00:00:00Z']), ('check', 'head_sha', ['b'*40]),
            ('check', 'app', [dict(id=7, slug='github-actions'), dict(id=15368, slug='external')]),
            ('check', 'check_suite', [dict(id=45)]), ('check', 'output', [dict(annotations_count=2)]),
            ('check', 'conclusion', ['cancelled', 'timed_out']), ('check', 'status', ['queued']),
            ('run', 'name', ['Security checks']), ('run', 'status', ['in_progress']),
            ('run', 'conclusion', ['cancelled', 'startup_failure']),
            ('run', 'event', ['push']), ('run', 'run_attempt', [2, None]), ('run', 'pull_requests', [[],
                [dict(number=8, head=dict(sha=HEAD), base=dict(ref='main'))],
                [dict(number=7, head=dict(sha='b'*40), base=dict(ref='main'))]]),
            ('run', 'repository', [dict(full_name='sample/other')]),
            ('run', 'head_repository', [dict(full_name='fork/project')]),
            ('annotation', 'message', ['Tests failed', 'Billing', '']), ('annotation', 'annotation_level', ['notice']),
            ('comments', 'totalCount', [3]), ('graphql', 'errors', [[dict(message='incomplete')]]),
            ('hand', 'body', [f'Hand-run passed: {LABEL}', f'Hand-run failed: {LABEL}\nCommand: bun test',
                              f'Hand-run passed: {LABEL}\nCommand:   ', f'Hand-run passed: {LABEL}\nCommand: ...']),
            ('owner', 'author', [dict(login='other', __typename='User'), dict(login='EtanHey', __typename='Bot')]),
            ('owner', 'body', ['Approved', f'Do not approve reviewed unstarted check: {LABEL} evidence 51']),
            ('owner', 'createdAt', ['2026-01-01T00:30:00Z']), ('owner', 'lastEditedAt', ['2026-01-01T03:00:00Z']),
            ('hand', 'lastEditedAt', ['2026-01-01T03:00:00Z']), ('owner', 'isMinimized', [True]),
        ]:
            for value in values:
                with self.subTest(area=area, key=key, value=value):
                    f = fixture()
                    f[area][key] = value
                    self.refused(f)

    def test_unreadable_missing_partial_and_changed_data(self):
        for key in ('jobs', 'runs', 'checks', 'annotations', 'graphql', 'rules', 'protection'):
            with self.subTest(unavailable=key):
                self.refused(dict(fixture(), unavailable=key))
        for key in ('jobs', 'runs', 'checks'):
            with self.subTest(incomplete=key):
                f = fixture()
                f[key]['total_count'] += 1
                self.refused(f)
        for area, key in [('jobs', 'total_count'), ('check', 'started_at'), ('owner', 'lastEditedAt'),
                          ('run', 'run_attempt'), ('repo', 'visibility'), ('pull', 'headRefOid')]:
            with self.subTest(missing=key):
                f = fixture()
                del f[area][key]
                self.refused(f)
        f = fixture()
        for key, data in [
            ('jobs', dict(total_count=1, jobs=[dict(id=99, started_at='2026-01-01T00:00:00Z')])),
            ('jobs', dict(total_count=0, jobs=None)), ('runs', dict(total_count=0, workflow_runs=[])),
            ('runs', dict(total_count=1, workflow_runs=[dict(f['run'], id=28)])),
            ('runs', dict(total_count=1, workflow_runs=[dict(f['run'], run_attempt=2)])),
            ('checks', dict(total_count=1, check_runs=[dict(f['check'], id=82)])),
            ('checks', dict(total_count=2, check_runs=[f['check'], dict(f['check'], name='Sibling', id=82)])),
        ]:
            with self.subTest(refresh=key, data=data):
                self.refused(dict(fixture(), refresh={key: data}))

    def test_no_ambient_or_cross_run_approval(self):
        for change in ('edited', 'removed', 'moved'):
            with self.subTest(during_reads=change):
                final = fixture()
                if change == 'edited':
                    final['owner']['lastEditedAt'] = '2026-01-02T00:00:00Z'
                elif change == 'removed':
                    final['comments'].update(nodes=[final['hand']], totalCount=1)
                else:
                    final['pull']['headRefOid'] = 'b'*40
                self.refused(dict(fixture(), final=final['graphql']))
        for who in ('hand', 'owner'):
            for old, new in [('Tests', 'Other'), (HEAD, HEAD[:8]), (HEAD, 'b'*40), ('27/1', '27/2'),
                             ('27/1', '28/1'), ('check 81', 'check 82')]:
                with self.subTest(who=who, change=new):
                    f = fixture()
                    f[who]['body'] = f[who]['body'].replace(old, new)
                    self.refused(f)
            f = fixture()
            f['comments'].update(nodes=[f[who]], totalCount=1)
            self.refused(f)
        f = fixture()
        f['owner']['body'] = f['owner']['body'].replace('evidence 51', 'evidence 50')
        self.refused(f)

    def test_other_gates_stay_strict(self):
        f = fixture()
        f['jobs'].update(total_count=1, jobs=[dict(id=82, name='other', status='completed',
                                               conclusion='success', started_at='2026-01-01T00:00:00Z')])
        self.refused(f)
        f['refresh'] = dict(jobs=dict(total_count=0, jobs=[]))
        self.refused(f)
        for name, state in [('Tests', 'success'), ('Other', 'failure'), ('Other', 'pending')]:
            self.refused(dict(fixture(), statuses=[dict(context=name, state=state)]))
        f = fixture()
        f['pull']['reviewThreads']['nodes'] = [dict(isResolved=False, comments=dict(nodes=[]))]
        self.refused(f)
        f = fixture()
        f['pr']['changedFiles'] = 1
        self.refused(f)
        for context in ('Tests', 'Missing'):
            f = fixture()
            f['protection']['required_status_checks'] = dict(contexts=[context])
            self.refused(f)
        f = fixture()
        f['rules'] = [dict(type='required_status_checks', parameters=dict(
            required_status_checks=[dict(context='Suite')], strict_required_status_checks_policy=True))]
        f['statuses'] = [dict(context='Suite', state='success')]
        f['protection']['required_status_checks'] = dict(contexts=['Tests'])
        self.refused(f)
