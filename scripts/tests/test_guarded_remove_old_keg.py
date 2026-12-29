"""Fixture-only old-keg tests. Replace the module constant after loading the real script."""
import os
import plistlib
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from . import test_guarded_remove as fixtures
else:
    import test_guarded_remove as fixtures


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+')
class OldKegTests(unittest.TestCase):
    receipt_ns = 1_700_000_000_000_000_000
    stub = fixtures.GuardedRemoveTests.stub
    child_env = fixtures.GuardedRemoveTests.child_env
    run_tool = fixtures.GuardedRemoveTests.run_tool
    preview_id = fixtures.GuardedRemoveTests.preview_id
    receipts_path = fixtures.GuardedRemoveTests.receipts_path
    receipts = fixtures.GuardedRemoveTests.receipts

    def setUp(self):
        fixtures.GuardedRemoveTests.setUp(self)
        self.prefix = self.base / 'brew'
        self.module.KEG_PREFIX = self.prefix
        self.module.KEG_SYSTEM_JOBS = (self.base / 'LaunchAgents', self.base / 'LaunchDaemons')
        self.rack = self.prefix / 'Cellar/brainlayer'
        self.target, self.rollback, self.active = [self.rack / v for v in ('1.6.8', '1.6.9', '1.6.10')]
        for folder in (self.target, self.rollback, self.active):
            folder.mkdir(parents=True)
            receipt = folder / 'INSTALL_RECEIPT.json'
            receipt.write_text('{"time": 1700000000}')
            os.utime(receipt, ns=(self.receipt_ns, self.receipt_ns))
        self.receipt = self.target / 'INSTALL_RECEIPT.json'
        self.program = self.target / 'tool'
        self.program.write_text('installed')
        self.date_file(self.program, -1_000_000_000)
        self.program.chmod(0o444)
        self.opt = self.prefix / 'opt/brainlayer'
        self.linked = self.prefix / 'var/homebrew/linked/brainlayer'
        for link in (self.opt, self.linked):
            link.parent.mkdir(parents=True)
            link.symlink_to(os.path.relpath(self.active, link.parent))
        self.row = dict(kind='old-keg', path=str(self.target), authority='fixture ruling', reason='old release')
        # Only the direct Popen call is fake. run() still executes the lsof fixture.
        self.ps.communicate.return_value = (self.line('/sbin/init'), None)
        for link in (self.opt, self.linked):
            os.utime(link, (1700000000, 1700000000), follow_symlinks=False)

    def line(self, args, offset=10, pid=42):
        stamp = time.strftime('%a %b %e %H:%M:%S %Y', time.gmtime(1700000000 + offset))
        return f'  {pid} 1 {stamp} python {args} private-marker\n'.encode()

    def refused(self, reason, **changes):
        result = self.run_tool([{**self.row, **changes}])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(reason, result.stdout)
        self.assertNotIn('private-marker', result.stdout + result.stderr)
        self.assertTrue(self.target.exists())

    def preview(self):
        result = self.run_tool([self.row])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.preview_id(result)

    def stopped(self, preview, reason):
        result = self.run_tool([self.row], '--apply', '--preview', preview)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stdout + result.stderr)
        self.assertNotIn('private-marker', result.stdout + result.stderr)
        self.assertTrue(self.program.exists())

    def test_remove_read_only_numeric_order(self):
        cache = self.target / '__pycache__'
        cache.mkdir()
        (cache / 'late.pyc').write_bytes(b'cache')
        (self.target / 'alias').symlink_to('tool')
        result = self.run_tool([self.row], '--apply', '--preview', self.preview())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.rollback.is_dir())
        self.assertEqual(self.opt.resolve(), self.active)

    def fail_tool_unlink(self):
        preview = self.preview()
        unlink = os.unlink

        def stop(name, **kwargs):
            if name == 'tool':
                raise OSError('fixture payload failure')
            unlink(name, **kwargs)

        with mock.patch.object(os, 'unlink', stop):
            self.stopped(preview, 'fixture payload failure')
        start, failed = self.receipts()[-2:]
        self.assertEqual((start['verdict'], failed['verdict']), ('STARTED', 'FAILED'))
        self.assertEqual(failed['preview'], preview)
        return failed

    def test_first_payload_failure(self):
        failed = self.fail_tool_unlink()
        self.assertTrue(self.receipt.is_file(), 'first payload failure lost the install receipt')
        self.assertFalse(failed['during_removal'])
        self.assertNotIn('unfinished removal', self.run_tool([self.row]).stdout)

    def test_partial_payload_retry(self):
        first = self.target / 'lib'
        first.mkdir()
        (first / 'data').write_text('payload')
        self.date_file(first / 'data', -1)
        original = self.receipt.read_bytes()
        failed = self.fail_tool_unlink()
        self.assertFalse(first.exists())
        self.assertTrue(failed['during_removal'], 'partial keg lost its retry state')
        self.assertEqual(self.receipt.read_bytes(), original)
        self.assertNotIn('by hand', failed['why'])
        warning = f"unfinished removal from preview {failed['preview']}"
        self.processes.append((42, str(self.program)))
        blocked = self.run_tool([self.row])
        self.assertEqual(blocked.returncode, 1)
        self.assertIn('process 42', blocked.stdout)
        self.assertIn(warning, blocked.stdout)
        self.processes.pop()
        retry = self.run_tool([self.row])
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertIn('continues an ' + warning, retry.stdout)
        applied = self.run_tool([self.row], '--apply', '--preview', self.preview_id(retry))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(self.receipts()[-1]['retry_of'], failed['preview'])
        self.assertFalse(self.target.exists())

    def test_late_payload_keeps_receipt(self):
        preview = self.preview()
        unlink = os.unlink
        late = self.target / 'late'

        def arrive(name, **kwargs):
            unlink(name, **kwargs)
            if name == 'tool':
                late.write_text('new file')

        with mock.patch.object(os, 'unlink', arrive):
            result = self.run_tool([self.row], '--apply', '--preview', preview)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(late.read_text(), 'new file')
        self.assertTrue(self.receipt.is_file(), 'late payload lost the install receipt')
        self.assertTrue(self.receipts()[-1]['during_removal'])

    def test_last_folder_failure_asks_for_a_look(self):
        preview = self.preview()
        with mock.patch.object(os, 'rmdir', side_effect=OSError('fixture folder failure')):
            result = self.run_tool([self.row], '--apply', '--preview', preview)
        self.assertEqual(result.returncode, 1)
        self.assertIn('look at the folder by hand', result.stdout + result.stderr)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_shape(self):
        for path in (self.base / 'Cellar/brainlayer/1.6.8', self.prefix / 'Cellar/other/1.6.8',
                     self.rack / '1.6.8_1', self.rack / '1.6', self.target / '1.2.3'):
            with self.subTest(path=path):
                self.refused('approved Cellar', path=str(path))

    def test_authority_and_scope(self):
        self.preview()
        self.refused('authority', authority=' ')
        self.refused('outside the home', kind='cache')
        self.refused('unknown field', prefix=str(self.base))

    def test_owner(self):
        with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
            result, = self.module.evaluate([self.row], self.home, None)
        self.assertEqual(result['verdict'], 'REFUSED')
        self.assertIn('other owner', result['why'])

    def test_parent_link(self):
        moved = self.rack.rename(self.prefix / 'moved')
        self.rack.symlink_to(moved)
        self.refused('symlink')

    def test_rollback(self):
        self.refused('no installed rollback', path=str(self.rollback))

    def test_second_row_rollback(self):
        result = self.run_tool([self.row, {**self.row, 'path': str(self.rollback)}])
        self.assertIn('ELIGIBLE', result.stdout)
        self.assertIn('no installed rollback', result.stdout)

    def test_case(self):
        for path in (self.prefix / 'cellar/brainlayer/1.6.8', self.prefix / 'Cellar/BrainLayer/1.6.8',
                     self.base / 'BREW/Cellar/brainlayer/1.6.8'):
            self.refused('approved Cellar', path=str(path))

    def test_rollback_incomplete(self):
        (self.rollback / 'INSTALL_RECEIPT.json').unlink()
        self.refused('1.6.9/INSTALL_RECEIPT.json')

    def test_active_incomplete(self):
        (self.active / 'INSTALL_RECEIPT.json').unlink()
        self.refused('1.6.10/INSTALL_RECEIPT.json')

    def test_older_active(self):
        for link in (self.opt, self.linked):
            link.unlink()
            link.symlink_to(self.target)
        self.refused('same newer version', path=str(self.active))

    def test_not_a_link(self):
        self.opt.unlink()
        self.opt.mkdir()
        self.refused('expected a link')

    def test_wrong_rack(self):
        other = self.prefix / 'other/1.6.10'
        other.mkdir(parents=True)
        for link in (self.opt, self.linked):
            link.unlink()
            link.symlink_to(other)
        self.refused('same newer version')

    def test_moved_link(self):
        preview = self.preview()
        self.linked.unlink()
        self.linked.symlink_to(self.rollback)
        self.stopped(preview, 'same newer version')

    def test_missing_link(self):
        self.opt.unlink()
        self.refused('opt/brainlayer')

    def test_pinned(self):
        pin = self.prefix / 'var/homebrew/pinned/brainlayer'
        pin.parent.mkdir()
        pin.symlink_to('missing')
        self.refused('pinned')

    def test_open(self):
        self.stub('lsof', 'exit 0')
        self.refused('busy')

    def test_references_before_open_files(self):
        self.stub('lsof', 'exit 0')
        (self.opt.parent / 'alias').symlink_to(self.program)
        self.refused('link leads into target')

    def test_unknown_usage(self):
        self.stub('lsof', 'exit 2')
        self.refused('lsof error')

    def test_started(self):
        preview = self.preview()
        self.processes.append((42, str(self.program)))
        self.stopped(preview, 'process 42')

    def test_script_path(self):
        self.ps.communicate.return_value = (self.line(str(self.program).upper()), None)
        self.refused('process 42 names the target')

    def test_keg_both_spellings(self):
        for root, other in fixtures.process_path_pairs(self.base.name):
            with self.subTest(root=root):
                target = root / 'Cellar/brainlayer/1.6.8'
                program = other / 'Cellar/brainlayer/1.6.8/tool'
                self.ps.communicate.return_value = (self.line(program.parents[1] / '1.6.9/tool'), None)
                self.module.check_keg_processes(target, 0, {})
                self.ps.communicate.return_value = (self.line(program), None)
                with self.assertRaisesRegex(self.module.Refused, 'process 42 names the target'):
                    self.module.check_keg_processes(target, 0, {})

    def test_before_relink(self):
        for args in (self.opt / 'bin/tool', 'BrainLayer-worker'):
            self.ps.communicate.return_value = (self.line(args, -1), None)
            self.refused('process 42 may use an older release')

    def install_command(self, folder):
        command = self.target / folder / 'run.me'
        command.parent.mkdir()
        command.symlink_to('../tool')

    def test_bin_command(self):
        self.install_command('bin')
        self.ps.communicate.return_value = (self.line('/prefix/bin/RUN.ME', -1), None)
        self.refused('process 42 may use an older release')

    def test_sbin_command(self):
        self.install_command('sbin')
        self.ps.communicate.return_value = (self.line('run.me --help', -1), None)
        self.refused('process 42 may use an older release')

    def test_command_after_relink(self):
        self.install_command('bin')
        self.ps.communicate.return_value = (self.line('run.me', 10), None)
        preview = self.preview()
        self.ps.communicate.return_value = (self.line('run.me', -1), None)
        self.stopped(preview, 'process 42 may use an older release')

    def test_command_word(self):
        self.install_command('bin')
        self.ps.communicate.return_value = (self.line('outrun.me run.menu runXme', -1), None)
        self.preview()
        self.ps.communicate.return_value = (self.line('run.me', -1), None)
        self.refused('process 42 may use an older release')

    def test_relink_margin(self):
        for link in (self.opt, self.linked):
            os.utime(link, (1700000020, 1700000020), follow_symlinks=False)
            self.ps.communicate.return_value = (self.line('brainlayer', 24), None)
            self.refused('process 42 may use an older release')
            os.utime(link, (1700000000, 1700000000), follow_symlinks=False)

    def test_script_final_check(self):
        for args, offset in ((self.program, 10), (self.opt, -1), ('brainlayer', -1)):
            clean = self.ps.communicate.return_value
            preview = self.preview()
            self.ps.communicate.side_effect = [clean, (self.line(args, offset), None)]
            self.stopped(preview, 'process 42')
            self.ps.communicate.side_effect = None

    def test_other_versions(self):
        lines = [self.line(self.active), self.line(str(self.target) + '7/tool'),
                 self.line(str(self.target) + '.1/tool'), self.line(self.program, pid=os.getpid()),
                 self.line(self.program, pid=self.ps.pid)]
        self.ps.communicate.return_value = (b''.join(lines), None)
        self.preview()
        self.module.Popen.assert_called_once()

    def test_revision_process_after_relink(self):
        revision = f'{self.target}_1/tool'
        self.ps.communicate.return_value = (self.line(revision), None)
        self.preview()
        self.ps.communicate.return_value = (self.line(revision, -1), None)
        self.refused('process 42 may use an older release')
        for args in (f'{revision} {self.program}', f'{self.target}_1extra/tool', f'{self.target}_/tool'):
            self.ps.communicate.return_value = (self.line(args), None)
            self.refused('process 42 names the target')

    def test_sibling_release_jobs(self):
        path = self.home / 'Library/LaunchAgents/example.plist'
        path.parent.mkdir(parents=True)
        for suffix in ('.1', '_1'):
            with self.subTest(suffix=suffix):
                folder = self.rack / (self.target.name + suffix)
                folder.mkdir()
                (folder / 'tool').write_text('different release')
                sibling = str(folder / 'tool')
                path.write_bytes(plistlib.dumps({'Program': sibling}))
                self.preview()
                path.write_bytes(plistlib.dumps({'ProgramArguments': [sibling, str(self.program)]}))
                self.refused('property list names target')
        path.write_bytes(plistlib.dumps({'Program': f'{self.target}_1extra/tool'}))
        self.refused('property list names target')

    def test_sibling_release_in_both_spellings(self):
        for place, other in (('/var/none', '/private/var/none'), ('/private/var/none', '/var/none')):
            target = Path(place) / '1.6.8'
            for start in (place, other):
                with self.subTest(target=place, start=start):
                    self.assertFalse(self.module.names_keg(target, f'{start}/1.6.8_1/tool'))
                    self.assertTrue(self.module.names_keg(target, f'{start}/1.6.8/tool'))
                    self.assertTrue(self.module.names_keg(target, f'/x{start}/1.6.8_1/tool'))
        self.assertTrue(self.module.names_keg(Path('/opt/none/1.6.8'), '/private/opt/none/1.6.8_1/tool'))

    def test_sibling_release_alias_refuses(self):
        sibling = self.rack / '1.6.8_1'
        sibling.symlink_to(self.target)
        self.ps.communicate.return_value = (self.line(sibling / 'tool'), None)
        self.refused('process 42 names the target')
        self.ps.communicate.return_value = (self.line('/sbin/init'), None)
        path = self.home / 'Library/LaunchAgents/example.plist'
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({'Program': str(sibling / 'tool')}))
        self.refused('property list names target')
        sibling.unlink()
        sibling.mkdir()
        (sibling / 'Tool').symlink_to(self.program)
        path.write_bytes(plistlib.dumps({'Program': str(sibling / 'Tool')}))
        self.refused('property list names target')
        nested = self.home / 'links' / self.rack.relative_to('/') / sibling.name
        nested.parent.mkdir(parents=True)
        for link in (nested, self.rack / '1.6.8_1 old', sibling / "it's"):
            link.symlink_to(self.target)
            path.write_bytes(plistlib.dumps({'Program': str(link / 'other')}))
            self.refused('property list names target')
            link.unlink()

    def test_process_clock(self):
        child = subprocess.Popen(['/bin/sleep', '30'], env={})
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)

        def own_child(argv, **options):
            return subprocess.Popen(['/bin/ps', '-ww', *argv[-2:], '-p', str(child.pid)], **options)

        self.module.Popen = own_child
        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, TZ='Etc/GMT+11'):
            time.tzset()
            [(pid, started, _)] = self.module.process_commands('old-keg', {})
        self.assertEqual(pid, child.pid)
        self.assertAlmostEqual(started, time.time(), delta=5)

    def test_ps_error(self):
        self.ps.returncode = 1
        self.refused('cannot read process list')

    def test_ps_timeout(self):
        self.ps.communicate.side_effect = self.module.subprocess.TimeoutExpired('ps', 15)
        self.refused('cannot read process list')
        self.ps.kill.assert_called_once()

    def test_ps_output(self):
        for data in (b'', b'42 private-marker', self.line('ok') + b'43 bad date private-marker'):
            self.ps.communicate.return_value = (data, None)
            self.refused('cannot read process list')

    def test_directory_permissions(self):
        sub = self.target / 'lib'
        sub.mkdir()
        for folder in (sub, self.target, self.rack):
            for mode in (0o555, 0o644):
                folder.chmod(mode)
                try:
                    result = self.run_tool([self.row])
                finally:
                    folder.chmod(0o755)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(folder.name, result.stdout.split('\t')[-1])
                self.assertTrue(self.target.exists())

    def test_final_check(self):
        preview = self.preview()
        with mock.patch.object(self.module, 'process_executables', side_effect=[[], [(43, str(self.program))]]):
            self.stopped(preview, 'process 43')

    def test_prefix_links(self):
        for folder in ('bin', 'sbin', 'lib', 'libexec', 'share', 'etc', 'opt'):
            link = self.prefix / folder / 'nested/alias'
            link.parent.mkdir(parents=True)
            link.symlink_to(self.program)
            self.refused('link leads into target')
            link.unlink()

    def test_include_link(self):
        (self.prefix / 'include').mkdir()
        (self.prefix / 'include/header').symlink_to(self.program)
        self.refused('link leads into target')

    def test_framework_link(self):
        (self.prefix / 'Frameworks').mkdir()
        (self.prefix / 'Frameworks/example').symlink_to(self.program)
        self.refused('link leads into target')

    def test_unreadable_link(self):
        (self.opt.parent / 'bad').symlink_to('missing')
        self.refused('unresolved link')

    def test_agent(self):
        path = self.home / 'Library/LaunchAgents/example.plist'
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({'Program': str(self.target) + '0/tool'}))
        self.preview()
        path.write_bytes(plistlib.dumps({'ProgramArguments': [str(self.program)]}, fmt=plistlib.FMT_BINARY))
        self.refused('property list names target')
        path.write_bytes(b'bad')
        self.refused('unreadable property list')

    def test_linked_agent(self):
        job = self.target / 'job.plist'
        job.write_bytes(plistlib.dumps({'Program': str(self.opt / 'tool')}))
        self.date_file(job, -1)
        preview = self.preview()
        link = self.home / 'Library/LaunchAgents/example.plist'
        link.parent.mkdir(parents=True)
        link.symlink_to(job)
        with self.subTest(stage='preview'):
            self.refused('link leads into target')
        with self.subTest(stage='apply'):
            self.stopped(preview, 'link leads into target')

    def test_agent_other_suffix(self):
        link = self.home / 'Library/LaunchAgents/example.saved'
        link.parent.mkdir(parents=True)
        link.symlink_to(self.program)
        self.refused('link leads into target')

    def test_dangling_agent(self):
        link = self.home / 'Library/LaunchAgents/example.saved'
        link.parent.mkdir(parents=True)
        link.symlink_to('missing')
        self.refused('unresolved link')

    def test_system_job(self):
        agents, _ = self.module.KEG_SYSTEM_JOBS
        agents.mkdir()
        (agents / 'example.plist').write_bytes(plistlib.dumps({'Program': str(self.program)}))
        self.refused('property list names target')

    def test_unreadable_system_job(self):
        _, daemons = self.module.KEG_SYSTEM_JOBS
        daemons.mkdir()
        (daemons / 'example.plist').write_bytes(b'bad')
        self.refused('unreadable property list')

    def test_system_job_link(self):
        _, daemons = self.module.KEG_SYSTEM_JOBS
        daemons.mkdir()
        (daemons / 'example.saved').symlink_to(self.program)
        self.refused('link leads into target')

    def date_file(self, path, offset_ns):
        stamp = self.receipt_ns + offset_ns
        os.utime(path, ns=(stamp, stamp))

    def add_sbom(self, offset_ns, folder='.'):
        path = self.target / folder / 'sbom.spdx.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text('{}')
        self.date_file(path, offset_ns)

    def test_install_sequence(self):
        self.receipt.write_text('{"time": 1699999940}')
        self.date_file(self.receipt, 0)
        self.add_sbom(100_000_000)
        self.preview()

    def test_sbom_limit(self):
        self.add_sbom(5_000_000_000)
        self.preview()
        self.add_sbom(5_000_000_001)
        self.refused('newer than install (sbom.spdx.json)')

    def test_late_program(self):
        self.date_file(self.program, 100_000_000)
        self.refused('newer than install (tool)')

    def test_late_sbom(self):
        self.add_sbom(6_000_000_000)
        self.refused('newer than install (sbom.spdx.json)')

    def test_nested_sbom(self):
        self.add_sbom(100_000_000, 'lib')
        self.refused('newer than install (lib/sbom.spdx.json)')

    def test_early_receipt(self):
        self.date_file(self.receipt, -1)
        self.refused('invalid modification time (INSTALL_RECEIPT.json)')

    def test_future_receipt(self):
        self.receipt.write_text('{"time": %d}' % int(time.time()))
        future = time.time_ns() + 600_000_000_000
        os.utime(self.receipt, ns=(future, future))
        self.refused('invalid modification time (INSTALL_RECEIPT.json)')

    def test_receipt_hour(self):
        self.date_file(self.receipt, 3_600_000_000_000)
        self.preview()
        self.date_file(self.receipt, 3_600_000_000_001)
        self.refused('invalid modification time (INSTALL_RECEIPT.json)')

    def test_future_start(self):
        self.receipt.write_text('{"time": %d}' % (int(time.time()) + 3600))
        self.refused('invalid install time')

    def test_changed_after_preview(self):
        preview = self.preview()
        self.date_file(self.program, -500_000_000)
        self.stopped(preview, 'changed since preview')

    def test_newer(self):
        (self.target / 'late.pyc').touch()
        self.refused('newer than install (late.pyc)')

    def test_newer_non_bytecode(self):
        cache = self.target / '__pycache__'
        cache.mkdir()
        (cache / 'notes').touch()
        self.refused('newer than install (__pycache__/notes)')

    def test_bad_time(self):
        (self.target / 'INSTALL_RECEIPT.json').write_text('{}')
        self.refused('invalid install time')

    def test_hard_link(self):
        os.link(self.program, self.base / 'second')
        self.refused('extra hard link (tool)')

    def test_special(self):
        os.mkfifo(self.target / 'pipe')
        self.refused('special file (pipe)')

    def test_git(self):
        (self.target / 'nested/.git').mkdir(parents=True)
        self.refused('Git metadata (nested/.git)')


if __name__ == '__main__':
    unittest.main()
