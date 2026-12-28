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
  changes:
    steps:
      - id: filter
        if: github.event_name == 'pull_request'
        uses: dorny/paths-filter@v3
        with:
          # Match the Swift build inputs.
          # Keep the paths in a literal list.
          filters: |
            brain_bar:
              - 'brain-bar/**'
              - 'scripts/launchd/**'
              - '.github/workflows/**'
              - '**/*.swift'
              - '**/Package.resolved'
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
                        head_branch='main', created_at=self.stamp(1), updated_at=self.stamp(0))
        self.push = dict(self.run, id=70, event='push', created_at=self.stamp(2), conclusion='failure')
        self.jobs = [dict(name='Analyze (swift)', status='completed', conclusion='success')]
        self.extra = []
        self.rules = []
        self.classic = None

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
            if endpoint == root + '/branches/main/protection':
                return dict(required_status_checks=self.classic)
            self.extra.append(endpoint)
            if endpoint == root:
                return dict(default_branch='main')
            if endpoint == f'{root}/contents/.github/workflows/codeql.yml?ref={BASE}':
                if self.workflow is None:
                    raise watch['GhCommandError']('unavailable')
                return dict(encoding='base64', content=base64.b64encode(self.workflow.encode()).decode())
            if '.swift?ref=' in endpoint.lower():
                return dict(encoding='base64', content='Ly8gZml4dHVyZQ==')
            for event, run in [('push', self.push), ('schedule', self.run)]:
                if endpoint == f'{root}/actions/workflows/codeql.yml/runs?branch=main&event={event}&status=completed&per_page=1':
                    return dict(workflow_runs=[run] if run else [])
            self.fail(endpoint)

        def rows(endpoint, key, deadline):
            if endpoint == root + '/rules/branches/main':
                return self.rules
            if endpoint == root + '/pulls/19/files':
                return next(files)
            self.assertEqual(endpoint, root + '/actions/runs/71/jobs?filter=latest')
            return self.jobs

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}), \
                patch('sys.argv', ['merge-preflight', self.repo, '19', '--head', HEAD]), \
                patch.dict(watch['read_required_policy'].__globals__, gh_json=read, api_list=rows), \
                patch.dict(watch, gh_json=read, api_list=rows, read_checks=lambda *a: self.checks), redirect_stdout(out):
            rc = main()
        return rc, out.getvalue()

    def accepted(self):
        rc, out = self.gate()
        self.assertEqual(rc, 0, out)
        self.assertIn('OK security Analyze (swift) and CodeQL: no Swift in this change, '
                      f'last full scan of main {self.stamp(1)[:10]} SUCCESS', out)
        self.assertNotIn('NOT-OK', out)

    def test_accept(self):
        self.accepted()

    def test_classic_required_scan_is_never_excused(self):
        self.rules = [dict(type='required_status_checks', parameters=dict(
            required_status_checks=[dict(context=self.other['name'])], strict_required_status_checks_policy=True))]
        for row in (self.swift, self.code):
            with self.subTest(name=row['name']):
                self.classic = dict(contexts=[row['name']])
                rc, out = self.gate()
                self.assertEqual(rc, 1, out)
                self.assertIn(f"NOT-OK {row['name']} app=None", out)
                self.assertNotIn('OK security Analyze (swift) and CodeQL', out)
                self.assertIn('NOT READY', out)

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

    def test_filter_variations(self):
        for source in [
            WORKFLOW.replace('        with:', '        name: Check paths\n        with:'),
            WORKFLOW.replace("- id: filter\n", "- name: Paths\n        id: filter\n"),
            WORKFLOW.replace("- id: filter", "- uses: dorny/paths-filter@v3").replace(
                "        uses: dorny/paths-filter@v3", "        id: filter"),
            WORKFLOW.replace('        uses:', '\n        # action\n        uses:'),
            WORKFLOW.replace('          filters:', '          token: sample\n          filters:'),
            WORKFLOW.replace('      - run:', '          list-files: shell\n      - run:'),
            WORKFLOW.replace('            brain_bar:', "            docs:\n              - 'docs/**'\n            brain_bar:"),
            WORKFLOW.replace('      - run:', "            docs:\n              - 'docs/**'\n      - run:"),
            WORKFLOW.replace("              - 'scripts", "\n              # next\n              - 'scripts"),
            WORKFLOW.replace("'brain-bar/**'", '"brain-bar/**" # sources'),
        ]:
            with self.subTest(source=source):
                self.workflow = source
                self.accepted()

    def test_base_filter(self):
        item = "              - 'brain-bar/**'\n"
        for source in [None, WORKFLOW.replace('filter\n', 'other\n'), WORKFLOW.replace('brain_bar:', 'other:'),
                       WORKFLOW.replace(item, ''), WORKFLOW.replace(item, item * 2),
                       WORKFLOW.replace(item, item + '              - extra\n'),
                       WORKFLOW.replace('filters: |', 'filters: >'),
                       WORKFLOW.replace('filters: |', 'filters: paths.yml'),
                       WORKFLOW.replace('            brain_bar:', '            # brain_bar:').replace(
                           '              - ', '              # - '),
                       WORKFLOW + '      - id: filter\n        run: echo other\n',
                       WORKFLOW + "      - id: 'filter'\n        run: echo other\n",
                       WORKFLOW.replace('id: filter', "id: 'filter'"),
                       WORKFLOW.replace('        with:', '          nested: key\n        with:'),
                       WORKFLOW.replace('        with:', '        with: other'),
                       WORKFLOW.replace('            brain_bar:', '            brain_bar: other'),
                       WORKFLOW.replace('        with:', '        invalid\n        with:'),
                       WORKFLOW.replace('      - id:', '        id:'),
                       WORKFLOW.replace('      - id:', '      x name: sample\n        id:'),
                       WORKFLOW.replace('jobs:', 'text: |'), WORKFLOW.replace('changes:', 'changes: |'),
                       WORKFLOW.replace('dorny/', 'other/'), WORKFLOW.replace('@v3', '@'),
                       WORKFLOW.replace('        uses: dorny/paths-filter@v3\n', ''),
                       WORKFLOW.replace('        with:', '        uses: other/action@v1\n        with:'),
                       WORKFLOW.replace('          filters:', '          filters: paths.yml\n          filters:'),
                       WORKFLOW.replace('            brain_bar:', '            brain_bar: []\n            brain_bar:'),
                       WORKFLOW.replace('steps:', 'env:'), WORKFLOW.replace('        if:', '        run:'),
                       WORKFLOW.replace('              - ', '             - '),
                       WORKFLOW.replace('        if:', '        if: ok\n        if:'),
                       WORKFLOW.replace("'**/*.swift'", '**/*.swift'),
                       WORKFLOW.replace(item, item.rstrip() + ' extra\n')]:
            with self.subTest(source=source):
                self.workflow = source
                self.refused(2)

    def test_filter_drives_path_check(self):
        check = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'merge-preflight'))['swift_files']
        with self.assertRaises(ValueError):
            check(self.files, 1, {'**/README.md'})
        self.assertEqual(check(self.files, 1, {'other/**'}), {('README.md', None, 'modified')})

    def test_paths(self):
        for path in ['brain-bar/a', 'scripts/launchd/b', '.github/workflows/ci.yml',
                     '.github/workflows/codeql.yml', 'Package.resolved', 'a/Package.resolved', 'x.swift', 'a/x.swift']:
            with self.subTest(path=path):
                self.files[0].update(status='renamed', previous_filename=path)
                self.refused(3)

    def test_current_path(self):
        for path in ['brain-bar/a', '.github/workflows/other.yml', 'Brain-Bar/x.json', 'a.SWIFT']:
            with self.subTest(path=path):
                self.files[0]['filename'] = path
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
        self.checks[-1]['conclusion'] = 'success'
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
        for change in [dict(conclusion='failure'), dict(created_at=self.stamp(9)), dict(created_at='unknown'),
                       dict(created_at=self.stamp(40), updated_at=self.stamp(1)), dict(created_at=self.stamp(-1)),
                       dict(head_branch='other'), dict(event='pull_request')]:
            with self.subTest(change=change):
                original = self.run
                self.run = dict(original, **change)
                self.refused(7)
                self.run = original

    def test_newer_failed_push(self):
        self.push.update(id=72, created_at=self.stamp(0))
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
