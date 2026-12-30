"""guarded-remove kind moved-aside-app: the app copies a VoiceBar update sets aside.

Fixture-only: every path lives under a temporary home and every file is synthetic. gh and lsof are stand-ins on PATH,
and so is codesign, except in the tests named test_real_codesign_* (macOS only). GUARDED_REMOVE_SCRIPT runs the same
cases against another copy of the remover (the base copy for fail-first, mutants for the mutation run).
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import zipfile

SCRIPT = Path(os.environ.get('GUARDED_REMOVE_SCRIPT') or Path(__file__).resolve().parents[1] / 'guarded-remove')
BUNDLE_ID = 'com.voicelayer.voicebar'
DAY = 86400
RELEASE = {'repo': 'owner/app', 'tag': 'v1.2.3', 'asset': 'App.zip'}
SEAL = 'Contents/_CodeSignature/CodeResources'
# Names on every deny list: a file the signature lists is part of the app whatever its name.
SEALED = {'Contents/Resources/models/vad.onnx': b'weights', 'Contents/Resources/token.js': b'code',
          'Contents/Resources/chime.aiff': b'sound', 'Contents/Resources/backup/index.db': b'rows'}
CODESIGN_STUB = f'''[ $# -eq 5 ] && [ "$1 $2 $3" = "--verify --deep --strict" ] &&
[ "$4" = '-R=anchor apple generic and certificate leaf[subject.OU] = "PPN23G925Y" and identifier "{BUNDLE_ID}"' ] &&
[ -d "$5" ] && exit 0
echo "unexpected codesign call" >&2; exit 2'''
GH_STUB = '''case "$1 $2" in
  "release view") cat "@DIR@/$3.json" 2>/dev/null || { echo "release not found" >&2; exit 1; } ;;
  "release download") cp "@DIR@/$7" "$9/$7" ;;
esac'''


def load_module(script=SCRIPT):
    loader = importlib.machinery.SourceFileLoader('guarded_remove_moved', str(script))
    spec = importlib.util.spec_from_loader('guarded_remove_moved', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class OtherOwner:
    """A stat result with another owner."""

    def __init__(self, info):
        self.info, self.st_uid = info, info.st_uid + 1

    def __getattr__(self, name):
        return getattr(self.info, name)


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class MovedAsideTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guarded-remove-moved-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.bin = self.base / 'bin'
        self.release_dir = self.base / 'release'
        for folder in (self.bin, self.release_dir):
            folder.mkdir()
        self.marker = self.base / 'forbidden-called'
        for name in ('rm', 'trash', 'mv', 'rmdir'):
            self.stub(name, f'echo {name} >> "{self.marker}"; exit 99')
        self.stub('lsof', 'exit 1')
        self.stub('gh', GH_STUB.replace('@DIR@', str(self.release_dir)))
        self.module = load_module()
        self.ps = mock.MagicMock(pid=9001, returncode=0)
        self.ps.__enter__.return_value = self.ps
        self.module.Popen = mock.Mock(return_value=self.ps)
        self.ps.communicate.return_value = (b'1 0 Tue Nov 14 22:13:20 2023 /sbin/launchd\n', None)
        self.homes = 0
        self.fixture()

    def tearDown(self):
        self.assertFalse(self.marker.exists(), 'guarded-remove shelled out to rm/trash/mv')

    # ------------------------------------------------------------ fixture
    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def fixture(self, name='tmp_check_App.app', *, sealed=SEALED, unsealed=(), days=8.0, stamp_days=None):
        """One signed copy, moved in the given number of days before the test's clock (self.now). The change time of
        a folder cannot be set, so the clock moves instead; stamp_days gives the stamp another age."""
        self.homes += 1
        self.stub('codesign', CODESIGN_STUB)
        self.home = self.base / f'home{self.homes}'
        self.app = self.home / '.voicelayer/voicebar-dedupe-backup/stamp/bundles' / name
        for rel, data in {**sealed, **dict(unsealed), 'Contents/MacOS/App': b'#!/bin/sh\n'}.items():
            (self.app / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.app / rel).write_bytes(data)
        (self.app / 'Contents/MacOS/App').chmod(0o755)
        (self.app / 'Contents/Resources/link').symlink_to('token.js')
        self.plist({'CFBundleIdentifier': BUNDLE_ID, 'CFBundleShortVersionString': '1.2.3', 'CFBundleExecutable': 'App'})
        self.seal([*sealed, 'Contents/Resources/link'])
        self.set_clock(days, days if stamp_days is None else stamp_days)

    def set_clock(self, days, stamp_days):
        """Put the change time `days` and the stamp `stamp_days` before the clock. The stamp holds whole seconds."""
        self.now = self.app.stat().st_ctime + days * DAY
        if stamp_days != days:
            self.now = float(int(self.now))
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(self.now - stamp_days * DAY))
        self.rename_stamp(stamp)

    def rename_stamp(self, stamp):
        old = self.app.parents[1]
        old.rename(old.with_name(stamp))
        self.app = old.with_name(stamp) / 'bundles' / self.app.name

    def plist(self, values):
        (self.app / 'Contents/Info.plist').write_bytes(plistlib.dumps(values))

    def seal(self, names):
        (self.app / SEAL).parent.mkdir(exist_ok=True)
        files = {name.removeprefix('Contents/'): {'hash2': b'x'} for name in names}
        (self.app / SEAL).write_bytes(plistlib.dumps({'files2': files}))

    def publish(self, *, draft=False, extra=False):
        """Publish the copy as it is now, or with one more file in it."""
        with zipfile.ZipFile(self.release_dir / 'App.zip', 'w') as archive:
            if extra:
                archive.writestr('App.app/Contents/Resources/new.js', b'new')
            for path in sorted(self.app.rglob('*')):
                member = zipfile.ZipInfo(f'App.app/{path.relative_to(self.app)}' + '/' * (path.is_dir()
                                                                                         and not path.is_symlink()))
                member.external_attr = path.lstat().st_mode << 16
                archive.writestr(member, os.readlink(path) if path.is_symlink() else
                                 b'' if path.is_dir() else path.read_bytes())
        digest = 'sha256:' + hashlib.sha256((self.release_dir / 'App.zip').read_bytes()).hexdigest()
        (self.release_dir / 'v1.2.3.json').write_text(json.dumps(
            {'tagName': 'v1.2.3', 'isDraft': draft, 'assets': [{'name': 'App.zip', 'digest': digest}]}))

    def row(self, **extra):
        return {'path': str(self.app), 'kind': 'moved-aside-app', 'reason': 'fixture', 'authority': 'test ruling', **extra}

    def run_tool(self, row, *args, patches=(), processes=((1, '/sbin/launchd'),)):
        manifest = self.base / 'manifest.json'
        manifest.write_text(json.dumps([row]))
        out, err = io.StringIO(), io.StringIO()
        env = {'PATH': f'{self.bin}{os.pathsep}/usr/bin:/bin', 'HOME': str(self.home), 'LANG': 'C.UTF-8',
               'USER': 'fixture', 'TMPDIR': str(self.base)}
        clock = types.SimpleNamespace(**{**vars(time), 'time': lambda: self.now})
        with contextlib.ExitStack() as stack:
            for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(self.module, 'time', clock),
                          mock.patch.object(self.module, 'passwd_home', lambda: str(self.home)),
                          mock.patch.object(self.module, 'process_executables', lambda: list(processes)),
                          *patches, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                stack.enter_context(patch)
            code = self.module.main(['--manifest', str(manifest), *args])
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), text=out.getvalue() + err.getvalue())

    def assert_eligible(self, row=None, needle='', **options):
        result = self.run_tool(row or self.row(), **options)
        self.assertEqual(result.returncode, 0, result.text)
        self.assertIn('\nELIGIBLE\t', result.text)
        self.assertIn(needle, result.text)
        return result

    def assert_refused(self, needle, row=None, **options):
        result = self.run_tool(row or self.row(), **options)
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('\nREFUSED\t', result.text)
        self.assertIn(needle, result.text)
        self.assertTrue(os.path.lexists(self.app))

    def last_receipt(self):
        return json.loads((self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()[-1])

    def lookup_timeout(self):
        real = subprocess.run

        def run(args, **options):
            if args[0] == 'gh':
                raise subprocess.TimeoutExpired(args, 600)
            return real(args, **options)
        return mock.patch.object(self.module.subprocess, 'run', run)

    def attributes_on(self, path, *names):
        """Report the names as the extended attributes of path alone."""
        inode = os.lstat(path).st_ino
        return mock.patch.object(self.module, 'attribute_names',
                                 lambda fd: list(names) if os.fstat(fd).st_ino == inode else [])

    def apply(self, row=None, *, between=lambda: None, **options):
        row = row or self.row()
        preview = self.assert_eligible(row)
        between()
        name = [line for line in preview.stdout.splitlines() if line.startswith('preview ')][-1].split()[1].rstrip(':')
        return self.run_tool(row, '--apply', '--preview', name, **options)

    # ------------------------------------------------------------ the two good routes
    def test_old_copy_is_removed_and_everything_beside_it_stays(self):
        stamp = self.app.parents[1]
        beside = [stamp / 'com.example.app.plist', stamp / 'LaunchAgents/com.example.agent.plist']
        beside[1].parent.mkdir()
        for path in beside:
            path.write_text('kept')
        self.assert_eligible(needle='moved in 8.0 days ago (more than 7); no release proof: the row names no release')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.text)
        self.assertEqual(list(stamp.joinpath('bundles').iterdir()), [])
        self.assertEqual([path.read_text() for path in beside], ['kept', 'kept'])

    def test_copy_named_after_the_path_it_came_from(self):
        self.fixture('_work_backups_token-tests_App.app')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.text)
        self.assertFalse(self.app.exists())

    def test_release_copy_is_removed_at_once(self):
        self.fixture(days=0.01)
        self.publish()
        self.assert_eligible(self.row(release=RELEASE), 'equal to the published release owner/app v1.2.3 App.zip')
        result = self.apply(self.row(release=RELEASE))
        self.assertEqual(result.returncode, 0, result.text)
        self.assertFalse(self.app.exists())

    def test_copy_that_differs_from_its_release_goes_by_age(self):
        why = 'no release proof: bundle differs from the release asset (0 extra, 0 changed, 1 missing'
        for days in (8.0, 6.0):
            with self.subTest(days=days):
                self.fixture(days=days)
                self.publish(extra=True)
                row = self.row(release=RELEASE)
                if days < 7:
                    self.assert_refused('only a copy older than 7 full days', row)
                    continue
                self.assert_eligible(row, f'moved in 8.0 days ago (more than 7); {why}')
                self.assertEqual(self.last_receipt()['route'], 'age')
                result = self.apply(row)
                self.assertEqual(result.returncode, 0, result.text)
                self.assertFalse(self.app.exists())

    def test_named_release_that_cannot_be_checked_refuses_an_old_copy(self):
        def other_version():
            self.publish()
            self.plist({'CFBundleIdentifier': BUNDLE_ID, 'CFBundleShortVersionString': '1.2.4',
                        'CFBundleExecutable': 'App'})
        def broken_zip():
            self.publish()
            (self.release_dir / 'App.zip').write_bytes(b'cut off')
        cases = [(other_version, 'release tag does not match the bundle version'),
                 (lambda: self.publish(draft=True), 'is not a published release'),
                 (broken_zip, 'App.zip sha256 does not match the release digest'),
                 (lambda: (self.release_dir / 'v1.2.3.json').unlink(), 'release not found')]
        for setup, why in cases:
            with self.subTest(why=why):
                self.fixture()
                setup()
                self.assert_refused('the release the row names could not be checked: ', self.row(release=RELEASE))
                self.assert_refused(why, self.row(release=RELEASE))

    def test_lookup_timeout_refuses_an_old_copy_at_preview_and_at_apply(self):
        why = 'the release the row names could not be checked: gh release view could not run (TimeoutExpired)'
        row = lambda: self.row(release=RELEASE)  # noqa: E731
        self.publish()
        self.assert_refused(why, row(), patches=[self.lookup_timeout()])
        for preview_route, extra in (('release', False), ('age', True)):
            with self.subTest(preview_route=preview_route):
                self.fixture()
                self.publish(extra=extra)
                result = self.apply(row(), patches=[self.lookup_timeout()])
                self.assertEqual(result.returncode, 2, result.text)
                self.assertIn(why, result.text)
                self.assertTrue((self.app / 'Contents/Resources/token.js').exists())

    def test_another_route_at_apply_refuses(self):
        for before, after, routes in ((False, True, 'route release at the preview, age now'),
                                      (True, False, 'route age at the preview, release now')):
            with self.subTest(routes=routes):
                self.fixture()
                self.publish(extra=before)
                result = self.apply(self.row(release=RELEASE), between=lambda: self.publish(extra=after))
                self.assertEqual(result.returncode, 2, result.text)
                self.assertIn(routes, result.text)
                self.assertTrue((self.app / 'Contents/Resources/token.js').exists())

    # ------------------------------------------------------------ the seven days
    def test_seven_day_edge_on_both_clocks(self):
        second = 1 / DAY
        for name, change, stamp in (('change time', 7, 30), ('stamp', 30, 7)):
            for offset, eligible in ((-second, False), (0, False), (second, True)):
                with self.subTest(name=name, offset=offset):
                    self.fixture(days=30)
                    # The clock is whole seconds here, so the change time sits up to one second further back.
                    shift = 1 if name == 'change time' and eligible else 0
                    self.set_clock(change + offset + shift / DAY, stamp + (offset if name == 'stamp' else 0))
                    if eligible:
                        self.assert_eligible()
                    else:
                        self.assert_refused('only a copy older than 7 full days')

    def test_future_times_refuse_even_a_release_copy(self):
        for name, days, stamp_days in (('stamp', 30, -1), ('change time', -1, 30)):
            with self.subTest(name=name):
                self.fixture(days=days, stamp_days=stamp_days)
                self.publish()
                self.assert_refused('in the future', self.row(release=RELEASE))

    def test_stamp_that_does_not_parse(self):
        for stamp in ('20260230-101010', '20260101-101060', '20260101-1010', '20260101-101010-x', '2026010１-101010',
                      'latest'):
            with self.subTest(stamp=stamp):
                self.fixture()
                self.publish()
                self.rename_stamp(stamp)
                self.assert_refused('is not a YYYYMMDD-HHMMSS time', self.row(release=RELEASE))

    # ------------------------------------------------------------ the path
    def test_only_an_app_directly_inside_a_bundles_folder(self):
        stamp = self.app.parents[1]
        root = stamp.parent
        for path in (stamp, stamp / 'bundles', stamp / 'LaunchAgents/App.app', stamp / 'App.app',
                     stamp / 'bundles/inner/App.app', stamp / 'bundles/App.txt', self.app / 'Contents/Inner.app',
                     root.with_name('recordings') / stamp.name / 'bundles/App.app',
                     self.home / 'other' / root.name / stamp.name / 'bundles/App.app'):
            with self.subTest(path=str(path.relative_to(self.home))):
                path.mkdir(parents=True, exist_ok=True)
                self.assert_refused('moved-aside-app: expected ~/.voicelayer/voicebar-dedupe-backup/',
                                    self.row(path=str(path)))
                self.assertTrue(path.exists())

    def test_symlinked_copy(self):
        real = self.home / 'elsewhere.app'
        self.app.rename(real)
        self.app.symlink_to(real)
        self.assert_refused('path is a symlink')

    def test_release_shape(self):
        for release, why in (('v1.2.3', 'release must be {'), ({'repo': 'owner/app', 'tag': 'v1.2.3'}, 'release must be {'),
                             ({**RELEASE, 'asset': '*.zip'}, 'asset a literal file name')):
            with self.subTest(release=release):
                self.assert_refused(why, self.row(release=release))

    # ------------------------------------------------------------ the bundle, one rule broken at a time
    def test_other_owner(self):
        real = self.module.walk_fd

        def walk(fd):
            for rel, info, parent, name in real(fd):
                yield rel, OtherOwner(info) if name == 'token.js' else info, parent, name
        self.assert_refused('other owner (.)', patches=[mock.patch.object(self.module.os, 'getuid',
                                                                          return_value=os.getuid() + 1)])
        self.assert_refused('other owner (Contents/Resources/token.js)',
                            patches=[mock.patch.object(self.module, 'walk_fd', walk)])

    def test_bundle_that_breaks_a_rule(self):
        def resource(name):
            return self.app / 'Contents/Resources' / name

        def nested_git():
            resource('lib/.git').mkdir(parents=True)

        def hard_link():
            os.link(resource('token.js'), self.home / 'second-name.js')

        def link(target):
            def make():
                resource('link').unlink()
                resource('link').symlink_to(target)
            return make
        cases = {
            'bundle id': (lambda: self.plist({'CFBundleIdentifier': 'com.example.other', 'CFBundleExecutable': 'App',
                                              'CFBundleShortVersionString': '1.2.3'}), "bundle id 'com.example.other'"),
            'no Info.plist': (lambda: (self.app / 'Contents/Info.plist').unlink(), 'no regular Contents/Info.plist'),
            'nested Git': (nested_git, 'contains Git metadata'),
            'hard link': (hard_link, 'hard link (Contents/Resources/token.js)'),
            'absolute link out': (link('/usr/bin'), 'symlink leaves the bundle'),
            'relative link out': (link('../../../../'), 'symlink leaves the bundle'),
            'dangling link': (link('gone.js'), 'cannot resolve symlink'),
            'no file list': (lambda: (self.app / SEAL).unlink(), 'no readable signature file list'),
            'broken file list': (lambda: (self.app / SEAL).write_bytes(b'<plist'), 'no readable signature file list'),
            'open file': (lambda: self.stub('lsof', 'echo open; exit 0'), 'busy: a process has a file open'),
            'bad signature': (lambda: self.stub('codesign', 'echo "$5: a sealed resource is missing" >&2; exit 1'),
                              'the signature is not valid (a sealed resource is missing)'),
        }
        for name, (breaks, why) in cases.items():
            for route in ('age', 'release'):
                with self.subTest(rule=name, route=route):
                    self.fixture(days=8.0 if route == 'age' else 0.01)
                    self.stub('lsof', 'exit 1')
                    breaks()
                    self.publish()
                    self.assert_refused(why, self.row(**({'release': RELEASE} if route == 'release' else {})))

    def test_program_moved_aside(self):
        clean = self.ps.communicate.return_value
        busy = (f'77 1 Tue Nov 14 22:13:20 2023 python {self.app}/task marker-text\n'.encode(), None)
        for mode in ('preview', 'apply'):
            with self.subTest(mode=mode):
                self.ps.communicate.side_effect = [busy] if mode == 'preview' else [clean, clean, busy]
                options = {'processes': [(77, '/bin/python')]}
                result = self.run_tool(self.row(), **options) if mode == 'preview' else self.apply(**options)
                self.assertEqual(result.returncode, 1, result.text)
                self.assertIn('process 77 names the target', result.text)
                self.assertTrue(self.app.exists())
                self.assertNotIn('marker-text', result.text + str(self.last_receipt()))

    def test_process_running_from_the_copy(self):
        running = ((1, '/sbin/launchd'), (77, str(self.app / 'Contents/MacOS/App')))
        self.assert_refused('process 77 runs', processes=running)

    def test_file_the_signature_does_not_list(self):
        for rel, data in (('Contents/Resources/deep/er/recording.aiff', b'audio'), ('Contents/notes.db', b'rows'),
                          ('recording.wav', b'audio'), ('Contents/MacOS/session.jsonl', b'{}'),
                          ('Contents/_CodeSignature/more', b'x'), ('Contents/Resources/.DS_Store', bytes(64 * 1024 + 1)),
                          ('Contents/Resources/._.DS_Store', b'x'), ('Contents/Resources/.ds_store', b'x'),
                          ('Contents/PkgInfo', b'APPL????'), ('Contents/CodeResources', b'not a ticket'),
                          ('Contents/CodeResources', b's8ch' + bytes(64 * 1024))):
            with self.subTest(rel=rel):
                self.fixture(unsealed={rel: data})
                self.assert_refused(f'holds 1 file the signature does not list: {rel}')
                # A release that ships the file proves it is the app's; a release without it does not.
                self.publish()
                self.assert_eligible(self.row(release=RELEASE), 'equal to the published release')
                self.fixture()
                self.publish()
                self.fixture(unsealed={rel: data})
                self.assert_refused(f'does not list: {rel}; no release proof: bundle differs', self.row(release=RELEASE))

    def test_fifo_in_place_of_info_plist_is_refused_without_a_writer(self):
        plist = self.app / 'Contents/Info.plist'
        plist.unlink()
        os.mkfifo(plist)

        def blocked(*_):
            self.fail('waited for a writer on the plist pipe')

        previous = signal.signal(signal.SIGALRM, blocked)
        try:
            signal.alarm(15)
            self.assert_refused('no regular Contents/Info.plist')
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)

    def test_small_ds_store_goes_by_age_and_the_receipt_names_each(self):
        stores = ['.DS_Store', 'Contents/Resources/.DS_Store']
        self.fixture(unsealed={stores[0]: b'x', stores[1]: bytes(64 * 1024)})
        self.assert_eligible(needle=f'; the signature does not list {stores[0]}, {stores[1]}')
        self.assertEqual(self.last_receipt()['ds_store'], stores)
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.text)
        receipt = self.last_receipt()
        self.assertEqual((receipt['verdict'], receipt['route'], receipt['ds_store']), ('REMOVED', 'age', stores))
        self.fixture()
        (self.app / stores[1]).symlink_to('token.js')
        self.assert_refused(f'holds 1 file the signature does not list: {stores[1]}')
        self.fixture()
        os.mkfifo(self.app / stores[1])
        self.assert_refused(f'holds 1 file the signature does not list: {stores[1]}')

    def test_unknown_extended_attribute(self):
        allowed = ('com.apple.quarantine', 'com.apple.provenance', 'com.apple.macl', 'com.apple.lastuseddate#PS')
        places = ['.', 'Contents/Resources', 'Contents/Resources/token.js']
        if hasattr(os, 'O_SYMLINK'):
            places.append('Contents/Resources/link')
        for rel in places:
            for route in ('age', 'release'):
                with self.subTest(rel=rel, route=route):
                    self.fixture()
                    self.publish()
                    row = self.row(**({'release': RELEASE} if route == 'release' else {}))
                    self.assert_eligible(row, patches=[self.attributes_on(self.app / rel, *allowed)])
                    for name in ('com.example.note', 'com.apple.FinderInfo', 'com.apple.quarantine2'):
                        self.assert_refused(f"extended attribute '{name}' ({rel})", row,
                                            patches=[self.attributes_on(self.app / rel, allowed[0], name)])

    def test_finder_info_only_on_a_small_ds_store(self):
        store, big = 'Contents/Resources/.DS_Store', 'Contents/.DS_Store'
        # (where, attribute length, allowed)
        cases = [(store, 32, True), (store, 31, False), (store, 33, False), (store, 0, False), (big, 32, False),
                 ('Contents/Resources/token.js', 32, False), ('Contents/Resources', 32, False), ('.', 32, False)]
        for rel, size, allowed in cases:
            for route in ('age', 'release'):
                with self.subTest(rel=rel, size=size, route=route):
                    self.fixture(unsealed={store: b'x', **({big: bytes(64 * 1024 + 1)} if rel == big else {})})
                    self.publish()
                    row = self.row(**({'release': RELEASE} if route == 'release' else {}))
                    patches = [self.attributes_on(self.app / rel, 'com.apple.FinderInfo'),
                               mock.patch.object(self.module, 'attribute_size', lambda fd, name, size=size: size)]
                    if allowed:
                        self.assert_eligible(row, patches=patches)
                        patches[0] = self.attributes_on(self.app / rel, 'com.example.note')
                        self.assert_refused(f"extended attribute 'com.example.note' ({rel})", row, patches=patches)
                    else:
                        self.assert_refused(f"extended attribute 'com.apple.FinderInfo' ({rel})", row, patches=patches)

    @unittest.skipUnless(sys.platform == 'darwin', 'needs macOS xattr')
    def test_real_finder_info(self):
        def write(rel):  # macOS itself takes this attribute at 32 bytes only
            subprocess.run(['/usr/bin/xattr', '-wx', 'com.apple.FinderInfo', '40' * 32, str(self.app / rel)], check=True,
                           capture_output=True, env={'PATH': '/usr/bin:/bin'})
        self.fixture(unsealed={'Contents/Resources/.DS_Store': b'x'})
        write('Contents/Resources/.DS_Store')
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.text)
        self.assertFalse(self.app.exists())
        for rel in ('Contents/Resources/token.js', 'Contents/Resources'):
            with self.subTest(rel=rel):
                self.fixture()
                write(rel)
                self.assert_refused(f"extended attribute 'com.apple.FinderInfo' ({rel})")

    @unittest.skipUnless(sys.platform == 'darwin', 'needs macOS xattr')
    def test_real_extended_attributes(self):
        def write(name, rel, *options):
            subprocess.run(['/usr/bin/xattr', *options, '-w', name, 'data', str(self.app / rel)], check=True,
                           capture_output=True, env={'PATH': '/usr/bin:/bin'})
        write('com.apple.quarantine', 'Contents/Resources/token.js')
        self.assert_eligible()
        for rel, options in (('.', ()), ('Contents/Resources/token.js', ()), ('Contents/Resources/link', ('-s',))):
            with self.subTest(rel=rel):
                self.fixture()
                write('com.example.note', rel, *options)
                self.assert_refused(f"extended attribute 'com.example.note' ({rel})")
        with self.subTest('added after the checks'):
            self.fixture()
            real, calls = self.module.unused, []

            def unused(target):
                real(target)
                calls.append(target)
                if len(calls) == 2:
                    write('com.example.note', 'Contents/Resources/token.js')
            result = self.apply(patches=[mock.patch.object(self.module, 'unused', unused)])
            self.assertIn('the copy changed after its checks; nothing removed', result.text)

    def test_notarization_ticket_is_part_of_the_app(self):
        self.fixture(unsealed={'Contents/CodeResources': b's8ch' + bytes(1700)})
        self.assert_eligible()

    # ------------------------------------------------------------ apply
    def test_change_after_the_last_check(self):
        """A rewrite that keeps the size and puts the time stamp back, and a copy moved in again, both stop apply."""
        def rewrite():
            path = self.app / 'Contents/Resources/token.js'
            info = path.stat()
            path.write_bytes(b'CODE')
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

        def move_again():
            aside = self.app.with_name('aside.app')
            self.app.rename(aside)
            aside.rename(self.app)
        for change in (rewrite, move_again):
            with self.subTest(change=change.__name__):
                self.fixture()
                real, calls = self.module.unused, []

                def unused(target):
                    real(target)
                    calls.append(target)
                    if len(calls) == 2:  # the evaluation inside apply, then the removal's own first step
                        change()
                result = self.apply(patches=[mock.patch.object(self.module, 'unused', unused)])
                self.assertEqual(result.returncode, 1, result.text)
                self.assertIn('the copy changed after its checks; nothing removed', result.text)
                self.assertTrue((self.app / 'Contents/Info.plist').exists())

    def test_change_after_the_last_whole_tree_check(self):
        """Each file is still the checked one at its own unlink: a rewrite with the size and time put back stops it."""
        path = self.app / 'Contents/Resources/token.js'
        real, calls = self.module.confirm_root, []

        def confirm(bound):
            real(bound)
            calls.append(bound)
            if len(calls) == 2:  # the evaluation inside apply, then remove_bound right before the first unlink
                info = path.stat()
                path.write_bytes(b'CODE')
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = self.apply(patches=[mock.patch.object(self.module, 'confirm_root', confirm)])
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('tree changed during removal: Contents/Resources/token.js', result.text)
        self.assertEqual(path.read_bytes(), b'CODE')

    def test_app_started_right_before_the_removal(self):
        real, calls = self.module.check_no_process, []

        def started(target):
            calls.append(target)
            if len(calls) == 2:
                raise self.module.Refused('process 77 runs from inside the bundle')
            real(target)
        result = self.apply(patches=[mock.patch.object(self.module, 'check_no_process', started)])
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('process 77 runs', result.text)
        self.assertTrue((self.app / 'Contents/Info.plist').exists())

    # ------------------------------------------------------------ the real codesign
    def signed(self):
        """An app signed for real, ad hoc: no signer, but a true file list."""
        self.fixture()
        (self.bin / 'codesign').unlink()
        shutil.rmtree(self.app / 'Contents/_CodeSignature')
        shutil.copyfile('/usr/bin/true', self.app / 'Contents/MacOS/App')
        subprocess.run(['codesign', '--force', '--sign', '-', str(self.app)], check=True, capture_output=True,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'TMPDIR': str(self.base)})
        self.set_clock(8.0, 8.0)

    @unittest.skipUnless(sys.platform == 'darwin', 'needs macOS codesign')
    def test_real_codesign_refuses_an_ad_hoc_signature(self):
        self.signed()
        self.assert_refused('the signature is not valid (test-requirement: code failed to satisfy specified code')

    @unittest.skipUnless(sys.platform == 'darwin', 'needs macOS codesign')
    def test_real_codesign_file_list(self):
        signer = mock.patch.object(self.module, 'MOVED_ASIDE_SIGNER', f'identifier "{BUNDLE_ID}"')
        audio = 'Contents/Resources/recording.aiff'
        with signer:
            self.signed()
            result = self.apply()
            self.assertEqual(result.returncode, 0, result.text)
            self.assertFalse(self.app.exists())
            self.signed()
            (self.app / audio).write_bytes(b'audio')
            self.assert_refused(f'missing or invalid); holds 1 file the signature does not list: {audio}')
            self.signed()
            (self.app / 'Contents/Resources/token.js').write_bytes(b'edit')
            self.assert_refused('the signature is not valid (a sealed resource is missing or invalid)')


if __name__ == '__main__':
    unittest.main()
