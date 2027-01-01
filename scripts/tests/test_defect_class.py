"""A golems fix PR names its defect class, checked through the real merge-preflight.

A fake `gh` answers both PR reads with the same PR and serves one changed-file list. The required policy,
checks, check classification, codex-hooks and review-head gates are stubbed. The title-edit tests replace
both PR reads (first and second) with their own answers.
"""
from contextlib import redirect_stdout
import base64
import io
import json
from node_home import node_path
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
HEAD, BASE = 'a' * 40, 'b' * 40
TEST_PATCH = '@@ -1,2 +1,3 @@\n context\n+def test_second_caller():\n+def test_empty_input():\n-def test_old():'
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

LATE_PR = json.dumps(dict(repo='EtanHey/golems', number=1, title='x', branch='x'))
# Loaded before the checker: prints a line right before the checker reads its input.
ANNOUNCE_READ = 'data:text/javascript,' + quote("""
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
const read = fs.readFileSync;
fs.readFileSync = (file, ...rest) => {
  if (file === 0) fs.writeSync(2, 'about to read\\n');
  return read(file, ...rest);
};
syncBuiltinESMExports();
""")


class DefectClass(unittest.TestCase):
    def test_usage_on_terminal_and_help(self):
        command = ['node', str(ROOT / 'scripts/ci/defect-class.mjs')]
        env = {'PATH': node_path()}
        master, slave = os.openpty()
        try:
            terminal = subprocess.run(command, env=env, stdin=slave, capture_output=True, text=True, timeout=12)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(terminal.returncode, 2)
        help_result = subprocess.run(command + ['--help'], env=env, input='', capture_output=True, text=True)
        self.assertEqual(help_result.returncode, 0)
        self.assertEqual(terminal.stderr, help_result.stdout)
        self.assertIn('filed #<number>', help_result.stdout)
        for field in ('merge-preflight', 'JSON', '## Defect class', 'Class:', 'Search:', '| Place | State |', 'Variant tests:'):
            self.assertIn(field, help_result.stdout)
        empty = subprocess.run(command, env=env, input='', capture_output=True, text=True)
        self.assertEqual(empty.returncode, 1)
        self.assertIn('SyntaxError', empty.stderr)

    def assertReadsSlowInput(self, pieces):
        # The checker says when it is about to read. Its pipe must still be blocking then: otherwise a caller
        # that has not written yet gets a read error. No wait is involved, so a slow machine cannot hide it.
        reader, writer = os.pipe()
        checker = subprocess.Popen(['node', '--import', ANNOUNCE_READ, str(ROOT / 'scripts/ci/defect-class.mjs')],
                                   env={'PATH': node_path()}, text=True, stdin=reader,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        limit = threading.Timer(30, checker.kill)
        limit.start()
        try:
            self.assertEqual(checker.stderr.readline(), 'about to read\n')
            self.assertTrue(os.get_blocking(reader), 'the checker made its input pipe non-blocking')
            for piece in pieces:
                os.write(writer, piece.encode())
            os.close(writer)
            writer = None
            out, error = checker.communicate()
        finally:
            limit.cancel()
            checker.kill()
            checker.communicate()
            os.close(reader)
            if writer is not None:
                os.close(writer)
        self.assertEqual((checker.returncode, error), (0, ''))
        self.assertTrue(out.startswith('SKIP '), out)

    def test_input_that_arrives_late_is_read(self):
        self.assertReadsSlowInput([LATE_PR])

    def test_input_in_two_pieces_is_read(self):
        self.assertReadsSlowInput([LATE_PR[:20], LATE_PR[20:]])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        gh = self.dir / 'gh'
        gh.write_text('#!/bin/sh\necho "$*" >> calls.log\ncase "$*" in\n'
                      '  *"pr view "*) cat pr.json ;;\n'
                      '  "api -H Accept: application/vnd.github.diff repos/EtanHey/golems/pulls/1820") cat pr.diff ;;\n'
                      '  "api repos/"*"/pulls/"*"/files?"*) cat files.json ;;\n  *) exit 1 ;;\nesac\n')
        gh.chmod(0o755)
        self.env = {'HOME': temp.name, 'PATH': f'{self.dir}:{node_path()}'}

    def run_preflight(self, body='', title='Add a thing', branch='feat/thing', number=1820, repo='EtanHey/golems',
                      author='builder', files=None, changed=None, after_title=None, root=ROOT, sources=None):
        files = FILES if files is None else files
        pr = dict(headRefOid=HEAD, baseRefOid=BASE, baseRefName='master', state='OPEN', isDraft=False,
                  mergeStateStatus='CLEAN', body=body, changedFiles=len(files) if changed is None else changed,
                  author={'login': author}, url=f'https://github.com/{repo}/pull/{number}', title=title,
                  headRefName=branch)
        (self.dir / 'pr.json').write_text(json.dumps(pr))
        (self.dir / 'files.json').write_text(json.dumps(files))
        (self.dir / 'calls.log').write_text('')
        preflight = runpy.run_path(str(root / 'scripts/merge-preflight'))['preflight']
        scope = preflight.__globals__
        scope['watch'].update(read_required_policy=lambda *a: ([], False), read_checks=lambda *a: [],
                              latest_checks=lambda rows: rows)
        scope.update(classify_checks=lambda *a: (True, []), codex_hooks_gate=lambda *a: True,
                     review_head_gate=lambda *a: True)
        reads = iter([pr, {**pr, 'title': after_title}])
        real = scope['watch']['gh_json']
        # The original fixtures show the entire file in one hunk. Multi-hunk cases supply the head.
        if sources is None:
            sources = {f['filename']: '\n'.join(line[1:] for line in f.get('patch', '').split('\n')
                                                if line.startswith(('+', ' '))) for f in files if 'filename' in f}
        self.source_reads = []

        def read(argv, **kw):
            if after_title is not None and argv[:2] == ['pr', 'view']:
                return next(reads)
            prefix = f'repos/{repo}/contents/'
            if argv[0] == 'api' and argv[1].startswith(prefix):
                self.assertTrue(argv[1].endswith(f'?ref={HEAD}'), argv)
                path = argv[1][len(prefix):].split('?')[0]
                self.source_reads.append(path)
                if path not in sources:
                    return dict(encoding='none')
                if isinstance(sources[path], dict):
                    return sources[path]
                return dict(encoding='base64', content=base64.b64encode(sources[path].encode()).decode())
            return real(argv, **kw)

        scope['watch']['gh_json'] = read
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

    def diff_calls(self):
        return (self.dir / 'calls.log').read_text().count('application/vnd.github.diff')

    ESCAPE = '\\' + 'u001b'  # In two pieces, so that gh leaves this file's own patch as it is.

    def escape_case(self, name='scripts/tests/test_a.py', head=ESCAPE, diff=ESCAPE, copies=1):
        row = dict(filename=name, status='modified', additions=2, patch=TEST_PATCH.replace('context', r'# \^['))
        source = f'# {head}\ndef test_second_caller():\ndef test_empty_input():'
        if diff is not None:
            a, b = json.dumps('a/' + name), json.dumps('b/' + name)
            hunk = TEST_PATCH.replace('context', '# ' + diff)
            section = f'diff --git {a} {b}\n--- {a}\n+++ {b}\n{hunk}\n'
            (self.dir / 'pr.diff').write_text(section * copies + 'diff --git a/x b/x\nold mode 100644\nnew mode 100755\n')
        return dict(body=SECTION, branch='fix/thing', files=[row], sources={quote(name): source})

    def test_exact_patch_spelled_escape(self):
        self.assertReady(**self.escape_case())
        self.assertEqual(self.diff_calls(), 1)

    def test_exact_patch_quoted_path(self):
        self.assertReady(**self.escape_case('scripts/space "here"/test_a.py'))

    def test_exact_patch_real_mismatch(self):
        self.assertBlocked('Variant tests: cannot verify scripts/tests/test_a.py (line 1 does not match the head)',
                           **self.escape_case(head='different'))
        self.assertEqual(self.diff_calls(), 1)

    def test_exact_patch_failed_request(self):
        self.assertBlocked('Variant tests: cannot verify scripts/tests/test_a.py (line 1 does not match the head)',
                           **self.escape_case(diff=None))
        self.assertEqual(self.diff_calls(), 1)

    def test_exact_patch_missing_or_duplicate(self):
        for copies in (0, 2):
            with self.subTest(copies=copies):
                self.assertBlocked('Variant tests: cannot verify scripts/tests/test_a.py (line 1 does not match the head)',
                                   **self.escape_case(copies=copies))

    def test_exact_patch_literal_caret(self):
        self.assertReady(**self.escape_case(head=r'\^[', diff=r'\^['))

    def test_exact_patch_ordinary_needs_no_diff(self):
        self.assertReady(body=SECTION, branch='fix/thing')
        self.assertEqual(self.diff_calls(), 0)

    def test_untouched_prs(self):
        for kwargs in (dict(branch='feat/thing'), dict(branch='docs/thing'), dict(title='Make the fix button blue'),
                       dict(title='Fixture loader'), dict(branch='fix/thing', number=1819),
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
                self.assertBlocked('Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR',
                                   body=SECTION, branch='fix/thing', files=files)

    def test_shell_case_declarations(self):
        body = SECTION.replace('test_second_caller', 'run_case').replace('test_empty_input', 'run_empty_case')
        first = 'run_case() { :; }'
        second = 'run_empty_case() { :; }'

        def files(*lines):
            patch = f'@@ -0,0 +1,{len(lines)} @@\n+' + '\n+'.join(lines)
            return [dict(filename='src/reader.test.sh', status='added', patch=patch)]

        self.assertReady(body=body, branch='fix/thing', files=files(first, second))
        for example in [('# ' + second,), ('echo ' + second,), ('run_empty_case',),
                        ("cat <<'END'", second, 'END')]:
            self.assertBlocked('Variant tests: `run_empty_case` is not a test declared on an added line of a test file in this PR',
                               body=body, branch='fix/thing', files=files(first, *example))

    def test_block_comment_is_not_a_variant(self):
        patch = ("@@ -0,0 +1,4 @@\n+/*\n+test('test_second_caller', () => {});\n"
                 "+test('test_empty_input', () => {});\n+*/")
        self.assertBlocked('Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR',
                           body=SECTION, branch='fix/thing',
                           files=[dict(filename='src/a.test.mjs', status='added', patch=patch)])

    def test_head_context_outside_the_hunk(self):
        js = ["test('test_second_caller', () => {});", "it('test_empty_input', () => {});"]
        py = ['def test_second_caller(): pass', 'def test_empty_input(): pass']
        bats = ['@test "test_second_caller" { :; }', '@test "test_empty_input" { :; }']
        for path, lines, opening, closing in [
            ('a.test.mjs', js, '/*', '*/'),
            ('a.spec.ts', js, 'const example = `', '`;'),
            ('a.test.js', js, 'const example = `${`nested`}', '`;'),
            ('test_a.py', py, 'example = r"""', '"""'),
            ('test_a.py', py, "'''", "'''"),
            ('a.bats', bats, "cat <<'END'", 'END'),
            ('a.bats', bats, 'cat <<-"END"', '\tEND'),
            ('a.bats', bats, 'cat <<A <<B\nA', 'B'),
            ('a.bats', bats, 'cat <<END\njoined\\\nEND', 'END'),
            ('a.bats', bats, "example=$'can\\'t", "'"),
            ('a.bats', bats, "example='", "'"),
        ]:
            with self.subTest(opening=opening):
                prefix = opening.split('\n') + [''] * 5
                patch = f'@@ -{len(prefix)},0 +{len(prefix) + 1},2 @@\n+{lines[0]}\n+{lines[1]}'
                file = dict(filename=path, patch=patch, additions=2, status='modified')
                source = '\n'.join([*prefix, *lines, closing, *lines])
                self.assertBlocked('Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR',
                                   body=SECTION, branch='fix/thing', files=[file], sources={path: source})
                self.assertEqual(self.source_reads, [path])
                source = '\n'.join([*prefix[:-1], closing, *lines])
                self.assertReady(body=SECTION, branch='fix/thing', files=[file], sources={path: source})

    def test_added_lines_at_the_pinned_head(self):
        path = 'src/a.test.mjs'
        first = "test('test_second_caller', () => {});"
        second = "test('test_empty_input', () => {});"
        patch = f'@@ -1,2 +1,2 @@\n-old\n // `\n+{first}\n@@ -6 +6,2 @@\n /* */\n+{second}\n\\ No newline at end of file'
        source = '\n'.join(['// `', first, "const str = '/*';", 'const re = /[/*]/;', '', '/* */', second])
        file = dict(filename=path, patch=patch, additions=2)
        self.assertReady(body=SECTION, branch='fix/thing', files=[file], sources={path: source})
        self.assertEqual(self.source_reads, [path])
        truncated = dict(encoding='base64', content=base64.b64encode(source.encode()).decode(), size=len(source) + 10)
        for sources, why in [({}, 'could not read'), ({path: truncated}, 'could not read'),
                             ({path: source.replace(first, '')}, 'does not match'),
                             ({path: source + '\n/*'}, 'unterminated')]:
            with self.subTest(why=why):
                lines = self.assertBlocked(body=SECTION, branch='fix/thing', files=[file], sources=sources)
                self.assertTrue(any(path in line and why in line for line in lines), lines)

    def test_unmapped_variant_line_is_not_credited(self):
        for header in ['', '@@ -0,0 +1 @@', '@@ -0,0 +0,2 @@']:
            with self.subTest(header=header):
                patch = header + '\n+def test_second_caller(): pass\n+def test_empty_input(): pass'
                lines = self.assertBlocked(body=SECTION, branch='fix/thing', files=[
                    dict(filename='test_a.py', patch=patch)])
                self.assertTrue(any('hunk' in line for line in lines), lines)

    def test_jsx_beside_variant_tests(self):
        tests = ["test('test_second_caller', () => {});", "it('test_empty_input', () => {});"]
        for path, markup in [
            ('view.test.tsx', 'const view = <Widget\n  title={name}\n/>;'),
            ('view.test.tsx', "const view = <p>Don't stop</p>;"),
            ('view.test.jsx', 'const view = <><p>https://example.org</p><Icon active={true}/></>;'),
            ('view.test.tsx', 'const view = <div>{ok && <b title=">">one</b>}</div>;'),
            ('view.test.tsx', 'const view = <div>{<Item name={`${x}`}/>}</div>;'),
            ('view.test.jsx', 'const view = `${<Icon\n/>}`;'),
        ]:
            with self.subTest(markup=markup):
                lines = [tests[0], *markup.splitlines(), tests[1]]
                patch = f'@@ -0,0 +1,{len(lines)} @@\n+' + '\n+'.join(lines)
                self.assertReady(body=SECTION, branch='fix/thing', files=[dict(filename=path, patch=patch)])

    def test_tsx_split_on_greater_than(self):
        self.assert_tsx_expression('s.split(/>/)')

    def test_tsx_match_inside_attribute(self):
        self.assert_tsx_expression('const view = <Item label={s.toMatch(/>Hi</)} />')

    def assert_tsx_expression(self, expression):
        patch = (f"@@ -0,0 +1,3 @@\n+test('test_second_caller', fn);\n+{expression};\n"
                 "+it('test_empty_input', fn);")
        self.assertReady(body=SECTION, branch='fix/thing', files=[dict(filename='view.test.tsx', patch=patch)])

    def test_jsx_examples_are_not_variants(self):
        for opening, closing in [('/*', '*/'), ('const view = <pre>', '</pre>;'),
                                 ('const view = <p>https://example.org</p>; /*', '*/'),
                                 ('const view = <p>{/*', '*/}</p>;')]:
            with self.subTest(opening=opening):
                patch = (f"@@ -0,0 +1,4 @@\n+{opening}\n+test('test_second_caller', fn);\n"
                         f"+it('test_empty_input', fn);\n+{closing}")
                self.assertBlocked('Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR',
                                   body=SECTION, branch='fix/thing', files=[dict(filename='view.test.tsx', patch=patch)])

    def test_unclear_jsx_names_file_and_line(self):
        for markup, number in [('const view = <p>', 1), ('const view = <p>\n</div>;', 2),
                               ('const view = <p>\n/>;', 2)]:
            with self.subTest(markup=markup):
                lines = [*markup.splitlines(), "test('test_second_caller', fn);", "it('test_empty_input', fn);"]
                patch = f'@@ -0,0 +1,{len(lines)} @@\n+' + '\n+'.join(lines)
                output = self.assertBlocked(body=SECTION, branch='fix/thing',
                                            files=[dict(filename='view.test.jsx', patch=patch)])
                self.assertTrue(any('view.test.jsx' in line and f'line {number}' in line for line in output), output)

    def test_sweep_reports_missing_and_broken_files(self):
        missing = self.dir / 'missing.test.js'
        broken = self.dir / 'broken.test.jsx'
        broken.write_text('const view = (\n<p>\n')
        result = self.scan_tests(os.fsencode(missing) + b'\0' + os.fsencode(broken))
        self.assertEqual(result['errors'], [
            f'{missing}: cannot read file (ENOENT), restore the tracked file and rerun the sweep.',
            f'{broken}: unterminated JSX element from line 2, check the source or update the reader and rerun the sweep.',
        ])

    def test_tracked_test_files_are_readable(self):
        paths = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, env={'PATH': self.env['PATH']},
                               check=True, capture_output=True)
        result = self.scan_tests(paths.stdout)
        self.assertFalse(result['errors'], '\n'.join(result['errors']))
        self.assertGreater(result['files'], 0)
        self.assertGreater(result['matched'], len(result['excluded']))
        # These declarations are fixture source. Count repeated examples separately.
        ratchet = 'scripts/tests/test_ratchet_subprocess_env.py'
        private = 'scripts/tests/test_private_regression_gate.py'
        cleanup = 'skills/golem-powers/drive-filing/scripts/fixture-cleanup.test.mjs'
        self.assertCountEqual(result['excluded'], [
            ['scripts/tests/test_ci_split.py', 'def test_queue(case, worker_id):'],
            [private, 'def test_guard_root_or_file_fallback_selects_candidate():'],
            [private, 'def test_every_documented_alias_selects_candidate():'],
            *[[ratchet, '        def test_a():']] * 3,
            [ratchet, '            def test_attr(self):'],
            [ratchet, '        def test_local():'],
            [ratchet, '        def test_helpers():'],
            [ratchet, '        def test_fixture(conftest_env, clean_env):'],
            [cleanup, '        test("create locked fixture ${id}", () => {'],
            [cleanup, '        test("previous fixture was removed ${id}", () => {'],
            ['skills/golem-powers/weave/scripts/__tests__/test_failure_env_redact.py',
             '            def test_forced_failure(self):'],
        ])

    def scan_tests(self, paths):
        # One process for the entire checkout. Report the difference between
        # line matches and code so source examples can be checked separately.
        script = r"""
import { readFileSync } from 'node:fs';
import { codeStarts, declaredName, isTestFile } from './scripts/ci/defect-class.mjs';
const paths = readFileSync(0, 'utf8').split('\0').filter(isTestFile);
const errors = [], excluded = [];
let matched = 0;
for (const path of paths) {
  try {
    const lines = readFileSync(path, 'utf8').split(/\r?\n/);
    const code = codeStarts(path, lines);
    for (const [i, line] of lines.entries()) {
      if (declaredName(path, line) === null) continue;
      matched++;
      if (!code.has(i + 1)) excluded.push([path, line]);
    }
  } catch (error) {
    errors.push(error.code
      ? `${path}: cannot read file (${error.code}), restore the tracked file and rerun the sweep.`
      : `${path}: ${error.message}, check the source or update the reader and rerun the sweep.`);
  }
}
console.log(JSON.stringify({ files: paths.length, matched, excluded, errors }));
"""
        env = {'PATH': self.env['PATH']}
        scan = subprocess.run(['node', '--input-type=module', '-e', script], cwd=ROOT, env=env,
                              input=paths, stdout=subprocess.PIPE, check=True)
        return json.loads(scan.stdout)

    def test_test_file_names(self):
        js = "@@ -0,0 +1,2 @@\n+test('test_second_caller', () => {});\n+it('test_empty_input', () => {});"
        bats = '@@ -0,0 +1,2 @@\n+@test "test_second_caller" {\n+@test "test_empty_input" {'
        for name, patch in (('src/reader.test.ts', js), ('src/reader.spec.mjs', js), ('pkg/test_reader.py', TEST_PATCH),
                            ('pkg/reader_test.py', TEST_PATCH), ('scripts/tests/reader.bats', bats),
                            ('src/__tests__/reader.js', js)):
            with self.subTest(name=name):
                self.assertReady(body=SECTION, branch='fix/thing', files=[dict(filename=name, status='added', patch=patch)])

    # An unreadable diff is NOT READY with its reason.
    def test_unreadable_diff(self):
        self.assertBlocked('Variant tests: the diff of scripts/tests/test_a.py could not be read, so the variant tests '
                           'cannot be checked', body=SECTION, branch='fix/thing',
                           files=[FILES[0], dict(filename='scripts/tests/test_a.py', status='modified')])

    def test_incomplete_file_list(self):
        status, lines = self.run_preflight(body=SECTION, branch='fix/thing', changed=3)
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: defect-class: the diff could not be read (2 of 3 files), so the variant tests '
                      'cannot be checked', lines)

    def test_unreadable_test_patch_beside_found_names(self):
        """Both names are found in one file; a second test file without a patch is still NOT READY."""
        other = dict(filename='tests/test_other.py', status='modified', additions=5)
        for extra in (other, dict(other, additions=None), dict(other, status='renamed', additions=None)):
            with self.subTest(extra=extra):
                self.assertBlocked('Variant tests: the diff of tests/test_other.py could not be read, so the variant '
                                   'tests cannot be checked', body=SECTION, branch='fix/thing', files=FILES + [extra])

    def test_test_file_without_added_lines_needs_no_patch(self):
        for extra in (dict(filename='tests/test_old.py', status='removed', deletions=4),
                      dict(filename='tests/test_moved.py', status='renamed', additions=0, previous_filename='t.py')):
            with self.subTest(extra=extra['status']):
                self.assertReady(body=SECTION, branch='fix/thing', files=FILES + [extra])

    def test_variant_name_must_be_whole(self):
        for added in ('+def test_second_caller_test_empty_input(): pass', '+def test_empty_input_twice():',
                      '+def my_test_empty_input():', '+    test_empty_input2()'):
            with self.subTest(added=added):
                files = [FILES[0], dict(FILES[1], patch=f'@@ -0,0 +1,2 @@\n+def test_second_caller():\n{added}')]
                self.assertBlocked('Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR',
                                   body=SECTION, branch='fix/thing', files=files)

    def test_sentence_name_must_be_the_whole_string(self):
        body = SECTION.replace('`test_second_caller`, `test_empty_input`', '`reads a second caller`, `handles empty input`')
        for added in ("+test('handles empty input twice', () => {});", '+it("rehandles empty input", () => {});',
                      '+// handles empty input'):
            with self.subTest(added=added):
                patch = f"@@ -0,0 +1,2 @@\n+test('reads a second caller', () => {{}});\n{added}"
                self.assertBlocked('Variant tests: `handles empty input` is not a test declared on an added line of a test file in this PR',
                                   body=body, branch='fix/thing', files=[dict(filename='src/a.test.js', patch=patch)])

    def test_names_this_repo_uses(self):
        cases = (('scripts/tests/test_a.py', 'test_empty_input', '+    def test_empty_input(self):'),
                 ('src/a.test.js', 'handles empty input', "+test('handles empty input', () => {"),
                 ('src/a.test.js', 'handles empty input', '+  it("handles empty input", async () => {'),
                 ('src/a.test.js', 'handles empty input', '+test(`handles empty input`, () => {'),
                 ('tests/a.bats', 'rejects a (bad) input: twice, #2', '+@test "rejects a (bad) input: twice, #2" {'),
                 ('src/a.test.js', "it's fine", "+test(\"it's fine\", () => {"))
        first = {'py': '+def test_second_caller():', 'js': "+test('test_second_caller', () => {});",
                 'bats': '+@test "test_second_caller" {'}
        for filename, name, added in cases:
            with self.subTest(name=name, added=added):
                body = SECTION.replace('`test_empty_input`', f'`{name}`')
                patch = f'@@ -0,0 +1,2 @@\n{first[filename.rsplit(".", 1)[1]]}\n{added}'
                self.assertReady(body=body, branch='fix/thing', files=[dict(filename=filename, patch=patch)])

    def test_every_variant_name_is_checked(self):
        body = SECTION.replace('`test_empty_input`', '`test_empty_input`, `test_third_case`')
        self.assertBlocked('Variant tests: `test_third_case` is not a test declared on an added line of a test file in this PR',
                           body=body, branch='fix/thing')

    def test_row_without_an_edge_pipe_is_checked(self):
        for row in ('| scripts/c.py | pending', 'scripts/c.py | pending |', 'scripts/c.py | pending'):
            with self.subTest(row=row):
                body = SECTION.replace('| scripts/c.py | filed #12 |', row)
                self.assertBlocked('table row 3: use fixed, not affected: <why> or filed #<number>',
                                   body=body, branch='fix/thing')

    def test_table_without_edge_pipes_is_ready(self):
        body = '\n'.join(line.strip('|').strip() if line.startswith('|') else line for line in SECTION.splitlines())
        self.assertReady(body=body, branch='fix/thing')

    def test_table_header_is_a_row_too(self):
        for header in ('| scripts/c.py | pending |', '| File | State |', '| Place | Status |', '| Place |',
                       '| Place | State | Note |'):
            with self.subTest(header=header):
                body = SECTION.replace('| Place | State |', header)
                self.assertBlocked('table: start it with | Place | State | and a two-cell delimiter', body=body, branch='fix/thing')

    def test_escaped_pipe_and_pipes_outside_the_table(self):
        body = SECTION.replace('| scripts/a.py | fixed |', '| `a \\| b` in scripts/a.py | fixed |')
        body = body.replace('Search: `grep -rn read_thing scripts`', 'Search: `grep -rn "a\\|b" scripts | sort`')
        body = body.replace('Class: a reader', 'Class: a reader | writer') + '\n\n---'
        self.assertReady(body=body, branch='fix/thing')

    def test_fix_title_followed_by_punctuation(self):
        for title in ('Fix—handle empty inputs', 'Fixed. Reader', 'fix,reader', 'Fixes… the reader', 'Fix'):
            with self.subTest(title=title):
                self.assertBlocked('no "## Defect class" section', title=title, branch='feat/a')

    def test_title_word_must_end(self):
        for title in ('Fixture loader', 'Fixer upper', 'Fix2 the reader', 'Fix_reader', 'Fixé the reader', 'Fix\u0301 reader', 'Fixe it'):
            with self.subTest(title=title):
                self.assertReady(title=title, branch='feat/a')

    def test_unreadable_title_or_branch(self):
        for kwargs, what in ((dict(title=None, branch='feat/a'), 'title'), (dict(title='Add a thing', branch=None), 'branch')):
            with self.subTest(what=what):
                self.assertBlocked(f'the PR {what} could not be read, so it is unknown whether this is a fix PR', **kwargs)
    def test_file_row_without_a_name(self):
        self.assertBlocked('the diff could not be read (a changed-file row has no name), so the variant tests cannot '
                           'be checked', body=SECTION, branch='fix/thing', changed=2,
                           files=[*FILES, dict(status='modified', patch='@@ -1 +1 @@\n+def test_empty_input():')])

    def test_repeated_file_row_is_not_a_second_file(self):
        for changed in (2, 3):
            with self.subTest(changed=changed):
                self.assertBlocked('the diff could not be read (scripts/tests/test_a.py is listed twice), so the variant '
                                   'tests cannot be checked', body=SECTION, branch='fix/thing', files=[*FILES, FILES[1]],
                                   changed=changed)

    def test_title_edited_during_reads(self):
        status, lines = self.run_preflight(body=SECTION, branch='feat/thing', title='Add reader', after_title='Fix reader')
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: PR title changed during reads; rerun preflight', lines)

    # Round 2 findings.
    def test_release_runs_the_checker(self):
        """merge-preflight run from only the files a release holds still reaches the checker."""
        script = ("import { shipped } from './scripts/release/build-release.mjs';"
                  "import { execFileSync } from 'node:child_process';"
                  "console.log(execFileSync('git', ['ls-files'], { encoding: 'utf8' }).split('\\n').filter(shipped).join('\\n'))")
        listed = subprocess.run(['node', '--input-type=module', '-e', script], cwd=ROOT, capture_output=True, text=True,
                                check=True, env={'PATH': self.env['PATH']}).stdout.split()
        self.assertIn('scripts/ci/defect-class.mjs', listed)
        release = self.dir / 'release'
        for name in listed:
            (release / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, release / name)
        self.assertIn('OK defect-class', self.assertReady(body=SECTION, branch='fix/thing', root=release))
        self.assertReady(branch='feat/thing', root=release)
        status, lines = self.run_preflight(branch='fix/thing', root=release)
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: defect-class: no "## Defect class" section', lines)

    def test_named_node_subtests_on_added_lines(self):
        patch = ("@@ -1 +1,3 @@\n test('parent', async (t) => {\n"
                 "+  await t.test('test_second_caller', async () => {});\n"
                 '+  t.test("test_empty_input", () => {});')
        self.assertReady(body=SECTION, branch='fix/thing',
                         files=[dict(filename='src/a.test.mjs', status='modified', patch=patch)])

    def test_names_count_only_where_a_test_is_declared(self):
        missing = 'Variant tests: `test_empty_input` is not a test declared on an added line of a test file in this PR'
        for filename, added in (('src/a.test.js', "+test('test_second_caller test_empty_input', () => {});"),
                                ('src/a.test.js', "+// test('test_empty_input', () => {});"),
                                ('src/a.test.js', "+test.skip('test_empty_input', () => {});"),
                                ('src/a.test.js', "+// await t.test('test_empty_input', () => {});"),
                                ('src/a.test.js', "+await t.test.skip('test_empty_input', () => {});"),
                                ('src/a.test.js', "+await other.test('test_empty_input', () => {});"),
                                ('src/a.test.js', '+expect(test_empty_input()).toBe(1);'),
                                ('scripts/tests/test_a.py', '+# def test_empty_input():'),
                                ('scripts/tests/test_a.py', '+    self.test_empty_input()'),
                                ('scripts/tests/reader.bats', '+# @test "test_empty_input" {')):
            with self.subTest(filename=filename, added=added):
                first = ("+test('test_second_caller', () => {});" if filename.endswith('.js') else
                         '+@test "test_second_caller" {' if filename.endswith('.bats') else '+def test_second_caller():')
                files = [dict(filename=filename, status='modified', patch=f'@@ -0,0 +1,2 @@\n{first}\n{added}')]
                self.assertBlocked(missing, body=SECTION, branch='fix/thing', files=files)

    def test_names_in_a_file_that_is_not_code_do_not_count(self):
        files = [FILES[0], dict(filename='tests/README.md', status='added', patch=TEST_PATCH)]
        self.assertBlocked('Variant tests: `test_second_caller` is not a test declared on an added line of a test file '
                           'in this PR', body=SECTION, branch='fix/thing', files=files)

    def test_one_word_names_are_whole_titles(self):
        body = SECTION.replace('`test_second_caller`, `test_empty_input`', '`reads`, `empty`')
        files = [dict(filename='src/a.test.js', status='modified',
                      patch="@@ -0,0 +1 @@\n+test('reads empty input', () => {});")]
        self.assertBlocked('Variant tests: `reads` is not a test declared on an added line of a test file in this PR',
                           body=body, branch='fix/thing', files=files)
        files = [dict(files[0], patch="@@ -0,0 +1,2 @@\n+test('reads', () => {});\n+  describe.only(\"empty\", () => {")]
        self.assertReady(body=body, branch='fix/thing', files=files)

    def test_table_ends_before_variant_tests_with_a_pipe(self):
        body = SECTION.replace('`test_empty_input`', '`reads a | b`')
        files = [dict(filename='src/a.test.js', status='modified',
                      patch="@@ -0,0 +1,2 @@\n+test('test_second_caller', () => {});\n+test('reads a | b', () => {});")]
        for gap in ('', '\n'):
            with self.subTest(gap=gap):
                self.assertReady(body=body.replace('\nVariant tests:', gap + '\nVariant tests:'), branch='fix/thing',
                                 files=files)

    def test_delimiter_needs_two_cells(self):
        for delimiter in ('|---|', '|---|---|---|', '---|'):
            with self.subTest(delimiter=delimiter):
                self.assertBlocked('table: start it with | Place | State | and a two-cell delimiter',
                                   body=SECTION.replace('|---|---|', delimiter), branch='fix/thing')

    def test_incomplete_line_inside_the_table(self):
        body = SECTION.replace('| scripts/b.py |', 'scripts/d.py\n| scripts/b.py |')
        self.assertBlocked('table row 2: not a | Place | State | row', body=body, branch='fix/thing')

    def test_pipes_after_the_table_mean_nothing(self):
        body = SECTION.replace('\nVariant tests:', '\n\nNote: a | b | pending\n|---|---|\n| x | pending |\nVariant tests:')
        self.assertReady(body=body, branch='fix/thing')

    def test_test_patch_shorter_than_reported(self):
        unread = 'Variant tests: the diff of tests/test_other.py could not be read, so the variant tests cannot be checked'
        other = dict(filename='tests/test_other.py', status='modified', additions=5)
        for extra in (dict(other, patch=''), dict(other, patch='\n  \n'), dict(other, patch='@@ -1 +1,2 @@\n+x\n+y'),
                      dict(other, patch='', additions=None)):
            with self.subTest(extra=extra):
                self.assertBlocked(unread, body=SECTION, branch='fix/thing', files=FILES + [extra])
        self.assertReady(body=SECTION, branch='fix/thing',
                         files=FILES + [dict(other, additions=2, patch='@@ -1 +1,2 @@\n+x\n+y')])
        # An added line may itself start with plus signs.
        self.assertReady(body=SECTION, branch='fix/thing',
                         files=FILES + [dict(other, additions=2, patch='@@ -1 +1,2 @@\n+x\n+++ b/y')])

    def test_old_number_is_checked_before_title_and_branch(self):
        for kwargs in (dict(title=None, branch='fix/thing'), dict(title='Fix it', branch=None)):
            with self.subTest(**kwargs):
                self.assertReady(number=1819, **kwargs)

    def test_title_edit_outside_the_rule_is_fine(self):
        for kwargs in (dict(number=1819), dict(author='app/dependabot'), dict(repo='owner/repo'), dict()):
            with self.subTest(**kwargs):
                after = 'Fix reader' if kwargs else 'Add the other thing'
                self.assertReady(body=SECTION, branch='feat/thing', title='Add reader', after_title=after, **kwargs)

    def test_shapes_of_merged_prs_stay_ready(self):
        """Small invented copies of three merged shapes: bun, bats beside Python, Node's test runner."""
        shapes = (
            ('`handles a missing config`, `keeps the old value`', [
                ('packages/x/src/config.test.ts', 'added',
                 'import { test, expect } from "bun:test";\ndescribe("config", () => {\n  test("handles a missing config", () => {\n'
                 '    expect(1).toBe(1);\n  });\n  test.only("keeps the old value", async () => {});\n});')]),
            ('`refuses an empty name`, `test_empty_name_is_refused`', [
                ('scripts/tests/name.bats', 'modified', '@test "refuses an empty name" {\n  run ./name ""\n}'),
                ('scripts/tests/test_name.py', 'modified', 'class Name(unittest.TestCase):\n    def test_empty_name_is_refused(self):\n        pass'),
                ('scripts/tests/README.md', 'modified', 'Run `bats name.bats`.')]),
            ('`reads the second caller`, `keeps a | in a name`', [
                ('scripts/tests/reader.test.mjs', 'modified',
                 "import test from 'node:test';\ntest('reads the second caller', async (t) => {\n  await t.test('inner', () => {});\n});\n"
                 "it(`keeps a | in a name`, () => {});")]),
        )
        for names, rows in shapes:
            with self.subTest(names=names):
                body = SECTION.replace('`test_second_caller`, `test_empty_input`', names).replace(
                    '\nVariant tests:', '\n\nVariant tests:')
                files = [dict(filename=name, status=status, additions=len(text.split('\n')),
                              patch=f'@@ -0,0 +1,{len(text.splitlines())} @@\n' + '\n'.join('+' + line for line in text.split('\n')))
                         for name, status, text in rows]
                self.assertReady(body=body, branch='fix/thing', files=[FILES[0], *files])

    def test_title_edit_out_of_a_fix_title_is_refused(self):
        status, lines = self.run_preflight(body=SECTION, branch='feat/thing', title='Fix reader', after_title='Add reader')
        self.assertEqual(status, 1, lines)
        self.assertIn('NOT READY: PR title changed during reads; rerun preflight', lines)


if __name__ == '__main__':
    unittest.main()
