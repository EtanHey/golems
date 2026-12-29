"""Small live process tests; all fixtures stay in docs.local."""
import errno
import importlib.util
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', ROOT / 'scripts/hooks'))
sys.path.insert(0, str(HOOKS))
import heavy_watchdog as watchdog


class FakeTree:
    """A scanned job tree of the given PIDs."""
    def __init__(self, pids):
        from types import SimpleNamespace
        self.rows = {pid: SimpleNamespace(pid=pid, pgid=pid) for pid in pids}
    def scan(self, markers=True):
        return dict(self.rows)


def refuse_native_read(error):
    """Refuse the read this platform really uses: proc_pid_rusage on macOS, /proc/<pid>/statm on Linux."""
    from unittest.mock import patch
    if watchdog.sys.platform == 'darwin':
        return patch.object(watchdog, 'physical_footprint', side_effect=error)
    def refuse(path, *args, **kwargs):
        if str(path).endswith('/statm'): raise error
        return open(path, *args, **kwargs)
    return patch.object(watchdog, 'open', refuse, create=True)  # Shadows the builtin in that module only.


class WatchdogTests(unittest.TestCase):
    def test_memory_rows_ignores_continuation_lines(self):
        from unittest.mock import patch
        with patch.object(watchdog.sys, "platform", "linux"), patch.object(subprocess, "check_output", return_value="123 2048 /bin/python\ncontinued command text\n"):
            self.assertEqual(watchdog.memory_rows(), {123: (2048 * 1024, "/bin/python", "rss")})

    def test_session_join_regression(self):
        for isolated in (False, True):
            parent, child = socket.socketpair()
            parent.settimeout(15)
            child.settimeout(15)
            leader = os.fork()
            if leader == 0:
                parent.close()
                os.setsid() if isolated else os.setpgid(0, 0)
                child.sendall(b'1')
                try:
                    os._exit(0 if child.recv(1) == b'' else 1)
                except OSError:
                    os._exit(2)
            child.close()
            try:
                self.assertEqual(parent.recv(1), b'1')
                sibling = os.fork()
                if sibling == 0:
                    parent.close()
                    try:
                        os.setpgid(0, leader)
                        os._exit(1 if isolated else 0)
                    except OSError as error:
                        os._exit(0 if isolated and error.errno == errno.EPERM else 2)
                _, status = os.waitpid(sibling, 0)
            finally:
                parent.close()
                _, leader_status = os.waitpid(leader, 0)
            self.assertEqual(os.waitstatus_to_exitcode(leader_status), 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def run_case(self, source, expected, limit='.2', asked=False, absent=False, non_darwin=False):
        (ROOT / 'docs.local').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory:
            env = {**os.environ, 'HOME': directory}
            for key in list(env):
                if key.startswith('GOLEMS_HEAVY_'): del env[key]
            env['GOLEMS_HEAVY_SUITE_SLOTS'] = '1'
            helper_path = str(HOOKS/'heavy-suite.py')
            launcher = [sys.executable, helper_path]
            if non_darwin:
                # Change only the watchdog's platform view: native process identity stays Darwin.
                launcher = [sys.executable, '-c',
                    'import runpy,sys; from types import SimpleNamespace; '
                    f'sys.path.insert(0,{str(HOOKS)!r}); import heavy_watchdog as w; '
                    'w.sys=SimpleNamespace(platform="linux",stderr=sys.stderr); '
                    f'runpy.run_path({helper_path!r},run_name="__main__")']
            result = subprocess.run([*launcher,
                '--limit-gb',limit,'--kill-grace-seconds','.1','--min-free-gb','0',
                '--max-load','99999','--',sys.executable,'-c',source],env=env,
                text=True,capture_output=True,timeout=20)
            self.assertEqual(result.returncode,expected,result.stderr)
            self.assertIn('CLEANUP FAILED' if expected == 70 else 'SUITE DONE',result.stderr)
            if absent:
                self.assertFalse((Path(directory)/'survived').exists())
            if asked:
                self.assertFalse((Path(directory)/'survived').exists())
                self.assertEqual((Path(directory)/'signalled').read_text(), 'yes')
            if non_darwin:
                from unittest.mock import patch
                from types import SimpleNamespace
                with patch.object(watchdog, 'sys', SimpleNamespace(platform='linux')):
                    alarm = watchdog.log_path(directory)
            else:
                alarm = watchdog.log_path(directory)
            if expected in (125,126):
                self.assertTrue(alarm.is_file(), f'missing alarm log: {alarm}\n{result.stderr}')
            return result, alarm.read_text() if alarm.is_file() else ''

    def test_non_darwin_alarm_logs(self):
        _, log = self.run_case('import time; x=bytearray(260*1024*1024); time.sleep(10)',
            125, non_darwin=True)
        self.assertIn('MEMORY_LIMIT', log)
        self.assertIn('metric=rss', log)
        source = 'import os,time; from pathlib import Path\nif os.fork()==0:\n os.setsid()\n time.sleep(.4)\n x=bytearray(260*1024*1024)\n time.sleep(6)\n (Path.home()/"survived").write_text("yes")\n os._exit(0)\ntime.sleep(10)\n'
        _, log = self.run_case(source,126,absent=True,non_darwin=True)
        self.assertIn('ALARM escapee outside the job group', log)
        self.assertIn('metric=rss', log)

    def test_exit(self):
        result,_ = self.run_case('raise SystemExit(7)',7)
        self.assertIn('cleanup=ok',result.stderr)

    def test_allocator(self):
        sibling = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'])
        try:
            self.run_case('import time; x=bytearray(260*1024*1024); time.sleep(10)',125)
            self.assertIsNone(sibling.poll())
        finally:
            sibling.wait()
        result,log = self.run_case('import time; x=bytearray(260*1024*1024); time.sleep(10)',125)
        self.assertIn('MEMORY_LIMIT',log)
        self.assertIn('cleanup=ok',result.stderr)

    def test_escapee_is_asked_then_stopped(self):
        # It ignores the first signal (and notes it), so only the KILL after the grace ends it.
        source = '''import os,time,signal
from pathlib import Path
if os.fork()==0:
 os.setsid()
 signal.signal(signal.SIGTERM, lambda *_: (Path.home()/'signalled').write_text('yes'))
 time.sleep(.4)
 x=bytearray(260*1024*1024)
 end = time.monotonic() + 6
 while time.monotonic() < end: time.sleep(.1)
 (Path.home()/'survived').write_text('yes')
 os._exit(0)
time.sleep(10)
'''
        for launch in ('os.setsid()', 'os.setpgid(0, 0)'):
            result,log=self.run_case(source.replace('os.setsid()', launch),126,asked=True)
            self.assertIn('ALARM escapee outside the job group',log)
            self.assertIn('cleanup=ok',result.stderr)

    def test_term_releases_slot(self):
        import fcntl
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory:
            env = {k:v for k,v in os.environ.items() if not k.startswith('GOLEMS_HEAVY_')}
            env['HOME'] = directory
            process = subprocess.Popen([sys.executable,str(HOOKS/'heavy-suite.py'),
                '--limit-gb','8','--kill-grace-seconds','.1','--min-free-gb','0',
                '--max-load','99999','--',sys.executable,'-c','import time; time.sleep(10)'],
                env=env,stderr=subprocess.PIPE,text=True)
            try:
                for line in process.stderr:
                    if 'SUITE START' in line: break
                process.terminate()
                self.assertEqual(process.wait(timeout=10),143)
                slot=Path(directory)/'.local/state/golems/heavy-suite.slot0.lock'
                with slot.open('a+') as stream:
                    fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            finally:
                if process.poll() is None:
                    process.terminate(); process.wait(timeout=10)
                process.stderr.close()

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin native API')
    def test_darwin_live_footprint(self):
        from unittest.mock import patch
        child = subprocess.Popen([sys.executable, '-c',
            'import sys; x=bytearray(300*1024*1024); print("ready",flush=True); sys.stdin.read(1)'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            # A reading on macOS never starts a process.
            with patch.object(subprocess, 'run', side_effect=AssertionError('ps started')), \
                 patch.object(subprocess, 'check_output', side_effect=AssertionError('ps started')):
                total, rows = watchdog.measure(FakeTree([child.pid]))
            self.assertEqual(rows[0][3], 'phys_footprint')
            self.assertGreaterEqual(total, 280*1024*1024)
            self.assertIn('python', watchdog.process_name(child.pid).lower())
        finally:
            child.communicate('x', timeout=10)

    def test_refused_native_read_uses_one_ps_fallback(self):
        from unittest.mock import patch
        refused = PermissionError(errno.EPERM, 'native read refused')
        live = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read(1)'], stdin=subprocess.PIPE,
                                env={'PATH': os.defpath, 'LANG': 'C'})
        gone = subprocess.Popen([sys.executable, '-c', 'pass'], env={'PATH': os.defpath, 'LANG': 'C'}); gone.wait()
        try:
            with refuse_native_read(refused):
                size, metric = watchdog.read_memory(live.pid)
                self.assertEqual(metric, 'rss_fallback')
                self.assertGreater(size, 1024*1024)
                self.assertIsNone(watchdog.read_memory(gone.pid))  # ps has no row: it exited.
                with self.assertRaises(PermissionError):
                    watchdog.read_memory(live.pid, fallback_seconds=0)  # Budget spent: incomplete, not zero.
            # The fallback is slow too: a failed reading, not a zero, described without the command line.
            timeout = subprocess.TimeoutExpired(['ps', 'private-argument'], 2)
            with refuse_native_read(refused), \
                 patch.object(subprocess, 'run', side_effect=timeout):
                with self.assertRaises(watchdog.ReadingFailed) as failed:
                    watchdog.measure(FakeTree([live.pid]))
            self.assertEqual(failed.exception.total, 0)
            self.assertEqual(str(failed.exception), 'TimeoutExpired(timeout=2s)')
            self.assertNotIn('private-argument', watchdog.describe(failed.exception))
            # A ps that did not exit 0 with one clean number is never a reading for a LIVE PID: killed (jetsam),
            # failing with no row, failing WITH a number, or printing something else.
            for returncode, stdout, expected in ((-9, '', 'CalledProcessError(status=-9)'),
                    (1, '', 'CalledProcessError(status=1)'), (1, '12345\n', 'CalledProcessError(status=1)'),
                    (0, '12 34\n', 'ValueError()')):
                answer = subprocess.CompletedProcess(['ps'], returncode, stdout=stdout, stderr='')
                with refuse_native_read(refused), \
                     patch.object(subprocess, 'run', return_value=answer):
                    with self.assertRaises(watchdog.ReadingFailed) as failed:
                        watchdog.measure(FakeTree([live.pid]))
                self.assertEqual(str(failed.exception), expected)
        finally:
            live.communicate(b'x', timeout=10)

    def test_refused_fallbacks_share_one_time_budget(self):
        self.check_fallback_budget(pause=0, expected=[2, 1.1, .2])

    def test_pause_after_two_readings_leaves_no_time_for_another_fallback(self):
        self.check_fallback_budget(pause=.25, expected=[2, 1.1])

    def check_fallback_budget(self, pause, expected):
        from unittest.mock import patch
        # Six refused PIDs share two seconds. A pause after the second success can
        # consume the last 0.2 s before the next PID gets a turn.
        now = 0
        calls = []
        def slow_ps(argv, timeout, **kwargs):
            nonlocal now
            calls.append(timeout)
            now += min(.9, timeout)
            if timeout < .9:
                raise subprocess.TimeoutExpired(argv, timeout)
            if len(calls) == 2:
                now += pause
            return subprocess.CompletedProcess(argv, 0, stdout='9999999\n', stderr='')
        with refuse_native_read(PermissionError(errno.EPERM, 'refused')), \
             patch.object(watchdog.time, 'monotonic', side_effect=lambda: now), \
             patch.object(subprocess, 'run', side_effect=slow_ps):
            with self.assertRaises(watchdog.ReadingFailed) as failed:
                watchdog.measure(FakeTree(range(1001, 1007)))
        self.assertEqual(len(calls), len(expected))
        for actual, remaining in zip(calls, expected):
            self.assertAlmostEqual(actual, remaining)
        self.assertEqual(failed.exception.total, 2 * 9999999 * 1024)
        self.assertGreater(failed.exception.total, 8 * 1024**3)

    def test_exited_process_is_skipped_not_failed(self):
        gone = subprocess.Popen([sys.executable, '-c', 'pass'], env={'PATH': os.defpath, 'LANG': 'C'}); gone.wait()
        self.assertIsNone(watchdog.read_memory(gone.pid))
        total, rows = watchdog.measure(FakeTree([os.getpid(), gone.pid]))
        self.assertEqual([row.pid for row, *_ in rows], [os.getpid()])
        self.assertGreater(total, 0)

    def test_partial_reading_keeps_what_was_read(self):
        from unittest.mock import patch
        def reader(pid, *args, **kwargs):
            if pid == 1: raise PermissionError(errno.EPERM, 'refused')
            return (5, 'phys_footprint')
        with patch.object(watchdog, 'read_memory', side_effect=reader):
            with self.assertRaises(watchdog.ReadingFailed) as failed:
                watchdog.measure(FakeTree([1, 2, 3]))
        self.assertEqual(failed.exception.total, 10)
        self.assertEqual(str(failed.exception), 'PermissionError(errno=EPERM)')

    def test_reading_guard_rule(self):
        from unittest.mock import patch
        import io
        now = [0.0]
        stream = io.StringIO()
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
             patch.dict(os.environ, {'HOME': directory}), patch.object(sys, 'stderr', stream):
            guard = watchdog.ReadingGuard('fixture', clock=lambda: now[0])
            flake = OSError(errno.EIO, 'injected')
            # Event lines start no process (the host is read once, at the start): a slow sysctl must not
            # stall the loop or send a line to another log.
            with patch.object(subprocess, 'check_output', side_effect=AssertionError('process started')), \
                 patch.object(subprocess, 'run', side_effect=AssertionError('process started')):
                # Several failures fast: not yet the time window.
                for _ in range(5):
                    now[0] += 1
                    self.assertFalse(guard.failed(flake))
                # Long silence but one good reading reset the count.
                guard.good(); now[0] += 30
                self.assertFalse(guard.failed(flake))
                now[0] += 30
                self.assertFalse(guard.failed(flake))
                now[0] += 1
                self.assertTrue(guard.failed(flake))
            log = watchdog.log_path(directory).read_text()
        self.assertEqual((watchdog.FAILED_READINGS_TO_STOP, watchdog.SECONDS_WITHOUT_GOOD_READING_TO_STOP), (3, 10))
        self.assertIn('MEMORY_READING_RECOVERED after_failures=5', log)
        self.assertIn('failures=3 seconds_without_good=61.0 error=OSError(errno=EIO) STOP exit=70', log)
        self.assertEqual(log.count('\n'), 9)
        self.assertEqual(stream.getvalue().count('MEMORY_READING_'), 9)

    def test_reading_guard_does_not_flood(self):
        from unittest.mock import patch
        import io
        now = [0.0]
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
             patch.dict(os.environ, {'HOME': directory}), patch.object(sys, 'stderr', io.StringIO()):
            guard = watchdog.ReadingGuard('fixture', clock=lambda: now[0])
            for _ in range(500):  # Flapping for a long run: fail, good, fail, good.
                now[0] += 2; guard.failed(OSError('flake'))
                now[0] += 2; guard.good()
            for _ in range(3):
                now[0] += 5; stop = guard.failed(OSError('for good'))
            self.assertTrue(stop)
            lines = watchdog.log_path(directory).read_text().splitlines()
        self.assertEqual(len(lines), 20 + 2)  # 20 failure lines, the log-limit line, the stop line.
        self.assertIn('MEMORY_READING_LOG_LIMIT', lines[-2])
        self.assertIn('STOP exit=70', lines[-1])
        self.assertIn('suppressed_lines=982', lines[-1])

    def run_patched(self, patch_source, source, limit='.2', timeout=30, fake_ps=None, broken_stderr=False,
                    inspect=None):
        """Run heavy-suite.py with patches. fake_ps: a shell body for a `ps` first on PATH. broken_stderr: the
        reader of the wrapper's stderr is closed before it writes anything (EPIPE on every write)."""
        (ROOT / 'docs.local').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory:
            path = os.defpath
            if fake_ps is not None:
                bin_dir = Path(directory) / 'bin'; bin_dir.mkdir()
                (bin_dir / 'ps').write_text('#!/bin/sh\n' + fake_ps); (bin_dir / 'ps').chmod(0o755)
                path = f'{bin_dir}{os.pathsep}{path}'
            env = {'PATH': path, 'LANG': 'C', 'TMPDIR': directory, 'HOME': directory,
                   'GOLEMS_HEAVY_SUITE_SLOTS': '1'}
            helper = str(HOOKS/'heavy-suite.py')
            bootstrap = (f'import runpy,sys; sys.path.insert(0,{str(HOOKS)!r}); import heavy_watchdog as w\n'
                f'{patch_source}\nrunpy.run_path({helper!r},run_name="__main__")')
            command = [sys.executable, '-c', bootstrap, '--limit-gb', limit,
                '--kill-grace-seconds', '.1', '--min-free-gb', '0', '--max-load', '99999',
                '--', sys.executable, '-c', source]
            started = time.monotonic()
            if broken_stderr:
                child = subprocess.Popen(command, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                child.stderr.close()
                out, _ = child.communicate(timeout=timeout)
                result = subprocess.CompletedProcess(command, child.returncode, out, '')
            else:
                result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=timeout)
            alarm = watchdog.log_path(directory)
            extra = inspect(Path(directory)) if inspect else None
            log = alarm.read_text() if alarm.is_file() else ''
            return (result, log, time.monotonic() - started) + ((extra,) if inspect else ())

    def test_runaway_stopped_while_readings_flap(self):
        flaky = ('real = w.measure; calls = [0]\n'
            'def flaky(tree):\n'
            ' calls[0] += 1\n'
            ' if calls[0] % 2: raise w.ReadingFailed(OSError(5, "injected flake"))\n'
            ' return real(tree)\n'
            'w.measure = flaky')
        result, log, _ = self.run_patched(flaky, 'import time; x=bytearray(260*1024*1024); time.sleep(20)')
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('MEMORY_READING_FAILED failures=1', log)
        self.assertIn('OSError(errno=EIO)', log)
        self.assertIn('MEMORY_LIMIT', log)

    def test_runaway_stopped_when_another_process_is_unreadable(self):
        refuse_leader = ('import os\nreal = w.read_memory\n'
            'def refuse(pid, *args, **kwargs):\n'
            ' if os.getpgid(pid) == pid: raise PermissionError(1, "injected refusal")\n'
            ' return real(pid, *args, **kwargs)\n'
            'w.read_memory = refuse')
        result, log, elapsed = self.run_patched(refuse_leader, 'import time; x=bytearray(260*1024*1024); time.sleep(20)')
        # Bound to the event, not a clock: stopped by the limit on a partial reading, never by the unreadable window.
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('MEMORY_LIMIT', log)
        self.assertIn('reason=memory-limit', result.stderr)
        self.assertNotIn('STOP exit=70', log)
        # The partial reading's own failure is recorded as well, before the alarm.
        failed = log.index('MEMORY_READING_FAILED failures=1 ')
        self.assertIn('error=PermissionError(errno=EPERM)', log)
        self.assertLess(failed, log.index('MEMORY_LIMIT'))

    def test_slow_successful_ps_fallbacks_stay_inside_one_budget(self):
        # Once the job has six processes, every native read is refused and a slow (0.9 s) but successful ps
        # reports a huge RSS. One reading may spend only 2 s on ps, and its first rows over the limit stop the job.
        fake_ps = 'echo x >> "$HOME/ps-calls"\nsleep .9\necho 99999999\n'
        # The refusal is injected at the read this platform really uses (see refuse_native_read).
        refuse_late = ('from pathlib import Path\n'
            'darwin = w.sys.platform == "darwin"\n'
            'real = w.physical_footprint if darwin else open\n'
            'def refuse(target, *args, **kwargs):\n'
            ' if (darwin or str(target).endswith("/statm")) and (Path.home()/"six-up").exists():\n'
            '  raise PermissionError(1, "injected refusal")\n'
            ' return real(target, *args, **kwargs)\n'
            'setattr(w, "physical_footprint" if darwin else "open", refuse)')
        source = ('import subprocess,sys,time; from pathlib import Path\n'
            'kids=[subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]) for _ in range(4)]\n'
            'time.sleep(.5); (Path.home()/"six-up").touch(); time.sleep(30)')
        count = lambda home: len((home/'ps-calls').read_text().split()) if (home/'ps-calls').exists() else 0
        result, log, _, calls = self.run_patched(refuse_late, source, limit='8', fake_ps=fake_ps, inspect=count)
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('MEMORY_LIMIT', log)
        self.assertIn('metric=rss_fallback', log)
        self.assertGreaterEqual(calls, 2)
        self.assertLessEqual(calls, 3)  # Six refused processes, at most three ps starts inside the 2 s budget.

    def test_event_outputs_fail_independently(self):
        from unittest.mock import patch
        import io
        class Broken(io.StringIO):
            def write(self, text): raise BrokenPipeError(errno.EPIPE, 'broken')
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, patch.dict(os.environ, {'HOME': directory}):
            log = watchdog.log_path(directory)
            # stderr broken: nothing raises, the guard still decides, and the log line is written.
            with patch.object(sys, 'stderr', Broken()):
                guard = watchdog.ReadingGuard('fixture', clock=lambda: 0.0, log_file=log)
                self.assertFalse(guard.failed(OSError(errno.EIO, 'flake')))
            self.assertIn('MEMORY_READING_FAILED failures=1 ', log.read_text())
            # The log broken: nothing raises, and stderr still gets the line.
            stream = io.StringIO()
            with patch.object(sys, 'stderr', stream), patch.object(Path, 'open', side_effect=OSError(errno.ENOSPC, 'full')):
                watchdog.write_event('fixture', 'MEMORY_READING_FAILED probe', log)
            self.assertIn('MEMORY_READING_FAILED probe', stream.getvalue())
            self.assertIn('log_error=OSError(errno=ENOSPC)', stream.getvalue())

    def test_stderr_line_never_swallows_a_cancel(self):
        import signal
        from unittest.mock import patch
        import heavy_lane
        class Cancelling:
            def write(self, text): return len(text)
            def flush(self): signal.raise_signal(signal.SIGTERM)
        previous = signal.signal(signal.SIGTERM, heavy_lane.interrupted)
        try:
            with patch.object(sys, 'stderr', Cancelling()), self.assertRaises(heavy_lane.Cancelled) as caught:
                watchdog._stderr('fixture')
        finally:
            signal.signal(signal.SIGTERM, previous)
        self.assertEqual(caught.exception.signum, signal.SIGTERM)

    def test_broken_stderr_never_changes_a_result(self):
        # The reader of stderr is gone: every write to it fails (EPIPE). A healthy job with one failed reading
        # keeps its own exit code; a job stopped by the limit is still cleaned up and its log line written.
        flake_once = ('real = w.measure; calls = [0]\n'
            'def flaky(tree):\n'
            ' calls[0] += 1\n'
            ' if calls[0] == 1: raise w.ReadingFailed(OSError(5, "injected flake"))\n'
            ' return real(tree)\n'
            'w.measure = flaky')
        result, log, _ = self.run_patched(flake_once, 'import time; time.sleep(3); raise SystemExit(7)',
                                          limit='8', broken_stderr=True)
        self.assertEqual(result.returncode, 7)
        self.assertIn('MEMORY_READING_FAILED failures=1 ', log)
        self.assertIn('MEMORY_READING_RECOVERED after_failures=1', log)
        source = ('import os,subprocess,sys,time; from pathlib import Path\n'
            'kid=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])\n'
            '(Path.home()/"kid").write_text(str(kid.pid))\n'
            'x=bytearray(260*1024*1024); time.sleep(30)')
        kid = lambda home: int((home/'kid').read_text())
        result, log, _, pid = self.run_patched('', source, broken_stderr=True, inspect=kid)
        self.assertEqual(result.returncode, 125)
        self.assertIn('MEMORY_LIMIT', log)
        with self.assertRaises(ProcessLookupError):  # The job's child was signalled and is gone.
            for _ in range(100):
                os.kill(pid, 0); time.sleep(.05)

    def test_readings_failing_for_good_stop_after_window(self):
        import re
        unreadable = ('def unreadable(pid, *args, **kwargs): raise OSError(5, "injected unreadable")\n'
            'w.read_memory = unreadable')
        result, log, elapsed = self.run_patched(unreadable, 'import time; time.sleep(40)', limit='8', timeout=60)
        self.assertEqual(result.returncode, 70, result.stderr)
        self.assertGreaterEqual(elapsed, 10)  # The stated window, as a fixed number.
        self.assertIn('reason=memory-unreadable cleanup=ok', result.stderr)
        stop, = [line for line in log.splitlines() if 'STOP exit=70' in line]
        failures, unseen = re.search(r'failures=(\d+) seconds_without_good=([0-9.]+)', stop).groups()
        self.assertGreaterEqual(int(failures), 3)
        self.assertGreaterEqual(float(unseen), 10)
        self.assertIn('error=OSError(errno=EIO)', stop)
        self.assertIn('MEMORY_READING_FAILED failures=1 ', log)
        self.assertIn('STOP exit=70', result.stderr)

    def test_log_failure_preserves_alarm(self):
        from unittest.mock import patch
        import io
        stream = io.StringIO()
        with patch.object(Path, 'open', side_effect=OSError('denied')), patch.object(sys, 'stderr', stream):
            self.assertEqual(watchdog.log_limit('test', 1024**3, [], 123), 125)
        self.assertIn('MEMORY_LIMIT',stream.getvalue())
        self.assertIn('1.000GiB',stream.getvalue())
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
             patch.object(watchdog.sys, 'platform', 'linux'), patch.dict(os.environ, {'HOME':directory}):
            self.assertEqual(watchdog.log_limit('test', 1024**3, [], 123),125)
            self.assertTrue((Path(directory)/'.heavy-run.log').is_file())
            self.assertFalse((Path(directory)/'.m4-heavy.log').exists())

    def test_leader_dies_first_live(self):
        self.run_case('import os,signal,time; from pathlib import Path; '
            'os.kill(os.getppid(),signal.SIGKILL); time.sleep(2); '
            '(Path.home()/"survived").write_text("yes")',70,absent=True)

    def test_admission_refusals(self):
        import fcntl
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory:
            env = {k:v for k,v in os.environ.items() if not k.startswith('GOLEMS_HEAVY_')}
            env.update(HOME=directory, GOLEMS_HEAVY_SUITE_SLOTS='1')
            command = [sys.executable,str(HOOKS/'heavy-suite.py'),'--limit-gb','8',
                '--min-free-gb','0','--max-load','99999','--poll-seconds','.01',
                '--max-wait-seconds','.05','--',sys.executable,'-c','raise SystemExit(99)']
            result = subprocess.run(command,env={**env,'GOLEMS_HEAVY_FORCE':'1'},capture_output=True,text=True)
            self.assertEqual(result.returncode,75,result.stderr)
            slot=Path(directory)/'.local/state/golems/heavy-suite.slot0.lock'
            slot.parent.mkdir(parents=True)
            with slot.open('a+') as stream:
                fcntl.flock(stream,fcntl.LOCK_EX)
                result=subprocess.run(command,env=env,capture_output=True,text=True,timeout=5)
                self.assertEqual(result.returncode,75,result.stderr)
                self.assertIn('slot wait timed out',result.stderr)
            bad = Path(directory)/'not-a-directory'
            bad.write_text('fixture')
            result=subprocess.run(command,env={**env,'GOLEMS_HEAVY_LOCK':str(bad/'lock')},
                capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,75,result.stderr)
            self.assertIn('lock unavailable; refusing START',result.stderr)

    def test_unexpected_exception_cleans_group(self):
        from unittest.mock import patch
        import io
        spec = importlib.util.spec_from_file_location('watchdog_exception_suite', HOOKS/'heavy-suite.py')
        suite = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(suite)
        unavailable = suite.proc.ProcIdentityUnavailable('cannot enumerate PIDs')
        unavailable.__cause__ = OSError(errno.ENOMEM, 'native process inspection failed')
        # Error text can carry a private path: a synthetic marker as the filename, directly and as a cause.
        marker = 'SYNTHETIC-MARKER-7f3a'
        launch = OSError(errno.ENOENT, f'No such file {marker}', f'/{marker}/python')
        chained = suite.proc.ProcIdentityUnavailable(f'cannot inspect {marker}')
        chained.__cause__ = OSError(errno.EACCES, f'denied {marker}', f'/{marker}/proc')
        # A failed tree.scan is not a memory reading: it still stops the job, and says why.
        for injected, expected in ((TypeError(f'injected {marker}'), 'error=TypeError()'),
                (unavailable, 'error=ProcIdentityUnavailable(reason=other) from OSError(errno=ENOMEM)'),
                (launch, 'error=FileNotFoundError(errno=ENOENT)'),
                (chained, 'error=ProcIdentityUnavailable(reason=other) from PermissionError(errno=EACCES)')):
            stream = io.StringIO()
            with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
                 patch.dict(os.environ, {'HOME':directory}), patch.object(sys, 'stderr', stream), \
                 patch.object(watchdog, 'measure', side_effect=injected), \
                 patch.object(watchdog, 'cleanup_group', wraps=watchdog.cleanup_group) as cleanup:
                import signal
                previous = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
                try:
                    self.assertEqual(suite.run_command([sys.executable,'-c','import time; time.sleep(5)'],
                        grace=.05,limit_gb=8),70)
                    self.assertEqual(cleanup.call_count,1)
                    self.assertIsNotNone(cleanup.call_args.args[1].returncode)
                    self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
                finally:
                    signal.signal(signal.SIGCHLD, previous)
                log = watchdog.log_path(directory).read_text()
            self.assertIn(f'SUPERVISION_UNAVAILABLE exit=70 {expected}', log)
            self.assertIn(f'SUPERVISION_UNAVAILABLE exit=70 {expected}', stream.getvalue())
            self.assertNotIn(marker, log)
            self.assertNotIn(marker, stream.getvalue())
        # The alarm's own log_error says only the type and errno.
        stream = io.StringIO()
        with patch.object(Path, 'open', side_effect=OSError(errno.EACCES, 'denied', f'/{marker}/log')), \
             patch.object(sys, 'stderr', stream):
            watchdog.log_limit('test', 1024**3, [], 123)
        self.assertIn('log_error=PermissionError(errno=EACCES)', stream.getvalue())
        self.assertNotIn(marker, stream.getvalue())

    def test_partial_reading_over_limit_records_its_failure(self):
        from unittest.mock import patch
        import io
        spec = importlib.util.spec_from_file_location('watchdog_partial_suite', HOOKS/'heavy-suite.py')
        suite = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(suite)
        partial = watchdog.ReadingFailed(PermissionError(errno.EPERM, 'refused'), total=9 * 1024**3, rows=[])
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
             patch.dict(os.environ, {'HOME': directory}), patch.object(sys, 'stderr', io.StringIO()), \
             patch.object(watchdog, 'measure', side_effect=[partial]):
            import signal
            previous = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
            try:
                self.assertEqual(suite.run_command([sys.executable, '-c', 'import time; time.sleep(5)'],
                    grace=.05, limit_gb=8), 125)  # Stopped at once by the partial total, on the first reading.
            finally:
                signal.signal(signal.SIGCHLD, previous)
            lines = watchdog.log_path(directory).read_text().splitlines()
        self.assertIn('MEMORY_READING_FAILED failures=1 ', lines[0])
        self.assertIn('error=PermissionError(errno=EPERM)', lines[0])
        self.assertIn('MEMORY_LIMIT', lines[1])

    def test_partial_limit_wins_at_unreadable_deadline(self):
        from functools import partial
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('partial_limit_suite', HOOKS/'heavy-suite.py')
        suite = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(suite)
        now = 0

        def advance(delay):
            nonlocal now
            if delay == .02:  # Only a sampling tick advances the fixture clock.
                now += 5
            else:
                time.sleep(delay)  # Preserve process identity retries.

        def sample(tree):
            size = (9 if now >= 10 else 1) * 1024**3
            raise watchdog.ReadingFailed(OSError(), size, [(tree.leader, size, 'fixture', 'rss')])

        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory, \
             patch.dict(os.environ, {'HOME': directory, 'PATH': os.defpath}, clear=True), \
             patch.object(suite, 'time', wraps=time) as clock, patch.object(suite, 'runtime_wait', advance), \
             patch.object(watchdog, 'ReadingGuard', partial(watchdog.ReadingGuard, clock=lambda: now)), \
             patch.object(watchdog, 'measure', sample):
            clock.monotonic.side_effect = lambda: now
            self.assertEqual(suite.run_command([sys.executable, '-c', 'import time; time.sleep(60)'],
                                               grace=.05, limit_gb=8), 125)
            log = watchdog.log_path(directory).read_text()
        self.assertIn('MEMORY_READING_FAILED failures=3 seconds_without_good=10.0', log)
        self.assertIn('MEMORY_LIMIT', log)
        self.assertNotIn('STOP exit=70', log)

    def test_leader_reaped_after_signals(self):
        from unittest.mock import patch
        events=[]
        class Tree:
            leader=object()
            incomplete=set()
            signalled=[]
            def scan(self, **kw): return {}
            def strays(self): return {}
        class Child:
            pid=12345
            returncode=None
            def wait(self, **kwargs): events.append('wait')
        with patch.object(os,'killpg',side_effect=lambda p,s: events.append(s)), \
             patch.object(watchdog.time, 'sleep', side_effect=AssertionError('unnecessary grace')):
            self.assertEqual(watchdog.cleanup_group(Tree(),Child(),5),(True,[]))
        import signal
        self.assertEqual(events,[signal.SIGTERM,signal.SIGKILL,'wait'])

if __name__ == '__main__': unittest.main()
