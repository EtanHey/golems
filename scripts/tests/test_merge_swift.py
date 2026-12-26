"""Exercise merge-preflight main with invented GitHub responses."""
import base64
import io
import os
import runpy
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

HEAD, BASE = 'c' * 40, 'd' * 40
WORKFLOW = """jobs:
  paths:
    steps:
      - uses: example/filter@v2
        id: filter
        with:
          filters: |
            brain_bar:
              - '**/Package.resolved'
              - "brain-bar/**"
              - 'scripts/launchd/**'
              - '.github/workflows/ci.yml'
              - '.github/workflows/codeql.yml'
              - '**/*.swift'
      - run: echo done
"""
SUMMARY = """**Warning**: Code scanning cannot determine the alerts introduced by this pull request, because 1 configuration present on `refs/heads/main` was not found:

### Custom workflow

* :question:&nbsp;&nbsp;`/language:swift`


[View all branch alerts](/sample/project/security/code-scanning?query=pr%3A19)."""


class SwiftTests(unittest.TestCase):
    def setUp(self):
        self.repo = 'EtanHey/brainlayer'
        self.pr = dict(headRefOid=HEAD, baseRefOid=BASE, baseRefName='main', isDraft=False,
                       state='OPEN', changedFiles=1, mergeStateStatus='CLEAN')
        self.after = self.pr.copy()
        self.files = [dict(filename='README.md', status='modified')]
        self.confirm = self.files
        self.workflow = WORKFLOW
        self.swift = dict(id=51, name='Analyze (swift)', head_sha=HEAD, status='completed', conclusion='skipped')
        self.output = dict(title='1 configuration not found', summary=SUMMARY, annotations_count=0)
        self.code = dict(self.swift, id=52, name='CodeQL', conclusion='neutral', output=self.output,
                         app=dict(id=35, slug='github-advanced-security'))
        self.other = dict(self.swift, id=53, name='Analyze (python)', conclusion='success')
        self.checks = [self.swift, self.code, self.other]
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.run = dict(id=71, status='completed', conclusion='success', event='schedule',
                        head_branch='main', updated_at=self.stamp(1))
        self.push = dict(self.run, id=70, event='push', updated_at=self.stamp(2), conclusion='failure')
        self.jobs = [dict(name='Analyze (swift)', status='completed', conclusion='success')]
        self.extra = []

    def stamp(self, days):
        return (self.now - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')

    def gate(self):
        main = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'merge-preflight'))['main']
        watch = main.__globals__['watch']
        views = iter([self.pr, self.after])
        files = iter([self.files, self.confirm])
        root = 'repos/' + self.repo

        def read(argv, **kw):
            self.assertLessEqual(kw['timeout'], 120)
            if argv[0] == 'pr':
                return next(views)
            endpoint = argv[1]
            self.extra.append(endpoint)
            if endpoint == root:
                return dict(default_branch='main')
            if endpoint == f'{root}/contents/.github/workflows/codeql.yml?ref={BASE}':
                if self.workflow is None:
                    raise watch['GhCommandError']('unavailable')
                return dict(encoding='base64', content=base64.b64encode(self.workflow.encode()).decode())
            if '.swift?ref=' in endpoint:
                return dict(encoding='base64', content='Ly8gZml4dHVyZQ==')
            for event, run in [('push', self.push), ('schedule', self.run)]:
                if endpoint == f'{root}/actions/workflows/codeql.yml/runs?branch=main&event={event}&status=completed&per_page=1':
                    return dict(workflow_runs=[run] if run else [])
            self.fail(endpoint)

        def rows(endpoint, key, deadline):
            if endpoint == root + '/pulls/19/files':
                return next(files)
            self.assertEqual(endpoint, root + '/actions/runs/71/jobs?filter=latest')
            return self.jobs

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}), \
                patch('sys.argv', ['merge-preflight', self.repo, '19', '--head', HEAD]), \
                patch.dict(watch, dict(gh_json=read, api_list=rows, read_checks=lambda *a: self.checks,
                                       read_required_policy=lambda *a: ([], False))), redirect_stdout(out):
            rc = main()
        return rc, out.getvalue()

    def test_accept(self):
        rc, out = self.gate()
        self.assertEqual(rc, 0, out)
        self.assertIn('OK security Analyze (swift) and CodeQL: no Swift in this change, '
                      f'last full scan of main {self.stamp(1)[:10]} SUCCESS', out)
        self.assertNotIn('NOT-OK', out)

    def refused(self, point=None):
        rc, out = self.gate()
        self.assertEqual(rc, 1, out)
        self.assertNotIn('OK security Analyze (swift) and CodeQL', out)
        if point:
            self.assertIn('NOT-OK security Analyze (swift): SKIPPED', out)
            self.assertIn('NOT-OK security CodeQL: NEUTRAL', out)
            self.assertIn(f'Swift exception refused (point {point})', out)

    def test_other_repo(self):
        self.repo = 'sample/brainlayer'
        self.refused()
        self.assertFalse(self.extra)

    def test_base_filter(self):
        for source in [None, WORKFLOW.replace('filter\n', 'other\n'), WORKFLOW.replace('brain_bar:', 'other:'),
                       WORKFLOW.replace('ci.yml', 'other.yml'), WORKFLOW.replace('filters: |', 'filters: >'),
                       WORKFLOW + WORKFLOW, WORKFLOW.replace('      - run:', '              - extra\n      - run:')]:
            with self.subTest(source=source):
                self.workflow = source
                self.refused(2)

    def test_paths(self):
        for path in ['brain-bar/a', 'scripts/launchd/b', '.github/workflows/ci.yml',
                     '.github/workflows/codeql.yml', 'Package.resolved', 'a/Package.resolved', 'x.swift', 'a/x.swift']:
            with self.subTest(path=path):
                self.files[0].update(status='renamed', previous_filename=path)
                self.refused(3)

    def test_current_path(self):
        self.files[0]['filename'] = 'brain-bar/a'
        self.refused(3)

    def test_incomplete(self):
        self.pr['changedFiles'] = self.after['changedFiles'] = 2
        self.refused(3)

    def test_missing_old_name(self):
        self.files[0]['status'] = 'renamed'
        self.refused(3)

    def test_no_pair(self):
        for state in ['cancelled', 'failure', None]:
            self.swift.update(conclusion=state, status='completed' if state else 'queued')
            self.refused()
        self.checks.remove(self.swift)
        self.refused()
        self.assertFalse(self.extra)

    def test_other_run(self):
        self.checks.append(dict(self.swift, id=61, workflow_id=11, conclusion='failure'))
        self.refused(4)

    def test_wrong_head(self):
        self.swift.update(head_sha=BASE)
        self.refused(4)

    def test_wrong_app(self):
        self.code['app']['slug'] = 'other'
        self.refused(5)

    def test_wrong_code_head(self):
        self.code['head_sha'] = BASE
        self.refused(5)

    def test_wrong_title(self):
        self.output['title'] = 'Unknown result'
        self.refused(5)

    def test_unreadable_scan(self):
        self.run = {'id': 10}
        self.refused(7)

    def test_annotations(self):
        self.output['annotations_count'] = 1
        self.refused(5)

    def test_summary(self):
        for summary in [SUMMARY.replace('swift', 'ruby'), SUMMARY.replace('1 configuration', '2 configurations'),
                        SUMMARY + '\n* `/language:go`', 'missing /language:swift', None]:
            with self.subTest(summary=summary):
                self.output['summary'] = summary
                self.refused(5)

    def test_other_security(self):
        for name in ['Analyze (python)', 'Secret Scanning']:
            self.other.update(name=name, conclusion='neutral')
            self.refused(6)

    def test_scan(self):
        for change in [dict(conclusion='failure'), dict(updated_at=self.stamp(9)), dict(updated_at='unknown'),
                       dict(head_branch='other'), dict(event='pull_request')]:
            with self.subTest(change=change):
                original = self.run
                self.run = dict(original, **change)
                self.refused(7)
                self.run = original

    def test_newer_failed_push(self):
        self.push.update(id=72, updated_at=self.stamp(0))
        self.refused(7)

    def test_missing_runs(self):
        self.run = self.push = None
        self.refused(7)

    def test_scan_job(self):
        self.jobs[0]['conclusion'] = 'skipped'
        self.refused(7)
        self.jobs.clear()
        self.refused(7)

    def test_files_changed(self):
        self.confirm = [dict(filename='other.md', status='modified')]
        self.refused(3)

    def test_count_changed(self):
        self.after['changedFiles'] = 2
        self.refused(3)

    def test_base_changed(self):
        self.after['baseRefOid'] = HEAD
        self.refused()
