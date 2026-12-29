"""Fixture-only old-keg tests. Replace the module constant after loading the real script."""
import os
import plistlib
import sys
import unittest
from unittest import mock

if __package__:
    from . import test_guarded_remove as fixtures
else:
    import test_guarded_remove as fixtures


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+')
class OldKegTests(unittest.TestCase):
    stub = fixtures.GuardedRemoveTests.stub
    child_env = fixtures.GuardedRemoveTests.child_env
    run_tool = fixtures.GuardedRemoveTests.run_tool
    preview_id = fixtures.GuardedRemoveTests.preview_id

    def setUp(self):
        fixtures.GuardedRemoveTests.setUp(self)
        self.prefix = self.base / 'brew'
        self.module.KEG_PREFIX = self.prefix
        self.rack = self.prefix / 'Cellar/brainlayer'
        self.target, self.rollback, self.active = [self.rack / v for v in ('1.6.8', '1.6.9', '1.6.10')]
        for folder in (self.target, self.rollback, self.active):
            folder.mkdir(parents=True)
            receipt = folder / 'INSTALL_RECEIPT.json'
            receipt.write_text('{"time": 1700000000}')
            os.utime(receipt, (1700000000, 1700000000))
        self.program = self.target / 'tool'
        self.program.write_text('installed')
        os.utime(self.program, (1699999999, 1699999999))
        self.program.chmod(0o444)
        self.opt = self.prefix / 'opt/brainlayer'
        self.linked = self.prefix / 'var/homebrew/linked/brainlayer'
        for link in (self.opt, self.linked):
            link.parent.mkdir(parents=True)
            link.symlink_to(os.path.relpath(self.active, link.parent))
        self.row = dict(kind='old-keg', path=str(self.target), authority='fixture ruling', reason='old release')

    def refused(self, reason, **changes):
        result = self.run_tool([{**self.row, **changes}])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(reason, result.stdout)
        self.assertTrue(self.target.exists())

    def preview(self):
        result = self.run_tool([self.row])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.preview_id(result)

    def stopped(self, preview, reason):
        result = self.run_tool([self.row], '--apply', '--preview', preview)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stdout + result.stderr)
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

    def test_unknown_usage(self):
        self.stub('lsof', 'exit 2')
        self.refused('lsof error')

    def test_started(self):
        preview = self.preview()
        self.processes.append((42, str(self.program)))
        self.stopped(preview, 'process 42')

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
