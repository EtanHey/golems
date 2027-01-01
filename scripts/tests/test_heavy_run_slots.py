"""Lane interoperability, using live commands and synthetic HOME only."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[2]
HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', ROOT / 'scripts/hooks'))

class LaneTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'docs.local').mkdir(exist_ok=True)
        self.fixture = tempfile.TemporaryDirectory(dir=ROOT/'docs.local')
        self.addCleanup(self.fixture.cleanup)
        self.home = Path(self.fixture.name)
        self.env = {
            'PATH': os.defpath,
            'TMPDIR': str(self.home),
            'LANG': 'C',
            'HOME': str(self.home),
        }
        # These ownership tests have sub-second deadlines. Pressure has its own clock below.
        sys.path.insert(0, str(HOOKS))
        import heavy_lane
        self.enterContext(patch.object(heavy_lane.LaneSlot, 'm1_ok', return_value=True))
        self.env['PYTHONPATH'] = str(self.home)
        (self.home/'sitecustomize.py').write_text(
            'import sys\nif sys.argv[0].endswith("heavy-suite.py"):\n'
            f'    sys.path.insert(0, {str(HOOKS)!r})\n    import heavy_lane\n'
            '    heavy_lane.LaneSlot.m1_ok = lambda *_: True\n')

    def launch(self, source='pass', host='m1', wait='.3', limit='8', entry=False, prelude=''):
        bootstrap = (f'{prelude}\nimport sys,runpy;sys.path.insert(0,{str(HOOKS)!r}); '
            f'import heavy_watchdog as w; w.lane_host=lambda: {host!r}; '
            'import heavy_lane; heavy_lane.LaneSlot.m1_ok=lambda *_: True; '
            f'runpy.run_path({str(HOOKS/"heavy-suite.py")!r},run_name="__main__")')
        launcher = [sys.executable, str(HOOKS/'heavy-run')] if entry else [sys.executable, '-c', bootstrap, '--lane-slots']
        return subprocess.Popen([*launcher, '--lane','fixture','--limit-gb',limit,
            '--min-free-gb','0','--max-load','99999','--poll-seconds','.02',
            '--max-wait',wait,'--kill-grace-seconds','.05','--',sys.executable,'-c',source],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def finish(self, child):
        out, err = child.communicate(timeout=15)
        return child.returncode, out, err

    def install_latches(self):
        (self.home / 'sitecustomize.py').write_text((self.home/'sitecustomize.py').read_text() + dedent('''\
            import fcntl, os, pathlib, time
            if 'FIXTURE_CLOCK_OFFSET' in os.environ:
                wall_time = time.time
                time.time = lambda: wall_time() + float(os.environ['FIXTURE_CLOCK_OFFSET'])

            def latch(marker='latched'):
                home = pathlib.Path.home()
                (home / marker).touch()
                with (home / 'resume').open() as pipe:
                    pipe.read(1)

            if os.environ.get('FIXTURE_LATCH') == 'claim':
                flock = fcntl.flock
                def claim(fd, flags):
                    latch()
                    return flock(fd, flags)
                fcntl.flock = claim
            if os.environ.get('FIXTURE_LATCH') == 'receipt':
                replace = os.replace
                def save(source, target):
                    if pathlib.Path(target).exists():
                        latch()
                    return replace(source, target)
                os.replace = save
            if os.environ.get('FIXTURE_LATCH') == 'retired':
                unlink = os.unlink
                def before_unlink(path, *, dir_fd=None):
                    if path == 'owner' and dir_fd is not None:
                        latch('retired')
                    return unlink(path, dir_fd=dir_fd)
                os.unlink = before_unlink
            if os.environ.get('FIXTURE_LATCH') == 'sent':
                real_stat = os.stat
                misses = []
                def stat_sent(path, *, dir_fd=None, follow_symlinks=True):
                    try:
                        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
                    except FileNotFoundError:
                        if dir_fd is not None and isinstance(path, str) and path.endswith('.sent'):
                            misses.append(path)
                            # Miss 1 is alarm_due under the queue lock. Miss 2 is the early
                            # check in alarm_dead: stop right after it says "not sent".
                            if len(misses) == 2:
                                latch('sent-latched')
                        raise
                os.stat = stat_sent
            if os.environ.get('FIXTURE_LATCH') == 'inbox':
                real_open = os.open
                held = []
                def open_inbox(path, flags, mode=0o777, *, dir_fd=None):
                    if not held and dir_fd is None and os.fspath(path) == os.environ.get('GOLEMS_HEAVY_INBOX'):
                        held.append(True)  # One latch: the first inbox delivery only.
                        latch('inbox-latched')
                    return real_open(path, flags, mode, dir_fd=dir_fd)
                os.open = open_inbox
            if 'FIXTURE_FAIL_MKDIR' in os.environ:
                mkdir = os.mkdir
                def limited_mkdir(path, mode=0o777, *, dir_fd=None):
                    if path == os.environ['FIXTURE_FAIL_MKDIR'] and dir_fd is not None:
                        raise OSError('fixture first-slot observation failed')
                    return mkdir(path, mode, dir_fd=dir_fd)
                os.mkdir = limited_mkdir
            '''))
        self.env['PYTHONPATH'] = str(self.home)

    def pipe_marker(self, path, process):
        deadline = time.monotonic() + 10
        while not path.exists():
            if process.poll() is not None:
                status, _, error = self.finish(process)
                self.fail(f'fixture exited {status} before {path.name}: {error}')
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def retire_slot_before_cleanup(self, slot):
        marker = self.home / 'retired'
        deadline = time.monotonic() + 5
        while True:
            releaser = subprocess.Popen(self.release_cli(slot.name),
                                        env={**self.env, 'FIXTURE_LATCH': 'retired'},
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                while not marker.exists() and releaser.poll() is None:
                    self.assertLess(time.monotonic(), deadline, 'release did not reach the cleanup latch')
                    time.sleep(.01)
                if marker.exists():
                    self.assertFalse(slot.exists())
                    retired, = self.home.glob(f'{slot.name}.released-*')
                    self.assertTrue((retired / 'owner').is_file())
                    return
                status, _, error = self.finish(releaser)
                self.assert_transient_release_refusal(status, error, deadline)
            finally:
                if releaser.poll() is None:
                    releaser.kill()
                self.finish(releaser)

    def release_cli(self, slot):
        return [sys.executable, str(HOOKS/'heavy-run'), '--release-dead', slot]

    def try_release(self, slot):
        return subprocess.run(self.release_cli(slot), env=self.env, capture_output=True, text=True, timeout=10)

    def assert_transient_release_refusal(self, status, error, deadline):
        # A process snapshot can be inconclusive while unrelated processes start or exit.
        self.assertEqual(status, 75, error)
        self.assertTrue(any(reason in error for reason in (
            'cannot verify workload marker', 'cannot verify process identity', 'workload leader is live',
        )), error)
        self.assertLess(time.monotonic(), deadline, error)

    def release_when_provable(self, slot):
        deadline = time.monotonic() + 5
        while True:
            released = self.try_release(slot)
            if released.returncode == 0:
                return
            self.assert_transient_release_refusal(released.returncode, released.stderr, deadline)

    def occupied_slot(self):
        return next(p.parent for p in self.home.glob('.*-heavy*.lock/owner'))

    def workload_group(self, name):
        runs = self.home / '.local/state/golems/runs'
        for path in runs.glob('*.json'):
            record = json.loads(path.read_text())
            if record['slot'] == name and record['pgid'] is not None:
                return record['pgid']
        self.fail('missing fixture workload receipt')

    def wait_for_group_exit(self, group):
        deadline = time.monotonic() + 5
        while True:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                # macOS can still reserve the group for unreaped processes.
                pass
            self.assertLess(time.monotonic(), deadline, f'fixture process group {group} did not exit')
            time.sleep(.01)

    def test_dead_marker_names_each_process(self):
        import heavy_lane as lane
        snapshot = lane.proc.ChildrenSnapshot()
        for pid in (42, 41):
            snapshot[pid] = (pid - 10, 20, (100, pid), os.geteuid(), os.getuid())

        def short_name(args, **kwargs):
            self.assertEqual(args, ['/bin/ps', '-p', args[2], '-o', 'lstart=', '-o', 'ucomm='])
            return f'Mon Dec 28 02:00:00 2026 job {args[2]}\n'

        with patch.object(lane.heavy_queue, 'process_identity_status', return_value='reused'), \
                patch.object(lane.proc, 'children_snapshot', return_value=snapshot), \
                patch.object(lane.proc, 'owned', return_value=lane.proc.Unknown('ambiguous')), \
                patch.object(lane.proc, 'start_token', side_effect=lambda p: lane.proc.birth_token((100, p))), \
                patch.object(subprocess, 'check_output', side_effect=short_name), \
                self.assertRaises(lane.RetryLater) as refusal:
            lane.workload_exited(dict(pgid=10, suite_id='a' * 32, slot='.m4-heavy.lock'), (100, 0),
                                 '2026-12-28T01:00:00+00:00')
        message = str(refusal.exception)
        self.assertEqual(message.count('job start=2026-12-28T01:00:00+00:00'), 1)
        self.assertIn('ps -o command= -p <pid>', message)
        for pid in (41, 42):
            self.assertIn(f"pid {pid}, ambiguous, ucomm='job {pid}', ppid={pid - 10}, "
                          "start=Mon Dec 28 02:00:00 2026", message)
        self.assertIn('--release-dead .m4-heavy.lock --ignore-pids 41,42@', message)

    def test_dead_marker_name_lookup_failure(self):
        import heavy_lane as lane
        with patch.object(subprocess, 'check_output', side_effect=OSError):
            description = lane.process_description(41, 1, (100, 41), 'ambiguous')
        self.assertIn("ucomm='unknown', ppid=1, start=v2:darwin:100.000041", description)

    def test_dead_slot_alarm_and_release(self):
        inbox = self.home / 'inbox.md'
        inbox.touch()
        other_inbox = self.home / 'unused-inbox.md'
        other_inbox.touch()
        setting = self.home / '.config/heavy-run/inbox'
        setting.parent.mkdir(parents=True)
        setting.write_text(f'{other_inbox}\n')
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        self.install_latches()
        child = self.launch(
            'import os; from pathlib import Path; '
            '(Path.home()/"child-ready").write_text(str(os.getpid())); '
            'import signal; signal.pause()', entry=True, wait='4')
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        ready = self.home / 'child-ready'
        deadline = time.monotonic() + 10
        while not ready.exists() or not ready.read_text():
            self.assertIsNone(child.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        pid = int(ready.read_text())
        try:
            slot = self.occupied_slot().name
            owner = (self.home / slot / 'owner').read_bytes()
            live = self.try_release(slot)
            self.assertNotEqual(live.returncode, 0)
            child.kill()
            child.wait(timeout=5)
            blocked = self.try_release(slot)
            self.assertNotEqual(blocked.returncode, 0)
            self.env['FIXTURE_CLOCK_OFFSET'] = '0'
            self.finish(self.launch(entry=True))
            self.assertEqual(inbox.read_text(), '')
            self.env['FIXTURE_CLOCK_OFFSET'] = '3601'
            waiters = [self.launch(entry=True, wait='3') for _ in range(2)]
            results = [self.finish(waiter) for waiter in waiters]
            self.assertEqual(inbox.read_text().count('DEAD SLOT:'), 1, (results, blocked.stderr))
            self.assertEqual(other_inbox.read_text(), '')
            self.assertIn('live', blocked.stderr)
            self.assertNotIn('signal.pause', inbox.read_text())
            self.assertIn('release: not releasable now (', inbox.read_text())
            self.assertIn(f'try again later: heavy-run --release-dead {slot}', inbox.read_text())
            self.assertNotIn('no automatic release is possible', inbox.read_text())
        finally:
            os.kill(pid, signal.SIGKILL)
            child.communicate(timeout=10)
        deadline = time.monotonic() + 10
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        runs = self.home / '.local/state/golems/runs'
        receipt, = (path for path in runs.glob('*.json') if len(path.stem) == 32)
        record = json.loads(receipt.read_text())
        receipt.write_text(json.dumps(dict(record, padding=' ' * (2 * 1024 * 1024))))
        with (runs / ('a' * 32 + '.json')).open('wb') as stream:
            stream.truncate(9 * 1024 * 1024)
        (runs / ('b' * 32 + '.json')).write_text('[' * 200_000)
        self.release_when_provable(slot)
        self.assertFalse((self.home / slot).exists())
        self.assertIn(owner, (self.home / (slot.split('-heavy')[0] + '-heavy.log')).read_bytes())

    def test_release_refusal_says_whether_to_retry(self):
        child = self.launch('import os; from pathlib import Path; '
                            '(Path.home()/"child-ready").write_text(str(os.getpid())); '
                            'import signal; signal.pause()', entry=True, wait='4')
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        ready = self.home / 'child-ready'
        deadline = time.monotonic() + 10
        while not ready.exists() or not ready.read_text():
            self.assertIsNone(child.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        workload = int(ready.read_text())
        try:
            slot = self.occupied_slot()
            child.kill()  # The wrapper dies; its workload is still running.
            child.wait(timeout=5)
            temporary = self.try_release(slot.name)
            self.assertEqual(temporary.returncode, 75, temporary.stderr)
            self.assertIn(f'; try again later: heavy-run --release-dead {slot.name}', temporary.stderr)
            self.assertTrue(slot.exists())
        finally:
            os.kill(workload, signal.SIGKILL)
            child.communicate(timeout=10)
        permanent = self.try_release('.m9-heavy.lock')
        self.assertEqual(permanent.returncode, 75, permanent.stderr)
        self.assertIn('release refused: expected a local slot name', permanent.stderr)
        self.assertNotIn('try again later', permanent.stderr)

    def test_alarm_retries_until_settings_file_is_available(self):
        self.install_latches()
        os.mkfifo(self.home / 'resume')
        self.env['FIXTURE_LATCH'] = 'receipt'
        child = self.launch(entry=True, wait='4')
        try:
            self.pipe_marker(self.home / 'latched', child)
        finally:
            child.kill()
            self.finish(child)
        del self.env['FIXTURE_LATCH']
        self.env['FIXTURE_CLOCK_OFFSET'] = '0'
        self.finish(self.launch(entry=True))
        self.env['FIXTURE_CLOCK_OFFSET'] = '3601'
        inbox = self.home / 'inbox.md'
        inbox.touch()
        # The old location sits in a folder agents may not write; it is never read.
        retired = self.home / '.config/golems/heavy-run-inbox'
        retired.parent.mkdir(parents=True)
        retired.write_text(f'{inbox}\n')
        _, _, error = self.finish(self.launch(entry=True))
        self.assertIn('no inbox configured', error)
        self.assertIn('DEAD SLOT:', error)
        self.assertIn('~/.config/heavy-run/inbox', error)
        self.assertEqual(inbox.read_text(), '')

        target = self.home / 'fixture-setting'
        target.write_text(f'{inbox}\n')
        setting = self.home / '.config/heavy-run/inbox'
        setting.parent.mkdir(parents=True)
        setting.symlink_to(target)
        _, _, error = self.finish(self.launch(entry=True))
        self.assertIn('WARNING dead-slot alarm unavailable', error)
        self.assertIn('DEAD SLOT:', error)
        self.assertEqual(inbox.read_text(), '')

        setting.unlink()
        setting.write_text(f'{inbox}\n')
        self.finish(self.launch(entry=True))
        self.finish(self.launch(entry=True))
        self.assertEqual(inbox.read_text().count('DEAD SLOT:'), 1)
        self.assertIn('ask the golems lead: no automatic release is possible for this slot', inbox.read_text())

    def test_killed_before_gate_and_receipt_failures(self):
        slot = self.kill_before_gate()
        self.assertFalse((self.home / 'gate-opened').exists())
        result = self.try_release(slot.name)
        self.assertIn('receipt has no workload process group', result.stderr)
        self.assertNotIn('try again later', result.stderr)  # Missing proof will not clear by waiting.
        runs = self.home / '.local/state/golems/runs'
        receipt, = runs.glob('*.json')
        record = json.loads(receipt.read_text())
        record['slot'] = 'other-slot'
        receipt.write_text(json.dumps(record))
        self.assertIn('no matching run receipt', self.try_release(slot.name).stderr)
        record['slot'] = slot.name
        receipt.write_text(json.dumps(record))
        duplicate = runs / ('a' * 32 + '.json')
        duplicate.write_text(json.dumps(dict(record, suite_id=duplicate.stem)))
        refusal = self.try_release(slot.name).stderr
        with self.subTest(refusal='multiple receipts'):  # Nothing rewrites receipts: permanent.
            self.assertIn('multiple matching run receipts', refusal)
            self.assertNotIn('try again later', refusal)
        duplicate.unlink()
        receipt.write_text(json.dumps(dict(record, pgid=1, leader_pid=1)))
        refusal = self.try_release(slot.name).stderr
        with self.subTest(refusal='invalid process group'):
            self.assertIn('invalid workload process group or leader', refusal)
            self.assertNotIn('try again later', refusal)
        receipt.write_text(json.dumps(record))
        # A concurrent release holding the claim lock clears by waiting: temporary.
        claim = os.open(slot, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(claim, fcntl.LOCK_EX)
            refusal = self.try_release(slot.name)
        finally:
            os.close(claim)
        with self.subTest(refusal='concurrent release'):
            self.assertEqual(refusal.returncode, 75, refusal.stderr)
            self.assertIn(f'; try again later: heavy-run --release-dead {slot.name}', refusal.stderr)
        with receipt.open('r+b') as stream:
            stream.truncate(8 * 1024 * 1024 + 1)
        refusal = self.try_release(slot.name)
        self.assertIn('no matching run receipt', refusal.stderr)
        self.assertIn('1 skipped', refusal.stderr)
        self.assertIn(receipt.name, refusal.stderr)
        self.assertTrue(slot.exists())

    def test_first_slot_fault_does_not_hide_second_slot_alarm(self):
        primary = self.kill_before_gate()
        if primary.name != '.m4-heavy.lock':
            self.skipTest('requires the M4 primary and secondary slots')
        owner = (primary / 'owner').read_text()
        token = next(line.removeprefix('token=') for line in owner.splitlines() if line.startswith('token='))
        secondary = self.home / '.m4-heavy-2.lock'
        secondary.mkdir()
        (secondary / 'owner').write_text(owner.replace(f'token={token}', f'token={"f" * 32}'))
        self.env['FIXTURE_FAIL_MKDIR'] = f'dead-{token}'
        inbox = self.home / 'inbox.md'
        inbox.touch()
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        self.finish(self.launch(entry=True))
        self.env['FIXTURE_CLOCK_OFFSET'] = '3601'
        _, _, error = self.finish(self.launch(entry=True))
        self.assertIn('DEAD SLOT: .m4-heavy-2.lock', inbox.read_text(), error)
        self.assertEqual(inbox.read_text().count('DEAD SLOT:'), 1)
        self.assertIn('fixture first-slot observation failed', error)

    def kill_before_gate(self):
        self.install_latches()
        os.mkfifo(self.home / 'resume')
        self.env['FIXTURE_LATCH'] = 'receipt'
        child = self.launch('from pathlib import Path; (Path.home()/"gate-opened").touch()', entry=True, wait='4')
        try:
            self.pipe_marker(self.home / 'latched', child)
            slot = self.occupied_slot()
        finally:
            child.kill()
            self.finish(child)
        del self.env['FIXTURE_LATCH']
        return slot

    def aged_dead_slot(self):
        """A dead holder first observed over an hour ago: (slot, queue directory, owner token)."""
        slot = self.kill_before_gate()
        owner = (slot / 'owner').read_text()
        token = next(line.removeprefix('token=') for line in owner.splitlines() if line.startswith('token='))
        self.env['FIXTURE_CLOCK_OFFSET'] = '0'
        self.finish(self.launch(entry=True))
        self.env['FIXTURE_CLOCK_OFFSET'] = '3601'
        return slot, self.home / (slot.name.split('-heavy')[0] + '-heavy.queue'), token

    def test_alarm_delivery_runs_after_queue_lock(self):
        slot, queue, token = self.aged_dead_slot()
        inbox = self.home / 'inbox.md'
        inbox.touch()
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        resume = os.open(self.home / 'resume', os.O_RDWR | os.O_NONBLOCK)
        self.env['FIXTURE_LATCH'] = 'inbox'
        first = self.launch(entry=True, wait='5')
        del self.env['FIXTURE_LATCH']
        second = None
        try:
            # The first waiter is stopped inside its inbox open, as on a slow disk.
            self.pipe_marker(self.home / 'inbox-latched', first)
            with (queue / 'guard').open('rb') as guard:
                try:
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self.fail('the queue lock is held while the inbox is written')
                fcntl.flock(guard, fcntl.LOCK_UN)
            # A second waiter sweeps (the lock is free) and tries to deliver while the
            # first is still stuck; it gives up when its own short wait expires.
            second = self.launch(entry=True, wait='1')
            results = [self.finish(second)]
            # The inbox is rotated away and replaced before the first waiter resumes.
            inbox.rename(self.home / 'inbox.rotated.md')
            inbox.touch()
            os.write(resume, b'1')
            results.append(self.finish(first))
        finally:
            os.close(resume)
            for child in (first, second):
                if child is not None and child.poll() is None:
                    child.kill()
                    self.finish(child)
        posts = sum(path.read_text().count('DEAD SLOT:') for path in (self.home / 'inbox.rotated.md', inbox))
        self.assertEqual(posts, 1, results)
        self.assertTrue((queue / f'dead-{token}.sent').is_file())

    def test_alarm_rechecks_sent_under_its_locks(self):
        _, queue, token = self.aged_dead_slot()
        inbox = self.home / 'inbox.md'
        inbox.touch()
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        resume = os.open(self.home / 'resume', os.O_RDWR | os.O_NONBLOCK)
        self.env['FIXTURE_LATCH'] = 'sent'
        first = self.launch(entry=True, wait='5')
        del self.env['FIXTURE_LATCH']
        second = None
        try:
            # The first waiter has just seen "not sent" outside any lock, and stops there.
            self.pipe_marker(self.home / 'sent-latched', first)
            second = self.launch(entry=True, wait='1')
            results = [self.finish(second)]
            self.assertTrue((queue / f'dead-{token}.sent').is_file(), results)
            inbox.rename(self.home / 'inbox.rotated.md')
            inbox.touch()
            os.write(resume, b'1')
            results.append(self.finish(first))
        finally:
            os.close(resume)
            for child in (first, second):
                if child is not None and child.poll() is None:
                    child.kill()
                    self.finish(child)
        # Only the .sent check made under the locks stops the first waiter now:
        # the rotated-in inbox has no alarm_id line to find.
        self.assertEqual(inbox.read_text(), '', results)
        self.assertEqual((self.home / 'inbox.rotated.md').read_text().count('DEAD SLOT:'), 1)

    def test_alarm_record_refusal_offers_no_retry(self):
        slot, _, _ = self.aged_dead_slot()
        runs = self.home / '.local/state/golems/runs'
        owner_pid = int(next(line.removeprefix('pid=') for line in (slot / 'owner').read_text().splitlines()
                             if line.startswith('pid=')))
        record, = (r for r in map(json.loads, (p.read_text() for p in runs.glob('*.json')))
                   if r['wrapper_pid'] == owner_pid)  # The dead holder's own receipt.
        duplicate = runs / ('a' * 32 + '.json')
        duplicate.write_text(json.dumps(dict(record, suite_id=duplicate.stem)))
        inbox = self.home / 'inbox.md'
        inbox.touch()
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        self.finish(self.launch(entry=True))
        alarm = inbox.read_text()
        self.assertIn(f'DEAD SLOT: {slot.name}', alarm)
        self.assertIn('release: unavailable (multiple matching run receipts); ask the golems lead', alarm)
        self.assertNotIn('try again later', alarm)

    def test_missing_inbox_is_not_created_and_alarm_retries(self):
        _, queue, token = self.aged_dead_slot()
        inbox = self.home / 'inbox.md'  # Rotated away: the path is configured, the file is gone.
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        _, _, error = self.finish(self.launch(entry=True))
        self.assertIn('WARNING dead-slot alarm unavailable', error)
        self.assertIn('DEAD SLOT:', error)
        self.assertFalse(inbox.exists())
        self.assertFalse((queue / f'dead-{token}.sent').exists())
        inbox.touch()
        self.finish(self.launch(entry=True))
        self.assertEqual(inbox.read_text().count('DEAD SLOT:'), 1)
        self.assertTrue((queue / f'dead-{token}.sent').is_file())

    def test_dead_entries_are_removed_once_the_owner_leaves(self):
        slot, queue, token = self.aged_dead_slot()
        inbox = self.home / 'inbox.md'
        inbox.touch()
        self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
        self.finish(self.launch(entry=True))
        entries = [f'dead-{token}', f'dead-{token}.sent']
        self.assertEqual(sorted(p.name for p in queue.glob('dead-*')), entries)
        # While the dead owner still holds the slot, its entries stay and the
        # alarm does not repeat into a rotated inbox.
        inbox.unlink()
        inbox.touch()
        self.finish(self.launch(entry=True))
        self.assertEqual(inbox.read_text(), '')
        self.assertEqual(sorted(p.name for p in queue.glob('dead-*')), entries)
        # An unreadable owner might be the one that owns them: keep them.
        owner = (slot / 'owner').read_bytes()
        (slot / 'owner').write_text('unreadable\n')
        self.finish(self.launch(entry=True))
        self.assertEqual(sorted(p.name for p in queue.glob('dead-*')), entries)
        (slot / 'owner').write_bytes(owner)
        # Once the owner no longer holds the slot, the next sweep removes them.
        (slot / 'owner').unlink()
        slot.rmdir()
        self.finish(self.launch(entry=True))
        self.assertEqual(list(queue.glob('dead-*')), [])
        self.assertEqual(inbox.read_text(), '')

    def test_release_accepts_reused_workload_group(self):
        slot = self.kill_before_gate()
        runs = self.home / '.local/state/golems/runs'
        receipt, = runs.glob('*.json')
        record = json.loads(receipt.read_text())
        unrelated = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'],
                                     env=self.env, start_new_session=True)
        try:
            record.update(leader_pid=unrelated.pid, pgid=unrelated.pid,
                          leader_birth=record['wrapper_birth'])
            receipt.write_text(json.dumps(record))
            self.release_when_provable(slot.name)
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.kill()
            unrelated.wait(timeout=5)

    def test_dead_release_rechecks_claim_after_new_holder(self):
        self.install_latches()
        os.mkfifo(self.home / 'resume')
        child = self.launch('import os, signal; from pathlib import Path; '
                            '(Path.home()/"old-ready").touch(); signal.pause()', entry=True, wait='4')
        try:
            self.pipe_marker(self.home / 'old-ready', child)
            slot = self.occupied_slot()
            pgid = self.workload_group(slot.name)
            child.kill()
            child.wait(timeout=5)
            os.killpg(pgid, signal.SIGKILL)
        finally:
            if child.poll() is None:
                child.kill()
            self.finish(child)
        self.wait_for_group_exit(pgid)
        if slot.name == '.m4-heavy.lock':
            self.env['GOLEMS_HEAVY_INBOX'] = str(self.home)  # A directory cannot be appended to.
            self.env['FIXTURE_CLOCK_OFFSET'] = '0'
            self.assertEqual(self.finish(self.launch(entry=True))[0], 0)
            self.env['FIXTURE_CLOCK_OFFSET'] = '1e20'
            status, _, error = self.finish(self.launch('raise SystemExit(17)', entry=True))
            self.assertEqual(status, 17, error)
            self.assertIn('WARNING dead-slot alarm unavailable', error)
            self.env['FIXTURE_CLOCK_OFFSET'] = '3601'
            status, _, error = self.finish(self.launch('raise SystemExit(17)', entry=True))
            self.assertEqual(status, 17, error)
            self.assertIn('WARNING dead-slot alarm unavailable', error)
            inbox = self.home / 'inbox.md'
            inbox.touch()
            self.env['GOLEMS_HEAVY_INBOX'] = str(inbox)
            self.assertEqual(self.finish(self.launch(entry=True))[0], 0)
            self.assertIn(f'heavy-run --release-dead {slot.name}', inbox.read_text())
        stale = subprocess.Popen(self.release_cli(slot.name), env={**self.env, 'FIXTURE_LATCH': 'claim'},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        resume = os.open(self.home / 'resume', os.O_RDWR | os.O_NONBLOCK)
        try:
            self.pipe_marker(self.home / 'latched', stale)
            self.retire_slot_before_cleanup(slot)
            successor = self.launch('import signal; from pathlib import Path; '
                                    '(Path.home()/"new-ready").touch(); signal.pause()', entry=True, wait='4')
            try:
                self.pipe_marker(self.home / 'new-ready', successor)
                new_owner = (slot / 'owner').read_bytes()
                os.write(resume, b'1')
                status, _, error = self.finish(stale)
                owner_path = slot / 'owner'
                actual_owner = owner_path.read_bytes() if owner_path.exists() else None
                self.assertEqual((status, actual_owner == new_owner), (75, True), error)
                self.assertIn('slot owner changed', error)
            finally:
                successor.terminate()
                self.finish(successor)
        finally:
            os.close(resume)
            if stale.poll() is None:
                stale.kill()
                self.finish(stale)

    def test_receipt_save_failure_refuses_start(self):
        # Only the run record lets --release-dead free a lane slot the job leaves dead, so without it no job starts.
        runs = self.home / '.local/state/golems/runs'
        runs.parent.mkdir(parents=True)
        runs.touch()
        status, _, error = self.finish(self.launch(
            'from pathlib import Path; (Path.home()/"ran").touch(); raise SystemExit(17)', entry=True, wait='4'))
        self.assertEqual(status, 75, error)
        self.assertIn('REFUSED START: the run record could not be saved', error)
        self.assertNotIn('SUITE START', error)
        self.assertFalse((self.home / 'ran').exists())
        self.assertFalse((self.home / '.m1-heavy.lock').exists(), 'the slot is given back')

    def test_detached_workload_marker_refuses_release(self):
        ready = self.home / 'detached-ready'
        child = self.launch('import os, signal; from pathlib import Path; os.setsid(); '
                            '(Path.home()/"detached-ready").write_text(str(os.getpid())); '
                            'signal.pause()', entry=True, wait='4')
        pid = None
        try:
            self.pipe_marker(ready, child)
            deadline = time.monotonic() + 5
            while not (contents := ready.read_text()):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            pid = int(contents)
            slot = self.occupied_slot()
            group = self.workload_group(slot.name)
            child.kill()
            child.wait(timeout=5)
            os.killpg(group, signal.SIGKILL)
            self.wait_for_group_exit(group)
            refusal = self.try_release(slot.name)
            self.assertIn('live workload marker', refusal.stderr)
            self.assertTrue(slot.exists())
        finally:
            if pid is not None:
                os.kill(pid, signal.SIGKILL)
            if child.poll() is None:
                child.kill()
            self.finish(child)

    def test_unverifiable_and_reused_owners_are_preserved(self):
        slot = self.home / ('.m1-heavy.lock' if sys.platform != 'darwin' else
                            ('.m4-heavy.lock' if 'M4' in subprocess.check_output(
                                ['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'], text=True, env=self.env)
                             else '.m1-heavy.lock'))
        slot.mkdir()
        owner = slot / 'owner'
        self.assertIn('local slot name', self.try_release(str(slot)).stderr)
        self.assertIn('missing owner file', self.try_release(slot.name).stderr)
        self.assertTrue(slot.is_dir())
        owner.symlink_to(self.home / 'unreadable-fixture')
        self.assertIn('release refused', self.try_release(slot.name).stderr)
        self.assertTrue(owner.is_symlink())
        owner.unlink()
        for birth, status in [('unreadable-birth', 'unverified'),
                              ('v2:darwin:1.000001' if sys.platform == 'darwin' else 'v2:linux:00:1', 'reused')]:
            with self.subTest(status=status):
                raw = f'pid={os.getpid()}\npid_start={birth}\ntoken={"a" * 32}\nstart=2000-01-01T00:00:00+00:00\n'
                owner.write_text(raw)
                # Both are faults in the stored record, so neither refusal offers a retry.
                reason = 'no matching run receipt' if status == 'reused' else 'invalid PID or process birth token'
                refusal = self.try_release(slot.name).stderr
                self.assertIn(reason, refusal)
                self.assertNotIn('try again later', refusal)
                self.assertEqual(raw, owner.read_text())

    def test_foreign_slot_never_removed(self):
        slot = self.home/'.m1-heavy.lock'; slot.mkdir()
        (slot/'foreign').write_text('untouched')
        (slot/'owner.json').write_text('legacy record is not owner')
        result, _, err = self.finish(self.launch('raise SystemExit(99)'))
        self.assertEqual(result,75,err)
        self.assertIn('WAIT',err)
        self.assertEqual((slot/'foreign').read_text(),'untouched')

    def test_secondary_and_one_lock(self):
        primary = self.home/'.m4-heavy.lock'; primary.mkdir()
        legacy = self.home/'.local/state/golems/heavy-suite.lock'
        legacy.parent.mkdir(parents=True)
        with legacy.open('a+') as stream:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result, out, err = self.finish(self.launch('from pathlib import Path; from datetime import datetime; '
                'p=Path.home(); lines=(p/".m4-heavy-2.lock/owner").read_text().splitlines(); r=dict(line.split("=",1) for line in lines); '
                'assert list(r)==["lane","worker","start","pid","token","cmd","pid_start","run_seconds"] and len(lines)==8; '
                'assert float(r["run_seconds"])==3600.05; assert r["lane"]=="fixture" and int(r["pid"])>0 and r["worker"] and r["cmd"]; assert datetime.fromisoformat(r["start"]).utcoffset().total_seconds()==0; assert r["pid_start"].startswith("v2:"); '
                'assert not list((p/".local/state/golems").glob("*.slot*.lock")); print("owned")',host='m4'))
        self.assertEqual(result,0,err); self.assertIn('owned',out)
        self.assertTrue(primary.is_dir()); self.assertFalse((self.home/'.m4-heavy-2.lock').exists())
        self.assertIn('gate missing',err)
        log=(self.home/'.m4-heavy.log').read_text()
        self.assertIn('fixture took ',log); self.assertIn('fixture released ',log)
        self.assertIn('gate missing',log)

    def test_missing_gate_log_failure_preserves_execution(self):
        # A bad log path must leave the notice on stderr and still release our slot.
        (self.home/'.m4-heavy.log').mkdir()
        result,_,err=self.finish(self.launch(host='m4'))
        self.assertEqual(result,0,err)
        self.assertIn('gate missing',err)
        self.assertIn('WARNING lane log unavailable',err)
        self.assertFalse((self.home/'.m4-heavy.lock').exists())

    def test_gate_waits_and_retries(self):
        gate=self.home/'.local/bin/m4-heavy-gate'; gate.parent.mkdir(parents=True)
        for code in (1,2):
            gate.write_text(f'#!/bin/sh\nexit {code}\n'); gate.chmod(0o700)
            result,_,err=self.finish(self.launch(host='m4'))
            self.assertEqual(result,75,err); self.assertIn('WAIT',err)
            self.assertIn('last=load ahead_start=0 ahead_end=0',err)
            self.assertNotIn('WARNING max-load=',err)
            self.assertFalse((self.home/'.m4-heavy.lock').exists())
        gate.write_text('#!/bin/sh\nexit 0\n')
        self.assertEqual(self.finish(self.launch(host='m4'))[0],0)

    def test_release_exit_and_watchdog(self):
        for source,limit,expected in [('pass','8',0),('raise SystemExit(7)','8',7),
            ('import time; x=bytearray(260*1024*1024); time.sleep(10)','.2',125)]:
            result,_,err=self.finish(self.launch(source,limit=limit))
            self.assertEqual(result,expected,err)
            self.assertFalse((self.home/'.m1-heavy.lock').exists())

    def test_signals_release_slot(self):
        for sig in (signal.SIGTERM,signal.SIGINT):
            ready=self.home/'ready'
            child=self.launch('from pathlib import Path; import time; (Path.home()/"ready").touch(); time.sleep(10)')
            try:
                deadline=time.monotonic()+5
                while not ready.exists() and child.poll() is None and time.monotonic()<deadline: time.sleep(.02)
                self.assertTrue(ready.exists())
                child.send_signal(sig)
                result,_,err=self.finish(child)
                self.assertEqual(result,128+sig,err)
                self.assertFalse((self.home/'.m1-heavy.lock').exists())
                ready.unlink()
            finally:
                if child.poll() is None: child.terminate(); self.finish(child)

    def test_wait_then_admit(self):
        slot=self.home/'.m1-heavy.lock'; slot.mkdir()
        child=self.launch(wait='3')
        try:
            # Observe WAIT before releasing the foreign, ownerless fixture.
            lines=[]
            while True:
                line=child.stderr.readline(); lines.append(line)
                if 'WAIT' in line or not line: break
            self.assertIn('WAIT',''.join(lines))
            self.assertTrue(slot.is_dir()); slot.rmdir()
            result,_,err=self.finish(child)
            self.assertEqual(result,0,err)
            self.assertFalse(slot.exists())
        finally:
            if child.poll() is None: child.terminate(); self.finish(child)

    def assert_slots_released(self):
        # History writers keep a stable file lock across log replacements.
        self.assertFalse([p for p in self.home.glob('.*heavy*.lock')
                          if not (p.name in ('.m1-heavy.jsonl.lock', '.m4-heavy.jsonl.lock') and p.is_file())])

    def test_no_bypass_or_nested_lock(self):
        for key in ('GOLEMS_HEAVY_FORCE','GOLEMS_HEAVY_SUITE_HELD'):
            self.env[key]='1'
            result,_,err=self.finish(self.launch(entry=True))
            self.assertEqual(result,75,err)
            del self.env[key]
        self.assert_slots_released()

    def test_ownership_changes_refuse_release(self):
        from unittest.mock import patch
        sys.path.insert(0,str(HOOKS))
        import heavy_lane
        for change in ('token','pid','pid_start','missing-owner','owner-inode','directory','extra-file'):
            with patch.dict(os.environ,{'HOME':str(self.home)}), patch.object(heavy_lane.watchdog,'lane_host',return_value='m1'):
                slot=heavy_lane.LaneSlot('fixture',['test'],lambda _:None)
                slot.acquire(.01,time.monotonic()+1)
                path=slot.path
                if change in ('token','pid','pid_start'):
                    owner=path/'owner'
                    record=owner.read_text().splitlines()
                    owner.write_text('\n'.join(f'{change}=foreign' if line.startswith(change+'=') else line for line in record)+'\n')
                elif change=='missing-owner': (path/'owner').unlink()
                elif change=='owner-inode':
                    replacement=path/'replacement'
                    replacement.write_text((path/'owner').read_text())
                    replacement.replace(path/'owner')
                elif change=='directory':
                    path.rename(self.home/'original')
                    path.mkdir()
                else: (path/'foreign').touch()
                slot.release()
                self.assertTrue(path.is_dir())
                # Delete only explicitly created fixture entries.
                for name in ('owner','foreign'):
                    (path/name).unlink(missing_ok=True)
                path.rmdir()
        original=self.home/'original'
        (original/'owner').unlink(); original.rmdir()

    def test_owner_write_failure_cleans_created_directory(self):
        from unittest.mock import patch
        sys.path.insert(0,str(HOOKS))
        import heavy_lane
        with patch.dict(os.environ,{'HOME':str(self.home)}), patch.object(heavy_lane.watchdog,'lane_host',return_value='m1'), patch.object(heavy_lane,'write_owner',side_effect=OSError('injected')):
            result=heavy_lane.run('fixture',['test'],.01,time.monotonic()+1,lambda _:99,lambda _:None)
        self.assertEqual(result,75)
        self.assertFalse((self.home/'.m1-heavy.lock').exists())

    def test_cancel_wait_preserves_foreign(self):
        slot=self.home/'.m1-heavy.lock'; slot.mkdir()
        child=self.launch(wait='10')
        try:
            while True:
                line=child.stderr.readline()
                if 'WAIT' in line or not line: break
            child.terminate()
            self.assertEqual(self.finish(child)[0],143)
            self.assertTrue(slot.is_dir())
        finally:
            if child.poll() is None: child.terminate(); self.finish(child)

    def test_notice_never_swallows_a_cancel(self):
        import importlib.util
        from unittest.mock import patch
        sys.path.insert(0,str(HOOKS))
        import heavy_lane
        spec=importlib.util.spec_from_file_location('cancel_notice_suite',HOOKS/'heavy-suite.py')
        suite=importlib.util.module_from_spec(spec); spec.loader.exec_module(suite)
        class Cancelling:
            def write(self,text): return len(text)
            def flush(self): signal.raise_signal(signal.SIGTERM)
        previous=signal.signal(signal.SIGTERM,heavy_lane.interrupted)
        try:
            with patch.object(sys,'stderr',Cancelling()), self.assertRaises(heavy_lane.Cancelled) as caught:
                suite.notice('WAIT fixture')
        finally: signal.signal(signal.SIGTERM,previous)
        self.assertEqual(caught.exception.signum,signal.SIGTERM)

    def cancel_while_printing(self, words):
        """Run a lane job whose stderr sends SIGTERM to it from inside the flush of the first line with these words."""
        ran=self.home/'ran'
        prelude=dedent(f'''\
            import signal, sys
            class Cancelling:
                def __init__(self, stream): self.stream, self.text, self.sent = stream, '', False
                def write(self, text): self.text += text; return self.stream.write(text)
                def flush(self):
                    self.stream.flush()
                    text, self.text = self.text, ''
                    if {words!r} in text and not self.sent:
                        self.sent = True
                        signal.raise_signal(signal.SIGTERM)
                def __getattr__(self, name): return getattr(self.stream, name)
            sys.stderr = Cancelling(sys.stderr)
            ''')
        result,_,err=self.finish(self.launch(f'open({str(ran)!r},"w").close()',prelude=prelude))
        self.assertIn(words,err)
        self.assertEqual(result,143,err)
        self.assertNotIn('Traceback',err)
        self.assertFalse(ran.exists(),'the cancelled job must not run')
        self.assertEqual([path.name for path in (self.home/'.m1-heavy.queue').iterdir()],['guard'])

    def test_cancel_inside_wait_notice_preserves_foreign(self):
        slot=self.home/'.m1-heavy.lock'; slot.mkdir(); (slot/'owner').write_text('foreign')
        self.cancel_while_printing('WAIT ')
        self.assertEqual([path.name for path in slot.iterdir()],['owner'])
        self.assertEqual((slot/'owner').read_text(),'foreign')

    def test_cancel_inside_refusal_notice_is_still_a_cancel(self):
        slot=self.home/'.m1-heavy.lock'; slot.mkdir()
        self.cancel_while_printing('lane admission failed')
        self.assertTrue(slot.is_dir())

    def test_cancel_inside_took_notice_releases_own_slot(self):
        self.cancel_while_printing(' took ')
        self.assertFalse((self.home/'.m1-heavy.lock').exists())

    def cancel_at_mask(self, *gates, every=False, sig=signal.SIGTERM, host='m1', withheld=False, foreign=False, teardown=None):
        """Run a lane job that gets `sig` at an exact step of a real pthread_sigmask call in LaneSlot.

        A gate is (method, step). 'early': the signal lands before the block. 'entering': CPython noticed it just
        before the block and runs its handler as pthread_sigmask returns, with the signals already blocked.
        'pending': it lands inside the blocked part, so its handler runs at the restore. The first arrival at a gate
        sends one signal, with `every` each arrival does. `foreign` puts another holder's directory at the slot path
        at the first gate. `teardown` sends a SIGHUP too as run() ends: just before it blocks signals ('block') or puts
        back handler number n; 'both' sends SIGINT and SIGHUP together. The slot must end free (or still foreign),
        with the caller's handlers and signal mask back. Returns the stderr and whether the job ran.
        """
        slot,ran,reached=self.home/f'.{host}-heavy.lock',self.home/'ran',self.home/'gates'
        for path in (slot/'owner',ran,reached): path.unlink(missing_ok=True)
        if slot.exists(): slot.rmdir()
        prelude=dedent(f'''\
            import pathlib, signal, sys
            sys.path.insert(0, {str(HOOKS)!r})
            import heavy_lane
            home, sig, sent = pathlib.Path.home(), signal.Signals({int(sig)}), []
            set_mask = signal.pthread_sigmask
            def gated(how, signals):
                method = sys._getframe(1).f_code.co_name
                if method == 'run' and how == signal.SIG_BLOCK and signals and sent and {teardown == 'block'}:
                    signal.raise_signal(signal.SIGHUP)
                steps = ('early', 'entering') if how == signal.SIG_BLOCK else ('pending',)
                step = next((step for step in steps if (method, step) in {gates!r}), None)
                if step is None or sent and not {every!r}: return set_mask(how, signals)
                sent.append(step)
                with (home/'gates').open('a') as log: log.write(f'{{method}} {{step}}\\n')
                slot = home/'.{host}-heavy.lock'
                if {foreign!r} and len(sent) == 1:
                    if slot.exists(): slot.rename(home/'original')
                    slot.mkdir(); (slot/'owner').write_text('foreign')
                if step == 'entering':
                    mask = set_mask(how, signals)
                    signal.getsignal(sig)(sig, None)
                    return mask
                signal.raise_signal(sig)
                return set_mask(how, signals)
            signal.pthread_sigmask = gated
            run, set_handler, restored = heavy_lane.run, signal.signal, []
            def handlers(): return [signal.getsignal(each) for each in heavy_lane.SIGNALS]
            def checked_run(*args):
                before = handlers()
                def restore(signum, handler):
                    if handler in before and sys._getframe(1).f_code is run.__code__:
                        restored.append(signum)
                        if len(restored) - 1 == {teardown!r}: signal.raise_signal(signal.SIGHUP)
                        if len(restored) == 1 and {teardown == 'both'}:
                            for each in (signal.SIGINT, signal.SIGHUP): signal.raise_signal(each)
                    return set_handler(signum, handler)
                signal.signal = restore
                try: return run(*args)
                finally:
                    blocked = set_mask(signal.SIG_BLOCK, ()).intersection(heavy_lane.SIGNALS)
                    (home/'after').write_text(f'handlers back: {{handlers() == before}}, blocked: {{len(blocked)}}')
            heavy_lane.run = checked_run
            if {withheld!r}:
                reasons = iter([None])
                heavy_lane.primary_withhold_reason = lambda *_: next(reasons, 'withheld by the fixture')
            ''')
        status,_,err=self.finish(self.launch(f'open({str(ran)!r},"w").close()',wait='10',host=host,prelude=prelude))
        self.assertTrue(reached.exists(),err)
        if foreign: self.assertEqual((slot/'owner').read_text(),'foreign')
        else: self.assertFalse(slot.exists(),'the slot is still held by a process that ended')
        self.assertEqual(len(reached.read_text().splitlines()),2 if every else 1)
        last={None:(sig,),'both':(signal.SIGINT,signal.SIGHUP)}.get(teardown,(signal.SIGHUP,))
        self.assertIn(status,[128+each for each in last],err)
        self.assertNotIn('Traceback',err)
        self.assertEqual([path.name for path in (self.home/f'.{host}-heavy.queue').iterdir()],['guard'])
        self.assertEqual((self.home/'after').read_text(),'handlers back: True, blocked: 0')
        return err,ran.exists()

    def test_cancel_while_the_handlers_are_put_back(self):
        for teardown in ('block',0,1,2,'both'):
            with self.subTest(teardown=teardown):
                err,_=self.cancel_at_mask(('release','early'),teardown=teardown)
                self.assertEqual(err.count('fixture released '),1,err)

    def test_cancel_as_the_job_ends_releases_own_slot(self):
        for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):
            # Only 'early' can repeat: at 'entering' the signals are blocked already.
            for step,every in (('early',False),('early',True),('entering',False)):
                with self.subTest(sig=sig.name,step=step,every=every):
                    err,ran=self.cancel_at_mask(('release',step),every=every,sig=sig)
                    self.assertEqual(err.count('fixture released '),1,err)
                    self.assertTrue(ran)

    def test_cancel_as_a_withheld_slot_is_returned_releases_it(self):
        for every in (False,True):
            with self.subTest(every=every):
                err,ran=self.cancel_at_mask(('release','early'),every=every,host='m4',withheld=True)
                self.assertEqual(err.count('fixture released '),1,err)
                self.assertFalse(ran,'the cancelled job must not run')

    def test_cancel_as_the_slot_is_taken_leaves_none_held(self):
        for step in ('early','entering','pending'):
            with self.subTest(step=step):
                err,ran=self.cancel_at_mask(('take',step))
                self.assertEqual(err.count('fixture released '),step=='pending',err)
                self.assertFalse(ran,'the cancelled job must not run')

    def test_second_cancel_while_the_first_unwinds_still_releases(self):
        err,ran=self.cancel_at_mask(('take','pending'),('release','early'),every=True)
        self.assertEqual(err.count('fixture released '),1,err)
        self.assertFalse(ran,'the cancelled job must not run')

    def test_cancel_near_release_never_frees_another_holder(self):
        # 'early': replaced before our release. 'pending': the next holder took the path right after our release.
        for step in ('early','pending'):
            with self.subTest(step=step):
                err,_=self.cancel_at_mask(('release',step),foreign=True)
                self.assertEqual('WARNING lane directory replaced; refusing release' in err,step=='early',err)

    def test_nested_suite_reuses_lane(self):
        helper = str(HOOKS / 'heavy-suite.py')
        source=(f'import subprocess,sys; from pathlib import Path; '
            f'r=subprocess.run([sys.executable,{helper!r},"--",sys.executable,"-c","pass"]); '
            'assert r.returncode==0; assert not list((Path.home()/".local/state/golems").glob("*lock"))')
        result,_,err=self.finish(self.launch(source))
        self.assertEqual(result,0,err)

    def test_owner_values_stay_on_single_lines(self):
        from unittest.mock import patch
        sys.path.insert(0,str(HOOKS))
        import heavy_lane
        with patch.dict(os.environ,{'HOME':str(self.home),'GOLEMS_HEAVY_WORKER':'worker=one\ninjected=value'}), patch.object(heavy_lane.watchdog,'lane_host',return_value='m4'):
            slot=heavy_lane.LaneSlot('lane\r\ntwo',['printf','a=b\nc'],lambda _:None)
            try:
                slot.acquire(.01,time.monotonic()+1)
                with (slot.path/'owner').open() as stream: record=heavy_lane.read_owner(stream)
                self.assertEqual(list(record),['lane','worker','start','pid','token','cmd','pid_start'])
                self.assertEqual(record['worker'],'worker=one\\ninjected=value')
                self.assertNotIn('\n',record['cmd'])
                self.assertNotIn('\r',record['lane'])
            finally: slot.release()
            self.assertFalse((self.home/'.m4-heavy.lock').exists())

    def test_host_detection(self):
        from unittest.mock import patch
        sys.path.insert(0,str(HOOKS))
        import heavy_watchdog
        for brand, expected in [('Apple M1 Pro','m1'),('Apple M4 Max','m4')]:
            with patch.object(heavy_watchdog.sys,'platform','darwin'), patch.object(subprocess,'check_output',return_value=brand):
                self.assertEqual(heavy_watchdog.lane_host(),expected)

    def slow_ps(self):
        # A `ps` that cannot answer within the watchdog's timeout, like one starved of memory.
        bin_dir = self.home / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'ps').write_text('#!/bin/sh\ntouch "$HOME/ps-started"\nexec sleep 30\n')
        (bin_dir / 'ps').chmod(0o755)
        self.env['PATH'] = f'{bin_dir}{os.pathsep}{os.defpath}'
        return self.home / 'ps-started'

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS reads memory natively')
    def test_slow_ps_does_not_stop_healthy_job(self):
        started = self.slow_ps()
        # A long admission wait: under load the real wrapper's reservation probe can be slow, which is not this test.
        result, _, err = self.finish(self.launch('import time; time.sleep(3); raise SystemExit(7)', wait='10', entry=True))
        self.assertEqual(result, 7, err)
        self.assertIn('SUITE START', err)
        self.assertIn('reason=child-exit cleanup=ok', err)
        self.assertFalse(started.exists(), 'a memory reading started ps on macOS')
        self.assert_slots_released()

    def test_broken_stderr_keeps_exit_code(self):
        # The reader of heavy-run's stderr is gone, so every notice fails with EPIPE. Reporting can never change
        # the job's result or skip its cleanup: the job's own exit code comes back and the slot is released.
        child = self.launch('import time; time.sleep(1); raise SystemExit(7)', wait='10', entry=True)
        child.stderr.close()
        child.stdout.read()
        self.assertEqual(child.wait(timeout=30), 7)
        child.stdout.close()
        self.assert_slots_released()

    def test_entry_point(self):
        result,_,err=self.finish(self.launch(entry=True))
        self.assertEqual(result,0,err)
        missing = sys.platform != 'darwin' or (self.home/'.m4-heavy.log').exists()
        self.assertEqual('gate missing' in err, missing)
        self.assertEqual(any('gate missing' in log.read_text() for log in self.home.glob('.*heavy.log')), missing)
        self.assert_slots_released()

class PressureTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HOOKS))
        import heavy_lane as lane
        self.lane = lane
        self.platform = self.enterContext(patch.object(lane, 'sys', wraps=sys))
        self.platform.platform = 'darwin'
        (ROOT/'docs.local').mkdir(exist_ok=True)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT/'docs.local')))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(patch.object(lane.watchdog, 'lane_host', return_value='m1'))
        self.lines = []
        self.slot = lane.LaneSlot('fixture', ['true'], self.lines.append)
        # A fraction here makes 30 added seconds round to slightly more or less than 30.
        self.now = float(int(time.monotonic()))
        clock = self.enterContext(patch.object(lane, 'time', wraps=time))
        clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = self.advance
        self.level, self.load, self.pages = 1, 0, 5000
        self.boot = 'cpu load average\nus sy id 1m 5m 15m\n10 10 80 20.0 15.0 10.0\n'
        self.interval = '30 20 50 20.0 15.0 10.0\n'
        self.idle_reads = 0
        self.enterContext(patch.object(os, 'getloadavg', lambda: (self.load, 0, 0)))
        self.read = self.enterContext(patch.object(subprocess, 'check_output', side_effect=self.sample))
        self.gate = self.home/'gate'

    def advance(self, seconds):
        self.now += seconds

    def sample(self, cmd, **kwargs):
        if cmd[0] == '/usr/sbin/iostat':
            self.assertEqual(cmd, ['/usr/sbin/iostat', '-n', '0', '-w', '2', '-c', '2'])
            self.idle_reads += 1
            timeout = kwargs['timeout']
            self.advance(min(timeout, 2))
            if timeout < 2:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return self.boot + self.interval
        if cmd[0] == '/usr/bin/vm_stat':
            return f'Swapins: 7000.\nSwapouts: {self.pages}.\n'
        self.assertEqual(cmd, ['/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'])
        return str(self.level)

    def allowed(self):
        return self.slot.pressure_ok(self.gate, self.now+100)

    def blocked(self, detail):
        self.addCleanup(self.slot.release)
        with self.assertRaises(ValueError) as caught:
            self.slot.acquire(5, self.now+10)
        self.assertIn(detail, str(caught.exception))
        self.assertIn('WAIT '+detail, self.lines)

    def test_load(self):
        self.load = 20
        self.assertTrue(self.allowed())
        self.assertEqual(self.idle_reads, 1)
        self.interval = '30 20.1 49.9 20.0 15.0 10.0'
        self.assertFalse(self.allowed())
        self.assertEqual(self.idle_reads, 2)
        self.assertEqual(self.slot.pressure_detail, 'load 20.0 (limit 20) with 49.9% idle (needs 50%)')

    def test_low_load_skips_idle(self):
        self.load = 19.9
        self.assertTrue(self.allowed())
        self.assertEqual(self.idle_reads, 0)

    def test_just_below_load_ceiling(self):
        self.load = 59.9
        with self.subTest(idle=90):
            self.interval = '5 5 90 59.9 15 10'
            self.assertTrue(self.allowed())
            self.assertEqual(self.idle_reads, 1)
        self.advance(5)
        with self.subTest(idle=49.9):
            self.interval = '30 20.1 49.9 59.9 15 10'
            self.assertFalse(self.allowed())
            self.assertEqual(self.slot.pressure_detail, 'load 59.9 (limit 20) with 49.9% idle (needs 50%)')
            self.assertEqual(self.idle_reads, 2)

    def test_load_ceiling(self):
        self.load = 60
        self.interval = '5 5 90 60.0 15.0 10.0'
        self.blocked('load 60.0 (limit 60)')

    def test_invalid_idle(self):
        self.load = 25
        bad_rows = ('', 'broken', '30 20 50', '30 20 nan 25 15 10',
                    '30 20 101 25 15 10', '30 20 50 25 15 10 extra', '40 40 10 25 15 10')
        readings = [(self.boot, row) for row in bad_rows]
        readings.append(('disk0 ' + self.boot, self.interval))
        for self.boot, self.interval in readings:
            with self.subTest(reading=self.boot + self.interval):
                self.assertFalse(self.allowed())
                self.assertRegex(self.slot.pressure_detail, r'^reading failed: .*iostat')
            self.advance(60)

    def test_missing_iostat(self):
        self.load = 25
        self.read.side_effect = ['Swapouts: 100.', 'Swapouts: 100.', '1', FileNotFoundError('iostat')]
        self.assertFalse(self.allowed())
        self.assertIn('reading failed: iostat', self.slot.pressure_detail)

    def test_idle_deadline(self):
        self.load = 25
        self.assertFalse(self.slot.pressure_ok(self.gate, self.now+3))
        self.assertEqual(self.slot.pressure_detail, 'wait expired during pressure reading')
        self.assertIsNone(self.slot.failed_since)

    def test_line_has_time_for_both_samples(self):
        self.load = 25
        with self.lane.heavy_queue.waiting(self.home/'.m1-heavy.queue', 1, time.monotonic()+60):
            with patch('builtins.print') as output:
                self.lane.show_line(True)
            self.assertIn('A slot is free', json.loads(output.call_args.args[0])['reason'])

    def test_high_idle_does_not_override_pressure(self):
        self.load = 25
        self.interval = '5 5 90 25 15 10'
        self.assertTrue(self.allowed())
        self.level = 2
        self.assertFalse(self.allowed())
        self.assertIn('memory pressure', self.slot.pressure_detail)
        self.level = 1
        self.advance(30)
        self.pages += 2000
        self.assertFalse(self.allowed())
        self.assertIn('swapouts', self.slot.pressure_detail)
        self.assertEqual(self.idle_reads, 1)

    def test_memory(self):
        self.level = 2
        self.blocked('memory pressure level 2 (1 = normal)')
        self.level = 1
        self.advance(5)
        self.assertTrue(self.allowed())

    def test_swap(self):
        start = self.now
        self.assertTrue(self.allowed())
        self.assertEqual(self.now-start, 2)
        for delta, ok in [(1000, False), (999, True)]:
            self.advance(30)
            self.pages += delta
            before = self.now
            self.assertEqual(self.allowed(), ok)
            self.assertEqual(self.now, before)

    def test_swap_burst_after_quiet(self):
        self.assertTrue(self.allowed())
        self.window('m1', end=60)
        self.assertFalse(self.allowed())
        self.advance(3600)
        self.window('m1', -60, 0)
        # 50,000 swapouts in 30 seconds, continuing at that rate through the next sample.
        self.advance(30)
        self.pages += 50000

        def continue_burst(seconds):
            self.advance(seconds)
            self.pages += 3334

        self.lane.time.sleep.side_effect = continue_burst
        self.assertFalse(self.allowed())
        self.assertIn('3334 swapouts', self.slot.pressure_detail)

    def test_first_swap(self):
        self.read.side_effect = ['Swapouts: 100.', 'Swapouts: 167.', '1']
        self.assertFalse(self.allowed())
        self.assertIn('67 swapouts', self.slot.pressure_detail)

    def test_failure(self):
        self.read.side_effect = OSError('broken reading')
        self.blocked('reading failed: broken reading')
        for second in range(10, 600, 10):
            self.assertFalse(self.allowed())
            self.advance(10)
        self.assertEqual(self.read.call_count, 10)
        self.assertTrue(self.allowed())
        self.assertTrue(self.allowed())
        self.assertEqual(self.read.call_count, 11)
        self.advance(60)
        self.assertTrue(self.allowed())
        self.assertEqual(sum('WARNING' in line for line in self.lines), 1)

    def test_short_deadline(self):
        self.assertFalse(self.slot.pressure_ok(self.gate, self.now+1))
        self.assertIn('expired', self.slot.pressure_detail)

    def test_expired_sample_interval_does_not_start_another_probe(self):
        self.read.side_effect = ['Swapouts: 100.', subprocess.TimeoutExpired('vm_stat', .001)]
        self.assertFalse(self.slot.pressure_ok(self.gate, self.now+.3))
        self.assertEqual(self.slot.pressure_detail, 'wait expired during pressure reading')
        self.assertEqual(self.read.call_count, 1)
        self.assertIsNone(self.slot.failed_since)

    def test_recovery(self):
        self.read.side_effect = lambda *a, **kw: 'unparseable'
        self.assertFalse(self.allowed())
        self.advance(60)
        self.read.side_effect = self.sample
        self.assertTrue(self.allowed())
        self.advance(600)
        self.read.side_effect = OSError()
        self.assertFalse(self.allowed())

    def test_linux(self):
        self.platform.platform = 'linux'  # Linux uses the m1 slot namespace.
        (self.home/'.m1-heavy.quiet').write_text('bad')
        self.assertTrue(self.allowed())
        self.read.assert_not_called()
        self.assertFalse(self.lines)

    def window(self, host, start=-1, end=10):
        self.slot.host = host
        now = datetime.now(timezone.utc)
        until = now + timedelta(minutes=end)
        path = self.home/f'.{host}-heavy.quiet'
        path.write_text(json.dumps({'from': (now+timedelta(minutes=start)).isoformat(),
                                   'until': until.isoformat(), 'who': 'fixture', 'why': 'timing'}))
        return until.astimezone().strftime('%H:%M')

    def test_quiet(self):
        for host in ('m1', 'm4'):
            end = self.window(host)
            self.blocked(f'quiet until {end} for fixture: timing')
            self.window(host, 5, 15)
            self.assertTrue(self.allowed())

    def test_invalid(self):
        for host in ('m1', 'm4'):
            for start, end, message in [(-10, -1, 'expired'), (-1, 240, '4 hours'), (0, 0, 'unreadable')]:
                self.window(host, start, end)
                if not end:
                    (self.home/f'.{host}-heavy.quiet').write_text('{')
                self.lines.clear()
                for _ in range(2):
                    self.advance(5)
                    self.assertTrue(self.allowed())
                self.assertEqual(len(self.lines), 1)
                self.assertIn(message, self.lines[0])

    def test_invalid_fields(self):
        path = self.home/'.m1-heavy.quiet'
        self.window('m1')
        data = json.loads(path.read_text())
        for fields in [{'who': ''}, {'why': ''}, {'from': data['until']},
                       {'from': data['from'].replace('+00:00', '+01:00')},
                       {'until': data['until'].replace('+00:00', '-01:00')}]:
            self.slot.quiet_warning = None
            self.lines.clear()
            path.write_text(json.dumps(data | fields))
            self.assertIsNone(self.slot.quiet_reason())
            self.assertIn('invalid', self.lines[0])

    def test_window_during_probe(self):
        self.slot.host = 'm4'
        def open_window(*args):
            self.window('m4')
        with patch.object(self.lane, 'primary_withhold_reason', side_effect=open_window):
            self.addCleanup(self.slot.release)
            with self.assertRaisesRegex(ValueError, 'quiet until'):
                self.slot.acquire(5, self.now+10)
        self.assertIsNone(self.slot.path)

    def test_writer(self):
        for value, why in [('0', 'timing'), ('241', 'timing'), ('5', ' '), ('oops', 'timing')]:
            with self.assertRaises(ValueError):
                self.lane.set_quiet(value, why, 'fixture')
        self.lane.set_quiet('240', 'timing', 'fixture')
        self.assertIn('fixture', self.slot.quiet_reason())
        self.lane.set_quiet(None, None, 'fixture')
        self.assertIsNone(self.slot.quiet_reason())

    def test_flags(self):
        (self.home/'sitecustomize.py').write_text(
            f'import sys, types\nsys.path.insert(0, {str(HOOKS)!r})\nimport heavy_lane\n'
            'heavy_lane.sys = types.SimpleNamespace(platform="darwin")\n'
            'heavy_lane.watchdog.lane_host = lambda: "m1"\n')
        def run(*args):
            return subprocess.run([sys.executable, str(HOOKS/'heavy-run'), *args],
                                  env={'HOME': str(self.home), 'PATH': os.defpath, 'PYTHONPATH': str(self.home)},
                                  capture_output=True, text=True, timeout=5)
        result = run('--quiet-until', '15', '--lane', 'fixture', '--why', 'timing')
        self.assertEqual(result.returncode, 0, result.stderr)
        path, = self.home.glob('.*-heavy.quiet')
        data = json.loads(path.read_text())
        self.assertEqual((data['who'], data['why']), ('fixture', 'timing'))
        self.assertEqual(run('--quiet-end').returncode, 0)
        self.assertFalse(path.exists())
        later = (datetime.now()+timedelta(minutes=15)).strftime('%H:%M')
        self.assertEqual(run('--quiet-until', later, '--why', 'clock').returncode, 0)
        self.assertIn(later, self.slot.quiet_reason())
        self.assertNotEqual(run('--quiet-until', '241', '--why', 'long').returncode, 0)

if __name__=='__main__': unittest.main()
