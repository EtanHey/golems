"""A golems fix PR names its defect class: run the real merge-preflight with only `gh` faked."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HEAD, BASE = 'a' * 40, 'b' * 40
TEST_PATCH = '@@ -1,2 +1,4 @@\n context\n+def test_second_caller():\n+def test_empty_input():\n-def test_old():'
SECTION = '\n'.join([
    '## Defect class',
    'Class: a reader that handles one caller and not the others',
    'Search: `grep -rn read_thing scripts`',
    '| Place | State |',
    '|---|---|',
    '| scripts/a.py | fixed |',
    '| scripts/b.py | not affected: it never reads the file |',
    '| scripts/c.py | filed #12 |',
    'Variant tests: `test_second_caller`, `test_empty_input`',
])
FILES = [dict(filename='scripts/a.py', status='modified', patch='@@ -1 +1 @@\n-x\n+y'),
         dict(filename='scripts/tests/test_a.py', status='modified', patch=TEST_PATCH)]


class DefectClass(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        gh = self.dir / 'gh'
        gh.write_text('#!/bin/sh\necho "$*" >> calls.log\ncase "$*" in\n'
                      '  *"pr view "*) cat pr.json ;;\n'
                      '  "api repos/"*"/pulls/"*"/files?"*) cat files.json ;;\n  *) exit 1 ;;\nesac\n')
        gh.chmod(0o755)
        self.env = {'HOME': temp.name, 'PATH': f'{self.dir}:{os.environ["PATH"]}'}

    def run_preflight(self, body='', title='Add a thing', branch='feat/thing', number=1802, repo='EtanHey/golems',
                      author='builder', files=None, changed=None, after_title=None):
        files = FILES if files is None else files
        pr = dict(headRefOid=HEAD, baseRefOid=BASE, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus='CLEAN', body=body, changedFiles=len(files) if changed is None else changed,
                  author={'login': author}, url=f'https://github.com/{repo}/pull/{number}', title=title,
                  headRefName=branch)
        (self.dir / 'pr.json').write_text(json.dumps(pr))
        (self.dir / 'files.json').write_text(json.dumps(files))
        (self.dir / 'calls.log').write_text('')
        preflight = runpy.run_path(str(ROOT / 'scripts/merge-preflight'))['preflight']
        scope = preflight.__globals__
        scope['watch'].update(read_required_policy=lambda *a: ([], False), read_checks=lambda *a: [],
                              latest_checks=lambda rows: rows)
        scope.update(classify_checks=lambda *a: (True, []), codex_hooks_gate=lambda *a: True,
                     review_head_gate=lambda *a: True)
        if after_title is not None:
            reads = iter([pr, {**pr, 'title': after_title}])
            real = scope['watch']['gh_json']
            scope['watch']['gh_json'] = lambda argv, **kw: next(reads) if argv[:2] == ['pr', 'view'] else real(argv, **kw)
        out = io.StringIO()
        previous = Path.cwd()
        try:
            os.chdir(self.dir)
            with redirect_stdout(out), patch.dict(os.environ, self.env, clear=True):
                status = preflight(repo, number, HEAD)
        finally:
            os.chdir(previous)
        return status, out.getvalue().splitlines()

    def assertReady(self, *args, **kwargs):
        status, lines = self.run_preflight(*args, **kwargs)
        self.assertEqual(status, 0, lines)
        self.assertFalse([line for line in lines if 'defect-class' in line and not line.startswith('OK')], lines)
        return lines

    def assertBlocked(self, *expected, **kwargs):
        status, lines = self.run_preflight(**kwargs)
        self.assertEqual(status, 1, lines)
        for line in expected:
            self.assertIn(f'NOT READY: defect-class: {line}', lines)
        self.assertIn('NOT READY: defect-class: this is a fix PR, so fill in the "## Defect class" section from '
                      'pr-loop/references/pr-creation.md#defect-class-template', lines)
        return lines

    # A fix PR, by branch or by title.
    def test_fix_pr_without_section_is_not_ready(self):
        for kwargs in (dict(branch='fix/thing'), dict(title='Fix the reader'), dict(title='fixes: reader'),
                       dict(title='Fixed reader'), dict(title='fix(preflight): reader'), dict(title='FIX!: reader')):
            with self.subTest(**kwargs):
                self.assertBlocked('no "## Defect class" section', **kwargs)

    def test_fix_pr_with_section_is_ready(self):
        lines = self.assertReady(body=SECTION, branch='fix/thing')
        self.assertIn('OK defect-class', lines)

    def test_untouched_prs(self):
        for kwargs in (dict(branch='feat/thing'), dict(branch='docs/thing'), dict(title='Make the fix button blue'),
                       dict(title='Fixture loader'), dict(branch='fix/thing', number=1801),
                       dict(branch='fix/thing', author='app/dependabot'),
                       dict(branch='fix/thing', author='dependabot[bot]'), dict(branch='fix/thing', repo='owner/repo')):
            with self.subTest(**kwargs):
                self.assertReady(**kwargs)

    def test_untouched_prs_read_no_files_for_this_gate(self):
        """The changed-file list is read once, by the UI gate; this gate reuses it."""
        self.assertReady(body=SECTION, branch='fix/thing')
        calls = (self.dir / 'calls.log').read_text().splitlines()
        self.assertEqual(len([call for call in calls if '/files?' in call]), 1, calls)

    # Hidden sections never count.
    def test_hidden_section(self):
        quoted = '\n'.join('> ' + line for line in SECTION.splitlines())
        for body in (f'<!--\n{SECTION}\n-->', f'```\n{SECTION}\n```', f'~~~\n{SECTION}\n~~~', quoted):
            with self.subTest(body=body[:5]):
                self.assertBlocked('no "## Defect class" section', body=body, branch='fix/thing')

    def test_two_sections(self):
        self.assertBlocked('keep one "## Defect class" section', body=f'{SECTION}\n{SECTION}', branch='fix/thing')

    def test_quoted_line_inside_section_does_not_count(self):
        body = SECTION.replace('Class: a reader', '> Class: a reader')
        self.assertBlocked('Class: name the kind of defect in one sentence', body=body, branch='fix/thing')

    def test_section_ends_at_next_heading(self):
        body = SECTION.replace('Variant tests:', '## Other\nVariant tests:')
        self.assertBlocked('Variant tests: name two different tests in backticks', body=body, branch='fix/thing')

    # Each part.
    def test_class_line(self):
        for line in ('', 'Class:', 'Class: <one sentence: the kind of defect, not the one example>'):
            with self.subTest(line=line):
                body = SECTION.replace('Class: a reader that handles one caller and not the others', line)
                self.assertBlocked('Class: name the kind of defect in one sentence', body=body, branch='fix/thing')

    def test_search_line(self):
        for line in ('', 'Search: grep -rn read_thing scripts', 'Search: `<the command>`', 'Search: ``'):
            with self.subTest(line=line):
                body = SECTION.replace('Search: `grep -rn read_thing scripts`', line)
                self.assertBlocked('Search: put the command that looked for sibling places in backticks',
                                   body=body, branch='fix/thing')

    def test_table_needs_a_row(self):
        body = '\n'.join(line for line in SECTION.splitlines() if not line.startswith('| scripts'))
        self.assertBlocked('table: add at least one | Place | State | row', body=body, branch='fix/thing')

    def test_table_states(self):
        for row, problem in (('| scripts/a.py | done |', 'use fixed, not affected: <why> or filed #<number>'),
                             ('| scripts/a.py | fixed later |', 'use fixed, not affected: <why> or filed #<number>'),
                             ('| scripts/a.py | not affected |', 'use fixed, not affected: <why> or filed #<number>'),
                             ('| scripts/a.py | not affected: |', 'give the reason after "not affected:"'),
                             ('| scripts/a.py | not affected: <why> |', 'give the reason after "not affected:"'),
                             ('| scripts/a.py | filed |', 'use fixed, not affected: <why> or filed #<number>'),
                             ('| scripts/a.py | filed #0 |', 'use fixed, not affected: <why> or filed #<number>'),
                             ('| <file or caller> | fixed |', 'name the place in the first cell'),
                             ('|  | fixed |', 'name the place in the first cell'),
                             ('| scripts/a.py | fixed | extra |', 'name the place in the first cell')):
            with self.subTest(row=row):
                body = SECTION.replace('| scripts/a.py | fixed |', row)
                self.assertBlocked(f'table row 1: {problem}', body=body, branch='fix/thing')

    def test_variant_tests_need_two_different_names(self):
        for line in ('Variant tests: `test_second_caller`', 'Variant tests: `test_second_caller`, `test_second_caller`',
                     'Variant tests: test_second_caller, test_empty_input', 'Variant tests: `<test name>`, `<test name>`',
                     'Variant tests: `<first test>`, `<second test>`'):
            with self.subTest(line=line):
                body = SECTION.replace('Variant tests: `test_second_caller`, `test_empty_input`', line)
                self.assertBlocked('Variant tests: name two different tests in backticks', body=body, branch='fix/thing')

    def test_variant_test_must_be_added_in_a_test_file(self):
        removed = [FILES[0], dict(FILES[1], patch=TEST_PATCH.replace('+def test_empty_input', ' def test_empty_input'))]
        not_test = [dict(FILES[0], patch=TEST_PATCH), dict(FILES[1], patch='@@ -1 +1 @@\n+def test_second_caller():')]
        for files in (removed, not_test):
            with self.subTest(files=files[1]['patch'][-25:]):
                self.assertBlocked('Variant tests: `test_empty_input` is not on an added line of a test file in this PR',
                                   body=SECTION, branch='fix/thing', files=files)

    def test_test_file_names(self):
        for name in ('src/reader.test.ts', 'src/reader.spec.mjs', 'pkg/test_reader.py', 'pkg/reader_test.go',
                     'scripts/tests/reader.bats', 'src/__tests__/reader.js'):
            with self.subTest(name=name):
                self.assertReady(body=SECTION, branch='fix/thing', files=[dict(filename=name, status='added', patch=TEST_PATCH)])

    # An unreadable diff is NOT READY with its reason.
    def test_unreadable_diff(self):
        self.assertBlocked('Variant tests: the diff of scripts/tests/test_a.py could not be read, so `test_second_caller` '
                           'cannot be checked', body=SECTION, branch='fix/thing',
                           files=[FILES[0], dict(filename='scripts/tests/test_a.py', status='modified')])

    def test_incomplete_file_list(self):
        status, lines = self.run_preflight(body=SECTION, branch='fix/thing', changed=3)
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: defect-class: the diff could not be read (2 of 3 files), so the variant tests '
                      'cannot be checked', lines)

    def test_title_edited_during_reads(self):
        status, lines = self.run_preflight(body=SECTION, branch='feat/thing', title='Add reader', after_title='Fix reader')
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: PR title changed during reads; rerun preflight', lines)


if __name__ == '__main__':
    unittest.main()
