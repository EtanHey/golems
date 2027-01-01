"""Required-check fixtures exercise the real readiness predicate, including reruns."""
import os
import runpy
import unittest
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
WATCH = runpy.run_path(str(Path(os.environ.get('MERGE_RULE_ROOT', ROOT)) / 'scripts/pr-watch'))
# A PR with no changed files: the UI design-skills gate has nothing to check.
NO_FILES = {'api_list': lambda *a, **kw: []}

# runpy compiles both scripts on every load. Cache by source and filename,
# leaving execution, module metadata and each fresh globals dict to runpy.
compile_script = lru_cache(maxsize=2)(compile)


def load_preflight(case):
    """Keep runpy isolation and reuse only the Node launcher within this test."""
    import json
    import select
    import subprocess
    from types import SimpleNamespace

    def run(args, *, input, timeout, capture_output, text):
        case.assertTrue(capture_output and text)
        case.assertEqual(args[0], 'node')
        case.assertIn(args[1], [str(ROOT / 'scripts/ci' / name)
                                for name in ('ui-skills-check.mjs', 'defect-class.mjs')])
        if not hasattr(case, 'launcher'):
            fixture = Path(__file__).parent / 'fixtures/merge-required/checkers.mjs'
            case.launcher = subprocess.Popen(
                ['node', str(fixture)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                text=True, encoding='utf-8', env={'PATH': os.environ['PATH']})
            case.addCleanup(stop, case.launcher)
        child = case.launcher
        print(json.dumps([args[1], args[2:], input]), file=child.stdin, flush=True)
        if not select.select([child.stdout], [], [], timeout)[0]:
            child.kill()
            case.fail(f'checker timed out: {args}')
        return subprocess.CompletedProcess(args, *json.loads(child.stdout.readline()))

    def stop(child):
        child.stdin.close()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise
        finally:
            child.stdout.close()
        case.assertEqual(child.returncode, 0)

    with patch.object(runpy, 'compile', compile_script, create=True):
        ns = runpy.run_path(str(ROOT / 'scripts/merge-preflight'))
    ns['preflight'].__globals__['subprocess'] = SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired)
    return ns


class RequiredCheckTests(unittest.TestCase):
    def verdict(self, rows):
        return WATCH['checks_verdict'](dict(requiredChecks=[('suite', None)], statusCheckRollup=rows))

    def row(self, conclusion='success', status='completed', id=1):
        return dict(id=id, name='suite', status=status, conclusion=conclusion)

    def test_skipped_required_suite(self):
        self.assertNotEqual(self.verdict([self.row('skipped')]), 'green')

    def test_queued_required_suite(self):
        self.assertNotEqual(self.verdict([self.row(None, 'queued')]), 'green')

    def test_cancelled_required_suite(self):
        self.assertNotEqual(self.verdict([self.row('cancelled')]), 'green')

    def test_missing_required_suite(self):
        self.assertNotEqual(self.verdict([dict(context='other', state='SUCCESS')]), 'green')

    def test_latest_rerun_success(self):
        self.assertEqual(self.verdict([self.row('failure'), self.row(id=2)]), 'green')

    def test_latest_queued_rerun_blocks_old_green(self):
        self.assertNotEqual(self.verdict([self.row(), self.row(None, 'queued', 2)]), 'green')

    def test_neutral_required_suite(self):
        self.assertNotEqual(self.verdict([self.row('neutral')]), 'green')

    def test_all_green(self):
        self.assertEqual(self.verdict([self.row()]), 'green')

    def test_optional_skipped_control(self):
        self.assertEqual(self.verdict([self.row(), dict(id=2, name='optional', status='completed', conclusion='skipped')]), 'green')


class PreflightTests(unittest.TestCase):
    def test_fixture_states_and_head_confirmation(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        ns = load_preflight(self)
        preflight = ns['preflight']
        watch = preflight.__globals__['watch']
        head = 'a' * 40
        pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False)
        for conclusion, status, expected in [('skipped', 'completed', 1), (None, 'queued', 1),
                ('cancelled', 'completed', 1), ('success', 'completed', 0)]:
            with self.subTest(conclusion=conclusion), patch.dict(watch, {**NO_FILES,
                'gh_json': lambda *a, **kw: pr,
                'read_required_policy': lambda *a: ([('suite', None)], True),
                'read_checks': lambda *a: [dict(id=1, name='suite', status=status, conclusion=conclusion)]
            }), redirect_stdout(StringIO()):
                self.assertEqual(preflight('owner/repo', 1, head), expected)
        for rows in [[], [dict(id=1, name='other', status='completed', conclusion='success')]]:
            with patch.dict(watch, {**NO_FILES,'gh_json': lambda *a, **kw: pr,
                    'read_required_policy': lambda *a: ([('suite', None)], True), 'read_checks': lambda *a: rows}), redirect_stdout(StringIO()):
                self.assertEqual(preflight('owner/repo', 1, head), 1)
        with patch.dict(watch, {**NO_FILES,'gh_json': lambda *a, **kw: dict(pr, isDraft=True)}), redirect_stdout(StringIO()):
            self.assertEqual(preflight('owner/repo', 1, head), 1)
        reads = iter([pr, dict(pr, headRefOid='b' * 40)])
        with patch.dict(watch, {**NO_FILES,'gh_json': lambda *a, **kw: next(reads),
                'read_required_policy': lambda *a: ([('suite', None)], True),
                'read_checks': lambda *a: [dict(id=1, name='suite', status='completed', conclusion='success')]}), redirect_stdout(StringIO()):
            self.assertEqual(preflight('owner/repo', 1, head), 1)

        with self.subTest(isolation='independent cases'):
            import time
            other = unittest.TestCase()
            self.addCleanup(other.doCleanups)
            with patch.dict(watch, {'case_marker': True}):
                fresh = load_preflight(other)
                self.assertNotIn('case_marker', fresh['preflight'].__globals__['watch'])
                result = fresh['run_checker']({'files': []}, time.monotonic() + 30, '--needs-content')
                self.assertEqual((result.returncode, result.stdout.strip()), (0, '[]'))
                self.assertIsNot(self.launcher, other.launcher)


# Distinct source identities deliberately use colliding names and unrelated IDs.
def collision_cases():
    skipped = dict(id=1, name='suite', status='completed', conclusion='skipped',
                   app={'id': 7}, workflowName='first', workflow_id=501)
    return {
        'P1_workflows': [skipped, dict(skipped, id=2, conclusion='success', workflowName='second', workflow_id=502)],
        'P2_apps': [skipped, dict(skipped, id=2, conclusion='success', app={'id': 8})],
        'P3_status_namespace': [skipped, dict(id=999, context='suite', state='success')],
    }


class CollisionTests(unittest.TestCase):
    def test_required_context_preserves_every_source(self):
        for name, rows in collision_cases().items():
            with self.subTest(case=name):
                data = dict(requiredChecks=[('suite', None)], statusCheckRollup=rows)
                self.assertNotEqual(WATCH['checks_verdict'](data), 'green')

    def test_preflight_rejects_source_collisions(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        preflight = load_preflight(self)['preflight']
        watch = preflight.__globals__['watch']
        head = 'a' * 40
        pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus='CLEAN')
        for name, rows in collision_cases().items():
            with self.subTest(case=name), patch.dict(watch, {**NO_FILES,
                    'gh_json': lambda *a, **kw: pr,
                    'read_required_policy': lambda *a: ([('suite', None)], True),
                    'read_checks': lambda *a: rows}), redirect_stdout(StringIO()):
                self.assertEqual(preflight('owner/repo', 1, head), 1)

    def test_latest_success_per_source_and_all_sources_green(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        rows = collision_cases()['P1_workflows']
        rows.append(dict(rows[0], id=3, conclusion='success'))
        data = dict(requiredChecks=[('suite', None)], statusCheckRollup=rows)
        self.assertEqual(WATCH['checks_verdict'](data), 'green')
        preflight = load_preflight(self)['preflight']
        head = 'a' * 40
        pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus='CLEAN')
        with patch.dict(preflight.__globals__['watch'], {**NO_FILES,
                'gh_json': lambda *a, **kw: pr,
                'read_required_policy': lambda *a: ([('suite', None)], True),
                'read_checks': lambda *a: rows}), redirect_stdout(StringIO()):
            self.assertEqual(preflight('owner/repo', 1, head), 0)


class AdvisoryPreflightTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)  # main() writes its receipt under HOME: never the real one

    def gate(self, extra=(), ruling=None, threads=(), required='success', repo='owner/repo',
             policy=([('suite', None)], True), rows=None, classic=None, read_checks=None):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        ns = load_preflight(self)
        head = 'a' * 40
        pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN',
                  isDraft=False, mergeStateStatus='BEHIND')
        pages = iter(threads)

        def gh_json(argv, **kwargs):
            if argv[:2] == ['api', 'graphql']:
                return next(pages)
            if argv[0] == 'api' and argv[1].endswith('/protection'):
                self.assertEqual(argv[1], f'repos/{repo}/branches/master/protection')
                self.assertIs(kwargs.get('unprotected_ok'), True)
                if classic == 'unreadable':
                    raise ns['watch']['GhCommandError']('protection unavailable')
                # None is the reader's answer for an unprotected branch (HTTP 404).
                return dict(required_status_checks=classic)
            self.assertEqual(argv[:2], ['pr', 'view'])
            return pr

        out, err = StringIO(), StringIO()
        argv = ['merge-preflight', repo, '1', '--head', head]
        if ruling is not None:
            argv.extend(['--advisory-ruling', ruling])
        def rules(endpoint, key, deadline):
            self.assertEqual(endpoint, f'repos/{repo}/rules/branches/master')
            if policy == 'unreadable':
                raise ns['watch']['GhCommandError']('policy unavailable')
            contexts, strict = policy
            return [dict(type='required_status_checks', parameters=dict(
                required_status_checks=[dict(context=name, integration_id=app) for name, app in contexts],
                strict_required_status_checks_policy=strict))]

        checks = [self.check('suite', required), *extra] if rows is None else rows
        # The golems-only hook and review gates need live data; stub them so only check rules decide.
        golems = {name: lambda *a: True for name in ('codex_hooks_gate', 'review_head_gate')
                  } if repo.lower() == 'etanhey/golems' else {}
        with patch.dict(ns['watch']['read_required_policy'].__globals__, api_list=rules, gh_json=gh_json), \
                patch.dict(ns['watch'], {**NO_FILES, 'gh_json': gh_json,
                           'read_checks': read_checks or (lambda *a: checks)}), \
                patch.dict(ns['main'].__globals__, golems), \
                patch('sys.argv', argv), patch.dict(os.environ, {'HOME': str(self.home)}), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                rc = ns['main']()
            except SystemExit as error:
                rc = error.code
        return rc, out.getvalue().splitlines(), err.getvalue()

    @staticmethod
    def check(name, conclusion='failure', app=None, status='completed'):
        return dict(name=name, status=status, conclusion=conclusion, app=app)

    @staticmethod
    def page(*threads, cursor=None):
        return {'data': {'repository': {'pullRequest': {'reviewThreads': {
            'nodes': [dict(isResolved=resolved, comments={'nodes': [
                {'author': {'__typename': kind, 'login': login}}]}) for resolved, kind, login in threads],
            'pageInfo': dict(hasNextPage=cursor is not None, endCursor=cursor),
        }}}}}

    ADVISORY = dict(name='Example Analyzer', status='completed', conclusion='failure',
                    app={'id': 99, 'slug': 'example-analyzer'})
    LEGACY_ADVISORY = dict(context='DeepSource: Python', state='failure', creator=None)

    def test_advisory_red_with_ruling_is_ready_with_note(self):
        pages = [self.page((True, 'Bot', 'example-analyzer'), (True, 'User', 'other'))]
        rc, lines, err = self.gate([self.ADVISORY], 'ruling-X', pages)
        self.assertEqual(rc, 0, (lines, err))
        self.assertEqual(lines[-1], 'READY-WITH-NOTE Example Analyzer (ruling: ruling-X)')
        self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)

    def test_advisory_red_without_ruling_is_ready_with_note(self):
        for check, name in [(self.ADVISORY, 'Example Analyzer'), (self.LEGACY_ADVISORY, 'DeepSource: Python')]:
            with self.subTest(name=name):
                rc, lines, err = self.gate([check], threads=[self.page((True, 'User', 'other'))])
                self.assertEqual((rc, lines[-1]), (0, f'READY-WITH-NOTE {name}'), (lines, err))
                self.assertIn(f'NOTE non-required red: {name}', lines)
                self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)

    def test_advisory_red_without_ruling_unresolved_thread_blocks(self):
        rc, lines, err = self.gate([self.ADVISORY], threads=[self.page((False, 'User', 'reviewer'))])
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertIn('NOT-OK advisory checks: unresolved review thread by reviewer', lines)

    def test_no_required_checks_red_blocks(self):
        for ruling in (None, 'ruling-X'):
            with self.subTest(ruling=ruling):
                rc, lines, err = self.gate(ruling=ruling, threads=[self.page()], policy=([], True),
                                           rows=[self.check('suite', 'success'), self.ADVISORY])
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertIn('NOT-OK no required checks configured, red checks block', lines)
        rc, lines, err = self.gate(threads=[self.page()], policy=([], True),
                                   rows=[self.check('suite', 'success'), self.check('CodeQL')])
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertIn('NOT-OK no required checks configured, red checks block', lines)
        self.assertIn('NOT-OK security CodeQL: FAILURE', lines)
        rc, lines, err = self.gate(policy=([], True), rows=[self.check('suite', 'success')])
        self.assertEqual(rc, 0, (lines, err))

    def test_security_red_blocks_without_ruling(self):
        builtin = [dict(self.check(name, 'success'), workflowName=workflow) for workflow, name in [
            ('CodeQL', 'Analyze (javascript-typescript)'), ('CodeQL', 'Analyze (python)'),
            ('Security Checks', 'Bun Dependency Audit'), ('Security Checks', 'Secret Scanning')]]
        rc, lines, err = self.gate([*builtin, self.ADVISORY], threads=[self.page()], repo='EtanHey/golems')
        self.assertEqual((rc, lines[-1]), (0, 'READY-WITH-NOTE Example Analyzer'), (lines, err))
        for name in ['Analyze (python)', 'Bun Dependency Audit', 'Secret Scanning']:
            rows = [dict(row, conclusion='failure') if row['name'] == name else row for row in builtin]
            with self.subTest(name=name):
                rc, lines, err = self.gate([*rows, self.ADVISORY], threads=[self.page()], repo='EtanHey/golems')
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertIn(f'NOT-OK security {name}: FAILURE', lines)
        for check in [self.check('Code Scanning', app={'id': 7}), self.check('Scan', app={'slug': 'snyk'}),
                      self.check('Dependency Review', 'skipped'), self.check('CodeQL', None, status='queued')]:
            with self.subTest(check=check):
                rc, lines, err = self.gate([check, self.ADVISORY], threads=[self.page()])
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertTrue(any(line.startswith(f'NOT-OK security {check["name"]}') for line in lines), lines)

    def test_missing_golems_security_job_blocks_without_ruling(self):
        rows = [dict(self.check(name, 'success'), workflowName=workflow) for workflow, name in [
            ('CodeQL', 'Analyze (javascript-typescript)'), ('CodeQL', 'Analyze (python)'),
            ('Security Checks', 'Bun Dependency Audit')]]
        rc, lines, err = self.gate([*rows, self.ADVISORY], threads=[self.page()], repo='EtanHey/golems')
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertIn('NOT-OK security Secret Scanning: MISSING', lines)

    def test_required_gap_blocks_with_or_without_optional_red(self):
        suite = self.check('suite', 'success', app={'id': 8})
        cases = [('red', None, [self.check('suite', 'failure')]),
                 ('pending', None, [self.check('suite', None, status='in_progress')]),
                 ('missing', None, [self.check('other', 'success')]),
                 ('wrong app', 7, [suite])]
        for label, app, rows in cases:
            for extra in ([], [self.ADVISORY]):
                with self.subTest(label=label, optional_red=bool(extra)):
                    rc, lines, err = self.gate(threads=[self.page()], policy=([('suite', app)], True),
                                               rows=[*rows, *extra])
                    self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                    self.assertTrue(any(line.startswith('NOT-OK suite') for line in lines), lines)

    def test_unreadable_policy_fails_closed(self):
        for extra in ([], [self.ADVISORY]):
            with self.subTest(optional_red=bool(extra)):
                rc, lines, err = self.gate(extra, threads=[self.page()], policy='unreadable')
                self.assertEqual(rc, 2, (lines, err))
                self.assertIn('NOT READY: ruleset unreadable', err)
                self.assertFalse(any(line.startswith(('READY', 'MERGE-READY')) for line in lines), lines)

    def test_optional_red_cannot_hide_a_second_required_source(self):
        # Every source of a required name counts; only its own latest run decides it.
        green = dict(id=5, name='suite', status='completed', conclusion='success', app={'id': 7})
        for label, rows in [
            ('status pending', [green, dict(id=1, context='suite', state='pending')]),
            ('status rerun red', [green, dict(id=1, context='suite', state='success'),
                                  dict(id=2, context='suite', state='failure')]),
            ('other app rerun red', [green, dict(green, id=3, app={'id': 8}),
                                     dict(green, id=4, app={'id': 8}, conclusion='failure')]),
            ('other app rerun queued', [green, dict(green, id=3, app={'id': 8}),
                                        dict(green, id=6, app={'id': 8}, status='queued', conclusion=None)]),
        ]:
            with self.subTest(label=label):
                rc, lines, err = self.gate(threads=[self.page()], rows=[*rows, self.ADVISORY])
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertTrue(any(line.startswith('NOT-OK suite') for line in lines), lines)

    def test_scanner_names_and_apps_block_and_plain_red_gets_note(self):
        cases = [self.check('SAST', app={'slug': 'checkmarx', 'name': 'Checkmarx One'}),
                 dict(self.check('npm audit'), workflowName='ci'),
                 # A plain CI workflow run by GitHub Actions: only the check's own name can give it away.
                 *[dict(self.check(name, app={'slug': 'github-actions', 'name': 'GitHub Actions'}), workflowName='CI')
                   for name in ('OWASP Dependency-Check', 'Dependency-Check', 'Checkov', 'govulncheck', 'tfsec',
                                'gosec', 'KICS', 'Terrascan', 'Brakeman', 'zizmor', 'njsscan', 'Nuclei', 'Prowler',
                                'ClamAV', 'ZAP baseline', 'OpenSSF Scorecard', 'cargo-deny')],
                 *[self.check(f'{word} lane') for word in
                   ('SAST', 'DAST', 'SCA', 'secret', 'secrets', 'vulnerabilities', 'security', 'audit', 'CVE')],
                 *[self.check('lint', app={'slug': vendor}) for vendor in
                   ('sonarcloud', 'semgrep', 'gitguardian', 'osv-scanner', 'bandit', 'socket-security',
                    'aikido', 'veracode', 'trufflehog', 'snyk')]]
        for check in cases:
            with self.subTest(check=check):
                rc, lines, err = self.gate([check], threads=[self.page()])
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertIn(f'NOT-OK security {check["name"]}: FAILURE', lines)
        for result in ('failure', 'cancelled', 'timed_out'):
            with self.subTest(result=result):
                rc, lines, err = self.gate([self.check('docs preview', result)], threads=[self.page()])
                self.assertEqual((rc, lines[-1]), (0, 'READY-WITH-NOTE docs preview'), (lines, err))

    def test_missing_classic_without_advisory(self):
        rc, lines, err = self.gate(classic=dict(contexts=['classic'], checks=[]))
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertIn('NOT-OK classic app=None: MISSING', lines)

    def test_each_policy_must_be_readable(self):
        for classic in ('unreadable', {}, dict(contexts=['']), dict(contexts=[], checks=[dict(context='a', app_id='x')])):
            with self.subTest(classic=classic):
                rc, lines, err = self.gate(classic=classic)
                self.assertEqual(rc, 2, (lines, err))
                self.assertIn('NOT READY: classic branch protection unreadable', err)
                self.assertEqual(self.receipt()['verdict'], 'NOT READY')
        rc, lines, err = self.gate(policy='unreadable', classic='unreadable')
        self.assertEqual(rc, 2, (lines, err))
        self.assertIn('ruleset unreadable', err)
        self.assertIn('classic branch protection unreadable', err)

    def test_classic_app_and_optional_skip(self):
        classic = dict(contexts=[], checks=[dict(context='build', app_id=7)])
        for policy in [([], False), ([('suite', None)], False), ([('suite', None)], True)]:
            for app, state, expected in [(7, 'skipped', 1), (7, 'neutral', 1), (7, None, 1),
                                         (8, 'success', 1), (7, 'success', 0)]:
                with self.subTest(policy=policy, app=app, state=state):
                    rc, lines, err = self.gate([self.check('build', state, app={'id': app}),
                                                self.check('optional', 'skipped')], policy=policy, classic=classic)
                    self.assertEqual(rc, expected, (lines, err))
                    self.assertIn(('NOT-OK' if expected else 'OK') + ' build app=7', '\n'.join(lines))

    def test_classic_protection_requirements_still_block(self):
        policy = ([('suite', None)], True)
        for label, rows in [('red', [self.check('classic', 'failure')]),
                            ('pending', [self.check('classic', None, status='queued')]),
                            ('missing', [])]:
            with self.subTest(label=label):
                rc, lines, err = self.gate([*rows, self.ADVISORY], threads=[self.page()], policy=policy,
                                           classic=dict(contexts=['classic'], checks=[]))
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertTrue(any(line.startswith('NOT-OK classic app=None') for line in lines), lines)
        rc, lines, err = self.gate([self.check('classic', 'success'), self.ADVISORY], threads=[self.page()],
                                   policy=policy, classic=dict(contexts=['classic'], checks=[]))
        self.assertEqual((rc, lines[-1]), (0, 'READY-WITH-NOTE Example Analyzer'), (lines, err))
        rc, lines, err = self.gate([self.ADVISORY], threads=[self.page()], classic='unreadable')
        self.assertEqual(rc, 2, (lines, err))
        self.assertIn('NOT READY: classic branch protection unreadable', err)
        rc, lines, err = self.gate([self.ADVISORY], threads=[self.page()], classic=None)
        self.assertEqual((rc, lines[-1]), (0, 'READY-WITH-NOTE Example Analyzer'), (lines, err))

    def test_advisory_bot_unresolved_thread_on_later_page_blocks(self):
        pages = [self.page(cursor='page-2'), self.page((False, 'Bot', 'example-analyzer'))]
        rc, lines, err = self.gate([self.ADVISORY], 'ruling-X', pages)
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertTrue(any('unresolved' in line and 'example-analyzer' in line for line in lines), lines)

    def test_legacy_advisory_with_no_threads_is_ready_with_note(self):
        rc, lines, err = self.gate([self.LEGACY_ADVISORY], 'ruling-X', [self.page()])
        self.assertEqual(rc, 0, (lines, err))
        self.assertEqual(lines[-1], 'READY-WITH-NOTE DeepSource: Python (ruling: ruling-X)')

    def test_legacy_advisory_with_unresolved_thread_blocks(self):
        for kind, login in [('Bot', 'deepsource-io'), ('User', 'reviewer')]:
            with self.subTest(kind=kind):
                rc, lines, err = self.gate([self.LEGACY_ADVISORY], 'ruling-X', [self.page((False, kind, login))])
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
                self.assertTrue(any('unresolved' in line and login in line for line in lines), lines)

    def test_legacy_secrets_status_is_security(self):
        status = dict(context='DeepSource: Secrets', state='failure', creator=None)
        rc, lines, err = self.gate([status], 'ruling-X', [self.page()])
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), (lines, err))
        self.assertIn('NOT-OK security DeepSource: Secrets: FAILURE', lines)

    def test_advisory_thread_read_failure_cannot_issue_receipt(self):
        rc, lines, err = self.gate([self.ADVISORY], 'ruling-X', [{'errors': [{'message': 'unavailable'}]}])
        self.assertEqual(rc, 2, (lines, err))
        self.assertIn('NOT READY: could not read advisory review threads', err)
        self.assertFalse(any(line.startswith('READY-WITH-NOTE') for line in lines), lines)

    def test_failed_or_pending_security_analyzer_blocks(self):
        for check in [
            self.check('Analyze (python)'),
            self.check('Scan', app={'slug': 'secret-scanning'}),
            self.check('Dependency Review', None, status='queued'),
            self.check('Code Scanning', 'skipped'),
        ]:
            with self.subTest(check=check):
                rc, lines, err = self.gate([check], 'ruling-X')
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), err)
                self.assertTrue(any('security' in line and check['name'] in line for line in lines), lines)

    def test_missing_golems_codeql_job_blocks(self):
        rows = [dict(self.check(name, 'success'), workflowName=workflow) for workflow, name in [
            ('CodeQL', 'Analyze (javascript-typescript)'), ('Security Checks', 'Secret Scanning'),
            ('Security Checks', 'Bun Dependency Audit'),
        ]]
        rows.append(dict(context='Analyze (python)', state='success'))
        rc, lines, err = self.gate(rows, 'ruling-X', repo='EtanHey/golems')
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), err)
        self.assertIn('NOT-OK security Analyze (python): MISSING', lines)

    def test_required_red_and_advisory_pending_still_block(self):
        for rows, required in [
            ([self.ADVISORY], 'failure'),
            ([self.check('Optional check', None, status='queued')], 'success'),
        ]:
            with self.subTest(required=required):
                rc, lines, err = self.gate(rows, 'ruling-X', required=required)
                self.assertEqual((rc, lines[-1]), (1, 'NOT READY'), err)

    def test_all_green_keeps_receipt(self):
        rc, lines, err = self.gate()
        self.assertEqual(rc, 0, (lines, err))
        self.assertEqual(lines[-1],
                         'MERGE-READY (CI and UI gates passed; routed review and authority still required)')

    # ---- the receipt file merge-gate --static reads --------------------------------

    def receipt_file(self, repo='owner/repo'):
        return self.home / '.golems' / 'preflight-receipts' / f'{repo.lower().replace("/", "+")}+1.json'

    def receipt(self, repo='owner/repo'):
        import json
        return json.loads(self.receipt_file(repo).read_text())

    def test_receipt_records_a_green_run(self):
        import stat
        import time
        rc, lines, err = self.gate(repo='Owner/Repo')
        self.assertEqual((rc, err), (0, ''), lines)
        receipt = self.receipt('Owner/Repo')
        self.assertLess(abs(receipt.pop('time') - time.time()), 30)
        self.assertRegex(receipt.pop('run'), r'^[0-9a-f]{32}$')
        self.assertEqual(receipt, dict(repo='owner/repo', pr=1, head='a' * 40, base='master', base_commit=None,
                                       verdict='MERGE-READY', script=os.path.realpath(ROOT / 'scripts/merge-preflight')))
        self.assertEqual(stat.S_IMODE(self.receipt_file().stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.receipt_file().parent.iterdir()),
                         ['owner+repo+1.json', 'owner+repo+1.lock'])  # no temporary file left behind

    def test_receipt_records_ready_with_note(self):
        rc, lines, err = self.gate([self.ADVISORY], 'ruling-X', [self.page()])
        self.assertEqual(rc, 0, (lines, err))
        self.assertEqual(self.receipt()['verdict'], 'READY-WITH-NOTE')

    def test_a_later_red_run_or_error_replaces_the_green(self):
        self.gate()
        self.assertEqual(self.receipt()['verdict'], 'MERGE-READY')
        rc, lines, _ = self.gate(required='failure')
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'))
        self.assertEqual(self.receipt()['verdict'], 'NOT READY')
        self.gate()
        rc, _, err = self.gate([self.ADVISORY], 'ruling-X', [{'errors': [{'message': 'unavailable'}]}])
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.receipt()['verdict'], 'NOT READY')

    def test_a_killed_run_leaves_running_not_green(self):
        self.gate()
        green = self.receipt()

        def killed(*a):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.gate(read_checks=killed)
        self.assertEqual(self.receipt()['verdict'], 'RUNNING')
        self.assertNotEqual(self.receipt()['run'], green['run'])

    def test_an_unwritable_receipt_never_changes_the_verdict(self):
        (self.home / '.golems').mkdir()
        (self.home / '.golems' / 'preflight-receipts').write_text('a file where the folder goes')
        rc, lines, err = self.gate()
        self.assertEqual((rc, lines[-1]), (0, 'MERGE-READY (CI and UI gates passed; routed review and authority '
                                               'still required)'))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn('could not save a receipt', err)
        rc, lines, err = self.gate(required='failure')
        self.assertEqual((rc, lines[-1]), (1, 'NOT READY'))
        self.assertIn('could not save a receipt', err)

    def test_an_old_green_that_cannot_be_replaced_is_said(self):
        self.receipt_file().mkdir(parents=True)  # replace cannot touch it
        rc, lines, err = self.gate()
        self.assertEqual(rc, 0, (lines, err))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn('an older green receipt there, if any, still counts', err)

    def receipts(self):
        """merge-preflight's receipt functions, with HOME pointing at this test's folder."""
        from unittest.mock import patch
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            ns = load_preflight(self)
            path = ns['receipt_path']('owner/repo', 1)
        return ns, path

    def test_an_older_run_never_overwrites_a_newer_one(self):
        from contextlib import redirect_stderr
        from io import StringIO
        ns, path = self.receipts()
        claim, publish = ns['claim_receipt'], ns['publish_receipt']
        for first, second in (('MERGE-READY', 'NOT READY'), ('NOT READY', 'MERGE-READY')):
            with self.subTest(older=first, newer=second):
                self.assertTrue(claim(path, dict(run='a', verdict='RUNNING')))
                self.assertTrue(claim(path, dict(run='b', verdict='RUNNING')))  # b started last: b owns it
                publish(path, 'b', dict(run='b', verdict=second))
                err = StringIO()
                with redirect_stderr(err):
                    publish(path, 'a', dict(run='a', verdict=first))
                self.assertEqual(self.receipt(), dict(run='b', verdict=second))
                self.assertIn(f'a later preflight run for this PR owns {path}, so this run\'s verdict ({first}) '
                              'was not saved there', err.getvalue())
        # b killed after its start: a finishes later and still saves nothing.
        claim(path, dict(run='a', verdict='RUNNING'))
        claim(path, dict(run='b', verdict='RUNNING'))
        with redirect_stderr(StringIO()):
            publish(path, 'a', dict(run='a', verdict='MERGE-READY'))
        self.assertEqual(self.receipt(), dict(run='b', verdict='RUNNING'))

    def test_a_failed_publish_is_said_and_never_raises(self):
        from contextlib import redirect_stderr
        from io import StringIO
        ns, path = self.receipts()
        ns['claim_receipt'](path, dict(run='a', verdict='RUNNING'))
        path.parent.chmod(0o500)  # the folder can no longer take the new file
        self.addCleanup(path.parent.chmod, 0o700)
        err = StringIO()
        with redirect_stderr(err):
            ns['publish_receipt'](path, 'a', dict(run='a', verdict='MERGE-READY'))
        self.assertIn('could not save the receipt', err.getvalue())
        self.assertIn('it still says RUNNING', err.getvalue())
        self.assertEqual(self.receipt()['verdict'], 'RUNNING')

    def test_publishing_waits_for_the_receipt_lock(self):
        import fcntl
        import threading
        ns, path = self.receipts()
        ns['claim_receipt'](path, dict(run='a', verdict='RUNNING'))
        lock = os.open(path.with_name('owner+repo+1.lock'), os.O_WRONLY)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)  # another run is between its read and its replace
        worker = threading.Thread(target=ns['publish_receipt'], args=(path, 'a', dict(run='a', verdict='MERGE-READY')))
        worker.start()
        worker.join(0.5)
        self.assertTrue(worker.is_alive())
        self.assertEqual(self.receipt()['verdict'], 'RUNNING')
        fcntl.flock(lock, fcntl.LOCK_UN)
        worker.join(10)
        self.assertEqual(self.receipt()['verdict'], 'MERGE-READY')


class AdminReceiptTests(unittest.TestCase):
    def test_admin_marker_requires_success_and_behind(self):
        import itertools
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        preflight = load_preflight(self)['preflight']
        watch = preflight.__globals__['watch']
        head = 'a' * 40
        for state in ['BEHIND', 'BLOCKED', 'CLEAN', 'UNKNOWN']:
            for conclusion in ['SUCCESS', 'SKIPPED']:
                pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False,
                          mergeStateStatus=state)
                rows = [dict(id=1, name='suite', status='COMPLETED', conclusion=conclusion)]
                output = StringIO()
                fake, _ = bypass_watch(watch, itertools.repeat(pr))
                with self.subTest(state=state, conclusion=conclusion), patch.dict(watch, {**fake,
                        'read_required_policy': lambda *a: ([('suite', None)], True),
                        'read_checks': lambda *a: rows}), redirect_stdout(output):
                    rc = preflight('owner/repo', 1, head)
                self.assertEqual(rc, 0 if conclusion == 'SUCCESS' else 1)
                eligible = conclusion == 'SUCCESS' and state == 'BEHIND'
                self.assertEqual('ADMIN-ELIGIBLE: BEHIND only' in output.getvalue(), eligible)
                self.assertEqual('admin not allowed' in output.getvalue(), not eligible)

    def test_legacy_status_casing_is_consistent(self):
        for state in ['success', 'SUCCESS']:
            check = dict(id=1, context='suite', state=state)
            self.assertTrue(WATCH['check_success'](check))
            self.assertEqual(WATCH['checks_verdict'](dict(
                statusCheckRollup=[check], requiredChecks=[('suite', None)])), 'green')


STRICT_RULES = [dict(type='required_status_checks', ruleset_id=7, parameters=dict(
    required_status_checks=[dict(context='suite')], strict_required_status_checks_policy=True))]
UNPROTECTED = dict(required_status_checks=None)
# The caller can bypass ruleset 7 (the repo admin reading it with their own gh login).
BYPASS = dict(id=7, bypass_actors=[dict(actor_id=5, actor_type='RepositoryRole', bypass_mode='always')],
              current_user_can_bypass='always')
NO_BYPASS = dict(id=7, bypass_actors=[], current_user_can_bypass='never')


def bypass_watch(watch, pr_reads, ruleset=BYPASS, rules=STRICT_RULES, protection=UNPROTECTED):
    """Fake gh for preflight: PR reads in order, then the base branch's rules, classic protection, ruleset."""
    reads, seen = iter(pr_reads), []

    def answer(value):
        if value == 'error':
            raise watch['GhProcessError']('gh exited unsuccessfully')
        return value

    def gh_json(argv, *a, **kw):
        if argv[0] == 'api' and argv[1].endswith('/protection'):
            return answer(protection)
        if argv[0] == 'api' and '/rulesets/' in argv[1]:
            seen.append(argv[1])
            return answer(ruleset(argv[1]) if callable(ruleset) else ruleset)
        return next(reads)

    def api_list(endpoint, *a):
        return answer(rules) if '/rules/branches/' in endpoint else []
    return {'gh_json': gh_json, 'api_list': api_list}, seen


class AdminBypassTests(unittest.TestCase):
    """ADMIN-ELIGIBLE needs a strict ruleset the caller can bypass; anything unread fails closed."""
    def gate(self, strict=True, conclusion='success', state='BEHIND', **fixture):
        import itertools
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        preflight = load_preflight(self)['preflight']
        watch = preflight.__globals__['watch']
        pr = dict(headRefOid='a' * 40, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus=state)
        fake, seen = bypass_watch(watch, itertools.repeat(pr), **fixture)
        out = StringIO()
        with patch.dict(watch, {**fake, 'read_required_policy': lambda *a: ([('suite', None)], strict),
                'read_checks': lambda *a: [dict(id=1, name='suite', status='completed', conclusion=conclusion)]}), \
                redirect_stdout(out):
            rc = preflight('owner/repo', 1, 'a' * 40)
        return rc, out.getvalue().splitlines(), seen

    def test_strict_behind_green_without_bypass_actor_is_not_eligible(self):
        rc, lines, seen = self.gate(ruleset=NO_BYPASS)
        self.assertEqual(rc, 0)
        self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)
        self.assertIn('admin not allowed: ruleset 7 has no bypass actor; update the branch', lines)
        self.assertEqual(seen, ['repos/owner/repo/rulesets/7'])
        self.assertEqual(lines[-1], 'MERGE-READY (CI and UI gates passed; routed review and authority still required)')

    def test_strict_behind_green_with_caller_bypass_is_eligible(self):
        for mode in ['always', 'pull_requests_only', 'exempt']:
            with self.subTest(mode=mode):
                rc, lines, _ = self.gate(ruleset=dict(BYPASS, current_user_can_bypass=mode))
                self.assertEqual(rc, 0)
                self.assertIn('ADMIN-ELIGIBLE: BEHIND only', lines)

    def test_bypass_actor_the_caller_cannot_use_is_not_eligible(self):
        rc, lines, _ = self.gate(ruleset=dict(BYPASS, current_user_can_bypass='never'))
        self.assertEqual(rc, 0)
        self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)
        self.assertIn('admin not allowed: ruleset 7 grants the caller no bypass; update the branch', lines)

    def test_unreadable_bypass_is_not_eligible(self):
        hidden = {key: value for key, value in BYPASS.items() if key != 'bypass_actors'}
        unknown = 'admin not allowed: ruleset bypass unknown; update the branch'
        for name, fixture in [
                ('hidden_actors', dict(ruleset=hidden)),
                ('missing_mode', dict(ruleset={k: v for k, v in BYPASS.items() if k != 'current_user_can_bypass'})),
                ('ruleset_403', dict(ruleset='error')),
                ('rules_error', dict(rules='error')),
                ('strict_not_from_a_ruleset', dict(rules=[])),
                ('ruleset_id_missing', dict(rules=[dict(STRICT_RULES[0], ruleset_id=None)])),
                # A second strict ruleset whose flag reads back unset must not be skipped while ruleset 7 grants bypass.
                *[(f'second_rule_{name}', dict(rules=STRICT_RULES + [dict(STRICT_RULES[0], ruleset_id=8, parameters=params)]))
                  for name, params in [('flag_missing', dict(required_status_checks=[dict(context='suite')])),
                                       ('flag_null', dict(strict_required_status_checks_policy=None)),
                                       ('flag_string', dict(strict_required_status_checks_policy='true')),
                                       ('parameters_missing', None)]]]:
            with self.subTest(case=name):
                rc, lines, _ = self.gate(**fixture)
                self.assertEqual(rc, 0)
                self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)
                self.assertIn(unknown, lines)

    def test_every_strict_ruleset_must_grant_bypass(self):
        rules = STRICT_RULES + [dict(STRICT_RULES[0], ruleset_id=8)]
        rc, lines, seen = self.gate(rules=rules, ruleset=lambda path: BYPASS if path.endswith('/7') else NO_BYPASS)
        self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)
        self.assertIn('admin not allowed: ruleset 8 has no bypass actor; update the branch', lines)
        self.assertEqual(seen, ['repos/owner/repo/rulesets/7', 'repos/owner/repo/rulesets/8'])

    def test_classic_strict_protection_is_not_eligible(self):
        for protection, line in [
                (dict(required_status_checks=dict(strict=True, contexts=[])),
                 'admin not allowed: classic protection bypass unknown; update the branch'),
                ('error', 'admin not allowed: ruleset bypass unknown; update the branch'),
                # Unread: only the unprotected-404 path's explicit None means no classic protection.
                ({}, 'admin not allowed: classic protection bypass unknown; update the branch'),
                # A real protection object with no required checks omits the key; kept fail-closed.
                (dict(url='https://api.github.com/repos/owner/repo/branches/master/protection',
                      enforce_admins=dict(enabled=False)),
                 'admin not allowed: classic protection bypass unknown; update the branch')]:
            with self.subTest(protection=protection):
                rc, lines, _ = self.gate(protection=protection)
                self.assertNotIn('ADMIN-ELIGIBLE: BEHIND only', lines)
                self.assertIn(line, lines)

    def test_non_strict_and_not_behind_unchanged_and_skip_bypass_read(self):
        for kwargs, line, rc in [(dict(strict=False), 'admin not allowed: up-to-date not required', 0),
                                 (dict(state='CLEAN'), 'admin not allowed', 0),
                                 (dict(conclusion='skipped'), 'admin not allowed', 1)]:
            with self.subTest(**kwargs):
                code, lines, seen = self.gate(**kwargs)
                self.assertEqual(code, rc)
                self.assertIn(line, lines)
                self.assertEqual(seen, [])


class PolicyAndWorkflowTests(unittest.TestCase):
    def gate(self, rows, before, after, strict):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        preflight = load_preflight(self)['preflight']
        fake, _ = bypass_watch(preflight.__globals__['watch'], [before, after])
        out = StringIO()
        with patch.dict(preflight.__globals__['watch'], {**fake,
                'read_required_policy': lambda *a: ([('suite', None)], strict),
                'read_checks': lambda *a: rows}), redirect_stdout(out):
            rc = preflight('owner/repo', 1, 'a' * 40)
        return rc, out.getvalue()

    def test_lazy_merge_state_change_does_not_change_pr_identity(self):
        pr = dict(headRefOid='a' * 40, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus='UNKNOWN')
        rows = [dict(id=1, name='suite', status='completed', conclusion='success')]
        for state in ['BEHIND', 'CLEAN']:
            rc, out = self.gate(rows, pr, dict(pr, mergeStateStatus=state), True)
            self.assertEqual(rc, 0)
            self.assertNotIn('head/base/state/draft changed', out)
            self.assertEqual('ADMIN-ELIGIBLE' in out, state == 'BEHIND')
        rc, out = self.gate(rows, pr, dict(pr, mergeStateStatus='BEHIND'), False)
        self.assertEqual(rc, 0)
        self.assertIn('admin not allowed: up-to-date not required', out)
        self.assertNotIn('ADMIN-ELIGIBLE', out)
        for field, value in [('headRefOid', 'b' * 40), ('baseRefName', 'other'),
                             ('state', 'CLOSED'), ('isDraft', True)]:
            rc, out = self.gate(rows, pr, dict(pr, **{field: value}), True)
            self.assertEqual(rc, 1, field)
            self.assertNotIn('ADMIN-ELIGIBLE', out)

    def test_protection_without_classic_checks(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        read = WATCH['read_required_policy']
        args = SimpleNamespace(repo='owner/repo')
        url = 'https://api.github.com/repos/owner/repo/branches/master/protection'
        protection = dict(url=url, enforce_admins=dict(enabled=False), allow_deletions=dict(enabled=False),
                          allow_force_pushes=dict(enabled=False), required_linear_history=dict(enabled=True))
        rules = [dict(type='required_status_checks', parameters=dict(
            required_status_checks=[dict(context='suite')], strict_required_status_checks_policy=False))]
        with patch.dict(read.__globals__, {'api_list': lambda *a: rules, 'gh_json': lambda *a, **kw: protection}):
            self.assertEqual(read(args, 'master', 100), ([('suite', None)], False))
            rules.clear()
            self.assertEqual(read(args, 'master', 100), ([], False))
            required = WATCH['read_required_checks'](args, 'master', 100)
            self.assertEqual(required, [])
            for conclusion, expected in [(None, 'pending'), ('success', 'green'), ('failure', 'failed')]:
                rows = [] if not conclusion else [dict(id=1, name='suite', status='completed', conclusion=conclusion)]
                self.assertEqual(WATCH['checks_verdict'](dict(requiredChecks=required, statusCheckRollup=rows)), expected)

    def test_incomplete_protection_stays_unreadable(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        read = WATCH['read_required_policy']
        url = 'https://api.github.com/repos/owner/repo/branches/master/protection'
        for answer in [{}, [], 'error', dict(message='error'), dict(url=url), dict(enforce_admins={}),
                       dict(url=42, enforce_admins={}), dict(url=url.replace('master', 'next'), enforce_admins={}),
                       dict(url=url.replace('owner', 'other'), enforce_admins={})]:
            with self.subTest(answer=answer), patch.dict(read.__globals__, {
                    'api_list': lambda *a: [], 'gh_json': lambda *a, **kw: answer}):
                with self.assertRaisesRegex(WATCH['GhCommandError'], 'missing or invalid branch protection from gh'):
                    read(SimpleNamespace(repo='owner/repo'), 'master', 100)

    def test_ruleset_and_classic_strict_policy(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        read = WATCH['read_required_policy']
        args = SimpleNamespace(repo='owner/repo')
        for ruleset_strict, classic_strict, ruleset_contexts, expected in [
                (True, False, True, True), (False, True, True, True),
                (False, False, True, False), (False, True, False, True),
                (False, False, False, False)]:
            rules = [dict(type='required_status_checks', parameters=dict(
                required_status_checks=[dict(context='suite')] if ruleset_contexts else [],
                strict_required_status_checks_policy=ruleset_strict))]
            protection = dict(required_status_checks=dict(contexts=['classic'], checks=[], strict=classic_strict))
            with self.subTest(ruleset=ruleset_strict, classic=classic_strict, contexts=ruleset_contexts), patch.dict(read.__globals__, {
                    'api_list': lambda *a: rules, 'gh_json': lambda *a, **kw: protection}):
                contexts, strict = read(args, 'master', 100)
                watched = WATCH['read_required_checks'](args, 'master', 100)
            self.assertEqual(strict, expected)
            self.assertEqual(contexts, [('classic', None)] + ([('suite', None)] if ruleset_contexts else []))
            self.assertEqual(watched, [('suite' if ruleset_contexts else 'classic', None)])

    def test_same_display_name_workflow_files_remain_distinct(self):
        import copy
        from types import SimpleNamespace
        from unittest.mock import patch
        head = 'a' * 40
        reader = WATCH['read_checks']
        checks, runs, fixtures = [], [], {}
        base = 'repos/owner/repo'
        for job_id, run_id, suite_id, workflow_id, conclusion in [
                (1, 101, 201, 501, 'skipped'), (2, 102, 202, 502, 'success')]:
            job = dict(id=job_id, name='suite', status='completed', conclusion=conclusion)
            checks.append(dict(job, app={'id': 7}, check_suite={'id': suite_id}))
            runs.append(dict(id=run_id, head_sha=head, check_suite_id=suite_id,
                             workflow_id=workflow_id, name='CI', status='completed', conclusion='success'))
            fixtures[f'{base}/actions/runs/{run_id}/jobs?filter=all'] = [job]
        fixtures[f'{base}/commits/{head}/check-runs?filter=all'] = checks
        fixtures[f'{base}/actions/runs?head_sha={head}'] = runs
        fixtures[f'{base}/commits/{head}/statuses'] = []
        with patch.dict(reader.__globals__, {'api_list': lambda endpoint, *a: copy.deepcopy(fixtures[endpoint])}):
            rows = reader(SimpleNamespace(repo='owner/repo', head=head), 100)
        data = dict(requiredChecks=[('suite', None)], statusCheckRollup=rows)
        self.assertNotEqual(WATCH['checks_verdict'](data), 'green')
        pr = dict(headRefOid=head, changedFiles=0, baseRefName='master', state='OPEN', isDraft=False, mergeStateStatus='BEHIND')
        rc, out = self.gate(rows, pr, pr, True)
        self.assertEqual(rc, 1)
        self.assertNotIn('ADMIN-ELIGIBLE', out)


class UiSkillsGateTests(unittest.TestCase):
    """A UI PR is NOT MERGE-READY unless its body names both design skills (pr-loop § Design skills)."""
    BOTH = ('## Design skills\n'
            '- `frontend-design:frontend-design`: set the Panel.tsx type scale to 14/20 px and the desktop layout.\n'
            '- `emil-design-eng`: shaped the copy button press state with a 150ms ease-out exit.\n')
    PANEL = 'site/components/Panel.tsx'
    PICTURE = 'https://github.com/owner/repo/blob/' + 'a' * 40 + '/artifacts/'
    VIDEO = 'https://github.com/user-attachments/assets/12345678-1234-1234-1234-123456789abc'
    MACROSCOPE_START = "<!-- Macroscope's pull request summary starts here -->"
    MACROSCOPE_END = "<!-- Macroscope's pull request summary ends here -->"
    # Bot markup from EtanHey/brainlayer#1935, with the generated prose omitted.
    MACROSCOPE_BLOCK = '\n'.join((
        MACROSCOPE_START,
        '> [!NOTE]',
        "> <!-- Macroscope's review summary starts here -->",
        '>',
        '> <sup><a href="https://app.macroscope.com">Macroscope</a> summarized acea00e.</sup>',
        "> <!-- Macroscope's review summary ends here -->",
        MACROSCOPE_END,
    ))

    def table(self, title, slug, diff=None):
        cells = [f'![{name}]({self.PICTURE}{slug}-{name}.png)'
                 for name in ('before', 'after', 'diff0', 'diff2')]
        if diff is not None:
            cells[2] = diff
        return (f'\n**{title} light: panel layout**\n\n'
                '| Before | After | Diff 0% | Diff tolerance (2%) |\n'
                '|---|---|---|---|\n'
                f'| {" | ".join(cells)} |\n')

    def proof(self, mobile_diff=None):
        return ('\n## Visual proof\n' + self.table('Desktop 1440×900', 'desktop')
                + self.table('390 px', 'mobile', mobile_diff))
    # The real BrainBar file from review r1 P1: a SwiftUI view whose name does not say "View".
    RETENTION = 'brain-bar/Sources/BrainBar/BrainBarDriveRetention.swift'
    SWIFTUI = 'import SwiftUI\n\nstruct BrainBarDriveRetentionLink: View {\n    var body: some View { Text("x") }\n}\n'

    def gate(self, body, files, changed=None, sources=None, after_body=None, rows=None, comments=None):
        import base64
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        preflight = load_preflight(self)['preflight']
        head = 'a' * 40
        pr = dict(headRefOid=head, baseRefOid='b' * 40, changedFiles=len(files) if changed is None else changed,
                  baseRefName='master', state='OPEN', isDraft=False, mergeStateStatus='CLEAN', body=body)
        reads = iter([pr, pr if after_body is None else dict(pr, body=after_body)])
        fetched = []

        def gh_json(argv, *a, **kw):
            if argv[0] == 'api':  # contents API for Swift or JSON
                fetched.append(argv[1])
                path, ref = argv[1].split('/contents/')[1].split('?ref=')
                source = (sources or {}).get(path)
                if isinstance(source, dict):  # {ref: text}: a different source on each side
                    source = source.get(ref)
                if isinstance(source, Exception):
                    raise source
                if isinstance(source, dict):
                    return source
                if source is None:
                    return dict(message='Not Found')
                return dict(encoding='base64', content=base64.b64encode(source.encode()).decode())
            return next(reads)
        def api_list(endpoint, _, deadline):
            if endpoint.endswith('/comments'):
                self.assertEqual(endpoint, 'repos/owner/repo/issues/1/comments')
                self.assertEqual(deadline, self.files_deadline)
                self.assertIsNotNone(comments, 'unexpected comment fetch')
                self.comment_reads += 1
                if isinstance(comments, Exception):
                    raise comments
                return comments
            self.files_deadline = deadline
            return rows if rows is not None else [dict(filename=name, additions=0, deletions=0) for name in files]

        self.comment_reads = 0
        out = StringIO()
        with patch.dict(preflight.__globals__['watch'], {
                'gh_json': gh_json,
                'api_list': api_list,
                'read_required_policy': lambda *a: ([('suite', None)], True),
                'read_checks': lambda *a: [dict(id=1, name='suite', status='completed', conclusion='success')]}), \
                redirect_stdout(out):
            rc = preflight('owner/repo', 1, head)
        self.fetched = fetched
        return rc, out.getvalue()

    def test_unreadable_json_keeps_full_design_proof_available(self):
        body = self.BOTH + self.proof()
        for path in ['site/data/catalog.json', 'site/package.json']:
            for response in [dict(encoding='none', content=''), dict(type='symlink'), OSError('read failed')]:
                with self.subTest(path=path, response=response):
                    sources = {path: {'a' * 40: '[]', 'b' * 40: response}}
                    rc, out = self.gate(body, [path], sources=sources)
                    self.assertEqual(rc, 0, out)
                    self.assertEqual(len(self.fetched), 2)
                    self.assertIn('OK UI visual proof', out)

    def test_panel_skips_json_fetches_but_still_requires_swift(self):
        body = self.BOTH + self.proof()
        files = ['site/data/catalog.json', 'site/package.json', self.PANEL]
        rc, out = self.gate(body, files)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.fetched, [])
        rc, out = self.gate(body, files + [self.RETENTION], sources={self.RETENTION: {'a' * 40: self.SWIFTUI}})
        self.assertEqual(rc, 1, out)
        self.assertIn('could not read the base source of', out)
        self.assertEqual(self.fetched, [f'repos/owner/repo/contents/{self.RETENTION}?ref={ref * 40}' for ref in 'ab'])

    def test_data_change_requires_two_readable_json_sides(self):
        path = 'site/data/catalog.json'
        body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                '## Data change only\nThe generated list in site/data/catalog.json changes its labels today.' + self.proof())
        comment = dict(body='Data-change-only: confirmed head=' + 'a' * 40 + ' reviewer=claude/check',
                       author_association='COLLABORATOR', created_at='2026-01-01T00:00:00Z')
        for status, base in [('modified', '[]'), ('modified', None), ('modified', 'invalid'), ('added', None), ('removed', '[]')]:
            with self.subTest(status=status, base=base):
                rows = [dict(filename=path, status=status, additions=0, deletions=0)]
                sources = {path: {'a' * 40: '[1]', 'b' * 40: base}}
                rc, out = self.gate(body, [path], sources=sources, rows=rows, comments=[comment])
                if status == 'modified' and base == '[]':
                    self.assertEqual(rc, 0, out)
                    self.assertIn('OK Data change only', out)
                    continue
                self.assertEqual(rc, 1, out)
                self.assertIn('UI skills missing', out)
                self.assertNotIn('Data-change-only: confirmed', out)
                self.assertEqual(self.comment_reads, 0)

    def test_design_and_layout_require_design_notes(self):
        for path in ('site/layout.json', 'site/design.json'):
            with self.subTest(path=path):
                body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                        f'## Data change only\nThe generated list in {path} changes its labels today.' + self.proof())
                comment = dict(body='Data-change-only: confirmed head=' + 'a' * 40 + ' reviewer=claude/check',
                               author_association='COLLABORATOR', created_at='2026-01-01T00:00:00Z')
                rows = [dict(filename=path, status='modified', additions=0, deletions=0)]
                sources = {path: {'a' * 40: '[1]', 'b' * 40: '[]'}}
                rc, out = self.gate(body, [path], sources=sources, rows=rows, comments=[comment])
                self.assertEqual(rc, 1, out)
                self.assertIn('UI skills missing', out)
                self.assertEqual(self.comment_reads, 0)

    def test_data_change_keeps_pictures_and_confirmation(self):
        path, pkg = 'app/lib/catalog.json', 'site/package.json'
        body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                '## Data change only\nThe generated list in app/lib/catalog.json changes its labels alongside site/package.json.')
        comment = dict(body='Data-change-only: confirmed head=' + 'a' * 40 + ' reviewer=claude/check',
                       author_association='COLLABORATOR', created_at='2026-01-01T00:00:00Z')
        sources = {path: {'a' * 40: '["after"]', 'b' * 40: '["before"]'},
                   pkg: {'a' * 40: '{"dependencies":{"tool":"2"}}', 'b' * 40: '{"dependencies":{"tool":"1"}}'}}
        for files in [[path], [path, pkg]]:
            rc, out = self.gate(body + self.proof(), files, sources=sources, comments=[comment])
            self.assertEqual(rc, 0, out)
            self.assertIn('OK Data change only', out)
        rc, out = self.gate(body, [path], sources=sources, comments=[comment])
        self.assertEqual(rc, 1, out)
        self.assertIn('UI visual proof', out)
        for comments in ([], [dict(comment, body=comment['body'].replace('Data-change-only', 'No-visible-change'))],
                         [dict(comment, body=comment['body'].replace('a' * 40, 'b' * 40))],
                         [dict(comment, body=comment['body'].replace('claude/', 'codex/'))],
                         [comment, dict(comment, body='Data-change-only: withdrawn', created_at='2026-01-02T00:00:00Z')]):
            rc, out = self.gate(body + self.proof(), [path], sources=sources, comments=comments)
            self.assertEqual(rc, 1, out)
            self.assertIn('Data-change-only: confirmed', out)

    def test_data_change_excludes_new_deleted_invalid_and_design_files(self):
        for path, status, extra in [('site/data.json', 'added', []), ('site/data.json', 'removed', []),
                                    ('site/bad.json', 'modified', []), ('site/data.json', 'modified', [self.PANEL]),
                                    ('site/theme.json', 'modified', []), ('site/Tokens/values.json', 'modified', []),
                                    ('site/tailwind.config.json', 'modified', [])]:
            files = [path, *extra]
            body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                    '## Data change only\nThe generated list changes its labels in ' + ' and '.join(files) + '.')
            sources = {path: {'a' * 40: '[]', 'b' * 40: 'bad' if 'bad' in path else '[1]'}}
            rows = [dict(filename=name, status=status, additions=1, deletions=1) for name in files]
            rc, out = self.gate(body + self.proof(), files, sources=sources, rows=rows)
            self.assertEqual(rc, 1, out)
            self.assertEqual(self.comment_reads, 0)

    def test_dependency_confirmation_at_merge(self):
        path = 'site/package.json'
        body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                '## No visible change\nOnly dependency versions change in site/package.json for the nightly build.')
        comment = dict(body='No-visible-change: confirmed head=' + 'a' * 40 + ' reviewer=claude/check',
                       author_association='COLLABORATOR', created_at='2026-01-01T00:00:00Z')
        base = '{"dependencies":{"tool":"1.0.0"},"scripts":{"check":"tool"}}'
        head = '{"scripts":{"check":"tool"}, "dependencies":{"tool":"1.0.1"}}'
        sources = {path: {'a' * 40: head, 'b' * 40: base}}
        rc, out = self.gate(body, [path], sources=sources, comments=[comment])
        self.assertEqual(rc, 0, out)
        self.assertIn('MERGE-READY', out)
        self.assertEqual(self.fetched, [f'repos/owner/repo/contents/{path}?ref={ref * 40}' for ref in 'ab'])
        for comments in ([], [dict(comment, body=comment['body'].replace('a' * 40, 'b' * 40))],
                         [dict(comment, body=comment['body'].replace('claude/', 'codex/'))],
                         [comment, dict(comment, body='No-visible-change: withdrawn', created_at='2026-01-02T00:00:00Z')]):
            rc, out = self.gate(body, [path], sources=sources, comments=comments)
            self.assertEqual(rc, 1, out)
            self.assertIn('UI visual proof', out)
            self.assertIn('No-visible-change: confirmed head=', out)
        rc, out = self.gate('', [path], sources=sources)
        self.assertEqual(rc, 1, out)
        self.assertIn('## No visible change', out)

    def test_other_manifest_changes_need_design_proof(self):
        path = 'site/package.json'
        body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                '## No visible change\nOnly dependency versions change in site/package.json and site/Panel.tsx today.')
        base = '{"dependencies":{"tool":"1"},"scripts":{"test":"check"}}'
        head = base.replace('"1"', '"2"')
        for text, extra, status in [(head.replace('"2"', '"2","added":"1"'), [], 'modified'),
                                    (head.replace('check', 'other'), [], 'modified'), ('bad json', [], 'modified'),
                                    (head, ['site/Panel.tsx'], 'modified'), (head, [], 'added'), (head, [], 'removed'),
                                    (None, [], 'modified')]:
            files = [path, *extra]
            rows = [dict(filename=name, status=status, additions=1, deletions=1) for name in files]
            rc, out = self.gate(body, files, sources={path: {'a' * 40: text, 'b' * 40: base}}, rows=rows)
            self.assertEqual(rc, 1, out)
            self.assertEqual(self.comment_reads, 0)
            self.assertNotIn('No-visible-change: confirmed', out)

    def test_background_check_fetches_confirmation_only_when_eligible(self):
        path = 'Sources/BrainBarApp.swift'
        sources = {path: 'let window: NSWindow?'}
        body = ('Loop-record: implementer=codex/build/medium reviewer=claude/check rounds=1/0 defects=0 role=worker\n'
                '## No visible change\nOnly the clock for background checks changes in BrainBarApp.swift.')
        comment = dict(body='No-visible-change: confirmed head=' + 'a' * 40 + ' reviewer=claude/check',
                       author_association='COLLABORATOR', created_at='2026-01-01T00:00:00Z')
        rc, out = self.gate(body, [path], sources=sources, comments=[comment])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.comment_reads, 1)
        self.assertIn('MERGE-READY', out)
        appended = body + '\n' + self.MACROSCOPE_BLOCK
        rc, out = self.gate(appended, [path], sources=sources, comments=[comment])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.comment_reads, 1)
        self.assertIn('MERGE-READY', out)
        for invalid in (appended.replace(self.MACROSCOPE_END, ''), appended.replace('Only', 'TODO Only'),
                        appended + '\nTODO.'):
            rc, out = self.gate(invalid, [path], sources=sources, comments=[comment])
            self.assertEqual(rc, 1, out)
            self.assertEqual(self.comment_reads, 0)
        stale = dict(comment, body=comment['body'].replace('a' * 40, 'b' * 40))
        rc, out = self.gate(appended, [path], sources=sources, comments=[stale])
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.comment_reads, 1)
        for comments in ([], ValueError('unavailable'), [dict(body='unreadable')]):
            rc, out = self.gate(body, [path], sources=sources, comments=comments)
            self.assertEqual(rc, 1, out)
            self.assertIn('NOT READY', out)
        rc, out = self.gate(body, [path, 'SettingsView.swift'], sources=sources)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.comment_reads, 0)

    def test_real_swiftui_file_without_section_is_not_merge_ready(self):
        """Review r1 P1: fails on 185f47ec, where the name-only rule returned MERGE-READY."""
        rc, out = self.gate('', [self.RETENTION], sources={self.RETENTION: self.SWIFTUI})
        self.assertEqual(rc, 1, out)
        self.assertIn('UI skills missing: missing a "## Design skills" section', out)
        # No status on the row: both sides are read, never fewer.
        self.assertEqual(self.fetched, [f'repos/owner/repo/contents/{self.RETENTION}?ref={"a" * 40}',
                                        f'repos/owner/repo/contents/{self.RETENTION}?ref={"b" * 40}'])
        rc, out = self.gate('', [self.RETENTION], sources={self.RETENTION: 'import Foundation\nstruct Policy {}\n'})
        self.assertEqual(rc, 0, out)
        rc, out = self.gate('', [self.RETENTION], sources={})
        self.assertEqual(rc, 1)
        self.assertIn('NOT-OK ui-skills: could not read the head source of', out)

    def test_deleted_swift_file_is_read_at_base(self):
        rows = [dict(filename=self.RETENTION, status='removed')]
        rc, out = self.gate('', [self.RETENTION], sources={self.RETENTION: self.SWIFTUI}, rows=rows)
        self.assertEqual(rc, 1, out)
        self.assertTrue(self.fetched[0].endswith(f'?ref={"b" * 40}'), self.fetched)

    def test_modified_swift_that_loses_its_last_view_is_not_merge_ready(self):
        """Review r2 P2: fails on d38a3e73, which read only the head side and printed MERGE-READY."""
        model = 'import Foundation\nstruct RetentionPolicy { var days: Int }\n'
        rows = [dict(filename=self.RETENTION, status='modified')]
        rc, out = self.gate('', [self.RETENTION], rows=rows,
                            sources={self.RETENTION: {'a' * 40: model, 'b' * 40: self.SWIFTUI}})
        self.assertEqual(rc, 1, out)
        self.assertIn('UI skills missing: missing a "## Design skills" section', out)
        self.assertEqual(len(self.fetched), 2, self.fetched)
        # Controls: a model on both sides stays non-UI; an added model reads head only.
        rc, out = self.gate('', [self.RETENTION], rows=rows, sources={self.RETENTION: model})
        self.assertEqual(rc, 0, out)
        rc, out = self.gate('', [self.RETENTION], rows=[dict(filename=self.RETENTION, status='added')],
                            sources={self.RETENTION: {'a' * 40: model}})
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.fetched, [f'repos/owner/repo/contents/{self.RETENTION}?ref={"a" * 40}'])
        # A modified file whose base side cannot be read fails closed.
        rc, out = self.gate('', [self.RETENTION], rows=rows, sources={self.RETENTION: {'a' * 40: model}})
        self.assertEqual(rc, 1, out)
        self.assertIn('could not read the base source of', out)

    def test_renamed_swift_reads_new_name_at_head_and_old_name_at_base(self):
        old = 'brain-bar/Sources/BrainBar/OldRetention.swift'
        model = 'import Foundation\nstruct RetentionPolicy { var days: Int }\n'
        rows = [dict(filename=self.RETENTION, previous_filename=old, status='renamed')]
        rc, out = self.gate('', [self.RETENTION], rows=rows,
                            sources={self.RETENTION: {'a' * 40: model}, old: {'b' * 40: self.SWIFTUI}})
        self.assertEqual(rc, 1, out)
        self.assertEqual(sorted(self.fetched), sorted([f'repos/owner/repo/contents/{self.RETENTION}?ref={"a" * 40}',
                                                       f'repos/owner/repo/contents/{old}?ref={"b" * 40}']))

    def test_body_emptied_between_reads_is_not_merge_ready(self):
        """Review r1 P2-5: the first read's body passes the gate, the final read's body is empty."""
        rc, out = self.gate(self.BOTH + self.proof(), [self.PANEL], after_body='')
        self.assertEqual(rc, 1, out)
        self.assertIn('OK UI visual proof:', out)
        self.assertIn('NOT READY: PR body changed during reads', out)

    def test_boilerplate_body_is_not_merge_ready(self):
        """Review r1 P2-3 through the real gate."""
        body = ('## Design skills\n- frontend-design: Used this skill to shape a choice.\n'
                '- emil-design-eng: Used this skill to shape a choice.\n')
        rc, out = self.gate(body, ['src/App.tsx'])
        self.assertEqual(rc, 1, out)
        self.assertIn('names nothing reviewable', out)

    def test_count_ignores_previous_names(self):
        rows = [dict(filename='scripts/a.py', previous_filename='scripts/old.py', status='renamed')]
        rc, out = self.gate(self.BOTH, ['scripts/a.py'], changed=2, rows=rows)
        self.assertEqual(rc, 1)
        self.assertIn('changed-file list incomplete (1 of 2)', out)

    def test_ui_pr_without_section_is_not_merge_ready(self):
        rc, out = self.gate('Fixes the panel.', ['site/components/Panel.tsx'])
        self.assertEqual(rc, 1)
        self.assertIn('UI skills missing: missing a "## Design skills" section', out)
        self.assertTrue(out.rstrip().endswith('NOT READY'), out)

    def test_ui_pr_with_one_skill_is_not_merge_ready(self):
        body = '## Design skills\n- `emil-design-eng`: shaped the copy button press state and the toast exit timing.\n'
        rc, out = self.gate(body, ['brain-bar/Sources/BrainBar/BrainBarSettingsView.swift'])
        self.assertEqual(rc, 1)
        self.assertIn('frontend-design:frontend-design', out)
        self.assertIn('NOT READY', out)

    def test_ui_pr_with_both_skills_and_tables_is_merge_ready(self):
        rc, out = self.gate(self.BOTH + self.proof(), [self.PANEL, 'README.md'])
        self.assertEqual(rc, 0, out)
        self.assertIn('OK UI skills:', out)
        self.assertIn('OK UI visual proof:', out)
        self.assertIn('MERGE-READY', out)

    def test_macroscope_summary_with_visible_tables_is_merge_ready(self):
        for block in (self.MACROSCOPE_BLOCK, '   ' + self.MACROSCOPE_BLOCK + '  '):
            with self.subTest(block=block):
                body = self.BOTH + self.proof() + '\n' + block
                rc, out = self.gate(body, [self.PANEL])
                self.assertEqual(rc, 0, out)
                self.assertIn('OK UI visual proof:', out)

    def test_raw_html_after_macroscope_summary_keeps_original_line_number(self):
        body = self.BOTH + self.proof() + '\n' + self.MACROSCOPE_BLOCK + '\n<img src="picture.png">'
        rc, out = self.gate(body, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn(f'raw HTML is unsupported in visual proof (PR body line {len(body.splitlines())})', out)

    def test_tables_inside_macroscope_summary_do_not_count(self):
        body = self.BOTH + self.MACROSCOPE_BLOCK.replace(self.MACROSCOPE_END, self.proof() + self.MACROSCOPE_END)
        rc, out = self.gate(body, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn('missing desktop four-picture table', out)
        self.assertIn('missing 390 px four-picture table', out)
        self.assertTrue(out.rstrip().endswith('NOT READY'), out)

    def test_unclosed_macroscope_summary_is_rejected(self):
        for ending in ('', '\n> ' + self.MACROSCOPE_END, '\n' + self.MACROSCOPE_END + ' extra'):
            with self.subTest(ending=ending):
                body = self.BOTH + self.proof() + '\n' + self.MACROSCOPE_START + ending
                rc, out = self.gate(body, [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('unclosed Macroscope summary in visual proof', out)

    def test_macroscope_start_marker_requires_an_exact_line(self):
        for marker in ('> ' + self.MACROSCOPE_START, self.MACROSCOPE_START + ' extra'):
            with self.subTest(marker=marker):
                block = self.MACROSCOPE_BLOCK.replace(self.MACROSCOPE_START, marker)
                body = self.BOTH + self.proof() + '\n' + block
                rc, out = self.gate(body, [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('raw HTML is unsupported in visual proof', out)

    def assert_macroscope_cannot_open_block(self, opener, after_proof=''):
        prefix = self.BOTH + self.MACROSCOPE_START + '\n'
        body = prefix + opener + '\n' + self.MACROSCOPE_END + '\n' + self.proof() + after_proof
        rc, out = self.gate(body, [self.PANEL])
        self.assertEqual(rc, 1, out)
        line = len(prefix.splitlines()) + 1
        self.assertIn(f'unsupported markup in Macroscope summary (PR body line {line})', out)

    def test_macroscope_summary_cannot_open_cdata(self):
        self.assert_macroscope_cannot_open_block('<![CDATA[', ']]>\n')

    def test_macroscope_summary_cannot_open_processing_instruction(self):
        self.assert_macroscope_cannot_open_block('<?x', '?>\n')

    def test_macroscope_summary_cannot_open_code_fence(self):
        closing_block = f'{self.MACROSCOPE_START}\n```\n{self.MACROSCOPE_END}\n'
        self.assert_macroscope_cannot_open_block('```markdown', closing_block)

    def test_macroscope_summary_cannot_open_raw_html_block(self):
        closing_block = f'{self.MACROSCOPE_START}\n</pre>\n{self.MACROSCOPE_END}\n'
        self.assert_macroscope_cannot_open_block('<pre>', closing_block)

    def test_macroscope_summary_cannot_open_unclosed_comment(self):
        self.assert_macroscope_cannot_open_block('<!-- unfinished')

    def test_macroscope_markers_cannot_be_indented_code(self):
        for indent in ('    ', '\t'):
            with self.subTest(marker='start', indent=indent):
                body = self.BOTH + self.proof() + '\n' + indent + self.MACROSCOPE_BLOCK
                rc, out = self.gate(body, [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('raw HTML is unsupported in visual proof', out)
            with self.subTest(marker='end', indent=indent):
                block = self.MACROSCOPE_BLOCK.replace(self.MACROSCOPE_END, indent + self.MACROSCOPE_END)
                rc, out = self.gate(self.BOTH + self.proof() + '\n' + block, [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('unclosed Macroscope summary in visual proof', out)

    def test_ui_pr_with_both_skills_but_no_tables_is_not_merge_ready(self):
        rc, out = self.gate(self.BOTH, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn('OK UI skills:', out)
        self.assertIn('desktop four-picture table', out)
        self.assertIn('390 px four-picture table', out)
        self.assertIn('pr-creation.md', out)
        self.assertTrue(out.rstrip().endswith('NOT READY'), out)

    def test_empty_or_placeholder_cell_cannot_fill_390px_table(self):
        for cell in ('', 'TODO', '![diff](DIFF0_URL)', '[diff](https://example.com/diff.png)',
                     f'`![diff]({self.PICTURE}diff.png)`', f'<!-- ![diff]({self.PICTURE}diff.png) -->'):
            with self.subTest(cell=cell):
                rc, out = self.gate(self.BOTH + self.proof(cell), [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('390 px four-picture table: Diff 0%', out)

    def test_fenced_tables_do_not_count(self):
        rc, out = self.gate(self.BOTH + '\n```markdown\n' + self.proof() + '\n```', [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn('390 px four-picture table', out)

    def test_four_picture_table_requires_distinct_artifact_urls(self):
        desktop = self.table('Desktop 1440×900', 'desktop')
        for name in ('after', 'diff0', 'diff2'):
            desktop = desktop.replace(f'desktop-{name}.png', 'desktop-before.png')
        body = self.BOTH + '\n## Visual proof\n' + desktop + self.table('390 px', 'mobile')
        rc, out = self.gate(body, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn('desktop four-picture table: use four distinct picture URLs', out)

    def test_desktop_pictures_cannot_be_reused_at_390_px(self):
        for mobile in (
            self.table('390 px', 'desktop'),
            self.table('390 px', 'mobile').replace(
                'mobile-after.png', 'desktop-before.png?raw=true#preview').replace('/blob/', '/raw/'),
        ):
            with self.subTest(mobile=mobile):
                body = self.BOTH + '\n## Visual proof\n' + self.table('Desktop 1440×900', 'desktop') + mobile
                rc, out = self.gate(body, [self.PANEL])
                self.assertEqual(rc, 1, out)
                self.assertIn('desktop and 390 px tables must use separate picture URLs', out)

    def test_wrong_heading_and_raw_html_report_where_to_fix_the_body(self):
        wrong_heading = self.BOTH + self.proof().replace('## Visual proof', '## Screenshots')
        rc, out = self.gate(wrong_heading, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn('## Visual proof', out)
        self.assertIn('Desktop', out)
        self.assertIn('390 px', out)
        html = '<img src="picture.png">'
        body = self.BOTH + self.proof() + '\n' + html + '\n'
        rc, out = self.gate(body, [self.PANEL])
        self.assertEqual(rc, 1, out)
        self.assertIn(f'PR body line {body.splitlines().index(html) + 1}', out)

    def test_gesture_change_needs_recording_or_reviewable_explanation(self):
        rows = [dict(filename=self.PANEL, additions=1, deletions=1,
                     patch='@@ -4 +4 @@\n-<div onDrag={before} />\n+<div onDrag={after} />')]
        body = self.BOTH + self.proof()
        for line in ('', '\nGIF: none: no animation or interaction changed',
                     '\nGesture/transition: no gesture/transition change — N/A',
                     '\nGesture/transition: no gesture/transition change — renamed a handler variable only',
                     '\nGIF: [recording](https://example.com/placeholder.mp4)',
                     '\nGIF: [recording](https://github.com/owner/repo)',
                     f'\n<!-- GIF: [recording]({self.VIDEO}) -->'):
            with self.subTest(line=line):
                rc, out = self.gate(body + line, [self.PANEL], rows=rows)
                self.assertEqual(rc, 1, out)
                self.assertIn('recording', out)
        for line in (f'\nGIF: [panel drag recording]({self.VIDEO})',
                     '\nGIF: [panel drag recording](https://www.loom.com/share/abc123)',
                     '\nGesture/transition: no gesture/transition change — renamed the local drag handler variable'):
            with self.subTest(line=line):
                rc, out = self.gate(body + line, [self.PANEL], rows=rows)
                self.assertEqual(rc, 0, out)
                self.assertIn('OK UI visual proof:', out)

    def test_keyframes_and_pointer_touch_and_motion_props_require_recording(self):
        for line in ('@keyframes fadeIn {', '<motion.div whileTap={{ scale: 1.2 }} />',
                     '<motion.div whileHover={{ scale: 1.2 }} />', '<motion.div drag />',
                     '<motion.div drag="x" />', '<div onPointerDownCapture={down} />',
                     '<div onTouchStart={start} />'):
            with self.subTest(line=line):
                rows = [dict(filename=self.PANEL, additions=1, deletions=0,
                             patch='@@ -0,0 +1 @@\n+' + line)]
                rc, out = self.gate(self.BOTH + self.proof(), [self.PANEL], rows=rows)
                self.assertEqual(rc, 1, out)
                self.assertIn('recording', out)

    def test_motion_detection_reads_deleted_lines_and_ignores_context_and_non_ui_files(self):
        body = self.BOTH + self.proof()
        css = 'site/panel.css'
        rows = [dict(filename=css, additions=1, deletions=1,
                     patch='@@ -1 +1 @@\n-transition: opacity 100ms;\n+opacity: 1;')]
        rc, out = self.gate(body, [css], rows=rows)
        self.assertEqual(rc, 1, out)
        self.assertIn('recording', out)
        rows[0]['patch'] = '@@ -1,2 +1,2 @@\n transition: opacity 100ms;\n-opacity: 0;\n+opacity: 1;'
        rows.append(dict(filename='tests/fixture.css', additions=1, deletions=0,
                         patch='@@ -0,0 +1 @@\n+transition: ease-in;'))
        rc, out = self.gate(body, [css, 'tests/fixture.css'], rows=rows)
        self.assertEqual(rc, 0, out)

    def test_incomplete_ui_patch_requires_reviewable_motion_evidence(self):
        rows = [dict(filename=self.PANEL, additions=2, deletions=0, patch='@@ -0,0 +1 @@\n+spacing: 8')]
        rc, out = self.gate(self.BOTH + self.proof(), [self.PANEL], rows=rows)
        self.assertEqual(rc, 1, out)
        self.assertIn('incomplete UI patch', out)

    def test_non_ui_pr_needs_no_section(self):
        rc, out = self.gate('Fixes the parser.', ['scripts/ci/pr-loop-record.mjs'])
        self.assertEqual(rc, 0, out)
        self.assertIn('not a UI diff', out)
        self.assertNotIn('UI visual proof', out)

    def test_incomplete_file_list_is_not_merge_ready(self):
        rc, out = self.gate(self.BOTH, ['scripts/a.mjs'], changed=4000)
        self.assertEqual(rc, 1)
        self.assertIn('NOT-OK ui-skills: changed-file list incomplete', out)


if __name__ == '__main__':
    unittest.main()
