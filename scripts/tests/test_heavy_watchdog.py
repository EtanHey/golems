"""Small live process tests; all fixtures stay in docs.local."""
import errno
import importlib.util
import os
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


class WatchdogTests(unittest.TestCase):
    def test_memory_rows_ignores_continuation_lines(self):
        from unittest.mock import patch
        with patch.object(watchdog.sys, "platform", "linux"), patch.object(subprocess, "check_output", return_value="123 2048 /bin/python\ncontinued command text\n"):
            self.assertEqual(watchdog.memory_rows(), {123: (2048 * 1024, "/bin/python", "rss")})

    def test_session_join_regression(self):
        for isolated in (False, True):
            read, write = os.pipe()
            leader = os.fork()
            if leader == 0:
                os.close(read)
                os.setsid() if isolated else os.setpgid(0, 0)
                os.write(write, b'1')
                os.close(write)
                time.sleep(.5)
                os._exit(0)
            os.close(write)
            os.read(read, 1)
            os.close(read)
            sibling = os.fork()
            if sibling == 0:
                try:
                    os.setpgid(0, leader)
                    os._exit(1 if isolated else 0)
                except OSError as error:
                    os._exit(0 if isolated and error.errno == errno.EPERM else 2)
            _, status = os.waitpid(sibling, 0)
            os.waitpid(leader, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def run_case(self, source, expected, limit='.2', survived=False, absent=False, non_darwin=False):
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
            if survived:
                self.assertEqual((Path(directory)/'survived').read_text(), 'yes')
                self.assertFalse((Path(directory)/'signalled').exists())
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
        source = 'import os,time; from pathlib import Path\nif os.fork()==0:\n os.setsid()\n time.sleep(.4)\n x=bytearray(260*1024*1024)\n time.sleep(4)\n (Path.home()/"survived").write_text("yes")\n os._exit(0)\ntime.sleep(10)\n'
        _, log = self.run_case(source,126,survived=True,non_darwin=True)
        self.assertIn('ALARM unkillable escapee', log)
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

    def test_escapee_not_signalled(self):
        # subprocess.run waits for the escapee to close inherited stdout/stderr.
        # Its marker proves voluntary survival after the alarm, without TERM.
        source = '''import os,time,signal
from pathlib import Path
if os.fork()==0:
 os.setsid()
 signal.signal(signal.SIGTERM, lambda *_: (Path.home()/'signalled').write_text('yes'))
 time.sleep(.4)
 x=bytearray(260*1024*1024)
 time.sleep(4)
 (Path.home()/'survived').write_text('yes')
 os._exit(0)
time.sleep(10)
'''
        for launch in ('os.setsid()', 'os.setpgid(0, 0)'):
            result,log=self.run_case(source.replace('os.setsid()', launch),126,survived=True)
            self.assertIn('ALARM unkillable escapee',log)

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

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin native API')
    def test_refused_native_read_uses_one_ps_fallback(self):
        from unittest.mock import patch
        refused = PermissionError(errno.EPERM, 'proc_pid_rusage failed')
        live = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read(1)'], stdin=subprocess.PIPE,
                                env={'PATH': os.defpath, 'LANG': 'C'})
        gone = subprocess.Popen([sys.executable, '-c', 'pass'], env={'PATH': os.defpath, 'LANG': 'C'}); gone.wait()
        try:
            with patch.object(watchdog, 'physical_footprint', side_effect=refused):
                size, metric = watchdog.read_memory(live.pid)
                self.assertEqual(metric, 'rss_fallback')
                self.assertGreater(size, 1024*1024)
                self.assertIsNone(watchdog.read_memory(gone.pid))  # ps has no row: it exited.
                with self.assertRaises(PermissionError):
                    watchdog.read_memory(live.pid, fallback=False)
            # The fallback is slow too: a failed reading, not a zero. Only one fallback per reading.
            timeout = subprocess.TimeoutExpired(['ps', 'private-argument'], 2)
            with patch.object(watchdog, 'physical_footprint', side_effect=refused), \
                 patch.object(subprocess, 'run', side_effect=timeout) as run:
                with self.assertRaises(watchdog.ReadingFailed) as failed:
                    watchdog.measure(FakeTree([live.pid, os.getpid()]))
                self.assertEqual(run.call_count, 1)
            self.assertEqual(failed.exception.total, 0)
            self.assertEqual(str(failed.exception), 'TimeoutExpired: no answer within 2s')
            self.assertNotIn('private-argument', watchdog.describe(failed.exception))
            # A ps killed (jetsam) or failing with no row for a LIVE PID is a failed reading, not "gone", not zero.
            for returncode in (-9, 1):
                empty = subprocess.CompletedProcess(['ps'], returncode, stdout='', stderr='')
                with patch.object(watchdog, 'physical_footprint', side_effect=refused), \
                     patch.object(subprocess, 'run', return_value=empty):
                    with self.assertRaises(watchdog.ReadingFailed) as failed:
                        watchdog.measure(FakeTree([live.pid]))
                self.assertEqual(str(failed.exception), f'CalledProcessError: exit status {returncode}')
        finally:
            live.communicate(b'x', timeout=10)

    def test_exited_process_is_skipped_not_failed(self):
        gone = subprocess.Popen([sys.executable, '-c', 'pass'], env={'PATH': os.defpath, 'LANG': 'C'}); gone.wait()
        self.assertIsNone(watchdog.read_memory(gone.pid))
        total, rows = watchdog.measure(FakeTree([os.getpid(), gone.pid]))
        self.assertEqual([row.pid for row, *_ in rows], [os.getpid()])
        self.assertGreater(total, 0)

    def test_partial_reading_keeps_what_was_read(self):
        from unittest.mock import patch
        def reader(pid, fallback=True):
            if pid == 1: raise PermissionError(errno.EPERM, 'refused')
            return (5, 'phys_footprint')
        with patch.object(watchdog, 'read_memory', side_effect=reader):
            with self.assertRaises(watchdog.ReadingFailed) as failed:
                watchdog.measure(FakeTree([1, 2, 3]))
        self.assertEqual(failed.exception.total, 10)
        self.assertEqual(str(failed.exception), 'PermissionError: [Errno 1] refused')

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
        self.assertIn('failures=3 seconds_without_good=61.0 error=OSError: [Errno 5] injected STOP exit=70', log)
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

    def run_patched(self, patch_source, source, limit='.2', timeout=30):
        (ROOT / 'docs.local').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT/'docs.local') as directory:
            env = {'PATH': os.defpath, 'LANG': 'C', 'TMPDIR': directory, 'HOME': directory,
                   'GOLEMS_HEAVY_SUITE_SLOTS': '1'}
            helper = str(HOOKS/'heavy-suite.py')
            bootstrap = (f'import runpy,sys; sys.path.insert(0,{str(HOOKS)!r}); import heavy_watchdog as w\n'
                f'{patch_source}\nrunpy.run_path({helper!r},run_name="__main__")')
            started = time.monotonic()
            result = subprocess.run([sys.executable, '-c', bootstrap, '--limit-gb', limit,
                '--kill-grace-seconds', '.1', '--min-free-gb', '0', '--max-load', '99999',
                '--', sys.executable, '-c', source], env=env, text=True, capture_output=True, timeout=timeout)
            alarm = watchdog.log_path(directory)
            return result, alarm.read_text() if alarm.is_file() else '', time.monotonic() - started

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
        self.assertIn('OSError: [Errno 5] injected flake', log)
        self.assertIn('MEMORY_LIMIT', log)

    def test_runaway_stopped_when_another_process_is_unreadable(self):
        refuse_leader = ('import os\nreal = w.read_memory\n'
            'def refuse(pid, fallback=True):\n'
            ' if os.getpgid(pid) == pid: raise PermissionError(1, "injected refusal")\n'
            ' return real(pid, fallback)\n'
            'w.read_memory = refuse')
        result, log, elapsed = self.run_patched(refuse_leader, 'import time; x=bytearray(260*1024*1024); time.sleep(20)')
        # Bound to the event, not a clock: stopped by the limit on a partial reading, never by the unreadable window.
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn('MEMORY_LIMIT', log)
        self.assertIn('reason=memory-limit', result.stderr)
        self.assertNotIn('STOP exit=70', log)

    def test_readings_failing_for_good_stop_after_window(self):
        import re
        unreadable = ('def unreadable(pid, fallback=True): raise OSError(5, "injected unreadable")\n'
            'w.read_memory = unreadable')
        result, log, elapsed = self.run_patched(unreadable, 'import time; time.sleep(40)', limit='8', timeout=60)
        self.assertEqual(result.returncode, 70, result.stderr)
        self.assertGreaterEqual(elapsed, 10)  # The stated window, as a fixed number.
        self.assertIn('reason=memory-unreadable cleanup=ok', result.stderr)
        stop, = [line for line in log.splitlines() if 'STOP exit=70' in line]
        failures, unseen = re.search(r'failures=(\d+) seconds_without_good=([0-9.]+)', stop).groups()
        self.assertGreaterEqual(int(failures), 3)
        self.assertGreaterEqual(float(unseen), 10)
        self.assertIn('error=OSError: [Errno 5] injected unreadable', stop)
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
        # A failed tree.scan is not a memory reading: it still stops the job, and says why.
        for injected, expected in ((TypeError('injected'), 'error=TypeError: injected'),
                (unavailable, 'error=ProcIdentityUnavailable: cannot enumerate PIDs (cause OSError: [Errno 12]')):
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

    def test_leader_reaped_after_signals(self):
        from unittest.mock import patch
        events=[]
        class Tree:
            leader=object()
            incomplete=set()
            signalled=[]
            def scan(self, **kw): return {}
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
