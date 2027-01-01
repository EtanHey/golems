"""Scratch-only CLI tests; never invoke trimming on a real checkout."""
from datetime import datetime, timedelta, timezone
import json
import os
import shlex
import shutil
import signal
import sqlite3
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'trim-builds'


class TrimBuildsTests(unittest.TestCase):
    def setUp(self):
        fixture_parent = SCRIPT.parent.parent / 'docs.local/trim-builds'
        fixture_parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='trim-builds-', dir=fixture_parent)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.main = self.base / 'main'
        self.main.mkdir()
        self.git(self.main, 'init', '-q')
        self.git(self.main, 'config', 'user.email', 'fixture@localhost')
        self.git(self.main, 'config', 'user.name', 'fixture')
        (self.main / '.gitignore').write_text('*\n!.gitignore\n')
        self.git(self.main, 'add', '.gitignore')
        self.git(self.main, 'commit', '-qm', 'fixture')
        self.tree = self.base / 'tree'
        self.git(self.main, 'worktree', 'add', '-q', '--detach', str(self.tree))
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.lsof('exit 1')
        # Never read this Mac's real T3 state; tests opt in to a fixture database.
        self.t3_home = self.base / 't3-home'

    def git(self, root, *args):
        return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True,
                              env={'PATH': os.environ['PATH'], 'HOME': str(self.base)})

    def lsof(self, body):
        stub = self.bin / 'lsof'
        stub.write_text('#!/bin/sh\n' + body + '\n')
        stub.chmod(0o755)

    def output(self, name='node_modules'):
        path = self.tree / name
        path.mkdir(parents=True)
        (path / 'output').write_text('rebuild me')
        return path

    def t3_threads(self, *rows, schema=True):
        """Fixture T3 projection: rows of (thread id, worktree path, settledOverride, settledAt, deleted_at)."""
        db = self.t3_home / 'userdata' / 'statev2.sqlite'
        db.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db)
        if schema:
            connection.execute('CREATE TABLE orchestration_v2_projection_threads ('
                               'thread_id TEXT PRIMARY KEY, deleted_at TEXT, archived_at TEXT, payload_json TEXT NOT NULL)')
        else:
            connection.execute('CREATE TABLE unrelated (x)')
        for thread, path, override, settled_at, deleted in rows:
            payload = {'worktreePath': path, 'settledOverride': override, 'settledAt': settled_at,
                       'lineage': {'relationshipToParent': 'subagent'}}
            connection.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, NULL, ?)',
                               (thread, deleted, json.dumps(payload)))
        connection.commit()
        connection.close()

    def rows(self):
        return [row.split('\t') for row in (self.main / 'docs.local/trim-builds/receipts.tsv').read_text().splitlines()]

    def active_marker(self):
        admin = Path(os.fsdecode(self.git(self.tree, 'rev-parse', '--absolute-git-dir').stdout).strip())
        marker = admin / 'golems-keep.json'
        deadline = datetime.now(timezone.utc) + timedelta(days=1)
        payload = json.dumps(dict(who='fixture worker', why='QA needs the build',
                                  expires=deadline.strftime('%Y-%m-%dT%H:%M:%SZ')))
        return marker, payload

    def test_keep_marker_helper_error_holds_worktree(self):
        import runpy
        from unittest.mock import patch
        check = runpy.run_path(str(SCRIPT))['keep_status']
        failures = (
            subprocess.CompletedProcess([], 7, '', 'fixture helper failed\n'),
            subprocess.TimeoutExpired('fixture helper', 5),
            FileNotFoundError('fixture helper cannot start'),
        )
        for failure in failures:
            with self.subTest(failure=failure), patch('subprocess.check_output', return_value=b'/fixture/admin\n'):
                side_effect = failure if isinstance(failure, Exception) else [failure]
                with patch('subprocess.run', side_effect=side_effect):
                    held, detail = check(self.tree)
                self.assertTrue(held)
                self.assertIn('KEEP marker status unavailable', detail)
                self.assertIn('fixture helper', detail)

    def assert_keep_refused(self, result, reason):
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertEqual(result.stderr.splitlines(), [
            f'REFUSED\t{self.tree}\t{reason}. T3 ignores golems-keep.json. '
            'To keep a T3 worktree until unlocked, run git worktree lock --reason "why" <path>.'])

    def test_keep_marker_initial_check_and_settle_check_record_hold(self):
        output = self.output()
        marker, payload = self.active_marker()
        marker.write_text(payload)
        reason = f"KEEP marker: fixture worker: QA needs the build (expires {json.loads(payload)['expires']})"
        dry = self.run_trim('--dry-run')
        self.assert_keep_refused(dry, f'would keep worktree: {reason}')
        self.assertFalse((self.main / 'docs.local').exists())
        for count, args in enumerate(((), ('--settle-check',)), start=1):
            with self.subTest(args=args):
                self.assert_keep_refused(self.run_trim(*args), reason)
                self.assertEqual(len(self.rows()), count)
                path, size, mtime, who, outcome = self.rows()[-1]
                self.assertEqual([path, size, mtime, outcome],
                                 [str(self.tree), '', '', f'REFUSED worktree: {reason}'])
                self.assertIn('manual ppid=', who)
                self.assertTrue(output.is_dir())

    def test_keep_marker_refuses_even_when_receipt_cannot_be_written(self):
        output = self.output()
        marker, payload = self.active_marker()
        marker.write_text(payload)
        (self.main / 'docs.local').write_text('fixture blocks receipt directory')
        result = self.run_trim()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn('receipt not written:', result.stderr)
        self.assertTrue(output.is_dir())

    def test_keep_marker_appearing_during_final_open_file_check_stops_trim(self):
        output = self.output()
        marker, payload = self.active_marker()
        first = shlex.quote(str(self.base / 'first-open-file-check'))
        self.lsof(f'''if [ "$2" = '+D' ]; then
    if [ -f {first} ]; then
        printf '%s\\n' {shlex.quote(payload)} > {shlex.quote(str(marker))}
    else
        touch {first}
    fi
fi
exit 1''')
        result = self.run_trim()
        self.assertTrue(marker.is_file(), result.stderr)
        reason = f"KEEP marker: fixture worker: QA needs the build (expires {json.loads(payload)['expires']})"
        self.assert_keep_refused(result, reason)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0][:3], [str(self.tree), '', ''])
        self.assertEqual(self.rows()[0][-1], f'REFUSED worktree: {reason}')
        self.assertTrue(output.is_dir())

    def run_trim(self, *args, root=None, real_lsof=False, settle=False, wrapper=None, driver=None, cwd=None):
        env = {'PATH': os.environ['PATH'], 'HOME': str(self.base)}
        env['T3CODE_HOME'] = str(self.t3_home)
        if settle:
            env['T3CODE_WORKTREE_PATH'] = str(root or self.tree)
        if not real_lsof:
            env['PATH'] = str(self.bin) + os.pathsep + env['PATH']
        # Never let an old/red implementation put fixtures in the owner's Trash.
        driver_code = """
import runpy, subprocess, sys
original = subprocess.run
def guarded(command, *args, **kwargs):
    if isinstance(command, (list, tuple)) and str(command[0]).endswith('/trash'):
        raise RuntimeError('test forbids system Trash')
    return original(command, *args, **kwargs)
subprocess.run = guarded
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        command = [sys.executable, '-c', driver_code, str(SCRIPT), str(root or self.tree), *args]
        if driver is not None:
            command = [sys.executable, str(driver), str(SCRIPT), str(root or self.tree), *args]
        if wrapper is None:
            return subprocess.run(command, capture_output=True, text=True, env=env, cwd=cwd)
        # T3's settle shape: a shell whose cwd is the worktree runs the command
        # in a subshell that first leaves it (ProjectSetupScriptRunner wrapPosixCommand).
        script = '( cd "$1" && shift && exec "$@" ); status=$?; exit $status'
        return subprocess.run(['/bin/sh', '-c', script, 'sh', str(self.main), *command],
                              capture_output=True, text=True, env=env, cwd=wrapper)

    def test_removes_exact_nested_outputs_and_receipts(self):
        paths = [self.output(name) for name in ('node_modules', '.venv', 'venv', '.build', 'pkg/dist', '.next', '__pycache__', '.pytest_cache', 'DerivedData')]
        expected = {path: sum(entry.lstat().st_blocks * 512 for entry in [path, *path.rglob('*')]) for path in paths}
        result = self.run_trim()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(all(not path.exists() for path in paths))
        rows = self.rows()
        self.assertEqual(len(rows), len(paths))
        for path, size, mtime, who, outcome in rows:
            self.assertIn(Path(path), paths)
            self.assertEqual(int(size), expected[Path(path)])
            self.assertGreater(float(mtime), 0)
            self.assertRegex(who, r'^manual ppid=\d+ thread=unknown \(no T3 settle environment\)$')
            self.assertEqual(outcome, 'TRIMMED')

    def sleeper(self, cwd):
        child = subprocess.Popen(['sleep', '60'], cwd=cwd)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def test_process_cwd_inside_worktree_refuses_whole_worktree(self):
        # The Fri 11 Dec shape: a push/test whose cwd is in the worktree holds no
        # descriptor under node_modules, so the per-candidate lsof +D passes.
        for where in ('', 'pkg/deep'):
            with self.subTest(cwd=where or '.'):
                paths = [self.output(name) for name in ('node_modules', 'pkg/dist')]
                cwd = self.tree / where
                cwd.mkdir(parents=True, exist_ok=True)
                child = self.sleeper(cwd)
                result = self.run_trim(real_lsof=True)
                child.kill()
                child.wait()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'REFUSED\t{self.tree}\tin use: process working directory inside worktree (pid {child.pid})', result.stderr)
                self.assertNotIn('TRIMMED', result.stdout)
                self.assertTrue(all(path.exists() for path in paths))
                row = self.rows()[-1]
                self.assertEqual(row[0], str(self.tree))
                self.assertTrue(row[4].startswith('REFUSED worktree: in use: process working directory'), row)
                for path in paths:
                    subprocess.run(['rm', '-r', str(path)], check=True)

    def test_dry_run_also_refuses_in_use_worktree(self):
        path = self.output()
        child = self.sleeper(self.tree)
        result = self.run_trim('--dry-run', real_lsof=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn(str(path), result.stdout)
        self.assertFalse((self.main / 'docs.local/trim-builds').exists())
        child.kill()

    def test_manual_dry_run_from_inside_worktree(self):
        path = self.output()
        for cwd in (self.main, self.tree):
            with self.subTest(cwd=cwd):
                result = self.run_trim('--dry-run', real_lsof=True, cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f'{path}\t', result.stdout)
                self.assertIn('eligible:', result.stdout)

    def test_caller_shell_inside_worktree_is_not_a_user(self):
        # T3's settle terminal keeps its cwd in the worktree; that is the caller.
        path = self.output()
        result = self.run_trim(real_lsof=True, wrapper=self.tree)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())

    def timed_helper(self, arrival, duration):
        """Advance only the cwd wait clock. The first real lock starts phase 1."""
        self.t3_threads(('fixture', str(self.tree), 'settled', 'now', None))
        driver = self.base / 'timed-helper.py'
        driver.write_text(f'''import fcntl, os, runpy, sys, types
sys.argv = sys.argv[1:]
main = runpy.run_path(sys.argv[0])['main']
phase = 0
elapsed = 0
def lock(fd, flags):
    global phase
    fcntl.flock(fd, flags)
    phase += 1
def advance(seconds):
    global elapsed
    elapsed += seconds
def snapshot():
    return {{os.getpid()}}, {{os.getpid(): 'tty1', 42: 'tty1'}}, {{42: 'helper'}}
def users(root, mine):
    return [42] if phase == {arrival} and elapsed < {duration} else []
main.__globals__.update(
    fcntl=types.SimpleNamespace(flock=lock, LOCK_EX=fcntl.LOCK_EX),
    time=types.SimpleNamespace(monotonic=lambda: elapsed, sleep=advance),
    process_snapshot=snapshot, cwd_users=users)
result = main()
print(elapsed, file=sys.stderr)
sys.exit(result)
''')
        result = self.run_trim(settle=True, driver=driver)
        lines = result.stderr.splitlines()
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result, lines[:-1], float(lines[-1])

    def test_locked_helper_refuses_remaining_outputs(self):
        paths = [self.output(name) for name in ('node_modules', 'pkg/dist')]
        # Gone at the next lock. Continuing would incorrectly trim the second output.
        result, errors, elapsed = self.timed_helper(arrival=1, duration=2)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(all((path / 'output').is_file() for path in paths),
                        'locked refusal lost an output')
        self.assertEqual(elapsed, 1)
        reason = 'in use: process working directory inside worktree (pid 42) helper'
        self.assertEqual(errors, [f'REFUSED\t{self.tree}\t{reason}'])
        row, = self.rows()
        self.assertEqual(row[:3], [str(self.tree), '', ''])
        self.assertEqual(row[-1], f'REFUSED worktree: {reason}')

    def test_two_second_helper_clears_at_entry(self):
        path = self.output()
        result, errors, elapsed = self.timed_helper(arrival=0, duration=2)
        self.assertEqual(result.returncode, 0, 'entry helper should clear')
        self.assertEqual(errors, [])
        self.assertGreaterEqual(elapsed, 2)
        self.assertLess(elapsed, 2.16)
        self.assertFalse(path.exists())

    def test_entry_helper_waits_ten_seconds(self):
        path = self.output()
        result, errors, elapsed = self.timed_helper(arrival=0, duration=12)
        self.assertEqual(elapsed, 10, 'entry wait budget')
        self.assertEqual(result.returncode, 1)
        self.assertIn('(pid 42) helper', errors[0])
        self.assertTrue(path.exists())

    def test_two_second_helper_times_out_under_lock(self):
        path = self.output()
        result, errors, elapsed = self.timed_helper(arrival=1, duration=2)
        self.assertEqual(elapsed, 1, 'locked wait budget')
        self.assertEqual(result.returncode, 1)
        self.assertIn('(pid 42) helper', errors[0])
        self.assertTrue(path.exists())

    def terminal_trim(self, kind):
        path = self.output()
        self.t3_threads(('fixture', str(self.tree), 'settled', 'now', None))
        env = {'PATH': str(self.bin) + os.pathsep + os.environ['PATH'],
               'HOME': str(self.base), 'T3CODE_HOME': str(self.t3_home)}
        if kind != 'manual':
            env['T3CODE_WORKTREE_PATH'] = str(self.tree)
        if kind == 'mismatch':
            env['T3CODE_WORKTREE_PATH'] = str(self.main)

        # A fresh session acquires the slave as controlling terminal. Keep
        # stdout and stderr on pipes so the test can inspect the real CLI.
        def terminal():
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            return slave

        attach = [sys.executable, '-c', '''
import fcntl, os, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
os.execvp(sys.argv[1], sys.argv[1:])
''']
        helper = self.base / 'helper'
        if kind == 'other':
            child = subprocess.Popen([*attach, 'sleep', '60'], stdin=terminal(), cwd=self.tree,
                                     start_new_session=True, env=env)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            helper.write_text(str(child.pid))
        elif kind == 'orphan':
            result = subprocess.run(['/bin/sh', '-c', 'sleep 60 >/dev/null 2>&1 & echo $!'],
                                    start_new_session=True, stdin=subprocess.DEVNULL, cwd=self.tree,
                                    check=True, capture_output=True, text=True, env=env)
            helper.write_text(result.stdout.strip())
            self.addCleanup(os.kill, int(result.stdout), signal.SIGTERM)

        # End the short helper only after real lsof has observed its cwd.
        # Count scans to distinguish immediate refusals from retrying everyone.
        scans = self.base / 'scans'
        if kind.startswith('late-'):
            # Model a helper born after ps but before lsof. Only the first
            # snapshot omits its PID. Subsequent snapshots are unmodified.
            ps = self.bin / 'ps'
            real_ps = shlex.quote(shutil.which('ps'))
            ps.write_text(f'''#!/bin/sh
if [ -f {shlex.quote(str(scans))} ]; then exec {real_ps} "$@"; fi
{real_ps} "$@" | awk -v omit="$(cat {shlex.quote(str(helper))})" '$1 != omit'
''')
            ps.chmod(0o755)
        short = kind in ('short', 'late-short')
        self.lsof(f'''
{shlex.quote(shutil.which("lsof"))} "$@"
rc=$?
if [ "$3" = cwd ]; then
    if [ "{short}" = True ] && [ ! -f {shlex.quote(str(scans))} ]; then
        kill "$(cat {shlex.quote(str(helper))})" || exit 2
    fi
    echo scan >> {shlex.quote(str(scans))}
fi
exit "$rc"''')
        shell = '''
if [ ! -f "$1" ]; then
    sleep 60 &
    sibling=$!
    echo "$sibling" > "$1"
fi
shift
( cd "$1" && shift && exec "$@" )
rc=$?
if [ -n "$sibling" ]; then
    kill "$sibling" 2>/dev/null || :
    wait "$sibling" 2>/dev/null || :
fi
exit "$rc"'''
        launcher = [] if kind == 'headless' else attach
        result = subprocess.run([*launcher, '/bin/sh', '-c', shell, 'sh', str(helper), str(self.main),
                                 sys.executable, str(SCRIPT), str(self.tree)],
                                stdin=terminal() if launcher else subprocess.DEVNULL,
                                start_new_session=True, cwd=self.tree, env=env, timeout=45,
                                capture_output=True, text=True)
        if short:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(path.exists())
            self.assertGreaterEqual(len(scans.read_text().splitlines()), 3)
        else:
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertTrue(path.exists())
            named = f'(pid {helper.read_text().strip()}) sleep'
            self.assertIn(named, result.stderr)
            self.assertEqual(self.rows()[-1][0], str(self.tree))
            self.assertIn(named, self.rows()[-1][-1])
            self.assertEqual(len(scans.read_text().splitlines()) > 1, kind in ('stays', 'late-stays'))

    def test_terminal_late_helper_finishes(self):
        self.terminal_trim('late-short')

    def test_terminal_late_helper_stays(self):
        self.terminal_trim('late-stays')

    def test_terminal_helper_finishes(self):
        self.terminal_trim('short')

    def test_terminal_helper_stays(self):
        self.terminal_trim('stays')

    def test_terminal_other_shell(self):
        self.terminal_trim('other')

    def test_terminal_orphan(self):
        self.terminal_trim('orphan')

    def test_terminal_manual(self):
        self.terminal_trim('manual')

    def test_terminal_mismatched_tree(self):
        self.terminal_trim('mismatch')

    def test_terminal_missing_on_both_sides(self):
        self.terminal_trim('headless')

    def test_missing_lsof_refuses(self):
        path = self.output()
        (self.bin / 'lsof').unlink()
        for tool in ('git', 'ps'):
            (self.bin / tool).symlink_to(shutil.which(tool))
        with patch.dict(os.environ, PATH=str(self.bin)):
            result = self.run_trim('--dry-run')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f'REFUSED\t{self.tree}\t', result.stderr)
        self.assertIn('lsof', result.stderr)
        self.assertNotIn(str(path), result.stdout)

    def test_lsof_cwd_errors_refuse(self):
        path = self.output()
        for body in ('case "$*" in *cwd*) echo warn >&2; exit 0;; esac; exit 1',
                     'case "$*" in *cwd*) exit 2;; esac; exit 1'):
            with self.subTest(body=body):
                self.lsof(body)
                result = self.run_trim()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('cannot list process working directories', result.stderr)
                self.assertTrue(path.exists())
        self.assertIn('(exit 2: no message)', result.stderr)

    def first_cwd_scan(self, answer):
        """Only the first scan gives this answer. The folder must go all the same."""
        path = self.output()
        once = self.base / 'once'
        self.lsof(f'case "$*" in *cwd*) [ -f "{once}" ] || {{ : > "{once}"; {answer}; }};; esac; exit 1')
        result = self.run_trim()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(once.exists())
        self.assertFalse(path.exists())

    def test_one_failed_cwd_scan_is_repeated(self):
        self.first_cwd_scan('exit 2')

    def test_one_cwd_scan_warning_is_repeated(self):
        self.first_cwd_scan('echo warn >&2; exit 0')

    def test_unsettled_thread_bound_refuses_and_settled_one_is_trigger(self):
        path = self.output()
        self.t3_threads(
            ('thread:settling', str(self.tree), 'settled', '2026-12-11T10:00:00Z', None),
            ('thread:older', str(self.tree / 'pkg'), 'settled', '2026-12-10T10:00:00Z', None),
            ('thread:live-child', str(self.tree).upper() + '/', None, None, None),
            ('thread:elsewhere', str(self.base / 'other'), None, None, None),
        )
        result = self.run_trim(settle=True)
        self.assertEqual(result.returncode, 4, result.stderr)  # 4: refused over T3 bindings
        self.assertIn('in use: unsettled T3 thread bound to worktree (thread:live-child)', result.stderr)
        self.assertTrue(path.exists())
        _, _, _, who, outcome = self.rows()[-1]
        self.assertEqual(who, 't3-settle thread=thread:settling (the one settled thread bound by T3CODE_WORKTREE_PATH)')
        self.assertTrue(outcome.startswith('REFUSED worktree: in use: unsettled T3 thread'), outcome)

    def test_settled_and_deleted_bindings_allow_trim(self):
        path = self.output()
        self.t3_threads(
            ('thread:settling', str(self.tree), 'settled', '2026-12-11T10:00:00Z', None),
            ('thread:deleted', str(self.tree), None, None, '2026-12-11T09:00:00Z'),
        )
        result = self.run_trim(settle=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())
        self.assertEqual(self.rows()[-1][3:], ['t3-settle thread=thread:settling (the one settled thread bound by T3CODE_WORKTREE_PATH)', 'TRIMMED'])

    def bindings(self):
        """lib/t3-bindings.py, reading this test's fixture database."""
        import importlib.util
        spec = importlib.util.spec_from_file_location('t3_bindings', SCRIPT.parent / 'lib/t3-bindings.py')
        module = importlib.util.module_from_spec(spec)
        previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous
        module.state =lambda: self.t3_home / 'userdata' / 'statev2.sqlite'
        return module

    def test_bindings_match_written_form_or_realpath(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.tree, target_is_directory=True)
        self.t3_threads(
            ('thread:alias', str(alias), None, None, None),
            ('thread:alias-missing', str(alias / 'not-yet'), 'settled', None, None),
            ('thread:gone', str(self.tree / 'deleted-dir'), 'settled', None, None),
            ('thread:elsewhere', str(self.base / 'tree-other'), None, None, None),
            ('thread:prefix', str(self.tree) + '-sibling', None, None, None),
        )
        bindings = self.bindings()
        found = {t['id'] for t in bindings.threads(self.tree)}
        self.assertEqual(found, {'thread:alias', 'thread:alias-missing', 'thread:gone'})
        # The root given through the alias matches the same threads.
        self.assertEqual({t['id'] for t in bindings.threads(alias)}, found)

    def lineage_threads(self, *rows):
        """Fixture rows of (thread id, worktree path, settled, lineage dict or None)."""
        self.t3_threads()
        connection = sqlite3.connect(self.t3_home / 'userdata' / 'statev2.sqlite')
        for thread, path, settled, lineage in rows:
            payload = {'worktreePath': path, 'settledOverride': 'settled' if settled else None,
                       'settledAt': '2026-12-11T10:00:00Z' if settled else None}
            if lineage is not None:
                payload['lineage'] = lineage
            connection.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, NULL, NULL, ?)',
                               (thread, json.dumps(payload)))
        connection.commit()
        connection.close()

    def test_settlers_own_settled_subagent_and_side_chat_chain_is_the_settler(self):
        # T3 storageCleanup.ts:245-271 (worktreeOwner) counts a parent and its complete
        # subagent / side-chat chain on one worktree as ONE owner and can remove the
        # worktree after the settle script returns, so that chain must not block filing.
        # T3 groups those threads by real path (storageCleanup.ts:1496-1508, :1561-1565),
        # so a chain member bound through a symlinked alias is still the settler (#1522).
        # A child sharing the parent's path is never the settler (ThreadSettlementService.ts:810-816).
        tree, root = str(self.tree), 'thread:parent'
        def link(parent, **extra):
            return {'parentThreadId': parent, 'rootThreadId': root, 'relationshipToParent': None, **extra}
        alias = self.base / 'alias'
        alias.symlink_to(self.tree, target_is_directory=True)
        self.lineage_threads(
            ('thread:parent', tree, True, {'parentThreadId': None, 'rootThreadId': root, 'relationshipToParent': None}),
            ('thread:sub', tree, True, link('thread:parent', relationshipToParent='subagent')),
            ('thread:side', tree, True, link('thread:parent', sideChat=True)),
            ('thread:grandchild', tree, True, link('thread:sub', relationshipToParent='subagent')),
            ('thread:alias-sub', str(alias), True, link('thread:parent', relationshipToParent='subagent')),
            ('thread:alias-side', str(alias) + '/', True, link('thread:alias-sub', sideChat=True)),
            # Each of these stays another thread, so the settle refuses (orc's contract).
            ('thread:fork', tree, True, link('thread:parent', relationshipToParent='fork')),
            ('thread:under-fork', tree, True, link('thread:fork', relationshipToParent='subagent')),
            ('thread:running', tree, False, link('thread:parent', relationshipToParent='subagent')),
            ('thread:alias-running', str(alias), False, link('thread:parent', relationshipToParent='subagent')),
            ('thread:alias-fork', str(alias), True, link('thread:parent', relationshipToParent='fork')),
            # A subdirectory is another T3 group: T3 keeps the worktree for it (:1645-1654).
            ('thread:subdir-sub', tree + '/pkg', True, link('thread:parent', relationshipToParent='subagent')),
            ('thread:alias-subdir-sub', str(alias / 'pkg'), True, link('thread:parent', relationshipToParent='subagent')),
            ('thread:other-root', tree, True, {**link('thread:parent', relationshipToParent='subagent'),
                                               'rootThreadId': 'thread:elsewhere'}),
            ('thread:sibling', tree + '/', True, None),
            ('thread:alias-sibling', str(alias), True, None),
        )
        self.assertEqual(self.bindings().others(self.tree, tree), (
            'thread:parent',
            ['thread:alias-fork', 'thread:alias-running', 'thread:alias-sibling', 'thread:alias-subdir-sub',
             'thread:fork', 'thread:other-root', 'thread:running', 'thread:sibling', 'thread:subdir-sub',
             'thread:under-fork'],
            None))

    def test_aliased_parent_owns_the_settling_child_on_the_real_path(self):
        # Review round 1, defect 1. A settled parent stores an alias, its settled subagent the
        # real path. T3 runs the child's settle script (the parent's written path differs,
        # ThreadSettlementService.ts:810-816) and worktreeOwner returns the parent for the
        # real-path group (storageCleanup.ts:245-271, :1561-1565), so T3 can remove the worktree:
        # the child's settle must file it, whichever thread is settling.
        tree, root = str(self.tree), 'thread:parent'
        alias = self.base / 'alias'
        alias.symlink_to(self.tree, target_is_directory=True)
        self.lineage_threads(
            ('thread:parent', str(alias), True, {'parentThreadId': None, 'rootThreadId': root}),
            ('thread:child', tree, True, {'parentThreadId': 'thread:parent', 'rootThreadId': root,
                                         'relationshipToParent': 'subagent'}),
        )
        self.assertEqual(self.bindings().others(self.tree, tree), ('thread:child', [], None))

    def test_alias_linked_parent_cycle_has_no_owner_and_refuses(self):
        # Review round 1, defect 2. P (real path) and C (alias) are each other's subagent parent.
        # T3's worktreeOwner finds no top, so it keeps the worktree as shared
        # (storageCleanup.ts:250-251, :1653-1654); the settle must refuse and name C.
        tree, root = str(self.tree), 'thread:parent'
        alias = self.base / 'alias'
        alias.symlink_to(self.tree, target_is_directory=True)
        self.lineage_threads(
            ('thread:parent', tree, True, {'parentThreadId': 'thread:child', 'rootThreadId': root,
                                           'relationshipToParent': 'subagent'}),
            ('thread:child', str(alias), True, {'parentThreadId': 'thread:parent', 'rootThreadId': root,
                                                'relationshipToParent': 'subagent'}),
        )
        self.assertEqual(self.bindings().others(self.tree, tree), ('thread:parent', ['thread:child'], None))

    def test_each_owner_control_refuses_alone(self):
        # Every case shares the settled pair parent -> sub, adds one thread, and must refuse naming
        # exactly that thread: one control per case, so no other control's refusal hides it.
        tree, root = str(self.tree), 'thread:parent'
        alias = self.base / 'alias'
        alias.symlink_to(self.tree, target_is_directory=True)
        alias2 = self.base / 'alias2'
        alias2.symlink_to(alias, target_is_directory=True)
        def link(parent, relationship='subagent', **extra):
            return {'parentThreadId': parent, 'rootThreadId': root, 'relationshipToParent': relationship, **extra}
        base = [('thread:parent', tree, True, {'parentThreadId': None, 'rootThreadId': root}),
                ('thread:sub', str(alias), True, link('thread:parent'))]
        cases = {
            'fork': [('thread:x', str(alias), True, link('thread:parent', 'fork'))],
            'unsettled child': [('thread:x', str(alias2), False, link('thread:sub'))],
            'unrelated': [('thread:x', str(alias2), True, None)],
            'other root': [('thread:x', str(alias), True, {**link('thread:sub'), 'rootThreadId': 'thread:elsewhere'})],
            'missing parent': [('thread:x', str(alias), True, link('thread:never-existed'))],
            'subdirectory': [('thread:x', str(alias / 'pkg'), True, link('thread:parent'))],
            'missing subdirectory': [('thread:x', tree + '/gone', True, link('thread:sub'))],
            # Neither T3 (Node realpath, pathKey folds case only on Windows) nor this folds case.
            'case-only spelling': [('thread:x', str(self.base / 'TREE'), True, link('thread:parent'))],
            # Two threads below an unsettled one: the settled grandchild is named too.
            'under unsettled': [('thread:x', tree, False, link('thread:sub')),
                                ('thread:y', str(alias2), True, link('thread:x'))],
            # A cycle below a unique top: T3's seen set returns no owner.
            'cycle below top': [('thread:x', str(alias), True, link('thread:y')),
                                ('thread:y', str(alias2), True, link('thread:x'))],
        }
        expected = {'under unsettled': ['thread:x', 'thread:y'], 'cycle below top': ['thread:x', 'thread:y']}
        for name, extra in cases.items():
            with self.subTest(name):
                self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink(missing_ok=True)
                self.lineage_threads(*base, *extra)
                self.assertEqual(self.bindings().others(self.tree, tree),
                                 ('thread:parent', expected.get(name, ['thread:x']), None))
        # Alias-to-alias grandchildren are the settler's chain, settling from any spelling.
        self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink()
        self.lineage_threads(*base, ('thread:grandchild', str(alias2), True, link('thread:sub')))
        bindings = self.bindings()
        self.assertEqual(bindings.others(self.tree, tree), ('thread:parent', [], None))
        self.assertEqual(bindings.others(self.tree, str(alias2)), ('thread:grandchild', [], None))
        self.assertEqual(bindings.others(self.tree, str(alias)), ('thread:sub', [], None))
        # A settler linked as a fork to the group's top is not the owner's chain: T3 has no owner.
        self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink()
        self.lineage_threads(('thread:parent', str(alias), True, {'parentThreadId': None, 'rootThreadId': root}),
                             ('thread:fork', tree, True, link('thread:parent', 'fork')))
        self.assertEqual(self.bindings().others(self.tree, tree), ('thread:fork', ['thread:parent'], None))

    def test_missing_worktree_groups_by_written_path_like_t3(self):
        # T3's owner key falls back to the resolved path when realpath fails (storageCleanup.ts:1504);
        # an alias to a missing worktree is then another key, so it is another thread.
        gone = self.base / 'gone'
        alias = self.base / 'gone-alias'
        alias.symlink_to(gone, target_is_directory=True)
        self.lineage_threads(
            ('thread:parent', str(gone), True, {'parentThreadId': None, 'rootThreadId': 'thread:parent'}),
            ('thread:sub', str(alias), True, {'parentThreadId': 'thread:parent', 'rootThreadId': 'thread:parent',
                                              'relationshipToParent': 'subagent'}),
            ('thread:same', str(gone), True, {'parentThreadId': 'thread:parent', 'rootThreadId': 'thread:parent',
                                              'relationshipToParent': 'subagent'}),
        )
        self.assertEqual(self.bindings().others(gone, str(gone)), ('thread:parent', ['thread:sub'], None))

    def deleted_threads(self, *rows):
        """Add deleted fixture rows of (thread id, worktree path, lineage dict) to the database."""
        connection = sqlite3.connect(self.t3_home / 'userdata' / 'statev2.sqlite')
        for thread, path, lineage in rows:
            payload = json.dumps({'worktreePath': path, 'settledOverride': None, 'settledAt': None,
                                  'lineage': lineage}) if path is not None else '{broken'
            connection.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?, '2026-12-11T09:00:00Z', NULL, ?)",
                               (thread, payload))
        connection.commit()
        connection.close()

    def test_deleted_parents_are_read_like_t3_getthread(self):
        # T3's getThread reads a row whatever its deleted_at (ProjectionStore.ts:7251-7268), and
        # the settle script is skipped for a child whose parent, deleted or not, has the child's
        # exact worktreePath (ThreadSettlementService.ts:810-816). #1521.
        tree, root = str(self.tree), 'thread:parent'
        def link(parent, relationship='subagent'):
            return {'parentThreadId': parent, 'rootThreadId': root, 'relationshipToParent': relationship}
        self.lineage_threads(
            ('thread:parent', tree, True, {'parentThreadId': None, 'rootThreadId': root}),
            # Under a deleted intermediate parent on the same path: T3 never runs its script.
            ('thread:grandchild', tree, True, link('thread:deleted-mid')),
        )
        self.deleted_threads(('thread:deleted-mid', tree, link('thread:parent')))
        bindings = self.bindings()
        bound = bindings.threads(self.tree)
        self.assertEqual([t['id'] for t in bindings.settling(bound, tree)], ['thread:parent'])
        # The grandchild is not the settler's chain in T3 either: its parent is not in the
        # live group, so T3 sees two tops and keeps the worktree as shared (storageCleanup.ts:250-251, :1653-1654).
        self.assertEqual(bindings.others(self.tree, tree), ('thread:parent', ['thread:grandchild'], None))

        # A deleted parent on another path does not skip the child's script.
        self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink()
        self.lineage_threads(('thread:child', tree, True, link('thread:deleted-elsewhere')))
        self.deleted_threads(('thread:deleted-elsewhere', str(self.base / 'elsewhere'), {'parentThreadId': None}))
        self.assertEqual(self.bindings().others(self.tree, tree), ('thread:child', [], None))

        # An unreadable deleted parent fails T3's getThread, so its binding is unknown: refuse and name it.
        self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink()
        self.lineage_threads(('thread:child', tree, True, link('thread:deleted-broken')))
        self.deleted_threads(('thread:deleted-broken', None, None), ('thread:deleted-unrelated', None, None))
        bindings = self.bindings()
        with self.assertRaises(bindings.Unreadable) as raised:
            bindings.threads(self.tree)
        self.assertEqual(str(raised.exception), 'unreadable T3 thread record (thread:deleted-broken)')

    def test_settle_with_only_its_own_settled_subagent_child_trims(self):
        path = self.output()
        tree = str(self.tree)
        self.lineage_threads(
            ('thread:parent', tree, True, {'parentThreadId': None, 'rootThreadId': 'thread:parent'}),
            ('thread:sub', tree, True, {'parentThreadId': 'thread:parent', 'rootThreadId': 'thread:parent',
                                        'relationshipToParent': 'subagent'}),
        )
        result = self.run_trim('--settle-check', settle=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_trim(settle=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())
        self.assertEqual(self.rows()[-1][3:], ['t3-settle thread=thread:parent (the one settled thread bound by T3CODE_WORKTREE_PATH)', 'TRIMMED'])

    def test_unreadable_thread_records_refuse_and_name_their_ids(self):
        # A non-deleted record whose binding cannot be read is unknown, never "not bound".
        path = self.output()
        tree = str(self.tree)
        broken = {
            'thread:not-json': '{broken',
            'thread:no-path-key': json.dumps({'worktree_path': tree, 'settledOverride': 'settled'}),
            'thread:path-not-text': json.dumps({'worktreePath': 7}),
            'thread:lineage-not-object': json.dumps({'worktreePath': None, 'lineage': 'thread:x'}),
            'thread:side-not-bool': json.dumps({'worktreePath': None, 'lineage': {'sideChat': 'yes'}}),
        }
        for thread, payload in broken.items():
            with self.subTest(thread=thread):
                self.t3_home.joinpath('userdata', 'statev2.sqlite').unlink(missing_ok=True)
                self.t3_threads(('thread:settling', tree, 'settled', '2026-12-11T10:00:00Z', None))
                connection = sqlite3.connect(self.t3_home / 'userdata' / 'statev2.sqlite')
                connection.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, NULL, NULL, ?)',
                                   (thread, payload))
                # A deleted row is never a binding, so its record is not read.
                connection.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('thread:gone', 'x', NULL, '{')")
                connection.commit()
                connection.close()
                bindings = self.bindings()
                with self.assertRaises(bindings.Unreadable) as raised:
                    bindings.threads(self.tree)
                self.assertEqual(str(raised.exception), f'unreadable T3 thread record ({thread})')
                reason = f'cannot read T3 thread bindings: unreadable T3 thread record ({thread})'
                result = self.run_trim('--settle-check', settle=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'REFUSED\t{self.tree}\t{reason}', result.stderr)
                self.assertEqual(self.rows()[-1][3:], [f't3-settle thread=unknown (T3 state unreadable: unreadable T3 thread record ({thread}))',
                                                       f'REFUSED worktree: {reason}'])
                # A manual run (say, after T3 renames a payload key) refuses the same way.
                result = self.run_trim()
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertEqual(self.rows()[-1][4], f'REFUSED worktree: {reason}')
                self.assertTrue(path.exists())

    def counted_run(self, *args):
        """run_trim, printing how many times trim-builds opened the T3 database."""
        driver = self.base / 'count-connects.py'
        driver.write_text('import atexit, runpy, sqlite3, sys\n'
                          'opened = []\n'
                          'original = sqlite3.connect\n'
                          'def connect(*a, **k):\n'
                          '    opened.append(1)\n'
                          '    return original(*a, **k)\n'
                          'sqlite3.connect = connect\n'
                          'atexit.register(lambda: print(f"T3-OPENS={len(opened)}", file=sys.stderr))\n'
                          'sys.argv = sys.argv[1:]\n'
                          'runpy.run_path(sys.argv[0], run_name="__main__")\n')
        return self.run_trim(*args, settle=True, wrapper=None, driver=driver)

    def test_each_check_reads_t3_state_once(self):
        # Each read can wait 10 s on a locked database: the pre-checks share one
        # read; only the repeat under the receipt lock reads again.
        self.output()
        self.t3_threads(('thread:settling', str(self.tree), 'settled', '2026-12-11T10:00:00Z', None))
        result = self.counted_run('--settle-check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('T3-OPENS=1', result.stderr)
        result = self.counted_run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('T3-OPENS=2', result.stderr)

    def test_settle_check_refuses_other_bindings_without_trimming(self):
        path = self.output()
        self.t3_threads(('thread:settling', str(self.tree), 'settled', '2026-12-11T10:00:00Z', None))
        result = self.run_trim('--settle-check', settle=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.main / 'docs.local/trim-builds').exists())  # a pass writes no row
        # A manual run has no settling thread: every bound thread is another one.
        result = self.run_trim('--settle-check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f'REFUSED\t{self.tree}\tanother T3 thread is bound to worktree (thread:settling)', result.stderr)
        self.assertEqual(self.rows()[-1][4], 'REFUSED worktree: another T3 thread is bound to worktree (thread:settling)')
        self.assertTrue(path.exists())

    def test_unreadable_or_missing_t3_state_under_settle_refuses(self):
        path = self.output()
        result = self.run_trim(settle=True)
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn('T3 settle run but no T3 state', result.stderr)
        self.t3_threads(schema=False)
        result = self.run_trim()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn('cannot read T3 thread bindings', result.stderr)
        self.assertTrue(path.exists())

    def test_every_run_leaves_a_receipt_row(self):
        result = self.run_trim()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rows()[-1][0], str(self.tree))
        self.assertEqual(self.rows()[-1][4], 'NOTHING: no build output found')
        path = self.output()
        self.git(self.tree, 'add', '-f', str(path / 'output'))
        self.assertEqual(self.run_trim().returncode, 1)
        self.assertEqual(self.rows()[-1][0], str(path))
        self.assertEqual(self.rows()[-1][4], 'REFUSED: candidate contains tracked files')

    def test_main_refused(self):
        path = self.main / 'node_modules'
        path.mkdir()
        self.assertNotEqual(self.run_trim(root=self.main).returncode, 0)
        self.assertTrue(path.exists())

    def test_symlink_escape_refused(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (self.tree / 'node_modules').symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertTrue(outside.exists())

    def test_tracked_refused(self):
        path = self.output()
        self.git(self.tree, 'add', '-f', str(path / 'output'))
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertTrue(path.exists())

    def test_busy_and_lsof_errors_refused(self):
        for body in ('echo p123; exit 0', 'echo failure >&2; exit 1', 'exit 2'):
            self.lsof(body)
            path = self.tree / 'node_modules'
            path.mkdir(exist_ok=True)
            self.assertNotEqual(self.run_trim().returncode, 0)
            self.assertTrue(path.exists())

    def test_protected_subtrees_and_nested_notes(self):
        paths = [self.output(name) for name in ('.build.noindex/node_modules', 'docs.local/dist', '.build-custom/dist', 'node_modules/docs.local')]
        result = self.run_trim()
        self.assertNotEqual(result.returncode, 0)  # nested notes refuse the outer candidate
        self.assertTrue(all(path.exists() for path in paths))

    def test_nested_git_metadata_refused(self):
        path = self.output()
        (path / '.git').write_text('gitdir: elsewhere')
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertTrue(path.exists())

    def test_dry_run_no_mutations(self):
        path = self.output()
        result = self.run_trim('--dry-run')
        self.assertEqual(result.stdout.splitlines(), [
            'path\tbytes\treason',
            f'{path}\t{path.lstat().st_blocks * 512 + (path / "output").lstat().st_blocks * 512}\teligible: ignored allowlisted output; no tracked files or open descriptors',
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(path.exists())
        self.assertFalse((self.main / 'docs.local/trim-builds').exists())

    def test_receipt_symlink_refused(self):
        path = self.output()
        outside = self.base / 'outside'
        outside.mkdir()
        (self.main / 'docs.local').symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertTrue(path.exists())
        self.assertEqual(list(outside.iterdir()), [])

    def test_empty_run_fails_when_receipt_cannot_be_written(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (self.main / 'docs.local').symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])

    def test_unignored_and_nested_repository_kept(self):
        path = self.output()
        (self.tree / '.gitignore').write_text('')
        self.assertNotEqual(self.run_trim().returncode, 0)
        self.assertTrue(path.exists())
        nested = self.tree / 'vendor'
        nested.mkdir()
        self.git(nested, 'init', '-q')
        output = self.output('vendor/dist')
        self.run_trim()
        self.assertTrue(output.exists())

    def test_case_alias_tracked_file_refused(self):
        path = self.tree / 'dist'
        path.mkdir()
        (path / 'keep.txt').write_text('KEEP')
        (self.tree / '.gitignore').write_text('dist/\n')
        self.git(self.tree, 'config', 'core.ignorecase', 'true')
        # Exact APFS repro: physical dist/ but index spelling Dist/keep.txt.
        if (self.tree / 'Dist').exists():
            self.git(self.tree, 'add', '-f', 'Dist/keep.txt')
        else:
            blob = self.git(self.tree, 'hash-object', '-w', 'dist/keep.txt').stdout.decode().strip()
            self.git(self.tree, 'update-index', '--add', '--cacheinfo', '100644', blob, 'Dist/keep.txt')
        self.git(self.tree, 'commit', '-qm', 'keep case alias')
        self.assertIn(b'Dist/keep.txt', self.git(self.tree, 'ls-files').stdout)
        for args in [('--dry-run',), ()]:
            result = self.run_trim(*args)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('tracked files', result.stderr)
            self.assertEqual((path / 'keep.txt').read_text(), 'KEEP')

    def test_case_alias_untracked_exception_refused(self):
        path = self.output('dist')
        (self.tree / '.gitignore').write_text('dist/\n')
        # Nonignored case-variant subtree on case-sensitive hosts also has to be
        # matched by Git's icase pathspec (APFS aliases it to the same directory).
        alias = self.tree / 'Dist'
        if alias.exists():
            (self.tree / '.gitignore').write_text('dist/*\n!dist/keep.txt\n')
        else:
            alias.mkdir()
        (alias / 'keep.txt').write_text('KEEP')
        result = self.run_trim('--dry-run')
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('nonignored files', result.stderr)
        self.assertTrue(path.exists())

    def test_casefold_protected_roots(self):
        for name in ('.Build.noindex/node_modules', '.BUILD-custom/dist', 'Docs.Local/dist', 'pkg/.GIT/dist'):
            with self.subTest(name=name):
                path = self.output(name)
                result = self.run_trim('--dry-run')
                self.assertNotIn(str(path) + '\t', result.stdout)
                self.assertTrue(path.exists())

    def test_casefold_nested_protected_names(self):
        for name in ('Docs.Local', '.GIT', '.Build.noindex', '.BUILD-custom'):
            with self.subTest(name=name):
                path = self.output('pkg' + name + '/dist/' + name)
                result = self.run_trim('--dry-run')
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn('protected', result.stderr)
                self.assertIn(str(path.parent), result.stderr)
                self.assertTrue(path.exists())

    def test_internal_symlinks_unlinked_without_following(self):
        for name in ('node_modules', '.venv'):
            with self.subTest(name=name):
                path = self.output(name)
                outside = self.base / ('outside-' + name)
                outside.mkdir()
                (outside / 'keep').write_text('KEEP')
                bindir = path / '.bin'
                bindir.mkdir()
                (bindir / 'outside').symlink_to(outside, target_is_directory=True)
                (bindir / 'local').symlink_to(path / 'output')
                (bindir / 'dangling').symlink_to(path / 'absent')
                result = self.run_trim()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(path.exists())
                self.assertEqual((outside / 'keep').read_text(), 'KEEP')

    def test_symlink_parent_is_never_followed(self):
        real = self.tree / 'real'
        (real / 'dist').mkdir(parents=True)
        (real / 'dist/keep').write_text('KEEP')
        (self.tree / 'alias').symlink_to(real, target_is_directory=True)
        # Direct validation proves parent alias refusal; discovery must not
        # enter it either (use a nonignored real subtree so it is kept).
        import runpy
        module = runpy.run_path(str(SCRIPT))
        with self.assertRaises(ValueError):
            module['validate'](self.tree, self.tree / 'alias/dist')
        self.assertNotIn(self.tree / 'alias/dist', list(module['candidates'](self.tree)))
        self.assertEqual((real / 'dist/keep').read_text(), 'KEEP')

    def test_local_run_has_no_trim_hook(self):
        source = (SCRIPT.parent / 'ratchet/local-run.sh').read_text()
        self.assertNotIn('trim-builds', source)
        self.assertNotIn('--no-checkout', source)

    def test_allocated_bytes_exclude_external_hardlinks_and_symlink_targets(self):
        path = self.output()
        outside = self.base / 'large-outside'
        outside.write_bytes(b'x' * 65536)
        os.link(outside, path / 'shared')
        (path / 'outside-link').symlink_to(outside)
        expected = sum(entry.lstat().st_blocks * 512 for entry in (
            path, path / 'output', path / 'outside-link'))
        result = self.run_trim('--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(result.stdout.splitlines()[1].split('\t')[1]), expected)
        result = self.run_trim()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.exists())
        self.assertEqual(outside.read_bytes(), b'x' * 65536)
        row = (self.main / 'docs.local/trim-builds/receipts.tsv').read_text().splitlines()[0]
        self.assertEqual(int(row.split('\t')[1]), expected)

    def test_remove_is_rmtree_with_stop_callback(self):
        import runpy
        from unittest.mock import patch
        module = runpy.run_path(str(SCRIPT))
        path = self.output()
        for version, callback in (((3, 11), 'onerror'), ((3, 12), 'onexc')):
            with self.subTest(version=version), patch.object(sys, 'version_info', version), patch('shutil.rmtree') as remove, patch('subprocess.run', side_effect=AssertionError('no system Trash')):
                # Mock removal leaves the path: completion guard must refuse.
                with self.assertRaises(ValueError):
                    module['remove'](path)
                self.assertEqual(remove.call_count, 1)
                self.assertEqual(set(remove.call_args.kwargs), {callback})
                stop = remove.call_args.kwargs[callback]
                error = PermissionError('fixture failure')
                callback_error = error if callback == 'onexc' else (type(error), error, None)
                with self.assertRaises(PermissionError) as raised:
                    stop(None, str(path), callback_error)
                self.assertIs(raised.exception, error)

    def test_real_open_file(self):
        path = self.output()
        with (path / 'output').open():
            result = self.run_trim(real_lsof=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(path.exists())
        self.assertIn('busy', result.stderr)


if __name__ == '__main__':
    unittest.main()
