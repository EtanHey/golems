"""Fixture-only tests for scripts/guarded-remove. Every path lives under a temporary home."""
import base64
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import re
import resource
import shutil
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
import unittest
from unittest import mock
import zipfile
import zlib

# GUARDED_REMOVE_SCRIPT runs the same cases against another copy of the remover.
SCRIPT = Path(os.environ.get('GUARDED_REMOVE_SCRIPT') or Path(__file__).resolve().parents[1] / 'guarded-remove')
BUNDLE_ID = 'com.example.fixture'
COMMIT = '0123456789abcdef0123456789abcdef01234567'
STORE = 'VoiceBar-rollback.noindex'
AUTH_LINE = '- row 7: remove the Fixture 1.3.0 candidate build (01234567, tag v1.3.0) from the rollback store'


def load_module(script=SCRIPT):
    loader = importlib.machinery.SourceFileLoader('guarded_remove', str(script))
    spec = importlib.util.spec_from_loader('guarded_remove', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def process_path_pairs(folder):
    for root in ('var', 'tmp', 'etc'):
        short = Path('/') / root / folder
        long = Path('/private') / root / folder
        yield short, long
        yield long, short


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class GuardedRemoveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guarded-remove-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.home = self.base / 'home'
        self.home.mkdir()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.marker = self.base / 'forbidden-called'
        self.stub('lsof', 'exit 1')
        # The tool must never shell out to rm, trash or mv; these stubs record any call.
        for name in ('rm', 'trash', 'mv', 'rmdir'):
            self.stub(name, f'echo {name} >> "{self.marker}"; exit 99')
        self.release_dir = self.base / 'release'
        self.release_dir.mkdir()
        self.stub('gh', GH_STUB.replace('@RELEASE@', str(self.release_dir)))
        # LaunchServices answer for unreleased-bundle: no app registered for the bundle id.
        self.stub('osascript', 'echo none')
        self.module = load_module()
        # Direct module calls below spawn tools too: the whole test runs on the scrubbed environment.
        scrubbed = mock.patch.dict(os.environ, self.child_env(stubs=False), clear=True)
        scrubbed.start()
        self.addCleanup(scrubbed.stop)
        # Only tests that check how ps prints arguments opt into the real list.
        self.processes = [(1, '/sbin/launchd')]
        self.ps = mock.MagicMock(pid=9001, returncode=0)
        self.ps.__enter__.return_value = self.ps
        self.module.Popen = mock.Mock(return_value=self.ps)
        self.ps.communicate.return_value = (b'1 0 Tue Nov 14 22:13:20 2023 /sbin/launchd\n', None)
        self.system_apps = self.base / 'SystemApplications'
        self.system_apps.mkdir()
        for name, value in (('process_executables', lambda: list(self.processes)),
                            ('SYSTEM_APP_DIRS', (str(self.system_apps),))):
            patch = mock.patch.object(self.module, name, value, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    # ------------------------------------------------------------ helpers
    @staticmethod
    def command_row(pid, parent, command):
        return f'{pid} {parent} Tue Nov 14 22:13:20 2023 {command}\n'.encode()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def child_env(self, home=None, stubs=True, **extra):
        """The minimal environment every subprocess and in-process run here gets: an allow-list
        pointed at the fixture home, never os.environ or a copy of it (CONTRIBUTING.md § Tests).
        stubs=False leaves the stub bin off PATH, for fixture setup that needs the real tools."""
        path = os.environ.get('PATH', '/usr/bin:/bin')
        env = {'PATH': str(self.bin) + os.pathsep + path if stubs else path,
               'HOME': str(home or self.home), 'LANG': 'C.UTF-8', 'TMPDIR': str(self.base)}
        env.update(extra)
        return env

    def run_tool(self, manifest, *args, env_home=None, patches=(), extra_env=None):
        """Run main() in-process with the passwd home patched to the fixture home. $HOME is the
        fixture home unless env_home says otherwise; patches are extra mock contexts. os.environ is
        replaced (clear=True), so the tool's own subprocesses see only the fixture environment."""
        path = self.base / 'manifest.json'
        path.write_text(json.dumps(manifest))
        env = self.child_env(env_home, T3CODE_THREAD_ID='thread:fixture', **(extra_env or {}))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
            stack.enter_context(mock.patch.object(self.module, 'passwd_home', lambda: str(self.home), create=True))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                code = self.module.main(['--manifest', str(path), *args])
            except SystemExit as error:
                code = error.code
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())

    def apply_with(self, manifest, patches=()):
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * len(manifest), preview.stdout + preview.stderr)
        return self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview), patches=patches)

    def fixture_git(self, *args):
        subprocess.run(['git', *map(str, args)], check=True, capture_output=True, env=self.module.git_env())

    def entry(self, path, kind='build-output', *, checkout=True, **extra):
        """One manifest row. A build-output row must sit in a Git checkout, so its top folder in the home becomes one
        unless it is in one already, or the test says checkout=False."""
        target = Path(path)
        if kind == 'build-output' and checkout and target.is_relative_to(self.home):
            top = self.home.joinpath(*target.relative_to(self.home).parts[:1])
            if top != target and target.parent.is_dir() and not any((up / '.git').exists() for up in target.parents):
                self.fixture_git('init', '-q', top)
        row ={'path': str(path), 'kind': kind, 'reason': 'fixture', 'authority': 'test ruling, row 0'}
        row.update(extra)
        return row

    def runtime_pair(self, suffix='js_runtime/node/1.2.3/bin/node'):
        shared = self.home / '.local/share/vite-plus' / suffix
        target = self.home / 'project/home/.local/share/vite-plus' / suffix
        for path in (target, shared):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture runtime')
        return target, shared

    def test_runtime_exact_copies(self):
        self.fixture_git('init', '-q', self.home / 'project')
        (self.home / 'project/.gitignore').write_text('home/\n')
        for suffix in ('js_runtime/node/1.2.3/bin/node', 'package_manager/bun/10.20.30/bun/bin/bun.native'):
            target, shared = self.runtime_pair(suffix)
            other = target.with_name('keep')
            other.write_bytes(b'other')
            row = self.entry(target, 'runtime-copy')
            del row['reason']
            result = self.apply_with([row])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(target.exists())
            self.assertEqual(shared.read_bytes(), b'fixture runtime')
            self.assertEqual(other.read_bytes(), b'other')

    def test_runtime_t3_worktree(self):
        target, shared = self.runtime_pair()
        checkout = self.home / '.t3/worktrees/project/id'
        self.fixture_git('init', '-q', checkout)
        copy = checkout / target.relative_to(self.home / 'project')
        copy.parent.mkdir(parents=True)
        target.rename(copy)
        result = self.apply_with([self.entry(copy, 'runtime-copy')])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(copy.exists())
        self.assertEqual(shared.read_bytes(), b'fixture runtime')

    def test_runtime_protected_roots(self):
        target, shared = self.runtime_pair()
        for root in ('.t3/userdata/project/id', '.t3/worktrees', '.t3/worktrees/project',
                     '.ssh/worktrees/project/id'):
            with self.subTest(root=root):
                copy = self.home / root / shared.relative_to(self.home / '.local/share')
                copy.parent.mkdir(parents=True)
                shutil.copyfile(target, copy)
                self.assert_refused(self.entry(copy, 'runtime-copy'), 'protected root')
                self.assertTrue(copy.exists())

    def test_runtime_shapes(self):
        for suffix in ('js_runtime/node/1.2.3/bin/npm', 'js_runtime/node/1.2.3/lib/node',
                       'js_runtime/node/1.2.3/include/node', 'js_runtime/node/1.2.3/bin/node.lock',
                       'js_runtime/node/1.2.3/bin/other', 'js_runtime/node/1.2/bin/node',
                       'js_runtime/node/1.2.3-dev/bin/node', 'package_manager/bun/1.2.3/bun/bin/bun'):
            with self.subTest(suffix=suffix):
                target, _ = self.runtime_pair(suffix)
                self.assert_refused(self.entry(target, 'runtime-copy'), 'runtime-copy: expected')
        target, _ = self.runtime_pair()
        outside = target.parents[4].rename(target.parents[4].with_name('other'))
        self.assert_refused(self.entry(outside / 'js_runtime/node/1.2.3/bin/node', 'runtime-copy'), 'runtime-copy: expected')

    def test_runtime_byte(self):
        target, shared = self.runtime_pair()
        shared.write_bytes(b'fixture runtimE')
        self.assert_refused(self.entry(target, 'runtime-copy'), 'SHA-256')

    def test_runtime_missing(self):
        target, shared = self.runtime_pair()
        shared.parents[1].rename(shared.parents[1].with_name('1.2.4'))
        self.assert_refused(self.entry(target, 'runtime-copy'), 'shared runtime')
        shared.parents[1].with_name('1.2.4').rename(shared.parents[1])
        shared.unlink()
        self.assert_refused(self.entry(target, 'runtime-copy'), 'shared runtime')

    def test_runtime_shared_root(self):
        _, shared = self.runtime_pair()
        self.assert_refused(self.entry(shared, 'runtime-copy'), 'inside the shared')
        nested = shared.parents[4] / 'other' / shared.relative_to(self.home / '.local/share')
        nested.parent.mkdir(parents=True)
        nested.write_bytes(shared.read_bytes())
        self.assert_refused(self.entry(nested, 'runtime-copy'), 'inside the shared')
        alias = self.home / 'alias'
        alias.symlink_to(self.home / '.local/share')
        self.assert_refused(self.entry(alias / shared.relative_to(self.home / '.local/share'), 'runtime-copy'), 'symlink')
        alternate = self.home / '.LOCAL/share' / shared.relative_to(self.home / '.local/share')
        self.assert_refused(self.entry(alternate, 'runtime-copy'), 'spelling differs')

    def test_runtime_links(self):
        target, shared = self.runtime_pair()
        second = target.with_name('second')
        os.link(target, second)
        self.assert_refused(self.entry(target, 'runtime-copy'), 'link count')
        target.unlink()
        target.symlink_to(second)
        self.assert_refused(self.entry(target, 'runtime-copy'), 'symlink')
        target.unlink()
        second.rename(target)
        real = shared.rename(shared.with_name('other-file'))
        shared.symlink_to(real)
        self.assert_refused(self.entry(target, 'runtime-copy'), 'symlink')
        shared.unlink()
        real.rename(shared)
        folder = shared.parent.rename(shared.parent.with_name('other'))
        shared.parent.symlink_to(folder)
        self.assert_refused(self.entry(target, 'runtime-copy'), 'symlink')

    def test_runtime_owner(self):
        target, _ = self.runtime_pair()
        with mock.patch.object(self.module.os, 'getuid', return_value=os.getuid() + 1):
            result, = self.module.evaluate([self.entry(target, 'runtime-copy')], self.home, None)
        self.assertEqual(result['verdict'], 'REFUSED')
        self.assertIn('other owner', result['why'])

    def test_runtime_regular(self):
        target, shared = self.runtime_pair()
        for path in (shared, target):
            path.unlink()
            path.mkdir()
            self.assert_refused(self.entry(target, 'runtime-copy'), 'expected one regular file')
            path.rmdir()
            path.write_bytes(b'fixture runtime')

    def test_runtime_late_busy(self):
        target, _ = self.runtime_pair()
        original = self.module.remove_entry

        def busy(*args, **kwargs):
            self.stub('lsof', 'exit 0')
            return original(*args, **kwargs)

        result = self.apply_with([self.entry(target, 'runtime-copy')],
                                 patches=[mock.patch.object(self.module, 'remove_entry', busy)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('busy', result.stderr)
        self.assertTrue(target.exists())

    @unittest.skipUnless(shutil.which('lsof'), 'needs lsof')
    def test_runtime_open(self):
        target, shared = self.runtime_pair()
        (self.bin / 'lsof').unlink()
        row = self.entry(target, 'runtime-copy')
        with target.open('rb'):
            self.assert_refused(row, 'busy')
        with shared.open('rb'):
            result = self.apply_with([row])
            self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('lsof'), 'needs lsof')
    def test_runtime_running(self):
        target, shared = self.runtime_pair()
        # A copied system binary can be killed by macOS before it runs.
        subprocess.run(['cc', '-x', 'c', '-', '-o', str(target)], check=True, env=self.child_env(stubs=False),
                       input=b'#include <unistd.h>\nint main(void) { sleep(120); return 0; }\n')
        shutil.copy(target, shared)
        (self.bin / 'lsof').unlink()
        row = self.entry(target, 'runtime-copy')
        with subprocess.Popen([str(target)], env=self.child_env(stubs=False)) as process:
            try:
                result = self.run_tool([row])
                self.assertIsNone(process.poll())
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('busy', result.stdout)
            finally:
                process.terminate()
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertTrue(shared.exists())

    def test_runtime_swaps(self):
        for which in (0, 1):
            with self.subTest(which=which):
                pair = self.runtime_pair()
                row = self.entry(pair[0], 'runtime-copy')
                preview = self.run_tool([row])
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
                path = pair[which]
                replacement = path.with_name('replacement')
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
                result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(all(p.exists() for p in pair))

    def test_runtime_final_check(self):
        target, shared = self.runtime_pair()
        original = self.module.remove_entry

        def changed(*args, **kwargs):
            shared.write_bytes(b'fixture runtimE')
            return original(*args, **kwargs)

        result = self.apply_with([self.entry(target, 'runtime-copy')],
                                 patches=[mock.patch.object(self.module, 'remove_entry', changed)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(target.exists())

    def test_runtime_cache_rewrite(self):
        target, shared = self.runtime_pair()
        row = self.entry(target, 'runtime-copy')
        remove = self.module.remove_entry

        def rewrite(*args, **kwargs):
            before = shared.stat()
            shared.write_bytes(b'fixture runtimE')
            os.utime(shared, ns=(before.st_atime_ns, before.st_mtime_ns - 1000000000))
            self.assertEqual(shared.stat().st_ino, before.st_ino)
            return remove(*args, **kwargs)

        result = self.apply_with([row], patches=[mock.patch.object(self.module, 'remove_entry', rewrite)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('SHA-256', result.stderr)
        self.assertTrue(target.exists())

    def test_runtime_shared_during_busy_check(self):
        target, shared = self.runtime_pair()
        remove = self.module.remove_entry

        def late(*args, **kwargs):
            with mock.patch.object(self.module, 'check_lsof', lambda args: shared.write_bytes(b'changed')):
                return remove(*args, **kwargs)

        result = self.apply_with([self.entry(target, 'runtime-copy')],
                                 patches=[mock.patch.object(self.module, 'remove_entry', late)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('file changed during verification', result.stderr)
        self.assertTrue(target.exists())

    def test_runtime_target_metadata(self):
        target, _ = self.runtime_pair()
        row = self.entry(target, 'runtime-copy')
        preview = self.run_tool([row])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        target.chmod(0o700)
        result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(target.exists())

    def test_runtime_swap_during_busy_check(self):
        target, _ = self.runtime_pair()
        original = self.module.check_lsof

        def swap(args):
            original(args)
            replacement = target.with_name('replacement')
            replacement.write_bytes(target.read_bytes())
            replacement.replace(target)

        remove = self.module.remove_entry

        def late(*args, **kwargs):
            with mock.patch.object(self.module, 'check_lsof', swap):
                return remove(*args, **kwargs)

        result = self.apply_with([self.entry(target, 'runtime-copy')],
                                 patches=[mock.patch.object(self.module, 'remove_entry', late)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('changed during busy check', result.stderr)
        self.assertTrue(target.exists())

    def test_runtime_manifest_proof(self):
        target, shared = self.runtime_pair()
        result = self.run_tool([self.entry(target, 'runtime-copy'), self.entry(shared, 'runtime-copy')])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('shared runtime', result.stdout)

    def test_runtime_shared_hash_reuse(self):
        first, shared = self.runtime_pair()
        second = self.home / 'another' / first.relative_to(self.home / 'project')
        second.parent.mkdir(parents=True)
        second.write_bytes(first.read_bytes())
        rows = [self.entry(path, 'runtime-copy') for path in (first, second)]
        reads = []
        real_hash = self.module.runtime_hash

        def record(bound):
            reads.append(bound.target)
            return real_hash(bound)

        with mock.patch.object(self.module, 'runtime_hash', record):
            preview = self.run_tool(rows)
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            self.assertEqual(reads.count(shared), 1, 'preview must hash the shared runtime once')
            self.assertCountEqual(reads, [first, second, shared])
            reads.clear()
            applied = self.run_tool(rows, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(reads.count(shared), 1, 'apply must hash the shared runtime once')
        self.assertCountEqual(reads, [first, second, first, second, shared])
        self.assertTrue(shared.is_file())
        self.assertFalse(first.exists() or second.exists())

    def test_runtime_batch(self):
        target, shared = self.runtime_pair()
        rows = []
        for i in range(200):
            file = self.home / str(i // 20) / str(i) / target.relative_to(self.home / 'project')
            file.parent.mkdir(parents=True)
            file.write_bytes(shared.read_bytes())
            rows.append(self.entry(file, 'runtime-copy'))
        result = self.run_tool(rows)
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'] * 200, result.stderr)
        result = self.run_tool(rows + [self.entry(target, 'runtime-copy')])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('200 runtime-copy', result.stderr)

    def build_output(self, rel='proj/dist'):
        # Not node_modules: a node_modules row must also prove its checkout (test_node_modules_*).
        path = self.home / rel
        path.mkdir(parents=True)
        (path / 'pkg.js').write_text('rebuild me')
        return path

    def preview_id(self, result):
        line = [ln for ln in result.stdout.splitlines() if ln.startswith('preview ')][-1]
        return line.split()[1].rstrip(':')

    def verdicts(self, result):
        return [ln.split('\t')[0] for ln in result.stdout.splitlines()[1:] if '\t' in ln]

    def receipts_path(self):
        return self.home / '.golems/guarded-remove/receipts.jsonl'

    def receipts(self):
        return [json.loads(line) for line in self.receipts_path().read_text().splitlines()]

    def assert_refused(self, entry, needle):
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn(needle, result.stdout)
        return result

    def unused_hook(self, on_call, action):
        """Wrap the lsof check; run action right after its on_call-th call returns."""
        real, calls = self.module.unused, []

        def wrapped(path):
            real(path)
            calls.append(path)
            if len(calls) == on_call:
                action()
        return mock.patch.object(self.module, 'unused', wrapped)

    def tearDown(self):
        self.assertFalse(self.marker.exists(), 'guarded-remove shelled out to rm/trash/mv')

    def test_source_copy_build_parent(self):
        self.repo = self.home / 'project'
        self.fixture_git('init', '-q', self.repo)
        (self.repo / 'file.txt').write_text('known')
        (self.repo / '.gitignore').write_text('/.build/\n/.build.noindex/\n/other/\n/sub/.build/\n')
        self.commit_all(self.repo)
        oid = self.repo_git('rev-parse', 'HEAD').decode().strip()
        untagged = self.repo / '.build/unreachable'
        self.put(untagged / 'file.txt', b'known')
        with self.subTest('untagged'):
            self.check_evaluation(self.entry(untagged, 'source-copy', commits=[oid]), 'no tag or remote-tracking branch')
        self.repo_git('tag', 'fixture')
        for place, refusal in (('.build.noindex/run', None), ('.build/run', None), ('.build/deep/run', None),
                               ('sub/.build/run', 'top of its Git checkout'), ('other/run', 'top folder'),
                               ('.build/edited', 'no listed commit'), ('.build/metadata', 'Git metadata'),
                               ('.build/tracked', 'Git tracks content'), ('.build/visible', 'does not ignore')):
            with self.subTest(place):
                target = self.repo / place
                self.put(target / 'file.txt', b'edited' if target.name == 'edited' else b'known')
                if target.name == 'metadata':
                    self.put(target / 'nested/.git', b'fixture')
                elif target.name == 'tracked':
                    self.repo_git('add', '-f', place)
                elif target.name == 'visible':
                    (self.repo / '.gitignore').write_text('/.build/tracked/\n/.build/unreachable/\n')
                entry = self.entry(target, 'source-copy', commits=[oid])
                self.check_evaluation(entry, refusal)
        self.check_evaluation(self.entry(self.repo / '.build', 'source-copy', commits=[oid]), 'top folder')
        with self.assertRaisesRegex(self.module.Refused, 'below .build.noindex'):
            self.module.source_copy_place(self.repo / '.build/run', kind='unreleased-bundle', name='app')

    def codeql_database(self, run='f0'):
        self.repo = self.home / 'project'
        self.fixture_git('init', '-q', self.repo)
        self.ignore = self.repo / '.gitignore'
        self.ignore.write_text('/.build.noindex/\n')
        self.run_dir = self.repo / '.build.noindex/cq' / run
        self.database = self.run_dir / 'db'
        self.language = self.database / 'db-python'
        self.language.mkdir(parents=True)
        self.relation = self.language / 'relation'
        self.relation.write_bytes(b'generated')
        self.metadata = self.database / 'codeql-database.yml'
        self.metadata.write_text('---\nprimaryLanguage: "python"\ncreationMetadata:\n  cliVersion: "1.2"\nfinalised: true\n')
        return self.entry(self.database, 'codeql-database')

    def test_codeql_only_requested_database(self):
        entry = self.codeql_database()
        peers = {'log/run.log': b'log', 'results.sarif': b'results', 'source/main.py': b'source',
                 'db-previous/db-python/relation': b'other'}
        for name, data in peers.items():
            path = self.run_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        self.assertEqual(self.relation.read_bytes(), b'generated')
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(self.database.exists())
        self.assertEqual({str(p.relative_to(self.run_dir)): p.read_bytes()
                          for p in self.run_dir.rglob('*') if p.is_file()}, peers)
        self.assertEqual([r['verdict'] for r in self.receipts()], ['ELIGIBLE', 'STARTED', 'REMOVED'])

    def test_codeql_language_evidence(self):
        entry = self.codeql_database()
        for text in ('', 'language: python', '  primaryLanguage: python', 'primaryLanguage: ../python',
                     'primaryLanguage: python\nprimaryLanguage: python', 'primaryLanguage: [python, ruby]',
                     'primaryLanguage: python\n---\nprimaryLanguage: ruby', 'primaryLanguage: python\nfinalised: false',
                     'primaryLanguage: python\n"primaryLanguage": ruby', 'primaryLanguage: python\ninvalid',
                     'primaryLanguage: python\n  finalised: false', 'primaryLanguage: python\nfinalized: false'):
            with self.subTest(text=text):
                self.metadata.write_text(text + '\n')
                self.assert_refused(entry, 'codeql-database.yml')
        self.metadata.write_text('primaryLanguage: ruby\n')
        self.assert_refused(entry, 'db-ruby')
        self.metadata.write_text('primaryLanguage: python\n')
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_codeql_exact_marker_and_directory(self):
        entry = self.codeql_database()
        self.assert_refused(dict(entry, path=str(self.run_dir)), 'codeql-database.yml')
        source = self.metadata.rename(self.run_dir / 'metadata')
        self.assert_refused(entry, 'codeql-database.yml')
        self.metadata.symlink_to(source)
        self.assert_refused(entry, 'codeql-database.yml')
        self.metadata.unlink()
        source.rename(self.metadata)
        extra = self.database / 'db-ruby'
        extra.mkdir()
        self.assert_refused(entry, 'db-python')
        extra.rmdir()
        original = self.language.rename(self.run_dir / 'other')
        (self.database / 'src.zip').touch()
        self.assert_refused(entry, 'db-python')
        (self.database / 'src.zip').unlink()
        self.assert_refused(entry, 'only codeql-database.yml is left. Look at it, then remove the folder by hand')
        self.language.symlink_to(original)
        self.assert_refused(entry, 'db-python')
        self.language.unlink()
        self.language.touch()
        self.assert_refused(entry, 'db-python')
        self.assertEqual((original / 'relation').read_bytes(), b'generated')

    def test_codeql_finish_after_stop(self):
        """A stop at any name leaves a folder that a new preview finishes, or one that says what a person does."""
        by_hand = {'codeql-database.yml': 'yml is left. Look at it, then remove the folder by hand',
                   'db': 'only the empty folder is left. Remove it by hand'}
        for name, call in (('relation', 'unlink'), ('src.zip', 'unlink'), ('db-python', 'rmdir'),
                           ('codeql-database.yml', 'unlink'), ('db', 'rmdir')):
            with self.subTest(stop=name):
                entry = self.codeql_database('stop-' + name)
                (self.language / 'first').touch()
                (self.database / 'src.zip').write_bytes(b'source')
                real = getattr(os, call)

                def stop(path, **kwargs):
                    if path == name:
                        raise OSError('fixture stop')
                    real(path, **kwargs)

                stopped = self.apply_with([entry], patches=(mock.patch.object(os, call, stop),))
                self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
                self.assertIn('fixture stop', stopped.stderr)
                if name in by_hand:
                    self.assert_refused(entry, by_hand[name])
                    continue
                again = self.apply_with([entry])
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
                self.assertFalse(self.database.exists())

    def test_codeql_relation_names(self):
        entry = self.codeql_database()
        default = self.language / 'default'
        default.mkdir()
        for name in ('tokeninfo', 'next_token', 'ruby_tokeninfo', 'token_trees', 'macro_call_token_trees', 'modtokens'):
            for ending in ('.rel', '.rel.meta'):
                (default / (name + ending)).write_bytes(b'relation')
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        for place, why in (('tokeninfo.rel', 'secret'), ('db-python/tokeninfo.rel', 'secret'),
                           ('log/default/tokeninfo.rel', 'secret'), ('db-python/default/cache/tokeninfo.rel', 'secret'),
                           ('db-python/default/tokeninfo.rel.txt', 'secret'), ('db-python/default/tokeninfo', 'secret'),
                           ('db-python/default/password.rel', 'secret'), ('db-python/default/secret.rel', 'secret'),
                           ('db-python/default/token.rel', 'secret'), ('db-python/default/api_token.rel', 'secret'),
                           ('db-python/default/password_tokeninfo.rel', 'secret'),
                           ('db-python/default/id_tokeninfo.rel', 'secret'),
                           ('db-python/default/backup_tokeninfo.rel', 'backup')):
            with self.subTest(place=place):
                path = self.database / place
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                self.assert_refused(entry, f'contains {why} ({place})')
                path.unlink()
        folder = default / 'jsx_tokeninfo.rel'
        folder.mkdir()
        self.assert_refused(entry, 'contains secret (db-python/default/jsx_tokeninfo.rel)')
        folder.rmdir()
        self.assertEqual(self.apply_with([entry]).returncode, 0)

    def test_codeql_in_progress(self):
        entry = self.codeql_database()
        wait, unsupported = 'Wait for the analysis to finish', 'a single primaryLanguage and a finished database'
        for text, needle in (('inProgress: true', wait), ('inProgress: false', wait),
                             ('creationMetadata:\n  inProgress: true', wait),
                             ('creationMetadata:\n  cli:\n    inProgress: true', wait),
                             ('inProgress:\n  primaryLanguage: python\n  installedExtractors:\n    - /tools', wait),
                             ('finalised: true\rinProgress: true\r', wait), ('"inProgress": true', unsupported),
                             ('creationMetadata: {cliVersion: 1, inProgress: true}', unsupported),
                             ('creationMetadata: [inProgress: true]', unsupported),
                             ('creationMetadata: &a {inProgress: true}', unsupported),
                             ('creationMetadata: !!map {inProgress: true}', unsupported)):
            with self.subTest(text=text):
                self.metadata.write_bytes(f'primaryLanguage: python\n{text}\n'.encode())
                self.assert_refused(entry, needle)
        for text in ('sourceLocationPrefix: /work/inProgress', 'sourceLocationPrefix: "/src/a,inProgress: b"',
                     'creationMetadata: {}\nextractors: []'):
            with self.subTest(text=text):
                self.metadata.write_text(f'primaryLanguage: python\n{text}\nfinalised: true\n')
                result = self.run_tool([entry])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_codeql_archive_folder(self):
        self.codeql_database()
        archived = self.home / 'other/docs.local/worktree-archive/project'
        archived.parent.mkdir(parents=True)
        self.repo.rename(archived)
        self.assert_refused(self.entry(archived / '.build.noindex/cq/f0/db', 'codeql-database'), 'name a database below')

    def test_codeql_marker_size(self):
        entry = self.codeql_database()
        text = 'primaryLanguage: python\n#'
        self.metadata.write_text(text + 'x' * (65536 - len(text)))
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        self.metadata.write_text(text + 'x' * (65537 - len(text)))
        self.assert_refused(entry, 'size of codeql-database.yml')

    def test_codeql_letter_case(self):
        """macOS cannot hold two such names in one folder, so the listing is supplied."""
        entry = self.codeql_database()
        real = self.module.entry_kinds
        for extra, kind, needle in (('CodeQL-Database.yml', stat.S_IFREG, 'one regular codeql-database.yml'),
                                    ('DB-Ruby', stat.S_IFDIR, 'exactly one matching db-python')):
            with self.subTest(extra=extra), mock.patch.object(
                    self.module, 'entry_kinds', lambda fd: {**real(fd), extra: kind}):
                self.assert_refused(entry, needle)

    def test_codeql_place(self):
        entry = self.codeql_database()
        for parent in (self.home / 'other/.build.noindex', self.repo / 'sub/.build.noindex', self.repo / 'out'):
            with self.subTest(parent=parent):
                copy = shutil.copytree(self.database, parent / 'db')
                self.assert_refused(dict(entry, path=str(copy)), '.build.noindex')
        self.ignore.write_text('/.build.noindex/cq/\n')
        self.assert_refused(entry, 'ignore .build.noindex')
        self.ignore.write_text('')
        self.assert_refused(entry, 'ignore .build.noindex')
        self.ignore.write_text('/.build.noindex/\n')
        self.fixture_git('init', '-q', self.run_dir)
        self.assert_refused(entry, '.build.noindex')

    def test_codeql_tracked_content(self):
        entry = self.codeql_database()
        self.fixture_git('-C', self.repo, 'add', '-f', self.relation)
        self.assert_refused(entry, 'Git tracks')
        self.fixture_git('-C', self.repo, '-c', 'user.name=Fixture', '-c', 'user.email=test@example.org',
                         'commit', '-qm', 'fixture')
        self.fixture_git('-C', self.repo, 'update-index', '--force-remove', self.relation)
        self.assert_refused(entry, 'Git tracks')

    def test_codeql_tree_checks(self):
        entry = self.codeql_database()
        lock = self.language / '.backup.lock'
        lock.touch()
        self.assert_refused(entry, 'contains backup')
        lock.unlink()
        link = self.language / 'extra'
        link.symlink_to(self.ignore)
        self.assert_refused(entry, 'link')
        link.unlink()
        os.link(self.relation, link)
        self.assert_refused(entry, 'link')
        link.unlink()
        (self.language / '.git').mkdir()
        self.assert_refused(entry, 'Git metadata')

    def test_codeql_busy(self):
        entry = self.codeql_database()
        self.stub('lsof', 'exit 0')
        self.assert_refused(entry, 'busy')
        self.stub('lsof', 'exit 1')
        self.processes.append((81, str(self.relation)))
        self.assert_refused(entry, 'process 81')
        self.processes.pop()
        self.ps.communicate.return_value = (self.command_row(81, 1, f'tool {self.database}'), None)
        self.assert_refused(entry, 'process 81')

    def test_codeql_changed_after_preview(self):
        entry = self.codeql_database()
        for path in (self.metadata, self.relation):
            with self.subTest(path=path.name):
                preview = self.run_tool([entry])
                self.assertEqual(preview.returncode, 0, preview.stdout)
                before = path.stat()
                path.write_bytes(path.read_bytes().replace(b'1.2', b'1.3').replace(b'generated', b'different'))
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('changed since preview', result.stderr)
                self.assertTrue(self.relation.is_file() and self.metadata.is_file())

    def test_codeql_final_git_check(self):
        entry = self.codeql_database()

        def track():
            self.fixture_git('-C', self.repo, 'add', '-f', self.relation)

        result = self.apply_with([entry], patches=(self.unused_hook(2, track),))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Git tracks', result.stderr)
        self.assertEqual(self.relation.read_bytes(), b'generated')

    def test_codeql_final_process_check(self):
        entry = self.codeql_database()
        quiet = self.ps.communicate.return_value
        busy = (self.command_row(81, 1, f'tool {self.database}'), None)
        self.ps.communicate.side_effect = [quiet, quiet, busy]
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('process 81', result.stderr)
        self.assertEqual(self.relation.read_bytes(), b'generated')
        self.ps.communicate.side_effect = None
        self.assertEqual(self.run_tool([entry]).returncode, 0)
        self.assertEqual(self.apply_with([entry]).returncode, 0)

    def test_codeql_final_marker_check(self):
        entry = self.codeql_database()
        check = self.module.check_no_process
        calls = []

        def change(target, place):
            check(target, place)
            calls.append(target)
            if len(calls) == 2:
                self.metadata.write_text('primaryLanguage: ruby\n')

        result = self.apply_with([entry], patches=(mock.patch.object(self.module, 'check_no_process', change),))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('changed', result.stderr)
        self.assertEqual(self.relation.read_bytes(), b'generated')
        self.assertEqual(self.metadata.read_text(), 'primaryLanguage: ruby\n')

    def test_codeql_marker_at_unlink(self):
        entry = self.codeql_database()
        remove = self.module.remove_bound

        def change(bound, ids, **kwargs):
            self.metadata.write_text('primaryLanguage: ruby\n')
            return remove(bound, ids, **kwargs)

        result = self.apply_with([entry], patches=(mock.patch.object(self.module, 'remove_bound', change),))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('tree changed during removal: codeql-database.yml', result.stderr)
        self.assertEqual(self.metadata.read_text(), 'primaryLanguage: ruby\n')
        self.assertEqual(self.relation.read_bytes(), b'generated')

    def raw_fixture(self):
        target = self.home / 'qa-inbox/session/clip.mov'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'abc')
        ruling = self.home / 'approved.txt'
        ruling.write_text(f'{target}\n')
        entry = self.entry(target, 'drive-verified-raw', drive_id='file_1', parent_id='folder-2',
                           size=3, md5=hashlib.md5(b'abc').hexdigest(), sha256=hashlib.sha256(b'abc').hexdigest(),
                           ruling_file=str(ruling))
        self.remote = dict(id='file_1', name='clip.mov', size='3', md5Checksum=entry['md5'],
                           parents=['folder-2'], trashed=False)
        self.original_reader = getattr(self.module, 'drive_metadata', None)
        reader = mock.patch.object(self.module, 'drive_metadata', return_value=self.remote, create=True)
        self.reader = reader.start()
        self.addCleanup(reader.stop)
        return target, ruling, entry

    def recording(self, *, ts=False, checkout=True):
        target, ruling, entry = self.raw_fixture()
        if checkout:
            self.repo = self.home / 'Gits/golems'
            self.fixture_git('init', '-q', self.repo)
            (self.repo / '.gitignore').write_text('/docs.local/\n')
            parent = self.repo / 'docs.local/stalker-golem/day'
            parent.mkdir(parents=True)
        else:
            parent = target.parent
        main = target.rename(parent / ('clip.ts' if ts else 'clip.mp4'))
        twin = main.with_suffix('.mp4' if ts else '.ts')
        twin.write_bytes(b'other')
        entry.update(path=str(main), twin=dict(path=str(twin), size=5, sha256=hashlib.sha256(b'other').hexdigest()))
        self.remote['name'] = main.name
        ruling.write_text(f'{main}\n{twin}\n')
        return main, twin, ruling, entry

    def cargo_fixture(self, layout='debug'):
        folder = self.js_checkout('crate', name='target', manifest='Cargo.toml')
        return self.put_tree(folder, {'CACHEDIR.TAG': 'Signature: 8a477f597d28d172789f06886806bc55\n# Cargo\n',
                                      layout + '/program': 'fixture'})

    def test_cargo_layout(self):
        for i, layout in enumerate(('debug', 'release', 'aarch64-apple-darwin/debug', 'x86_64-unknown-linux-gnu/release')):
            self.new_home(f'cargo{i}')
            folder = self.cargo_fixture(layout)
            result = self.apply_with([self.entry(folder)])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(folder.exists())

    def test_cargo_requires_evidence(self):
        folder = self.cargo_fixture()
        row = self.entry(folder)
        self.eligible(row)
        for p in (folder.parent / 'Cargo.toml', folder / 'CACHEDIR.TAG', folder / 'debug'):
            original = p.rename(p.with_name('other'))
            self.assert_refused(row, p.name)
            p.symlink_to(original)
            self.assert_refused(row, p.name)
            p.unlink()
            original.rename(p)
        tag = folder / 'CACHEDIR.TAG'
        tag.write_bytes(b'other\n' + tag.read_bytes())
        self.assert_refused(row, 'CACHEDIR.TAG')
        self.assert_refused(self.entry(folder.rename(folder.with_name('target2'))), 'build-output name')

    def test_cargo_git(self):
        folder = self.cargo_fixture()
        self.repo = folder.parent
        row = self.entry(folder)
        self.eligible(row)
        ignore = self.repo / '.gitignore'
        ignore.write_text('')
        self.assert_refused(row, 'ignore')
        ignore.write_text('target/\n')
        self.repo_git('add', '-f', 'target/debug/program')
        self.assert_refused(row, 'tracks')
        self.repo_git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-m', 'fixture')
        self.repo_git('update-index', '--force-remove', 'target/debug/program')
        self.assert_refused(row, 'tracks')

    def test_cargo_guards(self):
        folder = self.cargo_fixture()
        row = self.entry(folder)
        self.eligible(row)
        for name, reason in (('db.sqlite', 'database'), ('model.onnx', 'model'), ('.env', 'secret')):
            path = folder / name
            path.touch()
            self.assert_refused(row, reason)
            path.unlink()
        self.assert_kept(row, self.during_removal(self.module, 'unused', 1,
                                                 (folder.parent / 'Cargo.toml').unlink), 'Cargo.toml')
        self.stub('lsof', 'exit 0')
        (folder.parent / 'Cargo.toml').touch()
        self.assert_refused(row, 'busy')

    def test_cargo_rejects_lookalike(self):
        folder = self.cargo_fixture('ordinary/debug')
        self.assert_refused(self.entry(folder), 'debug')

    def test_recording_checkout(self):
        main, _, _, entry = self.recording(ts=True)
        del entry['twin']
        self.eligible(entry)
        (self.repo / '.gitignore').write_text('')
        self.assert_refused(entry, 'ignore')
        (self.repo / '.gitignore').write_text('/docs.local/\n')
        sibling = main.parent.parent / 'another'
        sibling.touch()
        self.repo_git('add', '-f', sibling)
        self.assert_refused(entry, 'tracks')
        self.repo_git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-m', 'fixture')
        self.repo_git('update-index', '--force-remove', str(sibling.relative_to(self.repo)))
        self.assert_refused(entry, 'tracks')
        self.assertTrue(main.exists())

    def test_recording_pair(self):
        for ts, checkout in ((True, True), (False, False)):
            self.new_home(f'pair-{ts}')
            main, twin, _, entry = self.recording(ts=ts, checkout=checkout)
            with mock.patch.object(self.module, 'compare_recordings', create=True) as compare:
                result = self.apply_with([entry])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(compare.call_count, 3)
            self.assertFalse(main.exists())
            self.assertFalse(twin.exists())
            self.assertTrue(self.receipts()[-1]['twin_removed'])
            self.assertEqual(self.receipts()[-1]['twin'], str(twin))

    def test_recording_fields(self):
        main, twin, ruling, entry = self.recording(checkout=False)
        self.assert_refused(dict(entry, path=str(twin)), 'extension')
        for fields in (None, {}, dict(entry['twin'], size=True), dict(entry['twin'], extra=0),
                       dict(entry['twin'], sha256='abc'), dict(entry['twin'], path=str(twin.parent / 'other.ts')),
                       dict(entry['twin'], path=str(twin.parent.parent / twin.name))):
            self.assert_refused(dict(entry, twin=fields), 'twin')
        for fields in (dict(size=1), dict(sha256='0' * 64)):
            self.assert_refused(dict(entry, twin=dict(entry['twin'], **fields)), next(iter(fields)))
        ruling.write_text(f'{main}\n{twin}.new\n')
        self.assert_refused(entry, 'exact target')
        ruling.write_text(f'{main}\n{twin}\n')
        other = twin.rename(twin.with_suffix('.other'))
        twin.symlink_to(other)
        self.assert_refused(entry, 'symlink')
        twin.unlink()
        os.link(other, twin)
        self.assert_refused(entry, 'link count')
        self.assertTrue(main.exists())

    def test_recording_refusals(self):
        main, twin, _, entry = self.recording()
        with mock.patch.object(self.module, 'FFPROBES', (), create=True):
            self.assert_refused(entry, 'ffprobe')
        streams = [dict(codec_type=k, codec_name=c, nb_read_packets='1000')
                   for k, c in (('video', 'h264'), ('audio', 'aac'))]
        first = dict(streams=streams, format=dict(duration='30'))
        for second, why in ((dict(first, streams=streams[1:]), 'video'), (dict(first, streams=streams[:1]), 'audio'),
                            (dict(first, streams=[streams[0], dict(streams[1], codec_name='mp3')]), 'codec'),
                            (dict(first, streams=[dict(streams[0], nb_read_packets='998'), streams[1]]), 'packet'),
                            (dict(first, format=dict(duration='33.01')), 'duration'),
                            (dict(first, format=dict(duration='NaN')), 'duration')):
            with mock.patch.object(self.module, 'probe_recording', side_effect=[first, second], create=True):
                self.assert_refused(entry, why)
        self.assertTrue(main.exists() and twin.exists())

    def recording_ffmpeg(self):
        if not any(os.access(path, os.X_OK) for path in self.module.FFPROBES):
            self.skipTest('No executable ffprobe at either path supported by guarded-remove')
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            self.skipTest('ffmpeg missing, cannot generate recording fixtures')
        return ffmpeg

    def test_recording_extra_audio(self):
        ffmpeg = self.recording_ffmpeg()
        main, twin, _, entry = self.recording()
        subprocess.run([ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=s=160x120:d=1',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                        '-f', 'lavfi', '-i', 'sine=frequency=880:duration=1',
                        '-map', '0:v', '-map', '1:a', '-map', '2:a', '-c:v', 'libx264', '-c:a', 'aac',
                        str(twin)], check=True)
        entry['twin'].update(size=twin.stat().st_size, sha256=hashlib.sha256(twin.read_bytes()).hexdigest())

        def remux(*maps):
            subprocess.run([ffmpeg, '-v', 'error', '-y', '-i', str(twin), *maps, '-c', 'copy', str(main)],
                           check=True)
            data = main.read_bytes()
            entry.update(size=len(data), md5=hashlib.md5(data).hexdigest(), sha256=hashlib.sha256(data).hexdigest())
            self.remote.update(size=str(entry['size']), md5Checksum=entry['md5'])

        remux('-map', '0')
        self.eligible(entry)
        remux()  # The default keeps only one of the two audio streams.
        self.assert_refused(entry, 'stream count')
        self.assertTrue(main.exists() and twin.exists())

    def compare_reports(self, first, second, *, duration='30'):
        reports = [dict(streams=first, format=dict(duration='30')),
                   dict(streams=second, format=dict(duration=duration))]
        with mock.patch.object(self.module, 'probe_recording', side_effect=reports), \
                mock.patch.object(self.module, 'video_sample', return_value=[b'frame']):
            self.module.compare_recordings('main', 'twin')

    def test_recording_stream_order(self):
        video, audio, sub = [dict(codec_type=k, codec_name=c, nb_read_packets='1000')
                             for k, c in (('video', 'h264'), ('audio', 'aac'), ('subtitle', 'mov_text'))]
        streams = [video, audio, sub]
        self.compare_reports(streams, [video, dict(codec_type='data', codec_name='timed_id3'), audio, sub])
        for other in ([video, audio], [video, audio, sub, video], [audio, video, sub],
                      [video, audio, dict(sub, codec_name='ass')], [video, audio, dict(sub, nb_read_packets='999')],
                      [video, dict(audio, nb_read_packets='1001'), sub], [video, audio, sub, dict(codec_type='attachment')]):
            with self.subTest(other=other), self.assertRaises(self.module.Refused):
                self.compare_reports(streams, other)
        for stream in streams:
            for change in (dict(codec_name='other'), dict(nb_read_packets='999')):
                with self.subTest(stream=stream, change=change), self.assertRaises(self.module.Refused):
                    self.compare_reports(streams + [stream], streams + [dict(stream, **change)])
        for extra in (dict(codec_type='attachment'), {}, dict(codec_type='unknown')):
            with self.subTest(extra=extra), self.assertRaises(self.module.Refused):
                self.compare_reports(streams + [extra], streams + [extra])

    def test_recording_duration_limits(self):
        streams = [dict(codec_type=k, codec_name=c, nb_read_packets='1000')
                   for k, c in (('video', 'h264'), ('audio', 'aac'))]
        for length in ('30.500000', '27'):
            self.compare_reports(streams, streams, duration=length)
        for length in ('30.500001', '32', '26.999999'):
            with self.subTest(length=length), self.assertRaisesRegex(self.module.Refused, 'duration'):
                self.compare_reports(streams, streams, duration=length)

    def test_recording_renew_drive(self):
        main, twin, _, entry = self.recording()
        def read(_):
            self.assertTrue(main.exists())
            self.assertEqual(twin.exists(), self.reader.call_count < 4)
            return self.remote if twin.exists() else dict(self.remote, trashed=True)
        self.reader.side_effect = read
        with mock.patch.object(self.module, 'compare_recordings', create=True):
            self.assert_kept(entry, [], 'trashed')
        self.assertFalse(twin.exists())
        self.assertTrue(self.receipts()[-1]['twin_removed'])
        self.reader.side_effect = None
        self.assert_refused(entry, 'does not exist')
        del entry['twin']
        self.eligible(entry)

    def test_recording_late_change(self):
        main, twin, _, entry = self.recording()
        with mock.patch.object(self.module, 'compare_recordings', create=True):
            self.assert_kept(entry, self.during_removal(self.module, 'drive_metadata', 1,
                                                        lambda: twin.write_bytes(b'other')), 'changed')
            self.assertTrue(twin.exists())
            preview = self.eligible(entry)
            twin.write_bytes(b'other')
            result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(result.returncode, 2)
            self.assertTrue(main.exists() and twin.exists())

    def test_recording_busy_and_conflicts(self):
        main, twin, _, entry = self.recording()
        def busy(args):
            if str(twin) in args:
                raise self.module.Refused('busy twin')
        with mock.patch.object(self.module, 'compare_recordings', create=True), \
                mock.patch.object(self.module, 'check_lsof', busy):
            self.assert_refused(entry, 'busy twin')
        other = dict(entry, path=str(twin))
        del other['twin']
        result = self.run_tool([entry, other])
        self.assertEqual(result.stdout.count('duplicate entry'), 2)
        other = dict(entry, path=str(self.home / 'qa-inbox/second.mov'), ruling_file=str(twin))
        del other['twin']
        result = self.run_tool([entry, other])
        self.assertEqual(result.stdout.count('manifest conflict'), 2)
        self.assertTrue(main.exists() and twin.exists())

    def test_recording_real(self):
        ffmpeg = self.recording_ffmpeg()
        main, twin, _, entry = self.recording()
        def make(color):
            subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                            f'color=c={color}:s=160x120:r=25:d=1', '-f', 'lavfi', '-i', 'sine=duration=1',
                            '-c:v', 'libx264', '-c:a', 'aac', str(twin)], check=True)
            entry['twin'].update(size=twin.stat().st_size, sha256=hashlib.sha256(twin.read_bytes()).hexdigest())
        make('blue')
        subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-i', str(twin), '-c', 'copy', str(main)], check=True)
        entry.update(size=main.stat().st_size, md5=hashlib.md5(main.read_bytes()).hexdigest(),
                     sha256=hashlib.sha256(main.read_bytes()).hexdigest())
        self.remote.update(size=str(entry['size']), md5Checksum=entry['md5'])
        self.eligible(entry)
        make('red')
        self.assert_refused(entry, 'video')
        self.assertTrue(main.exists() and twin.exists())

    def test_drive_raw_preview_and_removal(self):
        target, ruling, entry = self.raw_fixture()
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertEqual(self.reader.call_args_list, [mock.call('file_1')] * 3)
        receipt = self.receipts()[-1]
        self.assertEqual(receipt['verdict'], 'REMOVED')
        self.assertEqual(receipt['drive_id'], 'file_1')
        self.assertEqual(receipt['md5'], entry['md5'])
        self.assertEqual(receipt['ruling_sha256'], hashlib.sha256(ruling.read_bytes()).hexdigest())

    def test_interrupt_after_file_unlink_leaves_apply_receipt(self):
        target, _, entry = self.raw_fixture()
        unlink = os.unlink

        def interrupted(name, **kwargs):
            unlink(name, **kwargs)
            if name == target.name and 'dir_fd' in kwargs:
                raise KeyboardInterrupt

        with contextlib.suppress(KeyboardInterrupt):
            self.apply_with([entry], patches=[mock.patch.object(os, 'unlink', interrupted)])
        self.assertFalse(target.exists())
        end = self.receipts()[-1]
        self.assertEqual((end['mode'], end['path'], end['verdict']), ('apply', str(target), 'FAILED'))
        self.assertTrue(end['removal_uncertain'])
        self.assertIn('KeyboardInterrupt', end['why'])

    def test_interrupt_after_folder_removal_stops_before_next_entry(self):
        first, second = self.build_output(), self.build_output('other/dist')
        remove = self.module.remove_entry

        def interrupted(*args, **kwargs):
            remove(*args, **kwargs)
            raise KeyboardInterrupt

        with contextlib.suppress(KeyboardInterrupt):
            self.apply_with([self.entry(first), self.entry(second)],
                            patches=[mock.patch.object(self.module, 'remove_entry', interrupted)])
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        end = self.receipts()[-1]
        self.assertEqual((end['mode'], end['path'], end['verdict']), ('apply', str(first), 'FAILED'))
        self.assertTrue(end['removal_uncertain'])

    def test_ctrl_c_during_final_row_waits_for_sync(self):
        target, _, entry = self.raw_fixture()
        row, sync = self.module.row, os.fsync
        synced = []

        def interrupt(mode, entry, result, preview_id):
            if result['verdict'] == 'REMOVED':
                signal.raise_signal(signal.SIGINT)
            return row(mode, entry, result, preview_id)

        def record(fd):
            sync(fd)
            if os.path.samestat(os.fstat(fd), self.receipts_path().stat()):
                synced.append(self.receipts()[-1]['verdict'])

        with self.assertRaises(KeyboardInterrupt):
            self.apply_with([entry], patches=[mock.patch.object(self.module, 'row', interrupt),
                                              mock.patch.object(os, 'fsync', record)])
        self.assertFalse(target.exists())
        self.assertEqual(synced, ['REMOVED'])

    def test_drive_raw_remote_refusals(self):
        target, _, entry = self.raw_fixture()
        for key, wrong in [('id', 'other'), ('name', 'Clip.mov'), ('size', '4'), ('md5Checksum', '0' * 32),
                           ('trashed', True), ('trashed', 0), ('parents', ['wrong']),
                           ('parents', ['folder-2', 'other'])]:
            with self.subTest(key=key, wrong=wrong):
                self.reader.return_value = dict(self.remote, **{key: wrong})
                self.assert_refused(entry, key)
        for key in self.remote:
            with self.subTest(missing=key):
                self.reader.return_value = {k: v for k, v in self.remote.items() if k != key}
                self.assert_refused(entry, key)
        self.reader.return_value = None
        self.assert_refused(entry, 'Drive')
        self.assertTrue(target.exists())

    def test_drive_raw_transport_refusals(self):
        _, _, entry = self.raw_fixture()
        with mock.patch.object(self.module, 'drive_metadata', self.original_reader):
            for body in ('exit 1', 'exit 0', 'echo invalid'):
                self.stub('node', body)
                self.assert_refused(entry, 'Drive')
            with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('node', 45)):
                with self.assertRaisesRegex(self.module.Refused, 'Drive'):
                    self.module.drive_metadata('file_1')

    def test_drive_raw_local_refusals(self):
        target, ruling, entry = self.raw_fixture()
        for key, value in [('size', 4), ('size', True), ('md5', '0' * 32), ('sha256', '0' * 64),
                           ('parent_id', '../x'), ('drive_id', 'a?query')]:
            with self.subTest(field=key):
                self.assert_refused(dict(entry, **{key: value}), key)
        for path, why in [(self.home / 'qa-inbox2/clip.mov', 'roots'), (target.with_suffix('.txt'), 'extension'),
                          (target.parent / 'folder.mp4', 'regular file'), (target.parent / 'alias.mov', 'symlink'),
                          (self.home / 'qa-inbox/link/clip.mov', 'symlink')]:
            with self.subTest(path=path):
                if why == 'regular file':
                    path.mkdir()
                elif why == 'symlink':
                    if path.name == 'alias.mov':
                        path.symlink_to(target)
                    else:
                        path.parent.symlink_to(target.parent)
                self.assert_refused(dict(entry, path=str(path)), why)
        with mock.patch.object(os, 'getuid', return_value=target.stat().st_uid + 1), \
                mock.patch.object(self.module, 'caller', return_value='fixture'):
            self.assert_refused(entry, 'owner')
        self.stub('lsof', 'exit 0')
        self.assert_refused(entry, 'busy')
        self.stub('lsof', 'exit 1')
        ruling.write_text(f'{target}.other\n')
        self.assert_refused(entry, 'exact target')
        ruling.write_text(f'{target}\n')
        os.link(target, self.home / 'other')
        self.assert_refused(entry, 'link count')

    def test_drive_raw_inside_checkout(self):
        target, _, entry = self.raw_fixture()
        subprocess.run(['git', 'init', '-q', str(target.parent)], check=True)
        self.assert_refused(entry, 'inside a Git')

    def test_drive_raw_changed_after_preview(self):
        target, ruling, entry = self.raw_fixture()
        for path in (ruling, target):
            preview = self.run_tool([entry])
            path.write_bytes(path.read_bytes() + b'\n')
            result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertTrue(target.exists())

    def test_drive_raw_final_drive_check(self):
        target, _, entry = self.raw_fixture()
        self.reader.side_effect = [self.remote, self.remote, dict(self.remote, trashed=True)]
        result = self.apply_with([entry])
        self.assertIn('trashed', result.stderr)
        self.assertTrue(target.exists())

    def test_drive_raw_write_during_final_get(self):
        target, _, entry = self.raw_fixture()
        def read(_):
            if self.reader.call_count == 3:
                target.write_bytes(b'xyz')
            return self.remote
        self.reader.side_effect = read
        result = self.apply_with([entry])
        self.assertIn('changed', result.stderr)
        self.assertEqual(target.read_bytes(), b'xyz')

    def test_drive_raw_final_busy_check(self):
        target, ruling, entry = self.raw_fixture()
        def busy(args):
            self.assertEqual(args, ['--', str(target)])
            if self.reader.call_count == 2:  # the last open-file check comes right before the third Drive lookup
                ruling.write_text(f'{target}\nchanged\n')
        with mock.patch.object(self.module, 'check_lsof', busy):
            result = self.apply_with([entry])
        self.assertIn('ruling_file changed', result.stderr)
        self.assertTrue(target.exists())

    def test_drive_raw_final_stat(self):
        target, _, entry = self.raw_fixture()
        confirm = self.module.confirm_root
        def change(bound):
            confirm(bound)
            if self.reader.call_count == 3:
                os.link(target, self.home / 'late-link')
        with mock.patch.object(self.module, 'confirm_root', change):
            result = self.apply_with([entry])
        self.assertIn('changed', result.stderr)
        self.assertTrue(target.exists())

    def archive_fixture(self, relative='notes/page.txt', *, ignored=True, repository='sample'):
        repo = self.home / repository
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=self.module.git_env())
        if ignored:
            (repo / '.gitignore').write_text('/docs.local/\n')
        source = repo / 'docs.local' / 'chapter'
        target = source / relative
        target.parent.mkdir(parents=True)
        target.write_bytes(b'page')
        folder = self.home / 'receipts' / 'sample'
        folder.mkdir(parents=True)
        archive = self.home / 'packs' / '2026-01-01-sample-batch.tar.gz'
        member = dict(path=relative, bytes=4, sha256=hashlib.sha256(b'page').hexdigest())
        pack = dict(archive=str(archive), bytes=100, sha256='a' * 64, status='ok')
        self.proof = {
            'verify': dict(pack, step='verify', local_path=None, drive_id='object', removed_at=None,
                           uploaded_at='2026-01-01', verified_at='2026-01-02'),
            'pack': dict(pack, step='pack', local_path=str(source), held={}, source_bytes=4),
            'recovery': dict(status='VERIFIED', drive_id='object', archive_bytes=100, sha256='a' * 64,
                             download=str(self.home / 'readback' / archive.name), files=1, bytes=4,
                             members=[dict(member, path='chapter/' + relative)]),
            'MANIFEST': dict(source=str(source), unit='chapter', local=str(archive), total_bytes=4,
                             archive='folder/' + archive.name, files=[member]),
            'receipt': [dict(root=str(source), status='CLEAR', heldMembers=0, held=[], reasons={},
                             files=1, members=[member])],
        }
        self.folder, self.original = folder, target
        self.archive_entry = self.entry(target, 'verified-archive', receipt_dir=str(folder))
        self.write_archive_proof()
        return self.archive_entry

    def write_archive_proof(self, held=''):
        for name, data in self.proof.items():
            (self.folder / (name + '.json')).write_text(json.dumps(data))
        (self.folder / 'held.tsv').write_text('path\treasons\n' + held)

    def test_verified_archive_member(self):
        entry = self.archive_fixture()
        self.stub('lsof', 'test "$2" = "--" && exit 1; exit 2')
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.assertEqual(self.receipts()[0]['bytes'], self.original.stat().st_blocks * 512)
        seen = []

        def observe(name, *, dir_fd):
            seen.append((name, os.path.samestat(os.fstat(dir_fd), self.original.parent.stat())))

        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview),
                               patches=[mock.patch.object(os, 'unlink', observe)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seen, [(self.original.name, True)])
        self.assertTrue(self.original.parent.is_dir())
        self.assertEqual(self.receipts()[-1]['verdict'], 'REMOVED')

    def test_verified_archive_changed_byte(self):
        entry = self.archive_fixture()
        self.original.write_bytes(b'Page')
        self.assert_refused(entry, 'sha256 now differs')

    def test_verified_archive_size(self):
        entry = self.archive_fixture()
        self.original.write_bytes(b'pages')
        self.assert_refused(entry, 'size now differs')

    def test_verified_archive_missing_member(self):
        entry = self.archive_fixture()
        self.proof['recovery']['members'][0]['path'] = 'chapter/other'
        self.write_archive_proof()
        self.assert_refused(entry, 'recovery members')

    def test_verified_archive_duplicate(self):
        entry = self.archive_fixture()
        self.proof['recovery']['members'] *= 2
        self.write_archive_proof()
        self.assert_refused(entry, 'duplicate member')

    def test_verified_archive_held_count(self):
        entry = self.archive_fixture()
        self.proof['receipt'][0]['heldMembers'] = 1
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner HOLD')

    def test_verified_archive_pack_held(self):
        entry = self.archive_fixture()
        self.proof['pack']['held'] = {'x': 'r'}
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner HOLD')

    def test_verified_archive_scanner_held_rows(self):
        entry = self.archive_fixture()
        self.proof['receipt'][0]['held'] = ['x']
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner HOLD')

    def test_verified_archive_scanner_reasons(self):
        entry = self.archive_fixture()
        self.proof['receipt'][0]['reasons'] = {'x': 'r'}
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner HOLD')

    def test_verified_archive_already_removed(self):
        entry = self.archive_fixture()
        self.proof['verify']['removed_at'] = '2026-01-03'
        self.write_archive_proof()
        self.assert_refused(entry, 'verify.json status is not verified')

    def test_verified_archive_scanner_member_mismatch(self):
        entry = self.archive_fixture()
        self.proof['receipt'][0]['members'][0] = dict(self.proof['MANIFEST']['files'][0], sha256='b' * 64)
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner members disagree with MANIFEST.json')

    def test_verified_archive_member_count(self):
        entry = self.archive_fixture()
        self.proof['recovery']['files'] = 2
        self.write_archive_proof()
        self.assert_refused(entry, 'member count or byte total mismatch')

    def test_verified_archive_byte_total(self):
        entry = self.archive_fixture()
        self.proof['recovery']['bytes'] = 5
        self.write_archive_proof()
        self.assert_refused(entry, 'member count or byte total mismatch')

    def test_verified_archive_download_name(self):
        entry = self.archive_fixture()
        self.proof['recovery']['download'] = str(self.home / 'readback' / 'other.tar.gz')
        self.write_archive_proof()
        self.assert_refused(entry, 'archive path mismatch')

    def test_verified_archive_held_tsv(self):
        entry = self.archive_fixture()
        self.write_archive_proof('notes/page.txt\tHOLD\n')
        self.assert_refused(entry, 'held.tsv')

    def test_verified_archive_scanner_status(self):
        entry = self.archive_fixture()
        self.proof['receipt'][0]['status'] = 'HOLD'
        self.write_archive_proof()
        self.assert_refused(entry, 'scanner HOLD')

    def test_verified_archive_missing_verify(self):
        entry = self.archive_fixture()
        (self.folder / 'verify.json').rename(self.folder / 'missing')
        self.assert_refused(entry, 'verify.json')

    def test_verified_archive_missing_recovery(self):
        entry = self.archive_fixture()
        (self.folder / 'recovery.json').rename(self.folder / 'missing')
        self.assert_refused(entry, 'recovery.json')

    def test_verified_archive_verify_status(self):
        entry = self.archive_fixture()
        self.proof['verify']['status'] = 'pending'
        self.write_archive_proof()
        self.assert_refused(entry, 'verify.json status')

    def test_verified_archive_recovery_status(self):
        entry = self.archive_fixture()
        self.proof['recovery']['status'] = 'pending'
        self.write_archive_proof()
        self.assert_refused(entry, 'recovery.json status')

    def test_verified_archive_pack_digest(self):
        entry = self.archive_fixture()
        self.proof['recovery']['sha256'] = '0' * 64
        self.write_archive_proof()
        self.assert_refused(entry, 'pack sha256')

    def test_verified_archive_pack_size(self):
        entry = self.archive_fixture()
        self.proof['recovery']['archive_bytes'] = 101
        self.write_archive_proof()
        self.assert_refused(entry, 'pack size')

    def test_verified_archive_drive_id(self):
        entry = self.archive_fixture()
        self.proof['recovery']['drive_id'] = 'other'
        self.write_archive_proof()
        self.assert_refused(entry, 'drive_id')

    def test_verified_archive_manifest_digest(self):
        entry = self.archive_fixture()
        self.proof['MANIFEST']['files'][0] = dict(self.proof['MANIFEST']['files'][0], sha256='b' * 64)
        self.write_archive_proof()
        self.assert_refused(entry, 'MANIFEST.json')

    def test_verified_archive_outside(self):
        entry = self.archive_fixture()
        outside = self.home / 'sample' / 'page.txt'
        self.original.rename(outside)
        self.assert_refused(dict(entry, path=str(outside)), 'docs.local')

    def test_verified_archive_not_ignored(self):
        self.assert_refused(self.archive_fixture(ignored=False), 'not ignored')

    def test_verified_archive_tracked(self):
        entry = self.archive_fixture()
        subprocess.run(['git', '-C', str(self.home / 'sample'), 'add', '-f', '--', str(self.original)],
                       env=self.module.git_env(), check=True)
        self.assert_refused(entry, 'not ignored')

    def test_verified_archive_other_repo(self):
        self.assert_refused(self.archive_fixture(repository='other'), 'repository')

    def test_verified_archive_symlink(self):
        entry = self.archive_fixture()
        dest = self.original.rename(self.home / 'copy')
        self.original.symlink_to(dest)
        self.assert_refused(entry, 'symlink')

    def test_verified_archive_parent_symlink(self):
        entry = self.archive_fixture()
        dest = self.original.parent.rename(self.home / 'other')
        self.original.parent.symlink_to(dest)
        self.assert_refused(entry, 'symlink')

    def test_verified_archive_directory(self):
        entry = self.archive_fixture()
        self.assert_refused(dict(entry, path=str(self.original.parent)), 'regular file')

    def test_verified_archive_hard_link(self):
        entry = self.archive_fixture()
        os.link(self.original, self.home / 'copy')
        self.assert_refused(entry, 'link count')

    def test_verified_archive_changed_since_preview(self):
        entry = self.archive_fixture()
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.original.write_bytes(b'Page')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2)
        self.assertIn('changed since preview', result.stderr)
        self.assertEqual(self.original.read_bytes(), b'Page')

    def test_verified_archive_late_change(self):
        entry = self.archive_fixture()
        check = self.module.confirm_root

        def change(bound):
            check(bound)
            self.original.write_bytes(b'Page')

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'confirm_root', change)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.original.read_bytes(), b'Page')

    def test_verified_archive_missing_key(self):
        entry = self.archive_fixture()
        del self.proof['receipt'][0]['heldMembers']
        self.write_archive_proof()
        self.assert_refused(entry, 'heldMembers')

    def test_verified_archive_malformed(self):
        entry = self.archive_fixture()
        (self.folder / 'receipt.json').write_text('[')
        self.assert_refused(entry, 'receipt.json')

    def test_verified_archive_deny(self):
        self.assert_refused(self.archive_fixture('notes/data.sqlite'), 'database deny list')

    def test_verified_archive_busy(self):
        entry = self.archive_fixture()
        self.stub('lsof', 'exit 0')
        self.assert_refused(entry, 'busy')

    def test_verified_archive_batch_busy(self):
        entry = self.archive_fixture()
        other = self.original.with_name('other.txt')
        other.write_bytes(b'page')
        for record, key in ((self.proof['MANIFEST'], 'files'), (self.proof['receipt'][0], 'members'),
                            (self.proof['recovery'], 'members')):
            row = record[key][0]
            record[key].append(dict(row, path=row['path'].replace('page.txt', 'other.txt')))
        self.proof['receipt'][0]['files'] = 2
        self.proof['recovery'].update(files=2, bytes=8)
        self.proof['MANIFEST']['total_bytes'] = self.proof['pack']['source_bytes'] = 8
        self.write_archive_proof()
        self.stub('lsof', 'case "$*" in *other.txt*) echo busy;; esac; exit 1')
        result = self.run_tool([entry, dict(entry, path=str(other))])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE', 'REFUSED'], result.stdout)
        self.assertIn('busy:', result.stdout)

    def test_verified_archive_new_hold_after_preview(self):
        entry = self.archive_fixture()
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.write_archive_proof('notes/page.txt\treview\n')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2)
        self.assertTrue(self.original.exists())

    def test_verified_archive_receipt_pin(self):
        entry = self.archive_fixture()
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.proof['verify']['drive_id'] = self.proof['recovery']['drive_id'] = 'different'
        self.write_archive_proof()
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2)
        self.assertTrue(self.original.exists())

    def test_verified_archive_duplicate_key(self):
        entry = self.archive_fixture()
        path = self.folder / 'verify.json'
        path.write_text('{"status":"pending",' + path.read_text()[1:])
        self.assert_refused(entry, 'invalid verify.json')

    def test_verified_archive_receipt_symlink(self):
        entry = self.archive_fixture()
        receipt = self.folder / 'MANIFEST.json'
        receipt.symlink_to(receipt.rename(self.home / 'other'))
        self.assert_refused(entry, 'invalid MANIFEST.json')

    def test_verified_archive_no_checkout(self):
        entry = self.archive_fixture()
        (self.home / 'sample' / '.git').rename(self.home / 'metadata')
        self.assert_refused(entry, 'Git repository root')

    def test_verified_archive_pack_source(self):
        entry = self.archive_fixture()
        self.proof['pack']['local_path'] = str(self.home / 'other' / 'docs.local' / 'chapter')
        self.write_archive_proof()
        self.assert_refused(entry, 'repository source')

    # ------------------------------------------------------------ staged receipts (verified-archive)
    # The W46 layout: the source is a whole <repo>/docs.local, packed from a copy (the stage) split
    # into units. Every name below is synthetic.
    STAGED_FILES = {'notes/a.txt': b'alpha', 'notes/b.txt': b'bravo', 'weave/deep/x/c.txt': b'charlie',
                    'weave/deep/x/d.txt': b'delta'}

    def staged_fixture(self, *, w46=None, units=('notes', 'weave/deep/x'), stage=None):
        """w46: the proof tree (stage, receipts, verify copies, archives); default outside the repo.
        Pass a path under <repo>/docs.local for the orchestrator case. stage overrides the stage path."""
        repo = self.home / 'sample'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=self.module.git_env())
        (repo / '.gitignore').write_text('/docs.local/\n')
        source = repo / 'docs.local'
        w46 = w46 or self.home / 'w46'
        stage = stage or w46 / 'stage' / 'sample' / 'docs.local'
        folder = w46 / 'receipts' / 'sample'
        archive = w46 / 'archives' / 'sample-docs.local.tar.zst'
        download = w46 / 'verify' / 'sample' / archive.name
        listing = archive.with_name(archive.name + '.listing.txt')
        packed_manifest = w46 / 'state' / 'manifests' / 'pack-manifest.json'
        for root in (source, stage):
            for rel, data in self.STAGED_FILES.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(data)
        for path in (archive, download, listing, packed_manifest):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'pack')
        folder.mkdir(parents=True)
        files = [dict(path=rel, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                 for rel, data in self.STAGED_FILES.items()]
        total = sum(row['bytes'] for row in files)
        pack = dict(archive=str(archive), bytes=100, sha256='a' * 64, status='ok')
        self.proof = {
            'verify': dict(pack, step='verify', local_path=None, drive_id='object', removed_at=None,
                           uploaded_at='2026-01-01', verified_at='2026-01-02'),
            'pack': dict(pack, step='pack', local_path=str(stage), held={}, source_bytes=total, md5='b' * 32,
                         entries=len(files), listing=str(listing), manifest=str(packed_manifest),
                         tree_fingerprint='c' * 64),
            'recovery': dict(status='VERIFIED', drive_id='object', archive_bytes=100, sha256='a' * 64,
                             download=str(download), files=len(files), bytes=total,
                             members=[dict(row, path='docs.local/' + row['path']) for row in files]),
            'MANIFEST': dict(source=str(source), unit='docs.local', stage=str(stage), units=list(units),
                             files=files, total_bytes=total, archive='folder/' + archive.name, local=str(archive),
                             partition_sha256='d' * 64, producer='fixture', restore='fixture', owner='fixture',
                             host='fixture'),
            'receipt': [dict(root=str(stage), status='CLEAR', heldMembers=0, held=[], reasons={},
                             files=len(files), members=files)],
        }
        root = stage.stat()
        entries = [dict(rel=rel, kind='d') for rel in ('notes', 'weave', 'weave/deep', 'weave/deep/x')]
        entries += [dict(rel=row['path'], kind='f', size=row['bytes'], sha256=row['sha256']) for row in files]
        self.packed = dict(version=1, local_path=str(stage), archive=str(archive), archive_sha256='a' * 64,
                           root=dict(dev=root.st_dev, ino=root.st_ino), entries=entries, excluded=[],
                           skipped_special=[], held={})
        self.folder, self.source, self.stage, self.w46 = folder, source, stage, w46
        self.archive, self.download, self.packed_manifest = archive, download, packed_manifest
        self.write_staged_proof()
        return [self.entry(source / rel, 'verified-archive', receipt_dir=str(folder)) for rel in self.STAGED_FILES]

    def write_staged_proof(self, held=''):
        """The pack manifest, then pack.json carrying its sha256, then the receipt folder."""
        data = json.dumps(self.packed, sort_keys=True).encode()
        self.packed_manifest.write_bytes(data)
        self.proof['pack']['manifest_sha256'] = hashlib.sha256(data).hexdigest()
        self.write_archive_proof(held)
        for name in ('upload.json', 'scan-cache.json'):
            (self.folder / name).write_text('{}')
        (self.folder / 'upload-manifest.tsv').write_text('path|bytes|sha256\n')

    def staged_verdicts(self, rows):
        result = self.run_tool(rows)
        return self.verdicts(result), result

    def assert_staged_refused(self, rows, needle, verdicts=None):
        got, result = self.staged_verdicts(rows)
        self.assertEqual(got, verdicts or ['REFUSED'] * len(rows), result.stdout + result.stderr)
        self.assertIn(needle, result.stdout)
        return result

    def test_staged_clean_every_member_eligible(self):
        # Master refuses this shape: 'receipt unit does not match the repository source'.
        rows = self.staged_fixture()
        got, result = self.staged_verdicts(rows)
        self.assertEqual(got, ['ELIGIBLE'] * 4, result.stdout + result.stderr)
        self.assertNotIn('receipt unit does not match', result.stdout)

    def test_staged_orchestrator_case_clean(self):
        # The proof tree lies inside the source docs.local; no unit overlaps it.
        rows = self.staged_fixture(w46=self.home / 'sample' / 'docs.local' / 'w46')
        got, result = self.staged_verdicts(rows)
        self.assertEqual(got, ['ELIGIBLE'] * 4, result.stdout + result.stderr)

    def test_staged_apply_removes_a_whole_unit(self):
        # Removing one member must not refuse its siblings at removal time.
        rows = self.staged_fixture()
        result = self.apply_with(rows)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count('REMOVED'), 4, result.stdout)
        for rel in self.STAGED_FILES:
            self.assertFalse((self.source / rel).exists(), rel)
            self.assertTrue((self.stage / rel).exists(), rel)
        for path in (self.archive, self.download, self.packed_manifest, self.folder / 'MANIFEST.json'):
            self.assertTrue(path.exists(), path)

    def test_staged_pack_local_path_not_stage(self):
        rows = self.staged_fixture()
        self.proof['pack']['local_path'] = str(self.source)
        self.write_staged_proof()
        self.assert_staged_refused(rows[:1], 'pack.json local_path is not the stage')
        # Every readable stage path is protected, so with siblings the source (named as a stage) holds
        # the other rows: they refuse as manifest conflicts, before their own check runs.
        self.assertEqual(self.staged_verdicts(rows)[0], ['REFUSED'] * 4)

    def test_staged_scan_root_not_stage(self):
        rows = self.staged_fixture()
        self.proof['receipt'][0]['root'] = str(self.source)
        self.write_staged_proof()
        self.assert_staged_refused(rows[:1], 'receipt.json root is not the stage')
        self.assertEqual(self.staged_verdicts(rows)[0], ['REFUSED'] * 4)

    def test_staged_stage_named_unlike_source(self):
        rows = self.staged_fixture(stage=self.home / 'w46' / 'stage' / 'sample' / 'copy')
        self.assert_staged_refused(rows, 'stage is not a clean absolute copy path')

    def test_staged_file_outside_every_unit(self):
        rows = self.staged_fixture(units=('notes',))
        self.assert_staged_refused(rows, 'a file lies outside every unit')

    def test_staged_file_in_two_units(self):
        rows = self.staged_fixture(units=('notes', 'weave', 'weave/deep/x'))
        self.assert_staged_refused(rows, 'a file lies in two units')

    def test_staged_duplicate_units(self):
        rows = self.staged_fixture(units=('notes', 'weave/deep/x', 'notes'))
        self.assert_staged_refused(rows, 'duplicate unit')

    def test_staged_unit_with_parent_step(self):
        rows = self.staged_fixture(units=('notes', 'weave/../weave/deep/x'))
        self.assert_staged_refused(rows, 'a unit is not a clean relative path')

    def test_staged_missing_staged_copy(self):
        rows = self.staged_fixture()
        (self.stage / 'notes/b.txt').unlink()
        result = self.assert_staged_refused(rows, "unit 'notes' refused: a member's staged copy is missing",
                                            ['REFUSED', 'REFUSED', 'ELIGIBLE', 'ELIGIBLE'])
        # The reason names the unit, never the private file.
        reasons = [line.split('\t')[4] for line in result.stdout.splitlines()[1:] if line.count('\t') >= 4]
        self.assertFalse([why for why in reasons if 'b.txt' in why], reasons)

    def test_staged_copy_differs(self):
        rows = self.staged_fixture()
        (self.stage / 'notes/b.txt').write_bytes(b'BRAVO')
        self.assert_staged_refused(rows, "unit 'notes' refused: a member's staged copy differs from MANIFEST.json",
                                   ['REFUSED', 'REFUSED', 'ELIGIBLE', 'ELIGIBLE'])

    def test_staged_copy_is_a_symlink(self):
        rows = self.staged_fixture()
        copy = self.stage / 'notes/b.txt'
        copy.unlink()
        copy.symlink_to(self.source / 'notes/b.txt')
        self.assert_staged_refused(rows, "a member's staged copy is not a regular file",
                                   ['REFUSED', 'REFUSED', 'ELIGIBLE', 'ELIGIBLE'])

    def test_staged_copy_is_the_original(self):
        rows = self.staged_fixture()
        copy = self.stage / 'notes/b.txt'
        copy.unlink()
        os.link(self.source / 'notes/b.txt', copy)
        # Row b refuses on its own link count; row a refuses because its unit does.
        result = self.assert_staged_refused(rows[:1], "a member's staged copy is the original itself")
        self.assertIn("unit 'notes'", result.stdout)

    def test_staged_original_changed_refuses_whole_unit(self):
        rows = self.staged_fixture()
        (self.source / 'notes/b.txt').write_bytes(b'BRAVO')
        result = self.assert_staged_refused(rows, "unit 'notes' refused: a member's original no longer matches",
                                            ['REFUSED', 'REFUSED', 'ELIGIBLE', 'ELIGIBLE'])
        # The unchanged sibling refuses for its unit, not for its own bytes.
        first = [line for line in result.stdout.splitlines() if line.endswith('a.txt') or 'notes/a.txt' in line][0]
        self.assertIn("unit 'notes' refused", first)

    def test_staged_manifest_edited_after_packing(self):
        rows = self.staged_fixture()
        data = b'BRAVO'
        for root in (self.source, self.stage):
            (root / 'notes/b.txt').write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        for record in (self.proof['MANIFEST']['files'], self.proof['receipt'][0]['members'],
                       self.proof['recovery']['members']):
            record[1]['sha256'] = digest
        # The pack manifest still holds what was packed; only the receipt folder was edited.
        data = self.packed_manifest.read_bytes()
        self.write_archive_proof()
        self.assertEqual(self.packed_manifest.read_bytes(), data)
        self.assert_staged_refused(rows, 'MANIFEST.json disagrees with the pack manifest')

    def test_staged_pack_manifest_edited(self):
        rows = self.staged_fixture()
        self.packed_manifest.write_bytes(self.packed_manifest.read_bytes() + b' ')
        self.assert_staged_refused(rows, 'the pack manifest differs from pack.json manifest_sha256')

    def test_staged_pack_manifest_missing(self):
        rows = self.staged_fixture()
        self.packed_manifest.unlink()
        self.assert_staged_refused(rows, 'the pack manifest is missing or unreadable')

    def test_staged_pack_manifest_other_pack(self):
        rows = self.staged_fixture()
        self.packed['archive_sha256'] = 'e' * 64
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'the pack manifest names another pack')

    def test_staged_stage_replaced_since_pack(self):
        rows = self.staged_fixture()
        self.packed['root']['ino'] += 1
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'the stage is not the directory the pack read')

    def test_staged_stage_after_reboot_dev_changed(self):
        # macOS renumbers st_dev at mount time: after a reboot the same stage (same path, same inode)
        # reports another device. The M1 case: the pack recorded dev=16777232, the stage now has 16777230.
        rows = self.staged_fixture()
        self.packed['root']['dev'] += 2
        self.write_staged_proof()
        got, result = self.staged_verdicts(rows)
        self.assertEqual(got, ['ELIGIBLE'] * 4, result.stdout + result.stderr)
        self.assertNotIn('the stage is not the directory the pack read', result.stdout)

    def test_staged_stage_swapped_at_same_path(self):
        # A new directory with the same bytes at the stage's path is another inode: still refused,
        # whatever device the pack recorded.
        rows = self.staged_fixture()
        moved = self.stage.with_name('docs.local.old')
        self.stage.rename(moved)
        shutil.copytree(moved, self.stage)
        self.assertNotEqual(self.stage.stat().st_ino, self.packed['root']['ino'])
        self.packed['root']['dev'] = self.stage.stat().st_dev
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'the stage is not the directory the pack read')

    def test_staged_stage_inode_not_an_integer(self):
        rows = self.staged_fixture()
        self.packed['root']['ino'] = str(self.packed['root']['ino'])
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'the stage is not the directory the pack read')

    def test_staged_pack_manifest_names_another_stage(self):
        # The path binding carries the stage identity together with the inode.
        rows = self.staged_fixture()
        self.packed['local_path'] = str(self.stage.with_name('other'))
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'the pack manifest names another pack')

    def test_staged_manifest_bound_by_its_own_bytes(self):
        # When pack.json manifest_sha256 is MANIFEST.json's own sha256, the bytes bind it directly.
        rows = self.staged_fixture()
        self.packed_manifest.unlink()
        self.write_archive_proof()
        self.proof['pack']['manifest'] = str(self.folder / 'MANIFEST.json')
        self.proof['pack']['manifest_sha256'] = hashlib.sha256(
            (self.folder / 'MANIFEST.json').read_bytes()).hexdigest()
        self.write_archive_proof()
        got, result = self.staged_verdicts(rows)
        self.assertEqual(got, ['ELIGIBLE'] * 4, result.stdout + result.stderr)

    def test_staged_recovery_members_disagree(self):
        rows = self.staged_fixture()
        self.proof['recovery']['members'][0]['path'] = 'docs.local/notes/other.txt'
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'MANIFEST.json disagrees with recovery members')

    def test_staged_two_scanner_results(self):
        rows = self.staged_fixture()
        self.proof['receipt'] *= 2
        self.write_staged_proof()
        self.assert_staged_refused(rows, 'expected one scanner result in receipt.json')

    def inside_source(self):
        return self.staged_fixture(w46=self.home / 'sample' / 'docs.local' / 'w46')

    def test_staged_target_inside_stage(self):
        self.inside_source()
        self.assert_staged_refused([self.entry(self.stage / 'notes/a.txt', 'verified-archive',
                                               receipt_dir=str(self.folder))], 'target is or lies inside the stage')

    def test_staged_target_inside_receipt_folder(self):
        self.inside_source()
        self.assert_staged_refused([self.entry(self.folder / 'upload.json', 'verified-archive',
                                               receipt_dir=str(self.folder))], 'cannot remove a receipt')

    def test_staged_target_is_verify_copy(self):
        self.inside_source()
        self.assert_staged_refused([self.entry(self.download, 'verified-archive', receipt_dir=str(self.folder))],
                                   'target is or lies inside the verify folder')

    def test_staged_target_is_archive(self):
        self.inside_source()
        self.assert_staged_refused([self.entry(self.archive, 'verified-archive', receipt_dir=str(self.folder))],
                                   'target is or lies inside the archive')

    def test_staged_target_is_pack_manifest(self):
        self.inside_source()
        self.assert_staged_refused([self.entry(self.packed_manifest, 'verified-archive',
                                               receipt_dir=str(self.folder))],
                                   'target is or lies inside the pack manifest')

    def test_staged_unit_contains_proof_tree(self):
        # Orchestrator case: the proof tree sits under weave/, and a unit 'weave' would sweep it.
        rows = self.staged_fixture(w46=self.home / 'sample' / 'docs.local' / 'weave' / 'w46',
                                   units=('notes', 'weave'))
        self.assert_staged_refused(rows, "unit 'weave' refused: the unit overlaps the stage",
                                   ['ELIGIBLE', 'ELIGIBLE', 'REFUSED', 'REFUSED'])

    def test_staged_conflict_pass_is_linear_in_rows(self):
        # W46 has thousands of rows per receipt folder. Rows sharing a receipt share its proofs, so the
        # manifest-conflict pass must compare each target once per distinct proof path, not per row:
        # 24 rows cost under 12 identity climbs each (quadratic: 24 x 23 x folders).
        self.STAGED_FILES = {f'unit{i % 2}/f{i:02d}.txt': f'body {i}'.encode() for i in range(24)}
        rows = self.staged_fixture(units=('unit0', 'unit1'))
        self.packed['entries'] = [e for e in self.packed['entries'] if e['kind'] == 'f']
        self.write_staged_proof()
        real, calls = self.module.inside_by_identity, []

        def counted(*args):
            calls.append(args)
            return real(*args)

        result = self.run_tool(rows, patches=[mock.patch.object(self.module, 'inside_by_identity', counted)])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'] * 24, result.stdout + result.stderr)
        self.assertLess(len(calls), 12 * 24, len(calls))

    def test_staged_stage_is_proof_for_other_rows(self):
        # A build-output row that would sweep the stage of a staged row refuses, and so does that row.
        output = self.home / 'proj' / 'dist'
        rows = self.staged_fixture(stage=output / 'stage' / 'sample' / 'docs.local')
        build = self.entry(output)
        self.assert_conflict([build, rows[0]], [output, self.stage / 'notes/a.txt'])
        preview = self.run_tool([build, rows[0]])
        self.assertIn('contains the stage', preview.stdout)

    # Codex review round 1 on #1644, finding 1: a row inside the stage removes staged copies too.
    def test_staged_row_inside_stage_conflicts(self):
        # Unit dist holds dist/a.txt. A build-output row for stage/dist would remove the very copy that
        # authorizes removing source/dist/a.txt, so both rows refuse, in either order.
        self.STAGED_FILES = {'dist/a.txt': b'alpha'}
        rows = self.staged_fixture(units=('dist',))
        build = self.entry(self.stage / 'dist')
        for manifest in ([build, rows[0]], [rows[0], build]):
            with self.subTest(first=manifest[0]['kind']):
                self.assert_conflict(manifest, [self.stage / 'dist/a.txt', self.source / 'dist/a.txt'])
                preview = self.run_tool(manifest)
                self.assertIn('is inside the stage', preview.stdout)
                self.assertIn('stage contains another manifest target', preview.stdout)

    def test_staged_row_beside_stage_stays_eligible(self):
        # Near miss: a build-output folder next to the stage, neither over nor under it.
        rows = self.staged_fixture()
        beside = self.stage.parent / 'dist'
        beside.mkdir()
        (beside / 'pkg.js').write_text('rebuild me')
        got, result = self.staged_verdicts([self.entry(beside)] + rows)
        self.assertEqual(got, ['ELIGIBLE'] * 5, result.stdout + result.stderr)

    # Finding 2: a missing receipt part keeps every stage path it can still read protected.
    def stage_under_build_output(self):
        output = self.home / 'proj' / 'dist'
        rows = self.staged_fixture(stage=output / 'stage' / 'sample' / 'docs.local')
        return self.entry(output), rows, output

    def test_staged_missing_verify_keeps_stage_protected(self):
        build, rows, output = self.stage_under_build_output()
        (self.folder / 'verify.json').unlink()
        self.assert_conflict([build, rows[0]], [output, self.stage / 'notes/a.txt'])
        self.assertIn('contains the stage', self.run_tool([build, rows[0]]).stdout)

    def test_staged_missing_manifest_keeps_stage_protected(self):
        # MANIFEST.json gone: pack.json local_path and the scanner root still name the stage.
        build, rows, output = self.stage_under_build_output()
        (self.folder / 'MANIFEST.json').unlink()
        self.assert_conflict([build, rows[0]], [output, self.stage / 'notes/a.txt'])
        self.assertIn('contains the stage', self.run_tool([build, rows[0]]).stdout)

    # Codex review round 2 on #1644, finding 1: a stale MANIFEST.json stage must not hide the stage the
    # pack and the scanner still name. Every readable stage path is protected, in both row orders.
    def test_staged_stale_manifest_stage_keeps_real_stage_protected(self):
        build, rows, output = self.stage_under_build_output()
        self.proof['MANIFEST']['stage'] = str(output.parent / 'old' / 'docs.local')
        self.write_staged_proof()
        for manifest in ([build, rows[0]], [rows[0], build]):
            with self.subTest(first=manifest[0]['kind']):
                self.assert_conflict(manifest, [output, self.stage / 'notes/a.txt'])
                self.assertIn('contains the stage', self.run_tool(manifest).stdout)

    def test_staged_pack_manifest_alone_names_stage(self):
        # Near the same hole: MANIFEST.json, pack.json and the scanner all name a stale path; only the
        # pack manifest's local_path still names the real stage, and that alone keeps it protected.
        build, rows, output = self.stage_under_build_output()
        stale = str(output.parent / 'old' / 'docs.local')
        self.proof['MANIFEST']['stage'] = self.proof['pack']['local_path'] = stale
        self.proof['receipt'][0]['root'] = stale
        self.write_staged_proof()
        for manifest in ([build, rows[0]], [rows[0], build]):
            with self.subTest(first=manifest[0]['kind']):
                self.assert_conflict(manifest, [output, self.stage / 'notes/a.txt'])

    def test_staged_unknown_stage_fails_closed(self):
        # Nothing readable names the stage any more: every other row refuses, even an unrelated one.
        rows = self.staged_fixture()
        for name in ('MANIFEST.json', 'pack.json', 'receipt.json'):
            (self.folder / name).unlink()
        build = self.entry(self.build_output())
        self.assert_conflict([build, rows[0]], [Path(build['path']), self.stage / 'notes/a.txt'])
        self.assertIn('cannot be established', self.run_tool([build, rows[0]]).stdout)

    def test_staged_missing_verify_unrelated_row_stays_eligible(self):
        # Near miss: the stage is still known, so a row that does not touch it is not refused.
        rows = self.staged_fixture()
        (self.folder / 'verify.json').unlink()
        got, result = self.staged_verdicts([self.entry(self.build_output()), rows[0]])
        self.assertEqual(got, ['ELIGIBLE', 'REFUSED'], result.stdout + result.stderr)
        self.assertNotIn('manifest conflict', result.stdout)

    # Finding 3: no receipt authorizes removing an active collab file.
    def test_staged_collab_member_refused(self):
        self.STAGED_FILES = {'collab/inbox.md': b'inbox', 'collaborate/x.txt': b'x-ray', 'notes/a.txt': b'alpha'}
        rows = self.staged_fixture(units=('collab', 'collaborate', 'notes'))
        result = self.assert_staged_refused(rows, 'docs.local/collab', ['REFUSED', 'ELIGIBLE', 'ELIGIBLE'])
        self.assertIn('active collab folder', result.stdout)
        self.assertTrue((self.source / 'collab/inbox.md').exists())

    # Finding 4: the target's own staged copy is checked again right before its original is unlinked.
    def rewrite_before_removal(self, on_call, rel, data=b'ALPHA'):
        """Patch remove_entry: before its on_call-th call (after apply's own evaluation), overwrite the
        staged copy of rel with same-length bytes."""
        real, calls = self.module.remove_entry, []

        def wrapped(*args, **kwargs):
            calls.append(args)
            if len(calls) == on_call:
                (self.stage / rel).write_bytes(data)
            return real(*args, **kwargs)
        return mock.patch.object(self.module, 'remove_entry', wrapped)

    def test_staged_copy_rewritten_before_unlink_refuses(self):
        rows = self.staged_fixture()
        result = self.apply_with(rows[:1], patches=[self.rewrite_before_removal(1, 'notes/a.txt')])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("staged copy differs from MANIFEST.json", result.stderr)
        self.assertNotIn('REMOVED', result.stdout)
        self.assertTrue((self.source / 'notes/a.txt').exists())

    def test_staged_copy_recheck_skips_removed_siblings(self):
        # a.txt is removed first; b.txt's own staged copy then changes. b refuses on its own copy, and
        # a's absence (a removed sibling) is not what refuses it.
        rows = self.staged_fixture()
        result = self.apply_with(rows[:2], patches=[self.rewrite_before_removal(2, 'notes/b.txt', b'BRAVO')])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count('REMOVED'), 1, result.stdout)
        self.assertIn("staged copy differs from MANIFEST.json", result.stderr)
        self.assertNotIn('missing', result.stderr)
        self.assertFalse((self.source / 'notes/a.txt').exists())
        self.assertTrue((self.source / 'notes/b.txt').exists())

    # Codex review round 2 on #1644, finding 2: one directory must not prove the stage's inode while
    # another supplies the member bytes. The recorded stage loses notes/a.txt; a byte-identical copy
    # (another inode, same volume) is swapped in at the stage path right before the second stage open.
    def root_swapped_before_second_open(self, whole_units, role='stage'):
        rows = self.staged_fixture()
        entry, target = rows[0], self.source / 'notes/a.txt'
        with self.module.check_path(target, self.home, archive_file=True) as bound:
            planned = self.module.inspect_archive(bound, entry, {})[1]
        root = getattr(self, role)
        copy = root.with_name('docs.local.copy')
        shutil.copytree(root, copy)
        if role == 'stage':
            (root / 'notes/a.txt').rename(root / 'notes/a.txt.away')
        else:  # the bound source's sibling changed, so its unit must refuse; the copy still matches
            (root / 'notes/b.txt').write_bytes(b'BRAVO')
        real, opens, swapped = self.module.open_root, [], []

        def racing_open(path):
            if Path(path) == root:
                opens.append(path)
                if len(opens) == 2:
                    root.rename(root.with_name('docs.local.recorded'))
                    copy.rename(root)
                    swapped.append(True)
            return real(path)

        with mock.patch.object(self.module, 'open_root', racing_open), \
                self.module.check_path(target, self.home, archive_file=True) as bound:
            try:
                got = self.module.inspect_archive(bound, entry, {}, whole_units=whole_units)[1]
            except self.module.Refused as error:
                got = str(error)
        self.assertEqual(swapped, [True], opens)
        self.assertNotEqual(got, planned)
        self.assertIn(f'the {role} is not the directory bound at the start of this run', got)

    def test_staged_stage_swapped_before_copy_recheck(self):
        # The removal-time read (whole_units=False, check_copy): the reviewer's falsifier.
        self.root_swapped_before_second_open(whole_units=False)

    def test_staged_stage_swapped_before_unit_check(self):
        # The preview-time unit read (verify_unit) walks from a descriptor checked the same way.
        self.root_swapped_before_second_open(whole_units=True)

    def test_staged_source_swapped_before_unit_check(self):
        # Same shape for the originals: a byte-identical copy of the source cannot vouch for a unit
        # whose bound source changed. (On 9981b3ca the source had no binding open, so no second open.)
        self.root_swapped_before_second_open(whole_units=True, role='source')

    def test_staged_source_swapped_after_target_bound(self):
        # The target is proved through its bound fd, but the unit check re-read its original (and its
        # siblings) through a fresh open of the source path. Swap a byte-identical copy in at that path
        # after the target is bound: the copy must not vouch for the target's real, changed unit.
        rows = self.staged_fixture()
        entry, target = rows[0], self.source / 'notes/a.txt'
        with self.module.check_path(target, self.home, archive_file=True) as bound:
            planned = self.module.inspect_archive(bound, entry, {})[1]
        copy = self.source.with_name('docs.local.copy')
        shutil.copytree(self.source, copy)
        (self.source / 'notes/b.txt').write_bytes(b'BRAVO')
        with self.module.check_path(target, self.home, archive_file=True) as bound:
            self.source.rename(self.source.with_name('docs.local.recorded'))
            copy.rename(self.source)
            try:
                got = self.module.inspect_archive(bound, entry, {})[1]
            except self.module.Refused as error:
                got = str(error)
        self.assertNotEqual(got, planned)
        self.assertIn('the target is not inside the bound source', got)

    # ------------------------------------------------------------ the quick questions, again right before the removal
    def during_removal(self, owner, step, call, action):
        """Patches that run action right after the call-th call of owner.step inside apply's removal of a row
        returns. Apply's own first pass over the manifest does not count."""
        real_remove, real_step, calls = self.module.remove_entry, getattr(owner, step), []

        def remove(*args, **options):
            calls.append('removal')
            return real_remove(*args, **options)

        def wrapped(*args, **options):
            result = real_step(*args, **options)
            if calls:
                calls.append(step)
                if len(calls) == call + 1:
                    action()
            return result
        return [mock.patch.object(self.module, 'remove_entry', remove), mock.patch.object(owner, step, wrapped)]

    def new_home(self, name):
        self.home = self.base / name
        self.home.mkdir()

    def assert_kept(self, entry, patches, needle):
        result = self.apply_with([entry], patches=patches)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(needle, result.stderr)
        self.assertTrue(Path(entry['path']).exists())

    def test_drive_raw_asks_drive_and_git_after_the_open_file_check(self):
        cases = [('Drive', 'check_lsof', 'Drive trashed must be false'), ('Git', 'check_lsof', 'inside a Git'),
                 ('Git', 'drive_metadata', 'inside a Git')]
        for index, (change, step, needle) in enumerate(cases):
            with self.subTest(change=change, step=step):
                self.new_home(f'raw{index}')
                target, _, entry = self.raw_fixture()
                action = {'Drive': lambda: self.remote.update(trashed=True),
                          'Git': lambda: self.fixture_git('init', '-q', target.parent)}[change]
                self.assert_kept(entry, self.during_removal(self.module, step, 1, action), needle)

    def test_verified_archive_asks_git_and_receipts_after_the_last_hash(self):
        def tracked():
            self.fixture_git('-C', self.home / 'sample', 'add', '-f', target)

        def not_ignored():
            (self.home / 'sample/.gitignore').write_text('')

        def other_repository():
            self.fixture_git('init', '-q', target.parent)

        def receipt_emptied():
            (self.folder / 'verify.json').write_text('{}')

        def receipt_rewritten():
            path = self.folder / 'verify.json'
            path.write_bytes(path.read_bytes() + b'\n')

        def pack_manifest():
            self.packed_manifest.write_bytes(b'{}')

        def protected_folder():
            (self.source / 'collab').symlink_to(target.parent)

        both = [(tracked, 'not ignored by the repository'), (not_ignored, 'not ignored by the repository'),
                (other_repository, 'outside the repository docs.local'), (receipt_emptied, 'missing receipt key'),
                (receipt_rewritten, 'receipts changed during verification')]
        staged = [(pack_manifest, 'the pack manifest differs from pack.json manifest_sha256'),
                  (protected_folder, 'target is or lies inside the active collab folder')]
        # The direct shape hashes the original; the staged one hashes the original, then its staged copy.
        for shape, hashes, changes in (('direct', (1,), both), ('staged', (1, 2), both + staged)):
            for change, needle in changes:
                for call in hashes:
                    with self.subTest(shape=shape, change=change.__name__, hash=call):
                        self.new_home(f'{shape}-{change.__name__}-{call}')
                        entry = self.archive_fixture() if shape == 'direct' else self.staged_fixture()[0]
                        target = Path(entry['path'])
                        self.assert_kept(entry, self.during_removal(hashlib, 'file_digest', call, change), needle)

    def test_staged_folders_are_the_same_after_the_last_hash(self):
        """MANIFEST.json bound by its own bytes records no stage inode, so this run's own binding is what holds."""
        rows = self.staged_fixture()
        self.proof['pack']['manifest_sha256'] = hashlib.sha256((self.folder / 'MANIFEST.json').read_bytes()).hexdigest()
        self.write_archive_proof()

        def swap():
            moved = self.stage.rename(self.stage.with_name('docs.local.old'))
            shutil.copytree(moved, self.stage)
        self.assert_kept(rows[0], self.during_removal(hashlib, 'file_digest', 2, swap), 'stage or source changed')

    def test_verified_archive_asks_for_open_files_after_the_hashes(self):
        for shape, call in (('direct', 1), ('staged', 1), ('staged', 2)):
            with self.subTest(shape=shape, hash=call):
                self.new_home(f'open-{shape}-{call}')
                self.stub('lsof', 'exit 1')
                entry = self.archive_fixture() if shape == 'direct' else self.staged_fixture()[0]
                opened = self.during_removal(hashlib, 'file_digest', call, lambda: self.stub('lsof', 'exit 0'))
                self.assert_kept(entry, opened, 'busy: a process has a file open')

    def test_staged_copy_is_the_hashed_one_after_the_last_git_question(self):
        rows = self.staged_fixture()
        copy = self.stage / 'notes/a.txt'
        for name, change in (('same size', lambda: copy.write_bytes(b'ALPHA')), ('gone', copy.unlink)):
            with self.subTest(name=name):
                late = self.during_removal(self.module, 'archive_repo', 2, change)
                self.assert_kept(rows[0], late, "a member's staged copy")
                copy.write_bytes(b'alpha')

    # What apply does after it last binds the target, up to the removal: only quick questions, in this order. A hash, a
    # content scan, an open-file check or a Drive lookup there would show up in the list and fail the test.
    SLOW_STEPS = ('copy_digests', 'inspect_tree', 'check_lsof', 'check_drive_copy')

    def last_steps(self, entry, quick):
        steps = []

        def note(owner, step):
            real = getattr(owner, step)

            def noted(*args, **options):
                steps.append(step)
                return real(*args, **options)
            return mock.patch.object(owner, step, noted)
        patches = [note(self.module, step) for step in ('remove_entry', 'check_path', 'remove_bound', *self.SLOW_STEPS,
                                                        *quick)]
        patches += [note(hashlib, step) for step in ('file_digest', 'md5')] + [note(os, 'unlink')]
        patches.append(note(self.module.StagedUnits, 'check_copy'))
        # The quick questions hash receipts and rulings whole. A hash fed in pieces, or one of the target's own bytes
        # (a staged copy has the same ones), is a file being hashed.
        target, sha256 = Path(entry['path']), hashlib.sha256
        held = {path.read_bytes() for path in (target, *target.rglob('*')) if path.is_file()}

        def hashed(*data, **options):
            if not data or data[0] in held:
                steps.append('sha256 of a file')
            return sha256(*data, **options)
        patches.append(mock.patch.object(hashlib, 'sha256', hashed))
        result = self.apply_with([entry], patches=patches)
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = steps[steps.index('remove_entry'):]
        steps = steps[:min(steps.index(end) for end in ('remove_bound', 'unlink') if end in steps)]
        return steps[len(steps) - steps[::-1].index('check_path'):]

    def test_only_quick_questions_after_the_last_binding(self):
        def ruled():
            target, _, entry = self.ruled_folder()
            (target / 'a.txt').write_text('x')
            return entry
        archive, build = ['decide_archive', 'archive_repo'], ['tree_identity', 'decide_build_output']
        for index, (name, make, expected) in enumerate((
                ('raw', lambda: self.raw_fixture()[2], ['outside_every_repo', 'check_eval_ruling']),
                ('archive', self.archive_fixture, archive),
                ('staged archive', lambda: self.staged_fixture()[0], [*archive, 'check_copy']),
                ('ruled folder', ruled, ['outside_every_repo', 'walk_fd', 'check_eval_ruling']),
                ('dist', lambda: self.entry(self.build_output()), build),
                ('node_modules', lambda: self.entry(self.node_modules_row()), build),
                ('.build.noindex', lambda: self.entry(self.swiftpm_folder()), build))):
            with self.subTest(name=name):
                self.new_home(f'order{index}')
                quick = {step for step in expected if step != 'check_copy'}
                self.assertEqual(self.last_steps(make(), quick), expected)

    def test_ruled_folder_asks_for_open_files_after_the_scan(self):
        target, _, entry = self.ruled_folder()
        (target / 'a.txt').write_text('x')
        opened = self.during_removal(self.module, 'inspect_tree', 1, lambda: self.stub('lsof', 'exit 0'))
        self.assert_kept(entry, opened, 'busy: a process has a file open')
        self.assertTrue((target / 'a.txt').exists())

    def test_ruled_folder_decides_again_after_the_last_open_file_check(self):
        for index, (change, needle) in enumerate((
                ('new file', 'target changed'), ('rewrite', 'target changed'), ('ruling', 'ruling_file changed'),
                ('Git', 'inside a Git'))):
            with self.subTest(change=change):
                self.new_home(f'ruled{index}')
                target, ruling, entry = self.ruled_folder()
                (target / 'a.txt').write_text('x')
                action = {'new file': lambda: (target / 'z.txt').write_text('x'),
                          'rewrite': lambda: (target / 'a.txt').write_text('y'),
                          'ruling': lambda: ruling.write_text(f'{target}\nmore\n'),
                          'Git': lambda: self.fixture_git('init', '-q', target.parent)}[change]
                self.assert_kept(entry, self.during_removal(self.module, 'unused', 2, action), needle)
                self.assertTrue((target / 'a.txt').exists())

    def test_ruled_folder_reads_the_ruling_after_the_last_git_question(self):
        target, ruling, entry = self.ruled_folder()
        (target / 'a.txt').write_text('x')
        late = self.during_removal(self.module, 'outside_every_repo', 2, lambda: ruling.write_text('withdrawn\n'))
        self.assert_kept(entry, late, 'ruling_file must name the exact target')

    PLAIN_BUILD_NAMES = ('.build', '.pytest_cache', '.venv', 'DerivedData', '__pycache__', 'dist', 'venv')

    def test_build_output_needs_a_checkout_that_tracks_nothing_in_it(self):
        self.assertEqual(self.module.BUILD_OUTPUT_NAMES - self.module.REGENERABLE_OUTPUT, set(self.PLAIN_BUILD_NAMES))
        for name in self.PLAIN_BUILD_NAMES:
            with self.subTest(name=name):
                target = self.build_output(f'plain-{name}/{name}')
                (target / 'own.txt').write_text('mine')
                self.assert_refused(self.entry(target, checkout=False), f'{name} is outside any Git checkout')
                row, checkout = self.entry(target), target.parent
                self.fixture_git('-C', checkout, 'add', '-f', target / 'own.txt')
                self.assert_refused(row, f'Git tracks files in this {name}')
                self.fixture_git('-C', checkout, 'rm', '-q', '--cached', target / 'own.txt')
                result = self.apply_with([row])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(target.exists())

    def test_build_output_asks_git_last(self):
        for name, make in (('dist', lambda: self.build_output('late/dist')),
                           ('node_modules', lambda: self.node_modules_row('late-modules')),
                           ('.build.noindex', lambda: self.swiftpm_folder('swift-late'))):
            for step in ('unused', 'tree_identity'):
                with self.subTest(name=name, step=step):
                    self.new_home(f'{step}-{name}')
                    target = make()
                    child = next(path for path in sorted(target.rglob('*')) if path.is_file())
                    checkout = target.parent.parent if name == '.build.noindex' else target.parent
                    late = self.during_removal(self.module, step, 1,
                                               lambda: self.fixture_git('-C', checkout, 'add', '-f', child))
                    self.assert_kept(self.entry(target), late, 'Git tracks files in this')
                    self.assertTrue(child.exists())

    def commit_all(self, repo):
        self.fixture_git('-C', repo, 'add', '-A')
        self.fixture_git('-C', repo, '-c', 'user.name=f', '-c', 'user.email=f@example.invalid', 'commit', '-qm', 'f')

    def test_every_enclosing_checkout_is_asked(self):
        def nested(target, child, *inner):
            """home/<first folder> tracks child; each inner folder then becomes a checkout of its own."""
            outer = self.home / target.relative_to(self.home).parts[0]
            self.fixture_git('init', '-q', outer)
            self.fixture_git('-C', outer, 'add', '-f', child)
            for folder in inner:
                self.fixture_git('init', '-q', folder)
            return target

        def dist():
            target = self.build_output('one/sub/dist')
            return self.entry(nested(target, target / 'pkg.js', target.parent))

        def dist_two_levels():
            target = self.build_output('two/a/b/dist')
            return self.entry(nested(target, target / 'pkg.js', target.parent, target.parent.parent))

        def renamed_parent():
            target = self.build_output('three/sub/dist')
            nested(target, target / 'pkg.js')
            target.parent.rename(target.parent.with_name('temp')).rename(target.parent.with_name('Sub'))
            return self.entry(self.home / 'three/Sub/dist')

        def noindex():
            folder = self.swiftpm_folder('swift', repository='four/voicelayer')
            self.eligible(self.entry(folder))
            inner, outer = folder.parent.parent / '.git', self.home / folder.relative_to(self.home).parts[0]
            aside = inner.rename(self.home / 'aside')  # else Git adds the inner checkout as a submodule, not its files
            self.fixture_git('init', '-q', outer)
            self.fixture_git('-C', outer, 'add', '-f', folder / 'workspace-state.json')
            aside.rename(inner)
            return self.entry(folder)

        def sparse_index():
            target = self.put_tree(self.home / 'five/other/dist', {'pkg.js': 'x'})
            repo = target.parent.parent
            self.put_tree(repo, {'keep/k': 'k', 'more/m': 'm'})
            self.fixture_git('init', '-q', repo)
            self.commit_all(repo)
            self.fixture_git('-C', repo, 'sparse-checkout', 'set', '--cone', '--sparse-index', 'keep')
            return self.entry(self.build_output('five/other/dist'))

        def cache():
            target = self.put_tree(self.home / '.bun/install/cache', {'left@1@@@1/package.json': '{}',
                                                                      'left@1@@@1/token.js': 'x'})
            self.eligible(self.entry(target, 'cache'))
            return self.entry(nested(target, target / 'left@1@@@1/token.js', target.parent), 'cache')

        def renamed_non_ascii_parent():
            target = self.build_output('six/école/dist')
            nested(target, target / 'pkg.js')
            target.parent.rename(target.parent.with_name('temp')).rename(target.parent.with_name('École'))
            return self.entry(self.home / 'six/École/dist')

        def non_ascii_index_for_an_ascii_parent():
            target = self.build_output('seven/\u212aeep/dist')  # the Kelvin sign: the volume finds it as K and k
            nested(target, target / 'pkg.js')
            target.parent.rename(target.parent.with_name('temp')).rename(target.parent.with_name('keep'))
            return self.entry(self.home / 'seven/keep/dist')

        for make in (dist, dist_two_levels, renamed_parent, renamed_non_ascii_parent, non_ascii_index_for_an_ascii_parent,
                     noindex, sparse_index, cache):
            with self.subTest(make.__name__):
                self.new_home(f'enclosing-{make.__name__}')
                self.assert_refused(make(), 'Git tracks ')

    def test_a_git_file_that_leads_nowhere_refuses(self):
        for name, link in (('gone', 'gitdir: {outer}/.git/worktrees/gone\n'), ('relative', 'gitdir: nowhere\n')):
            for tracked in (True, False):
                with self.subTest(name=name, tracked=tracked):
                    self.new_home(f'nowhere-{name}-{tracked}')
                    target = self.build_output('outer/middle/inner/dist')
                    outer = self.home / 'outer'
                    self.fixture_git('init', '-q', outer)
                    if tracked:
                        self.fixture_git('-C', outer, 'add', '-f', target / 'pkg.js')
                    self.fixture_git('init', '-q', target.parent)
                    if not tracked:
                        self.eligible(self.entry(target))
                    (outer / 'middle/.git').write_text(link.format(outer=outer))
                    self.assert_refused(self.entry(target), 'git rev-parse failed or warned (exit 128)')

    def test_a_git_file_that_leads_nowhere_does_not_prove_outside(self):
        def raw():
            target, _, entry = self.raw_fixture()
            return entry, target.parent.parent, 'drive-verified-raw target'

        def ruled():
            target, _, entry = self.ruled_folder()
            (target / 'a.txt').write_text('x')
            return entry, target.parent, 'ruled-folder target'
        for make in (raw, ruled):
            with self.subTest(make.__name__):
                self.new_home(f'outside-{make.__name__}')
                entry, folder, role = make()
                self.eligible(entry)
                (folder / '.git').write_text('gitdir: nowhere\n')
                self.assert_refused(entry, f'git could not prove the {role} is outside every repo (exit 128)')
                (folder / '.git').unlink()
                late = self.during_removal(self.module, 'check_lsof', 1,
                                           lambda: (folder / '.git').write_text('gitdir: nowhere\n'))
                self.assert_kept(entry, late, f'git could not prove the {role} is outside every repo')
                (folder / '.git').unlink()
                result = self.apply_with([entry])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(Path(entry['path']).exists())
        with self.subTest('receipts'):
            self.new_home('outside-receipts')
            entry = self.entry(self.build_output())
            folder = self.home / '.golems'
            folder.mkdir()
            (folder / '.git').write_text('gitdir: nowhere\n')
            result = self.run_tool([entry])
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn('git could not prove the receipt directory is outside every repo', result.stderr)
            self.assertFalse(self.receipts_path().exists())
            (folder / '.git').unlink()
            self.eligible(entry)

    def test_only_an_answer_about_every_folder_above_means_no_repository(self):
        nowhere, around = 'fatal: not a git repository', '(or any of the parent directories): .git\n'
        mount = ('(or any parent up to mount point /)\n'
                 'Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set).\n')
        for out, error, none in (('', f'{nowhere} {around}', True), ('', f'{nowhere} {mount}', True),
                                 ('', f'{nowhere}: (null)\n', False), ('', f'{nowhere}: /gone {around}', False),
                                 ('', f'{nowhere} {around}warning: more\n', False), ('', f'{nowhere}\n', False),
                                 ('true\n', f'{nowhere} {around}', False)):
            with self.subTest(out=out, error=error):
                answer = subprocess.CompletedProcess([], 128, out.encode(), error.encode())
                with mock.patch.object(self.module.subprocess, 'run', return_value=answer):
                    if none:
                        self.assertIsNone(self.module.ask_git(self.home, 'rev-parse', outside=True))
                    else:
                        with self.assertRaises(self.module.Refused):
                            self.module.ask_git(self.home, 'rev-parse', outside=True)

    def test_a_checkout_that_points_below_its_own_folder_refuses(self):
        for name, inner in (('one checkout', None), ('nested checkout', 'outer/sub')):
            with self.subTest(name=name):
                self.new_home(f'below-{bool(inner)}')
                target = self.build_output('outer/sub/deep/dist')
                self.fixture_git('init', '-q', self.home / 'outer')
                if inner:
                    self.fixture_git('init', '-q', self.home / inner)
                self.fixture_git('-C', self.home / 'outer', 'config', 'core.worktree', target.parent)
                real, asked = self.module.ask_git, []

                def ask(*args, **options):
                    asked.append(args)
                    self.assertLess(len(asked), 40, 'the walk up the folders does not end')
                    return real(*args, **options)
                with mock.patch.object(self.module, 'ask_git', ask):
                    with self.assertRaisesRegex(self.module.Refused, 'not inside the Git checkout'):
                        self.module.decide_build_output(target)

    def test_a_project_folder_named_like_a_pathspec(self):
        for index, name in enumerate((':xyz', ':!xyz', ':(glob)xyz', ':(icase)xyz')):
            for ignored in (True, False):
                with self.subTest(name=name, ignored=ignored):
                    self.new_home(f'pathspec{index}-{ignored}')
                    target = self.build_output(f'outer/{name}/node_modules')
                    self.fixture_git('init', '-q', self.home / 'outer')
                    (self.home / 'outer/.gitignore').write_text(f'/{name}/node_modules/\n' if ignored else '/xyz/\n')
                    (target.parent / 'package.json').write_text('{}')
                    if not ignored:
                        (target / 'pkg.js').unlink()  # an empty folder: no file in it for Git to list
                        self.assert_refused(self.entry(target), 'Git does not ignore this node_modules')
                        continue
                    result = self.apply_with([self.entry(target)])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(target.exists())

    def test_enclosing_checkouts_that_track_nothing_in_the_folder(self):
        def source(name):
            repo = self.home / name
            repo.mkdir()
            (repo / 'kept.txt').write_text('kept')
            self.fixture_git('init', '-q', repo)
            self.commit_all(repo)
            return repo

        def nested():
            target = self.build_output('outer/sub/dist')
            for folder in (target.parent.parent, target.parent):
                self.fixture_git('init', '-q', folder)
            return target

        def submodule():
            outer = source('outer')
            self.fixture_git('-C', outer, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', source('lib'), 'lib')
            return self.build_output('outer/lib/dist')

        def linked_worktree():
            main = source('main')
            self.fixture_git('-C', main, 'worktree', 'add', '-q', '--detach', main / '.worktrees/lane')
            return self.build_output('main/.worktrees/lane/dist')

        def worktree_in_a_bare_folder():
            folder = self.home / 'project'
            folder.mkdir()
            self.fixture_git('clone', '-q', '--bare', source('origin'), folder / '.bare')
            (folder / '.git').write_text('gitdir: ./.bare\n')
            self.fixture_git('-C', folder, 'worktree', 'add', '-q', '--detach', folder / 'lane')
            return self.build_output('project/lane/dist')

        def sparse_index():
            repo = source('sparse')
            self.put_tree(repo, {'keep/k': 'k', 'other/deep/o': 'o'})
            self.commit_all(repo)
            self.fixture_git('-C', repo, 'sparse-checkout', 'set', '--cone', '--sparse-index', 'keep')
            return self.build_output('sparse/other/dist')

        for make in (nested, submodule, linked_worktree, worktree_in_a_bare_folder, sparse_index):
            with self.subTest(make.__name__):
                self.new_home(f'honest-{make.__name__}')
                target = make()
                result = self.apply_with([self.entry(target)])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(target.exists())

    # app bundle + release fixture
    def app_bundle(self, name='Fixture-1.2.3-before.app', version='1.2.3', parent='rollback.noindex'):
        app = self.home / parent / name
        resources = app / 'Contents/Resources'
        (resources / 'models').mkdir(parents=True)
        (app / 'Contents/MacOS').mkdir()
        with open(app / 'Contents/Info.plist', 'wb') as handle:
            plistlib.dump({'CFBundleIdentifier': BUNDLE_ID, 'CFBundleShortVersionString': version}, handle)
        (resources / 'models/vad.onnx').write_bytes(b'model weights shipped in the public release')
        (resources / 'token.js').write_text('module.exports = 1')
        binary = app / 'Contents/MacOS/Fixture'
        binary.write_text('#!/bin/sh\n')
        binary.chmod(0o755)
        os.symlink('../token.js', resources / 'models/link')
        return app

    def publish(self, app, tag='v1.2.3', asset='Fixture.zip', digest=None, mutate=None):
        zip_path = self.release_dir / asset
        with zipfile.ZipFile(zip_path, 'w') as archive:
            for here, dirs, files in os.walk(app):
                for name in sorted(dirs + files):
                    path = Path(here) / name
                    rel = 'Fixture.app/' + path.relative_to(app).as_posix()
                    info = path.lstat()
                    member = zipfile.ZipInfo(rel + ('/' if stat.S_ISDIR(info.st_mode) else ''))
                    member.external_attr = info.st_mode << 16
                    if stat.S_ISLNK(info.st_mode):
                        archive.writestr(member, os.readlink(path))
                    elif stat.S_ISDIR(info.st_mode):
                        archive.writestr(member, b'')
                    else:
                        archive.writestr(member, path.read_bytes())
            # ditto packs extended attributes as AppleDouble partners; they are not files.
            double = zipfile.ZipInfo('Fixture.app/Contents/._Info.plist')
            double.external_attr = 0o100644 << 16
            archive.writestr(double, b'\x00\x05\x16\x07appledouble')
            if mutate:
                mutate(archive)
        self.release_view(zip_path, tag, asset, digest)
        return zip_path

    def release_view(self, zip_path, tag='v1.2.3', asset='Fixture.zip', digest=None):
        real = 'sha256:' + hashlib.sha256(zip_path.read_bytes()).hexdigest()
        view = {'tagName': tag, 'isDraft': False,
                'assets': [{'name': asset, 'digest': digest or real}]}
        (self.release_dir / f'{tag}.json').write_text(json.dumps(view))

    def app_entry(self, app, version='1.2.3', **overrides):
        row = self.entry(app, 'app-bundle-with-release', bundle_id=BUNDLE_ID, version=version,
                         release={'repo': 'owner/app', 'tag': 'v' + version, 'asset': 'Fixture.zip'})
        row.update(overrides)
        return row

    # ------------------------------------------------------------ linked worktree scratch
    def scratch_worktree(self, branch='main', parent='checkouts', home=None):
        if home is None:
            local = SCRIPT.parents[1] / 'docs.local'
            local.mkdir(exist_ok=True)
            temp = tempfile.TemporaryDirectory(prefix='guarded-scratch-', dir=local)
            self.addCleanup(temp.cleanup)
            home = Path(temp.name).resolve()
        self.scratch_home = home
        self.repo = self.scratch_home / 'main'
        self.repo.mkdir()
        self.repo_git('init', '--template=', '-b', branch)
        self.repo_git('config', 'user.name', 'Fixture')
        self.repo_git('config', 'user.email', 'fixture@example.org')
        (self.repo / '.gitignore').write_text('*.ignored\n__pycache__/\n.env\n')
        (self.repo / 'tracked').write_text('tracked')
        (self.repo / 'mixed').mkdir()
        (self.repo / 'mixed/clean').write_text('tracked child')
        self.repo_git('add', '.')
        self.repo_git('commit', '-m', 'published fixture')
        self.repo_git('remote', 'add', 'origin', str(self.scratch_home / 'unused-remote'))
        self.repo_git('update-ref', f'refs/remotes/origin/{branch}', 'HEAD')
        self.repo_git('symbolic-ref', 'refs/remotes/origin/HEAD', f'refs/remotes/origin/{branch}')
        linked = self.scratch_home / parent / 'linked'
        self.repo_git('worktree', 'add', '--detach', str(linked), 'HEAD')
        self.repo, self.main_checkout = linked, self.repo
        self.scratch = linked / 'scratch'
        self.scratch.mkdir()
        (self.scratch / 'note').write_text('synthetic scratch')

    def store_copy(self, name='brainlayer-mask3'):
        self.copy = self.home / 'Library/Caches' / name
        self.copy.mkdir(mode=0o700, parents=True)
        self.live, self.saved = self.home / 'live.db', self.home / 'saved.db'
        self.db = self.copy / 'nested/copy.db'
        self.db.parent.mkdir()
        for path in (self.live, self.saved, self.db):
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE IF NOT EXISTS fixture (name TEXT)')
        self.ruling = self.home / 'ruling.txt'
        self.ruling.write_text(f'{self.copy}\n')
        os.utime(self.db, (100, 100))
        os.utime(self.saved, (200, 200))
        return self.entry(self.copy, 'store-work-copy', ruling_file=str(self.ruling),
                          live_store=str(self.live), backup=str(self.saved))

    def checkout_store_copy(self):
        self.repo = self.noindex_repo('brainlayer')
        return self.store_copy(self.repo / '.build.noindex/scrub-copy')

    def assert_store_copy_removed(self, entry):
        neighbour = self.copy.with_name('keep')
        neighbour.mkdir()
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.copy.exists())
        self.assertTrue(neighbour.is_dir())
        self.assertTrue((self.repo / '.git').exists())

    def test_store_copy_checkout(self):
        self.assert_store_copy_removed(self.checkout_store_copy())

    def test_store_copy_checkout_locked_t3(self):
        self.nested_t3_worktree(home=self.home)
        self.repo_git('-C', str(self.main_checkout), 'worktree', 'lock', str(self.repo))
        (self.repo / '.gitignore').write_text('.build.noindex/\n')
        entry = self.store_copy(self.repo / '.build.noindex/copy')
        with mock.patch.object(self.module, 'listed_lines', return_value=[str(self.copy.relative_to(self.home))]):
            self.assert_store_copy_removed(entry)
        self.assertIn(b'locked', self.repo_git('worktree', 'list', '--porcelain'))

    def test_store_copy_checkout_shapes(self):
        repo = self.noindex_repo('sample')
        elsewhere = self.home / 'elsewhere'
        self.fixture_git('init', elsewhere)
        (elsewhere / '.gitignore').write_text('.build.noindex/\n')
        for path, reason in ((repo / '.build.noindex', 'expected'), (repo / 'copy', 'expected'),
                             (repo / '.build.noindex/deeper/copy', 'expected'),
                             (elsewhere / '.build.noindex/copy', 'expected'),
                             (repo / 'sub/.build.noindex/copy', 'top of its Git checkout'),
                             (self.home / '.t3/worktrees/project/fake/.build.noindex/copy', 'linked worktree')):
            with self.subTest(path=path), mock.patch.object(
                    self.module, 'listed_lines', return_value=[str(path.relative_to(self.home))]):
                entry = self.store_copy(path)
                self.assert_refused(entry, reason)

    def test_store_copy_checkout_unlisted(self):
        self.assert_refused(self.store_copy(self.noindex_repo() / '.build.noindex/copy'), 'not on scripts/lib')

    def test_store_copy_checkout_tracked(self):
        entry = self.checkout_store_copy()
        self.repo_git('add', '-f', str(self.db))
        self.assert_refused(entry, 'Git tracks content')

    def test_store_copy_checkout_ignore_rechecked(self):
        entry = self.checkout_store_copy()
        ignore = self.repo / '.gitignore'
        result = self.apply_with([entry], [self.unused_hook(3, lambda: ignore.write_text(''))])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('does not ignore', result.stderr)
        self.assertTrue(self.db.exists())
        self.assert_refused(entry, 'does not ignore')

    def test_store_copy_checkout_retry(self):
        entry = self.checkout_store_copy()
        self.interrupt_store_copy(entry)
        self.assert_store_copy_removed(entry)
        self.assertEqual(self.receipts()[-1]['verdict'], 'REMOVED')

    def test_store_copy_preview_and_remove_without_reading_members(self):
        entry = self.store_copy('brainlayer-mask6')
        marker = self.copy / 'fixture.key'
        marker.write_bytes(b'fixture only')
        (self.copy / 'link').symlink_to('nested/copy.db')
        os.utime(self.saved, (time.time() + 60,) * 2)
        sibling = self.copy.with_name('brainlayer-mask3')
        sibling.mkdir()
        paths = [self.copy, self.db.parent, self.db, marker, self.copy / 'link']
        blocks = sum(p.lstat().st_blocks * 512 for p in paths)
        size = self.db.stat().st_size + marker.stat().st_size
        opened, reads = [], []
        real_open, real_read = os.open, os.read
        live, members = self.live.stat(), [p.stat() for p in (self.db, marker, self.saved)]

        def observe_open(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            if any(os.path.samestat(os.fstat(fd), member) for member in members):
                opened.append(args[0])
            return fd

        def observe_read(fd, amount):
            if os.path.samestat(os.fstat(fd), live):
                reads.append(amount)
            return real_read(fd, amount)

        self.processes = [(7, str(self.live))]
        with mock.patch.object(os, 'open', observe_open), mock.patch.object(os, 'read', observe_read):
            preview = self.run_tool([entry])
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            self.assertIn(f'2 files, {size} bytes by name, {blocks} bytes allocated', preview.stdout)
            result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(opened, [])
        self.assertEqual(reads, [16, 16, 16])
        self.assertFalse(self.copy.exists())
        self.assertTrue(all(p.exists() for p in (self.live, self.saved, self.ruling, sibling)))
        self.assertEqual([r['verdict'] for r in self.receipts()], ['ELIGIBLE', 'STARTED', 'REMOVED'])

    def test_receipt_cut_tail(self):
        log = self.receipts_path()
        log.parent.mkdir(parents=True)
        tail = b'{"why":"cut \xe2'
        log.write_bytes(tail)
        entry = self.entry(self.build_output())
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = log.read_bytes().splitlines()
        self.assertEqual(len(lines), 2)
        before, after = lines
        self.assertEqual(before, tail)
        self.assertEqual(json.loads(after)['preview'], self.preview_id(result))
        self.assertEqual(self.run_tool([entry]).returncode, 0)
        self.assertEqual(len(log.read_bytes().splitlines()), 3)

    def test_store_copy_closed_list(self):
        self.assert_refused(self.store_copy('brainlayer-mask5'), 'not on scripts/lib/store-work-copies.txt')

    def test_store_copy_direct_child_only(self):
        self.assert_refused(self.store_copy('sub/brainlayer-mask4'), 'directly under Library/Caches')

    def test_store_copy_requires_proof_paths(self):
        entry = self.store_copy()
        for field in ('ruling_file', 'live_store', 'backup'):
            with self.subTest(field=field):
                self.assert_refused({k: v for k, v in entry.items() if k != field}, field)
                self.assert_refused(dict(entry, **{field: 'relative'}), f'{field} must be an absolute')

    def test_store_copy_exact_ruling(self):
        entry = self.store_copy()
        self.ruling.write_text(f'approved {self.copy}\n')
        self.assert_refused(entry, 'exact target on its own line')

    def test_store_copy_proofs_outside_before_read(self):
        entry = self.store_copy()
        with mock.patch.object(self.module, 'read_bound_file', side_effect=AssertionError), \
                mock.patch.object(self.module, 'check_live_header', side_effect=AssertionError, create=True):
            for field in ('ruling_file', 'live_store', 'backup'):
                with self.subTest(field=field):
                    self.assert_refused(dict(entry, **{field: str(self.db)}), f'{field} is inside')

    def test_store_copy_requires_directory(self):
        entry = self.store_copy()
        self.copy.rename(self.home / 'original')
        self.copy.touch()
        self.assert_refused(entry, 'not a directory')

    def test_store_copy_linked_root(self):
        entry = self.store_copy()
        self.copy.symlink_to(self.copy.rename(self.home / 'original'))
        self.assert_refused(entry, 'symlink')

    def test_store_copy_linked_ancestor(self):
        entry = self.store_copy()
        parent = self.copy.parent
        parent.symlink_to(parent.rename(self.home / 'original'))
        self.assert_refused(entry, 'symlink')

    def test_store_copy_owner(self):
        entry = self.store_copy()
        with mock.patch.object(os, 'getuid', return_value=self.copy.stat().st_uid + 1), \
                mock.patch.object(self.module, 'caller', return_value='fixture'):
            self.assert_refused(entry, 'other owner')

    def test_store_copy_private_mode(self):
        entry = self.store_copy()
        self.copy.chmod(0o750)
        self.assert_refused(entry, 'mode 0700')

    def test_store_copy_home_volume(self):
        entry = self.store_copy()
        home, real = self.home.stat(), os.fstat

        def different_volume(fd):
            info = real(fd)
            if os.path.samestat(info, home):
                return types.SimpleNamespace(st_dev=info.st_dev + 1, st_ino=info.st_ino)
            return info

        with mock.patch.object(os, 'fstat', different_volume):
            self.assert_refused(entry, 'crosses a mount point')

    def test_store_copy_nested_mount(self):
        entry = self.store_copy()
        other = types.SimpleNamespace(st_dev=self.copy.stat().st_dev + 1, st_mode=stat.S_IFDIR)
        with mock.patch.object(self.module, 'walk_fd', return_value=[('nested', other, None, 'nested')]):
            self.assert_refused(entry, 'mount point: nested')

    def test_store_copy_git(self):
        entry = self.store_copy()
        (self.db.parent / '.git').touch()
        self.assert_refused(entry, 'Git metadata: nested/.git')

    def test_store_copy_bare_git(self):
        entry = self.store_copy()
        self.fixture_git('init', '-q', '--bare', self.db.parent / 'repo')
        self.assert_refused(entry, 'bare Git repository: nested/repo')

    def test_store_copy_special_files(self):
        entry = self.store_copy()
        for mode in (stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO):
            special = types.SimpleNamespace(st_dev=self.copy.stat().st_dev, st_mode=mode)
            with self.subTest(mode=mode), mock.patch.object(
                    self.module, 'walk_fd', return_value=[('device', special, None, 'device')]):
                self.assert_refused(entry, 'special file: device')

    def test_store_copy_hard_link(self):
        entry = self.store_copy()
        os.link(self.db, self.home / 'other')
        self.assert_refused(entry, 'hard link: nested/copy.db')

    def test_store_copy_live_hard_link(self):
        entry = self.store_copy()
        os.link(self.live, self.copy / 'alias')
        self.assert_refused(entry, 'hard link with live_store: alias')

    def test_store_copy_external_symlink(self):
        entry = self.store_copy()
        (self.copy / 'alias').symlink_to(self.live)
        self.assert_refused(entry, 'symlink leaves the work copy (alias)')

    def test_store_copy_python_backup_name(self):
        entry = self.store_copy('brainlayer-replay1')
        source = self.copy / 'src/backup_daily.py'
        source.parent.mkdir()
        source.touch()
        os.utime(source, (100, 100))
        self.assertEqual(self.apply_with([entry]).returncode, 0)
        self.assertFalse(self.copy.exists())

    def test_store_copy_python_backup_limits(self):
        entry = self.store_copy()
        for name in ('backup.db.zst', 'store-backup.db', 'backup.sqlite', 'backup.dump', 'backup.gz',
                     'backup.tar', 'backup.zip', 'backup.bak', 'backup', 'backup.py.gz', 'backup.js'):
            with self.subTest(name=name):
                path = self.copy / name
                path.touch()
                self.assert_refused(entry, f'contains backup: {name}')
                path.unlink()
        link = self.copy / 'backup.py'
        link.symlink_to('nested/copy.db')
        self.assert_refused(entry, 'contains backup: backup.py')
        link.unlink()
        link.mkdir()
        self.assert_refused(entry, 'contains backup: backup.py')

    def test_store_copy_preserves_other_name_denials(self):
        entry = self.store_copy()
        for name, reason in (('first.bak', 'backup'), ('weights.gguf', 'model'), ('sessions/x.jsonl', 'session history')):
            with self.subTest(name=name):
                path = self.copy / name
                path.parent.mkdir(exist_ok=True)
                path.touch()
                self.assert_refused(entry, f'contains {reason}: {name}')
                path.unlink()

    def rehearsal_lock(self):
        entry = self.store_copy()
        lock = self.copy / 'mini/standin/.backup.lock'
        lock.parent.mkdir(parents=True)
        lock.touch()
        os.utime(lock, (100, 100))
        return entry, lock

    def test_store_copy_empty_rehearsal_lock(self):
        entry, lock = self.rehearsal_lock()
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('2 files', result.stdout)
        self.assertTrue(lock.is_file())
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(self.copy.exists())
        self.assertTrue(self.live.is_file() and self.saved.is_file())

    def test_store_copy_rehearsal_lock_limits(self):
        entry, lock = self.rehearsal_lock()
        lock.write_bytes(b'x')
        os.utime(lock, (100, 100))
        self.assert_refused(entry, 'contains backup: mini/standin/.backup.lock')
        lock.write_bytes(b'')
        for name in ('x.backup', '.Backup.lock', '.backup.lock.bak'):
            with self.subTest(name=name):
                lock = lock.rename(lock.with_name(name))
                os.utime(lock, (100, 100))
                self.assert_refused(entry, f'contains backup: mini/standin/{name}')
        lock.unlink()
        lock = lock.with_name('.backup.lock')
        lock.symlink_to('../../nested/copy.db')
        self.assert_refused(entry, 'contains backup: mini/standin/.backup.lock')
        lock.unlink()
        lock.mkdir()
        self.assert_refused(entry, 'contains backup: mini/standin/.backup.lock')

    def test_store_copy_rehearsal_lock_changed(self):
        entry, lock = self.rehearsal_lock()
        os.utime(lock, (201, 201))
        self.assert_refused(entry, 'backup must be newer than mini/standin/.backup.lock')
        os.utime(lock, (100, 100))
        preview = self.run_tool([entry])
        self.assertEqual(preview.returncode, 0, preview.stdout)
        lock.write_bytes(b'x')
        os.utime(lock, (100, 100))
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('contains backup: mini/standin/.backup.lock', result.stderr)
        self.assertTrue(self.db.is_file())

    def test_store_copy_rehearsal_lock_other_kinds(self):
        _, lock = self.rehearsal_lock()
        for kind in self.module.KINDS:
            if kind != 'store-work-copy':
                with self.subTest(kind=kind):
                    result = self.run_tool([self.entry(self.copy, kind, checkout=False)])
                    self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
        # Exercise the shared name check in otherwise eligible trees as well.
        for kind, root in (('build-output', self.home / 'project/dist'), ('cache', self.home / '.cache/pip')):
            path = root / lock.relative_to(self.copy)
            path.parent.mkdir(parents=True)
            path.touch()
            self.assert_refused(self.entry(root, kind), 'contains backup (mini/standin/.backup.lock)')

    def test_store_copy_requires_regular_files(self):
        entry = self.store_copy()
        alias = self.home / 'alias'
        alias.symlink_to(self.live)
        for field in ('live_store', 'backup'):
            for path in (self.home, alias, self.home / 'missing'):
                with self.subTest(field=field, path=path):
                    self.assert_refused(dict(entry, **{field: str(path)}), f'{field} must be a regular file')

    def test_store_copy_nonempty_files(self):
        entry = self.store_copy()
        empty = self.home / 'empty'
        empty.touch()
        for field in ('live_store', 'backup'):
            with self.subTest(field=field):
                self.assert_refused(dict(entry, **{field: str(empty)}), f'{field} is empty')

    def test_store_copy_separate_backup(self):
        entry = self.store_copy()
        self.assert_refused(dict(entry, backup=str(self.live)), 'backup is the same file as live_store')

    def test_store_copy_manifest_proofs(self):
        entry = self.store_copy()
        other = self.home / '.cache/pip'
        other.mkdir(parents=True)
        proof = other / 'proof'
        proof.touch()
        for field in ('live_store', 'backup', 'ruling_file'):
            with self.subTest(field=field):
                result = self.run_tool([dict(entry, **{field: str(proof)}), self.entry(other, 'cache')])
                self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
                self.assertIn('manifest conflict', result.stdout)
                self.assertIn(str(proof), result.stdout)

    def test_store_copy_live_outside_even_invalid_row(self):
        entry = self.store_copy()
        other = self.home / 'other'
        other.mkdir()
        self.live.rename(other / 'live.db')
        result = self.run_tool([dict(entry, live_store=str(other / 'live.db')), self.entry(other, 'cache')])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('live_store overlaps another manifest target', result.stdout)

    def test_store_copy_live_header(self):
        entry = self.store_copy()
        self.live.write_bytes(b'x' * self.live.stat().st_size)
        self.assert_refused(entry, 'live_store has no SQLite header')

    def test_store_copy_size_boundary(self):
        entry = self.store_copy()
        (self.copy / 'small.db').touch()
        os.utime(self.copy / 'small.db', (100, 100))
        with self.db.open('ab') as handle:
            handle.truncate(10000)
        os.utime(self.db, (100, 100))
        with self.live.open('ab') as handle:
            handle.truncate(8999)
            self.assert_refused(entry, 'smaller than 90% of nested/copy.db')
            handle.truncate(9000)
            result = self.run_tool([entry])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_store_copy_requires_database(self):
        entry = self.store_copy()
        self.db.rename(self.copy / 'other')
        self.assert_refused(entry, 'no regular *.db')

    def test_store_copy_newest_file(self):
        entry = self.store_copy()
        sidecar = self.db.parent / 'copy.db-wal'
        sidecar.touch()
        for stamp in (200, 201):
            with self.subTest(stamp=stamp):
                os.utime(sidecar, (stamp, stamp))
                self.assert_refused(entry, 'backup must be newer than nested/copy.db-wal')

    def test_store_copy_unfinished_backup(self):
        entry = self.store_copy()
        self.stub('lsof', 'if [ "$2" = "--" ]; then exit 0; fi; exit 1')
        self.assert_refused(entry, 'cannot prove backup finished')

    def test_store_copy_open_member(self):
        entry = self.store_copy()
        self.stub('lsof', 'if [ "$2" = "+D" ]; then exit 0; fi; exit 1')
        self.assert_refused(entry, 'a process has a file open')

    def test_store_copy_lsof_failure(self):
        entry = self.store_copy()
        self.stub('lsof', 'if [ "$2" = "+D" ]; then echo unreadable >&2; fi; exit 1')
        self.assert_refused(entry, 'lsof error')

    def check_program(self, entry, checks):
        target = Path(entry['path'])
        self.processes.append((81, '/bin/python'))
        clean = self.command_row(81, 1, f'python {target}-2/task marker-text')
        busy = self.command_row(81, 1, f'python {str(target).upper()}/task marker-text')
        self.ps.communicate.return_value = (clean, None)
        preview = self.run_tool([entry])
        self.assertEqual(preview.returncode, 0, preview.stdout)
        for mode in ('preview', 'apply'):
            with self.subTest(mode=mode):
                options = () if mode == 'preview' else ('--apply', '--preview', self.preview_id(preview))
                earlier = 0 if mode == 'preview' else checks - 1
                self.ps.communicate.side_effect = [(clean, None)] * earlier + [(busy, None)]
                result = self.run_tool([entry], *options)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('process 81 names the target', result.stdout + result.stderr)
                self.assertTrue(target.exists())
                self.assertNotIn('marker-text', result.stdout + result.stderr + preview.stdout + preview.stderr)
                state = self.receipts_path().parent
                self.assertNotIn('marker-text', self.receipts_path().read_text())
                plans = list((state / 'previews').glob('*.json'))
                self.assertTrue(plans)
                for plan in plans:
                    self.assertNotIn('marker-text', plan.read_text())
        self.assertEqual(self.module.Popen.call_count, checks + 2)
        self.assertEqual(self.ps.communicate.call_args.kwargs['timeout'], 15)

    def test_program_store_copy(self):
        self.check_program(self.store_copy(), 3)

    def test_program_clone(self):
        self.check_program(self.released_clone(), 2)

    def test_program_bundle(self):
        self.check_program(self.candidate_entry(self.candidate()), 2)

    def test_program_bundle_apply_diagnostics(self):
        app = self.candidate()
        entry = self.candidate_entry(app)
        preview = self.preview_id(self.run_tool([entry]))
        clean = self.ps.communicate.return_value
        busy = (self.command_row(81, 1, f'python {app}/script private-marker'), None)
        for stage, answers, code, verdict in (('first', [busy], 2, 'REFUSED'), ('final', [clean, busy], 1, 'FAILED')):
            with self.subTest(stage=stage):
                self.ps.communicate.side_effect = answers
                result = self.run_tool([entry], '--apply', '--preview', preview)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertTrue(app.exists())
                self.assertNotIn('private-marker', result.stdout + result.stderr + self.receipts_path().read_text())
                self.assertIn('process 81 names the target', result.stderr)
                row = [r for r in self.receipts() if r.get('path') == str(app)][-1]
                self.assertEqual(row['verdict'], verdict)
                self.assertIn('process 81 names the target', row['why'])
                self.assertEqual(row['checks']['no_process'], 'fail: bundle: process 81 names the target')

    def test_program_real_child(self):
        target = self.home / 'sample'
        target.mkdir()
        program = target / 'task.py'
        program.write_text('import time\nprint("up", flush=True)\ntime.sleep(60)\n')
        child = subprocess.Popen([sys.executable, str(program)], env=self.child_env(stubs=False), stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        child.stdout.readline()  # on a busy Mac ps shows no arguments until the program runs
        self.processes.append((child.pid, sys.executable))

        def only_child(argv, **options):
            return subprocess.Popen(['/bin/ps', '-ww', *argv[-2:], '-p', str(child.pid)], **options)

        self.module.Popen = only_child
        with self.assertRaisesRegex(self.module.Refused, f'process {child.pid} names the target'):
            self.module.check_no_process(target)

    def check_child_args(self, target, *args, refusal='process {pid} names the target'):
        with subprocess.Popen([sys.executable, '-c', 'import time; print("up", flush=True); time.sleep(60)', *args],
                              env=self.child_env(stubs=False), stdout=subprocess.PIPE) as child:
            try:
                child.stdout.readline()
                self.module.Popen = subprocess.Popen
                with self.assertRaisesRegex(self.module.Refused, refusal.format(pid=child.pid)):
                    self.module.check_no_process(target)
            finally:
                child.kill()

    def test_program_accents(self):
        target = self.home / 'café dir'
        target.mkdir()
        for spelling in ('NFC', 'NFD'):
            with self.subTest(spelling=spelling):
                self.check_child_args(target, unicodedata.normalize(spelling, str(target / 'task')))
        self.module.Popen = mock.Mock(wraps=subprocess.Popen)
        self.assert_program_clear(target)
        self.assertEqual(self.module.Popen.call_args.args[0][0], self.ps_name(target))

    @staticmethod
    def ps_name(target):
        return f"{target} {unicodedata.normalize('NFD', str(target))}"

    def test_program_unprintable(self):
        # Some systems print these names unchanged. A program that names one is never missed.
        refusal = 'process {pid} names the target|cannot read process list'
        for name in ('👨\u200d👩\u200d👧', 'zero\u200bwidth', 'a\tb'):
            with self.subTest(name=name):
                target = self.home / name
                target.mkdir()
                self.check_child_args(target, str(target / 'task'), refusal=refusal)

    def test_program_missing_ps_row(self):
        with self.assertRaisesRegex(self.module.Refused, 'cannot read process list'):
            self.module.check_no_process(self.home / 'café')

    def test_program_invalid_byte(self):
        target = self.home / 'café'
        self.check_child_args(target, b'bad\xff', str(target / 'task'))
        self.module.Popen = mock.Mock(return_value=self.ps)
        other = self.command_row(81, 1, 'other').replace(b'other', b'bad\xff')
        other += self.command_row(self.ps.pid, 1, self.ps_name(target) + ' -axww -o fields')
        self.ps.communicate.return_value = (other, None)
        self.assert_program_clear(target)
        self.ps.communicate.return_value = (other + self.command_row(82, 1, f'tool {target}'), None)
        with self.assertRaisesRegex(self.module.Refused, 'process 82 names'):
            self.module.check_no_process(target)

    def test_program_missing_locale(self):
        def missing(argv, **options):
            options['env']['LC_CTYPE'] = 'xx_XX.UTF-8'
            return subprocess.Popen(argv, **options)

        self.module.Popen = missing
        self.assert_program_clear(self.home / 'plain')
        with self.assertRaisesRegex(self.module.Refused, 'cannot read process list'):
            self.module.check_no_process(self.home / 'café')

    def test_program_ambiguous(self):
        target = self.home / 'café'
        other = self.command_row(81, 1, 'other').replace(b'other', b'bad\xff cafe\xccM^A')
        self.ps.communicate.return_value = (other, None)
        self.assert_program_clear(self.home / 'plain')
        own = self.command_row(self.ps.pid, 1, self.ps_name(target) + ' -axww -o fields')
        self.ps.communicate.return_value = (other + own, None)
        with self.assertRaisesRegex(self.module.Refused, 'cannot read process list'):
            self.module.check_no_process(target)

    def test_program_ambiguous_reports_only_pid_and_reason(self):
        target = self.home / 'résumé'
        own = self.command_row(self.ps.pid, 1, self.ps_name(target) + ' -axww -o fields')
        other = self.command_row(81, 1, 'private-marker').replace(b'marker', b'marker\xff')
        self.ps.communicate.return_value = (other + own, None)
        self.assert_program_clear(target)
        self.ps.communicate.return_value = (other.rstrip() + b' cafe\xccM^A\n' + own, None)
        with self.assertRaises(self.module.Refused) as caught:
            self.module.check_no_process(target)
        self.assertEqual(str(caught.exception),
                         'bundle: cannot read process list: process 81 has ambiguous character rendering')

    def assert_program_clear(self, target):
        try:
            self.module.check_no_process(target)
        except self.module.Refused as error:
            self.fail(str(error))

    def test_program_boundaries(self):
        target = self.home / 'Clone.1'
        for tail in ('', '/file', ' arg', "'", '"'):
            with self.subTest(tail=tail), self.assertRaisesRegex(self.module.Refused, 'process 81 names'):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'python {target}{tail}'), None)
                self.module.check_no_process(target)
        for other in (f'{target}-2', f'{target}.old', self.home / 'CloneX1'):
            self.ps.communicate.return_value = (self.command_row(81, 1, f'python {other}'), None)
            self.assert_program_clear(target)

    def test_program_independent_archived_path(self):
        target = self.home / 'Old.app'
        copy = self.base / 'Volumes/Archive' / target.relative_to('/')
        for folder in (target, copy):
            folder.mkdir(parents=True)
            (folder / 'task.py').write_text('fixture')
        self.ps.communicate.return_value = (self.command_row(81, 1, f'python {copy}/task.py'), None)
        self.assert_program_clear(target)
        (copy / 'task.py 2').symlink_to(target / 'task.py')
        with self.assertRaisesRegex(self.module.Refused, 'process 81 names'):
            self.module.check_no_process(target)

    def test_program_both_spellings(self):
        for target, other in process_path_pairs(self.base.name):
            with self.subTest(target=target):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'python {other}-2/task'), None)
                self.assert_program_clear(target)
                self.ps.communicate.return_value = (self.command_row(81, 1, f'python {other}/task'), None)
                with self.assertRaisesRegex(self.module.Refused, 'process 81 names the target'):
                    self.module.check_no_process(target)
        self.ps.communicate.return_value = (self.command_row(81, 1, 'python /variant/example/task'), None)
        self.assert_program_clear(Path('/private/variant/example'))

    def test_executable_both_spellings(self):
        with mock.patch.object(os.path, 'realpath', side_effect=os.fspath):
            for target, other in process_path_pairs(self.base.name):
                with self.subTest(target=target):
                    self.processes = [(81, f'{other}-2/tool')]
                    self.assert_program_clear(target)
                    self.processes = [(81, f'{other}/tool')]
                    with self.assertRaisesRegex(self.module.Refused, 'process 81 runs from inside'):
                        self.module.check_no_process(target)

    def test_program_ambiguous_prefix_still_refuses(self):
        target = self.home / 'Old.app'
        target.mkdir()
        script = target / 'task.py'
        script.write_text('fixture')
        copy = self.base / 'Volumes/Archive' / target.relative_to('/')
        copy.mkdir(parents=True)
        (copy / 'task.py').write_text('fixture')
        (copy / 'alias').symlink_to(script)
        os.link(script, copy / 'shared')
        link = self.base / 'Volumes/Link' / target.relative_to('/')
        link.parent.mkdir(parents=True)
        link.symlink_to(target)
        (target / 'lib').mkdir()  # not the script: its second hard link alone would refuse
        volume = f'/System/Volumes/Data{os.path.realpath(target)}/lib'  # the same folder, a spelling realpath keeps
        for arg in ((volume,) if os.path.exists(volume) else ()) + (
                    f'{copy}/task.py {script}', f'{copy}/missing', f'{link}/task.py',
                    f'{copy}/alias', f'{copy}/shared', f'-I{target}', f'--root={target}',
                    f'{copy}/task.py:{script}', f'relative{target}', f'/{script}'):
            with self.subTest(arg=arg), self.assertRaisesRegex(self.module.Refused, 'process 81 names'):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'python {arg}'), None)
                self.module.check_no_process(target)

    def test_program_separators(self):
        target = self.home / 'clone'
        for end in ':,;)=':
            with self.subTest(end=end), self.assertRaisesRegex(self.module.Refused, 'process 81 names'):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'tool --paths={target}{end}other'), None)
                self.module.check_no_process(target)

    def test_program_script_parent(self):
        target = self.home / 'clone'
        self.processes = [(81, '/bin/zsh')]
        with mock.patch.object(os, 'getppid', return_value=81):
            for options in ('-c', '-lc', '-l -c'):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'zsh {options} echo {target}'), None)
                self.assert_program_clear(target)
            self.processes = [(81, '/bin/bash')]
            for options in ('', '-l ', '-- ', '--norc '):
                self.ps.communicate.return_value = (self.command_row(81, 1, f'bash {options}{target}/script -c'), None)
                with self.assertRaisesRegex(self.module.Refused, 'process 81 names'):
                    self.module.check_no_process(target)

    def test_program_ancestors(self):
        target = self.home / 'clone'
        self.processes = [(81, '/bin/sh'), (82, '/bin/zsh'), (83, '/bin/bash'), (84, '/bin/sh'),
                          (90, str(target / 'remover'))]
        rows = b''.join(self.command_row(pid, parent, f'sh -c echo {target}')
                        for pid, parent in ((83, 1), (81, 82), (82, 83), (90, 81)))
        with mock.patch.object(os, 'getpid', return_value=90), mock.patch.object(os, 'getppid', return_value=81):
            self.ps.communicate.return_value = (rows, None)
            with self.assertRaisesRegex(self.module.Refused, 'process 90 runs'):
                self.module.check_no_process(target)
            self.processes.pop()
            self.assert_program_clear(target)
            self.ps.communicate.return_value = (rows + self.command_row(84, 1, f'sh {target}'), None)
            with self.assertRaisesRegex(self.module.Refused, 'process 84 names'):
                self.module.check_no_process(target)
            self.processes[1] = (82, '/other/zsh')
            with self.assertRaisesRegex(self.module.Refused, 'process 82 names'):
                self.module.check_no_process(target)

    def test_program_unreadable(self):
        for data in (b'', b'81 marker-text', self.command_row(81, 'bad', 'marker-text')):
            self.ps.communicate.return_value = (data, None)
            with self.assertRaisesRegex(self.module.Refused, '^clone: cannot read process list$'):
                self.module.check_no_process(self.home / 'clone', 'clone')

    def test_store_copy_running_process(self):
        entry = self.store_copy()
        self.processes = [(81, str(self.copy / 'program'))]
        self.assert_refused(entry, 'process 81 runs')

    def test_store_copy_unreadable_process(self):
        entry = self.store_copy()
        with mock.patch.object(self.module, 'process_executables',
                               side_effect=self.module.Refused('cannot read the executable of process 82')):
            self.assert_refused(entry, 'cannot read the executable of process 82')

    def test_store_copy_listing_drift(self):
        entry = self.store_copy()
        for change in ('size', 'time', 'rename'):
            with self.subTest(change=change):
                preview = self.preview_id(self.run_tool([entry]))
                if change == 'size':
                    with self.db.open('ab') as handle:
                        handle.write(b'x')
                    os.utime(self.db, (100, 100))
                elif change == 'time':
                    os.utime(self.db, (101, 101))
                else:
                    self.db.rename(self.db.parent / 'different.db')
                result = self.run_tool([entry], '--apply', '--preview', preview)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('tree changed since the preview', result.stderr)
                self.assertTrue(self.copy.exists())

    def test_store_copy_restored_mtime(self):
        entry = self.store_copy()
        preview = self.preview_id(self.run_tool([entry]))
        before = self.db.stat()
        with self.db.open('r+b') as handle:
            handle.write(b'x')
        os.utime(self.db, ns=(before.st_atime_ns, before.st_mtime_ns))
        result = self.run_tool([entry], '--apply', '--preview', preview)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('tree changed since the preview', result.stderr)
        self.assertTrue(self.db.exists())

    def test_store_copy_unlink_rechecks_member(self):
        entry = self.store_copy()
        remove = self.module.remove_bound

        def change(*args):
            os.link(self.db, self.home / 'another')
            return remove(*args)

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'remove_bound', change)])
        self.assertIn('tree changed during removal: nested/copy.db', result.stderr)
        self.assertTrue(self.db.exists())
        self.assertEqual([r['verdict'] for r in self.receipts()[-2:]], ['STARTED', 'FAILED'])

    def test_receipt_store_refusal_before_unlink(self):
        entry = self.store_copy()
        for step in ('confirm_root', 'require_checked', 'unlink'):
            with self.subTest(step=step):
                real = self.module.remove_bound

                def refuse(*args):
                    owner = os if step == 'unlink' else self.module
                    error = PermissionError if step == 'unlink' else self.module.Refused
                    with mock.patch.object(owner, step, side_effect=error('fixture refusal')):
                        return real(*args)

                result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'remove_bound', refuse)])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(self.db.exists())
                end = self.receipts()[-1]
                self.assertEqual(end['verdict'], 'FAILED')
                self.assertFalse(end['during_removal'])
                self.assertIn('nothing removed', end['why'])
                self.assertNotIn('unfinished removal', self.run_tool([entry]).stdout)

    def test_store_copy_final_checks(self):
        entry = self.store_copy()
        for action, why in (
                (lambda: self.ruling.write_text(f'{self.copy}\nchanged\n'), 'ruling_file changed'),
                (lambda: os.utime(self.db, (102, 102)), 'listing changed since preview'),
                (lambda: self.saved.touch(), 'backup changed during the busy check'),
                (lambda: self.live.write_bytes(b'x' * self.live.stat().st_size), 'SQLite header')):
            with self.subTest(why=why):
                result = self.apply_with([entry], patches=[self.unused_hook(2, action)])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(why, result.stderr)
                self.assertEqual([r['verdict'] for r in self.receipts()[-2:]], ['STARTED', 'FAILED'])
                self.assertTrue(self.db.exists())

    def test_store_copy_busy_check_change(self):
        entry = self.store_copy()
        result = self.apply_with([entry], patches=[self.unused_hook(2, lambda: (self.copy / 'new').touch())])
        self.assertIn('target changed during the busy check', result.stderr)
        self.assertTrue(self.db.exists())

    def test_store_copy_external_file_change(self):
        entry = self.store_copy()
        real = getattr(self.module, 'check_live_header', None)

        def change(*args):
            real(*args)
            self.saved.touch()

        with mock.patch.object(self.module, 'check_live_header', change, create=True):
            self.assert_refused(entry, 'backup changed during verification')

    def test_store_copy_last_listing(self):
        entry = self.store_copy()
        real = getattr(self.module, 'check_live_header', None)
        calls = []

        def change(*args):
            real(*args)
            calls.append(True)
            if len(calls) == 2:
                (self.db.parent / 'late').touch()

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'check_live_header', change)])
        self.assertIn('listing changed during verification', result.stderr)
        self.assertTrue(self.db.exists())

    def test_store_copy_interrupted(self):
        entry = self.store_copy()
        synced = []
        fsync, unlink = os.fsync, os.unlink

        def record(fd):
            fsync(fd)
            if os.path.samestat(os.fstat(fd), self.receipts_path().stat()):
                synced.append(self.receipts()[-1]['verdict'])

        def interrupt(name, **kwargs):
            unlink(name, **kwargs)
            if 'dir_fd' in kwargs:
                raise SystemExit(99)

        result = self.apply_with([entry], patches=[mock.patch.object(os, 'fsync', record),
                                                   mock.patch.object(os, 'unlink', interrupt)])
        self.assertEqual(result.returncode, 99, result.stdout + result.stderr)
        self.assertEqual(synced, ['STARTED'])
        self.assertEqual(self.receipts()[-1]['verdict'], 'STARTED')
        self.assertTrue(self.copy.is_dir())
        self.assertFalse(self.db.exists())

    def interrupt_store_copy(self, entry, *, failure=False):
        unlink = os.unlink

        def after_database(name, **kwargs):
            unlink(name, **kwargs)
            if name == self.db.name and 'dir_fd' in kwargs:
                if failure:
                    raise OSError('fixture stopped during removal')
                raise SystemExit(99)

        result = self.apply_with([entry], patches=[mock.patch.object(os, 'unlink', after_database)])
        self.assertEqual(result.returncode, 1 if failure else 99, result.stdout + result.stderr)
        self.assertFalse(self.db.exists())
        self.assertTrue(self.copy.is_dir())
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED' if failure else 'STARTED')
        return self.receipts()[-1]['preview']

    def test_store_copy_r1_retry_interrupted(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry)
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.copy.exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'REMOVED')
        self.assertTrue(self.live.exists() and self.saved.exists())

    def test_store_copy_r1_retry_failed(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry, failure=True)
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.copy.exists())

    def test_store_copy_r1_retry_remaining_database(self):
        entry = self.store_copy()
        remaining = self.copy / 'remaining.db'
        shutil.copyfile(self.db, remaining)
        os.utime(remaining, (100, 100))
        self.interrupt_store_copy(entry)
        with self.live.open('r+b') as handle:
            handle.truncate(4096)
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.copy.exists())

    def test_store_copy_r1_retry_requires_start(self):
        entry = self.store_copy()
        held = self.db.rename(self.home / 'held')
        self.assert_refused(entry, 'no regular *.db file to compare')
        held.rename(self.db)
        self.interrupt_store_copy(entry)
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['ELIGIBLE'])

    def test_store_copy_r1_retry_same_directory(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry)
        original = self.copy.rename(self.home / 'original')
        self.copy.mkdir(mode=0o700)
        self.assert_refused(entry, 'no regular *.db file to compare')
        self.copy.rename(self.home / 'replacement')
        original.rename(self.copy)
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['ELIGIBLE'])

    def test_receipt_store_birth(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry)
        start = self.receipts()[-1]
        info = self.copy.stat()
        birth = getattr(info, 'st_birthtime_ns', None)
        if birth is None and hasattr(info, 'st_birthtime'):
            birth = int(info.st_birthtime * 1_000_000_000)
        self.assertIn('root_birth_ns', start)
        self.assertEqual(start['root_birth_ns'], birth)
        for value in ('missing', (birth or 0) + 1):
            with self.subTest(value=value):
                prior = dict(start, root_birth_ns=value)
                if value == 'missing':
                    del prior['root_birth_ns']
                with self.receipts_path().open('a+') as log:
                    self.module.Receipts.write(log, prior)
                refused = self.assert_refused(entry, 'birth time')
                self.assertNotIn('continues an unfinished removal', refused.stdout)

    def test_receipt_store_birth_rebind(self):
        entry = self.store_copy()
        original = self.module.check_path
        # Apply binds twice during evaluation and three times during the last proof.
        for changed, message in (((1,), 'birth time changed after the manifest'),
                                 ((2,), 'target changed during the busy check'),
                                 ((5,), 'target changed during the final busy check'),
                                 ((3, 4, 5), 'listing changed since preview')):
            calls = 0

            def rebind(*args, **kwargs):
                nonlocal calls
                bound = original(*args, **kwargs)
                if kwargs.get('store_copy'):
                    calls += 1
                    if calls in changed:
                        fields = {k: getattr(bound.info, k) for k in dir(bound.info) if k.startswith('st_')}
                        bound.info = types.SimpleNamespace(**dict(fields, st_birthtime_ns=-1))
                return bound

            result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'check_path', rebind)])
            self.assertIn(message, result.stderr)
            self.assertTrue(self.db.exists())

    def test_receipt_store_birth_under_lock(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry)
        preview = self.preview_id(self.run_tool([entry]))
        start = self.receipts()[-2]
        original = self.module.evaluate

        def replace(*args, **kwargs):
            results = original(*args, **kwargs)
            with self.receipts_path().open('a+') as log:
                self.module.Receipts.write(log, dict(start, root_birth_ns=-1))
            return results

        result = self.run_tool([entry], '--apply', '--preview', preview,
                               patches=[mock.patch.object(self.module, 'evaluate', replace)])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('unfinished removal changed', result.stderr)
        self.assertTrue(self.copy.exists())

    def test_store_copy_r1_retry_checks_backup(self):
        entry = self.store_copy()
        log = self.copy / 'remaining.log'
        log.touch()
        os.utime(log, (100, 100))
        self.interrupt_store_copy(entry)
        os.utime(self.saved, (99, 99))
        self.assert_refused(entry, 'backup must be newer than remaining.log')
        self.assertTrue(log.exists())

    def test_store_copy_r1_retry_closed(self):
        entry = self.store_copy()
        self.interrupt_store_copy(entry)
        start = self.receipts()[-1]
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['ELIGIBLE'])
        with self.receipts_path().open('a+') as handle:
            self.module.Receipts.write(handle, dict(start, verdict='REMOVED'))
        self.assert_refused(entry, 'no regular *.db file to compare')

    def test_store_copy_r1_retry_after_failed_check(self):
        entry = self.store_copy()
        held = self.home / 'held'
        result = self.apply_with([entry], patches=[self.unused_hook(2, lambda: self.db.rename(held))])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')
        self.assert_refused(entry, 'no regular *.db file to compare')
        held.rename(self.db)
        self.interrupt_store_copy(entry)
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['ELIGIBLE'])

    def test_receipt_store_two_retries(self):
        entry = self.store_copy()
        first = self.interrupt_store_copy(entry)
        original = os.rmdir

        def stop(name, **kwargs):
            original(name, **kwargs)
            if name == 'nested':
                raise SystemExit(99)

        again = self.apply_with([entry], patches=[mock.patch.object(os, 'rmdir', stop)])
        self.assertEqual(again.returncode, 99, again.stderr)
        second = self.receipts()[-1]
        self.assertEqual(second['verdict'], 'STARTED')
        self.assertEqual(second['retry_of'], first)
        self.assertFalse(self.db.parent.exists())
        self.assertEqual(self.apply_with([entry]).returncode, 0)
        self.assertEqual(self.receipts()[-1]['retry_of'], second['preview'])
        self.assertFalse(self.copy.exists())

    def test_receipt_store_retry_failed_check(self):
        entry = self.store_copy()
        first = self.interrupt_store_copy(entry)
        failed = self.apply_with([entry], patches=[self.unused_hook(2, self.saved.touch)])
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn('backup changed during the busy check', failed.stderr)
        end = self.receipts()[-1]
        self.assertEqual(end['verdict'], 'FAILED')
        self.assertFalse(end['during_removal'])
        self.assertEqual(end['retry_of'], first)
        self.assertEqual(self.apply_with([entry]).returncode, 0)
        self.assertEqual(self.receipts()[-1]['retry_of'], end['preview'])
        self.assertFalse(self.copy.exists())

    def test_store_copy_r1_unfinished_note(self):
        entry = self.store_copy()
        preview = self.interrupt_store_copy(entry)
        note = f'unfinished removal from preview {preview}'
        self.stub('lsof', 'if [ "$2" = "+D" ]; then exit 0; fi; exit 1')
        blocked = self.assert_refused(entry, 'a process has a file open')
        self.assertIn(note, blocked.stdout)
        self.stub('lsof', 'exit 1')
        ready = self.run_tool([entry])
        self.assertIn('continues an ' + note, ready.stdout)
        self.assertIn(note, self.receipts()[-1]['why'])

    def store_header_hook(self, action):
        real = self.module.check_live_header

        def change(*args):
            real(*args)
            action()

        return mock.patch.object(self.module, 'check_live_header', change)

    def test_store_copy_r1_live_grows(self):
        entry = self.store_copy()

        def grow():
            with self.live.open('ab') as handle:
                handle.write(b'x' * 4096)

        result = self.apply_with([entry], patches=[self.store_header_hook(grow)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.copy.exists())

    def test_store_copy_r1_live_shrinks(self):
        entry = self.store_copy()

        def shrink():
            with self.live.open('r+b') as handle:
                handle.truncate(4096)

        with self.store_header_hook(shrink):
            self.assert_refused(entry, 'live_store is smaller than 90%')
        self.assertTrue(self.db.exists())

    def test_store_copy_r1_live_swapped(self):
        entry = self.store_copy()
        replacement = self.home / 'replacement.db'
        shutil.copyfile(self.live, replacement)
        result = self.apply_with([entry], patches=[self.unused_hook(2, lambda: replacement.replace(self.live))])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('live_store changed during the busy check', result.stderr)
        self.assertTrue(self.db.exists())

    def test_store_copy_r1_open_after_walk(self):
        entry = self.store_copy()
        real = self.module.entry_keys
        walks = []

        def opened(bound):
            keys = real(bound)
            walks.append(True)
            if len(walks) == 2:
                self.stub('lsof', 'if [ "$2" = "+D" ]; then exit 0; fi; exit 1')
            return keys

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'entry_keys', opened)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('a process has a file open', result.stderr)
        self.assertTrue(self.db.exists())
        self.assertEqual([r['verdict'] for r in self.receipts()[-2:]], ['STARTED', 'FAILED'])

    def test_store_copy_r1_final_busy_rebind(self):
        entry = self.store_copy()
        result = self.apply_with([entry], patches=[self.unused_hook(3, lambda: (self.copy / 'late').touch())])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('target changed during the final busy check', result.stderr)
        self.assertTrue(self.db.exists())

    def ruled_folder(self, relative='.cache/t3speak/proof-v0.1.15-nightly.20261206.5799'):
        target = self.home / relative
        target.mkdir(parents=True, exist_ok=True)
        ruling = self.base / 'ruling.txt'
        ruling.write_text(f'{target}\n')
        return target, ruling, self.entry(target, 'ruled-folder', ruling_file=str(ruling))

    def accept_ruled_file(self, target, ruling, name, data):
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is None:
            path.mkdir()
        else:
            path.write_bytes(data)
        with ruling.open('a') as handle:
            handle.write(f'accept {hashlib.sha256(data or b"").hexdigest()} {name}\n')
        return path

    def test_ruled_folder_preview_and_apply(self):
        target, ruling, entry = self.ruled_folder()
        self.accept_ruled_file(target, ruling, 'assets/stream-tokenizer chunk.js', b'const x = 1;')
        self.accept_ruled_file(target, ruling, 'assets/grammar.mjs', b'gh' + b'p_' + b'a' * 24)
        (target / 'index.html').write_text('<h1>Fixture</h1>')
        sibling = target.with_name(target.name + '.prev')
        sibling.mkdir()
        (sibling / 'index.html').write_text('keep')

        preview = self.run_tool([entry])
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.assertIn('2 files accepted', preview.stdout)
        preview_id = self.preview_id(preview)
        record = json.loads((self.receipts_path().parent / 'previews' / f'{preview_id}.json').read_text())
        ruling_sha256 = hashlib.sha256(ruling.read_bytes()).hexdigest()
        self.assertEqual(record['entries'][0]['ruling_sha256'], ruling_sha256)
        applied = self.run_tool([entry], '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn('REMOVED', applied.stdout)
        self.assertFalse(target.exists())
        self.assertEqual((sibling / 'index.html').read_text(), 'keep')
        self.assertEqual([item['ruling_sha256'] for item in self.receipts()], [ruling_sha256] * 3)

    def test_ruled_folder_requires_exact_allowlisted_directory(self):
        for relative, needle in (('.cache/t3speak', 'not on scripts/lib/ruled-folders.txt'),
                                 ('.cache/t3speak/unlisted', 'not on scripts/lib/ruled-folders.txt'),
                                 ('.cache', 'top-level'), ('.ssh/fixture', 'protected root')):
            with self.subTest(relative=relative):
                _, _, entry = self.ruled_folder(relative)
                self.assert_refused(entry, needle)
        target, _, entry = self.ruled_folder()
        target.rmdir()
        target.touch()
        self.assert_refused(entry, 'not a directory')

    def test_ruled_folder_requires_external_exact_ruling(self):
        target, ruling, entry = self.ruled_folder()
        self.assert_refused(self.entry(target, 'ruled-folder'), 'ruling_file')
        ruling.write_text(f'target: {target}\n')
        self.assert_refused(entry, 'exact target on its own line')
        inside = target / 'ruling.txt'
        inside.write_text(f'{target}\n')
        self.assert_refused(dict(entry, ruling_file=str(inside)), 'inside or is the target')

    def test_ruled_folder_refuses_if_another_target_contains_its_ruling(self):
        target, _, entry = self.ruled_folder()
        output = self.build_output()
        ruling = output / 'ruling.txt'
        ruling.write_text(f'{target}\n')
        preview = self.run_tool([dict(entry, ruling_file=str(ruling)), self.entry(output)])
        self.assertEqual(self.verdicts(preview), ['REFUSED', 'REFUSED'], preview.stdout)
        self.assertIn('manifest conflict', preview.stdout)

    def test_ruled_folder_refuses_links_special_files_and_git_metadata(self):
        target, _, entry = self.ruled_folder()
        outside = self.base / 'outside.txt'
        outside.touch()
        child = target / 'entry'
        child.symlink_to(outside)
        self.assert_refused(entry, 'symlink (entry)')
        child.unlink()
        os.link(outside, child)
        self.assert_refused(entry, 'hard link (entry)')
        child.unlink()
        os.mkfifo(child)
        self.assert_refused(entry, 'special file: entry')
        child.unlink()
        child.mkdir()
        (child / '.git').touch()
        self.assert_refused(entry, 'Git metadata: entry/.git')

    def test_ruled_folder_refuses_inside_git(self):
        target, _, entry = self.ruled_folder()
        subprocess.run(['git', 'init', '-q', str(target.parent)], check=True, env=self.child_env(stubs=False))
        self.assert_refused(entry, 'inside a Git work tree')

    def test_ruled_folder_refuses_other_owner_and_device(self):
        target, _, entry = self.ruled_folder()
        info = target.stat()
        for uid, device, why in ((info.st_uid + 1, info.st_dev, 'other owner (asset.js)'),
                                 (info.st_uid, info.st_dev + 1, 'mount point: asset.js')):
            fixture = types.SimpleNamespace(st_uid=uid, st_dev=device, st_size=0, st_mode=stat.S_IFREG)
            with mock.patch.object(self.module, 'walk_fd', return_value=[('asset.js', fixture, None, 'asset.js')]):
                self.assert_refused(entry, why)

    def test_ruled_folder_has_separate_size_and_entry_caps(self):
        target, _, entry = self.ruled_folder()
        child = target / 'large.bin'
        with child.open('wb') as handle:
            handle.truncate(512 * 1024 * 1024 + 1)
        self.assert_refused(entry, 'size limit exceeded')
        child.unlink()
        for index in range(10_000):
            (target / str(index)).touch()
        self.assert_refused(entry, 'entry limit exceeded')

    def test_ruled_folder_requires_acceptance_for_name_and_content_hits(self):
        target, _, entry = self.ruled_folder()
        child = target / 'session-data.js'
        child.touch()
        self.assert_refused(entry, 'session history (session-data.js)')
        child.unlink()
        material = b'gh' + b'p_' + b'a' * 24
        (target / 'grammar.js').write_bytes(material)
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn('provider token (grammar.js)', result.stdout)
        self.assertNotIn(material.decode(), result.stdout + result.stderr)

    def test_ruled_folder_acceptance_does_not_lift_other_denials(self):
        material = b'-----BEGIN ' + b'PRIVATE KEY-----'
        for name, data, needle in (('certificate.crt', b'', 'certificate'),
                                   ('secret.js', material, 'PEM private key'), ('secret-dir.js', None, 'secret'),
                                   ('backup-token.js', b'', 'backup'), ('credential.db', b'', 'database'),
                                   ('token.txt', b'', 'secret'), ('id_example-token.js', b'', 'secret')):
            with self.subTest(name=name):
                target, ruling, entry = self.ruled_folder()
                child = self.accept_ruled_file(target, ruling, name, data)
                self.assert_refused(entry, f'{needle} ({name})')
                child.rmdir() if data is None else child.unlink()

    def test_ruled_folder_password_assets(self):
        target, ruling, entry = self.ruled_folder()
        for suffix in ('.js', '.js.map'):
            name = 'assets/FilePasswordPrompt-x' + suffix
            self.accept_ruled_file(target, ruling, name, name.encode())
        applied = self.apply_with([entry])
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn('REMOVED', applied.stdout)
        self.assertFalse(target.exists())

    def test_ruled_folder_password_limits(self):
        self.scratch_worktree()
        for suffix in ('.js', '.js.map'):
            name = 'FilePasswordPrompt-x' + suffix
            with self.subTest(name=name):
                target, ruling, entry = self.ruled_folder()
                child = target / name
                child.touch()
                self.assert_refused(entry, f'secret ({name})')
                self.accept_ruled_file(target, ruling, name, b'original')
                child.write_bytes(b'changed')
                self.assert_refused(entry, f'accept hash differs ({name})')
                child.unlink()
                target, ruling, entry = self.ruled_folder()
                self.accept_ruled_file(target, ruling, name, None)
                self.assert_refused(entry, f'secret ({name})')
                child.rmdir()
                scratch = self.scratch / name
                scratch.touch()
                self.assert_scratch_refused(self.scratch, f'secret ({name})')
                scratch.unlink()
        target, ruling, entry = self.ruled_folder()
        self.accept_ruled_file(target, ruling, 'FilePasswordPrompt-x.txt', b'')
        self.assert_refused(entry, 'secret (FilePasswordPrompt-x.txt)')

    def test_ruled_folder_environment_assets(self):
        for name in ('token.env.css', 'x.env.js', '.env.js', 'prod.env.mjs', 'password.ENV.js.map'):
            with self.subTest(name=name):
                target, ruling, entry = self.ruled_folder()
                child = self.accept_ruled_file(target, ruling, name, b'')
                try:
                    self.assert_refused(entry, f'environment file ({name})')
                finally:
                    child.unlink()

    def test_ruled_folder_rechecks_nested_files_at_removal(self):
        target, _, entry = self.ruled_folder()
        assets = target / 'assets'
        child = assets / 'app.js'
        replacement = self.base / 'replacement'
        replacement.write_text('original')
        for change, action in (('replace', lambda: replacement.replace(child)),
                               ('edit', lambda: child.write_text('changed')),
                               ('add', lambda: (assets / 'extra.js').touch())):
            with self.subTest(change=change):
                assets.mkdir(parents=True, exist_ok=True)
                child.write_text('original')
                applied = self.apply_with([entry], patches=[self.unused_hook(2, action)])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertIn('tree changed right before deletion', applied.stderr)
                self.assertTrue(child.is_file())

    def test_ruled_folder_refuses_stale_acceptance(self):
        target, ruling, entry = self.ruled_folder()
        child = self.accept_ruled_file(target, ruling, 'token.js', b'before')
        child.write_bytes(b'after')
        self.assert_refused(entry, 'accept hash differs (token.js)')
        child.unlink()
        self.assert_refused(entry, 'accept file is missing (token.js)')
        ruling.write_text(f'{target}\n')
        self.accept_ruled_file(target, ruling, 'clean.js', b'')
        self.assert_refused(entry, 'accept was not needed (clean.js)')

    def test_ruled_folder_apply_refuses_changes_since_preview(self):
        target, ruling, entry = self.ruled_folder()
        for changed in ('ruling', 'tree'):
            with self.subTest(changed=changed):
                preview = self.run_tool([entry])
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
                if changed == 'ruling':
                    ruling.write_text(f'{target}\n# changed\n')
                else:
                    (target / 'added.js').touch()
                applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
                self.assertIn('changed since preview', applied.stderr)
                self.assertTrue(target.is_dir())

    def test_ruled_folder_rechecks_busy_and_ruling_at_removal(self):
        target, ruling, entry = self.ruled_folder()
        for change in ('busy', 'ruling', 'tree'):
            with self.subTest(change=change):
                preview = self.run_tool([entry])
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
                calls = []

                def unused(path):
                    calls.append(path)
                    if len(calls) == 2:
                        if change == 'busy':
                            raise self.module.Busy('busy: fixture')
                        if change == 'ruling':
                            ruling.write_text(f'{target}\n# changed\n')
                        if change == 'tree':
                            (target / 'added.js').touch()

                applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview),
                                        patches=[mock.patch.object(self.module, 'unused', unused)])
                self.assertEqual(calls, [target, target])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertIn('busy: fixture' if change == 'busy' else 'changed', applied.stderr)
                self.assertTrue(target.is_dir())

    def scratch_preview(self, path, kind='worktree-scratch', patches=()):
        entries = [self.entry(path, kind)]
        # Keep receipt files outside Git as usual. Only the scratch targets live in the test checkout.
        state = self.home / '.golems/scratch-preview'
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.child_env(), clear=True))
            stack.enter_context(contextlib.redirect_stdout(out))
            for patch in patches:
                stack.enter_context(patch)
            code = self.module.preview(json.dumps(entries).encode(), entries, self.scratch_home, state)
        return code, out.getvalue(), state / 'previews'

    def assert_scratch_refused(self, path, why, kind='worktree-scratch'):
        code, output, _ = self.scratch_preview(path, kind)
        self.assertEqual(code, 1, output)
        self.assertIn('REFUSED\t', output)
        self.assertIn(why, output)

    def eval_run_fixture(self, *, t3=True):
        parent = '.t3/worktrees/project' if t3 else 'checkouts'
        self.scratch_worktree(parent=parent, home=self.home)
        with (self.repo / '.gitignore').open('a') as out:
            out.write('/docs.local/\n')
        target = self.repo / 'docs.local/evals/suite/run'
        target.mkdir(parents=True)
        (target / 'result.txt').write_text('fixture metrics\n')
        ruling = self.home / 'ruling.txt'
        ruling.write_text(f'{target}\n')
        return target, ruling, self.entry(target, 'ignored-eval-run', ruling_file=str(ruling))

    def test_ignored_eval_run_only_removes_named_directory(self):
        target, ruling, entry = self.eval_run_fixture()
        sibling = target.with_name('keep')
        sibling.mkdir()
        (sibling / 'result.txt').write_text('keep these metrics\n')
        control = self.assert_refused(self.entry(target, 'worktree-scratch'),
                                      "ignored path is not an allowed cache directory ('docs.local')")
        print('worktree-scratch:', control.stdout.splitlines()[1].split('\t')[-1])
        preview = self.run_tool([entry])
        verdict, _, _, _, why = preview.stdout.splitlines()[1].split('\t')
        print(f'ignored-eval-run preview: {verdict} ({why})')
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        preview_id = self.preview_id(preview)
        record = json.loads((self.receipts_path().parent / 'previews' / f'{preview_id}.json').read_text())
        digest = hashlib.sha256(ruling.read_bytes()).hexdigest()
        self.assertEqual(record['entries'][0]['ruling_sha256'], digest)
        result = self.run_tool([entry], '--apply', '--preview', preview_id)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'REMOVED\t{target}\t', result.stdout)
        self.assertEqual(set(target.parent.iterdir()), {sibling})
        self.assertEqual((sibling / 'result.txt').read_text(), 'keep these metrics\n')
        self.assertEqual(self.receipts()[-1]['ruling_sha256'], digest)
        self.assertEqual(self.receipts()[-1]['ruling_file'], str(ruling))
        print('ignored-eval-run apply: REMOVED named run; sibling and ruling digest verified')

    def test_ignored_eval_run_removes_regular_file(self):
        target, ruling, _ = self.eval_run_fixture(t3=False)
        file = target.with_name('run.txt')
        file.touch()
        ruling.write_text(f'{file}\n')
        result = self.apply_with([self.entry(file, 'ignored-eval-run', ruling_file=str(ruling))])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(target.parent.iterdir()), {target})

    def test_ignored_eval_run_refuses_wrong_depth_and_location(self):
        target, _, entry = self.eval_run_fixture()
        elsewhere = self.repo / 'scratch/docs.local/evals/suite/run'
        elsewhere.mkdir(parents=True)
        for path in (target.parent, target.parent.parent, target.parent.parent.parent,
                     target / 'result.txt', elsewhere):
            with self.subTest(path=path):
                self.assert_refused(dict(entry, path=str(path)), 'expected docs.local/evals/<set>/<name>')

    def test_ignored_eval_run_refuses_main_checkout(self):
        target, ruling, entry = self.eval_run_fixture(t3=False)
        main_target = self.main_checkout / target.relative_to(self.repo)
        main_target.mkdir(parents=True)
        ruling.write_text(f'{main_target}\n')
        self.assert_refused(dict(entry, path=str(main_target)), 'target is in the main checkout')

    def test_ignored_eval_run_refuses_copied_worktree_registration(self):
        target, ruling, entry = self.eval_run_fixture()
        copied = self.repo.with_name('copy')
        shutil.copytree(self.repo, copied)
        copy_target = copied / target.relative_to(self.repo)
        ruling.write_text(f'{copy_target}\n')
        self.assert_refused(dict(entry, path=str(copy_target)), 'worktree gitdir backlink does not match')

    def test_ignored_eval_run_refuses_unignored_target(self):
        _, _, entry = self.eval_run_fixture()
        with (self.repo / '.gitignore').open('a') as out:
            out.write('!/docs.local/\n')
        self.assert_refused(entry, 'Git did not prove the target is ignored')

    def test_ignored_eval_run_refuses_staged_descendant_and_staged_deletion(self):
        target, _, entry = self.eval_run_fixture()
        child = str(target / 'result.txt')
        self.repo_git('add', '-f', '--', child)
        self.assert_refused(entry, 'contains a tracked or staged path')
        self.repo_git('commit', '-m', 'tracked fixture')
        self.repo_git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.repo_git('rm', '--cached', '--', child)
        self.assert_refused(entry, 'contains a tracked or staged path')

    def test_ignored_eval_run_refuses_unpublished_head(self):
        _, _, entry = self.eval_run_fixture()
        self.repo_git('commit', '--allow-empty', '-m', 'unpublished fixture')
        self.assert_refused(entry, 'HEAD is not reachable from origin/main')

    def test_ignored_eval_run_refusals_name_their_own_kind(self):
        target, _, entry = self.eval_run_fixture()
        child = target / 'result.txt'
        with self.subTest('at apply'):
            patch = self.unused_hook(2, lambda: child.write_text('changed after the preview\n'))
            result = self.apply_with([entry], patches=[patch])
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('ignored-eval-run: tree changed right before deletion', result.stderr)
            self.assertNotIn('worktree-scratch', result.stderr)
        with self.subTest('at preview'):
            (self.repo / '.git').write_text('synthetic')
            result = self.assert_refused(entry, 'ignored-eval-run: expected a readable linked worktree .git file')
            self.assertNotIn('worktree-scratch', result.stdout)

    def test_ignored_eval_run_requires_absolute_regular_ruling(self):
        target, ruling, entry = self.eval_run_fixture()
        self.assert_refused(self.entry(target, 'ignored-eval-run'), "field 'ruling_file' must be a non-empty string")
        self.assert_refused(dict(entry, ruling_file='ruling.txt'), 'absolute, normalized path')
        self.assert_refused(dict(entry, ruling_file=str(ruling.parent)), 'readable regular file without symlinks')
        alias = ruling.with_name('alias.txt')
        alias.symlink_to(ruling)
        self.assert_refused(dict(entry, ruling_file=str(alias)), 'readable regular file without symlinks')

    def test_ignored_eval_run_refuses_file_as_its_own_ruling(self):
        target, _, _ = self.eval_run_fixture()
        file = target.with_name('run.txt')
        file.write_text(f'{file}\n')
        entry = self.entry(file, 'ignored-eval-run', ruling_file=str(file))
        self.assert_refused(entry, 'ruling_file is inside or is the target')
        self.assertTrue(file.is_file())

    def test_ignored_eval_run_refuses_ruling_inside_target(self):
        target, ruling, entry = self.eval_run_fixture()
        inside = target / ruling.name
        ruling.rename(inside)
        self.assert_refused(dict(entry, ruling_file=str(inside)), 'ruling_file is inside or is the target')
        self.assertTrue(inside.is_file())
        self.assertTrue(target.is_dir())

    def test_ignored_eval_run_refuses_ruling_for_parent(self):
        target, ruling, entry = self.eval_run_fixture()
        ruling.write_text(f'{target.parent}\nRemove {target}\n{target} \n')
        result = self.assert_refused(entry, 'ruling_file must name the exact target on its own line')
        self.assertNotIn('Remove ', result.stdout + result.stderr)

    def test_ignored_eval_run_refuses_conflicting_target_and_ruling(self):
        target, ruling, entry = self.eval_run_fixture()
        other = target.with_name('other')
        other.mkdir()
        inside = other / ruling.name
        ruling.rename(inside)
        ruling.write_text(f'{other}\n')
        result = self.run_tool([dict(entry, ruling_file=str(inside)), dict(entry, path=str(other))])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout + result.stderr)
        self.assertIn('manifest conflict', result.stdout)
        self.assertIn('ruling file', result.stdout)

    def test_ignored_eval_run_refuses_changed_ruling_between_preview_and_apply(self):
        target, ruling, entry = self.eval_run_fixture()
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        with ruling.open('a') as out:
            out.write('fixture edit, retaining the exact target line\n')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('tree or verdict changed since preview', result.stderr)
        self.assertTrue(target.is_dir())

    def test_ignored_eval_run_refuses_ruling_changed_at_final_busy_check(self):
        target, ruling, entry = self.eval_run_fixture()
        patch = self.unused_hook(2, lambda: ruling.write_text(f'{target}\nfixture edit\n'))
        result = self.apply_with([entry], patches=[patch])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('ruling_file changed since the preview', result.stderr)
        self.assertTrue(target.is_dir())

    def test_ignored_eval_run_refuses_key_shaped_contents(self):
        target, _, entry = self.eval_run_fixture()
        key = '-----BEGIN ' + 'PRIVATE KEY-----\n' + 'A' * 64 + '\n-----END ' + 'PRIVATE KEY-----\n'
        (target / 'result.txt').write_text(key)
        result = self.assert_refused(entry, 'contains PEM private key')
        self.assertNotIn(key.splitlines()[0], result.stdout + result.stderr)

    def test_ignored_eval_run_refuses_nested_checkout(self):
        target, _, entry = self.eval_run_fixture()
        self.repo_git('init', '--template=', str(target / 'nested'))
        self.assert_refused(entry, 'contains Git metadata')

    def test_ignored_eval_run_refuses_escaping_link(self):
        target, _, entry = self.eval_run_fixture()
        (target / 'link').symlink_to('../outside')
        self.assert_refused(entry, 'symlink leaves the scratch directory')

    def test_ignored_eval_run_applies_scratch_name_and_size_limits(self):
        target, _, entry = self.eval_run_fixture()
        forbidden = target / 'state.db'
        forbidden.touch()
        self.assert_refused(entry, 'contains database')
        forbidden.unlink()
        with mock.patch.object(self.module, 'MAX_SCRATCH_BYTES', 1):
            self.assert_refused(entry, 'scratch size limit')
        with mock.patch.object(self.module, 'MAX_SCRATCH_ENTRIES', 1):
            self.assert_refused(entry, 'scratch entry limit')

    def test_ignored_eval_run_scans_contents_after_final_busy_check(self):
        target, _, entry = self.eval_run_fixture()
        child = target / 'result.txt'
        key = '-----BEGIN ' + 'PRIVATE KEY-----\n' + 'A' * 64 + '\n-----END ' + 'PRIVATE KEY-----\n'
        patch = self.unused_hook(2, lambda: child.write_text(key))
        result = self.apply_with([entry], patches=[patch])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('contains PEM private key', result.stderr)
        self.assertNotIn(key.splitlines()[0], result.stdout + result.stderr)
        self.assertEqual(child.read_text(), key)

    def test_scratch_display_tokens_source(self):
        self.scratch_worktree()
        source = self.scratch / 'display-tokens.ts'
        source.write_text('export const spacing = 8')
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        source.write_bytes(b' ' * 4096 + b'sk' + b'_live_' + b'f' * 20)
        self.assert_scratch_refused(self.scratch, 'contains provider token (display-tokens.ts)')

    def test_scratch_display_tokens_neighbors(self):
        self.scratch_worktree()
        source = self.scratch / 'display-tokens.ts'
        source.write_text('export const spacing = 8')
        for name in ('display-tokens.json', 'display-tokens.yml', 'display-tokens.txt', 'display-tokens.env',
                     'display-tokens', 'display-tokens.pem', 'display-tokens.key', 'id_display-tokens.ts',
                     '.env.display-tokens.ts', 'access-tokens.ts'):
            neighbor = self.scratch / name
            neighbor.touch()
            self.assert_scratch_refused(self.scratch, f'contains secret ({name})')
            neighbor.unlink()
        source.unlink()
        source.symlink_to('note')
        self.assert_scratch_refused(self.scratch, 'contains secret (display-tokens.ts)')

    def test_scratch_directory_preview(self):
        self.scratch_worktree()
        (self.scratch / 'link').symlink_to('note')
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        for evidence in ('ELIGIBLE', str(self.scratch), 'linked worktree', 'untracked', 'origin/main',
                         'links stay inside', 'name and size checks passed', 'unused'):
            self.assertIn(evidence, output)
        self.assertTrue((self.scratch / 'note').is_file())

    def test_scratch_regular_file_preview(self):
        self.scratch_worktree(branch='master')
        file = self.scratch / 'note'
        self.stub('lsof', 'test "$2" = "--" && exit 1; exit 2')
        code, output, _ = self.scratch_preview(file)
        self.assertEqual(code, 0, output)
        self.assertIn('origin/master', output)
        self.assertTrue(file.is_file())

    def test_scratch_busy_check_does_not_see_its_own_descriptors(self):
        self.scratch_worktree()
        opened = []
        check_path = self.module.check_path

        def record_bound(*args, **kwargs):
            bound = check_path(*args, **kwargs)
            opened.append(bound)
            return bound

        def check_lsof(_args):
            self.assertTrue(opened)
            for bound in opened:
                with self.assertRaises(OSError):
                    os.fstat(bound.root_fd)

        patches = (mock.patch.object(self.module, 'check_path', record_bound),
                   mock.patch.object(self.module, 'check_lsof', check_lsof))
        for path in (self.scratch, self.scratch / 'note'):
            with self.subTest(path=path.name):
                code, output, _ = self.scratch_preview(path, patches=patches)
                self.assertEqual(code, 0, output)

    def test_scratch_busy_check_refuses_target_replaced_during_lsof(self):
        self.scratch_worktree()
        path = self.scratch / 'note'

        def check_lsof(_args):
            path.rename(path.with_name('saved'))
            path.write_text('different file')

        patches = (mock.patch.object(self.module, 'check_lsof', check_lsof),)
        code, output, _ = self.scratch_preview(path, patches=patches)
        self.assertEqual(code, 1, output)
        self.assertIn('target changed during the busy check', output)

    def test_scratch_tracked_descendant(self):
        self.scratch_worktree()
        (self.repo / 'mixed/other').write_text('untracked sibling')
        self.assert_scratch_refused(self.repo / 'mixed', 'contains a tracked or staged path')

    def test_scratch_modified_file(self):
        self.scratch_worktree()
        (self.repo / 'tracked').write_text('modified')
        self.assert_scratch_refused(self.repo / 'tracked', 'contains a tracked or staged path')

    def test_scratch_staged_file(self):
        self.scratch_worktree()
        self.repo_git('add', 'scratch/note')
        self.assert_scratch_refused(self.scratch, 'contains a tracked or staged path')

    def test_scratch_staged_deletion(self):
        self.scratch_worktree()
        self.repo_git('rm', '--cached', 'tracked')
        self.assert_scratch_refused(self.repo / 'tracked', 'contains a tracked or staged path')

    def test_scratch_ignored_unknown_descendant_names_the_path(self):
        self.scratch_worktree()
        unknown = self.scratch / 'other.ignored'
        unknown.mkdir()
        (unknown / 'file').touch()
        self.assert_scratch_refused(
            self.scratch, "ignored path is not an allowed cache directory ('scratch/other.ignored')")

    def test_scratch_ignored_cache_under_untracked_directory(self):
        self.t3_scratch_worktree()
        cache = self.scratch / 'scripts/__pycache__'
        cache.mkdir(parents=True)
        (cache / 'fixture.pyc').touch()
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        self.assertIn('1 ignored build/cache directory allowed', output)
        self.assertTrue((cache / 'fixture.pyc').is_file())

    def test_scratch_ignored_secret_in_allowed_cache(self):
        self.t3_scratch_worktree()
        cache = self.scratch / '__pycache__'
        cache.mkdir()
        (cache / '.env').touch()
        self.assert_scratch_refused(self.scratch, 'contains secret (__pycache__/.env)')

    def test_scratch_preview_refuses_credentials_by_content(self):
        self.t3_scratch_worktree(home=self.home)
        self.repo_git('config', 'core.excludesFile', str(self.home / 'ignore'))
        (self.home / 'ignore').write_text('node_modules/\n')
        cache = self.scratch / 'node_modules'
        cache.mkdir()
        fixture = b'fixture' + b'material0123456789'
        pem_label = b'OPENSSH ' + b'PRIVATE KEY'
        pem = b'-----BEGIN ' + pem_label + b'-----\n' + fixture + b'\n-----END ' + pem_label + b'-----'
        for name, data, kind in (
            ('service-account.json', json.dumps({'type': 'service_account', 'private_key': fixture.decode()}).encode(),
             'JSON private key'),
            ('bundle.dat', b'\x00\xff' + pem, 'PEM private key'),
            ('response.dat', b'\x00' + b'gh' + b'p_' + fixture, 'provider token'),
        ):
            with self.subTest(name=name):
                child = cache / name
                child.write_bytes(data)
                try:
                    code, output, _ = self.scratch_preview(self.scratch)
                    self.assertTrue(fixture.decode() not in output, 'credential bytes leaked')
                    self.assertIn(f'contains {kind} (node_modules/{name})', output)
                    self.assertEqual(code, 1)
                finally:
                    child.unlink()

    def test_scratch_preview_accepts_public_material_and_source(self):
        self.scratch_worktree()
        for name, label in (('public.txt', b'PUBLIC KEY'), ('cert.txt', b'CERTIFICATE')):
            (self.scratch / name).write_bytes(b'-----BEGIN ' + label + b'-----\nfixture\n-----END ' +
                                             label + b'-----')
        (self.scratch / 'example.py').write_text('# A private key belongs outside the checkout.\n')
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)

    def test_scratch_single_file_refuses_private_key_formats(self):
        self.scratch_worktree()
        target = self.scratch / 'note'
        material = b'AbC01234' * 8
        header = b'-----BEGIN ' + b'RSA PRIVATE' + b' KEY-----'
        footer = b'-----END ' + b'RSA PRIVATE' + b' KEY-----'
        pgp = b'-----BEGIN ' + b'PGP PRIVATE' + b' KEY BLOCK-----'
        putty = b'PuTTY-User-' + b'Key-File-3: ssh-ed25519'
        for name, data, kind in (
            ('bare header', header, 'PEM private key'),
            ('space-joined PEM', b' '.join((header, material, footer)), 'PEM private key'),
            ('commented PEM', b'# ' + b'\n# '.join((header, material, footer)), 'PEM private key'),
            ('split string PEM', b'"' + b'\\n" +\n  "'.join((header, material, footer)) + b'"',
             'PEM private key'),
            ('twice-escaped PEM', b'\\\\n'.join((header, material, footer)), 'PEM private key'),
            ('PGP block', pgp + b'\n\n' + material, 'PEM private key'),
            ('PuTTY escaped lines', putty + b'\\nEncryption: none\\n' + material, 'PuTTY private key'),
        ):
            with self.subTest(name=name):
                target.write_bytes(b'padding\n' * 10_000 + data)
                code, output, _ = self.scratch_preview(target)
                self.assertTrue(material.decode() not in output, 'private key bytes leaked')
                self.assertIn(f'contains {kind} (note)', output)
                self.assertEqual(code, 1)

    def test_scratch_preview_scans_repeated_headers_quickly(self):
        self.scratch_worktree()
        target = self.scratch / 'note'
        unit = b'-----BEGIN ' + b'RSA PRIVATE' + b' KEY-----\nX: '
        size = 128 * 1024
        target.write_bytes((unit * (size // len(unit) + 1))[:size])
        started = time.monotonic()
        code, output, _ = self.scratch_preview(target)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(code, 1, output)
        self.assertIn('contains PEM private key (note)', output)

    def test_scratch_single_file_refuses_provider_token_families_and_escapes(self):
        self.scratch_worktree()
        target = self.scratch / 'note'
        material = b'AbC01234' * 6
        prefixes = [b'gh' + suffix + b'_' for suffix in (b'p', b'o', b'u', b's', b'r')]
        prefixes += [b'xox' + suffix + b'-' for suffix in (b'b', b'a', b'p', b'r', b's')]
        prefixes += [b'github_' + b'pat_', b'sb' + b'p_', b'AK' + b'IA', b'AS' + b'IA',
                     b's' + b'k-']
        sk = prefixes[-1]
        prefixes += [sk + family for family in (b'ant-', b'proj-', b'svcacct-', b'admin-', b'or-v1-')]
        cases = [(b'=', prefix + material) for prefix in prefixes]
        cases += [(delimiter, prefixes[0] + material) for delimiter in (b'\\n', b'\\t', b'\\u0022', b'%22')]
        cases += [(b'=', credential) for credential in (
            sk + b'None-' + material, sk + material[:16], sk + material + b'-',
        )]
        for index, (delimiter, credential) in enumerate(cases):
            with self.subTest(case=index):
                target.write_bytes(b'log' + delimiter + credential)
                code, output, _ = self.scratch_preview(target)
                self.assertTrue(credential.decode() not in output, 'provider token bytes leaked')
                self.assertIn('contains provider token (note)', output)
                self.assertEqual(code, 1)

    def test_scratch_preview_refuses_unreadable_child(self):
        self.scratch_worktree()
        self.module.published_files()  # Read once, before the patch breaks every read.
        patch = mock.patch.object(self.module, 'read_regular', side_effect=PermissionError)
        code, output, _ = self.scratch_preview(self.scratch, patches=[patch])
        self.assertEqual(code, 1, output)
        self.assertIn('cannot read file (note)', output)

    def test_scratch_preview_refuses_child_changed_during_read(self):
        self.scratch_worktree()
        child = self.scratch / 'note'
        original = child.stat()
        fstat = os.fstat
        checks = 0

        def rewrite_at_post_read_stat(fd):
            nonlocal checks
            info = fstat(fd)
            if os.path.samestat(info, original):
                checks += 1
                if checks == 2:
                    child.write_bytes(b'x' * original.st_size)
                    os.utime(child, ns=(original.st_atime_ns, original.st_mtime_ns))
                    return fstat(fd)
            return info

        patch = mock.patch.object(os, 'fstat', rewrite_at_post_read_stat)
        code, output, _ = self.scratch_preview(self.scratch, patches=[patch])
        self.assertEqual(code, 1, output)
        self.assertIn('file changed while it was read (note)', output)

    def test_scratch_ignored_cache_with_escaping_symlink(self):
        self.t3_scratch_worktree()
        cache = self.scratch / '__pycache__'
        cache.mkdir()
        (cache / 'link').symlink_to('../../tracked')
        self.assert_scratch_refused(self.scratch, 'symlink leaves the scratch directory (__pycache__/link)')

    def test_scratch_ignored_cache_cannot_be_the_target(self):
        self.t3_scratch_worktree()
        cache = self.scratch / '__pycache__'
        cache.mkdir()
        (cache / 'fixture.pyc').touch()
        self.assert_scratch_refused(
            cache, "ignored path is not an allowed cache directory ('scratch/__pycache__')")

    def bytecode_file(self, name='fixture.cpython-314.pyc', folder='__pycache__'):
        file = self.scratch / 'scripts' / folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b'synthetic bytecode')
        return file

    def test_scratch_one_bytecode_file_is_removed_alone(self):
        for number, parent in enumerate(('checkouts', '.t3/worktrees/project', '.t3/worktrees/Gits/t3-fixture')):
            with self.subTest(parent=parent):
                home = self.home / f'case{number}'
                home.mkdir()
                with mock.patch.object(self, 'home', home):
                    self.scratch_worktree(parent=parent, home=home)
                    target, sibling = self.bytecode_file(), self.bytecode_file('keep.pyc')
                    code, output, _ = self.scratch_preview(target)
                    self.assertEqual(code, 0, output)
                    self.assertIn('one bytecode file in an ignored __pycache__', output)
                    result = self.apply_with([self.entry(target, 'worktree-scratch')])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(target.exists())
                    self.assertTrue(sibling.is_file())

    def test_scratch_other_ignored_files_still_refuse(self):
        self.t3_scratch_worktree()
        self.bytecode_file()
        (self.main_checkout / '.git/info').mkdir(exist_ok=True)
        # plain/ is ignored as a folder, so Git names the folder and only its name can refuse the file in it.
        (self.main_checkout / '.git/info/exclude').write_text('*.pyc\nplain/\n')
        for name, folder in (('fixture.txt', '__pycache__'), ('fixture.PYC', '__pycache__'),
                             ('fixture.pyc', '__pycache__/deeper'), ('fixture.pyc', 'plain')):
            with self.subTest(name=name, folder=folder):
                self.assert_scratch_refused(self.bytecode_file(name, folder),
                                            'ignored path is not an allowed cache directory')
        folder = self.scratch / 'scripts/__pycache__/folder.pyc'
        folder.mkdir()
        (folder / 'file').touch()
        with self.subTest('a folder named .pyc'):
            self.assert_scratch_refused(folder, 'ignored path is not an allowed cache directory')

    def test_scratch_bytecode_file_must_be_ignored_untracked_and_single(self):
        self.t3_scratch_worktree()
        target = self.bytecode_file()
        relative = str(target.relative_to(self.repo))
        with self.subTest('a second hard link'):
            alias = self.scratch / 'alias'
            os.link(target, alias)
            self.assert_scratch_refused(target, 'link count must be one')
            alias.unlink()
        with self.subTest('a symlink'):
            link = target.with_name('link.pyc')
            link.symlink_to(target.name)
            self.assert_scratch_refused(link, 'path is a symlink')
        with self.subTest('a key inside'):
            holder = self.bytecode_file('holder.pyc')
            holder.write_bytes(b'-----BEGIN ' + b'PRIVATE KEY-----')
            self.assert_scratch_refused(holder, 'contains PEM private key')
        with self.subTest('staged'):
            self.repo_git('add', '-f', relative)
            self.assert_scratch_refused(target, 'contains a tracked or staged path')
            self.repo_git('rm', '--cached', relative)
        with self.subTest('only the file pattern is ignored, not the folder'):
            (self.repo / '.gitignore').write_text('*.pyc\n')
            self.assert_scratch_refused(target, 'ignored path is not an allowed cache directory')

    def test_scratch_rechecks_ignored_entries_after_preview(self):
        self.t3_scratch_worktree()
        (self.scratch / 'extra').touch()
        code, output, previews = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        plan = json.loads(next(previews.glob('*.json')).read_text())['entries'][0]
        exclude = self.main_checkout / '.git/info/exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('/scratch/extra\n')
        with self.module.check_path(self.scratch, self.scratch_home, scratch=True) as bound:
            self.assertEqual(self.module.tree_identity(bound)[0], plan['tree_sha256'])
            with self.assertRaisesRegex(self.module.Refused, 'scratch/extra'):
                self.module.recheck_worktree_scratch(bound, self.scratch_home, plan)

    def test_scratch_unpublished_head(self):
        self.scratch_worktree()
        self.repo_git('commit', '--allow-empty', '-m', 'only local')
        self.assert_scratch_refused(self.scratch, 'HEAD is not reachable from origin/main')

    def test_scratch_nested_git_file(self):
        self.scratch_worktree()
        nested = self.scratch / 'nested'
        nested.mkdir()
        (nested / '.git').write_text('synthetic metadata')
        self.assert_scratch_refused(self.scratch, 'contains Git metadata')

    def test_scratch_nested_git_directory(self):
        self.scratch_worktree()
        (self.scratch / 'nested/.git').mkdir(parents=True)
        self.assert_scratch_refused(self.scratch, 'contains Git metadata')

    def test_scratch_escaping_symlink(self):
        self.scratch_worktree()
        (self.scratch / 'link').symlink_to('../tracked')
        self.assert_scratch_refused(self.scratch, 'symlink leaves the scratch directory')

    def test_scratch_secret_name(self):
        self.scratch_worktree()
        (self.scratch / '.env').touch()
        self.assert_scratch_refused(self.scratch, 'contains secret (.env)')

    def test_scratch_session_history(self):
        self.scratch_worktree()
        sessions = self.scratch / 'sessions'
        sessions.mkdir()
        (sessions / 'example.jsonl').touch()
        self.assert_scratch_refused(self.scratch, 'contains session history')

    def test_scratch_main_checkout(self):
        self.scratch_worktree()
        file = self.main_checkout / 'scratch'
        file.touch()
        self.assert_scratch_refused(file, 'target is in the main checkout')

    def test_scratch_worktree_root(self):
        self.scratch_worktree()
        self.assert_scratch_refused(self.repo, 'path is a Git repository root')

    def test_scratch_protected_root(self):
        self.scratch_worktree(parent='.t3/worktrees')
        self.assert_scratch_refused(self.scratch, 'path is inside protected root ~/.t3')

    def t3_scratch_worktree(self, home=None):
        self.scratch_worktree(parent='.t3/worktrees/project', home=home)

    def t3_build(self, repo):
        (repo / '.gitignore').write_text('docs.local/\n')
        site = repo / 'docs.local/w29/1'
        self.put_tree(site, {'package.json': '{}', '.next/BUILD_ID': 'fixture'})
        return site / '.next'

    def test_t3_build_next_removes_only_the_output(self):
        self.t3_scratch_worktree(home=self.home)
        other = self.add_worktree(self.home / '.t3/worktrees/group/id/repo').parent
        for repo in (self.repo, other, self.main_checkout):
            with self.subTest(repo=repo.name):
                target = self.t3_build(repo)
                result = self.apply_with([self.entry(target)])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(target.exists())
                self.assertEqual((target.parent / 'package.json').read_text(), '{}')

    def test_t3_build_next_requires_registered_checkout(self):
        self.t3_scratch_worktree(home=self.home)
        root = self.home / '.t3/worktrees'
        fake = self.put_tree(root / 'project/fake', {'.git': 'synthetic'})
        main = root / 'project/main'
        self.fixture_git('init', '-q', main)
        for repo, reason in (
                (fake, 'expected a readable linked worktree'),
                (main, 'expected a readable linked worktree'),
                (self.add_worktree(root / 'shallow').parent, 'a checkout directly'),
                (self.add_worktree(root / 'a/b/c/deep').parent, 'expected a readable linked worktree'),
                (self.add_worktree(self.repo / 'child').parent, 'target belongs to a nested Git checkout')):
            with self.subTest(repo=repo.name):
                self.assert_refused(self.entry(self.t3_build(repo)), 'build-output: ' + reason)
        target = self.t3_build(self.repo)
        gitdir = Path(self.repo_git('rev-parse', '--absolute-git-dir').decode().strip())
        (gitdir / 'gitdir').write_text(str(fake / '.git') + '\n')
        self.assert_refused(self.entry(target), 'build-output: worktree gitdir backlink does not match')

    def test_t3_build_next_rechecks_registration_before_unlink(self):
        self.t3_scratch_worktree(home=self.home)
        target = self.t3_build(self.repo)
        gitdir = Path(self.repo_git('rev-parse', '--absolute-git-dir').decode().strip())
        late = self.during_removal(self.module, 'tree_identity', 1, (gitdir / 'gitdir').unlink)
        self.assert_kept(self.entry(target), late, 'build-output: worktree gitdir backlink does not match')
        self.assertTrue((target / 'BUILD_ID').exists())

    def test_t3_build_next_keeps_build_checks(self):
        self.t3_scratch_worktree(home=self.home)
        target = self.t3_build(self.repo)
        row = self.entry(target)
        manifest = target.parent / 'package.json'
        child = target / 'BUILD_ID'
        with self.subTest('manifest'):
            manifest.unlink()
            self.assert_refused(row, 'nothing beside this .next')
        manifest.write_text('{}')
        with self.subTest('visible'):
            (self.repo / '.gitignore').write_text('')
            self.assert_refused(row, 'holds files Git does not ignore')
        (self.repo / '.gitignore').write_text('docs.local/\n')
        with self.subTest('key in an ordinary file'):
            child.write_bytes(self.KEY_PEM)
            self.assert_refused(row, 'contains PEM private key')
        child.write_text('fixture')
        with self.subTest('busy'):
            self.stub('lsof', 'exit 0')
            self.assert_refused(row, 'busy: a process has a file open')
        self.stub('lsof', 'exit 1')
        with self.subTest('tracked'):
            self.repo_git('add', '-f', str(child))
            self.assert_refused(row, 'Git tracks files in this .next')

    def test_t3_build_next_refuses_links_roots_and_other_outputs(self):
        self.t3_scratch_worktree(home=self.home)
        target = self.t3_build(self.repo)
        self.assert_refused(self.entry(self.repo), 'protected root ~/.t3')
        for name in ('node_modules', '.venv', '.build', 'dist', '.build.noindex', '.build.noindex/.next'):
            with self.subTest(name=name):
                folder = target.parent / name
                folder.mkdir(parents=True)
                self.assert_refused(self.entry(folder), 'only .next')
        alias = self.repo / 'alias'
        alias.symlink_to(self.t3_build(self.main_checkout).parent)
        link = self.repo / '.next'
        link.symlink_to(target)
        for path in (alias / '.next', link):
            with self.subTest(path=path):
                self.assert_refused(self.entry(path), 'path is a symlink or is reached through one')
        self.fixture_git('init', '-q', target)
        self.assert_refused(self.entry(target), 'path is a Git repository root')

    def test_t3_scratch_previews_a_directory_and_file(self):
        self.t3_scratch_worktree()
        for path in (self.scratch, self.scratch / 'note'):
            with self.subTest(path=path.name):
                code, output, _ = self.scratch_preview(path)
                self.assertEqual(code, 0, output)
                self.assertIn('origin/main', output)

    def test_t3_scratch_refuses_protected_roots_and_other_paths(self):
        self.t3_scratch_worktree()
        other = self.scratch_home / '.t3/sessions/dist'
        other.mkdir(parents=True)
        for path in (self.repo, self.repo.parent, self.repo.parent.parent, other):
            with self.subTest(path=path):
                self.assert_scratch_refused(path, 'path is inside protected root ~/.t3')

    def test_t3_scratch_other_kind_does_not_get_exception(self):
        self.t3_scratch_worktree()
        dist = self.repo / 'dist'
        dist.mkdir()
        (dist / 'file').touch()
        for path in (dist, self.repo, self.repo.parent.parent, self.scratch_home / '.t3/sessions/dist'):
            with self.subTest(path=path):
                self.assert_scratch_refused(path, 'path is inside protected root ~/.t3', 'build-output')

    def test_t3_scratch_refuses_unregistered_directory(self):
        self.t3_scratch_worktree()
        unregistered = self.repo.with_name('unregistered')
        unregistered.mkdir()
        (unregistered / 'note').touch()
        self.assert_scratch_refused(unregistered / 'note', 'expected a readable linked worktree .git file')

    def test_t3_scratch_refuses_a_symlink_into_the_worktree(self):
        self.t3_scratch_worktree()
        alias = self.scratch_home / 'alias'
        alias.symlink_to(self.repo)
        self.assert_scratch_refused(alias / 'scratch', 'path is a symlink or is reached through one')

    def test_t3_scratch_refuses_gitdir_outside_main_metadata(self):
        self.t3_scratch_worktree()
        (self.repo / '.git').write_text(f'gitdir: {self.main_checkout / ".git"}\n')
        self.assert_scratch_refused(self.scratch, 'gitdir is outside main checkout worktree metadata')

    def test_t3_scratch_refuses_copied_worktree_pointer(self):
        self.t3_scratch_worktree()
        copied = self.repo.with_name('copied')
        self.repo_git('worktree', 'add', '--detach', str(copied), 'HEAD')
        (copied / '.git').write_bytes((self.repo / '.git').read_bytes())
        (copied / 'note').touch()
        self.assert_scratch_refused(copied / 'note', 'worktree gitdir backlink does not match')

    def test_t3_scratch_registered_folder_does_not_cover_nested_checkout(self):
        self.t3_scratch_worktree()
        nested = self.repo / 'docs.local/fixture'
        nested.parent.mkdir()
        self.repo_git('-C', str(self.main_checkout), 'worktree', 'add', '--detach', str(nested), 'HEAD')
        file = nested / 'note'
        file.touch()
        self.assert_scratch_refused(file, 'target belongs to a nested Git checkout')
        self.assert_scratch_refused(nested.parent, 'contains Git metadata')
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)

    def nested_t3_worktree(self, home=None):
        """T3's newer layout: ~/.t3/worktrees/<project>/<t3-id>/<repo>."""
        self.scratch_worktree(parent='.t3/worktrees/Gits/t3-fixture', home=home)

    def add_worktree(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.repo_git('-C', str(self.main_checkout), 'worktree', 'add', '--detach', str(path), 'HEAD')
        (path / 'note').write_text('synthetic scratch')
        return path / 'note'

    def test_t3_nested_layout_previews_and_removes(self):
        self.nested_t3_worktree(home=self.home)
        (self.scratch / 'other').write_text('synthetic scratch')
        for path in (self.scratch / 'note', self.scratch):
            with self.subTest(path=path.name):
                result = self.apply_with([self.entry(path, 'worktree-scratch')])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(path.exists())
        self.assertEqual((self.repo / 'tracked').read_text(), 'tracked')

    def test_t3_nested_layout_rechecks_which_checkout_holds_the_target(self):
        self.nested_t3_worktree(home=self.home)
        fake = self.repo.parent / '.git'
        self.assert_scratch_apply_refuses_after_change(self.scratch, lambda: fake.write_text('synthetic'))
        self.assertEqual((self.scratch / 'note').read_text(), 'synthetic scratch')

    def test_t3_nested_layout_refuses_its_own_levels(self):
        self.nested_t3_worktree()
        self.assert_scratch_refused(self.repo, 'path is a Git repository root')
        for path in (self.repo.parent, self.repo.parent.parent):
            with self.subTest(path=path.name):
                self.assert_scratch_refused(path, 'path is inside protected root ~/.t3')

    def test_t3_nested_layout_plain_folders_belong_to_no_checkout(self):
        self.nested_t3_worktree()
        missing = 'expected a readable linked worktree .git file'
        for name in ('t3-fixture/plain', 't3-other', 't3-other/linked'):
            with self.subTest(name=name):
                folder = self.repo.parent.parent / name
                folder.mkdir(parents=True, exist_ok=True)
                (folder / 'note').touch()
                self.assert_scratch_refused(folder / 'note', missing)

    def test_t3_layout_has_a_depth_limit(self):
        self.t3_scratch_worktree()
        root = self.scratch_home / '.t3/worktrees'
        deep = self.add_worktree(root / 'a/b/c/deep')
        self.assert_scratch_refused(deep, 'expected a readable linked worktree .git file')
        shallow = self.add_worktree(root / 'shallow')
        (shallow.parent / 'folder').mkdir()
        file = shallow.parent / 'folder/note'
        file.touch()
        self.assert_scratch_refused(file, 'a checkout directly in ~/.t3/worktrees')

    def test_t3_worktree_inside_a_worktree_is_not_judged_by_either(self):
        for number, make in enumerate((self.t3_scratch_worktree, self.nested_t3_worktree)):
            with self.subTest(make.__name__):
                home = self.home / f'case{number}'
                home.mkdir()
                make(home=home)
                # Both are registered and both commits are published: only the folder decides whose file this is.
                inner = self.add_worktree(self.repo / 'inner')
                self.assert_scratch_refused(inner, 'target belongs to a nested Git checkout')
                code, output, _ = self.scratch_preview(self.scratch)
                self.assertEqual(code, 0, output)

    def test_t3_nested_layout_refuses_fake_git_entries(self):
        self.nested_t3_worktree()
        level = self.repo.parent / '.git'
        pointer = (self.repo / '.git').read_bytes()
        missing = 'expected a readable linked worktree .git file'
        for label, make, why in (
                ('text', lambda: level.write_text('synthetic'), missing),
                ('a copied pointer', lambda: level.write_bytes(pointer), 'backlink does not match'),
                ('a symlink', lambda: level.symlink_to(self.repo / '.git'), missing),
                ('a broken symlink', lambda: level.symlink_to('gone'), missing)):
            with self.subTest('at the id level: ' + label):
                make()
                self.assert_scratch_refused(self.scratch, why)
                level.unlink()
        with self.subTest('at the id level: a folder'):
            level.mkdir()
            self.assert_scratch_refused(self.scratch, missing)
            level.rmdir()
        with self.subTest('at the checkout itself'):
            (self.repo / '.git').write_text('synthetic')
            self.assert_scratch_refused(self.scratch, missing)

    def test_t3_nested_layout_refuses_an_unreadable_level(self):
        self.nested_t3_worktree()
        for level in (self.repo.parent.parent, self.repo.parent, self.repo):
            with self.subTest(level=level.name):
                level.chmod(0)
                try:
                    self.assert_scratch_refused(self.scratch, 'filesystem error: PermissionError')
                    # The path walk refuses first. The checkout lookup must not pass over the level either.
                    with self.assertRaisesRegex(self.module.Refused, 'cannot read a .git entry'):
                        self.module.t3_scratch_checkout(self.scratch_home, self.scratch.relative_to(self.scratch_home))
                finally:
                    level.chmod(0o755)
        code, output, _ = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)

    def test_t3_nested_layout_refuses_a_symlinked_level(self):
        self.nested_t3_worktree()
        ids = self.repo.parent.parent
        (ids / 't3-alias').symlink_to(self.repo.parent, target_is_directory=True)
        (ids / 't3-real').mkdir()
        (ids / 't3-real/linked').symlink_to(self.repo, target_is_directory=True)
        for name in ('t3-alias', 't3-real'):
            with self.subTest(name=name):
                self.assert_scratch_refused(ids / name / 'linked/scratch/note',
                                            'path is a symlink or is reached through one')

    def test_t3_scratch_rechecks_registration_after_preview(self):
        self.t3_scratch_worktree()
        code, output, previews = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        plan = json.loads(next(previews.glob('*.json')).read_text())['entries'][0]
        (self.repo / '.git').write_text(f'gitdir: {self.main_checkout / ".git"}\n')
        with self.module.check_path(self.scratch, self.scratch_home, scratch=True) as bound:
            self.assertEqual(self.module.tree_identity(bound)[0], plan['tree_sha256'])
            with self.assertRaisesRegex(self.module.Refused, 'gitdir is outside main checkout worktree metadata'):
                self.module.recheck_worktree_scratch(bound, self.scratch_home, plan)

    def test_scratch_entry_and_size_caps(self):
        self.scratch_worktree()
        with mock.patch.object(self.module, 'MAX_SCRATCH_ENTRIES', 1, create=True):
            self.assert_scratch_refused(self.scratch, 'scratch entry limit')
        with mock.patch.object(self.module, 'MAX_SCRATCH_BYTES', 1, create=True):
            self.assert_scratch_refused(self.scratch, 'scratch size limit')

    def test_scratch_recheck_after_preview(self):
        self.scratch_worktree()
        code, output, previews = self.scratch_preview(self.scratch)
        self.assertEqual(code, 0, output)
        plan = json.loads(next(previews.glob('*.json')).read_text())['entries'][0]
        self.repo_git('add', 'scratch/note')
        with self.module.check_path(self.scratch, self.scratch_home, scratch=True) as bound:
            self.assertEqual(self.module.tree_identity(bound)[0], plan['tree_sha256'])
            with self.assertRaisesRegex(self.module.Refused, 'contains a tracked or staged path'):
                self.module.recheck_worktree_scratch(bound, self.scratch_home, plan)
        self.assertTrue((self.scratch / 'note').is_file())

    def assert_scratch_apply_refuses_after_change(self, path, change):
        manifest = [self.entry(path, 'worktree-scratch')]
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        change()
        result = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('tree or verdict changed since preview', result.stderr)
        self.assertEqual([row['verdict'] for row in self.receipts() if row['path']], ['ELIGIBLE', 'REFUSED'])

    def test_scratch_apply_directory_removes_only_the_target(self):
        self.t3_scratch_worktree(home=self.home)
        cache = self.scratch / '__pycache__'
        cache.mkdir()
        (cache / 'fixture.pyc').touch()
        sibling = self.repo / 'keep'
        sibling.write_text('sibling')
        outside = self.home / 'outside'
        outside.write_text('outside the worktree')
        os.link(outside, self.scratch / 'outside-link')
        os.link(outside, self.scratch / 'outside-link-copy')
        before = set(self.repo.iterdir())

        result = self.apply_with([self.entry(self.scratch, 'worktree-scratch')])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.scratch.exists())
        self.assertEqual(set(self.repo.iterdir()), before - {self.scratch})
        self.assertEqual(sibling.read_text(), 'sibling')
        self.assertEqual((self.repo / 'tracked').read_text(), 'tracked')
        self.assertEqual(outside.read_text(), 'outside the worktree')
        receipt = self.receipts()[-1]
        self.assertEqual((receipt['verdict'], receipt['path']), ('REMOVED', str(self.scratch)))

    def test_scratch_apply_file_removes_only_the_target(self):
        self.scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        sibling = self.scratch / 'keep'
        sibling.write_text('sibling')
        before = set(self.repo.iterdir())

        result = self.apply_with([self.entry(target, 'worktree-scratch')])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(self.scratch.iterdir()), {sibling})
        self.assertEqual(set(self.repo.iterdir()), before)
        self.assertEqual(sibling.read_text(), 'sibling')
        self.assertEqual((self.repo / 'tracked').read_text(), 'tracked')
        receipt = self.receipts()[-1]
        self.assertEqual((receipt['verdict'], receipt['path']), ('REMOVED', str(target)))

    def test_scratch_apply_refuses_replaced_file(self):
        self.scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        saved = self.scratch / 'saved'

        def replace():
            target.rename(saved)
            target.write_text('replacement')

        self.assert_scratch_apply_refuses_after_change(target, replace)
        self.assertEqual(saved.read_text(), 'synthetic scratch')
        self.assertEqual(target.read_text(), 'replacement')

    def test_scratch_apply_refuses_file_grown_in_place(self):
        self.scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        before = target.stat()

        def grow():
            with target.open('a') as file:
                file.write(' and more')

        self.assert_scratch_apply_refuses_after_change(target, grow)
        self.assertTrue(os.path.samestat(target.stat(), before))
        self.assertEqual(target.read_text(), 'synthetic scratch and more')

    def test_scratch_apply_refuses_new_directory_child(self):
        self.t3_scratch_worktree(home=self.home)
        new_file = self.scratch / 'new'
        self.assert_scratch_apply_refuses_after_change(self.scratch, lambda: new_file.write_text('new file'))
        self.assertEqual((self.scratch / 'note').read_text(), 'synthetic scratch')
        self.assertEqual(new_file.read_text(), 'new file')

    def test_scratch_apply_refuses_directory_swapped_for_symlink(self):
        self.t3_scratch_worktree(home=self.home)
        saved = self.repo / 'saved'
        outside = self.home / 'outside'
        outside.mkdir()
        (outside / 'keep').write_text('outside')

        def swap():
            self.scratch.rename(saved)
            self.scratch.symlink_to(outside, target_is_directory=True)

        self.assert_scratch_apply_refuses_after_change(self.scratch, swap)
        self.assertEqual(self.scratch.readlink(), outside)
        self.assertEqual((saved / 'note').read_text(), 'synthetic scratch')
        self.assertEqual((outside / 'keep').read_text(), 'outside')

    def test_scratch_apply_refuses_staged_file_after_preview(self):
        self.scratch_worktree(home=self.home)
        self.assert_scratch_apply_refuses_after_change(
            self.scratch, lambda: self.repo_git('add', 'scratch/note'))
        self.assertEqual((self.scratch / 'note').read_text(), 'synthetic scratch')
        self.assertEqual(self.repo_git('diff', '--cached', '--name-only'), b'scratch/note\n')

    def test_scratch_apply_refuses_write_after_final_file_recheck(self):
        self.scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        recheck = self.module.recheck_worktree_scratch

        def write_after_recheck(*args):
            ids = recheck(*args)
            with target.open('a') as file:
                file.write(' late write')
            return ids

        patch = mock.patch.object(self.module, 'recheck_worktree_scratch', write_after_recheck)
        result = self.apply_with([self.entry(target, 'worktree-scratch')], patches=[patch])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('file changed before unlink', result.stderr)
        self.assertEqual(target.read_text(), 'synthetic scratch late write')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_scratch_apply_refuses_child_write_after_final_recheck(self):
        self.t3_scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        before = target.stat()
        updated = 'x' * before.st_size
        recheck = self.module.recheck_worktree_scratch

        def write_after_recheck(*args):
            ids = recheck(*args)
            target.write_text(updated)
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            now = target.stat()
            self.assertEqual((now.st_ino, now.st_size, now.st_mtime_ns),
                             (before.st_ino, before.st_size, before.st_mtime_ns))
            return ids

        patch = mock.patch.object(self.module, 'recheck_worktree_scratch', write_after_recheck)
        result = self.apply_with([self.entry(self.scratch, 'worktree-scratch')], patches=[patch])

        self.assertTrue(target.exists(), 'late write was unlinked')
        self.assertEqual(target.read_text(), updated)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('tree changed during removal: note', result.stderr)

    def test_scratch_apply_refuses_changed_hard_link_after_first_unlink(self):
        self.t3_scratch_worktree(home=self.home)
        first, alias = self.scratch / 'note', self.scratch / 'twin'
        os.link(first, alias)
        original = alias.stat()
        updated = b'x' * original.st_size
        unlink = os.unlink

        def rewrite_after_unlink(name, *args, **kwargs):
            unlink(name, *args, **kwargs)
            if name == first.name and kwargs.get('dir_fd') is not None:
                alias.write_bytes(updated)
                os.utime(alias, ns=(original.st_atime_ns, original.st_mtime_ns))
                now = alias.stat()
                self.assertEqual((now.st_ino, now.st_size, now.st_mtime_ns, now.st_nlink),
                                 (original.st_ino, original.st_size, original.st_mtime_ns, 1))

        patch = mock.patch.object(os, 'unlink', rewrite_after_unlink)
        result = self.apply_with([self.entry(self.scratch, 'worktree-scratch')], patches=[patch])
        self.assertFalse(first.exists())
        self.assertTrue(alias.is_file(), 'rewritten hard link was unlinked')
        self.assertEqual(alias.read_bytes(), updated)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('tree changed during removal: twin', result.stderr)

    def test_scratch_apply_refuses_stage_after_apply_evaluation(self):
        self.t3_scratch_worktree(home=self.home)
        # Apply checks lsof in the all-entry evaluation and again before removing this entry.
        patch = self.unused_hook(2, lambda: self.repo_git('add', 'scratch/note'))
        result = self.apply_with([self.entry(self.scratch, 'worktree-scratch')], patches=[patch])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('contains a tracked or staged path', result.stderr)
        self.assertEqual((self.scratch / 'note').read_text(), 'synthetic scratch')
        self.assertEqual(self.repo_git('diff', '--cached', '--name-only'), b'scratch/note\n')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_scratch_apply_refuses_nested_write_during_removal_busy_check(self):
        self.t3_scratch_worktree(home=self.home)
        deep = self.scratch / 'sub' / 'deep'
        deep.parent.mkdir()
        deep.write_text('previewed bytes')

        def grow():
            with deep.open('a') as stream:
                stream.write(' plus a late write')

        patch = self.unused_hook(2, grow)
        result = self.apply_with([self.entry(self.scratch, 'worktree-scratch')], patches=[patch])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('worktree-scratch: tree changed right before deletion', result.stderr)
        self.assertEqual(deep.read_text(), 'previewed bytes plus a late write')
        self.assertEqual((self.scratch / 'note').read_text(), 'synthetic scratch')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_scratch_apply_refuses_symlinked_parent_after_final_git_check(self):
        self.scratch_worktree(home=self.home)
        target = self.scratch / 'note'
        moved = self.repo / 'moved'
        outside = self.home / 'outside'
        outside.mkdir()
        (outside / 'note').write_text('outside the worktree')
        scratch_git = self.module.scratch_git
        calls = 0

        def swap_after_git(*args):
            nonlocal calls
            proof = scratch_git(*args)
            calls += 1
            # After apply's all-entry scan, swap the parent between the final Git check and confirm_root.
            if calls == 2:
                self.scratch.rename(moved)
                self.scratch.symlink_to(outside, target_is_directory=True)
            return proof

        patch = mock.patch.object(self.module, 'scratch_git', swap_after_git)
        result = self.apply_with([self.entry(target, 'worktree-scratch')], patches=[patch])

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('path is a symlink or is reached through one', result.stderr)
        self.assertEqual(self.scratch.readlink(), outside)
        self.assertEqual((moved / 'note').read_text(), 'synthetic scratch')
        self.assertEqual((outside / 'note').read_text(), 'outside the worktree')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    # ------------------------------------------------------------ retired checkouts
    def fixture_git_env(self):
        return {'HOME': str(self.home), 'PATH': os.environ.get('PATH', os.defpath),
                'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ALLOW_PROTOCOL': 'file',
                # After a commit Git tidies up in the background; its lock file vanishes while a check reads .git.
                'GIT_CONFIG_COUNT': '2', 'GIT_CONFIG_KEY_0': 'maintenance.auto', 'GIT_CONFIG_VALUE_0': 'false',
                # Require a fixture identity even on hosts where Git can guess one.
                'GIT_CONFIG_KEY_1': 'user.useConfigOnly', 'GIT_CONFIG_VALUE_1': 'true',
                'LC_ALL': 'C'}

    def repo_git(self, *args):
        result = subprocess.run(['git', *args], cwd=self.repo, capture_output=True, env=self.fixture_git_env())
        self.assertEqual(result.returncode, 0)
        return result.stdout

    def released_clone(self, *, manifest=True):
        self.peer = self.home / 'Gits/sample'
        self.repo = self.peer
        self.repo.mkdir(parents=True)
        self.repo_git('init', '-b', 'main', '--template=')
        (self.repo / 'file').write_text('first\n')
        (self.repo / '.gitignore').write_text('dist/\nnode_modules/\nnotes/\n')
        if manifest:
            (self.repo / 'package.json').write_text('{}')
        self.repo_git('add', '.')
        self.repo_git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-m', 'first')
        self.remote = self.base / 'remote.git'
        self.repo_git('clone', '--bare', '.', str(self.remote))
        self.origin = 'https://github.com/Fixture/sample.git'
        self.repo_git('remote', 'add', 'origin', self.origin)
        target = self.home / 'Gits/sample-worktrees/finished'
        self.repo_git('clone', '--no-local', '--template=', str(self.remote), str(target))
        self.repo = target
        self.repo_git('remote', 'set-url', 'origin', self.origin)
        self.repo_git('config', 'user.name', 'Fixture')
        self.repo_git('config', 'user.email', 'fixture@example.org')
        self.tracked = self.repo / 'file'
        self.tip = self.repo_git('rev-parse', 'HEAD').strip().decode()
        # The CLI fixture lists real bare refs one per page. No Git network transport is available.
        self.stub('git', f'GIT_ALLOW_PROTOCOL=file exec "{shutil.which("git")}" "$@"')
        self.stub('gh', f'''
test "$1 $2 $3 $4" = "api graphql --hostname github.com" || exit 2
test "$8" = owner=Fixture && test "${{10}}" = name=sample || exit 3
git -C "{self.remote}" for-each-ref --format="%(refname) %(objectname)" > "{self.base}/refs" || exit 1
exec python3 -c '
import json, sys
prefix = sys.argv[1].removeprefix("prefix=")
assert prefix in ("refs/heads/", "refs/tags/")
start = int(sys.argv[2].removeprefix("after=") or "0")
nodes = [dict(name=ref[len(prefix):], target=dict(oid=oid)) for ref, oid in
         (line.split() for line in sys.stdin) if ref.startswith(prefix)]
page = dict(totalCount=len(nodes), nodes=nodes[start:start+1],
            pageInfo=dict(hasNextPage=start+1 < len(nodes), endCursor=str(start+1)))
print(json.dumps(dict(data=dict(repository=dict(nameWithOwner="Fixture/sample", refs=page)))))
' "${{12}}" "${{14}}" < "{self.base}/refs"
''')
        return self.entry(self.repo, 'released-clone', authority='Fixture decision: "Release the finished clone."')

    def review_clone(self, *, build='.build.noindex', saved=False, reference=False):
        entry = self.saved_clone() if saved else self.released_clone()
        self.exclude = self.peer / '.git/info/exclude'
        self.exclude.parent.mkdir(exist_ok=True)
        if build:
            self.exclude.write_text(f'/{build}/\n')
            target = self.peer / build / 'run/finished'
            args = ('--reference', str(self.peer), '--no-local') if reference else ('--shared',)
            self.repo_git('clone', '--template=', *args, str(self.peer), str(target))
            self.repo = target
            self.repo_git('config', 'user.name', 'Fixture')
            self.repo_git('config', 'user.email', 'fixture@example.org')
        else:
            target = self.home / '.t3/worktrees/sample/finished'
            target.parent.mkdir(parents=True)
            self.repo = self.repo.rename(target)
            self.repo_git('remote', 'remove', 'origin')
        self.tracked = target / 'file'
        self.alternate = target / '.git/objects/info/alternates'
        return dict(entry, path=str(target), kind='review-clone', kept=str(self.peer))

    def test_review_clone_shared(self):
        entry = self.review_clone()
        # An unrelated unpublished commit in the lending store does not belong to the clone.
        self.repo_git('-C', str(self.peer), '-c', 'user.name=Fixture', '-c', 'user.email=f@example.org',
                      'commit', '--allow-empty', '-m', 'keeper only')
        self.put_tree(self.repo, {'dist/output': 'generated'})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.repo.exists())
        self.assertEqual((self.peer / 'file').read_text(), 'first\n')
        self.assertEqual([r['verdict'] for r in self.receipts()], ['ELIGIBLE', 'STARTED', 'REMOVED'])
        for row in self.receipts():
            self.assertEqual(row['authority_checked'], 'quotation-present')
            self.assertEqual(row['origin'], self.origin)
            self.assertEqual(row['kept'], str(self.peer))
            self.assertEqual(row['head'], self.tip)
            self.assertEqual(row.get('unreferenced_in_keeper'), 0)

    def test_review_clone_reference_saved(self):
        entry = self.review_clone(build='.build', reference=True, saved=True)
        files = {'file': 'edit', 'logs/note': 'keep'}
        self.put_tree(self.repo, files)
        self.put_tree(self.saved, dict(files, file='different'))
        self.assert_refused(entry, 'saved copy differs (file)')
        self.put_tree(self.saved, files)
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receipts()[-1]['saved_files'], sorted(files))
        self.assertEqual((self.saved / 'file').read_text(), 'edit')

    def test_review_clone_t3_link(self):
        entry = self.review_clone(build=None)
        outside = self.home / 'tools'
        self.put_tree(outside, {'keep': 'external'})
        link = self.repo / '.venv'
        link.symlink_to(outside)
        self.assert_refused(entry, 'untracked or changed file (.venv)')
        (self.repo / '.git/info').mkdir(exist_ok=True)
        (self.repo / '.git/info/exclude').write_text('.venv\nother\nvenv\n')
        other = self.repo / 'other'
        other.symlink_to(outside)
        self.assert_refused(entry, 'unknown ignored path (other)')
        other.unlink()
        (self.repo / 'venv').symlink_to(self.home / 'absent')
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.repo.exists())
        self.assertEqual((outside / 'keep').read_text(), 'external')
        self.assertEqual(self.receipts()[-1].get('unlinked_links'), ['.venv', 'venv'])

    def test_review_clone_place(self):
        entry = self.review_clone()
        self.assert_refused(dict(entry, authority='finished'), 'quote the owner')
        self.assert_refused(dict(entry, path=str(self.home / 'Gits/other-worktrees/finished')), 'below')
        for rel in ('.t3/worktrees/sample', '.t3/worktrees/other/finished', '.t3/worktrees/sample/run/finished',
                    '.t3/worktrees/sample/run/.build/finished', '.ssh/.build/run/finished'):
            self.assert_refused(dict(entry, path=str(self.home / rel)), 'protected root')
        self.exclude.write_text('/.build.noindex/run/\n')
        self.assert_refused(entry, 'ignore')
        self.exclude.write_text('/.build.noindex/\n')
        self.repo_git('init', '--template=', str(self.repo.parent))
        self.assert_refused(entry, 'below')

    def test_review_clone_sibling(self):
        row = self.released_clone()
        review = dict(row, kind='review-clone', kept=str(self.peer))
        self.assert_refused(review, 'released-clone')
        self.repo_git('remote', 'set-url', 'origin', str(self.peer))
        self.assert_refused(row, 'GitHub')
        self.eligible(review)
        self.repo_git('remote', 'remove', 'origin')
        self.eligible(review)
        self.tracked.write_text('stash')
        self.repo_git('stash', 'push')
        self.assert_refused(review, 'stash')
        bundle = str(self.home / 'saved.bundle')
        self.repo_git('bundle', 'create', bundle, '--all')
        self.repo_git('remote', 'add', 'origin', bundle)
        self.assert_refused(review, 'stash')
        review.update(bundles=[bundle])
        self.assertEqual(self.apply_with([review]).returncode, 0)
        self.assertTrue(Path(bundle).is_file())

    def test_review_clone_sibling_origin(self):
        row = dict(self.released_clone(), kind='review-clone', kept=str(self.peer))
        bundle = self.home / 'trial.bundle'
        bundle.write_text('plain')
        self.repo_git('remote', 'set-url', 'origin', str(bundle))
        self.eligible(row)
        bundle.unlink()
        self.repo_git('bundle', 'create', str(bundle), '--all')
        self.eligible(row)
        alias = self.home / 'alias.bundle'
        alias.symlink_to(bundle)
        self.repo_git('remote', 'set-url', 'origin', str(alias))
        self.eligible(row)
        self.assert_refused(dict(row, bundles=[str(alias)]), 'without symlinks')

    def test_review_clone_tracked_by_parent(self):
        entry = self.review_clone()
        rel = self.repo.relative_to(self.peer).as_posix()
        self.repo_git('-C', str(self.peer), 'update-index', '--add', '--cacheinfo', f'160000,{self.tip},{rel}')
        self.assert_refused(entry, 'tracks content')

    def test_review_clone_git_directory(self):
        entry = self.review_clone(build=None)
        meta = self.repo / '.git'
        actual = meta.rename(self.base / 'metadata')
        meta.write_text(f'gitdir: {actual}\n')
        self.assert_refused(entry, '.git must be a directory')
        meta.unlink()
        actual.rename(meta)
        (meta / 'HEAD').rename(self.base / 'head')
        self.assert_refused(entry, 'git rev-parse')

    def test_review_clone_keeper(self):
        entry = self.review_clone(build=None)
        self.assert_refused(dict(entry, kept=str(self.repo)), 'Gits/<repo>')
        self.assert_refused(dict(entry, kept=str(self.peer / 'nested')), 'Gits/<repo>')
        self.repo_git('-C', str(self.peer), 'config', '--add', 'remote.origin.url', self.origin)
        self.assert_refused(entry, 'one origin URL')
        self.repo_git('-C', str(self.peer), 'config', '--replace-all', 'remote.origin.url', str(self.remote))
        self.assert_refused(entry, 'invalid raw GitHub remote')

    def test_review_clone_origin(self):
        entry = self.review_clone()
        for url in ('https://github.com/Another/sample.git', '../other/sample', 'file:///sample'):
            self.repo_git('remote', 'set-url', 'origin', url)
            self.assert_refused(entry, 'origin')
        self.repo_git('remote', 'set-url', 'origin', 'ssh://git@github.com/fixture/SAMPLE.git')
        self.eligible(entry)
        self.repo_git('config', '--add', 'remote.origin.url', self.origin)
        self.assert_refused(entry, 'one origin URL')

    def test_review_clone_other_origin_push(self):
        entry = self.review_clone()
        self.repo_git('config', 'remote.origin.pushurl', 'git@github.com:Another/sample.git')
        self.assert_refused(entry, 'origin')

    def test_review_clone_keeper_only_head(self):
        entry = self.review_clone()
        # The clone can see this commit via the alternate, but the server cannot.
        self.repo_git('-C', str(self.peer), '-c', 'user.name=Fixture', '-c', 'user.email=f@example.org',
                      'commit', '--allow-empty', '-m', 'trial')
        oid = self.repo_git('-C', str(self.peer), 'rev-parse', 'HEAD').decode().strip()
        self.repo_git('checkout', '--detach', oid)
        self.eligible(entry)
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 1)
        self.repo_git('-C', str(self.peer), 'update-ref', 'refs/heads/main', self.tip)
        self.assert_refused(dict(entry, reflog_only=1), 'HEAD is not proven')

    def test_review_clone_invalid_target(self):
        entry = self.review_clone(build=None)
        build = self.peer / 'dist'
        build.mkdir()
        bundle = str(build / 'history.bundle')
        self.repo_git('bundle', 'create', bundle, '--all')
        entry.update(bundles=[bundle])
        for path in (self.peer, self.peer.parent, build):
            other = self.entry(path, 'cache', unknown=True)
            result = self.run_tool([entry, other])
            self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
            self.assertIn('manifest target', result.stdout)

    def test_review_clone_final_keeper(self):
        entry = self.review_clone(build=None)

        def change_origin():
            self.repo_git('-C', str(self.peer), 'remote', 'set-url', 'origin', 'git@github.com:Other/sample.git')

        result = self.apply_with([entry], patches=[self.unused_hook(3, change_origin)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('different origin', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_review_clone_unreadable_metadata(self):
        entry = self.review_clone()
        original = self.module.check_checkout_config

        def unreadable(repo, **kwargs):
            if repo == self.repo:
                raise PermissionError('unreadable clone config')
            return original(repo, **kwargs)

        with mock.patch.object(self.module, 'check_checkout_config', unreadable):
            self.assert_refused(entry, 'PermissionError')

    def test_review_clone_alternates(self):
        entry = self.review_clone()
        for line in (str(self.remote / 'objects'), '"unresolved"', str(self.peer / '.git')):
            self.alternate.write_text(f'{self.peer}/.git/objects\n{line}\n')
            self.assert_refused(entry, 'alternate')
        self.alternate.write_text(os.path.relpath(self.peer / '.git/objects', self.alternate.parent.parent) + '\n')
        self.eligible(entry)
        (self.peer / '.git/objects/info/alternates').write_text(str(self.remote / 'objects') + '\n')
        self.assert_refused(entry, 'alternate')

    def test_review_clone_borrower(self):
        entry = self.review_clone(build=None)
        other = self.peer / '.build.noindex/run/borrower'
        self.repo_git('clone', '--shared', '.', str(other))
        self.assert_refused(entry, 'borrows this clone')

    def test_review_clone_nested_build_borrower(self):
        entry = self.review_clone()
        host = self.repo.parent / 'host'
        self.repo_git('clone', str(self.peer), str(host))
        self.repo_git('clone', '--shared', '.', str(host / '.build/deep'))
        self.assert_refused(entry, 'borrows this clone')

    def t3_build_borrower(self):
        worktree = self.home / '.t3/worktrees/sample/w1'
        self.repo_git('-C', str(self.peer), 'worktree', 'add', '--detach', str(worktree))
        self.repo_git('clone', '--shared', '.', str(worktree / '.build.noindex/borrower'))

    def test_review_clone_t3_build_borrower(self):
        entry = self.review_clone()
        self.t3_build_borrower()
        self.assert_refused(entry, 'borrows this clone')

    def check_other_enclosing_clone(self, host):
        entry = self.review_clone()
        self.repo_git('clone', str(self.peer), str(host))
        (host / '.git/info/exclude').write_text('/.build.noindex/\n')
        run = host / '.build.noindex/run'
        run.mkdir(parents=True)
        self.repo = self.repo.rename(run / 'finished')
        self.repo_git('clone', '--shared', '.', str(run / 'borrower'))
        self.assert_refused(dict(entry, path=str(self.repo)), 'nearest checkout must be the keeper')

    def test_review_clone_other_checkout(self):
        self.check_other_enclosing_clone(self.home / 'Gits/other')

    def test_review_clone_outside_gits(self):
        self.check_other_enclosing_clone(self.home / 'Projects/other')

    def test_review_clone_inside_another_clone(self):
        self.check_other_enclosing_clone(self.home / 'Gits/sample/.build.noindex/run/outer')

    def test_review_clone_final_borrower(self):
        entry = self.review_clone()
        lookup = self.module.origin_refs

        def add_borrower(slug):
            refs = lookup(slug)
            if self.receipts()[-1]['verdict'] == 'STARTED':
                self.put_tree(self.repo.parent, {'other/.git/objects/info/alternates': str(self.repo / '.git/objects')})
            return refs

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'origin_refs', add_borrower)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('borrows this clone', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_review_clone_reflog(self):
        entry = self.review_clone()
        self.new_tip()
        self.repo_git('reset', '--hard', self.tip)
        self.assert_refused(entry, '1 reflog-only')
        self.assert_refused(dict(entry, reflog_only=2), 'expected reflog_only=1')
        self.eligible(dict(entry, reflog_only=1))
        self.repo_git('reflog', 'expire', '--expire=all', '--all')
        self.assert_refused(entry, 'outside the reflogs')

    def test_review_clone_reflog_in_keeper(self):
        entry = self.review_clone()
        self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        self.repo_git('reset', '--hard', self.tip)
        self.eligible(entry)
        self.repo_git('-C', str(self.peer), 'update-ref', '-d', 'refs/heads/trial')
        self.assert_refused(entry, 'expected reflog_only=1')
        self.eligible(dict(entry, reflog_only=1))

    def test_review_clone_unreferenced_in_keeper(self):
        entry = self.review_clone()
        self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        self.repo_git('-C', str(self.peer), 'update-ref', '-d', 'refs/heads/trial')
        self.repo_git('reset', '--hard', self.tip)
        self.repo_git('reflog', 'expire', '--expire=all', '--all')
        preview = self.eligible(entry)
        self.assertIn('unreferenced_in_keeper=1', preview.stdout)
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 0, result.stderr)
        for row in self.receipts():
            self.assertEqual(row['unreferenced_in_keeper'], 1)

    def test_review_clone_stash(self):
        entry = self.review_clone()
        for text in ('older', 'newer'):
            self.tracked.write_text(text)
            self.repo_git('stash', 'push')
        self.assert_refused(entry, 'refs/stash is not proven')
        self.repo_git('push', str(self.remote), 'refs/stash:refs/heads/saved')
        self.assert_refused(dict(entry, reflog_only=2), 'stash@{1} is not proven')

    def test_review_clone_merge_bundle(self):
        entry = self.review_clone()
        self.repo_git('checkout', '-b', 'topic')
        self.new_tip()
        self.repo_git('checkout', 'main')
        self.repo_git('merge', '--no-ff', '-m', 'trial', 'topic')
        self.assert_refused(dict(entry, reflog_only=2), 'not proven')
        partial, full = (str(self.home / name) for name in ('topic.bundle', 'all.bundle'))
        self.repo_git('bundle', 'create', partial, 'topic')
        self.assert_refused(dict(entry, bundles=[partial]), 'not proven')
        self.repo_git('bundle', 'create', full, '--all')
        entry.update(bundles=[full])
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receipts()[-1]['bundles'], [full])
        self.assertTrue(Path(full).is_file())

    def test_review_clone_bundle_checks(self):
        entry = self.review_clone(build=None)
        self.assert_refused(dict(entry, bundles=['relative']), 'absolute')
        invalid = self.home / 'invalid.bundle'
        invalid.write_bytes(b'invalid')
        self.assert_refused(dict(entry, bundles=[str(invalid)]), 'bundle verify')
        self.repo_git('checkout', '--detach')
        self.new_tip()
        self.assert_refused(entry, 'HEAD is not proven')
        bundle = str(self.home / 'saved.bundle')
        self.repo_git('bundle', 'create', bundle, 'HEAD')
        entry.update(bundles=[bundle])
        self.stub('gh', 'exit 1')
        self.assert_refused(entry, 'No answer from GitHub')

    def test_review_clone_proof_conflicts(self):
        entry = self.review_clone(build=None)
        build = self.peer / 'dist'
        build.mkdir()
        bundle = str(build / 'history.bundle')
        self.repo_git('bundle', 'create', bundle, '--all')
        for path, proof in ((build, 'archive'), (self.peer, 'kept')):
            row = dict(entry, bundles=[bundle]) if path == build else entry
            other = self.entry(build) if path == build else self.entry(
                path, 'release-asset-copy', release={'repo': 'Fixture/sample', 'tag': 'v1'})
            result = self.run_tool([row, other])
            self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
            self.assertIn('manifest conflict', result.stdout)
            self.assertIn(proof, result.stdout)

    def test_review_clone_final_bundle(self):
        entry = self.review_clone()
        self.new_tip()
        bundle = self.home / 'history.bundle'
        self.repo_git('bundle', 'create', str(bundle), '--all')
        entry.update(bundles=[str(bundle)])
        result = self.apply_with([entry], patches=[self.unused_hook(3, bundle.unlink)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_review_clone_files(self):
        entry = self.review_clone()
        for rel, reason in [('new', 'untracked or changed'), ('dist/state.db', 'state.db'),
                            ('notes/only', 'unknown ignored')]:
            self.put_tree(self.repo, {rel: 'loose'})
            self.assert_refused(entry, reason)
            (self.repo / rel).unlink()
        (self.repo / 'notes').rmdir()
        self.tracked.write_text('edit')
        self.assert_refused(entry, 'untracked or changed file (file)')
        self.repo_git('add', 'file')
        self.assert_refused(entry, 'staged changes')

    def test_review_clone_preview_change(self):
        entry = self.review_clone()
        preview = self.preview_id(self.eligible(entry))
        self.tracked.write_text('changed after preview')
        result = self.run_tool([entry], '--apply', '--preview', preview)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('file (file)', result.stderr)
        self.assertEqual(self.tracked.read_text(), 'changed after preview')

    def test_review_clone_final_place(self):
        entry = self.review_clone()
        result = self.apply_with([entry], patches=[self.unused_hook(3, lambda: self.exclude.write_text(''))])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('ignore', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_review_clone_busy_and_warning(self):
        entry = self.review_clone()
        preview = self.preview_id(self.eligible(entry))
        with self.receipts_path().open('a+') as log:
            self.module.Receipts.write(log, dict(self.receipts()[-1], mode='apply', verdict='STARTED'))
        self.processes.append((7, str(self.tracked)))
        result = self.assert_refused(entry, 'process 7 runs')
        self.assertIn(f'unfinished removal from preview {preview}', result.stdout)
        self.processes.pop()
        self.stub('lsof', 'echo busy; exit 0')
        self.assert_refused(entry, 'busy: a process')

    def test_clone_interrupted_receipt(self):
        entry = self.released_clone()
        preview = self.preview_id(self.run_tool([entry]))
        synced = []
        fsync, unlink = os.fsync, os.unlink

        def record(fd):
            fsync(fd)
            if os.path.samestat(os.fstat(fd), self.receipts_path().stat()):
                synced.append(self.receipts()[-1])

        def power_loss(name, **kwargs):
            unlink(name, **kwargs)
            if 'dir_fd' in kwargs:
                raise SystemExit(99)  # no chance to write FAILED

        result = self.run_tool([entry], '--apply', '--preview', preview, patches=[
            mock.patch.object(os, 'fsync', record), mock.patch.object(os, 'unlink', power_loss)])
        self.assertEqual(result.returncode, 99, result.stderr)
        self.assertEqual([r['verdict'] for r in synced], ['STARTED'])
        self.assertEqual(synced[0]['preview'], preview)
        self.assertEqual(synced[0]['path'], str(self.repo))
        again = self.run_tool([entry])
        self.assertIn('unfinished removal', again.stdout)
        self.assertIn(preview, again.stdout)
        self.assertIn('unfinished removal', self.receipts()[-1]['why'])

    def test_receipt_clone_warning(self):
        entry = self.released_clone()
        preview = self.preview_id(self.run_tool([entry]))
        with self.receipts_path().open('a+') as log:
            self.module.Receipts.write(log, dict(self.receipts()[-1], mode='apply', verdict='STARTED'))
        self.tracked.write_text('changed')
        warning = self.run_tool([entry])
        self.assertEqual(warning.returncode, 1, warning.stdout)
        self.assertIn(f'unfinished removal from preview {preview}', warning.stdout)
        self.assertIn('by hand', warning.stdout)
        self.assertIn('successful removal of this path by this tool clears', warning.stdout)
        self.tracked.write_text('first\n')
        self.assertEqual(self.apply_with([entry]).returncode, 0)
        self.assertNotIn('unfinished removal', self.run_tool([entry]).stdout)

    def test_clone_start_write_failure(self):
        entry = self.released_clone()
        preview = self.preview_id(self.run_tool([entry]))
        with mock.patch.object(os, 'fsync', side_effect=OSError('fixture disk full')):
            result = self.run_tool([entry], '--apply', '--preview', preview)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fixture disk full', result.stderr)
        self.assertTrue(self.tracked.exists())
        self.assertEqual(self.tracked.read_text(), 'first\n')
        self.assertEqual(self.repo_git('rev-parse', 'HEAD').strip().decode(), self.tip)

    def double_interrupt_after_unlink(self, entry):
        unlink, stat = os.unlink, os.stat
        removed, checked = [], []

        def interrupt_unlink(name, **kwargs):
            unlink(name, **kwargs)
            if 'dir_fd' in kwargs:
                removed.append((name, kwargs['dir_fd']))
                raise KeyboardInterrupt

        def interrupt_check(name, *args, **kwargs):
            if removed and (name, kwargs.get('dir_fd')) == removed[0]:
                checked.append(name)
                raise KeyboardInterrupt
            return stat(name, *args, **kwargs)

        result = self.apply_with([entry], patches=[mock.patch.object(os, 'unlink', interrupt_unlink),
                                                   mock.patch.object(os, 'stat', interrupt_check)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(len(removed), 1)
        self.assertEqual(checked, [removed[0][0]])
        start, end = self.receipts()[-2:]
        self.assertEqual([start['verdict'], end['verdict']], ['STARTED', 'FAILED'])
        self.assertEqual(end['preview'], start['preview'])
        self.assertNotIn('nothing removed', end['why'])
        self.assertIn('may have been removed', end['why'])
        again = self.run_tool([entry])
        self.assertIn(f"unfinished removal from preview {start['preview']}", again.stdout)
        return again

    def test_receipt_clone_double_interrupt(self):
        self.double_interrupt_after_unlink(self.released_clone())
        self.assertEqual(self.tracked.read_text(), 'first\n')

    def test_receipt_store_double_interrupt_keeps_database_checks(self):
        again = self.double_interrupt_after_unlink(self.store_copy())
        self.assertFalse(self.db.exists())
        self.assertEqual(again.returncode, 1, again.stdout)
        self.assertIn('no regular *.db file to compare', again.stdout)
        self.assertIsNone(self.receipts()[-1]['retry_of'])

    def test_receipt_clone_check_interrupt(self):
        entry = self.released_clone()
        for stop in (KeyboardInterrupt(), SystemExit(99)):
            with self.subTest(stop=type(stop).__name__):
                with contextlib.suppress(KeyboardInterrupt):
                    self.apply_with([entry], patches=[mock.patch.object(
                        self.module, 'check_clone_borrowers', side_effect=stop)])
                start, end = self.receipts()[-2:]
                self.assertEqual([start['verdict'], end['verdict']], ['STARTED', 'FAILED'])
                self.assertEqual(end['preview'], start['preview'])
                self.assertIn('nothing removed', end['why'])
                self.assertEqual(self.tracked.read_text(), 'first\n')
                self.assertNotIn('unfinished removal', self.run_tool([entry]).stdout)

    def test_receipt_store_check_interrupt(self):
        entry = self.store_copy()

        def stop():
            raise SystemExit(99)

        self.apply_with([entry], patches=[self.unused_hook(2, stop)])
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')
        self.assertFalse(self.receipts()[-1]['during_removal'])
        self.assertIn('nothing removed', self.receipts()[-1]['why'])
        self.assertTrue(self.db.exists())
        self.assertNotIn('unfinished removal', self.run_tool([entry]).stdout)

    def test_clone_released(self):
        entry = dict(self.released_clone(), release_tags=['ready'])
        self.repo_git('branch', 'topic/ready')
        self.repo_git('tag', '-a', 'ready', '-m', 'tag')
        self.repo_git('checkout', '--detach')
        self.put_tree(self.repo, {'node_modules/pkg/index.js': 'export {}', 'dist/result': 'ok'})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.repo.exists())
        self.assertEqual(list(self.repo.parent.iterdir()), [])
        self.assertEqual((self.peer / 'file').read_text(), 'first\n')
        preview, started, applied = self.receipts()
        self.assertEqual(started['verdict'], 'STARTED')
        self.assertEqual(applied['verdict'], 'REMOVED')
        self.assertGreater(applied['bytes'], 0)
        self.assertEqual(applied['bytes'], preview['bytes'])
        for row in (preview, started, applied):
            self.assertEqual(row['origin'], self.origin)
            self.assertEqual(row['head'], self.tip)
            self.assertEqual(row['branches'], {'main': self.tip, 'topic/ready': self.tip})
            self.assertEqual(row['reflog_only'], 0)
            self.assertEqual(row['authority'], entry['authority'])
            self.assertEqual(row['authority_checked'], 'quotation-present')

    def test_clone_many_tags(self):
        entry = self.released_clone()
        names = [f'trial-{index:02d}' for index in range(21)]
        tags = self.repo / '.git/refs/tags'
        self.put_tree(tags, {name: self.tip + '\n' for name in reversed(names[:20])})
        small = self.run_tool([entry])
        self.assertIn('tags=' + json.dumps(dict.fromkeys(names[:20], self.tip)), small.stdout)
        (tags / names[-1]).write_text(self.tip + '\n')
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = self.receipts_path().parent / 'previews' / f'{self.preview_id(result)}.json'
        for key in ('tags', 'tags_not_on_origin'):
            self.assertIn(f'{key}=21 (first 20: {json.dumps(names[:20])})', result.stdout)
            self.assertEqual(self.receipts()[-1][key], dict.fromkeys(names, self.tip))
            self.assertEqual(json.loads(saved.read_text())['entries'][0][key], dict.fromkeys(names, self.tip))
        self.assertNotIn(names[-1], result.stdout)

    def test_clone_loss_report(self):
        entry = self.released_clone()
        self.repo_git('tag', 'local')
        self.repo_git('tag', '-a', 'kept', '-m', 'upstream')
        self.repo_git('push', str(self.remote), 'refs/tags/kept')
        tag = self.repo_git('rev-parse', 'kept').decode().strip()
        self.put_tree(self.repo, {'.git/hooks/custom': 'only the name', '.git/hooks/basic.sample': 'example'})
        self.tracked.write_text('dropped from index')
        self.repo_git('add', 'file')
        self.repo_git('restore', '--source=HEAD', '--staged', '--worktree', 'file')
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row = self.receipts()[-1]
        for key, expected in dict(tags={'kept': tag, 'local': self.tip}, tags_not_on_origin={'local': self.tip},
                                  hooks=['custom'], unpublished_noncommits=1).items():
            self.assertEqual(row[key], expected)
            self.assertIn(f'{key}={json.dumps(expected, sort_keys=True)}', result.stdout)
        self.assertNotIn('only the name', result.stdout + json.dumps(row))

    def test_clone_release_tags(self):
        entry = self.released_clone()
        self.repo_git('tag', '-a', 'note', '-m', 'local message')
        self.repo_git('push', str(self.remote), 'HEAD:refs/tags/note')
        oid = self.repo_git('rev-parse', 'note').decode().strip()
        self.assert_refused(dict(entry, release_tags='note'), 'list of tag names')
        result = self.assert_refused(dict(entry, release_tags=['other']), 'annotated tag note')
        self.assertIn(oid, result.stdout)
        self.assertEqual(self.receipts()[-1]['tags_not_on_origin'], {'note': oid})
        result = self.run_tool([dict(entry, release_tags=['note'])])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.receipts()[-1]['unpublished_noncommits'], 1)

    def test_clone_path_and_release(self):
        entry = self.released_clone()
        for target in (self.peer, self.repo / 'deep', self.home / 'other/sample-worktrees/x',
                       self.home / 'Gits/other/x', self.home / 'Gits/..-worktrees/x'):
            self.assert_refused(dict(entry, path=str(target)), 'expected Gits/')
        self.assert_refused(dict(entry, authority='no quoted release'), 'quote the owner')
        self.assert_refused(dict(entry, reflog_only=True), 'non-negative integer')
        alias = self.repo.with_name('alias')
        alias.symlink_to(self.repo)
        self.assert_refused(dict(entry, path=str(alias)), 'symlink')

    def test_clone_git_directory(self):
        entry = self.released_clone()
        gitdir = self.repo / '.git'
        actual = self.base / 'metadata'
        gitdir.rename(actual)
        gitdir.symlink_to(actual)
        self.assert_refused(entry, '.git must be a directory')
        gitdir.unlink()
        gitdir.write_text(f'gitdir: {actual}\n')
        self.assert_refused(entry, '.git must be a directory')

    def test_clone_peer(self):
        entry = self.released_clone()
        self.repo_git('-C', str(self.peer), 'remote', 'set-url', 'origin', 'https://github.com/Fixture/other.git')
        self.assert_refused(entry, 'different origin')

    def test_clone_peer_origin_case(self):
        entry = self.released_clone()
        self.repo_git('-C', str(self.peer), 'remote', 'set-url', 'origin', 'git@github.com:fixture/Sample.git')
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receipts()[-1]['origin'], self.origin)
        self.assertTrue(self.peer.is_dir())
        self.assertFalse(self.repo.exists())

    def clone_pair(self):
        first = self.released_clone()
        sibling = self.repo.with_name('another')
        self.repo_git('clone', '--no-local', '--template=', str(self.remote), str(sibling))
        self.repo_git('-C', str(sibling), 'remote', 'set-url', 'origin', self.origin)
        second = dict(first, path=str(sibling), authority='Fixture decision: "Release the other clone."')
        left, right = [folder / 'node_modules/pkg/index.js' for folder in (self.repo, sibling)]
        for path in (left, right):
            path.parent.mkdir(parents=True)
        left.write_text('export {}')
        return [first, second], left, right

    def test_clone_shared_install_conflict(self):
        entries, left, right = self.clone_pair()
        os.link(left, right)
        preview = self.run_tool(entries)
        applied = self.run_tool(entries, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(self.verdicts(preview), ['REFUSED', 'REFUSED'],
                         preview.stdout + applied.stdout + applied.stderr)
        self.assertEqual(preview.stdout.count('manifest conflict'), 2)
        self.assertIn('hard link', preview.stdout)
        self.assertEqual(applied.returncode, 1, applied.stderr)
        self.assertEqual(applied.stdout.count('SKIPPED'), 2, applied.stdout + applied.stderr)
        self.assertTrue(left.samefile(right))
        self.assertFalse(any(row['verdict'] == 'STARTED' for row in self.receipts()))

    def test_clone_independent_installs(self):
        entries, left, right = self.clone_pair()
        right.write_bytes(left.read_bytes())
        os.link(left, left.with_name('alias.js'))
        result = self.apply_with(entries)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(left.exists() or right.exists())
        self.assertTrue(self.peer.is_dir())

    def test_clone_peer_missing(self):
        entry = self.released_clone()
        self.peer.rename(self.base / 'other')
        self.assert_refused(entry, 'path does not exist')
        self.peer.symlink_to(self.repo)
        self.assert_refused(entry, 'symlink')

    def test_clone_alternates(self):
        entry = self.released_clone()
        (self.repo / '.git/objects/info/alternates').write_text('')
        self.assert_refused(entry, 'shared object store')

    def test_clone_hook_link_report(self):
        entry = self.released_clone()
        hook = self.repo / '.git/hooks/pre-commit'
        hook.parent.mkdir(exist_ok=True)
        target = '../missing-hook'
        hook.symlink_to(target)
        result = self.assert_refused(entry, 'link in Git metadata (.git/hooks/pre-commit)')
        self.assertIn(target, result.stdout)
        self.assertIn(target, self.receipts()[-1]['why'])
        self.assertTrue(hook.is_symlink())

    def test_clone_metadata_link(self):
        entry = self.released_clone()
        (self.repo / '.git/objects/info/link').symlink_to(self.tracked)
        self.assert_refused(entry, 'link in Git metadata (.git/objects/info/link)')

    def test_clone_metadata_names(self):
        entry = self.released_clone()
        for name in ('clip.wav', 'session.txt'):
            path = self.repo / '.git/objects/info' / name
            path.write_text('fixture')
            self.assert_refused(entry, f'(.git/objects/info/{name})')
            path.unlink()

    def test_clone_peer_identity(self):
        entry = self.released_clone()
        # Simulate two filesystem spellings resolving to the same real directory.
        with mock.patch.object(self.module, 'clone_peer', return_value=self.repo, create=True):
            self.assert_refused(entry, 'expected a separate main checkout')

    def test_clone_peer_root(self):
        entry = self.released_clone()
        real = self.module.retirement_git

        def different_root(repo, *args, **kwargs):
            if repo == self.peer and args == ('rev-parse', '--show-toplevel'):
                return os.fsencode(self.peer.parent) + b'\n'
            return real(repo, *args, **kwargs)

        with mock.patch.object(self.module, 'retirement_git', different_root):
            self.assert_refused(entry, 'expected a main checkout at the sibling path')

    def test_clone_core_worktree(self):
        entry = self.released_clone()
        self.repo_git('config', 'core.worktree', str(self.repo))
        self.assert_refused(entry, 'unsafe Git config')

    def test_clone_origin_config(self):
        entry = self.released_clone()
        self.repo_git('config', '--add', 'remote.origin.url', self.origin)
        self.assert_refused(entry, 'expected one origin URL')
        self.repo_git('config', '--unset-all', 'remote.origin.url')
        self.assert_refused(entry, 'expected one origin URL')
        self.repo_git('config', 'remote.origin.url', str(self.remote))
        self.assert_refused(entry, 'invalid raw GitHub remote')

    def test_clone_inside_checkout(self):
        entry = self.released_clone()
        self.repo_git('init', '-b', 'main', str(self.repo.parent))
        self.assert_refused(entry, 'clone parent is inside')

    def test_clone_gitlink(self):
        entry = self.released_clone()
        self.repo_git('update-index', '--add', '--cacheinfo', f'160000,{self.tip},module')
        self.repo_git('commit', '-m', 'gitlink')
        self.assert_refused(entry, 'submodule path (module)')

    def test_clone_borrower(self):
        entry = self.released_clone()
        borrower = self.home / 'Gits/another'
        self.repo_git('clone', '--shared', '.', str(borrower))
        self.assert_refused(entry, 'borrows')
        alternate = borrower / '.git/objects/info/alternates'
        alternate.write_text(os.path.relpath(self.repo / '.git/objects', alternate.parent.parent) + '\n')
        self.assert_refused(entry, 'borrows')

    def borrower_file(self, lines):
        other = self.peer / 'project/.build/checkouts/other'
        self.repo_git('clone', '--shared', '.', str(other))
        alternate = other / '.git/objects/info/alternates'
        alternate.write_text('\n'.join(lines) + '\n')
        return alternate

    def test_clone_borrower_dead_nested(self):
        entry = self.review_clone()
        alternate = self.borrower_file(['../gone', '# ignored', '', 'missing'])
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        self.assertIn('dangling_alternates=2', preview.stdout)
        alternate.write_text('../gone\n')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r.get('dangling_alternates') for r in self.receipts()], [2, 2, 1])

    def deep_borrower_folder(self, borrower=False):
        root = self.peer / '.build.noindex'
        root.mkdir(exist_ok=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            name = 'x' * 200
            for _ in range(8):
                os.mkdir(name, dir_fd=fd)
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            if borrower:
                other = self.base / 'other'
                self.repo_git('clone', '--shared', '.', str(other))
                os.rename(other, 'other', dst_dir_fd=fd)
        finally:
            os.close(fd)

    def test_clone_borrower_long_empty(self):
        entry = self.review_clone()
        self.deep_borrower_folder()
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)

    def test_clone_borrower_long_live(self):
        entry = self.review_clone()
        self.deep_borrower_folder(borrower=True)
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_borrower_mixed_lines(self):
        entry = self.review_clone()
        self.borrower_file(['missing', str(self.repo / '.git/objects')])
        result = self.assert_refused(entry, 'borrows this clone')
        self.assertIn('dangling_alternates=1', result.stdout)
        self.assertEqual(self.receipts()[-1].get('dangling_alternates'), 1)

    def test_clone_borrower_normalize_first(self):
        entry = self.review_clone()
        alternate = self.borrower_file([])
        relative = os.path.relpath(self.repo / '.git/objects', alternate.parent.parent)
        alternate.write_text('missing/../' + relative + '\n')
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_borrower_denied(self):
        entry = self.review_clone()
        alternate = self.borrower_file(['blocked'])
        blocked = alternate.parent.parent / 'blocked'
        blocked.mkdir()
        blocked.chmod(0)
        self.addCleanup(blocked.chmod, 0o700)
        self.assert_refused(entry, str(alternate))

    def test_clone_borrower_loop(self):
        entry = self.review_clone()
        alternate = self.borrower_file(['loop'])
        (alternate.parent.parent / 'loop').symlink_to('loop')
        self.assert_refused(entry, str(alternate))

    def test_clone_borrower_ordinary_objects(self):
        entry = self.review_clone()
        self.repo_git('clone', '--shared', '.', str(self.peer / 'objects/ab/other'))
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_borrower_lookalike(self):
        entry = self.review_clone()
        for name in ('pack', 'info', 'ab'):
            root = self.peer / ('ordinary-' + name)
            self.put_tree(root, {'HEAD': 'plain', 'refs/file': 'plain'})
            self.repo_git('clone', '--shared', '.', str(root / 'objects' / name / 'other'))
            self.assert_refused(entry, 'borrows this clone')
            (root / 'objects' / name / 'other/.git/objects/info/alternates').unlink()

    def test_clone_borrower_bare_fanout(self):
        entry = self.review_clone()
        bare = self.peer / 'mirror.git'
        self.repo_git('clone', '--bare', '--no-local', '.', str(bare))
        for name in ('ab', 'pack', 'info'):
            self.put_tree(bare / 'objects' / name, {'objects/info/alternates': '"unresolved"'})
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)
        self.put_tree(bare, {'objects/info/alternates': str(self.repo / '.git/objects')})
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_borrower_shared_search(self):
        entries, left, right = self.clone_pair()
        right.write_bytes(left.read_bytes())
        marker = self.peer / 'probe'
        marker.mkdir()
        scan, visits = os.scandir, []

        def count(path):
            if os.path.samefile(path, marker):
                visits.append(left.exists())
            return scan(path)

        with mock.patch.object(os, 'scandir', count):
            preview = self.run_tool(entries)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE', 'ELIGIBLE'], preview.stdout)
            self.assertEqual(len(visits), 1)
            visits.clear()
            result = self.run_tool(entries, '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(visits, [True, False])

    def test_clone_borrower_second_row(self):
        entries, left, right = self.clone_pair()
        right.write_bytes(left.read_bytes())
        self.borrower_file([str(Path(entries[1]['path']) / '.git/objects')])
        result = self.run_tool(entries)
        self.assertEqual(self.verdicts(result), ['ELIGIBLE', 'REFUSED'], result.stdout)
        self.assertIn('borrows this clone', result.stdout)

    def test_clone_main_build_borrower(self):
        entry = self.released_clone()
        self.repo_git('clone', '--shared', '.', str(self.peer / 'sub/.build/borrower'))
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_t3_build_borrower(self):
        entry = self.released_clone()
        self.t3_build_borrower()
        self.assert_refused(entry, 'borrows this clone')

    def test_clone_worktree(self):
        entry = self.released_clone()
        self.repo_git('worktree', 'add', '--detach', str(self.base / 'linked'))
        self.assert_refused(entry, 'linked worktree')

    def test_clone_borrower_during_final_lookup(self):
        entry = self.released_clone()
        real = self.module.origin_refs
        events = []

        def lookup(slug):
            refs = real(slug)
            events.append('lookup')
            if len(events) == 2:  # apply's repeat check and final proof
                self.put_tree(self.peer, {'.git/objects/info/alternates': str(self.repo / '.git/objects')})
            return refs

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'origin_refs', lookup)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('borrows this clone', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_clone_busy_after_borrower_walk(self):
        entry = self.released_clone()
        real = self.module.check_clone_borrowers
        lookup = self.module.origin_refs
        seen = []

        def record(slug):
            seen.append(slug)
            return lookup(slug)

        def walk(bound, home, **kwargs):
            real(bound, home, **kwargs)
            if len(seen) == 2:
                self.stub('lsof', 'echo busy; exit 0')

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'origin_refs', record),
                                                   mock.patch.object(self.module, 'check_clone_borrowers', walk)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('busy: a process', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_clone_parent_changed_during_last_open_check(self):
        entry = self.released_clone()

        def replace_parent():
            old = self.repo.parent.rename(self.home / 'old-parent')
            self.repo.parent.mkdir()
            (old / self.repo.name).rename(self.repo)

        result = self.apply_with([entry], patches=[self.unused_hook(3, replace_parent)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('parent changed', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_clone_walk_scope(self):
        entry = self.released_clone()
        for path in ('node_modules/pkg', '.build-cache', '.git/logs'):
            self.put_tree(self.peer / path, {'objects/info/alternates': str(self.repo / '.git/objects')})
        with mock.patch.object(self.module, 'check_clone_borrowers', create=True,
                               wraps=getattr(self.module, 'check_clone_borrowers', None)) as walk:
            result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(walk.call_count, 2)

    def test_clone_walk_errors(self):
        entry = self.released_clone()
        scan = os.scandir
        problem = FileNotFoundError(2, 'gone')

        def changed(path):
            if isinstance(path, int) and os.path.samefile(path, self.peer):
                raise problem
            return scan(path)

        with mock.patch.object(self.module.os, 'scandir', changed):
            result = self.run_tool([entry])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            problem = PermissionError(13, 'fixture read failure')
            result = self.assert_refused(entry, 'fixture read failure')
            self.assertIn(str(self.peer), result.stdout)

    def test_clone_quoted_alternate(self):
        entry = self.released_clone()
        self.put_tree(self.peer / '.git/modules/nested', {'objects/info/alternates': '"unresolved"'})
        self.assert_refused(entry, 'cannot verify quoted alternate')

    def test_clone_operation(self):
        entry = self.released_clone()
        (self.repo / '.git/MERGE_HEAD').write_text(self.tip + '\n')
        self.assert_refused(entry, 'unproven .git/MERGE_HEAD')

    def test_clone_branch(self):
        entry = self.released_clone()
        self.repo_git('checkout', '-b', 'topic')
        self.new_tip()
        self.repo_git('checkout', 'main')
        self.assert_refused(dict(entry, reflog_only=1), 'refs/heads/topic is not proven')

    def test_clone_detached_and_tag(self):
        entry = self.released_clone()
        self.repo_git('checkout', '--detach')
        self.new_tip()
        self.assert_refused(dict(entry, reflog_only=1), 'HEAD is not proven')
        self.repo_git('tag', '-a', 'only-here', '-m', 'local')
        self.repo_git('checkout', 'main')
        self.assert_refused(dict(entry, reflog_only=1), 'refs/tags/only-here is not proven')

    def test_clone_stash(self):
        entry = self.released_clone()
        self.tracked.write_text('older')
        self.repo_git('stash', 'push')
        self.assert_refused(entry, 'refs/stash is not proven')
        self.tracked.write_text('newer')
        self.repo_git('stash', 'push')
        self.repo_git('push', str(self.remote), 'refs/stash:refs/heads/saved')
        self.assert_refused(dict(entry, reflog_only=2), 'stash@{1} is not proven')

    def test_clone_reflog(self):
        entry = self.released_clone()
        self.new_tip()
        self.repo_git('commit', '--allow-empty', '-m', 'third')
        self.repo_git('reset', '--hard', self.tip)
        self.assert_refused(entry, '2 reflog-only commits')
        self.assert_refused(dict(entry, reflog_only=1), 'expected reflog_only=2')
        result = self.run_tool([dict(entry, reflog_only=2)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('2 reflog-only commits', result.stdout)
        self.repo_git('reflog', 'expire', '--expire=all', '--all')
        self.assert_refused(dict(entry, reflog_only=2), 'outside the reflogs')

    def test_clone_origin_diagnostics(self):
        self.released_clone()
        detail = 'https://user:fixture-value@example.invalid'
        for code, error, expected in [(4, 'login required', 'Sign in to gh'),
                                      (1, 'HTTP 401', 'Sign in to gh'),
                                      (1, 'connection failed', 'No answer from GitHub')]:
            with self.subTest(error=error), mock.patch.dict(os.environ, self.child_env(), clear=True):
                self.stub('gh', f'echo "{error} {detail}" >&2; exit {code}')
                with self.assertRaises(self.module.Refused) as caught:
                    self.module.origin_refs('Fixture/sample')
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('fixture-value', str(caught.exception))
                if code == 1 and error == 'connection failed':
                    self.assertNotIn('Sign in', str(caught.exception))

    def test_clone_origin_listing_reasons(self):
        def page(slug='Fixture/sample', count=0):
            nodes = [dict(name='main', target=dict(oid=COMMIT))] if count else []
            info = dict(hasNextPage=count > 1, endCursor='next')
            refs = dict(nodes=nodes, totalCount=count, pageInfo=info)
            return json.dumps(dict(data=dict(repository=dict(nameWithOwner=slug, refs=refs))))

        for answers, reason in [([page('Fixture/moved')], 'Fixture/sample was renamed to Fixture/moved'),
                                ([''], 'No answer from GitHub'),
                                ([page(), page(count=1)], 'no branches'),
                                ([page(count=2), page(count=3).replace('main', 'topic')], 'changed while reading'),
                                ([page(count=2), page(count=2)], 'changed while reading'),
                                ([page('https://user:fixture-value@example.invalid')], 'unreadable')]:
            with self.subTest(reason=reason), mock.patch.object(self.module, 'gh', side_effect=answers):
                with self.assertRaises(self.module.Refused) as caught:
                    self.module.origin_refs('Fixture/sample')
                self.assertIn(reason, str(caught.exception))
                self.assertNotIn('fixture-value', str(caught.exception))
                self.assertNotIn('Sign in', str(caught.exception))

    def test_clone_offline(self):
        entry = self.released_clone()
        self.remote.rename(self.base / 'offline')
        self.assert_refused(entry, 'No answer from GitHub')

    def test_clone_unknown_answer(self):
        entry = self.released_clone()
        node = dict(name='main', target=dict(oid=self.tip))
        page = dict(nodes=[node], totalCount=1, pageInfo=dict(hasNextPage=False, endCursor='end'))
        for bad in (dict(page, totalCount=2), dict(page, nodes=[dict(name='no target')]),
                    dict(page, pageInfo=dict(hasNextPage=True, endCursor=None)),
                    dict(page, nodes=[node, node], totalCount=2)):
            answer = dict(data=dict(repository=dict(nameWithOwner='Fixture/sample', refs=bad)))
            with mock.patch.object(self.module, 'gh', return_value=json.dumps(answer)):
                self.assert_refused(entry, 'origin branch or tag list')
        self.stub('gh', 'echo unreadable')
        self.assert_refused(entry, 'unreadable')

    def test_clone_origin_pages(self):
        entry = self.released_clone()
        self.repo_git('tag', 'a')
        self.new_tip()
        self.repo_git('tag', '-a', 'z', '-m', 'last page')
        self.repo_git('push', str(self.remote), '--tags')
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.repo_git('-C', str(self.remote), 'update-ref', '-d', 'refs/tags/z')
        self.assert_refused(entry, 'not proven on origin')

    def test_clone_remote_change(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'node_modules/pkg/index.js': 'export {}'})
        preview = self.run_tool([entry])
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.repo_git('-C', str(self.remote), 'update-ref', '-d', 'refs/heads/main')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('no branches', result.stderr)
        self.assertEqual(self.repo_git('rev-parse', 'origin/main').strip().decode(), self.tip)

    def saved_clone(self):
        entry = self.released_clone()
        # Real temporary roots must refuse. Give just the fixture copies a durable parent.
        local = SCRIPT.parents[1] / 'docs.local'
        local.mkdir(exist_ok=True)
        copies = tempfile.TemporaryDirectory(prefix='clone-copies-', dir=local)
        self.addCleanup(copies.cleanup)
        self.saved = Path(copies.name).resolve()
        return dict(entry, saved_to=str(self.saved))

    def test_clone_saved_removal(self):
        entry = self.saved_clone()
        files = {'file': 'edited', 'logs/build.log': 'ok', 'shots/result.png': b'\x89PNG\0\xff'}
        self.put_tree(self.repo, files)
        self.put_tree(self.saved, files)
        self.put_tree(self.repo, {'node_modules/pkg/package.json': '{}', 'node_modules/pkg/index.js': 'export {}'})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.repo.exists())
        for row in self.receipts():
            self.assertEqual(row['saved_to'], str(self.saved))
            self.assertEqual(row['saved_files'], sorted(files))
        self.assertEqual((self.saved / 'file').read_text(), 'edited')
        self.assertEqual((self.saved / 'shots/result.png').read_bytes(), files['shots/result.png'])

    def test_clone_saved_missing(self):
        entry = self.saved_clone()
        self.put_tree(self.repo, {'logs/a.log': 'a', 'logs/b.log': 'b'})
        self.put_tree(self.saved, {'logs/a.log': 'a', 'b.log': 'b'})
        self.assert_refused(entry, 'logs/b.log')
        self.assertFalse((self.saved / 'logs/b.log').exists())

    def test_clone_saved_differs(self):
        entry = self.saved_clone()
        self.tracked.write_text('edit')
        self.put_tree(self.saved, {'file': 'edIt'})
        self.assert_refused(entry, 'saved copy differs (file)')

    def test_clone_saved_preview_drift(self):
        entry = self.saved_clone()
        self.put_tree(self.repo, {'run.log': 'old'})
        self.put_tree(self.saved, {'run.log': 'old'})
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        (self.saved / 'run.log').write_text('new')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('run.log', result.stderr)
        self.assertEqual((self.repo / 'run.log').read_text(), 'old')

    def test_clone_saved_final_check(self):
        entry = self.saved_clone()
        self.tracked.write_text('edit')
        self.put_tree(self.saved, {'file': 'edit'})
        result = self.apply_with([entry], patches=[self.unused_hook(3, lambda: (self.saved / 'file').unlink())])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('(file)', result.stderr)
        self.assertEqual(self.tracked.read_text(), 'edit')

    def test_clone_saved_late_change(self):
        entry = self.saved_clone()
        self.put_tree(self.repo, {'run.log': 'old'})
        self.put_tree(self.saved, {'run.log': 'old'})
        real = self.module.entry_keys
        walks = 0

        def walk(bound):
            nonlocal walks
            keys = real(bound)
            if self.receipts()[-1]['verdict'] == 'STARTED':
                walks += 1
                if walks == 3:
                    (self.saved / 'run.log').unlink()
            return keys

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'entry_keys', walk)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('saved copy changed during verification (run.log)', result.stderr)
        self.assertEqual((self.repo / 'run.log').read_text(), 'old')

    def test_clone_saved_location(self):
        entry = self.saved_clone()
        sibling = self.repo.parent / 'other'
        self.repo_git('init', '--template=', str(sibling))
        temporary = self.base / 'copies'
        temporary.mkdir()
        regular = self.saved / 'ordinary'
        regular.write_text('file')
        for path, reason in (('relative', 'absolute'), (None, 'absolute'), (self.repo, 'clone worktrees folder'),
                             (sibling, 'clone worktrees folder'), (temporary, 'temporary'), (regular, 'directory')):
            with self.subTest(path=path):
                self.assert_refused(dict(entry, saved_to=str(path) if path else None), reason)

    def test_clone_saved_manifest(self):
        entry = self.saved_clone()
        target = self.build_output()
        saved = target / 'copies'
        saved.mkdir()
        result = self.run_tool([dict(entry, saved_to=str(saved)), self.entry(target)])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('saved_to', result.stdout)
        # Even a refused row omitted from the conflict pass still names a target.
        other = dict(self.entry(self.saved, 'build-output'), unknown=True)
        result = self.run_tool([entry, other])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('saved_to overlaps a manifest target', result.stdout)

    def test_clone_saved_links(self):
        entry = self.saved_clone()
        self.put_tree(self.repo, {'logs/run.log': 'a'})
        real = self.saved / 'real'
        self.put_tree(real, {'logs/run.log': 'a'})
        alias = self.saved / 'alias'
        alias.symlink_to(real)
        self.assert_refused(dict(entry, saved_to=str(alias)), 'symlink')
        (self.saved / 'logs').symlink_to(real / 'logs')
        self.assert_refused(entry, 'logs/run.log')
        (self.saved / 'logs').unlink()
        (self.saved / 'logs').mkdir()
        copy = self.saved / 'logs/run.log'
        copy.symlink_to(real / 'logs/run.log')
        self.assert_refused(entry, 'logs/run.log')
        copy.unlink()
        os.link(self.repo / 'logs/run.log', copy)
        self.assert_refused(entry, 'logs/run.log')

    def test_clone_saved_source_types(self):
        entry = self.saved_clone()
        self.put_tree(self.saved, {'link': 'first\n'})
        link = self.repo / 'link'
        link.symlink_to('file')
        self.assert_refused(entry, 'expected a regular loose file (link)')
        link.unlink()
        os.mkfifo(link)
        self.assert_refused(entry, 'special file: link')

    def test_clone_saved_deny(self):
        entry = self.saved_clone()
        for rel, data in [('private.key', 'test'), ('run.log', '-----BEGIN ' + 'PRIVATE KEY-----'),
                          ('notes/work', 'ignored'), ('video.mov', 'movie')]:
            with self.subTest(rel):
                self.put_tree(self.repo, {rel: data})
                self.put_tree(self.saved, {rel: data})
                why = {'notes/work': 'notes', 'video.mov': 'media bytes absent from HEAD (video.mov)'}
                self.assert_refused(entry, why.get(rel, rel))
                (self.repo / rel).unlink()
                if rel == 'notes/work':
                    (self.repo / 'notes').rmdir()  # The empty ignored folder would refuse the next case.

    def test_clone_saved_git_state(self):
        entry = self.saved_clone()
        self.put_tree(self.saved, {'file': 'edit'})
        self.tracked.unlink()
        self.assert_refused(entry, '(file)')
        self.tracked.write_text('edit')
        self.repo_git('add', 'file')
        self.assert_refused(entry, 'staged changes')
        self.repo_git('stash', 'push')
        self.repo_git('push', str(self.remote), 'refs/stash:refs/heads/saved')
        self.assert_refused(entry, 'stash')
        for marker in ('MERGE_HEAD', 'rebase-merge'):
            (self.repo / '.git' / marker).mkdir()
            self.assert_refused(entry, marker)
            (self.repo / '.git' / marker).rmdir()

    def test_clone_saved_mode(self):
        entry = self.saved_clone()
        self.put_tree(self.saved, {'file': 'first\n'})
        self.tracked.chmod(0o755)
        self.assert_refused(entry, 'changed tracked file (file)')

    def test_clone_saved_unignored_package(self):
        entry = self.saved_clone()
        rel = 'node_modules/pkg/basic-credentials.d.mts'
        files = {'.gitignore': '', 'node_modules/pkg/package.json': '{}', rel: 'export {}'}
        self.put_tree(self.repo, files)
        self.put_tree(self.saved, files)
        self.assert_refused(entry, rel)

    def test_clone_saved_replaced(self):
        entry = self.saved_clone()
        self.put_tree(self.repo, {'run.log': 'old'})
        self.put_tree(self.saved, {'run.log': 'old', 'replacement': 'old'})
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
        (self.saved / 'replacement').replace(self.saved / 'run.log')
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('changed since preview', result.stderr)
        self.assertEqual((self.repo / 'run.log').read_text(), 'old')

    def test_clone_changes(self):
        entry = self.released_clone()
        self.tracked.write_text('edit')
        self.assert_refused(entry, 'untracked or changed file (file)')
        self.repo_git('add', 'file')
        self.assert_refused(entry, 'staged changes')
        self.repo_git('restore', '--staged', 'file')
        self.repo_git('update-index', '--assume-unchanged', 'file')
        self.assert_refused(entry, 'hidden, unmerged or submodule path (file)')

    def test_clone_untracked(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'new.txt': 'work'})
        self.assert_refused(entry, 'untracked or changed file (new.txt)')

    def test_clone_file_mode(self):
        entry = self.released_clone()
        self.repo_git('config', 'core.filemode', 'false')
        self.tracked.chmod(0o755)
        self.assert_refused(entry, 'changed tracked file (file)')

    def test_clone_ignored(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'notes/only-copy': 'work'})
        self.assert_refused(entry, 'unknown ignored path (notes)')

    def test_clone_package_declaration(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'node_modules/pkg/package.json': '{}',
                                  'node_modules/pkg/basic-credentials.d.mts': 'export type Basic = string'})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.repo.exists())

    def test_clone_package_key(self):
        entry = self.released_clone()
        rel = 'node_modules/pkg/basic-credentials.d.mts'
        self.put_tree(self.repo, {'node_modules/pkg/package.json': '{}', rel: '-----BEGIN ' + 'PRIVATE KEY-----'})
        self.assert_refused(entry, f'PEM private key ({rel})')
        (self.repo / rel).unlink()
        self.put_tree(self.repo, {'node_modules/pkg/signing.key': 'fixture'})
        self.assert_refused(entry, '(node_modules/pkg/signing.key)')

    def test_clone_package_scope(self):
        entry = self.released_clone()
        for rel in ('node_modules/pkg/basic-credentials.d.mts', 'dist/pkg/basic-credentials.d.mts',
                    'dist/node_modules/pkg/basic-credentials.d.mts'):
            with self.subTest(rel):
                self.put_tree(self.repo, {rel: 'export {}'})
                if rel.startswith('dist/'):
                    self.put_tree(self.repo, {str(Path(rel).with_name('package.json')): '{}'})
                self.assert_refused(entry, rel)
                (self.repo / rel).unlink()

    def test_clone_package_without_install_manifest(self):
        entry = self.released_clone(manifest=False)
        self.put_tree(self.repo, {'node_modules/pkg/package.json': '{}',
                                  'node_modules/pkg/basic-credentials.d.mts': 'export {}'})
        self.assert_refused(entry, 'nothing beside this node_modules')

    def published_release(self):
        release = self.base / 'fixture-release'
        release.mkdir()
        shutil.copyfile(SCRIPT, release / 'guarded-remove')
        for relative in self.release_inputs():
            if relative.name != 'published-package-files.txt':
                (release / relative).parent.mkdir(exist_ok=True)
                shutil.copyfile(SCRIPT.parent / relative, release / relative)
        self.example = b'-----BEGIN ' + b'PRIVATE KEY-----\n' + b'x' * self.module.SCAN_CHUNK
        self.published = 'chunks/token.js'
        rows = ['# chunks 1.2.3', f'{hashlib.sha256(self.example).hexdigest()}  {self.published}',
                f'{hashlib.sha256(self.example + b".").hexdigest()}  chunks/plain.js']
        # Also valid under the old eight-row parser, to isolate what starts a scan.
        for i in range(6):
            rows.append(f'{hashlib.sha256(bytes([i])).hexdigest()}  chunks/file{i}.js')
        self.list_file = release / 'lib/published-package-files.txt'
        self.list_file.write_text('\n'.join(rows) + '\n')
        self.module = load_module(release / 'guarded-remove')
        self.module.process_executables = lambda: self.processes

    def published_install(self):
        self.published_release()
        modules = self.js_checkout('published')
        self.put_tree(modules, {'chunks/package.json': '{}', self.published: self.example})
        entry = self.entry(modules)
        self.eligible(entry)
        return entry, modules

    def test_clone_published_build(self):
        entry, modules = self.published_install()
        out = {}
        with self.module.check_path(modules, self.home) as bound:
            self.module.inspect_tree(bound, self.home, None, name_rules='build-output', name_out=out)
        path = modules / self.published
        proof = self.module.unlink_key(path.stat()), hashlib.sha512(self.example).hexdigest()
        self.assertIn(self.published, out['proofs'])
        self.assertEqual(out['proofs'][self.published], proof)
        self.assertTrue(out['digest'])
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(modules.exists())

    def test_clone_published_nested(self):
        self.published_release()
        entry = self.released_clone()
        root = self.repo / 'node_modules/.bun/chunks@1.2.3/node_modules'
        self.put_tree(root, {'chunks/package.json': '{}', self.published: self.example})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.repo.exists())

    def test_clone_published_changed(self):
        entry, modules = self.published_install()
        (modules / self.published).write_bytes(self.example[:-1] + b'y')
        self.assert_refused(entry, 'PEM private key')

    def test_clone_published_plain_build(self):
        self.published_release()
        modules = self.js_checkout('plain')
        self.put_tree(modules, {'chunks/package.json': '{}', 'chunks/plain.js': self.example + b'!',
                                'lib/published-package-files.txt': 'not the release list'})
        result = self.eligible(self.entry(modules))
        preview = self.home / f'.golems/guarded-remove/previews/{self.preview_id(result)}.json'
        self.assertIsNone(json.loads(preview.read_text())['entries'][0]['proof_sha256'])
        # A name that does require a scan still needs no exception when the bytes are clean.
        (modules / self.published).write_text('export {}')
        with self.module.check_path(modules, self.home) as bound, mock.patch.object(
                self.module, 'published_files', create=True) as lookup:
            self.module.inspect_tree(bound, self.home, None, name_rules='build-output')
            lookup.assert_not_called()

    def test_clone_published_plain_clone(self):
        self.published_release()
        entry = self.released_clone()
        self.put_tree(self.repo / 'node_modules', {'chunks/package.json': '{}', 'chunks/plain.js': self.example + b'!'})
        self.eligible(entry)

    def test_clone_published_path(self):
        entry, modules = self.published_install()
        self.put_tree(modules, {'other/package.json': '{}', 'other/chunks/token.js': self.example})
        self.assert_refused(entry, 'PEM private key (other/chunks/token.js)')
        (modules / 'other/chunks/token.js').unlink()
        os.link(modules / self.published, modules / 'chunks/token2.js')
        self.assert_refused(entry, 'PEM private key (chunks/token2.js)')

    def test_clone_published_outside(self):
        self.published_install()
        target = self.js_checkout('other', name='.next')
        self.put_tree(target, {self.published: self.example})
        self.assert_refused(self.entry(target), 'PEM private key')
        dist = self.build_output('unproven/dist')
        self.put_tree(dist / 'node_modules', {'chunks/package.json': '{}', self.published: self.example})
        self.assert_refused(self.entry(dist), 'PEM private key')

    def test_clone_published_cache(self):
        self.published_install()
        cache = self.home / '.bun/install/cache'
        self.put_tree(cache / 'node_modules', {'chunks/package.json': '{}', self.published: self.example})
        self.assert_refused(self.entry(cache, 'cache'), 'PEM private key')

    def test_clone_published_unproven(self):
        self.published_release()
        entry = self.released_clone(manifest=False)
        self.put_tree(self.repo / 'node_modules', {'chunks/package.json': '{}', self.published: self.example})
        self.assert_refused(entry, 'nothing beside this node_modules')

    def test_clone_published_drift(self):
        entry, modules = self.published_install()
        path = modules / self.published
        check = self.module.cleared_credential

        def change(data, pos):
            hit = check(data, pos)
            if hit:
                path.chmod(0o600 if path.stat().st_mode & 0o044 else 0o644)
            return hit

        with mock.patch.object(self.module, 'cleared_credential', change):
            self.assert_refused(entry, 'file changed while it was read')

    def test_clone_published_empty(self):
        self.published_release()
        entry = self.entry(self.build_output())
        self.list_file.write_text('')
        self.module = load_module(self.list_file.parents[1] / 'guarded-remove')
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('empty lib/published-package-files.txt', result.stderr)

    def test_clone_published_sizes(self):
        self.published_release()
        rows = self.list_file.read_text().splitlines()
        entry = self.entry(self.build_output())
        for count in (1, 2):
            with self.subTest(count=count):
                self.list_file.write_text('\n'.join(rows[:count + 1]) + '\n')
                self.module = load_module(self.list_file.parents[1] / 'guarded-remove')
                self.eligible(entry)

    def test_clone_published_invalid(self):
        self.published_release()
        rows = self.list_file.read_text().splitlines()
        entry = self.entry(self.build_output())
        for bad in (None, rows[:1], rows + ['bad'], rows + [rows[1]], rows[:-1] + [rows[1]], rows[1:],
                    rows + [rows[0]], rows + ['# other 1.0.0'],
                    rows[:-1] + ['bad  chunks/a.js'], rows[:-1] + ['a' * 64 + '  chunks/../a.js']):
            with self.subTest(last=bad and bad[-1]):
                if bad is None:
                    self.list_file.unlink()
                else:
                    self.list_file.write_text('\n'.join(bad) + '\n')
                self.module = load_module(self.list_file.parents[1] / 'guarded-remove')
                result = self.run_tool([entry])
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('published-package-files.txt', result.stderr)

    def test_places_short_deflate(self):
        path = self.listed_tree() / 'tiny'
        for data in (b'x\x9c', zlib.compress(b'blob 10')[:-4]):
            path.write_bytes(data)
            self.eligible(self.listed_release(path))
        for data in (zlib.compress(b'blob 1\0x'), self.padded_object(zlib.compress(b'tree 0\0'))):
            path.write_bytes(data)
            self.assertIn('Git store', self.list_fixture(path, code=2))

    def test_places_bun_page(self):
        self.published_release()
        page = 'docs/runtime/secrets.mdx'
        versions = [('1.3.11', self.example), ('1.4.5', self.example + b'.')]
        self.list_file.write_text(''.join(
            f'# bun-types {version}\n{hashlib.sha256(data).hexdigest()}  bun-types/{page}\n'
            for version, data in versions))
        self.module = load_module(self.list_file.parents[1] / 'guarded-remove')
        modules = self.js_checkout('bun')
        cache = self.home / '.bun/install/cache'
        for version, data in versions:
            for base, root, kind in ((modules, 'bun-types', 'build-output'),
                                     (cache, f'bun-types@{version}@@@1', 'cache')):
                with self.subTest(kind=kind, version=version):
                    row = self.entry(base, kind)
                    package = self.put_tree(base / root, {'package.json': '{}', page: data})
                    self.eligible(row)
                    (package / page).write_bytes(data + b'!')
                    self.assert_refused(row, 'PEM private key')
                    (package / page).write_bytes(data)
                    other = self.put_tree(base / ('bun-types2' if base == modules else 'bun-types2@1@@@1'),
                                          {'package.json': '{}', page: data})
                    self.assert_refused(row, 'PEM private key')
                    (other / page).unlink()

    def test_clone_published_list(self):
        path = SCRIPT.parent / 'lib/published-package-files.txt'
        self.assertTrue(path.is_file())
        rows = path.read_text().splitlines()
        self.assertEqual(rows[::2], ['# bun-types 1.3.11', '# bun-types 1.4.5'])
        for line in rows[1::2]:
            self.assertRegex(line, r'^[0-9a-f]{64}  bun-types/docs/runtime/secrets\.mdx$')
        self.assertIn('lib/published-package-files.txt', self.module.INPUT_FILES)
        self.assertEqual(self.module.published_files(), {'bun-types/docs/runtime/secrets.mdx':
                         {rows[1][:64], rows[3][:64]}})

    def publish_media(self, files):
        self.put_tree(self.repo, files)
        self.repo_git('add', '--', *files)
        self.repo_git('commit', '-m', 'demo')
        self.repo_git('push', str(self.remote), 'main')

    def test_clone_media_demo(self):
        entry = self.released_clone()
        self.publish_media({'demo.wav': b'sound\0'})
        self.put_tree(self.repo, {'dist/renamed.WAV': b'sound\0'})
        result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.repo.exists())

    def test_clone_media_recording(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'dist/screen.mov': 'new recording'})
        self.assert_refused(entry, 'media bytes absent from HEAD (dist/screen.mov)')

    def test_clone_media_changed(self):
        entry = self.released_clone()
        sound = b'x' * (1 << 20)
        self.publish_media({'demo.wav': sound + b'a'})
        self.put_tree(self.repo, {'dist/demo.wav': sound + b'b'})
        self.assert_refused(entry, 'media bytes absent from HEAD (dist/demo.wav)')

    def test_clone_media_index(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'new.wav': 'only staged'})
        self.repo_git('add', 'new.wav')
        self.assert_refused(entry, 'staged changes')

    def test_clone_media_drift(self):
        entry = self.released_clone()
        self.put_tree(self.repo, {'dist/demo.wav': self.tracked.read_bytes()})
        copy = self.repo / 'dist/demo.wav'
        before, fstat = copy.stat(), os.fstat

        def after_read(fd):
            info = fstat(fd)
            if os.path.samestat(info, before) and os.lseek(fd, 0, os.SEEK_CUR) == before.st_size:
                copy.write_bytes(b'later\n')
            return fstat(fd)

        with mock.patch.object(os, 'fstat', after_read):
            self.assert_refused(entry, 'tree changed during removal: dist/demo.wav')

    def test_clone_media_history(self):
        entry = self.released_clone()
        self.publish_media({'demo.wav': 'old'})
        self.publish_media({'demo.wav': 'new'})
        self.put_tree(self.repo, {'dist/demo.wav': 'old'})
        self.assert_refused(entry, 'media bytes absent from HEAD (dist/demo.wav)')

    def test_clone_media_pointer(self):
        entry = self.released_clone()
        data = b'real sound'
        pointer = f'version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(data).hexdigest()}\nsize 10\n'
        self.publish_media({'demo.wav': pointer})
        self.put_tree(self.repo, {'dist/demo.wav': data})
        self.assert_refused(entry, 'media bytes absent from HEAD (dist/demo.wav)')

    def test_clone_media_links(self):
        entry = self.released_clone()
        (self.repo / 'link').symlink_to('file')
        self.repo_git('add', 'link')
        self.repo_git('commit', '-m', 'link')
        self.repo_git('push', str(self.remote), 'main')
        self.put_tree(self.repo, {'dist/copy.wav': 'file'})
        self.assert_refused(entry, 'media bytes absent from HEAD (dist/copy.wav)')
        (self.repo / 'dist/copy.wav').unlink()
        (self.repo / 'dist/copy.wav').symlink_to('../file')
        self.assert_refused(entry, 'recording, archive, certificate or session file (dist/copy.wav)')

    def test_clone_media_protected(self):
        entry = self.released_clone()
        self.publish_media({'demo.wav': 'demo'})
        self.eligible(entry)
        for name in ('copy.zip', 'copy.crt', 'session.wav'):
            with self.subTest(name):
                self.publish_media({name: 'demo'})
                self.eligible(entry)
                self.put_tree(self.repo, {'dist/' + name: 'demo'})
                self.assert_refused(entry, f'(dist/{name})')
                (self.repo / 'dist' / name).unlink()
                self.repo_git('rm', name)
                self.repo_git('commit', '-m', 'remove fixture')

    def test_clone_proven_names(self):
        entry = self.released_clone()
        (self.repo / 'token.key').symlink_to('../outside')
        self.publish_media({'backup/Session.swift': 'a', 'seed.db': 'data', '.env.example': 'example',
                            'models/tiny.onnx': 'sample', 'sessions/a.jsonl': '{}'})
        self.repo_git('add', 'token.key')
        self.repo_git('commit', '-m', 'link')
        self.repo_git('push', str(self.remote), 'main')
        self.assertEqual(self.apply_with([entry]).returncode, 0)

    def test_clone_proven_names_saved(self):
        entry = self.saved_clone()
        rel = 'backup/notes'
        self.publish_media({rel: 'a', 'not-a-backup.py': 'a'})
        self.eligible(entry)
        for name in (rel, 'not-a-backup.py', 'backup/extra'):
            with self.subTest(name):
                self.put_tree(self.repo, {name: 'b'})
                self.put_tree(self.saved, {name: 'b'})
                self.assert_refused(entry, 'backup')
                if name.endswith('extra'):
                    (self.repo / name).unlink()
                else:
                    (self.repo / name).write_text('a')

    def test_clone_proven_names_index(self):
        entry = self.released_clone()
        rel = 'backup.py'
        self.publish_media({rel: 'a'})
        self.eligible(entry)
        path = self.repo / rel
        for flag in ('assume-unchanged', 'skip-worktree'):
            self.repo_git('update-index', '--' + flag, rel)
            self.assert_refused(entry, 'hidden')
            self.repo_git('update-index', '--no-' + flag, rel)
        path.write_text('b')
        self.assert_refused(entry, rel)
        self.repo_git('add', rel)
        self.assert_refused(entry, 'staged')
        self.repo_git('commit', '-m', 'local')
        self.assert_refused(entry, 'not proven')
        self.repo_git('push', str(self.remote), 'main')
        self.repo_git('config', 'core.fileMode', 'false')
        path.chmod(0o755)
        self.assert_refused(entry, rel)
        path.unlink()
        path.symlink_to('b')
        self.assert_refused(entry, rel)

    def test_review_clone_proven_names_bundle(self):
        entry = self.review_clone()
        self.put_tree(self.repo, {'backup.md': 'a', 'SessionTest.py': 'b'})
        self.repo_git('add', '.')
        self.repo_git('commit', '-m', 'local')
        self.assert_refused(entry, 'not proven')
        bundle = str(self.home / 'history.bundle')
        self.repo_git('bundle', 'create', bundle, '--all')
        self.eligible(dict(entry, bundles=[bundle]))

    def list_fixture(self, target, *, code=0):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(self.module, 'passwd_home', return_value=str(self.home)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = self.module.main(['--list', str(target)])
        self.assertEqual(result, code, err.getvalue())
        return json.loads(out.getvalue()) if not code else err.getvalue()

    def listed_release(self, target, document=None, *, name='release.json'):
        path = self.home / name
        path.write_text(json.dumps(document or self.list_fixture(target)))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return self.entry(target, 'listed-output', list=str(path), authority=f'Fixture "release {digest}"')

    def listed_tree(self, parent='.build.noindex'):
        self.repo = self.home / 'project'
        self.fixture_git('init', '-q', self.repo)
        (self.repo / '.gitignore').write_text(f'/{parent}/\n')
        return self.put_tree(self.repo / parent / 'run', {
            'backup/tagged.db': 'data', 'sessions/history.jsonl': '{}', 'model.safetensors': 'example'})

    def dead_socket(self, path):
        # The fixture's full path can exceed sockaddr_un.sun_path.
        with contextlib.chdir(path.parent), socket.socket(socket.AF_UNIX) as sock:
            sock.bind(path.name)

    def listed_part(self, row, prefix):
        proof = self.listed_release(self.repo / prefix)
        return dict(row, listed={prefix: proof['list']}, authority=proof['authority'])

    def old_inventory(self, folder, *, accept=None):
        """A list from before store checks. Include links without following them."""
        entries, folders, endings, largest, times = {}, {}, {}, [], []
        for path in [folder, *sorted(folder.rglob('*'))]:
            rel = path.relative_to(folder).as_posix()
            times.append(path.lstat().st_ctime_ns)
            if path.is_symlink():
                kind, data = 'link', os.fsencode(os.readlink(path))
            elif path.is_file():
                kind, data = 'file', path.read_bytes()
                largest.append(dict(path=rel, bytes=len(data)))
            else:
                kind, data = 'directory', b''
            entries[rel] = dict(type=kind, size=len(data), sha256=hashlib.sha256(data).hexdigest())
            if kind != 'directory':
                for group, key in ((folders, rel.split('/')[0] if '/' in rel else '.'), (endings, path.suffix)):
                    pair = group.setdefault(key, dict(count=0, bytes=0))
                    pair['count'] += 1
                    pair['bytes'] += len(data)
        stats = [path.lstat() for path in (folder, *folder.rglob('*'))]
        logical = sum(info.st_size for info in stats if not stat.S_ISDIR(info.st_mode))
        allocated = sum({(info.st_dev, info.st_ino): info.st_blocks * 512 for info in stats}.values())
        summary = dict(logical_bytes=logical, allocated_bytes=allocated,
                       folders=folders, endings=endings, oldest=min(times), newest=max(times),
                       largest=sorted(largest, key=lambda item: -item['bytes'])[:10])
        doc = dict(path=str(folder), entries=entries, summary=summary)
        if accept:
            doc['accept'] = {accept: entries[accept]['sha256']}
        return self.listed_release(folder, doc)

    def listed_bare(self, borrow):
        folder = self.listed_tree()
        self.eligible(self.old_inventory(folder))
        store = folder / 'remote.git'
        self.repo_git('init', '--bare', '--template=', '-b', 'main', str(store))
        self.repo_git('add', '.gitignore')
        self.repo_git('-c', 'user.name=Fixture', '-c', 'user.email=f@example.org', 'commit', '-m', 'first')
        # Only the bare repository receives the next commit.
        tree = self.repo_git('rev-parse', 'HEAD^{tree}').strip().decode()
        self.repo_git('push', str(store), 'HEAD:main')
        oid = self.repo_git('-C', str(store), '-c', 'user.name=Fixture', '-c', 'user.email=f@example.org',
                            'commit-tree', tree, '-m', 'only copy').strip().decode()
        self.repo_git('-C', str(store), 'update-ref', 'refs/heads/main', oid)
        if borrow:
            self.put_tree(self.repo, {'.git/objects/info/alternates': str(store / 'objects') + '\n'})
            self.repo_git('update-ref', 'refs/heads/side', oid)
        row = self.old_inventory(folder)
        with self.subTest(phase='proof'):
            self.assertIn(str(store), self.assert_refused(row, 'Git store').stdout)
        with self.subTest(phase='list'):
            self.assertIn(str(store), self.list_fixture(folder, code=2))
        self.repo_git('-C', str(self.repo if borrow else store), 'cat-file', '-e', oid)

    def test_repair2_borrowed_store(self):
        self.listed_bare(True)

    def test_repair2_bare_repo(self):
        self.listed_bare(False)

    def test_repair2_clone_store(self):
        row = self.review_clone()
        folder = self.put_tree(self.repo / 'dist', {'renamed/hEaD': 'ref', 'renamed/data/sample': 'output'})
        self.eligible(self.listed_part(row, 'dist'))
        (folder / 'renamed/data').rename(folder / 'renamed/ObJecTs')
        proof = self.old_inventory(folder)
        result = self.assert_refused(dict(row, listed={'dist': proof['list']}, authority=proof['authority']), 'Git store')
        self.assertIn('renamed', result.stdout)
        self.assertIn('renamed', self.list_fixture(folder, code=2))

    def test_repair2_fragments(self):
        root = self.listed_tree()
        for i, rel in enumerate(('ObjEcts/Info/ALTERNATES', 'pack/sub/a.PACK', 'oBjects/a.Idx', 'PaCk/a.midx',
                                 'objects/AF/' + 'E' * 38, 'objects/loose/12/' + 'b' * 62)):
            with self.subTest(rel=rel):
                folder = self.put_tree(root / str(i), {'data/' + Path(rel).name: 'sample'})
                self.eligible(self.old_inventory(folder))
                self.put_tree(folder, {rel: 'sample'})
                self.assertIn(rel, self.assert_refused(self.old_inventory(folder), 'Git store').stdout)
                self.assertIn(rel, self.list_fixture(folder, code=2))
                self.assertIn(rel, self.list_fixture(folder / rel, code=2))
                (folder / rel).unlink()

    def check_renamed_store(self, target):
        with self.subTest(target=target, phase='list'):
            self.assertIn('Git store file', self.list_fixture(target, code=2))
        with self.subTest(target=target, phase='preview'):
            self.assert_refused(self.old_inventory(target), 'Git store file')

    def test_repair4_outside_borrower(self):
        folder = self.listed_tree()
        live = self.home / 'scratch-work/proj'
        self.fixture_git('init', '-q', '--template=', live)
        (live / 'file').write_text('only copy')
        self.commit_all(live)
        oid = self.repo_git('-C', live, 'rev-parse', 'HEAD').strip().decode()
        store = folder / 'objs'
        (live / '.git/objects').rename(store)
        self.put_tree(live, {'.git/objects/info/alternates': str(store) + '\n'})
        commit = store / oid[:2] / oid[2:]
        self.assertTrue(commit.is_file())
        self.fixture_git('-C', live, 'cat-file', '-e', 'HEAD^{commit}')
        self.check_renamed_store(folder)
        self.assertTrue(commit.is_file())
        self.fixture_git('-C', live, 'cat-file', '-e', 'HEAD^{commit}')

    def test_repair4_renamed_fragments(self):
        root = self.listed_tree()
        for i, rel in enumerate(('ab/' + 'f' * 38, 'AF/' + 'E' * 62, 'info/alternates')):
            store = self.put_tree(root / str(i) / 'objs', {rel: 'sample'})
            self.check_renamed_store(store)
            self.check_renamed_store((store / rel).parent)

    def test_repair4_cache_twins(self):
        folder = self.put_tree(self.listed_tree() / 'objs', {
            'ab/' + 'f' * 64: 'cache', 'ab/' + 'f' * 38 + '-d': 'cache',
            'abc/' + 'f' * 38: 'cache', 'data/alternates': 'cache'})
        result = self.apply_with([self.listed_release(folder)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(folder.exists())

    def test_repair5_linked_stores(self):
        self.check_linked_stores(('fanout', 'files', 'pack', 'objects', 'inbound'))

    def check_linked_stores(self, cases):
        root = self.listed_tree()
        for case in cases:
            with self.subTest(case=case):
                folder = root / f'case-{case}'
                folder.mkdir()
                live = self.home / 'scratch-work' / case
                self.fixture_git('init', '-q', '--template=', live)
                (live / 'file').write_text('only copy')
                self.commit_all(live)
                objects = live / '.git/objects'
                store = folder / ('objects' if case == 'objects' else 'objs')
                if case in ('pack', 'inbound'):
                    self.fixture_git('-C', live, 'repack', '-adq')
                    self.fixture_git('-C', live, 'prune-packed')
                    if case == 'inbound':
                        packs = (objects / 'pack').rename(folder / 'p')
                        (objects / 'pack').symlink_to(packs)
                        # Keep Git's lookup names as links alone.
                        for ext, name in (('pack', 'a.bin'), ('idx', 'b.bin')):
                            path = next(packs.glob('*.' + ext))
                            path.rename(packs / name)
                            path.symlink_to(name)
                    else:
                        store.mkdir()
                        (objects / 'pack').rename(store / 'p')
                        (store / 'pack').symlink_to('p')
                else:
                    objects.rename(store)
                    if case in ('files', 'padded'):
                        (store / 'blobs').mkdir()
                        for i, path in enumerate(sorted(store.glob('??/*'))):
                            if case == 'padded':
                                path.chmod(0o600)
                                path.write_bytes(self.padded_object(path.read_bytes()))
                            path.rename(store / 'blobs' / f'b{i}')
                            path.symlink_to(f'../blobs/b{i}')
                    else:
                        for i, path in enumerate(sorted(store.glob('??'))):
                            path.rename(store / f'q{i}')
                            path.symlink_to(f'q{i}')
                if case != 'inbound':
                    self.put_tree(live, {'.git/objects/info/alternates': str(store) + '\n'})
                self.fixture_git('-C', live, 'cat-file', '-e', 'HEAD^{commit}')
                before = set(folder.rglob('*'))
                self.check_renamed_store(folder)
                self.assertEqual(set(folder.rglob('*')), before)
                self.fixture_git('-C', live, 'cat-file', '-e', 'HEAD^{commit}')

    @staticmethod
    def padded_object(data):
        # Empty non-final stored blocks after the zlib header delay all output past 64 KiB.
        return data[:2] + b'\x00\x00\x00\xff\xff' * 13200 + data[2:]

    def test_repair6_linked_stores(self):
        self.check_linked_stores(('padded',))

    def test_repair6_single_file(self):
        path = self.listed_tree() / 'data.bin'
        data = self.padded_object(zlib.compress(b'blob 1\0x'))
        path.write_bytes(data)
        self.check_renamed_store(path)
        self.assertEqual(path.read_bytes(), data)

    def test_repair6_twins(self):
        folder = self.listed_tree()
        (folder / 'short').write_bytes(zlib.compress(b'bl'))
        large = zlib.compress(b'ordinary text' * 6000, level=0)
        self.assertGreater(len(large), 65536)
        (folder / 'large').write_bytes(large)
        result = self.apply_with([self.listed_release(folder)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(folder.exists())

    def test_repair5_single_files(self):
        path = self.listed_tree() / 'data.bin'
        for data in (zlib.compress(b'blob 1\0x'), zlib.compress(b'tree 0\0'), zlib.compress(b'commit 0\0'),
                     zlib.compress(b'tag 0\0'), b'PACK\0\0\0\2', b'PACK\0\0\0\3', b'\xfftOc', b'MIDX'):
            path.write_bytes(data)
            self.check_renamed_store(path)
            self.assertEqual(path.read_bytes(), data)

    def test_repair5_clone(self):
        row = self.review_clone()
        folder = self.repo / 'dist'
        folder.mkdir()
        for data in (zlib.compress(b'blob 1\0x'), b'PACK\0\0\0\2'):
            with self.subTest(data=data):
                (folder / 'data.bin').write_bytes(data)
                proof = self.old_inventory(folder)
                entry = dict(row, listed={'dist': proof['list']}, authority=proof['authority'])
                self.assert_refused(entry, 'Git store file')
                self.assertTrue((folder / 'data.bin').exists())
                self.assertIn('Git store file', self.list_fixture(folder, code=2))

    def test_repair5_accept(self):
        folder = self.listed_tree()
        (folder / 'example.js').write_bytes(b'PACK\0\0\0\2 ghp_' + b'x' * 24)
        self.assert_refused(self.old_inventory(folder, accept='example.js'), 'Git store file')

    def test_repair5_twins(self):
        folder = self.listed_tree()
        for i, data in enumerate((zlib.compress(b'ordinary'), zlib.compress(b'blob of text'),
                                  b'\x78\x9c\xff', b'PACK lunch', b'', b'x')):
            (folder / str(i)).write_bytes(data)
        result = self.apply_with([self.listed_release(folder)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(folder.exists())

    def test_repair3_deep_borrower_search(self):
        row = self.listed_release(self.listed_tree())
        deep = self.home / 'Gits'
        deep.mkdir()
        for _ in range(400):
            deep /= 'd'
            deep.mkdir()
        original = resource.getrlimit(resource.RLIMIT_NOFILE)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (256, original[1]))
            self.eligible(row)
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, original)

    def test_repair3_open_file_limits(self):
        row = self.listed_release(self.listed_tree())
        for soft, hard, expected in ((256, 512, 512), (256, resource.RLIM_INFINITY, 10240),
                                     (256, 20000, 10240), (12000, 20000, None), (256, 256, None)):
            with self.subTest(soft=soft, hard=hard), \
                    mock.patch.object(resource, 'getrlimit', return_value=(soft, hard)), \
                    mock.patch.object(resource, 'setrlimit', side_effect=ValueError) as change:
                self.eligible(row)
                if expected is None:
                    change.assert_not_called()
                else:
                    change.assert_called_once_with(resource.RLIMIT_NOFILE, (expected, hard))

    def test_repair3_borrower_after_preview(self):
        folder = self.listed_tree()
        store = folder / 'renamed'
        store.mkdir()
        row = self.listed_release(folder)
        other = self.put_tree(folder.parent / 'other', {'out': 'data'})
        rows = [self.listed_release(other, name='other.json'), row]
        preview = self.run_tool(rows)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * 2, preview.stdout)
        self.put_tree(self.repo, {'.git/objects/info/alternates': str(store) + '\n'})
        result = self.run_tool(rows, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('borrows', result.stderr)
        self.assertTrue(other.is_dir())
        self.assertTrue(store.is_dir())
        self.assert_refused(row, 'alternates')
        (self.repo / '.git/objects/info/alternates').unlink()
        self.assertEqual(self.apply_with(rows).returncode, 0)

    def test_repair3_shared_borrower_search(self):
        folder = self.listed_tree()
        other = self.put_tree(folder.parent / 'other', {'out': 'data'})
        third = self.put_tree(folder.parent / 'third', {'out': 'data'})
        rows = [self.listed_release(path, name=path.name + '.json') for path in (folder, other, third)]
        with mock.patch.object(self.module, 'scan_clone_borrowers', wraps=self.module.scan_clone_borrowers) as scan, \
                mock.patch.object(self.module, 'check_listed_store', wraps=self.module.check_listed_store) as shape:
            preview = self.run_tool(rows)
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * 3, preview.stdout)
            self.assertEqual(scan.call_args_list, [mock.call(self.home, self.repo)])
            scan.reset_mock()
            shape.reset_mock()
            result = self.run_tool(rows, '--apply', '--preview', self.preview_id(preview))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(scan.call_args_list, [mock.call(self.home, self.repo)])
            checked = [call.args[3] for call in shape.call_args_list]
            for row in rows:
                self.assertEqual(checked.count(row['path']), 2)
                self.assertFalse(Path(row['path']).exists())

    def newer_shallow_keeper(self, *, gap):
        row = self.review_clone(build=None)
        parent = self.new_tip()
        self.repo_git('push', str(self.remote), 'main')
        # Advance only the fixture origin, then give the keeper just its newest tip.
        remote = ('-C', str(self.remote))
        for _ in range(2 if gap else 1):
            tip = self.repo_git(*remote, '-c', 'user.name=Fixture', '-c', 'user.email=f@example.org',
                                'commit-tree', 'main^{tree}', '-p', 'main', '-m', 'later').strip().decode()
            self.repo_git(*remote, 'update-ref', 'refs/heads/main', tip)
        self.repo_git('-C', str(self.peer), 'fetch', '--depth=1', str(self.remote), 'main:refs/heads/latest')
        self.assertEqual((self.peer / '.git/shallow').read_text().strip(), tip)
        self.assertEqual(self.repo_git('rev-parse', 'HEAD').strip().decode(), parent)
        missing = self.repo_git(*remote, 'rev-parse', 'main^').strip().decode()
        self.assertEqual(missing == parent, not gap)
        absent = [(self.repo, tip), (self.peer, missing)]
        if gap:
            absent.append((self.repo, missing))
        for repo, oid in absent:
            result = subprocess.run(['git', 'cat-file', '-e', oid], cwd=repo, env=self.fixture_git_env(),
                                    capture_output=True)
            self.assertEqual(result.returncode, 1)
        return row

    def test_repair3_newer_shallow_keeper(self):
        row = self.newer_shallow_keeper(gap=False)
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.repo.exists())
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 0)
        self.assertFalse((self.peer / '.git/objects/info/alternates').exists())

    def test_repair3_missing_parent(self):
        row = self.newer_shallow_keeper(gap=True)
        self.assert_refused(row, 'complete Git history not proven')
        self.assertTrue(self.tracked.exists())

    def shallow_trial(self):
        row = self.review_clone(build=None)
        parent = self.new_tip()
        self.repo_git('commit', '--allow-empty', '-m', 'third')
        self.repo_git('-C', str(self.peer), 'fetch', '--depth=1', str(self.repo), 'HEAD:refs/heads/trial')
        self.assertEqual(self.repo_git('-C', str(self.peer), 'rev-parse', '--is-shallow-repository'), b'true\n')
        return row, parent

    def test_repair2_keeper_shallow(self):
        row, parent = self.shallow_trial()
        for count in (0, 1):
            with self.subTest(count=count):
                result = self.assert_refused(dict(row, reflog_only=count), 'not proven')
                self.assertNotIn('expected reflog_only', result.stdout)
                self.assertIn(self.repo_git('rev-parse', 'HEAD').strip().decode(), result.stdout)
        self.assertIn(parent, self.repo_git('rev-list', 'HEAD').decode())
        self.repo_git('push', str(self.remote), 'main')
        self.eligible(row)

    def test_repair2_keeper_shallow_apply(self):
        row, parent = self.shallow_trial()
        row['reflog_only'] = 1
        preview = self.run_tool([row])
        applied = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertNotEqual(applied.returncode, 0, applied.stdout)
        self.assertTrue(self.tracked.exists())
        self.repo_git('cat-file', '-e', parent)
        self.repo_git('push', str(self.remote), 'main')
        self.assertEqual(self.apply_with([dict(row, reflog_only=0)]).returncode, 0)

    def test_repair2_shallow_published(self):
        row, _ = self.shallow_trial()
        self.repo_git('push', str(self.remote), 'main')
        self.repo_git('tag', '-a', 'trial', '-m', 'local')
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'tag', 'trial')
        self.assert_refused(row, 'release_tags')
        result = self.apply_with([dict(row, release_tags=['trial'])])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.repo.exists())
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 0)

    def test_repair2_shallow_target(self):
        row = self.released_clone()
        parent = self.new_tip()
        self.repo_git('commit', '--allow-empty', '-m', 'third')
        self.repo_git('push', str(self.remote), 'main')
        (self.repo / '.git/shallow').write_bytes(self.repo_git('rev-parse', 'HEAD'))
        self.assert_refused(dict(row, reflog_only=1), 'expected reflog_only=0')
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.repo.exists())
        self.fixture_git('-C', self.remote, 'cat-file', '-e', parent)

    def check_ref_parent(self, tag):
        row = self.review_clone(build=None) if tag else self.released_clone()
        self.repo_git('checkout', '--detach')
        parent = self.new_tip()
        self.repo_git('commit', '--allow-empty', '-m', 'third')
        self.repo_git('push', str(self.remote), 'HEAD:refs/heads/published')
        if tag:
            self.repo_git('tag', 'trial')
            self.repo_git('checkout', 'main')
        self.eligible(row)
        # Simulate a proof that stops at the tip, independently of the shallow-file guard.
        walk = self.module.origin_objects
        with mock.patch.object(self.module, 'origin_objects',
                               side_effect=lambda *args, **kwargs: walk(*args, **kwargs) - {parent.encode()}):
            result = self.assert_refused(dict(row, reflog_only=1), 'not proven')
            self.assertIn(parent, result.stdout)
            self.assertNotIn('expected reflog_only', result.stdout)

    def test_repair2_tag_parent(self):
        self.check_ref_parent(True)

    def test_repair2_detached_parent(self):
        self.check_ref_parent(False)

    def test_repair2_login(self):
        folder = self.listed_tree()
        value = 'x' * 8
        for key in ('client_secret', 'refresh_token', 'private_key', 'aws_secret_access_key'):
            for data in (json.dumps([{'nested': {key: value}}]), f'{key.upper()} = "{value}"'):
                with self.subTest(key=key, form=data[0]):
                    file = folder / 'sample.txt'
                    file.write_text(data.replace(value, '<example>'))
                    self.eligible(self.listed_release(folder))
                    file.write_text(data)
                    result = self.assert_refused(self.listed_release(folder), file.name)
                    self.assertIn(key, result.stdout.lower())
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_repair3_login_code(self):
        file = self.listed_tree() / 'sample.py'
        expressions = ('refresh_token', 'creds.refresh_token', 'get_token()', 'data["refresh_token"]',
                       'str | None', 'os.environ["refresh_token"]', 'process.env.X', '${VAR}',
                       'a_very_long_variable_name', 'read_remote_token_v2()', 'settings_v2.refresh_token',
                       'a' * 18 + '1')
        file.write_text('"refresh_token": creds.refresh_token,')
        self.eligible(self.listed_release(file))
        lines = ['"private_key": "private_key",',
                 'client_secret = "<example>"', 'refresh_token = "1234567"']
        for expr in expressions:
            lines.extend((f'refresh_token = {expr}', f'refresh_token: {expr}', f'"refresh_token": {expr},'))
        file.write_text('\n'.join(lines))
        self.eligible(self.listed_release(file))
        file.write_text(json.dumps({'refresh_token': 'refresh_token', 'client_secret': 12345678,
                                    'private_key': None, 'aws_secret_access_key': '<example>'}))
        self.eligible(self.listed_release(file))

    def test_repair3_login_literals(self):
        file = self.listed_tree() / 'sample.py'
        value = 'a' * 8
        for i, text in enumerate((f'refresh_token: "{value}"', f"'refresh_token': '{value}',",
                                  f'"refresh_token": "{value}",', f'refresh_token = "{value}"',
                                  f"refresh_token = '{value}'", f'{{"refresh_token": "{value}"}}',
                                  f'client_secret =\nrefresh_token = "{value}"')):
            with self.subTest(form=i):
                file.write_text(text.replace(value, 'refresh_token'))
                self.eligible(self.listed_release(file))
                file.write_text(text)
                result = self.assert_refused(self.listed_release(file), 'refresh_token')
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_repair3_login_bare(self):
        file = self.listed_tree() / 'sample.txt'
        for key in ('client_secret', 'refresh_token', 'private_key', 'aws_secret_access_key'):
            for sep, mark in (('=', '1'), (':', '/'), (':', '-')):
                with self.subTest(key=key, sep=sep, mark=mark):
                    value = 'a' * 10 + mark + 'b' * 9
                    file.write_text(f'{key} {sep} {value[:-1]}')
                    self.eligible(self.listed_release(file))
                    file.write_text(f'{key} {sep} {value}')
                    result = self.assert_refused(self.listed_release(file), key)
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_repair2_login_boundary(self):
        row = self.review_clone()
        file = self.repo / 'dist/sample.json'
        file.parent.mkdir()
        file.write_text('refresh_token: str\nclient_secret = ""\nprivate_key = <example>\n')
        self.eligible(self.listed_part(row, 'dist'))
        file.write_text(json.dumps({'refresh_token': '', 'client_secret': '1234567', 'private_key': '<example>'}))
        self.eligible(self.listed_part(row, 'dist'))
        data = b'{"refresh\\u005ftoken": "12345678"}'
        file.write_bytes(data.rjust(1 << 20))
        self.assert_refused(self.listed_part(row, 'dist'), 'refresh_token')
        file.write_text('{}')
        file.rename(file.with_name('application_default_credentials.json'))
        self.assert_refused(self.listed_part(row, 'dist'), 'application_default_credentials.json')

    def test_repair2_login_name(self):
        folder = self.listed_tree()
        path = folder / 'application_default_credentials.json'
        path.write_text(json.dumps(dict(client_secret='a' * 28, refresh_token='b' * 90)))
        self.assert_refused(self.listed_release(folder), path.name)
        path.write_text('{}')
        self.assert_refused(self.listed_release(folder), path.name)
        path.rename(folder / 'sample.json')
        self.eligible(self.listed_release(folder))

    def test_repair_keeper_config(self):
        row = self.review_clone()
        self.repo_git('-C', str(self.peer), 'config', 'core.hooksPath', '.husky/_')
        self.eligible(row)
        for repo, key in ((self.peer, 'core.fsmonitor'), (self.repo, 'core.hooksPath'),
                          (self.repo, 'diff.external')):
            self.repo_git('-C', str(repo), 'config', key, 'example')
            result = self.assert_refused(row, str(repo / '.git/config'))
            self.assertIn(key.lower(), result.stdout.lower())
            self.repo_git('-C', str(repo), 'config', '--unset', key)

    def test_repair_fsmonitor(self):
        row = self.released_clone()
        folder = self.repo / '.git/fsmonitor--daemon'
        cookies = folder / 'cookies'
        cookies.mkdir(parents=True)
        ipc = folder.with_suffix('.ipc')
        ipc.touch()
        self.assert_refused(row, ipc.name)
        ipc.unlink()
        self.dead_socket(ipc)
        self.eligible(row)
        for bad in (folder / 'other', cookies / 'cookie'):
            bad.write_text('not empty')
            self.assert_refused(row, bad.name)
            bad.unlink()
        (cookies / 'cookie').mkdir()
        self.assert_refused(row, 'cookie')
        (cookies / 'cookie').rmdir()
        (cookies / 'cookie').touch()
        self.stub('lsof', f'echo "n{ipc}"; exit 0')
        self.assert_refused(row, 'fsmonitor--daemon stop')
        self.stub('lsof', 'exit 1')
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(ipc.exists())

    def test_repair_socket(self):
        folder = self.listed_tree()
        path = folder / 'fixture.sock'
        self.dead_socket(path)
        doc = self.list_fixture(folder)
        self.assertEqual(doc['entries'][path.name], {'type': 'socket', 'size': 0})
        row = self.listed_release(folder, doc)
        self.stub('lsof', f'test "$2" = -U || exit 1\necho "n{path}"')
        self.assert_refused(row, path.name)
        self.stub('lsof', 'exit 1')
        self.eligible(row)
        path.unlink()
        path.touch()
        self.assert_refused(row, path.name)
        path.unlink()
        self.dead_socket(path)
        self.assertEqual(self.apply_with([self.listed_release(folder)]).returncode, 0)
        self.assertFalse(path.exists())

    def test_repair_socket_in_clone(self):
        row = self.review_clone()
        folder = self.put_tree(self.repo / 'dist', {'result': 'test'})
        self.dead_socket(folder / 'h.sock')
        self.assert_refused(row, 'h.sock')
        row = self.listed_part(row, 'dist')
        self.eligible(row)
        self.stub('lsof', 'test "$2" = -U || exit 1\necho "nh.sock"')
        self.assert_refused(row, 'h.sock')

    def test_repair_sidecars(self):
        folder = self.listed_tree()
        data = b'SQLite format 3\0\x10\x00'.ljust(32768, b'\0')
        for suffix in ('-shm', '-wal', '-journal', ''):
            contents = data if suffix else b'\0' * 32768
            self.put_tree(self.home / '.local/share', {'state.sqlite' + suffix: contents})
            (folder / ('trial.db' + suffix)).write_bytes(contents)
        self.eligible(self.listed_release(folder))
        (folder / 'trial.db').write_bytes(data)
        self.eligible(self.listed_release(folder))
        (self.home / '.local/share/state.sqlite').write_bytes(data)
        self.assert_refused(self.listed_release(folder), 'trial.db')

    def test_repair_macho(self):
        folder = self.listed_tree()
        header = bytes.fromhex('cffaedfe 0c000001 00000000 02000000') + bytes(16)
        sample = header + b' ghp_' + b'x' * 24
        for name, data, ok in [('tool', sample, True), ('tool', sample[4:], False),
                               ('tool', sample + b'\n-----BEGIN ' + b'PRIVATE KEY-----', False),
                               ('auth.json', sample, False), ('password', sample, False)]:
            path = folder / name
            path.write_bytes(data)
            doc = self.list_fixture(folder)
            self.assert_refused(self.listed_release(folder, doc), name)
            doc['accept'] = {name: '0' * 64}
            self.assert_refused(self.listed_release(folder, doc), name)
            doc['accept'][name] = doc['entries'][name]['sha256']
            row = self.listed_release(folder, doc)
            if ok:
                self.eligible(row)
            else:
                self.assert_refused(row, name)
            path.unlink()

    @staticmethod
    def key_marker():
        return b'-' * 5 + b'BEGIN ' + b'PRIVATE' + b' KEY' + b'-' * 5 + b' invented fixture'

    def key_program(self, payload=None):
        """Little-endian arm64 executable with one __TEXT segment and an LC_MAIN entry."""
        header = struct.pack('<8I', 0xfeedfacf, 0x0100000c, 0, 2, 2, 72 + 24, 0, 0)
        entry = len(header) + 72 + 24
        body = bytes.fromhex('00008052 c0035fd6') + (self.key_marker() if payload is None else payload)
        size = entry + len(body)
        segment = struct.pack('<II16s4Q4I', 0x19, 72, b'__TEXT', 0x100000000, size, 0, size, 5, 5, 0, 0)
        return header + segment + struct.pack('<IIQQ', 0x80000028, 24, entry, 0) + body

    @staticmethod
    def key_universal(thin, *, gap=b'', offset=4096, copies=1):
        table = struct.pack('>II', 0xcafebabe, copies)
        table += struct.pack('>5I', 0x0100000c, 0, offset, len(thin), 12) * copies
        return table.ljust(offset - len(gap), b'\0') + gap + thin

    def key_release(self, target, *names):
        row = self.listed_release(target)
        return dict(row, key_text=list(names or [target.name]),
                    authority=row['authority'].replace('release', 'release key text'))

    def test_key_text_programs(self):
        folder = self.put_tree(self.home / 'scratch', {
            'bin/tool': self.key_program(self.key_marker() + b'PuTTY-' + b'User-Key-File-' + b'2: fixture'),
            'universal': self.key_universal(self.key_program())})
        row = self.key_release(folder, 'bin/tool', 'universal')
        preview = self.eligible(row)
        expected = {'bin/tool': ['PuTTY private key', 'armored private key'], 'universal': ['armored private key']}
        self.assertIn('bin/tool', preview.stdout)
        self.assertIn('armored private key', preview.stdout)
        pid = self.preview_id(preview)
        record = (self.receipts_path().parent / 'previews' / f'{pid}.json').read_text()
        self.assertEqual(json.loads(record)['entries'][0]['key_text'], expected)
        result = self.run_tool([row], '--apply', '--preview', pid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(folder.exists())
        receipts = self.receipts()
        self.assertEqual([r['verdict'] for r in receipts], ['ELIGIBLE', 'STARTED', 'REMOVED'])
        for receipt in receipts:
            self.assertEqual(receipt['key_text'], expected)
        output = preview.stdout + record + json.dumps(receipts)
        self.assertNotIn('invented fixture', output)
        self.assertNotIn(hashlib.sha256(self.key_marker()).hexdigest(), output)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS system program')
    def test_key_text_system_program(self):
        with open('/bin/ls', 'rb') as program:
            fd = program.fileno()
            self.assertTrue(self.module.listed_macho(program.read(65536), os.fstat(fd).st_size, program_fd=fd))

    def assert_key_program_refused(self, data):
        file = self.put_tree(self.home / 'scratch', {'tool': data}) / 'tool'
        result = self.assert_refused(self.key_release(file), 'Mach-O')
        self.assertNotIn('invented fixture', result.stdout + result.stderr + json.dumps(self.receipts()))

    def test_key_text_bare_header(self):
        header = self.key_program()[:16] + bytes(16)
        block = self.key_marker().replace(b' invented', b'\ninvented')
        block += b'\n' + b'-' * 5 + b'END ' + b'PRIVATE' + b' KEY' + b'-' * 5
        self.assert_key_program_refused(header + block)

    def test_key_text_after_segment(self):
        self.assert_key_program_refused(self.key_program(b'') + self.key_marker())

    def test_key_text_universal_gap(self):
        self.assert_key_program_refused(self.key_universal(
            self.key_program(b''), gap=self.key_marker(), offset=2 * self.module.SCAN_CHUNK))

    def test_key_text_after_slice(self):
        self.assert_key_program_refused(self.key_universal(self.key_program(b'')) + self.key_marker())

    def test_key_text_overlapping_slices(self):
        self.assert_key_program_refused(self.key_universal(self.key_program(), copies=2))

    def test_key_text_no_entry_point(self):
        program = self.key_program()
        # Replace LC_MAIN with LC_UUID, another 24-byte command.
        self.assert_key_program_refused(program[:104] + struct.pack('<I', 0x1b) + program[108:])

    def test_key_text_segment_overrun(self):
        program = self.key_program()
        self.assert_key_program_refused(program[:80] + struct.pack('<Q', len(program) + 1) + program[88:])

    def test_key_text_text_segment(self):
        program = self.key_program()
        with self.subTest(name='missing'):
            self.assert_key_program_refused(program.replace(b'__TEXT', b'__DATA'))
        with self.subTest(name='nonzero offset'):
            self.assert_key_program_refused(program[:72] + struct.pack('<QQ', 1, len(program) - 1) + program[88:])

    def test_key_text_command_limits(self):
        program = self.key_program()
        for count, size in ((100000, 800000), (2, 2 ** 21)):
            with self.subTest(count=count), mock.patch.object(os, 'pread', wraps=os.pread) as read:
                data = program[:16] + struct.pack('<II', count, size) + program[24:] + bytes(size)
                self.assert_key_program_refused(data)
                self.assertFalse(any(call.args[1] >= size for call in read.call_args_list))

    def test_key_text_command_bounds(self):
        program = self.key_program()
        for name, offset, value in (('absurd count', 16, 0xffffffff), ('short segment', 36, 8),
                                    ('overrun', 36, 128), ('misaligned', 36, 71), ('empty command', 108, 0)):
            with self.subTest(name=name):
                self.assert_key_program_refused(program[:offset] + struct.pack('<I', value) + program[offset + 4:])

    def test_key_text_disk(self):
        machine = self.home / '.local/state/terminal-mac-tmac-m4/machines/test'
        machine.mkdir(parents=True)
        disk = machine / 'disk.img'
        with disk.open('wb') as stream:
            stream.seek(2 ** 30 - len(self.key_marker()))
            stream.write(self.key_marker())
        row = self.key_release(disk)
        self.assert_refused(row, 'in large')
        self.eligible(dict(row, large=['disk.img']))
        self.assertEqual(self.receipts()[-1]['key_text'], {'disk.img': ['armored private key']})

    def test_key_text_wrong_disk_folder(self):
        disk = self.home / '.local/state/terminal-mac-tmac-m4/machines/test/extra/disk.img'
        disk.parent.mkdir(parents=True)
        disk.write_bytes(self.key_marker())
        with disk.open('ab') as stream:
            stream.truncate(2 ** 30)
        self.assert_refused(dict(self.key_release(disk), large=['disk.img']), 'machine folder')

    def test_key_text_small_disk(self):
        folder = self.home / '.local/state/terminal-mac-tmac-m4/machines/test'
        self.put_tree(folder, {'disk.img': self.key_marker()})
        self.assert_refused(self.key_release(folder, 'disk.img'), 'at least 1 GiB')

    def test_key_text_quote(self):
        file = self.put_tree(self.home / 'scratch', {'tool': self.key_program()}) / 'tool'
        row = self.listed_release(file)
        for extra in ('', ' "key text"', ' "monkey text"'):
            self.assert_refused(dict(row, key_text=['tool'], authority=row['authority'] + extra),
                                'SHA-256 must say key text')

    def test_key_text_paths(self):
        file = self.put_tree(self.home / 'scratch', {'tool': self.key_program()}) / 'tool'
        row = self.key_release(file)
        for value, reason in (('tool', 'distinct relative'), (['tool', 'tool'], 'distinct relative'),
                              (['../tool'], 'invalid'), (['./tool'], 'invalid'), (['.'], 'invalid'),
                              (['TOOL'], 'unnecessary')):
            with self.subTest(value=value):
                self.assert_refused(dict(row, key_text=value), reason)

    def test_key_text_file_kinds(self):
        program = self.key_program()
        for name, data, reason in (
                ('plain', self.key_marker(), 'Mach-O'),
                ('fake', program[:4] + self.key_marker(), 'Mach-O'),
                ('object', program[:12] + b'\1' + program[13:], 'Mach-O'),
                ('bad-slice', bytes.fromhex('cafebabe 00000001 0100000c 00000000 0000001c 00000020 00000000')
                 + bytes(32) + self.key_marker(), 'Mach-O'),
                ('tool.crt', program, 'certificate name'),
                ('tool.json', program, 'file type'),
                ('data.json', b'{"value":"' + self.key_marker() + b'"}', 'file type'),
                ('tool.txt', program, 'file type'),
                ('tool.db', program, 'file type'),
                ('tool.zip', program, 'file type'),
                ('tool', self.key_program(b''), 'unnecessary key_text')):
            with self.subTest(name=name):
                file = self.put_tree(self.home / 'scratch', {name: data}) / name
                self.assert_refused(self.key_release(file), reason)

    def test_key_text_link(self):
        folder = self.home / 'scratch'
        folder.mkdir()
        (folder / 'tool').symlink_to('missing')
        self.assert_refused(self.key_release(folder, 'tool'), 'file type')

    def test_key_text_places(self):
        program = self.key_program()
        for parent in ('.build.noindex', 'docs.local', '.config/cmux-m-01'):
            folder = self.home / parent if parent.startswith('.config/') else self.listed_tree(parent)
            with self.subTest(folder=folder):
                file = self.put_tree(folder, {'tool': program}) / 'tool'
                row = self.key_release(file)
                row['authority'] = row['authority'].replace('release', 'release notes')
                self.assert_refused(row, 'listed-places.txt')
        root = self.put_tree(self.home / 'scratch', {'Docs.Local/tool': program})
        self.assert_refused(self.key_release(root, 'Docs.Local/tool'), 'docs.local')
        self.assert_refused(self.key_release(root / 'Docs.Local/tool'), 'docs.local')

    def test_key_text_clone(self):
        row = self.released_clone()
        file = self.put_tree(self.repo / 'dist', {'tool': self.key_program()}) / 'tool'
        proof = self.key_release(file)
        row.update(listed={'dist/tool': proof['list']}, key_text=['dist/tool'], authority=proof['authority'])
        self.assert_refused(row, 'unknown field(s): key_text')

    def test_key_text_other_file(self):
        folder = self.put_tree(self.home / 'scratch', {'tool': self.key_program(), 'other': self.key_program()})
        self.assert_refused(self.key_release(folder, 'tool'), 'armored private key (')
        self.assertIn('/other)', self.receipts()[-1]['why'])

    def test_key_text_other_hit(self):
        token = b' ghp_' + b'x' * 24
        for gap in (0, self.module.SCAN_CHUNK):
            with self.subTest(gap=gap):
                data = self.key_program(self.key_marker() + bytes(gap) + token)
                folder = self.put_tree(self.home / 'scratch' / str(gap), {'tool': data})
                row = self.key_release(folder, 'tool')
                preview = self.eligible(row)
                expected = {'tool': ['armored private key', 'provider token']}
                self.assertIn(json.dumps(expected), preview.stdout)
                self.assertEqual(self.receipts()[-1]['key_text'], expected)
                (folder / 'other').write_bytes(token)
                self.assert_refused(self.key_release(folder, 'tool'), 'provider token (')
                self.assertIn('/other)', self.receipts()[-1]['why'])

    def test_key_text_token_only(self):
        token = b' ghp_' + b'x' * 24
        file = self.put_tree(self.home / 'scratch', {'tool': self.key_program(token)}) / 'tool'
        result = self.apply_with([self.key_release(file)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(file.exists())
        for receipt in self.receipts():
            self.assertEqual(receipt['key_text'], {'tool': ['provider token']})
            self.assertNotIn(token.strip().decode(), json.dumps(receipt))

    def test_key_text_accept_overlap(self):
        data = self.key_program(b' ghp_' + b'x' * 24)
        folder = self.put_tree(self.home / 'scratch', {'tool': data})
        for target, rel in ((folder, 'tool'), (folder / 'tool', '.')):
            with self.subTest(rel=rel):
                doc = self.list_fixture(target)
                doc['accept'] = {rel: doc['entries'][rel]['sha256']}
                row = self.listed_release(target, doc)
                row.update(key_text=['tool'], authority=row['authority'].replace('release', 'release key text'))
                self.assert_refused(row, 'both key_text and accept')

    def test_key_text_changed(self):
        file = self.put_tree(self.home / 'scratch', {'tool': self.key_program()}) / 'tool'
        row = self.key_release(file)
        preview = self.eligible(row)
        file.write_bytes(self.key_program(self.key_marker() + b'changed'))
        result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('changed since preview', result.stderr)
        self.assertTrue(file.exists())

    def test_key_text_class_drift(self):
        data = self.key_program(self.key_marker() + b' ghp_' + b'x' * 24)
        file = self.put_tree(self.home / 'scratch', {'tool': data}) / 'tool'
        row = self.key_release(file)
        original = self.module.load_preview

        def other_class(*args):
            plan = original(*args)
            self.assertEqual(plan[0]['key_text'], {'tool': ['armored private key', 'provider token']})
            plan[0]['key_text'] = {'tool': ['armored private key']}
            return plan

        result = self.apply_with([row], [mock.patch.object(self.module, 'load_preview', other_class)])
        self.assertIn('key_text changed', result.stderr)
        self.assertTrue(file.exists())

    def test_repair_origin_label(self):
        row = dict(self.released_clone(), kind='review-clone', kept=str(self.peer))
        for origin in (self.home / 'gone.bundle', self.repo.parent / 'other'):
            self.repo_git('remote', 'set-url', 'origin', str(origin))
            self.eligible(row)
        self.new_tip()
        self.assert_refused(row, 'not proven')

    def test_repair_keeper_refs(self):
        row = self.review_clone(build=None)
        tip = self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/remotes/local/trial')
        self.eligible(row)
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 1)
        self.repo_git('-C', str(self.peer), 'update-ref', '-d', 'refs/remotes/local/trial')
        for ref in ('refs/stash', 'refs/other/branch'):
            self.repo_git('-C', str(self.peer), 'update-ref', ref, tip)
            self.assert_refused(row, 'not proven')
        self.repo_git('-C', str(self.peer), 'tag', 'keep', tip)
        self.eligible(row)
        self.repo_git('-C', str(self.peer), 'tag', '-d', 'keep')
        self.repo_git('-C', str(self.peer), 'checkout', '--detach', tip)
        self.eligible(row)

    def test_repair_keeper_race(self):
        row = self.review_clone(build=None)
        self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        def rename():
            self.repo_git('-C', str(self.peer), 'branch', '-m', 'trial', 'different')
        result = self.apply_with([row], patches=[self.unused_hook(3, rename)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('keeper', result.stderr)
        self.assertTrue(self.tracked.exists())
        def drop():
            self.repo_git('-C', str(self.peer), 'branch', '-D', 'different')
        result = self.apply_with([row], patches=[self.unused_hook(3, drop)])
        self.assertIn('keeper', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_repair_keeper_preview_binding(self):
        row = self.review_clone(build=None)
        self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        preview = self.preview_id(self.eligible(row))
        self.repo_git('-C', str(self.peer), 'branch', '-m', 'trial', 'new-name')
        result = self.run_tool([row], '--apply', '--preview', preview)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_repair_keeper_advanced_origin(self):
        row = self.review_clone(build=None)
        self.repo_git('-C', str(self.peer), '-c', 'user.name=Fixture', '-c', 'user.email=f@example.org',
                      'commit', '--allow-empty', '-m', 'later')
        self.repo_git('-C', str(self.peer), 'push', str(self.remote), 'main')
        self.eligible(row)
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 0)

    def test_repair_keeper_tag(self):
        row = self.review_clone(build=None)
        self.repo_git('tag', '-a', 'trial', '-m', 'kept')
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'tag', 'trial')
        self.eligible(row)
        self.repo_git('-C', str(self.peer), 'tag', '-f', 'trial', self.tip)
        self.assert_refused(row, 'release_tags')
        self.eligible(dict(row, release_tags=['trial']))

    def test_repair_released_needs_origin(self):
        row = self.released_clone()
        self.new_tip()
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        self.assert_refused(row, 'not proven')

    def test_repair_listed_media(self):
        folder = self.listed_tree()
        self.put_tree(folder, {'a.wav': 'recording', 'pkg/data.zip': 'archive'})
        row = self.listed_release(folder)
        self.assert_refused(row, 'a.wav')
        paths = ['a.wav', 'pkg/data.zip']
        for wrong in ('', 'prerecordings', 'recordings" "other'):
            self.assert_refused(dict(row, media=paths, authority=row['authority'].replace('release', wrong)), 'recordings')
        row['authority'] = row['authority'].replace('release', 'release recordings')
        self.assert_refused(dict(row, media=['a.wav']), 'pkg/data.zip')
        self.assert_refused(dict(row, media=paths + ['missing']), 'missing')
        self.assert_refused(dict(row, media=['../a.wav']), 'media')
        self.eligible(dict(row, media=paths))

    def test_repair_demo_history(self):
        row = self.released_clone()
        self.publish_media({'demo.mp3': 'old'})
        self.publish_media({'demo.mp3': 'new'})
        copy = self.put_tree(self.repo / 'dist', {'copy.mp3': 'old'}) / 'copy.mp3'
        self.eligible(self.listed_part(row, 'dist'))
        copy.write_text('unique')
        row = self.listed_part(row, 'dist')
        self.assert_refused(row, 'dist/copy.mp3')
        row.update(media=['dist/copy.mp3'], authority=row['authority'].replace('release', 'recordings'))
        self.eligible(row)

    def test_repair_demo_not_published(self):
        row = self.review_clone()
        self.put_tree(self.repo, {'demo.mp3': 'unpublished', 'dist/copy.mp3': 'unpublished'})
        self.repo_git('add', 'demo.mp3')
        self.repo_git('commit', '-m', 'private demo')
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/trial')
        self.assert_refused(self.listed_part(row, 'dist'), 'dist/copy.mp3')

    def test_repair_bytecode(self):
        row = self.released_clone()
        self.publish_media({'src/session_data.py': 'pass', '.gitignore': '__pycache__/\n'})
        folder = self.put_tree(self.repo / 'src/__pycache__', {'session_data.cpython-312.pyc': b'cache'})
        self.eligible(row)
        for name in ('session_missing.cpython-312.pyc', 'session_data.other.pyc'):
            (folder / name).touch()
            self.assert_refused(row, name)
            (folder / name).unlink()
        (self.repo / 'src/session_data.py').write_text('edit')
        self.assert_refused(row, 'session_data.py')

    def test_repair_loose_names(self):
        folder = self.listed_tree()
        self.put_tree(folder, {'tokenizer.json': '{}', 'credentials/password.txt': 'fixture', 'secrets.txt': 'test'})
        self.eligible(self.listed_release(folder))
        for name in ('id_example', 'sign.pem', 'foo.key', '.env.dev', 'auth.json', 'live.keychain'):
            (folder / name).touch()
            self.assert_refused(self.listed_release(folder), name)
            (folder / name).unlink()
        (folder / 'tokenizer.json').write_bytes(b' ' * self.module.SCAN_CHUNK + b'ghp_' + b'x' * 24)
        self.assert_refused(self.listed_release(folder), 'provider token')

    def test_repair_combined(self):
        row = self.saved_clone()
        self.publish_media({'src/backup_job.py': 'pass', 'src/session_data.py': 'pass', 'demo.mp3': 'demo',
                            '.gitignore': '__pycache__/\n.build.noindex/\n'})
        self.repo_git('commit', '--allow-empty', '-m', 'private branch')
        self.repo_git('tag', '-a', 'local', '-m', 'trial')
        self.repo_git('-C', str(self.peer), 'fetch', str(self.repo), 'HEAD:refs/heads/archive/trial', 'tag', 'local')
        target = self.repo.parent / 'review'
        self.repo_git('clone', '--no-local', '--template=', str(self.peer), str(target))
        self.repo = target
        row.update(kind='review-clone', path=str(target), kept=str(self.peer))
        self.repo_git('checkout', '--detach', 'origin/archive/trial')
        self.repo_git('remote', 'set-url', 'origin', str(self.home / 'gone.bundle'))
        self.repo_git('-C', str(self.peer), 'config', 'core.hooksPath', '.husky/_')
        self.put_tree(self.repo, {'.git/fsmonitor--daemon/cookies/empty': '', 'file': 'edited',
                                  'src/__pycache__/backup_job.cpython-312.pyc': 'cache',
                                  'src/__pycache__/session_data.cpython-312.pyc': 'cache'})
        self.dead_socket(self.repo / '.git/fsmonitor--daemon.ipc')
        self.put_tree(self.saved, {'file': 'edited'})
        prefix = '.build.noindex/pytest'
        folder = self.put_tree(self.repo / prefix, {'test.db': b'SQLite format 3\0\x10\x00',
                               'test.db-shm': bytes(32768), 'model.safetensors': 'test',
                               'tokenizer.json': '{}', 'copy.mp3': 'demo', 'trial.zip': 'archive'})
        self.dead_socket(folder / 'h.sock')
        self.put_tree(self.home, {'.local/share/other.db-shm': bytes(32768)})
        row = self.listed_part(row, prefix)
        row.update(media=[prefix + '/trial.zip'], authority=row['authority'].replace('release', 'release recordings'))
        self.eligible(row)
        self.assert_refused(dict(row, media=[]), 'trial.zip')
        self.assert_refused(dict(row, authority=row['authority'].replace('recordings', 'files')), 'recordings')
        self.stub('lsof', 'test "$2" = -U || exit 1\necho "nh.sock"')
        self.assert_refused(row, 'h.sock')
        self.stub('lsof', 'exit 1')
        self.repo_git('config', 'core.hooksPath', '.husky/_')
        self.assert_refused(row, 'unsafe Git config')
        self.repo_git('config', '--unset', 'core.hooksPath')
        live = self.home / '.local/share/current.db'
        live.write_bytes((folder / 'test.db').read_bytes())
        self.assert_refused(row, 'current.db')
        live.unlink()
        for path, wrong in ((self.saved / 'file', 'changed'), (self.repo / 'src/backup_job.py', 'edit'),
                            (self.repo / '.git/fsmonitor--daemon/cookies/empty', 'data')):
            before = path.read_bytes()
            path.write_text(wrong)
            # The dependent bytecode may be the first name to lose its proof.
            self.assert_refused(row, path.stem)
            path.write_bytes(before)
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receipts()[-1]['kept_in_keeper'], 1)
        self.assertEqual((self.saved / 'file').read_text(), 'edited')

    def test_places_exact(self):
        for root in ('.cursor', '.cmux', '.cache/cmux', '.config/cmux', '.local/share/cursor-agent',
                     'Library/Application Support/Cursor', 'Library/Application Support/cmux',
                     '.local/state/terminal-mac-tmac-m4', '.vlv', 'vl-ship', 'brainlayer-1579-deploy',
                     '.build.noindex', 'scratch', 'conductor', '.cache/voicelayer-bakeoff', '.cache/t3speak',
                     '.golems/backups', '.golems/archive', '.golems/m1-sync', '.codex/operations',
                     '.config/cmux-m-01a', '.config/cmux-c-bA', '.config/cmux-instance-0'):
            with self.subTest(root=root):
                folder = self.put_tree(self.home / root, {'run/out': 'hello'})
                self.eligible(self.listed_release(folder / 'run/out'))
                result = self.apply_with([self.listed_release(folder)])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(folder.exists())

    def test_places_boundaries(self):
        for root in ('scratCh', 'scratch2', '.config/cmux-m-', '.config/cmux-c-x',
                     '.config/cmux-instance-01-2', '.config/other/cmux-m-a', '.codex/operations2'):
            with self.subTest(root=root):
                folder = self.put_tree(self.home / root, {'run/out': 'hello'})
                result = self.run_tool([self.entry(folder / 'run', 'listed-output',
                                                   list=str(self.home / 'list'), authority='"ok"')])
                self.assertEqual(self.verdicts(result), ['REFUSED'])
                self.assertNotIn('list file', result.stdout)
        (self.home / '.cursor').symlink_to(self.home / 'scratch2')
        self.assertIn('symlink', self.list_fixture(self.home / '.cursor/run', code=2))
        root = self.home / '.cmux'
        root.write_text('not a folder')
        self.assertIn('folder', self.list_fixture(root, code=2))

    def test_places_checkout(self):
        folder = self.put_tree(self.home / 'scratch', {'run/out': 'hello'})
        row = self.listed_release(folder / 'run')
        self.eligible(row)
        self.fixture_git('init', '-q', folder)
        (folder / '.gitignore').write_text('/run/\n')
        self.assert_refused(row, 'Git')
        self.assertIn('Git', self.list_fixture(folder, code=2))

    def test_places_docs(self):
        folder = self.listed_tree('docs.local') / 'backup'
        row = self.listed_release(folder)
        self.assert_refused(row, 'notes')
        self.assert_refused(dict(row, authority=row['authority'] + ' "notes"'), 'notes')
        row['authority'] = row['authority'].replace('release', 'release notes')
        self.eligible(row)
        self.assert_refused(self.listed_release(folder.parent), 'below')
        for area in ('huddle', 'SeCrEtS', 'dashboards', 'collab', 'handoffs', 'answers', 'other/SECRETS'):
            other = self.put_tree(self.repo / 'docs.local' / area / 'run', {'data': 'hi'})
            blocked = self.listed_release(other)
            blocked['authority'] = blocked['authority'].replace('release', 'release notes')
            self.assert_refused(blocked, 'protected')
        (self.repo / '.gitignore').write_text('/docs.local/run/backup/\n')
        self.assert_refused(row, 'ignore')
        (self.repo / '.gitignore').write_text('/docs.local/\n')
        self.fixture_git('-C', self.repo, 'add', '-f', folder)
        self.assert_refused(row, 'tracks')

    def test_places_nested_protected_notes(self):
        outer = self.home / 'Gits/sample'
        self.fixture_git('init', '-q', outer)
        (outer / '.gitignore').write_text('/docs.local/\n')
        for name in ('CoLLab', 'ANSWERS', 'huddle', 'secrets', 'dashboards', 'handoffs', 'ordinary'):
            with self.subTest(name=name):
                nested = outer / 'docs.local' / name / 'clone'
                self.fixture_git('init', '-q', nested)
                (nested / '.gitignore').write_text('/docs.local/\n/.build/\n')
                for rel in ('docs.local/area/run', '.build/run'):
                    folder = self.put_tree(nested / rel, {'data': 'example'})
                    row = self.listed_release(folder)
                    row['authority'] = row['authority'].replace('release', 'release notes')
                    if name == 'ordinary':
                        self.eligible(row)
                    else:
                        self.assert_refused(row, 'protected notes')

    def test_places_sparse(self):
        folder = self.home / 'scratch'
        folder.mkdir()
        path = folder / 'disk.img'
        with path.open('wb') as stream:
            stream.truncate(30 << 30)
        doc = self.list_fixture(path)
        self.assertEqual(doc['summary']['logical_bytes'], 30 << 30)
        self.assertEqual(doc['summary']['allocated_bytes'], path.stat().st_blocks * 512)
        with path.open('wb') as stream:
            stream.truncate((64 << 30) + 1)
        self.assertIn('limit', self.list_fixture(path, code=2))
        with mock.patch.object(self.module, 'MAX_LISTED_BYTES', 2):
            self.assertIn('limit', self.list_fixture(self.listed_tree(), code=2))

    def test_places_drift(self):
        folder = self.put_tree(self.home / 'scratch', {'run/out': 'hello'})
        row = self.listed_release(folder)
        preview = self.eligible(row)
        (folder / 'run/out').write_text('other')
        result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2)
        self.assertEqual((folder / 'run/out').read_text(), 'other')

    def test_listed_summary_and_remove(self):
        folder = self.listed_tree()
        outside = self.home / 'outside'
        outside.write_text('stays')
        (folder / 'shortcut').symlink_to(outside)
        os.link(folder / 'backup/tagged.db', folder / 'second.db')
        doc = self.list_fixture(folder)
        self.assertFalse(self.receipts_path().exists())
        self.assertEqual(doc['entries']['shortcut'], dict(type='link', size=len(os.fsencode(outside)),
                         sha256=hashlib.sha256(os.fsencode(outside)).hexdigest()))
        self.assertEqual(doc['summary']['folders']['backup'], dict(count=1, bytes=4))
        self.assertEqual(doc['summary']['endings']['.db'], dict(count=2, bytes=8))
        self.assertEqual(doc['summary']['largest'][0]['path'], 'model.safetensors')
        self.assertLessEqual(doc['summary']['oldest'], doc['summary']['newest'])
        row = self.listed_release(folder, doc)
        preview = self.eligible(row)
        plan = json.loads((self.receipts_path().parent / 'previews' /
                          (self.preview_id(preview) + '.json')).read_text())['entries'][0]
        digest = hashlib.sha256(Path(row['list']).read_bytes()).hexdigest()
        self.assertEqual(plan['list_sha256'], {row['list']: digest})
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receipts()[-1]['list_sha256'], plan['list_sha256'])
        self.assertFalse(folder.exists())
        self.assertEqual(outside.read_text(), 'stays')

    def test_listed_single(self):
        for parent in ('.test-tmp', '.build'):
            file = self.listed_tree(parent) / 'trial.zip'
            file.write_text('zip')
            self.assertEqual(self.apply_with([self.listed_release(file)]).returncode, 0)
            self.assertFalse(file.exists())

    def test_listed_location(self):
        folder = self.listed_tree()
        self.assert_refused(self.listed_release(folder.parent), 'below')
        (self.repo / '.gitignore').write_text('')
        self.assert_refused(self.listed_release(folder), 'ignore')
        other = self.listed_tree('nested/.build')
        self.assert_refused(self.listed_release(other), 'below')
        self.repo_git('add', '-f', 'nested/.build/run/model.safetensors')
        self.fixture_git('init', '-q', self.repo / 'nested')
        (self.repo / 'nested/.gitignore').write_text('.build/\n')
        self.assert_refused(self.listed_release(other), 'tracks')

    def test_listed_exact(self):
        folder = self.listed_tree()
        path = folder / 'model.safetensors'
        row = self.listed_release(folder)
        (folder / 'new').touch()
        self.assert_refused(row, 'new')
        (folder / 'new').unlink()
        path.write_text('changed')
        self.assert_refused(row, path.name)
        path.unlink()
        self.assert_refused(row, path.name)
        path.symlink_to('example')
        self.assert_refused(row, path.name)

    def test_listed_spelling(self):
        folder = self.listed_tree()
        (folder / 'café').touch()
        doc = self.list_fixture(folder)
        stored = next(p for p in doc['entries'] if p.startswith('caf'))
        for wrong in ('../café', stored.upper(), 'cafe\u0301' if stored == 'café' else 'café'):
            copy = dict(doc['entries'])
            copy[wrong] = copy.pop(stored)
            self.assert_refused(self.listed_release(folder, dict(doc, entries=copy)), 'list')

    def test_listed_authority_and_proof(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        for authority in ('"release ' + '0' * 64 + '"', '"release" ' + row['authority'].split()[-1][:-1],
                          row['authority'][:-1] + 'a"'):
            self.assert_refused(dict(row, authority=authority), 'SHA-256')
        link = self.home / 'alias'
        link.symlink_to(row['list'])
        self.assert_refused(dict(row, list=str(link)), 'list')
        self.assert_refused(self.listed_release(folder, name=str(folder / 'proof')), 'target')

    def test_listed_secret(self):
        folder = self.listed_tree()
        for name in ('.env.js', 'prod.env.js', 'token.js', 'id_rsa', 'sign.key', 'cert.crt', 'auth.json'):
            file = folder / name
            file.write_text('fixture')
            doc = self.list_fixture(folder)
            doc['accept'] = {name: doc['entries'][name]['sha256']}
            self.assert_refused(self.listed_release(folder, doc), name)
            file.unlink()

    def test_listed_accept(self):
        folder = self.listed_tree()
        token = b'ghp_' + b'x' * 24
        for name, data, valid in [('example.js', b' ' * (self.module.SCAN_CHUNK - 2) + token, True),
                                  ('test.db', token, False), ('plain.css', b'plain', False),
                                  ('x.js', token + b' ' * self.module.SCAN_CHUNK +
                                   b'-----BEGIN ' + b'PRIVATE KEY-----', False)]:
            file = folder / name
            file.write_bytes(data)
            doc = self.list_fixture(folder)
            if data != b'plain':
                self.assert_refused(self.listed_release(folder, doc), name)
            doc['accept'] = {name: '0' * 64}
            self.assert_refused(self.listed_release(folder, doc), name)
            doc['accept'][name] = doc['entries'][name]['sha256']
            row = self.listed_release(folder, doc)
            if valid:
                self.eligible(row)
            else:
                self.assert_refused(row, name)
            file.unlink()

    def test_listed_limits(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        for key in ('MAX_LISTED_BYTES', 'MAX_LISTED_ENTRIES'):
            with mock.patch.object(self.module, key, 2):
                self.assert_refused(row, 'limit')
        with mock.patch.object(self.module, 'LISTED_LARGE', 7):
            self.assert_refused(row, 'large')
            self.eligible(dict(row, large=['model.safetensors']))
        with (folder / 'huge.db').open('wb') as handle:
            handle.truncate(1 << 30)
        self.assert_refused(row, 'large')

    def test_listed_structure(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        os.link(folder / 'model.safetensors', self.home / 'other')
        self.assert_refused(row, 'hard link')
        (self.home / 'other').unlink()
        os.mkfifo(folder / 'pipe')
        self.assertIn('pipe', self.list_fixture(folder, code=2))
        (folder / 'pipe').unlink()
        (folder / 'child').mkdir()
        (folder / 'child/.git').touch()
        self.assertIn('.git', self.list_fixture(folder, code=2))

    def test_listed_store(self):
        folder = self.listed_tree()
        for root in ('.local/share', '.t3/userdata'):
            live = self.home / root / 'live.db'
            live.parent.mkdir(parents=True)
            header = b'SQLite format 3\0\x10\x00'
            live.write_bytes(header.ljust(4096, b'x') + b'old')
            (folder / 'backup/tagged.db').write_bytes(header.ljust(4096, b'x') + b'new')
            row = self.listed_release(folder)
            self.assert_refused(row, 'live.db')
            live.write_bytes(header.ljust(4096, b'y') + b'old')
            self.eligible(row)

    def test_listed_busy(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        self.stub('lsof', 'exit 0')
        self.assert_refused(row, 'busy')
        self.stub('lsof', 'exit 1')
        def start():
            self.processes.append((876, str(folder / 'program')))
        result = self.apply_with([row], patches=[self.unused_hook(2, start)])
        self.assertIn('876', result.stderr)
        self.assertTrue(folder.is_dir())

    def test_listed_final_races(self):
        folder = self.listed_tree()
        db = folder / 'backup/tagged.db'
        for race in ('replace', 'proof', 'live', 'write'):
            db.write_bytes(b'SQLite format 3\0\x10\x00' + b'x' * 4096)
            row = self.listed_release(folder)
            def change():
                if race == 'replace':
                    db.rename(self.home / 'old')
                    db.write_bytes((self.home / 'old').read_bytes())
                elif race == 'proof':
                    Path(row['list']).unlink()
                    Path(row['list']).symlink_to(db)
                elif race == 'live':
                    self.put_tree(self.home, {'.local/share/store.db': db.read_bytes()})
                else:
                    db.write_text('edit')
            result = self.apply_with([row], patches=[self.unused_hook(2, change)])
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertTrue(db.is_file())
            if race == 'proof':
                Path(row['list']).unlink()
            if race == 'live':
                (self.home / '.local/share/store.db').unlink()

    def test_listed_apply_drift(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        preview = self.eligible(row)
        (folder / 'later').touch()
        result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('later', result.stderr)
        self.assertTrue(folder.exists())

    def test_listed_clone(self):
        row = self.review_clone()
        self.put_tree(self.repo, {'.build.noindex/pytest/model.safetensors': 'model',
                                  'loose.db': 'test', '.git/info/exclude': '.build.noindex/\n'})
        row['listed'] = {}
        hashes = []
        for i, name in enumerate(('.build.noindex/pytest', 'loose.db')):
            proof = self.listed_release(self.repo / name, name=f'list{i}')
            row['listed'][name] = proof['list']
            hashes.append(hashlib.sha256(Path(proof['list']).read_bytes()).hexdigest())
        self.assert_refused(row, 'SHA-256')
        row['authority'] = '"release ' + ' '.join(hashes) + '"'
        self.eligible(row)
        sibling = self.repo / '.build.noindex/other'
        sibling.touch()
        self.assert_refused(row, 'other')
        sibling.unlink()
        self.assertEqual(self.apply_with([row]).returncode, 0)
        self.assertEqual(len(self.receipts()[-1]['list_sha256']), 2)

    def test_listed_clone_tracked(self):
        row = self.released_clone()
        proof = self.listed_release(self.tracked)
        row.update(listed={'file': proof['list']}, authority=proof['authority'])
        self.assert_refused(row, 'tracked')
        for wrong in ('../file', 'File', 'dir/../file', '.git/config'):
            self.assert_refused(dict(row, listed={wrong: proof['list']}), 'list')

    def test_listed_clone_secret_ancestor(self):
        row = self.released_clone()
        parent = self.put_tree(self.repo / 'password', {'run/test.db': 'x'})
        proof = self.listed_release(parent / 'run')
        row.update(listed={'password/run': proof['list']}, authority=proof['authority'])
        self.assert_refused(row, 'password')

    def test_listed_another_row(self):
        folder = self.listed_tree()
        other = self.put_tree(folder.parent / 'other', {'file': 'keep'})
        row = self.listed_release(folder, name=str(other / 'proof'))
        second = self.listed_release(other)
        result = self.run_tool([row, second])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('list file', result.stdout)

    def test_listed_owner_device(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        real = self.module.walk_fd
        for index in (2, 4):
            def changed(fd):
                for rel, info, parent, name in real(fd):
                    if name == 'tagged.db':
                        values = list(info)
                        values[index] += 1
                        info = os.stat_result(values)
                    yield rel, info, parent, name
            with mock.patch.object(self.module, 'walk_fd', changed):
                self.assert_refused(row, 'tagged.db')

    def test_listed_late_clone(self):
        row = self.released_clone()
        folder = self.put_tree(self.repo / 'notes', {'test.db': 'fixture'})
        proof = self.listed_release(folder)
        row.update(listed={'notes': proof['list']}, authority=proof['authority'])
        result = self.apply_with([row], patches=[self.unused_hook(3, lambda: Path(proof['list']).write_text('{}'))])
        self.assertIn('list file', result.stderr)
        self.assertTrue((folder / 'test.db').is_file())

    def test_listed_empty_sibling(self):
        row = self.released_clone()
        folder = self.put_tree(self.repo / 'notes/run', {'test.db': 'fixture'})
        proof = self.listed_release(folder)
        row.update(listed={'notes/run': proof['list']}, authority=proof['authority'])
        self.eligible(row)
        (self.repo / 'notes/other').mkdir()
        self.assert_refused(row, 'other')

    def test_listed_link_text_credentials(self):
        folder = self.listed_tree()
        (folder / 'link').symlink_to('ghp_' + 'z' * 20)
        self.assert_refused(self.listed_release(folder), 'provider token')

    def test_listed_renamed_live_store(self):
        folder = self.listed_tree()
        data = b'SQLite format 3\0\x02\x00' + b'.' * 494
        self.put_tree(self.home, {'.local/share/no-extension': data + b'old'})
        (folder / 'opaque').write_bytes(data + b'new')
        self.assert_refused(self.listed_release(folder), 'no-extension')

    def test_listed_t3_inventory(self):
        row = self.review_clone(build=None)
        folder = self.put_tree(self.repo / 'notes', {'test.db': 'fixture'})
        proof = self.listed_release(folder)
        row.update(listed={'notes': proof['list']}, authority=proof['authority'])
        self.eligible(row)
        self.assert_refused(proof, 'protected root')

    def test_listed_tampered_summary(self):
        folder = self.listed_tree()
        doc = self.list_fixture(folder)
        doc['summary']['largest'] = []
        self.assert_refused(self.listed_release(folder, doc), 'summary')

    def test_listed_live_empty_file(self):
        folder = self.listed_tree()
        self.put_tree(self.home, {'.local/share/empty.db': ''})
        (folder / 'empty.py').touch()
        self.eligible(self.listed_release(folder))

    def test_listed_content_patterns(self):
        for token in ('ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'sbp_', 'xoxb-', 'xoxa-',
                      'xoxp-', 'xoxr-', 'xoxs-', 'AKIA', 'ASIA', 'sk-', 'sk_live_', 'rk_live_', 'npm_', 'hf_'):
            data = token.encode() + b'z' * 36
            self.assertEqual(self.module.listed_hit(data), 'provider token')
            self.assertIsNone(self.module.listed_hit(b'word' + data))
        for data in (b'"private_key": "x"', b'-----BEGIN ' + b'PRIVATE KEY-----', b'PuTTY-User-Key-File-2: '):
            self.assertIn('private key', self.module.listed_hit(data))

    def test_listed_private_key_disguised_as_example(self):
        folder = self.listed_tree()
        name = 'test.js'
        (folder / name).write_bytes(b'ghp_' + b'x' * 20 + b'\n---- BEGIN SSH2 ENCRYPTED ' + b'PRIVATE KEY ----')
        doc = self.list_fixture(folder)
        doc['accept'] = {name: doc['entries'][name]['sha256']}
        self.assert_refused(self.listed_release(folder, doc), 'private key')

    def test_listed_process_during_read(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        def start():
            self.processes.append((987, str(folder / 'running')))
        # Three files per pass. Fire on the first file of the last scan.
        result = self.apply_with([row], patches=[self.after_call('listed_file', 4, start)])
        self.assertIn('987', result.stderr)
        self.assertTrue(folder.exists())

    def test_listed_hardlinked_proof(self):
        row = self.released_clone()
        folder = self.put_tree(self.repo / 'notes', {'test.db': 'fixture'})
        proof = self.listed_release(folder)
        row.update(listed={'notes': proof['list']}, authority=proof['authority'])
        (self.repo / 'dist').mkdir()
        os.link(proof['list'], self.repo / 'dist/proof')
        self.assert_refused(row, 'list file')

    def test_listed_single_large(self):
        file = self.listed_tree() / 'model.safetensors'
        row = self.listed_release(file)
        with mock.patch.object(self.module, 'LISTED_LARGE', 7):
            self.assert_refused(row, 'large')
            self.eligible(dict(row, large=[file.name]))

    def test_listed_linked_live_store(self):
        folder = self.listed_tree()
        live = self.home / '.local/share/store.db'
        live.parent.mkdir(parents=True)
        live.symlink_to(folder / 'backup/tagged.db')
        self.assert_refused(self.listed_release(folder), 'store.db')

    def test_listed_final_single_swap(self):
        file = self.listed_tree() / 'model.safetensors'
        row = self.listed_release(file)
        def change():
            file.rename(self.home / 'keep')
            file.symlink_to(self.home / 'keep')
        result = self.apply_with([row], patches=[self.after_call('check_no_process', 2, change)])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(file.is_symlink())

    def test_listed_edited_clone(self):
        row = self.saved_clone()
        self.tracked.write_text('edit')
        self.put_tree(self.saved, {'file': 'edit'})
        proof = self.listed_release(self.tracked)
        row.update(listed={'file': proof['list']}, authority=proof['authority'])
        self.assert_refused(row, 'tracked')

    def test_listed_directory_names(self):
        folder = self.listed_tree()
        for name in ('backup/.env', 'secrets/id_store', 'session/password.key'):
            self.put_tree(folder, {name + '/data': 'fixture'})
            self.assert_refused(self.listed_release(folder), 'credential')
            (folder / name / 'data').unlink()
            (folder / name).rmdir()

    def test_listed_git_after_read(self):
        folder = self.listed_tree()
        row = self.listed_release(folder)
        def add():
            self.repo_git('add', '-f', '.build.noindex/run/backup/tagged.db')
        result = self.apply_with([row], patches=[self.unused_hook(2, add)])
        self.assertIn('Git tracks', result.stderr)
        self.assertTrue(folder.is_dir())

    def test_clone_manifest(self):
        entry = self.released_clone(manifest=False)
        self.put_tree(self.repo, {'node_modules/pkg/index.js': 'work'})
        self.assert_refused(entry, 'nothing beside this node_modules')

    def test_clone_deny(self):
        entry = self.released_clone()
        for rel in ('dist/run.key', 'dist/state.db', 'dist/clip.wav', 'dist/pack.tar.gz',
                    'dist/sessions/log.jsonl', 'dist/saved.zip', 'dist/weights.onnx', 'dist/copy.bak'):
            with self.subTest(rel):
                self.put_tree(self.repo, {rel: 'fixture'})
                self.assert_refused(entry, f'({rel})')
                (self.repo / rel).unlink()

    def test_clone_in_use(self):
        entry = self.released_clone()
        self.processes.append((7, str(self.tracked)))
        self.assert_refused(entry, 'process 7 runs')
        self.processes.pop()
        self.stub('lsof', 'echo busy; exit 0')
        self.assert_refused(entry, 'busy: a process')

    def test_clone_final_remote(self):
        entry = self.released_clone()

        def withdraw():
            self.repo_git('-C', str(self.remote), 'update-ref', '-d', 'refs/heads/main')

        result = self.apply_with([entry], patches=[self.unused_hook(2, withdraw)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('no branches', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_clone_changed_during_proof(self):
        entry = self.released_clone()
        result = self.apply_with([entry], patches=[self.unused_hook(2, lambda: self.tracked.write_text('later'))])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('changed during verification', result.stderr)
        self.assertEqual(self.tracked.read_text(), 'later')

    def test_clone_partial_stop(self):
        entry = self.released_clone()
        original = self.module.os.unlink
        removed = []

        def interrupt(name, **kwargs):
            if 'dir_fd' in kwargs:
                if removed:
                    raise OSError('fixture interruption')
                removed.append(name)
            return original(name, **kwargs)

        result = self.apply_with([entry], patches=[mock.patch.object(self.module.os, 'unlink', interrupt)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('fixture interruption', result.stderr)
        self.assertEqual(len(removed), 1)
        self.assertFalse((self.repo / '.git' / removed[0]).exists())
        self.assertEqual(list(self.repo.parent.iterdir()), [self.repo])
        self.assertEqual(self.tracked.read_text(), 'first\n')
        row = self.receipts()[-1]
        self.assertEqual(row['verdict'], 'FAILED')
        self.assertEqual(self.receipts()[-2]['verdict'], 'STARTED')
        self.assertNotIn('unfinished removal', self.run_tool([entry]).stdout)
        for message in (row['why'], result.stderr):
            self.assertIn(f'removal stopped in place at {self.repo}', message)
            self.assertIn('remaining files stay there', message)

    def test_clone_origin_race(self):
        entry = self.released_clone()
        real = self.module.gh

        def changed(args):
            answer = real(args)
            self.tracked.write_text('edit during lookup')
            return answer

        with mock.patch.object(self.module, 'gh', changed):
            self.assert_refused(entry, 'clone changed during the origin check')
        self.assertEqual(self.tracked.read_text(), 'edit during lookup')

    def test_clone_final_identity(self):
        entry = self.released_clone()
        real = self.module.remove_entry

        def changed(*args, **kwargs):
            # Still eligible by itself. Only the preview digest distinguishes this tree.
            self.put_tree(self.repo, {'dist/later': 'new'})
            return real(*args, **kwargs)

        result = self.apply_with([entry], patches=[mock.patch.object(self.module, 'remove_entry', changed)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('clone changed since preview', result.stderr)
        self.assertEqual((self.repo / 'dist/later').read_text(), 'new')

    def retired(self, *, stash=False, edits=False):
        self.driver_marker = self.base / 'driver-called'
        self.repo = self.home / 'Gits/cmux'
        self.repo.mkdir(parents=True)
        self.repo_git('init', '-b', 'main')
        self.repo_git('config', 'user.name', 'Fixture')
        self.repo_git('config', 'user.email', 'fixture@example.org')
        self.tracked = self.repo / 'file'
        self.tracked.write_text('first\n')
        (self.repo / '.gitignore').write_text('docs.local/\ndist/\n')
        self.repo_git('add', '.')
        self.repo_git('commit', '-m', 'first')
        self.repo_git('tag', '-a', 'start', '-m', 'first')
        self.repo_git('remote', 'add', 'origin', 'git@github.com:Fixture/sample.git')
        self.advertised = self.base / 'advertised'
        self.advertised.write_text('')
        # Keep real Git for all local operations. No transports, even on a failed assertion.
        self.stub('git', f'''
for arg in "$@"; do
  if [ "$arg" = ls-remote ]; then cat "{self.advertised}"; exit $?; fi
done
GIT_ALLOW_PROTOCOL=file exec "{shutil.which('git')}" "$@"
''')
        self.stub('gh', 'test "$1 $2 $3 $4" = "pr list --repo Fixture/sample" || exit 2\necho "[]"')
        self.bundle = self.base / 'archive.bundle'
        self.patch = self.base / 'changes.patch'
        patches = []
        if stash:
            (self.repo / 'new').write_bytes(b'\0extra')
            self.tracked.write_text('stashed')
            self.repo_git('stash', 'push', '-u')
            saved = self.base / 'stash.patch'
            saved.write_bytes(self.repo_git('stash', 'show', '-p', '--binary', '--include-untracked', 'stash@{0}'))
            patches.append(str(saved))
        self.repo_git('bundle', 'create', str(self.bundle), '--all')
        if edits:
            self.tracked.write_bytes(b'\0edit')
            self.patch.write_bytes(self.repo_git('diff', '--binary', 'HEAD'))
            patches.append(str(self.patch))
        return self.entry(self.repo, 'retired-checkout', bundles=[str(self.bundle)], patches=patches)

    def new_tip(self):
        self.tracked.write_text('not bundled')
        self.repo_git('commit', '-am', 'second')
        return self.repo_git('rev-parse', 'HEAD').strip().decode()

    def test_retired_locations(self):
        for root in ('Gits/vl-int', 'Gits/vl-ib', 'vl-ship/repo'):
            with self.subTest(root=root):
                target = self.home / root
                row = self.entry(target, 'retired-checkout', bundles=[str(self.home / 'saved.bundle')], patches=[])
                self.assertEqual(self.module.validate_entry(row, self.home), target)
                self.assert_refused(dict(row, path=str(target) + '2'), 'retired-checkouts.txt')
        loose = self.put_tree(self.home / 'vl-int', {'report': 'example'})
        self.assert_refused(self.listed_release(loose / 'report'), 'below')

    def test_retired_archived(self):
        entry = self.retired(stash=True, edits=True)
        (self.repo / 'dist').mkdir()
        (self.repo / 'dist/out').write_text('generated')
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_retired_unlisted(self):
        entry = self.retired()
        other = self.home / 'Gits/other'
        self.repo.rename(other)
        self.assert_refused(dict(entry, path=str(other)), 'path is not on scripts/lib/retired-checkouts.txt')

    def test_retired_spelling(self):
        entry = self.retired()
        self.assert_refused(dict(entry, path=str(self.repo.with_name('CMUX'))), 'path is not on scripts/lib/')

    def test_retired_branch(self):
        entry = self.retired()
        self.new_tip()
        self.assert_refused(entry, 'refs/heads/main is in no named bundle and on no remote')

    def test_retired_tag(self):
        entry = self.retired()
        self.repo_git('switch', '--detach')
        self.new_tip()
        self.repo_git('tag', 'lost')
        self.repo_git('switch', 'main')
        self.assert_refused(entry, 'refs/tags/lost is in no named bundle')

    def test_retired_other_ref(self):
        entry = self.retired()
        self.repo_git('switch', '--detach')
        self.repo_git('update-ref', 'refs/custom/save', self.new_tip())
        self.repo_git('switch', 'main')
        self.assert_refused(entry, 'refs/custom/save is in no named bundle')

    def test_retired_detached(self):
        entry = self.retired()
        self.repo_git('switch', '--detach')
        self.new_tip()
        self.assert_refused(entry, 'HEAD is in no named bundle')

    def test_retired_invalid_bundle(self):
        entry = self.retired()
        self.bundle.write_bytes(b'broken')
        self.assert_refused(entry, 'bundle verify')

    def test_retired_bundle_needs_local_history(self):
        entry = self.retired()
        self.new_tip()
        thin = self.base / 'thin.bundle'
        self.repo_git('bundle', 'create', str(thin), 'main', '^start')
        self.assert_refused(dict(entry, bundles=[str(thin)]), 'bundle verify')

    def test_retired_bundle_inside(self):
        entry = self.retired()
        inside = self.repo / 'archive.bundle'
        self.bundle.rename(inside)
        self.assert_refused(dict(entry, bundles=[str(inside)]), 'archive is inside')

    def test_retired_stale_tracking(self):
        entry = self.retired()
        self.repo_git('switch', '--detach')
        self.repo_git('update-ref', 'refs/remotes/origin/gone', self.new_tip())
        self.repo_git('switch', 'main')
        self.assert_refused(entry, 'refs/remotes/origin/gone is in no named bundle and on no remote')

    def assert_config_refused(self, entry):
        result = self.run_tool([entry])
        self.assertFalse(self.driver_marker.exists())
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn('unsafe Git config', result.stdout)

    def test_retired_clean_filter(self):
        entry = self.retired(edits=True)
        self.repo_git('config', 'filter.fixture.clean', f'touch "{self.driver_marker}" && cat')
        (self.repo / '.git/info/attributes').write_text('file filter=fixture\n')
        self.assert_config_refused(entry)

    def test_retired_textconv(self):
        entry = self.retired(stash=True)
        Path(entry['patches'][0]).write_bytes(self.repo_git('show', '--format=oneline', '-p', '--binary', 'stash@{0}'))
        self.repo_git('config', 'diff.fixture.textconv', f'touch "{self.driver_marker}" && cat')
        (self.repo / '.git/info/attributes').write_text('file diff=fixture\n')
        self.assert_config_refused(entry)

    def test_retired_include_path(self):
        entry = self.retired(edits=True)
        included = self.base / 'included'
        self.repo_git('config', '--file', str(included), 'filter.fixture.clean', f'touch "{self.driver_marker}" && cat')
        self.repo_git('config', 'include.path', str(included))
        (self.repo / '.git/info/attributes').write_text('file filter=fixture\n')
        self.assert_config_refused(entry)

    def test_retired_ssh_command(self):
        entry = self.retired()
        self.new_tip()
        self.repo_git('config', 'core.sshCommand', f'touch "{self.driver_marker}"')
        self.assert_config_refused(entry)

    def test_retired_attributes(self):
        entry = self.retired()
        for path, attr in (('.git/info/attributes', 'filter'), ('nested/.gitattributes', 'diff')):
            with self.subTest(path=path):
                attrs = self.repo / path
                attrs.parent.mkdir(exist_ok=True)
                attrs.write_text(f'*.txt {attr}=fixture\n')
                self.assert_refused(entry, 'unsafe Git attributes')
                attrs.write_text('# no driver\n')

    def test_retired_chained_insteadof(self):
        entry = self.retired()
        self.repo_git('remote', 'set-url', 'origin', 'x:sample.git')
        self.repo_git('config', 'url.https://github.com/Fixture/.insteadOf', 'x:')
        self.repo_git('config', f'url.{self.base}/.insteadOf', 'https://github.com/Fixture/')
        self.assert_refused(entry, 'unsafe Git config')

    def test_retired_local_remote(self):
        entry = self.retired()
        for key, url in (('pushurl', self.base.as_uri()), ('url', str(self.base))):
            with self.subTest(key=key):
                self.repo_git('config', 'remote.origin.' + key, url)
                self.assert_refused(entry, 'invalid raw GitHub remote')
                self.repo_git('config', 'remote.origin.' + key, 'https://github.com/Fixture/sample.git')

    def retired_side_branch(self):
        entry = self.retired()
        main = self.repo_git('rev-parse', 'HEAD').strip().decode()
        side = self.repo_git('commit-tree', 'HEAD^{tree}', '-m', 'side').strip().decode()
        self.repo_git('branch', 'side', side)
        self.advertised.write_text(f'{side}\trefs/heads/side\n')
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['ELIGIBLE'])
        self.advertised.write_text(f'{main}\trefs/heads/main\n')
        self.assert_refused(entry, 'refs/heads/side is in no named bundle and on no remote')
        return entry, main, side

    def test_retired_graft(self):
        entry, main, side = self.retired_side_branch()
        self.repo_git('config', 'advice.graftFileDeprecated', 'false')
        grafts = self.repo / '.git/info/grafts'
        grafts.parent.mkdir(exist_ok=True)
        grafts.write_text(f'{main} {side}\n')
        self.assert_refused(entry, '.git/info/grafts')
        grafts.write_text('')
        self.advertised.write_text(f'{side}\trefs/heads/side\n')
        self.assert_refused(entry, '.git/info/grafts')

    def test_retired_replace(self):
        entry, main, side = self.retired_side_branch()
        self.repo_git('replace', '--graft', main, side)
        self.assertIn(side.encode(), self.repo_git('rev-list', main).splitlines())
        self.assertEqual(self.verdicts(self.run_tool([entry])), ['REFUSED'])
        # Even publishing the replacement and its parent cannot authorize this ref.
        replacement = self.repo_git('rev-parse', f'refs/replace/{main}').strip().decode()
        self.advertised.write_text(f'{replacement}\trefs/heads/published\n')
        self.assert_refused(entry, 'refs/replace/')

    def test_retired_remote_isolation(self):
        entry = self.retired()
        self.advertised.write_text(self.new_tip() + '\trefs/heads/main\n')
        self.stub('git', f'''
if [ "$PWD" = "{self.repo}" ]; then
  test "$GIT_GRAFT_FILE" = /dev/null && test "$GIT_NO_REPLACE_OBJECTS" = 1 || exit 5
  case " $* " in *" -c core.commitGraph=false "*) ;; *) exit 6 ;; esac
  test "$GIT_CONFIG_NOSYSTEM" = 1 && test "$GIT_CONFIG_GLOBAL" = /dev/null || exit 2
fi
for last in "$@"; do :; done
for arg in "$@"; do
  if [ "$arg" = ls-remote ]; then
    test "$GIT_CONFIG_NOSYSTEM" = 1 && test "$GIT_CONFIG_GLOBAL" = /dev/null || exit 2
    test "$PWD" = / && test "$GIT_ALLOW_PROTOCOL" = https || exit 3
    test "$last" = https://github.com/Fixture/sample.git || exit 4
    cat "{self.advertised}"
    exit $?
  fi
done
GIT_ALLOW_PROTOCOL=file exec "{shutil.which('git')}" "$@"
''')
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_retired_deinitialized_submodule(self):
        entry = self.retired()
        source = self.base / 'source.git'
        self.repo_git('clone', '--bare', '.', str(source))
        self.repo_git('submodule', 'add', str(source), 'mod')
        self.repo_git('commit', '-m', 'add submodule')
        (self.repo / 'mod/file').write_text('unpublished\n')
        self.repo_git('-C', 'mod', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org',
                      'commit', '-am', 'unpublished')
        self.repo_git('add', 'mod')
        self.repo_git('commit', '-m', 'record updated gitlink')
        self.repo_git('submodule', 'deinit', 'mod')
        self.repo_git('bundle', 'create', str(self.bundle), '--all')
        self.assert_refused(entry, 'unproven .git/modules')

    def test_retired_lfs_objects(self):
        entry = self.retired()
        objects = self.repo / '.git/lfs/objects'
        objects.mkdir(parents=True)
        (objects / 'local').write_bytes(b'unpublished')
        self.assert_refused(entry, 'unproven .git/lfs')

    def test_retired_unknown_metadata(self):
        entry = self.retired()
        (self.repo / '.git/notes-local').write_text('keep')
        self.assert_refused(entry, 'unproven .git/notes-local')

    def test_retired_live_remote_ancestor(self):
        entry = self.retired()
        self.repo_git('branch', 'ancestor', self.new_tip())
        self.tracked.write_text('third')
        self.repo_git('commit', '-am', 'third')
        self.advertised.write_bytes(self.repo_git('rev-parse', 'HEAD').strip() + b'\trefs/heads/published\n')
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)

    def test_retired_no_patch(self):
        entry = self.retired()
        self.tracked.write_text('changed')
        self.assert_refused(entry, 'working tree')

    def test_retired_changed_patch(self):
        entry = self.retired(edits=True)
        self.patch.write_bytes(self.patch.read_bytes()[:-1] + b'x')
        self.assert_refused(entry, 'working tree')

    def test_retired_hidden_index(self):
        entry = self.retired(edits=True)
        self.tracked.write_text('only staged')
        self.repo_git('add', 'file')
        self.tracked.write_bytes(b'\0edit')
        self.assert_refused(entry, 'staged')

    def test_retired_untracked(self):
        entry = self.retired()
        (self.repo / 'lost').write_text('important')
        self.assert_refused(entry, 'untracked')

    def test_retired_stash(self):
        entry = self.retired(stash=True)
        self.assert_refused(dict(entry, patches=[]), 'stash@{0}')

    def test_retired_uncovered_stash_commit(self):
        entry = self.retired(stash=True)
        self.tracked.write_text('second stash')
        self.repo_git('stash', 'push')
        self.patch.write_bytes(self.repo_git('stash', 'show', '-p', '--binary', '--include-untracked', 'stash@{0}'))
        entry['patches'].append(str(self.patch))
        # --all includes refs/stash, but the older stash lives only in its reflog.
        self.repo_git('bundle', 'create', str(self.bundle), '--all')
        self.assert_refused(entry, 'stash@{1} is in no named bundle and on no remote')

    def test_retired_linked(self):
        entry = self.retired()
        self.repo_git('worktree', 'add', '--detach', str(self.base / 'linked'))
        self.assert_refused(entry, 'linked worktree')

    def test_retired_gitfile(self):
        entry = self.retired()
        original = self.home / 'Gits/original'
        self.repo.rename(original)
        self.repo = original
        self.repo_git('worktree', 'add', '--detach', entry['path'])
        self.assert_refused(entry, '.git must be a directory')

    def test_retired_ignored(self):
        entry = self.retired()
        (self.repo / 'docs.local').mkdir()
        (self.repo / 'docs.local/notes').write_text('important')
        self.assert_refused(entry, '1 ignored path(s) outside build/cache directories: docs.local')

    def test_retired_deny(self):
        entry = self.retired()
        (self.repo / '.env').write_text('fixture')
        self.assert_refused(entry, 'contains secret (.env)')

    def test_retired_nested_git(self):
        entry = self.retired()
        (self.repo / 'nested/.git').mkdir(parents=True)
        self.assert_refused(entry, 'contains Git metadata: nested/.git')

    def test_retired_open_branch(self):
        entry = self.retired()
        self.stub('gh', "echo '" + json.dumps([dict(headRefName='main', headRefOid=COMMIT,
                                                    headRepositoryOwner={'login': 'EtanHey'})]) + "'")
        self.assert_refused(entry, 'open PR')

    def test_retired_open_commit(self):
        entry = self.retired()
        oid = self.repo_git('rev-parse', 'HEAD').decode().strip()
        self.stub('gh', "echo '" + json.dumps([dict(headRefName='other', headRefOid=oid,
                                                    headRepositoryOwner={'login': 'Fixture'})]) + "'")
        self.assert_refused(entry, 'open PR')

    def test_retired_gh_fails(self):
        entry = self.retired()
        self.stub('gh', 'exit 2')
        self.assert_refused(entry, 'gh pr list failed')

    def test_retired_changed_since_preview(self):
        entry = self.retired()
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)
        self.repo_git('branch', 'also-archived')
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(result))
        self.assertIn('changed since preview', applied.stderr)
        self.assertTrue(self.tracked.exists())

    def test_retired_late_archive_change(self):
        entry = self.retired(edits=True)
        result = self.apply_with([entry], patches=[self.unused_hook(2, lambda: self.patch.write_bytes(b'gone'))])
        self.assertIn('working tree', result.stderr)
        self.assertTrue(self.tracked.exists())

    def test_retired_archive_under_other_target(self):
        entry = self.retired()
        output = self.build_output()
        archive = output / 'archive.bundle'
        self.bundle.rename(archive)
        result = self.run_tool([dict(entry, bundles=[str(archive)]), self.entry(output)])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('archive is inside another manifest target', result.stdout)

    # ------------------------------------------------------------ mixed kinds: one row's target vs another's proof
    def member_bytes(self, data):
        """Make the verified-archive member hold data, with receipts that agree."""
        self.original.write_bytes(data)
        size, digest = len(data), hashlib.sha256(data).hexdigest()
        for rows in (self.proof['MANIFEST']['files'], self.proof['receipt'][0]['members'],
                     self.proof['recovery']['members']):
            rows[0].update(bytes=size, sha256=digest)
        self.proof['MANIFEST']['total_bytes'] = self.proof['recovery']['bytes'] = size
        self.proof['pack']['source_bytes'] = size
        self.write_archive_proof()

    def assert_conflict(self, manifest, keep):
        """Every row refuses with one manifest-conflict reason in preview, apply skips every row,
        and every path in keep survives."""
        rows = len(manifest)
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['REFUSED'] * rows, preview.stdout + preview.stderr)
        self.assertEqual(preview.stdout.count('manifest conflict'), rows, preview.stdout)
        applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(applied.stdout.count('SKIPPED'), rows, applied.stdout + applied.stderr)
        for path in keep:
            self.assertTrue(path.exists(), path)

    def proof_as_member(self, proof):
        checkout = self.retired(edits=True)
        member = self.archive_fixture()
        self.member_bytes(getattr(self, proof).read_bytes())
        getattr(self, proof).unlink()
        key = 'bundles' if proof == 'bundle' else 'patches'
        checkout[key] = [str(self.original)]
        return checkout, member

    def member_is_proof(self, proof, member_first):
        checkout, member = self.proof_as_member(proof)
        self.assert_conflict([member, checkout] if member_first else [checkout, member],
                             [self.original, self.tracked])

    def test_mixed_member_is_bundle_checkout_first(self):
        self.member_is_proof('bundle', member_first=False)

    def test_mixed_member_is_bundle_member_first(self):
        self.member_is_proof('bundle', member_first=True)

    def test_mixed_member_is_patch_checkout_first(self):
        self.member_is_proof('patch', member_first=False)

    def test_mixed_member_is_patch_member_first(self):
        self.member_is_proof('patch', member_first=True)

    def receipts_in_checkout(self, member_first):
        checkout = self.retired()
        member = self.archive_fixture()
        folder = self.repo / 'dist' / self.folder.name
        folder.parent.mkdir()
        self.folder.rename(folder)
        member['receipt_dir'] = str(folder)
        self.assert_conflict([member, checkout] if member_first else [checkout, member],
                             [folder / 'verify.json', self.original, self.tracked])

    def test_mixed_receipts_inside_checkout_checkout_first(self):
        self.receipts_in_checkout(member_first=False)

    def test_mixed_receipts_inside_checkout_member_first(self):
        self.receipts_in_checkout(member_first=True)

    def disjoint(self, member_first):
        checkout = self.retired(edits=True)
        member = self.archive_fixture()
        result = self.apply_with([member, checkout] if member_first else [checkout, member])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count('REMOVED'), 2, result.stdout)
        self.assertFalse(self.repo.exists())
        self.assertFalse(self.original.exists())
        for proof in (self.bundle, self.patch, self.folder / 'pack.json'):
            self.assertTrue(proof.exists(), proof)

    def test_mixed_disjoint_checkout_first(self):
        self.disjoint(member_first=False)

    def test_mixed_disjoint_member_first(self):
        self.disjoint(member_first=True)

    # Round-2 cases: the authority record is a proof; every pair is found; identity beats link count.
    def authority_under_build_output(self, bundle_first):
        bundle = self.candidate_entry(self.candidate())
        output = self.build_output('proj/dist')
        record = output / 'RULINGS.md'
        Path(bundle['authority_file']).rename(record)
        bundle['authority_file'] = str(record)
        other = self.entry(output)
        self.assert_conflict([bundle, other] if bundle_first else [other, bundle], [record, output])

    def test_mixed_authority_under_build_output_bundle_first(self):
        self.authority_under_build_output(bundle_first=True)

    def test_mixed_authority_under_build_output_output_first(self):
        self.authority_under_build_output(bundle_first=False)

    def authority_is_member(self, bundle_first):
        bundle = self.candidate_entry(self.candidate())
        member = self.archive_fixture()
        record = Path(bundle['authority_file'])
        self.member_bytes(record.read_bytes())
        record.unlink()
        bundle['authority_file'] = str(self.original)
        self.assert_conflict([bundle, member] if bundle_first else [member, bundle],
                             [self.original, Path(bundle['path'])])

    def test_mixed_authority_is_member_bundle_first(self):
        self.authority_is_member(bundle_first=True)

    def test_mixed_authority_is_member_member_first(self):
        self.authority_is_member(bundle_first=False)

    def shared_receipts_under_build_output(self, output_first):
        page = self.archive_fixture()
        other = self.original.with_name('other.txt')
        other.write_bytes(b'page')
        for record, key in ((self.proof['MANIFEST'], 'files'), (self.proof['receipt'][0], 'members'),
                            (self.proof['recovery'], 'members')):
            row = record[key][0]
            record[key].append(dict(row, path=row['path'].replace('page.txt', 'other.txt')))
        self.proof['receipt'][0]['files'] = 2
        self.proof['recovery'].update(files=2, bytes=8)
        self.proof['MANIFEST']['total_bytes'] = self.proof['pack']['source_bytes'] = 8
        self.write_archive_proof()
        output = self.build_output('proj/dist')
        folder = output / self.folder.name
        self.folder.rename(folder)
        page['receipt_dir'] = str(folder)
        rows = [self.entry(output), page, dict(page, path=str(other))]
        self.assert_conflict(rows if output_first else rows[::-1],
                             [self.original, other, folder / 'verify.json', output])

    def test_mixed_shared_receipts_under_build_output_output_first(self):
        self.shared_receipts_under_build_output(output_first=True)

    def test_mixed_shared_receipts_under_build_output_output_last(self):
        self.shared_receipts_under_build_output(output_first=False)

    def bundle_hard_linked_to_member(self, member_first):
        checkout, member = self.proof_as_member('bundle')
        link = self.home / 'bundles' / 'linked.bundle'
        link.parent.mkdir()
        os.link(self.original, link)
        checkout['bundles'] = [str(link)]
        self.assert_conflict([member, checkout] if member_first else [checkout, member],
                             [self.original, link, self.tracked])

    def test_mixed_bundle_hard_linked_checkout_first(self):
        self.bundle_hard_linked_to_member(member_first=False)

    def test_mixed_bundle_hard_linked_member_first(self):
        self.bundle_hard_linked_to_member(member_first=True)

    def test_retired_archive_symlink(self):
        entry = self.retired()
        link = self.base / 'link'
        link.symlink_to(self.bundle)
        self.assert_refused(dict(entry, bundles=[str(link)]), 'without symlinks')

    def test_retired_incremental(self):
        entry = self.retired()
        self.new_tip()
        thin = self.base / 'thin.bundle'
        self.repo_git('bundle', 'create', str(thin), 'main', '^start')
        entry['bundles'].append(str(thin))
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)

    def test_retired_combined_stash(self):
        entry = self.retired(stash=True)
        Path(entry['patches'][0]).write_bytes(self.repo_git('show', '--format=oneline', '-p', '--binary', 'stash@{0}'))
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)

    def test_retired_older_stash_missing_patch(self):
        entry = self.retired(stash=True)
        self.tracked.write_text('another stash')
        self.repo_git('stash', 'push')
        self.patch.write_bytes(self.repo_git('stash', 'show', '-p', '--binary', '--include-untracked', 'stash@{0}'))
        self.assert_refused(dict(entry, patches=[str(self.patch)]), 'stash@{1}')

    def test_retired_malformed_gh(self):
        entry = self.retired()
        self.stub('gh', "echo '[{}]'")
        self.assert_refused(entry, 'gh pr list returned incomplete')

    def test_retired_hidden_edit(self):
        entry = self.retired()
        self.repo_git('update-index', '--assume-unchanged', 'file')
        self.tracked.write_text('hidden')
        self.assert_refused(entry, 'index has hidden')

    def test_retired_final_checks_reach_bound_removal(self):
        entry = self.retired(stash=True, edits=True)
        with mock.patch.object(self.module, 'remove_bound') as remove:
            result = self.apply_with([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        remove.assert_called_once()
        self.assertIn('.git/HEAD', remove.call_args.args[1])
        self.assertTrue(self.tracked.exists())

    # ------------------------------------------------------------ release asset copies
    def asset_copy(self, files=('Fixture.zip',), *, tag_name='v1.2.3', draft=False, digest=True):
        folder = self.home / 'build/1.2.3'
        folder.mkdir(parents=True)
        assets = []
        for name in files:
            data = name.encode()
            (folder / name).write_bytes(data)
            asset = {'name': name}
            if digest:
                asset['digest'] = 'sha256:' + hashlib.sha256(data).hexdigest()
            assets.append(asset)
        view = {'tagName': tag_name, 'assets': assets}
        if draft is not None:
            view['isDraft'] = draft
        (self.release_dir / 'v1.2.3.json').write_text(json.dumps(view))
        return folder, self.entry(folder, 'release-asset-copy', release={'repo': 'owner/app', 'tag': 'v1.2.3'})

    def test_asset_copy_matches(self):
        folder, entry = self.asset_copy(('Fixture.zip', 'Notes.txt'))
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout)
        self.assertEqual((folder / 'Fixture.zip').read_bytes(), b'Fixture.zip')

    def test_asset_copy_extra_file(self):
        folder, entry = self.asset_copy()
        (folder / 'extra').write_bytes(b'local')
        self.assert_refused(entry, 'no single asset named extra')

    def test_asset_copy_subfolder(self):
        folder, entry = self.asset_copy()
        (folder / 'nested').mkdir()
        self.assert_refused(entry, 'nested is not a regular file')

    def test_asset_copy_symlink(self):
        folder, entry = self.asset_copy()
        (folder / 'link').symlink_to('Fixture.zip')
        self.assert_refused(entry, 'link is not a regular file')

    def test_asset_copy_changed_byte(self):
        folder, entry = self.asset_copy(('Fixture.zip', 'Notes.txt'))
        (folder / 'Notes.txt').write_bytes(b'Notes.txX')
        self.assert_refused(entry, 'Notes.txt sha256 does not match owner/app v1.2.3 asset digest')

    def test_asset_copy_wrong_name(self):
        folder, entry = self.asset_copy()
        (folder / 'Fixture.zip').rename(folder / 'Other.zip')
        self.assert_refused(entry, 'no single asset named Other.zip')

    def test_asset_copy_missing_digest(self):
        _, entry = self.asset_copy(digest=False)
        self.assert_refused(entry, 'Fixture.zip has no sha256 digest')

    def test_asset_copy_empty(self):
        _, entry = self.asset_copy(())
        self.assert_refused(entry, 'release-asset-copy: directory is empty')

    def test_asset_copy_wrong_repo(self):
        _, entry = self.asset_copy()
        entry['release']['repo'] = 'other/project'
        self.assert_refused(entry, 'unexpected gh release view v1.2.3 --repo other/project')

    def test_asset_copy_tag_mismatch(self):
        _, entry = self.asset_copy(tag_name='v1.2.4')
        self.assert_refused(entry, 'owner/app v1.2.3 is not a published release')

    def test_asset_copy_isdraft_missing(self):
        _, entry = self.asset_copy(draft=None)
        self.assert_refused(entry, 'owner/app v1.2.3 is not a published release')

    def test_asset_copy_draft(self):
        _, entry = self.asset_copy(draft=True)
        self.assert_refused(entry, 'owner/app v1.2.3 is not a published release')
        # The asset-specific check would mask a regression in the shared lookup.
        with mock.patch.dict(os.environ, self.child_env(), clear=True):
            with self.assertRaisesRegex(self.module.Refused, 'is not a published release'):
                self.module.release_view('owner/app', 'v1.2.3')

    def test_asset_copy_keeps_deny_lists(self):
        _, entry = self.asset_copy(('state.db',))
        self.assert_refused(entry, 'contains database (state.db)')

    def test_asset_copy_outside_home(self):
        _, entry = self.asset_copy()
        self.assert_refused(dict(entry, path=str(self.release_dir)), 'outside the home')

    def test_asset_copy_forbids_asset_field(self):
        _, entry = self.asset_copy()
        entry['release']['asset'] = 'Fixture.zip'
        self.assert_refused(entry, 'release-asset-copy: release must contain only')

    # ------------------------------------------------------------ happy paths
    def test_folder_start_synced_before_unlink_and_retry_checks_remaining_files(self):
        folder = self.build_output()
        entry = self.entry(folder)
        synced = []
        sync, unlink = os.fsync, os.unlink

        def record(fd):
            sync(fd)
            if os.path.samestat(os.fstat(fd), self.receipts_path().stat()):
                synced.append(self.receipts()[-1])

        def stop(name, **kwargs):
            unlink(name, **kwargs)
            if name == 'pkg.js':
                raise SystemExit(99)

        result = self.apply_with([entry], patches=[mock.patch.object(os, 'fsync', record),
                                                   mock.patch.object(os, 'unlink', stop)])
        self.assertEqual(result.returncode, 99)
        self.assertFalse((folder / 'pkg.js').exists())
        self.assertEqual([r['verdict'] for r in synced], ['STARTED'])
        start = synced[0]
        self.assertEqual(start['root'], [folder.stat().st_dev, folder.stat().st_ino])
        self.assertIn('root_birth_ns', start)
        (folder / 'db.sqlite').touch()
        blocked = self.assert_refused(entry, 'database')
        self.assertIn(f"unfinished removal from preview {start['preview']}", blocked.stdout)
        (folder / 'db.sqlite').unlink()
        self.assertEqual(self.apply_with([entry]).returncode, 0)
        self.assertEqual(self.receipts()[-1]['retry_of'], start['preview'])
        self.assertFalse(folder.exists())

    def test_cache_partial_retry_survives_failed_check_and_rejects_stale_start(self):
        folder = self.home / '.cache/pip'
        folder.mkdir(parents=True)
        for name in ('a', 'b'):
            (folder / name).write_text('fixture')
        entry = self.entry(folder, 'cache')
        unlink = os.unlink

        def stop(name, **kwargs):
            if name == 'b':
                raise OSError('fixture stop')
            unlink(name, **kwargs)

        failed = self.apply_with([entry], patches=[mock.patch.object(os, 'unlink', stop)])
        self.assertIn('fixture stop', failed.stderr)
        self.assertFalse((folder / 'a').exists())
        self.assertTrue((folder / 'b').exists())
        self.assertTrue(self.receipts()[-1].get('during_removal'))
        prior = self.receipts()[-1]['preview']
        check = mock.patch.object(self.module, 'remove_bound', side_effect=OSError('fixture check'))
        failed = self.apply_with([entry], patches=[check])
        self.assertIn('fixture check', failed.stderr)
        start, end = self.receipts()[-2:]
        self.assertFalse(end['during_removal'])
        self.assertEqual(end['retry_of'], prior)
        preview = self.run_tool([entry])
        self.assertIn(f"continues an unfinished removal from preview {start['preview']}", preview.stdout)
        with self.receipts_path().open('a+') as log:
            self.module.Receipts.write(log, dict(start, root_birth_ns=-1))
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(applied.returncode, 2, applied.stderr)
        self.assertTrue((folder / 'b').exists())
        self.assertNotIn('continues an unfinished removal', self.run_tool([entry]).stdout)
        with self.receipts_path().open('a+') as log:
            self.module.Receipts.write(log, dict(start, root=[-1, -1]))
        self.assertNotIn('continues an unfinished removal', self.run_tool([entry]).stdout)

    def test_folder_start_sync_failure_keeps_contents(self):
        folder = self.build_output()
        sync = mock.patch.object(os, 'fsync', side_effect=OSError('fixture sync failure'))
        result = self.apply_with([self.entry(folder)], patches=[sync])
        self.assertIn('fixture sync failure', result.stderr)
        self.assertTrue((folder / 'pkg.js').is_file())
        self.assertNotIn('unfinished removal', self.run_tool([self.entry(folder)]).stdout)

    def test_build_output_preview_then_apply(self):
        target = self.build_output()
        result = self.run_tool([self.entry(target)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'])
        self.assertTrue(target.exists(), 'preview must not delete')
        applied = self.run_tool([self.entry(target)], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(target.exists())
        self.assertTrue((self.home / 'proj').exists())
        rows = self.receipts()
        self.assertEqual([r['verdict'] for r in rows], ['ELIGIBLE', 'STARTED', 'REMOVED'])
        self.assertEqual(rows[-1]['caller']['t3_thread'], 'thread:fixture')
        self.assertEqual(rows[-1]['authority'], 'test ruling, row 0')
        self.assertGreater(rows[-1]['bytes'], 0)
        mode = self.receipts_path().stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_nested_tree_with_symlinks_is_removed_without_following(self):
        target = self.build_output()
        outside = self.base / 'outside-keep'
        outside.mkdir()
        (outside / 'keep.txt').write_text('never followed')
        (target / 'a/b/c').mkdir(parents=True)
        (target / 'a/b/c/deep.js').write_text('x')
        os.symlink(outside, target / 'a/link-to-outside')
        os.symlink(outside / 'keep.txt', target / 'file-link')
        applied = self.apply_with([self.entry(target)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(target.exists())
        self.assertTrue((outside / 'keep.txt').exists())

    def test_cache_happy_path(self):
        target = self.home / '.cache/pip'
        (target / 'wheels').mkdir(parents=True)
        (target / 'wheels/a.whl').write_bytes(b'x')
        result = self.run_tool([self.entry(target, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(target, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(target.exists())

    def test_documented_apply_receipts(self):
        cache = self.home / '.cache/pip'
        cache.mkdir(parents=True)
        (cache / 'wheel').write_bytes(b'fixture')
        runtime, _ = self.runtime_pair()
        result = self.apply_with([self.entry(cache, 'cache'), self.entry(runtime, 'runtime-copy')])
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = [(r['kind'], r['verdict']) for r in self.receipts() if r['mode'] == 'apply']
        self.assertEqual(actual, [('cache', 'STARTED'), ('cache', 'REMOVED'), ('runtime-copy', 'REMOVED')])
        guide = (Path(__file__).resolve().parents[2] / 'docs/guarded-remove.md').read_text()
        section = guide.split('## Receipts\n', 1)[1].split('\n## ', 1)[0]
        example = re.findall(r'^\|\s*`(cache|runtime-copy)`\s*\|\s*`([A-Z]+)`\s*\|', section, re.M)
        self.assertEqual(example, actual, 'documented apply rows differ from the receipt log')

    def pnpm_store(self):
        """A pnpm store with v3, v10 and a v11 shaped like pnpm 11 writes it: content files, the
        links folder and the SQLite index (WAL mode) at the v11 root."""
        store = self.home / 'Library/pnpm/store'
        for version in ('v3', 'v10'):
            (store / version / 'files/00').mkdir(parents=True)
            (store / version / 'files/00/abc').write_text('content')
        v11 = store / 'v11'
        (v11 / 'files/ab').mkdir(parents=True)
        (v11 / 'files/ab/cdef0123').write_text('content')
        (v11 / 'links/left-pad/1.3.0/node_modules/left-pad').mkdir(parents=True)
        (v11 / 'links/left-pad/1.3.0/node_modules/left-pad/index.js').write_text('module.exports = 1')
        for name in ('index.db', 'index.db-wal', 'index.db-shm'):
            (v11 / name).write_bytes(b'SQLite format 3\0')
        return store, v11

    def test_pnpm_store_v11_with_its_index_is_eligible_and_removed(self):
        store, v11 = self.pnpm_store()
        result = self.run_tool([self.entry(v11, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(v11, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(v11.exists())
        self.assertTrue((store / 'v3/files/00/abc').exists() and (store / 'v10/files/00/abc').exists())

    def test_pnpm_store_neighbours_of_v11_are_not_on_the_cache_list(self):
        store, v11 = self.pnpm_store()
        for rel in ('Library/pnpm/store/v3', 'Library/pnpm/store/v10', 'Library/pnpm/store', 'Library/pnpm'):
            with self.subTest(rel):
                self.assert_refused(self.entry(self.home / rel, 'cache'), 'closed cache list')
        self.assertTrue((v11 / 'index.db').exists() and (store / 'v3/files/00/abc').exists())

    def test_pnpm_store_v11_spelling_variants_are_not_on_the_cache_list(self):
        # The closed list compares the exact spelling, before anything is opened. On APFS these
        # aliases open the real v11; they are still refused. The path is ASCII, so NFC and NFD agree.
        _, v11 = self.pnpm_store()
        for rel in ('Library/pnpm/store/V11', 'library/pnpm/store/v11', 'Library/PNPM/store/v11'):
            with self.subTest(rel):
                self.assert_refused(self.entry(self.home / rel, 'cache'), 'closed cache list')
        self.assertTrue((v11 / 'index.db').exists())

    def test_pnpm_store_v11_refuses_any_other_database_file(self):
        def file(rel):
            return lambda v11: (v11 / rel).write_bytes(b'SQLite format 3\0')
        cases = [
            ('second db at the root', file('other.db')),
            ('sqlite at the root', file('state.sqlite')),
            ('rollback journal', file('index.db-journal')),
            ('index.db in a subfolder', file('files/ab/index.db')),
            ('index.db in links', file('links/left-pad/1.3.0/index.db')),
            ('index.db-wal in a subfolder', file('files/index.db-wal')),
            ('index.db as a folder', lambda v11: (
                (v11 / 'index.db').unlink(), (v11 / 'index.db').mkdir())),
        ]
        for label, prepare in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                _, v11 = self.pnpm_store()
                prepare(v11)
                self.assert_refused(self.entry(v11, 'cache'), 'contains database')
                self.assertTrue((v11 / 'files/ab/cdef0123').exists())

    def test_pnpm_store_v11_keeps_the_other_deny_lists(self):
        _, v11 = self.pnpm_store()
        token = v11 / 'links/js-tokens/4.0.0/node_modules/js-tokens'
        token.mkdir(parents=True)
        (token / 'index.js').write_text('module.exports = 1')
        self.assert_refused(self.entry(v11, 'cache'), 'contains secret')

    def test_pnpm_index_allowance_does_not_reach_other_caches(self):
        target = self.home / '.cache/pip'
        target.mkdir(parents=True)
        for name in ('index.db', 'index.db-wal', 'index.db-shm'):
            (target / name).write_bytes(b'SQLite format 3\0')
        self.assert_refused(self.entry(target, 'cache'), 'contains database')

    # A v11 store whose links/ files are all pnpm copies of files/ entries. The names hit every name
    # deny class and both folder rules; the hashes prove each one is a content-addressed copy in the
    # store, not where its bytes came from (these are arbitrary local bytes, never published).
    PACKAGE = 'links/@/agent-device/0.21.36/' + 'ab' * 32 + '/node_modules/agent-device'
    STORE_FILES = {
        'dist/ios/RunnerListenerToken.swift': b'final class RunnerListenerToken {}\n',
        'lib/credentials.js': b'module.exports = {};\n',
        'lib/index.js': b'module.exports = require("./credentials");\n',
        'scripts/backup-daily.sh': b'#!/bin/sh\necho daily\n',
        'assets/silero.onnx': b'onnx-bytes',
        'models/weights.bin': b'\x00weights',
        'sessions/run.jsonl': b'{"step": 1}\n',
        'node_modules/tokenizers/index.js': b'export const tokenize = 1;\n',
        'node_modules/tokenizers/lib/tokenizer.js': b'export const vocab = {};\n',
        'certs/cacert.pem': b'-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n',
        'keys/signing.key': b'fixture key bytes\n',
    }

    def test_pnpm_store_v11_proof_never_exempts_databases_or_key_files(self):
        # The proof shows a content-addressed copy, not provenance (a local tarball lands in files/ too).
        # A proven copy named like a database or a key file keeps every check; the folders above it are
        # not proven. Other proven names (cacert.pem, *Token*) stay exempt: the happy path covers them.
        cases = ['lib/.npmrc', 'lib/state.db', 'lib/index.db-wal', 'config/.env', 'config/.env.production',
                 'config/.netrc', 'config/.pypirc', 'config/auth.json', 'ssh/id_rsa', 'ssh/id_ed25519.pub',
                 'ssh/id_ecdsa', 'ssh/id_dsa', 'vault/team.kdbx', 'vault/login.keychain-db', 'certs/client.p12',
                 'certs/client.pfx']
        for rel in cases:
            with self.subTest(rel):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.base / 'outside-project', ignore_errors=True)
                v11, _ = self.store_v11(files=dict(self.STORE_FILES, **{rel: b'proven bytes for ' + rel.encode()}))
                label = 'database' if rel in ('lib/state.db', 'lib/index.db-wal') else 'secret'
                self.assert_refused(self.entry(v11, 'cache'), f'contains {label} ({self.PACKAGE}/{rel})')
                with self.module.check_path(v11, self.home) as bound:
                    keys = self.module.pnpm_store_proof(bound)[0]
                folder = f'{self.PACKAGE}/{rel.rsplit("/", 1)[0]}'
                self.assertNotIn(f'{self.PACKAGE}/{rel}', keys)
                self.assertNotIn(folder, keys)
                self.assertIn(f'{self.PACKAGE}/lib/index.js', keys)
        # A folder named like a key file is not proven either, even when every file below it is.
        shutil.rmtree(self.home / 'Library', ignore_errors=True)
        shutil.rmtree(self.base / 'outside-project', ignore_errors=True)
        v11, _ = self.store_v11(files=dict(self.STORE_FILES, **{'id_rsa/readme.txt': b'proven readme'}))
        self.assert_refused(self.entry(v11, 'cache'), f'contains secret ({self.PACKAGE}/id_rsa)')

    # expo-sqlite ships a Java package folder in a local Maven repo: database words mid-name, no database files.
    MAVEN = 'local-maven-repo/host/exp/exponent/expo.modules.sqlite'
    EXPO_SQLITE = {
        f'{MAVEN}/58.0.18/expo.modules.sqlite-58.0.18.pom': b'<project>expo.modules.sqlite</project>\n',
        f'{MAVEN}/58.0.18/expo.modules.sqlite-58.0.18.module': b'{"formatVersion": "1.1"}\n',
        f'{MAVEN}/58.0.18/expo.modules.sqlite-58.0.18.aar': b'PK\x03\x04aar-bytes',
        f'{MAVEN}/58.0.18/expo.modules.sqlite-58.0.18.aar.sha512': b'ab' * 64 + b'\n',
        'cache.db/readme.txt': b'a folder named like a database\n',
    }

    def test_pnpm_store_v11_proof_exempts_database_words_mid_name_and_database_named_folders(self):
        # Only a regular file whose name ends in a database suffix is never exempt. A folder named like a
        # database follows the folder rule, and a name with a database word mid-name is a proven name.
        v11, _ = self.store_v11(files=dict(self.STORE_FILES, **self.EXPO_SQLITE))
        result = self.run_tool([self.entry(v11, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        with self.module.check_path(v11, self.home) as bound:
            keys = self.module.pnpm_store_proof(bound)[0]
        for rel in [*self.EXPO_SQLITE, self.MAVEN, f'{self.MAVEN}/58.0.18', 'cache.db']:
            self.assertIn(f'{self.PACKAGE}/{rel}', keys)

    def test_pnpm_store_v11_proof_never_exempts_files_ending_in_a_database_suffix(self):
        # (file, the entry the refusal names, its folder). The folders above the file lose their proof, so a
        # folder named like a database then meets the plain deny list first, in walk order.
        cases = [(rel, rel, None) for rel in ('state.db', 'x.sqlite3', 'y.db-wal', 'Z.SQLITE', 'cache.realm')] + [
            ('lib/state.db', 'lib/state.db', 'lib'),
            (f'{self.MAVEN}/58.0.18/x.sqlite3', self.MAVEN, f'{self.MAVEN}/58.0.18')]
        for rel, refused, folder in cases:
            with self.subTest(rel):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.base / 'outside-project', ignore_errors=True)
                files = dict(self.STORE_FILES, **self.EXPO_SQLITE, **{rel: b'proven bytes for ' + rel.encode()})
                v11, _ = self.store_v11(files=files)
                self.assert_refused(self.entry(v11, 'cache'), f'contains database ({self.PACKAGE}/{refused})')
                with self.module.check_path(v11, self.home) as bound:
                    keys = self.module.pnpm_store_proof(bound)[0]
                self.assertNotIn(f'{self.PACKAGE}/{rel}', keys)
                self.assertNotIn(self.PACKAGE, keys)
                if folder:
                    self.assertNotIn(f'{self.PACKAGE}/{folder}', keys)
                self.assertIn(f'{self.PACKAGE}/cache.db', keys)  # an untouched folder keeps its proof

    def store_v11(self, root=None, files=None, index=True, tokens=True):
        """Write files (rel -> bytes) under links/PACKAGE and each one's pnpm copy under files/; an
        -exec content entry; an empty tokens/ folder; the index; projects/ symlinks to a project
        outside the store. Returns (v11, project)."""
        v11 = root or self.home / 'Library/pnpm/store/v11'
        files = dict(self.STORE_FILES if files is None else files)
        files['bin/cli'] = b'#!/usr/bin/env node\n'
        for rel, data in files.items():
            digest = hashlib.sha512(data).hexdigest()
            content = v11 / 'files' / digest[:2] / (digest[2:] + ('-exec' if rel == 'bin/cli' else ''))
            content.parent.mkdir(parents=True, exist_ok=True)
            content.write_bytes(data)
            copy = v11 / self.PACKAGE / rel
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(data)
        (v11 / self.PACKAGE / 'bin/cli').chmod(0o755)
        if tokens:
            (v11 / self.PACKAGE / 'node_modules/tokens').mkdir(parents=True)
        if index:
            (v11 / 'index.db').write_bytes(b'SQLite format 3\0')
        project = self.base / 'outside-project'
        project.mkdir(exist_ok=True)
        (project / 'package.json').write_text('{}')
        (v11 / 'projects').mkdir()
        for name in ('0a1b2c3d', '4e5f6a7b'):
            (v11 / 'projects' / name).symlink_to(project)
        return v11, project

    def content_path(self, v11, data):
        digest = hashlib.sha512(data).hexdigest()
        return v11 / 'files' / digest[:2] / digest[2:]

    def test_pnpm_store_v11_proven_package_files_are_eligible_and_removed(self):
        v11, project = self.store_v11()
        result = self.run_tool([self.entry(v11, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(v11, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(v11.exists())
        # The projects/ symlinks were unlinked, never followed: the project they point at survives.
        self.assertEqual((project / 'package.json').read_text(), '{}')

    def test_pnpm_store_v11_unproven_files_keep_every_check(self):
        package = 'Library/pnpm/store/v11/' + self.PACKAGE
        cred = b'module.exports = {};\n'

        def rename_content(new_name):
            def prepare(v11):
                source = self.content_path(v11, cred)
                target = source.parent / new_name(source.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                source.rename(target)
            return prepare

        def symlink_content(v11):
            source = self.content_path(v11, cred)
            source.rename(v11 / 'moved')
            source.symlink_to(v11 / 'moved')

        def write(rel, data=b'x'):
            def prepare(v11):
                (v11 / rel).parent.mkdir(parents=True, exist_ok=True)
                (v11 / rel).write_bytes(data)
            return prepare

        cases = [
            ('files/ name is not the content hash', rename_content(lambda n: ('0' if n[0] != '0' else '1') + n[1:]),
             'contains secret'),
            ('files/ name one character short', rename_content(lambda n: n[:-1]), 'contains secret'),
            ('files/ entry in a subfolder', rename_content(lambda n: 'sub/' + n), 'contains secret'),
            ('files/ entry is a symlink', symlink_content, 'contains secret'),
            ('links/ copy has no files/ entry', lambda v11: self.content_path(v11, cred).unlink(), 'contains secret'),
            ('unlisted .env in links/', write(self.PACKAGE + '/.env'), 'contains secret'),
            ('models/ with an unproven .safetensors', write(self.PACKAGE + '/models/extra.safetensors'),
             'contains model'),
            ('models/ with an unproven plain file', write(self.PACKAGE + '/models/README'),
             f'contains model ({self.PACKAGE}/models/weights.bin)'),
            ('sessions/ with an unproven plain file', write(self.PACKAGE + '/sessions/notes.txt'),
             f'contains session history ({self.PACKAGE}/sessions/run.jsonl)'),
            ('tokenizers/ with one unproven file', write(self.PACKAGE + '/node_modules/tokenizers/lib/extra.js'),
             'contains secret'),
            ('a file in the empty tokens/ folder', write(self.PACKAGE + '/node_modules/tokens/index.js'),
             f'contains secret ({self.PACKAGE}/node_modules/tokens)'),
            ('regular file in projects/', write('projects/notes.txt'), 'pnpm store projects folder'),
            ('folder in projects/', lambda v11: (v11 / 'projects/sub').mkdir(), 'pnpm store projects folder'),
        ]
        for label, prepare, needle in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                v11, _ = self.store_v11()
                prepare(v11)
                self.assert_refused(self.entry(v11, 'cache'), needle)
                self.assertTrue((self.home / package / 'lib/credentials.js').exists())

    def test_pnpm_store_v11_projects_holds_only_symlinks(self):
        # Benign names everywhere, so only the projects/ rule can refuse.
        files = {'lib/index.js': b'module.exports = 1;\n'}
        cases = [
            ('only symlinks', lambda v11: None, None),
            ('a regular file', lambda v11: (v11 / 'projects/notes.txt').write_text('mine'), 'projects/notes.txt'),
            ('a folder', lambda v11: (v11 / 'projects/sub').mkdir(), 'projects/sub'),
            ('a symlink folder entry', lambda v11: (v11 / 'projects/sub').mkdir() or
             (v11 / 'projects/sub/link').symlink_to(self.base / 'outside-project'), 'projects/sub'),
        ]
        for label, prepare, where in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.base / 'outside-project', ignore_errors=True)
                v11, _ = self.store_v11(files=files, tokens=False)
                prepare(v11)
                if where is None:
                    result = self.run_tool([self.entry(v11, 'cache')])
                    self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
                else:
                    self.assert_refused(self.entry(v11, 'cache'),
                                        f'contains more than symlinks in the pnpm store projects folder ({where})')

    def test_pnpm_store_v11_links_copy_must_match_content_size(self):
        # sha512 cannot collide in a fixture, so a weak stand-in digest (the first byte) lets a links/
        # file of another size share a files/ entry's digest. The size must still refuse it.
        def weak(dir_fd, name, info):
            fd = os.open(name, os.O_RDONLY, dir_fd=dir_fd)
            try:
                return hashlib.sha512(os.read(fd, 1)).hexdigest()
            finally:
                os.close(fd)

        v11 = self.home / 'Library/pnpm/store/v11'
        digest = hashlib.sha512(b'c').hexdigest()
        (v11 / 'files' / digest[:2]).mkdir(parents=True)
        (v11 / 'files' / digest[:2] / digest[2:]).write_bytes(b'content')
        (v11 / 'links/pkg').mkdir(parents=True)
        (v11 / 'links/pkg/same-size-credentials.js').write_bytes(b'c123456')
        patch = mock.patch.object(self.module, 'store_digest', weak)
        result = self.run_tool([self.entry(v11, 'cache')], patches=[patch])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        (v11 / 'links/pkg/other-size-credentials.js').write_bytes(b'c12')
        result = self.run_tool([self.entry(v11, 'cache')], patches=[patch])
        self.assertIn('contains secret (links/pkg/other-size-credentials.js)', result.stdout)

    def test_pnpm_store_v11_large_binary_rule_still_applies_to_store_files(self):
        v11, _ = self.store_v11(files={'native/addon.bin': b'0123456789abcdef'})
        with mock.patch.object(self.module, 'LARGE_BIN', 8):
            self.assert_refused(self.entry(v11, 'cache'), f'contains model ({self.PACKAGE}/native/addon.bin)')

    def test_pnpm_store_v11_apply_hashes_again_and_binds_the_proven_bytes(self):
        # Same inode, size and mtime after the preview: the stat identity cannot tell. Apply proves the
        # content again, and the preview's proof digest must match, so nothing is removed.
        # credentials.js turns REFUSED; lib/index.js keeps the verdict and the stat identity, so only the
        # proof digest in the preview record can catch it.
        for rel in ('lib/credentials.js', 'lib/index.js'):
            with self.subTest(rel):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                v11, _ = self.store_v11()
                preview = self.run_tool([self.entry(v11, 'cache')])
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
                path = v11 / self.PACKAGE / rel
                before = path.stat()
                with open(path, 'r+b') as handle:
                    handle.write(b'X')
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                applied = self.run_tool([self.entry(v11, 'cache')], '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
                self.assertIn('tree or verdict changed since preview', applied.stderr)
                self.assertTrue(path.exists() and (v11 / 'index.db').exists())

    def test_pnpm_store_proof_reaches_only_the_v11_entry(self):
        def build(rel, kind):
            root = self.home / rel
            self.store_v11(root=root, index=False)  # outside v11, index.db would refuse first
            return self.entry(root, kind)

        onnx = self.PACKAGE + '/assets/silero.onnx'
        cases = [
            ('v10', lambda: build('Library/pnpm/store/v10', 'cache'), 'closed cache list'),
            ('store root', lambda: (self.store_v11(), self.entry(self.home / 'Library/pnpm/store', 'cache'))[1],
             'closed cache list'),
            # The first name hit in the walk is the proven .onnx: without the proof it is a model.
            ('another cache', lambda: build('.cache/pip', 'cache'), f'contains model ({onnx})'),
            ('non-cache kind', lambda: build('proj/dist', 'build-output'), f'contains model ({onnx})'),
            ('a store layout one level down in v11', lambda: (
                self.store_v11(root=self.home / 'Library/pnpm/store/v11/nested', index=False),
                self.entry(self.home / 'Library/pnpm/store/v11', 'cache'))[1], f'contains model (nested/{onnx})'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                for top in ('Library', '.cache', 'proj'):
                    shutil.rmtree(self.home / top, ignore_errors=True)
                shutil.rmtree(self.base / 'outside-project', ignore_errors=True)
                self.assert_refused(make(), needle)

    # Dependents of the global virtual store: a project or a global install whose node_modules links
    # into v11/links breaks when v11 goes, and lsof cannot see a symlink.
    LEFT_PAD = 'links/left-pad/1.3.0/node_modules/left-pad'

    def register(self, v11, project, name='0a1b2c3d'):
        """A projects/ registration, relative to the link's folder as pnpm writes it."""
        (v11 / 'projects').mkdir(exist_ok=True)
        if not (v11 / 'projects' / name).is_symlink():
            (v11 / 'projects' / name).symlink_to(os.path.relpath(project, v11 / 'projects'))

    def project_linking(self, v11, modules='proj/node_modules', name='left-pad', target=None):
        """A project whose modules/<name> links into the store's links/; registers <home>/proj."""
        link = self.home / modules / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target or v11 / self.LEFT_PAD)
        self.register(v11, self.home / 'proj')
        return link

    def assert_store_kept(self, v11):
        self.assertTrue((v11 / self.LEFT_PAD / 'index.js').exists() and (v11 / 'index.db').exists())

    def test_pnpm_store_v11_refuses_a_registered_project_linking_into_links(self):
        # The pre-review falsifier: the happy-path store plus ~/proj/node_modules/left-pad -> links/.
        real_realpath = os.path.realpath

        def firmlink(path, **kwargs):  # realpath stops at the alias, as at a firmlink; the identity climb must not
            # kwargs: Path.resolve (script_sha256) passes strict= through os.path.realpath.
            if os.path.islink(path) and '/alias/' in os.readlink(path):
                return os.path.normpath(os.readlink(path))
            return real_realpath(path, **kwargs)

        cases = [
            ('a direct link', lambda v11: None, []),
            ('a case-variant spelling', lambda v11: Path(str(v11).replace('/pnpm/', '/PNPM/')) / self.LEFT_PAD, []),
            ('through a symlinked alias of the store', lambda v11: (
                (self.home / 'alias').symlink_to(v11), self.home / 'alias' / self.LEFT_PAD)[1], []),
            ('an alias spelling realpath cannot see', lambda v11: (
                (self.home / 'alias').symlink_to(v11), self.home / 'alias' / self.LEFT_PAD)[1],
             [mock.patch.object(self.module.os.path, 'realpath', firmlink)]),
        ]
        for label, target, patches in cases:
            with self.subTest(label):
                for top in ('Library', 'proj', 'alias'):
                    path = self.home / top
                    path.unlink() if path.is_symlink() else shutil.rmtree(path, ignore_errors=True)
                _, v11 = self.pnpm_store()
                if label == 'a case-variant spelling' and not target(v11).exists():
                    continue  # a case-sensitive fixture volume has no such alias
                link = self.project_linking(v11, target=target(v11))
                result = self.run_tool([self.entry(v11, 'cache')], patches=patches)
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
                self.assertIn('in use: 1 link from ~/proj into the store', result.stdout)
                self.assert_store_kept(v11)
                self.assertTrue(link.exists())

    def test_pnpm_store_v11_refuses_a_link_in_a_nested_workspace_package(self):
        _, v11 = self.pnpm_store()
        (self.home / 'proj/node_modules/.pnpm').mkdir(parents=True)
        self.project_linking(v11, 'proj/packages/app/node_modules/@acme')
        self.project_linking(v11, 'proj/packages/app/node_modules/.pnpm/node_modules')
        self.assert_refused(self.entry(v11, 'cache'), 'in use: 2 links from ~/proj into the store')
        self.assert_store_kept(v11)

    def test_pnpm_store_v11_refuses_a_global_install_linking_into_links(self):
        cases = [('~/Library/pnpm/global', self.home / 'Library/pnpm', None),
                 ('$PNPM_HOME/global', self.base / 'pnpm-home', str(self.base / 'pnpm-home'))]
        for label, pnpm_home, env in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.base / 'pnpm-home', ignore_errors=True)
                _, v11 = self.pnpm_store()
                link = pnpm_home / 'global/5/node_modules/left-pad'
                link.parent.mkdir(parents=True)
                link.symlink_to(v11 / self.LEFT_PAD)
                result = self.run_tool([self.entry(v11, 'cache')], extra_env={'PNPM_HOME': env} if env else None)
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
                where = '~/Library/pnpm/global' if env is None else str(pnpm_home / 'global')
                self.assertIn(f'in use: 1 link from {where} into the store', result.stdout)
                self.assert_store_kept(v11)

    def test_pnpm_store_v11_refuses_when_the_dependents_walk_reaches_its_bounds(self):
        cases = [('entry count', 'MAX_DEPENDENT_ENTRIES', 3, 'more than 3 entries to check (at ~/proj)'),
                 ('folder depth', 'MAX_DEPENDENT_DEPTH', 2, '~/proj/a/b/c is more than 2 folders deep')]
        for label, name, value, needle in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.home / 'proj', ignore_errors=True)
                _, v11 = self.pnpm_store()
                (self.home / 'proj/a/b/c').mkdir(parents=True)
                for index in range(4):
                    (self.home / 'proj' / f'file{index}.js').write_text('1')
                self.register(v11, self.home / 'proj')
                result = self.run_tool([self.entry(v11, 'cache')],
                                       patches=[mock.patch.object(self.module, name, value, create=True)])
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
                self.assertIn('cannot prove nothing links into the store: ' + needle, result.stdout)

    def test_pnpm_store_v11_refuses_an_unreadable_registered_project(self):
        for label, rel, needle in (('the project folder', 'proj', 'cannot read ~/proj (Permission denied)'),
                                   ('a folder inside it', 'proj/packages',
                                    'cannot read ~/proj/packages (Permission denied)')):
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.home / 'proj', ignore_errors=True)
                _, v11 = self.pnpm_store()
                locked = self.home / rel
                locked.mkdir(parents=True)
                self.register(v11, self.home / 'proj')
                locked.chmod(0)
                try:
                    self.assert_refused(self.entry(v11, 'cache'), 'cannot prove nothing links into the store: ' + needle)
                finally:
                    locked.chmod(0o755)

    def test_pnpm_store_v11_projects_without_links_into_the_store_stay_eligible(self):
        def local_store_project(v11):
            # pnpm's default layout: node_modules/<name> links into the project's own node_modules/.pnpm.
            pkg = self.home / 'proj/node_modules/.pnpm/left-pad@1.3.0/node_modules'
            (pkg / 'left-pad').mkdir(parents=True)
            (pkg / 'left-pad/index.js').write_text('module.exports = 1')
            (pkg / 'dep').symlink_to('../../dep@1.0.0/node_modules/dep')
            (self.home / 'proj/node_modules/left-pad').symlink_to('.pnpm/left-pad@1.3.0/node_modules/left-pad')
            (self.home / 'proj/node_modules/gone').symlink_to(self.home / 'nowhere/links/x')
            (self.home / 'proj/packages/app/node_modules').mkdir(parents=True)
            self.register(v11, self.home / 'proj')

        def stale(v11):
            (self.home / 'proj').mkdir()
            self.register(v11, self.home / 'proj')
            self.register(v11, self.home / 'removed-worktree', '4e5f6a7b')
            os.rmdir(self.home / 'proj')

        cases = [('stale registrations whose targets are gone', stale),
                 ('no projects folder', lambda v11: None),
                 ('a project using a local node_modules/.pnpm', local_store_project)]
        for label, prepare in cases:
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.home / 'proj', ignore_errors=True)
                _, v11 = self.pnpm_store()
                prepare(v11)
                result = self.run_tool([self.entry(v11, 'cache')])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(v11, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(v11.exists())
        self.assertTrue((self.home / 'proj/node_modules/left-pad/index.js').exists())

    def test_pnpm_store_v11_apply_refuses_a_project_that_links_in_after_the_preview(self):
        # Between preview and apply, the apply's own evaluation sees it; right before the removal
        # (after the apply's evaluation passed), the last check sees it.
        for label, on_call in (('before apply', None), ('right before the removal', 2)):
            with self.subTest(label):
                shutil.rmtree(self.home / 'Library', ignore_errors=True)
                shutil.rmtree(self.home / 'proj', ignore_errors=True)
                _, v11 = self.pnpm_store()
                (self.home / 'proj').mkdir()
                self.register(v11, self.home / 'proj')
                manifest = [self.entry(v11, 'cache')]
                preview = self.run_tool(manifest)
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)

                def link_in():
                    (self.home / 'proj/node_modules').mkdir()
                    (self.home / 'proj/node_modules/left-pad').symlink_to(v11 / self.LEFT_PAD)
                patches = []
                if on_call is None:
                    link_in()
                else:
                    patches = [self.unused_hook(on_call, link_in)]
                applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview), patches=patches)
                self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                if on_call is None:
                    self.assertIn('tree or verdict changed since preview', applied.stderr)
                else:
                    self.assertIn('in use: 1 link from ~/proj into the store', applied.stderr)
                self.assert_store_kept(v11)
                self.assertTrue((self.home / 'proj/node_modules/left-pad/index.js').exists())

    def fresh_home(self):
        """An empty fixture home (and no $PNPM_HOME folder or outside project) for the next subtest."""
        for child in self.home.iterdir():
            child.unlink() if child.is_symlink() or not child.is_dir() else shutil.rmtree(child)
        for path in (self.base / 'pnpm-home', self.base / 'outside-project'):
            shutil.rmtree(path, ignore_errors=True)

    def workspace_package(self):
        """A real package folder outside the store: ~/workspace/left-pad/index.js."""
        package = self.home / 'workspace/left-pad'
        package.mkdir(parents=True)
        (package / 'index.js').write_text('module.exports = 2')
        return package

    def test_pnpm_store_v11_refuses_a_link_whose_hops_pass_through_the_store(self):
        # Codex round 1, finding 1: the realpath ends outside the store, but an intermediate symlink lives
        # inside it, so removing the store breaks the chain.
        def through_links_alias(v11):
            (v11 / 'links/alias').symlink_to(self.workspace_package())
            return v11 / 'links/alias'

        def through_a_root_link(v11):
            (v11 / 'alias').symlink_to(self.workspace_package())
            return v11 / 'alias'

        def middle_hop(v11):
            (v11 / 'links/alias').symlink_to(self.workspace_package())
            (self.home / 'hop').symlink_to(v11 / 'links/alias')
            return self.home / 'hop'

        def relative_hops(v11):
            self.workspace_package()
            (v11 / 'links/alias').symlink_to('../../../../../workspace/left-pad')
            (self.home / 'hop').symlink_to('Library/pnpm/store/v11/links/alias')
            return self.home / 'hop'

        def through_and_back_out(v11):
            self.workspace_package()
            return v11 / 'links/../../../../../workspace/left-pad'  # real store folders, then '..' out

        for label, prepare in (('a symlink in links/', through_links_alias), ('a symlink at the store root', through_a_root_link),
                               ('a store symlink reached through an outside hop', middle_hop),
                               ('relative links all the way', relative_hops),
                               ('store folders, then back out with ..', through_and_back_out)):
            with self.subTest(label):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                link = self.project_linking(v11, target=prepare(v11))
                self.assertEqual((link / 'index.js').read_text(), 'module.exports = 2')
                self.assert_refused(self.entry(v11, 'cache'), 'in use: 1 link from ~/proj into the store')
                self.assert_store_kept(v11)

    def test_pnpm_store_v11_scans_a_symlinked_node_modules(self):
        # Codex round 1, finding 2: node_modules itself is a symlink to a folder outside the store.
        cases = [('proj/node_modules', None), ('proj/node_modules', '../outside-modules'),
                 ('proj/packages/app/node_modules', None)]
        for modules, spelling in cases:
            with self.subTest(f'{modules} -> {spelling or "~/outside-modules"}'):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                outside = self.home / 'outside-modules'
                outside.mkdir()
                (outside / 'left-pad').symlink_to(v11 / self.LEFT_PAD)
                link = self.home / modules
                link.parent.mkdir(parents=True)
                link.symlink_to(spelling or outside)
                self.register(v11, self.home / 'proj')
                self.assertTrue((link / 'left-pad/index.js').exists())
                self.assert_refused(self.entry(v11, 'cache'), 'in use: 1 link from ~/proj into the store')
                self.assert_store_kept(v11)

    def test_pnpm_store_v11_reach_restarts_in_each_nested_node_modules(self):
        # Codex round 1, finding 3: a scoped link one level inside the innermost node_modules.
        for modules in ('proj/node_modules/a/node_modules/b/node_modules/@scope',
                        'proj/packages/app/node_modules/.pnpm/x@1/node_modules/x/node_modules/@scope'):
            with self.subTest(modules):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                self.project_linking(v11, modules)
                self.assert_refused(self.entry(v11, 'cache'), 'in use: 1 link from ~/proj into the store')
                self.assert_store_kept(v11)

    def test_pnpm_store_v11_rewalks_a_folder_reached_again_with_more_reach(self):
        # Codex round 2, finding 1: D = proj/node_modules/a/b/c/d is 4 levels into node_modules, so its @scope
        # folder is past the reach; <parent>/app/node_modules -> D (absolute) starts the count again at D.
        # 'packages' sorts after node_modules (D is first reached deep), 'apps' before it: both refuse.
        for parent in ('packages', 'apps'):
            with self.subTest(parent):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                deep = self.home / 'proj/node_modules/a/b/c/d'
                link = self.project_linking(v11, 'proj/node_modules/a/b/c/d/@scope')
                alias = self.home / 'proj' / parent / 'app/node_modules'
                alias.parent.mkdir(parents=True)
                alias.symlink_to(deep)
                self.assertTrue((alias / '@scope/left-pad/index.js').exists())
                self.assert_refused(self.entry(v11, 'cache'), 'in use: 1 link from ~/proj into the store')
                self.assert_store_kept(v11)
                self.assertTrue(link.exists())

    def test_pnpm_store_v11_refuses_a_scan_root_that_resolves_into_the_store(self):
        # Codex round 1, finding 4: the global root (or a registered project) is itself a path into the store.
        def global_link(v11):
            (self.home / 'Library/pnpm/global').symlink_to(v11 / self.LEFT_PAD)
            return '~/Library/pnpm/global resolves into the store'

        def global_through_hop(v11):
            (self.home / 'hop').symlink_to(v11 / 'links/left-pad/1.3.0')
            (self.home / 'Library/pnpm/global').symlink_to(self.home / 'hop/node_modules/left-pad')
            return '~/Library/pnpm/global resolves into the store'

        def global_through_store_alias(v11):
            (v11 / 'links/alias').symlink_to(self.workspace_package().parent)
            (self.home / 'Library/pnpm/global').symlink_to(v11 / 'links/alias')
            return '~/Library/pnpm/global resolves into the store'

        def pnpm_home_global(v11):
            (self.base / 'pnpm-home').mkdir()
            (self.base / 'pnpm-home/global').symlink_to(v11 / self.LEFT_PAD)
            return f'{self.base}/pnpm-home/global resolves into the store'

        def registration(v11):
            self.register(v11, v11 / self.LEFT_PAD)
            return f'~/Library/pnpm/store/v11/{self.LEFT_PAD} resolves into the store'

        for prepare in (global_link, global_through_hop, global_through_store_alias, pnpm_home_global, registration):
            with self.subTest(prepare.__name__):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                needle = prepare(v11)
                env = {'PNPM_HOME': str(self.base / 'pnpm-home')} if prepare is pnpm_home_global else None
                result = self.run_tool([self.entry(v11, 'cache')], extra_env=env)
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
                self.assertIn('in use: ' + needle, result.stdout)
                self.assert_store_kept(v11)

    def test_pnpm_store_v11_apply_refuses_a_file_rewritten_after_its_proof(self):
        # Codex round 1, finding 5: links/<pkg>/lib/credentials.js rewritten in place (same inode) after the
        # apply's proof. During the dependents scan, longer bytes change the tree digest; the same size with
        # its mtime put back changes only the ctime, which only the per-file check before unlink sees. After
        # the last digest, only the per-file check is left.
        def rewrite(path, same_size):
            def action():
                before = path.stat()
                data = path.read_bytes()
                with open(path, 'r+b') as handle:
                    handle.write(data.replace(b'{}', b'[]') if same_size else b'module.exports = {k: "rewritten"};\n')
                if same_size:
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return action

        def on_call(name, number, action, before):
            real, calls = getattr(self.module, name), []

            def wrapped(*args, **kwargs):
                calls.append(1)
                if before and len(calls) == number:
                    action()
                result = real(*args, **kwargs)
                if not before and len(calls) == number:
                    action()
                return result
            return mock.patch.object(self.module, name, wrapped)

        changed = 'is not the entry that was checked'
        # (label, the patched step, its call number during apply, rewrite before it runs, same size, needle)
        cases = [('during the dependents scan, longer', 'pnpm_store_dependents', 2, True, False,
                  'tree changed right before deletion'),
                 ('during the dependents scan, same size and mtime', 'pnpm_store_dependents', 2, True, True, changed),
                 ('after the last digest, longer', 'tree_identity', 1, False, False, changed),
                 ('after the last digest, same size and mtime', 'tree_identity', 1, False, True, changed)]
        for label, name, number, before, same_size, needle in cases:
            with self.subTest(label):
                self.fresh_home()
                v11, _ = self.store_v11()
                path = v11 / self.PACKAGE / 'lib/credentials.js'
                manifest = [self.entry(v11, 'cache')]
                preview = self.run_tool(manifest)
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
                inode = path.stat().st_ino
                applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview),
                                        patches=[on_call(name, number, rewrite(path, same_size), before)])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertIn(needle, applied.stderr)
                self.assertEqual(path.stat().st_ino, inode)  # rewritten in place, then kept
                self.assertNotEqual(path.read_bytes(), self.STORE_FILES['lib/credentials.js'])

    def hard_linked_store(self):
        """store_v11 with links/<pkg>/lib/credentials.js a hard link to its files/<hh>/<rest> entry."""
        v11, _ = self.store_v11()
        alias = v11 / self.PACKAGE / 'lib/credentials.js'
        content = self.content_path(v11, self.STORE_FILES['lib/credentials.js'])
        alias.unlink()
        os.link(content, alias)
        self.assertEqual(alias.stat().st_nlink, 2)
        return v11, content, alias

    def test_pnpm_store_v11_hard_links_inside_the_store_are_removed_whole(self):
        # Codex round 2, finding 2: unlinking files/<hh>/<rest> changes the ctime and link count of its hard
        # link under links/, which must not stop the run halfway: the second name goes too, and the whole store.
        v11, content, alias = self.hard_linked_store()
        applied = self.apply_with([self.entry(v11, 'cache')])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(v11.exists())

    def test_pnpm_store_v11_hard_link_changed_after_its_twin_is_unlinked_refuses(self):
        # After files/<hh>/<rest> is unlinked, its hard link under links/ is held to the proof's bytes and to a
        # link count lower by exactly one: a same-size rewrite with the mtime put back, or a new hard link
        # elsewhere, stops the run before that name is unlinked.
        def rewrite_same_size(alias):
            before = alias.stat()
            with open(alias, 'r+b') as handle:
                handle.write(b'M')
            os.utime(alias, ns=(before.st_atime_ns, before.st_mtime_ns))

        def new_hard_link(alias):
            os.link(alias, self.base / 'outside-link')

        real_unlink = os.unlink
        for action in (rewrite_same_size, new_hard_link):
            with self.subTest(action.__name__):
                self.fresh_home()
                with contextlib.suppress(FileNotFoundError):
                    (self.base / 'outside-link').unlink()
                v11, content, alias = self.hard_linked_store()
                inode = alias.stat().st_ino

                def unlink(name, *args, action=action, content=content, alias=alias, **kwargs):
                    real_unlink(name, *args, **kwargs)
                    if name == content.name and kwargs.get('dir_fd') is not None:
                        action(alias)
                applied = self.apply_with([self.entry(v11, 'cache')],
                                          patches=[mock.patch.object(self.module.os, 'unlink', unlink)])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertIn(f'{self.PACKAGE}/lib/credentials.js is not the entry that was checked', applied.stderr)
                self.assertFalse(content.exists())
                self.assertEqual(alias.stat().st_ino, inode)  # kept, not unlinked

    def test_pnpm_store_v11_hard_link_the_proof_did_not_hash_refuses_before_any_unlink(self):
        # Root files are not hashed, so a hard-linked pair there cannot be held to its bytes: refuse up front.
        v11, _ = self.store_v11()
        os.link(v11 / 'index.db', v11 / 'index.db-wal')
        applied = self.apply_with([self.entry(v11, 'cache')])
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertIn('index.db shares its inode with another name in the store', applied.stderr)
        self.assertIn('nothing removed', applied.stderr)
        self.assertTrue((v11 / 'index.db-wal').exists() and (v11 / self.PACKAGE / 'lib/index.js').exists())
        self.assertTrue(self.content_path(v11, self.STORE_FILES['lib/index.js']).exists())

    def test_pnpm_store_v11_projects_is_checked_without_links(self):
        # Codex round 1, finding 6: no links/, and projects is not a real folder.
        def regular_file(v11):
            (v11 / 'projects').write_text('not a folder')

        def symlink(v11):
            (self.home / 'elsewhere').mkdir()
            (v11 / 'projects').symlink_to(self.home / 'elsewhere')

        for prepare in (regular_file, symlink):
            with self.subTest(prepare.__name__):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                shutil.rmtree(v11 / 'links')
                prepare(v11)
                self.assert_refused(self.entry(v11, 'cache'), 'cannot prove nothing links into the store: projects is not a folder')
                self.assertTrue((v11 / 'projects').exists() and (v11 / 'index.db').exists())

    def test_pnpm_store_v11_registrations_count_against_the_entry_budget(self):
        # Codex round 1, finding 7: four stale registrations and a budget of three.
        _, v11 = self.pnpm_store()
        for index in range(4):
            self.register(v11, self.home / f'gone-{index}', f'{index:08x}')
        result = self.run_tool([self.entry(v11, 'cache')],
                               patches=[mock.patch.object(self.module, 'MAX_DEPENDENT_ENTRIES', 3, create=True)])
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
        self.assertIn('cannot prove nothing links into the store: more than 3 entries to check (at projects/', result.stdout)

    def test_pnpm_store_v11_never_exempt_folder_unproves_its_ancestors(self):
        # Codex round 1, finding 8: an empty links/<pkg>/models/id_rsa/ folder.
        v11, _ = self.store_v11()
        (v11 / self.PACKAGE / 'models/id_rsa').mkdir()
        self.assert_refused(self.entry(v11, 'cache'), f'contains secret ({self.PACKAGE}/models/id_rsa)')
        with self.module.check_path(v11, self.home) as bound:
            keys = self.module.pnpm_store_proof(bound)[0]
        for rel in (f'{self.PACKAGE}/models/id_rsa', f'{self.PACKAGE}/models', self.PACKAGE):
            self.assertNotIn(rel, keys)
        self.assertIn(f'{self.PACKAGE}/models/weights.bin', keys)

    def test_pnpm_store_v11_dependents_near_misses_stay_eligible(self):
        # Shapes next to findings 1 to 4 that break nothing when the store goes.
        def outside_hops(v11):
            package = self.workspace_package()
            (self.home / 'hop').symlink_to(package)
            # A folder spelled like the store but beside it: identity, not a path prefix, decides.
            (self.home / 'Library/pnpm/store/v11-old').mkdir()
            (self.home / 'Library/pnpm/store/v11-old/alias').symlink_to(self.home / 'hop')
            self.project_linking(v11, target=self.home / 'Library/pnpm/store/v11-old/alias')
            self.project_linking(v11, name='relative', target='../../hop')

        def deep_nested_install(v11):
            pkg = self.home / 'proj/node_modules/a/node_modules/b/node_modules/@scope/pkg'
            pkg.mkdir(parents=True)
            (pkg / 'index.js').write_text('1')
            (pkg.parent / 'other').symlink_to('../../../../../a')
            self.register(v11, self.home / 'proj')

        def plain_global_root(v11):
            package = self.home / 'Library/pnpm/global/5/node_modules/left-pad'
            package.mkdir(parents=True)
            (package / 'index.js').write_text('1')

        def global_root_linked_outside(v11):
            outside = self.home / 'pnpm-global'
            (outside / '5/node_modules').mkdir(parents=True)
            (outside / '5/node_modules/left-pad').symlink_to(self.workspace_package())
            (self.home / 'Library/pnpm/global').symlink_to(outside)

        def symlinked_node_modules_outside(v11):
            outside = self.home / 'outside-modules'
            outside.mkdir()
            (outside / 'left-pad').symlink_to(self.workspace_package())
            (outside / 'gone').symlink_to(self.home / 'nowhere')
            (self.home / 'proj').mkdir()
            (self.home / 'proj/node_modules').symlink_to(outside)
            (self.home / 'proj/packages/app').mkdir(parents=True)
            (self.home / 'proj/packages/app/node_modules').symlink_to(self.home / 'nowhere')
            self.register(v11, self.home / 'proj')

        for prepare in (outside_hops, deep_nested_install, plain_global_root, global_root_linked_outside,
                        symlinked_node_modules_outside):
            with self.subTest(prepare.__name__):
                self.fresh_home()
                _, v11 = self.pnpm_store()
                prepare(v11)
                result = self.run_tool([self.entry(v11, 'cache')])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(v11, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(v11.exists())
        self.assertTrue((self.home / 'proj/node_modules/left-pad/index.js').exists())

    # ------------------------------------------------------------ Python path files and packaged files
    MODEL_REL = 'deepchecks/vision/datasets/assets/mnist/mnist_model.pth'
    DISTUTILS_PTH = (b"import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') == "
                     b"'local'; enabled and __import__('_distutils_hack').add_shim(); \n")

    def fresh(self, rel):
        root = self.home / rel
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        return root

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    @staticmethod
    def torch_save_bytes():
        """The container torch.save writes (zip, with a pickle inside), without needing torch."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('mnist_model/data.pkl', b'\x80\x02}q\x00X\x06\x00\x00\x00weightsq\x01.')
            archive.writestr('mnist_model/version', b'3\n')
        return buffer.getvalue()

    def wheel(self, entry, files, rows=None, info='deepchecks-0.18.1.dist-info'):
        """An unpacked wheel at entry with a RECORD. rows overrides a file's (sha256 digest, size);
        None leaves its row out."""
        lines = []
        for rel, data in files.items():
            self.put(entry / rel, data)
            row = (rows or {}).get(rel, (hashlib.sha256(data).digest(), len(data)))
            if row is not None:
                lines.append(f'{rel},sha256={base64.urlsafe_b64encode(row[0]).rstrip(b"=").decode()},{row[1]}')
        lines.append(f'{info}/RECORD,,')
        return self.put(entry / info / 'RECORD', ('\n'.join(lines) + '\n').encode())

    def test_python_path_files_are_not_models(self):
        # Fail-first: master refuses every *.pth as a PyTorch model, so a uv cache or a venv holding an
        # editable install is never eligible.
        cache = self.fresh('.cache/uv')
        self.put(cache / 'archive-v0/e1/_editable_impl_brainlayer.pth', b'/opt/src/brainlayer/src\n')
        self.put(cache / 'archive-v0/e2/_virtualenv.pth', b'import _virtualenv\n')
        self.put(cache / 'archive-v0/e3/distutils-precedence.pth', self.DISTUTILS_PTH)
        self.put(cache / 'archive-v0/e4/mixed.pth', b'# editable\r\n\r\n/opt/src/a\r\n../b\nimport\tsite\n')
        # Exactly at the size bound is still a path file.
        at_bound = b'/opt/src/x\n' * 5957
        self.put(cache / 'archive-v0/e5/many.pth', at_bound + b'#' * (64 * 1024 - len(at_bound)))
        venv = self.fresh('proj/.venv')
        self.put(venv / 'lib/python3.12/site-packages/_editable_impl_pkg.pth', b'/opt/src/pkg/src\n')
        applied = self.apply_with([self.entry(cache, 'cache'), self.entry(venv)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(cache.exists() or venv.exists())

    def test_model_shaped_pth_files_stay_models(self):
        oversized = b'/opt/src/x\n' * 5958
        self.assertGreater(len(oversized), 64 * 1024)
        cases = [
            ('torch.save zip', self.torch_save_bytes()),
            ('zip signature', b'PK\x03\x04/opt/src\n'),
            ('pickle header', b'\x80\x02/opt/src\n'),
            ('oversized text', oversized),
            ('NUL byte', b'# note\x00\n/opt/src\n'),
            ('control character', b'/opt/\x01src\n'),
            ('not UTF-8', b'/opt/\xffsrc\n'),
        ]
        for label, data in cases:
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                path = self.put(cache / 'archive-v0/e1/weights.pth', data)
                self.assert_refused(self.entry(cache, 'cache'), 'contains model (archive-v0/e1/weights.pth)')
                self.assertTrue(path.exists())
        with self.subTest('a path file keeps every other deny class'):
            cache = self.fresh('.cache/uv')
            self.put(cache / 'archive-v0/e1/token.pth', b'/opt/src\n')
            self.assert_refused(self.entry(cache, 'cache'), 'contains secret (archive-v0/e1/token.pth)')

    def test_packaged_model_in_uv_cache_is_eligible(self):
        # Fail-first: a model file shipped inside a public wheel (deepchecks ships an MNIST .pth) refuses
        # the whole uv cache on master.
        caches = [self.fresh('.cache/uv'), self.fresh('Library/Caches/uv')]
        for cache in caches:
            self.wheel(cache / 'archive-v0/w1', {self.MODEL_REL: self.torch_save_bytes(),
                                                 'deepchecks/__init__.py': b'', 'deepchecks/vad.onnx': b'onnx'})
        applied = self.apply_with([self.entry(cache, 'cache') for cache in caches])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(any(cache.exists() for cache in caches))

    def test_packaged_model_refusals(self):
        model = self.torch_save_bytes()
        digest = hashlib.sha256(model).digest()
        files = {self.MODEL_REL: model, 'deepchecks/__init__.py': b''}

        def wrong_hash(cache):
            self.wheel(cache / 'archive-v0/w1', files, {self.MODEL_REL: (b'\0' * 32, len(model))})

        def wrong_size(cache):
            self.wheel(cache / 'archive-v0/w1', files, {self.MODEL_REL: (digest, len(model) + 1)})

        def no_row(cache):
            self.wheel(cache / 'archive-v0/w1', files, {self.MODEL_REL: None})

        def no_dist_info(cache):
            self.put(cache / 'archive-v0/w1' / self.MODEL_REL, model)

        def two_records_disagree(cache):
            self.wheel(cache / 'archive-v0/w1', files)
            self.wheel(cache / 'archive-v0/w1', files, {self.MODEL_REL: (b'\0' * 32, len(model))},
                       info='other-1.0.dist-info')

        def record_symlink(cache):
            real = self.wheel(self.base / 'elsewhere', files)
            self.put(cache / 'archive-v0/w1' / self.MODEL_REL, model)
            (cache / 'archive-v0/w1/deepchecks-0.18.1.dist-info').mkdir()
            os.symlink(real, cache / 'archive-v0/w1/deepchecks-0.18.1.dist-info/RECORD')

        def listed_twice(cache):
            record = self.wheel(cache / 'archive-v0/w1', files)
            record.write_bytes(record.read_bytes() + record.read_bytes().splitlines(True)[0])

        def other_bucket(cache):
            self.wheel(cache / 'wheels-v5/w1', files)

        def archive_top_level(cache):
            self.wheel(cache / 'archive-v0', {'mnist_model.pth': model})

        def unlisted(name):
            return lambda cache: (self.wheel(cache / 'archive-v0/w1', files),
                                  self.put(cache / 'archive-v0/w1' / name, b'GGUF weights'))

        uv, pip = '.cache/uv', '.cache/pip'
        cases = [
            ('wrong hash', uv, wrong_hash, 'model'),
            ('wrong size', uv, wrong_size, 'model'),
            ('no RECORD row', uv, no_row, 'model'),
            ('no dist-info', uv, no_dist_info, 'model'),
            ('two RECORDs disagree on the hash', uv, two_records_disagree, 'model'),
            ('RECORD is a symlink', uv, record_symlink, 'model'),
            ('listed twice', uv, listed_twice, 'model'),
            ('outside archive-v0', uv, other_bucket, 'model'),
            ('not inside a package entry', uv, archive_top_level, 'model'),
            ('unlisted safetensors', uv, unlisted('deepchecks/w.safetensors'), 'model'),
            ('unlisted gguf', uv, unlisted('llama.gguf'), 'model'),
            ('not a uv cache', pip, lambda cache: self.wheel(cache / 'archive-v0/w1', files), 'model'),
        ]
        for label, rel, prepare, needle in cases:
            with self.subTest(label):
                shutil.rmtree(self.base / 'elsewhere', ignore_errors=True)
                cache = self.fresh(rel)
                prepare(cache)
                self.assert_refused(self.entry(cache, 'cache'), needle)
                self.assertTrue(cache.exists())

    def test_packaged_model_outside_proven_install_is_refused(self):
        model = self.torch_save_bytes()
        dist = self.fresh('proj/dist')
        self.wheel(dist / 'archive-v0/w1', {self.MODEL_REL: model})
        venv = self.fresh('proj/.venv')
        record = self.wheel(venv / 'lib/python3.12/site-packages', {self.MODEL_REL: model})
        with self.module.check_path(venv, self.home) as bound:
            with self.assertRaisesRegex(self.module.Refused, 'contains model'):
                self.module.inspect_tree(bound, self.home, None)
        other = venv / 'lib/python3.13/site-packages'
        other.mkdir(parents=True)
        record.parent.rename(other / record.parent.name)
        for target in (dist, venv):
            with self.subTest(target.name):
                self.assert_refused(self.entry(target), 'contains model')
        # A uv archive still needs kind cache.
        cache = self.fresh('.cache/uv')
        self.wheel(cache / 'archive-v0/w1', {self.MODEL_REL: model})
        with self.module.check_path(cache, self.home) as bound:
            with self.assertRaisesRegex(self.module.Refused, 'contains model'):
                self.module.inspect_tree(bound, self.home, None)
            self.module.inspect_tree(bound, self.home, None, cache=True)

    # ------------------------------------------------------------ package files in a uv archive entry
    # Ordinary package files whose names hit a deny class: the shapes the owner's M1 uv cache holds.
    PACKAGE_FILES = {
        'google/oauth2/credentials.py': b'class Credentials:\n    pass\n',
        'spacy/lang/tokenizer_exceptions.py': b'EXC = {}\n',
        'brainlayer/launchd/backup-daily.sh': b'#!/bin/sh\nexec brainlayer backup\n',
        'brainlayer/launchd/com.example.backup.plist': b'<plist version="1.0"/>\n',
        'onnxruntime/test/model.onnx': b'onnx test model',
        'pkg/models/__init__.py': b'',
        'pkg/models/vocab.bin': b'\x00\x01vocab',
        'pkg/sessions/__init__.py': b'',
        'pkg/sessions/example.jsonl': b'{"turn": 1}\n',
    }

    @staticmethod
    def record_line(path, data):
        return f'{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()},{len(data)}\n'

    def test_package_files_in_uv_archive_are_eligible(self):
        # Fail-first: at 4db25b7 archive-v0 is not on the cache list, and a RECORD row cleared only the
        # model class, so backup-daily.sh and credentials.py refused the whole uv cache.
        for pair in (('.cache/uv/archive-v0', 'Library/Caches/uv'), ('Library/Caches/uv/archive-v0', '.cache/uv')):
            with self.subTest(pair):
                archive, cache = self.fresh(pair[0]), self.fresh(pair[1])
                self.wheel(archive / 'w1', self.PACKAGE_FILES)
                self.wheel(cache / 'archive-v0/w1', self.PACKAGE_FILES)
                applied = self.apply_with([self.entry(archive, 'cache'), self.entry(cache, 'cache')])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(archive.exists() or cache.exists())

    def test_package_files_in_a_nested_environment_are_eligible(self):
        # Fail-first: an environment archive has no top-level dist-info; its RECORDs sit in
        # lib/python3.*/site-packages and list scripts as ../../../bin/<name>, inside the entry.
        for rel, prefix in (('.cache/uv/archive-v0', ''), ('.cache/uv', 'archive-v0/')):
            with self.subTest(rel):
                cache = self.fresh(rel)
                env = cache / prefix / 'env1'
                record = self.wheel(env / 'lib/python3.12/site-packages',
                                    {'keyring/credentials.py': b'pass\n', 'keyring/backends/token_store.py': b'pass\n'},
                                    info='keyring-25.0.dist-info')
                script = b'#!/bin/sh\nexec keyring "$@"\n'
                self.put(env / 'bin/keyring-token', script)
                record.write_bytes(record.read_bytes() + self.record_line('../../../bin/keyring-token', script).encode())
                self.put(env / 'pyvenv.cfg', b'home = /opt/python/bin\n')
                applied = self.apply_with([self.entry(cache, 'cache')])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(cache.exists())

    def test_package_file_proof_refusals(self):
        entry = 'archive-v0/w1'
        cred, cred_data = 'google/oauth2/credentials.py', self.PACKAGE_FILES['google/oauth2/credentials.py']
        models = {'pkg/models/__init__.py': b'', 'pkg/models/vocab.bin': b'\x00\x01vocab'}

        def only(rel, rows=None):
            """A wheel holding pkg/__init__.py and the package file rel, with rows overriding RECORD rows."""
            return lambda cache: self.wheel(cache / entry, {'pkg/__init__.py': b'', rel: self.PACKAGE_FILES[rel]}, rows)

        def extra(files, more):
            return lambda cache: (self.wheel(cache / entry, files),
                                  [self.put(cache / entry / rel, data) for rel, data in more.items()])

        def append(*lines):
            def prepare(cache):
                record = self.wheel(cache / entry, {cred: cred_data})
                record.write_bytes(record.read_bytes() + ''.join(lines).encode())
            return prepare

        def disagree(cache):
            self.wheel(cache / entry, {cred: cred_data})
            self.wheel(cache / entry, {cred: cred_data}, {cred: (b'\0' * 32, len(cred_data))}, info='other-1.0.dist-info')

        def newline_row(cache):
            # The row names 'google/oauth2/cred<newline>entials.py', not the credentials.py on disk.
            record = self.wheel(cache / entry, {'pkg/__init__.py': b''})
            self.put(cache / entry / cred, cred_data)
            row = self.record_line('"google/oauth2/cred\nentials.py"', cred_data)
            record.write_bytes(record.read_bytes() + row.encode())

        def symlink_in_models(cache):
            self.wheel(cache / entry, models)
            os.symlink('vocab.bin', cache / entry / 'pkg/models/alias')

        uv, pip = '.cache/uv', '.cache/pip'
        cases = [
            # The same names with no RECORD row, or a wrong hash or size.
            ('credentials.py, no row', uv, only(cred, {cred: None}), 'contains secret (archive-v0/w1/google'),
            ('backup-daily.sh, no row', uv, only('brainlayer/launchd/backup-daily.sh',
                                                 {'brainlayer/launchd/backup-daily.sh': None}), 'contains backup'),
            ('model.onnx, no row', uv, only('onnxruntime/test/model.onnx', {'onnxruntime/test/model.onnx': None}),
             'contains model'),
            ('sample.sqlite3, no row', uv,
             extra({'pkg/__init__.py': b''}, {'pkg/fixtures/sample.sqlite3': b'SQLite format 3\x00'}), 'contains database'),
            ('sessions/*.jsonl, no row', uv, only('pkg/sessions/example.jsonl', {'pkg/sessions/example.jsonl': None}),
             'contains session history'),
            ('credentials.py, wrong hash', uv, only(cred, {cred: (b'\0' * 32, len(cred_data))}), 'contains secret'),
            ('credentials.py, wrong size', uv,
             only(cred, {cred: (hashlib.sha256(cred_data).digest(), len(cred_data) + 1)}), 'contains secret'),
            # Files nobody's RECORD lists.
            ('unlisted .env', uv, extra({cred: cred_data}, {'.env': b'KEY=fixture\n'}), 'contains secret (archive-v0/w1/.env)'),
            ('models/ with an unproven safetensors', uv, extra(models, {'pkg/models/w.safetensors': b'x'}),
             'contains model (archive-v0/w1/pkg/models/w.safetensors)'),
            ('models/ with an unproven sibling', uv, extra(models, {'pkg/models/notes.txt': b'owner notes'}),
             'contains model (archive-v0/w1/pkg/models/vocab.bin): its folder holds a file no RECORD proves'),
            ('models/ with a symlink', uv, symlink_in_models,
             'contains model (archive-v0/w1/pkg/models/vocab.bin): its folder holds a file no RECORD proves'),
            ('sessions/ with an unproven sibling', uv,
             extra({'pkg/sessions/example.jsonl': b'{}\n'}, {'pkg/sessions/notes.txt': b'owner notes'}),
             'contains session history (archive-v0/w1/pkg/sessions/example.jsonl)'),
            # RECORDs that prove nothing.
            ('a RECORD row with .. past the entry', uv, append('../../outside.py,sha256=,1\n'), 'contains secret'),
            ('an absolute RECORD row', uv, append('/etc/hosts,,\n'), 'contains secret'),
            ('a row listed twice', uv, append(self.record_line(cred, cred_data)), 'contains secret'),
            ('a quoted row whose path holds a newline names another file', uv, newline_row, 'contains secret'),
            ('two RECORDs disagree', uv, disagree, 'contains secret'),
            # The proof applies to uv caches in kind cache only.
            ('a pip cache', pip, lambda cache: self.wheel(cache / entry, {cred: cred_data}), 'contains secret'),
        ]
        for label, rel, prepare, needle in cases:
            with self.subTest(label):
                cache = self.fresh(rel)
                prepare(cache)
                self.assert_refused(self.entry(cache, 'cache'), needle)
                self.assertTrue(cache.exists())
        for rel, kind in (('proj/dist', 'build-output'), ('proj/.venv', 'build-output')):
            with self.subTest(rel):
                target = self.fresh(rel)
                self.wheel(target / 'lib/python3.12/site-packages', {cred: cred_data})
                self.wheel(target / entry, {cred: cred_data})
                self.assert_refused(self.entry(target, kind), 'contains secret')
        with self.subTest('a proven .bin over the size bound stays a model'):
            cache = self.fresh(uv)
            self.wheel(cache / entry, models)
            result = self.run_tool([self.entry(cache, 'cache')], patches=(mock.patch.object(self.module, 'LARGE_BIN', 4),))
            self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
            self.assertIn('contains model (archive-v0/w1/pkg/models/vocab.bin)\n', result.stdout + '\n')

    # ------------------------------------------------------------ package folders and bytecode in a uv archive entry
    TOKEN_PY = b'TOKEN = 1\n'

    @staticmethod
    def pyc(source, flags=0, magic=None, size=None, source_hash=None, body=b'\xe3code'):
        """A pyc header (PEP 552) for source: timestamp-based (flags 0) with size, or hash-based."""
        magic = importlib.util.MAGIC_NUMBER if magic is None else magic
        if flags & 1:
            tail = importlib.util.source_hash(source) if source_hash is None else source_hash
        else:
            tail = (1_700_000_000).to_bytes(4, 'little') + (len(source) if size is None else size).to_bytes(4, 'little')
        return magic + flags.to_bytes(4, 'little') + tail + body

    def tokenizer_wheel(self, entry, extra=None, rows=None):
        """The shapes the owner's M1 archive holds: a tokenizers/ package, its dist-info, a
        secrets_engines/ folder, token.py with its bytecode and an empty tokens/ folder."""
        files = {
            'tokenizers/__init__.py': b'from .tokenizers import *\n',
            'tokenizers/tokenizers.abi3.so': b'\xcf\xfa\xed\xfe native',
            'tokenizers/pre_tokenizers/__init__.py': b'',
            'tokenizers-0.23.3.dist-info/METADATA': b'Name: tokenizers\n',
            'tokenizers-0.23.3.dist-info/WHEEL': b'Wheel-Version: 1.0\n',
            'hvac/api/secrets_engines/__init__.py': b'',
            'hvac/api/secrets_engines/kv_v2.py': b'class KvV2: pass\n',
            'pkg/token.py': self.TOKEN_PY,
            'pkg/__init__.py': b'',
        }
        files.update(extra or {})
        record = self.wheel(entry, files, rows, info='tokenizers-0.23.3.dist-info')
        (entry / 'pkg/tokens').mkdir()
        return record

    def test_package_folders_and_bytecode_in_uv_archive_are_eligible(self):
        # Fail-first: at 06d8ed78 a folder's own name is checked against every pattern, so tokenizers/,
        # secrets_engines/, tokenizers-0.23.3.dist-info/ and an empty tokens/ refuse the cache, and an
        # unlisted __pycache__/token.cpython-314.pyc refuses as a secret.
        token_pyc = 'pkg/__pycache__/token.cpython-314.pyc'
        foreign = b'\x99\x0e\r\n'  # a later Python's magic: a timestamp pyc binds by the source size alone
        cases = [
            ('tokenizers/ package folder', {}, 'tokenizers'),
            ('secrets_engines/ folder', {}, 'hvac/api/secrets_engines'),
            ('tokenizers-0.23.3.dist-info/ folder', {}, 'tokenizers-0.23.3.dist-info'),
            ('empty tokens/ folder', {}, 'pkg/tokens'),
            ('timestamp pyc', {token_pyc: self.pyc(self.TOKEN_PY)}, token_pyc),
            ('pyc of a later Python', {'pkg/__pycache__/token.cpython-315.pyc': self.pyc(self.TOKEN_PY, magic=foreign)},
             'token.cpython-315.pyc'),
            ('optimised pyc', {'pkg/__pycache__/token.cpython-314.opt-1.pyc': self.pyc(self.TOKEN_PY)}, 'opt-1'),
            ('checked hash pyc', {token_pyc: self.pyc(self.TOKEN_PY, flags=3)}, token_pyc),
            ('unchecked hash pyc', {token_pyc: self.pyc(self.TOKEN_PY, flags=1)}, token_pyc),
            ('pyc inside a named folder', {'tokenizers/__pycache__/__init__.cpython-314.pyc':
                                           self.pyc(b'from .tokenizers import *\n')}, 'tokenizers'),
        ]
        for label, pycs, _ in cases:
            for rel, prefix in (('.cache/uv/archive-v0', 'w1'), ('.cache/uv', 'archive-v0/w1'),
                                ('Library/Caches/uv', 'archive-v0/env/lib/python3.14/site-packages')):
                with self.subTest(label, cache=rel, entry=prefix):
                    cache = self.fresh(rel)
                    self.tokenizer_wheel(cache / prefix)
                    for path, data in pycs.items():
                        self.put(cache / prefix / path, data)
                    result = self.run_tool([self.entry(cache, 'cache')])
                    self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_package_folder_and_bytecode_refusals(self):
        entry = 'archive-v0/w1'
        token_pyc = 'pkg/__pycache__/token.cpython-314.pyc'
        good = self.pyc(self.TOKEN_PY)
        folder = 'its folder holds a file no RECORD proves'

        def layout(extra=None, rows=None, after=None):
            def prepare(cache):
                record = self.tokenizer_wheel(cache / entry, rows=rows)
                for rel, data in (extra or {}).items():
                    self.put(cache / entry / rel, data)
                if after:
                    after(cache / entry, record)
            return prepare

        def drop_own_row(root, record):
            record.write_bytes(record.read_bytes().replace(b'tokenizers-0.23.3.dist-info/RECORD,,\n', b''))

        cases = [
            # A folder named by a deny pattern keeps every check when anything under it is unproven.
            ('tokenizers/ with one unlisted file', layout({'tokenizers/notes.txt': b'owner notes'}),
             f'contains secret (archive-v0/w1/tokenizers): {folder}'),
            ('tokenizers/ with an unlisted file deep down', layout({'tokenizers/a/b/c/notes.txt': b'owner notes'}),
             f'contains secret (archive-v0/w1/tokenizers): {folder}'),
            ('tokenizers/ with a symlink', layout(after=lambda root, _: os.symlink('__init__.py', root / 'tokenizers/alias')),
             f'contains secret (archive-v0/w1/tokenizers): {folder}'),
            ('tokenizers/ with a file whose hash differs', layout(rows={'tokenizers/__init__.py': (b'\0' * 32, 26)}),
             f'contains secret (archive-v0/w1/tokenizers): {folder}'),
            ('dist-info with a file its RECORD does not list', layout({'tokenizers-0.23.3.dist-info/INSTALLER': b'uv\n'}),
             f'contains secret (archive-v0/w1/tokenizers-0.23.3.dist-info): {folder}'),
            ('a RECORD that does not list itself', layout(after=drop_own_row),
             f'contains secret (archive-v0/w1/tokenizers-0.23.3.dist-info): {folder}'),
            ('the same folder name at the entry top', lambda cache: self.wheel(cache / 'archive-v0/tokens', {'a.py': b''}),
             'contains secret (archive-v0/tokens)'),
            # Bytecode binds only to a proven .py beside its __pycache__, through a real header.
            ('pyc whose .py is missing', layout({'pkg/__pycache__/tokenize.cpython-314.pyc': good}),
             'contains secret (archive-v0/w1/pkg/__pycache__/tokenize.cpython-314.pyc)'),
            ('pyc whose .py is unproven', layout({token_pyc: good}, rows={'pkg/token.py': None}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc whose .py hash differs', layout({token_pyc: good}, rows={'pkg/token.py': (b'\0' * 32, 10)}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc with a bad magic', layout({token_pyc: self.pyc(self.TOKEN_PY, magic=b'\x2b\x0e\n\n')}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc whose source size differs', layout({token_pyc: self.pyc(self.TOKEN_PY, size=11)}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('hash pyc whose hash differs', layout({token_pyc: self.pyc(self.TOKEN_PY, flags=3, source_hash=b'\0' * 8)}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc with unknown flags', layout({token_pyc: self.pyc(self.TOKEN_PY, flags=2)}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc shorter than its header', layout({token_pyc: good[:15]}), f'contains secret (archive-v0/w1/{token_pyc})'),
            ('pyc outside __pycache__', layout({'pkg/token.cpython-314.pyc': good}),
             'contains secret (archive-v0/w1/pkg/token.cpython-314.pyc)'),
            ('pyc in a folder named like __pycache__', layout({'pkg/__pycache__x/token.cpython-314.pyc': good}),
             'contains secret (archive-v0/w1/pkg/__pycache__x/token.cpython-314.pyc)'),
            ('a token.cpython-314.pyc that is not a pyc', layout({token_pyc: b'TOKEN=hunter2 not bytecode\n'}),
             f'contains secret (archive-v0/w1/{token_pyc})'),
            ('a pyc named for no module', layout({'pkg/__pycache__/token.pyc': good}),
             'contains secret (archive-v0/w1/pkg/__pycache__/token.pyc)'),
            ('pyc under an unproven named folder', layout({'tokenizers/__pycache__/x.cpython-314.pyc': good}),
             f'contains secret (archive-v0/w1/tokenizers): {folder}'),
        ]
        for label, prepare, needle in cases:
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                prepare(cache)
                self.assert_refused(self.entry(cache, 'cache'), needle)
                self.assertTrue(cache.exists())
        # The same layout, proven in a uv cache, stays refused anywhere else.
        for rel, kind in (('.cache/pip', 'cache'), ('Library/Caches/pip', 'cache'), ('proj/.venv', 'build-output'),
                          ('proj/dist', 'build-output')):
            with self.subTest(rel):
                target = self.fresh(rel)
                self.tokenizer_wheel(target / entry)
                self.put(target / entry / token_pyc, good)
                self.assert_refused(self.entry(target, kind), 'contains secret')
                self.assertTrue(target.exists())
        with self.subTest('kind cache alone, even on a uv cache path'):
            cache = self.fresh('.cache/uv')
            layout({token_pyc: good})(cache)
            with self.module.check_path(cache, self.home) as bound:
                with self.assertRaisesRegex(self.module.Refused, 'contains secret'):
                    self.module.inspect_tree(bound, self.home, None)
                self.module.inspect_tree(bound, self.home, None, cache=True)
        with self.subTest('without a source hash, a hash pyc stays unproven'):
            cache = self.fresh('.cache/uv')
            layout({token_pyc: self.pyc(self.TOKEN_PY, flags=3)})(cache)
            result = self.run_tool([self.entry(cache, 'cache')],
                                   patches=(mock.patch.object(self.module, 'pyc_source_hash', None),))
            self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
            self.assertIn(f'contains secret (archive-v0/w1/{token_pyc})', result.stdout)
        with self.subTest('a proven package .bin over the size bound under a named folder stays a model'):
            cache = self.fresh('.cache/uv')
            self.tokenizer_wheel(cache / entry, {'tokenizers/vocab.bin': b'\x00\x01vocab'})
            result = self.run_tool([self.entry(cache, 'cache')], patches=(mock.patch.object(self.module, 'LARGE_BIN', 4),))
            self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
            self.assertIn('contains model (archive-v0/w1/tokenizers/vocab.bin)', result.stdout)

    # ------------------------------------------------------------ names no RECORD proof exempts
    # A RECORD is a consistency proof against accidents, not a signature: these stay refused even when
    # a RECORD written to match their bytes lists them.
    NEVER_EXEMPT_NAMES = (
        ('.env', 'secret'), ('.env.local', 'secret'), ('.netrc', 'secret'), ('.npmrc', 'secret'),
        ('.pypirc', 'secret'), ('auth.json', 'secret'), ('id_rsa', 'secret'), ('id_rsa.pub', 'secret'),
        ('ID_RSA', 'secret'), ('id_ed25519', 'secret'), ('id_ecdsa', 'secret'), ('id_dsa', 'secret'),
        ('vault.kdbx', 'secret'), ('login.keychain-db', 'secret'), ('cert.p12', 'secret'), ('cert.pfx', 'secret'),
        ('.envrc', 'secret'), ('.env-prod', 'secret'),
        ('state.sqlite3', 'database'), ('app.db', 'database'), ('app.db-wal', 'database'), ('x.sqlite-shm', 'database'),
        ('y.db-journal', 'database'), ('Z.SQLITE', 'database'), ('default.realm', 'database'),
        ('warehouse.duckdb', 'database'), ('data.lmdb', 'database'),
    )

    def test_proven_never_exempt_names_are_refused(self):
        # Fail-first: at 14bbcb59 a RECORD whose rows match the bytes clears any name, so the pre-review
        # probe's entry holding id_rsa, .env and state.sqlite3 was ELIGIBLE.
        entry = 'archive-v0/w1'
        with self.subTest('the pre-review probe: id_rsa, .env and state.sqlite3 with matching rows'):
            cache = self.fresh('.cache/uv')
            self.wheel(cache / entry, {'pkg/__init__.py': b'', 'id_rsa': b'fixture key\n', '.env': b'KEY=fixture\n',
                                       'state.sqlite3': b'SQLite format 3\x00'})
            result = self.assert_refused(self.entry(cache, 'cache'), 'contains ')
            self.assertRegex(result.stdout, r'contains (secret|database) \(archive-v0/w1/(id_rsa|\.env|state\.sqlite3)\)')
        for name, label in self.NEVER_EXEMPT_NAMES:
            for rel, prefix in (('.cache/uv', entry), ('Library/Caches/uv/archive-v0', 'env/lib/python3.14/site-packages')):
                with self.subTest(name, cache=rel):
                    cache = self.fresh(rel)
                    self.wheel(cache / prefix, {'pkg/__init__.py': b'', f'pkg/conf/{name}': b'fixture\n'})
                    self.assert_refused(self.entry(cache, 'cache'), f'contains {label} ({prefix}/pkg/conf/{name})\n')
                    self.assertTrue(cache.exists())
        with self.subTest('a proven tokenizers/ folder holding one proven .npmrc'):
            cache = self.fresh('.cache/uv')
            self.tokenizer_wheel(cache / entry, {'tokenizers/.npmrc': b'registry=fixture\n'})
            self.assert_refused(self.entry(cache, 'cache'), 'contains secret (archive-v0/w1/tokenizers/.npmrc)\n')
        with self.subTest('a proven models/ folder holding one proven state.sqlite3'):
            cache = self.fresh('.cache/uv')
            self.wheel(cache / entry, {'pkg/models/vocab.bin': b'\x00\x01vocab', 'pkg/models/state.sqlite3': b'SQLite'})
            self.assert_refused(self.entry(cache, 'cache'), 'contains database (archive-v0/w1/pkg/models/state.sqlite3)\n')
        # Database names are a file rule (test_database_rule_counts_only_a_final_suffix_on_a_regular_file).
        for folder, label in (('.env', 'secret'), ('.envrc', 'secret'), ('id_ed25519.d', 'secret'),
                              ('login.keychain', 'secret')):
            with self.subTest('a folder with a never-exempt name, all its files proven', folder=folder):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / entry, {'pkg/__init__.py': b'', f'pkg/{folder}/__init__.py': b''})
                self.assert_refused(self.entry(cache, 'cache'), f'contains {label} (archive-v0/w1/pkg/{folder})\n')
            with self.subTest('an empty folder with a never-exempt name', folder=folder):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / entry, {'pkg/__init__.py': b''})
                (cache / entry / 'pkg' / folder).mkdir()
                self.assert_refused(self.entry(cache, 'cache'), f'contains {label} (archive-v0/w1/pkg/{folder})\n')

    def test_proven_ordinary_secret_names_stay_exempt(self):
        # Unchanged from round 3: names in the secret class outside NEVER_EXEMPT, the shapes the owner's
        # caches hold (certifi's cacert.pem, a test.key, credentials.py, tokenizers/, id_<n> dataset folders).
        files = {'certifi/cacert.pem': b'-----BEGIN CERTIFICATE-----\nfixture\n', 'pkg/tests/test.key': b'fixture\n',
                 'google/oauth2/credentials.py': b'class Credentials:\n    pass\n',
                 'datasets/id_7/__init__.py': b'', 'pkg/password_hasher.py': b'pass\n'}
        for rel, prefix in (('.cache/uv', 'archive-v0/w1'), ('.cache/uv/archive-v0', 'env/lib/python3.14/site-packages')):
            with self.subTest(cache=rel):
                cache = self.fresh(rel)
                self.tokenizer_wheel(cache / prefix, files)
                result = self.run_tool([self.entry(cache, 'cache')])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    # ------------------------------------------------------------ Codex review round 1 on #1648
    # The 220 bytes torch.save({'weight': [[2., 3.]], 'bias': [1.]}, path, pickle_protocol=0,
    # _use_new_zipfile_serialization=False) writes: magic, protocol version, sys info, object, storage
    # keys, each a protocol-0 pickle. Every line is printable, so it passed the path-file test.
    LEGACY_TORCH_P0 = (
        b'L119547037146038801333356L\n.I1001\n.(dp0\nVprotocol_version\np1\nI1001\nsVlittle_endian\np2\nI01\n'
        b'sVtype_sizes\np3\n(dp4\nVshort\np5\nI2\nsVint\np6\nI4\nsVlong\np7\nI4\nss.(dp0\nVweight\np1\n(lp2\n'
        b'(lp3\nF2.0\naF3.0\naasVbias\np4\n(lp5\nF1.0\nas.(lp0\n.')
    # The same magic number pickled with protocol 2: PROTO 2, LONG1 of 10 bytes.
    LEGACY_TORCH_P2 = b'\x80\x02\x8a\nl\xfc\x9cF\xf9 j\xa8P\x19.\x80\x02M\xe9\x03.'

    def test_legacy_torch_pickle_pth_stays_a_model(self):
        # Fail-first (finding 1): at 853dfd5c the protocol-0 checkpoint is printable text and passes as a
        # site path file, outside uv and inside it.
        self.assertEqual(len(self.LEGACY_TORCH_P0), 220)
        cases = [
            ('protocol 0', self.LEGACY_TORCH_P0),
            ('protocol 1 (the same text LONG)', b'L119547037146038801333356L\n.I1001\n.'),
            ('magic as a text INT', b'I119547037146038801333356\n.I1001\n.'),
            ('magic after a comment line', b'# weights\nL119547037146038801333356L\n.'),
            ('protocol 2', self.LEGACY_TORCH_P2),
            ('zip container (control, refused before)', self.torch_save_bytes()),
        ]
        for label, data in cases:
            for rel, inner in (('proj/dist', 'weights.pth'), ('.cache/uv', 'archive-v0/e1/weights.pth')):
                with self.subTest(label, target=rel):
                    target = self.fresh(rel)
                    self.put(target / inner, data)
                    kind = 'cache' if rel == '.cache/uv' else 'build-output'
                    self.assert_refused(self.entry(target, kind), f'contains model ({inner})\n')
                    self.assertTrue(target.exists())

    def test_record_that_fails_strict_csv_proves_nothing(self):
        # Fail-first (finding 2): the default reader keeps an unterminated quoted field at EOF, so the
        # matching credentials.py row before it survived.
        cred, data = 'google/oauth2/credentials.py', self.PACKAGE_FILES['google/oauth2/credentials.py']
        for label, tail in (('unterminated quote at EOF', '"unfinished\n/outside,,'),
                            ('text after a closing quote', '"pkg/a.py"x,,\n')):
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                record = self.wheel(cache / 'archive-v0/w1', {cred: data})
                record.write_bytes(record.read_bytes() + tail.encode())
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{cred})\n')
                self.assertTrue(cache.exists())

    def test_record_self_row_must_be_exactly_unhashed(self):
        # Fail-first (finding 3): a self-row with a rejected hash or size counted as the unhashed self-row,
        # so the RECORD proved itself and its tokens-1.dist-info/ folder passed.
        folder = 'contains secret (archive-v0/w/tokens-1.dist-info): its folder holds a file no RECORD proves'
        for label, row in (('a bad hash and a wrong size', 'tokens-1.dist-info/RECORD,sha256=bad,999\n'),
                           ('a size only', 'tokens-1.dist-info/RECORD,,5\n'),
                           ('a hash only', 'tokens-1.dist-info/RECORD,sha256=bad,\n'),
                           ('two fields', 'tokens-1.dist-info/RECORD,\n'),
                           ('four fields', 'tokens-1.dist-info/RECORD,,,\n')):
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                self.put(cache / 'archive-v0/w/tokens-1.dist-info/RECORD', row.encode())
                self.assert_refused(self.entry(cache, 'cache'), folder)
                self.assertTrue(cache.exists())

    def test_listed_bytecode_without_a_usable_row_is_unproven(self):
        # Fail-first (finding 4): a listed pyc whose row had no usable sha256 lost its membership and took
        # the unlisted-only header fallback, so a bare 16-byte header cleared it.
        pyc = 'pkg/__pycache__/token.cpython-313.pyc'
        header = self.pyc(self.TOKEN_PY, body=b'')
        self.assertEqual(len(header), 16)
        for label, row in (('a wrong size, no hash', f'{pyc},,999\n'), ('no hash, no size', f'{pyc},,\n'),
                           ('the right size, no hash', f'{pyc},,16\n'),
                           ('a usable hash, a wrong size', self.record_line(pyc, header).replace(',16\n', ',17\n'))):
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                record = self.wheel(cache / 'archive-v0/w1', {'pkg/__init__.py': b'', 'pkg/token.py': self.TOKEN_PY})
                self.put(cache / 'archive-v0/w1' / pyc, header)
                record.write_bytes(record.read_bytes() + row.encode())
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{pyc})\n')
                self.assertTrue(cache.exists())

    def test_records_that_disagree_on_a_size_refuse(self):
        # Fail-first (finding 5): a second RECORD's row with no usable sha256 never reached the conflict
        # check, so its contradicting size was lost and the first RECORD's proof won.
        cred, data = 'pkg/credentials.py', b'pass\n'
        self.assertEqual(len(data), 5)
        for label, row in (('a size of 900, no hash', f'{cred},,900\n'), ('no hash, no size', f'{cred},,\n')):
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / 'archive-v0/w1', {cred: data}, info='a-1.0.dist-info')
                self.put(cache / 'archive-v0/w1/b-1.0.dist-info/RECORD', (row + 'b-1.0.dist-info/RECORD,,\n').encode())
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{cred})\n')
                self.assertTrue(cache.exists())

    def test_proven_dotenv_shapes_are_refused(self):
        # Fail-first (finding 6): the never-exempt pattern was .env and .env.* only, so a proven .envrc or
        # .env-prod file, and a folder with either name, passed. The pattern is the case-folded .env*.
        entry = 'archive-v0/w1'
        for name in ('.envrc', '.env-prod', '.env.local', '.ENV', '.Envrc'):
            with self.subTest('a proven file', name=name):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / entry, {'pkg/__init__.py': b'', f'pkg/{name}': b'fixture\n'})
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret ({entry}/pkg/{name})\n')
        for name in ('.envrc', '.env-prod', '.ENV'):
            with self.subTest('a folder, all its files proven', name=name):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / entry, {'pkg/__init__.py': b'', f'pkg/{name}/__init__.py': b''})
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret ({entry}/pkg/{name})\n')
            with self.subTest('an empty folder', name=name):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / entry, {'pkg/__init__.py': b''})
                (cache / entry / 'pkg' / name).mkdir()
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret ({entry}/pkg/{name})\n')

    def test_database_rule_counts_only_a_final_suffix_on_a_regular_file(self):
        # The lead's unification with #1649: only a regular file whose name ends in a database suffix
        # (optionally -wal, -shm, -journal) is never exempt. A database word mid-name and a folder named
        # like a database follow the normal proof.
        entry = 'archive-v0/w1'
        with self.subTest('proven names with a database word that is not the final suffix'):
            cache = self.fresh('.cache/uv')
            self.wheel(cache / entry, {'pkg/__init__.py': b'', 'expo/expo.modules.sqlite-58.0.18.pom': b'<project/>\n',
                                       'pkg/store-shm': b'fixture\n', 'pkg/store-journal': b'fixture\n',
                                       'pkg/cache.db/__init__.py': b'', 'expo.modules.sqlite/Module.kt': b'class M\n'})
            (cache / entry / 'pkg/index.lmdb').mkdir()
            result = self.run_tool([self.entry(cache, 'cache')])
            self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        with self.subTest('a folder named like a database holding an unproven file'):
            cache = self.fresh('.cache/uv')
            self.wheel(cache / entry, {'pkg/cache.db/__init__.py': b''})
            self.put(cache / entry / 'pkg/cache.db/notes.txt', b'owner notes')
            self.assert_refused(self.entry(cache, 'cache'),
                                f'contains database ({entry}/pkg/cache.db): its folder holds a file no RECORD proves')
        with self.subTest('a proven file inside a database-named folder is judged by its own name'):
            cache = self.fresh('.cache/uv')
            self.wheel(cache / entry, {'pkg/cache.db/__init__.py': b'', 'pkg/cache.db/state.db': b'SQLite'})
            self.assert_refused(self.entry(cache, 'cache'), f'contains database ({entry}/pkg/cache.db/state.db)\n')

    def test_round1_near_misses_stay_eligible(self):
        # Each finding's fix must not catch its honest neighbour.
        env = 'archive-v0/env/lib/python3.13/site-packages'
        pyc = 'pkg/__pycache__/token.cpython-313.pyc'
        pyc_data = self.pyc(self.TOKEN_PY)
        cache = self.fresh('.cache/uv')
        # A printable site path file beside an environment's packages.
        self.put(cache / env / '_editable_impl_brainlayer.pth', b'/opt/src/brainlayer/src\n')
        self.put(cache / env / 'distutils-precedence.pth', self.DISTUTILS_PTH)
        # tokenizers-0.23.3.dist-info/ is a named folder: it passes only through its RECORD,, self-row.
        record = self.tokenizer_wheel(cache / 'archive-v0/w1', {pyc: pyc_data})
        self.assertIn(b'\ntokenizers-0.23.3.dist-info/RECORD,,\n', record.read_bytes())
        self.assertIn(self.record_line(pyc, pyc_data).encode(), record.read_bytes())
        # credentials.py proven by two RECORDs that agree on its hash and size.
        cred, data = 'pkg/credentials.py', b'pass\n'
        self.wheel(cache / 'archive-v0/w2', {cred: data}, info='a-1.0.dist-info')
        self.wheel(cache / 'archive-v0/w2', {cred: data}, info='b-1.0.dist-info')
        result = self.run_tool([self.entry(cache, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    # ------------------------------------------------------------ Codex review round 2 on #1648
    def test_a_record_that_fails_to_parse_leaves_its_entry_unproven(self):
        # Fail-first (round 2, finding 1): at 44615b9d a RECORD with a parse error was dropped whole, so
        # its negative evidence went with it. B's size of 900 no longer contradicted A and C, and B's
        # listed .pyc,,16 looked unlisted and took the bytecode header fallback.
        cred, data = 'pkg/credentials.py', b'pass\n'
        pyc = 'pkg/__pycache__/token.cpython-313.pyc'
        header = self.pyc(self.TOKEN_PY, body=b'')
        self.assertEqual((len(data), len(header)), (5, 16))
        tail = '"unfinished\n'

        def agreeing(cache, files):
            for info in ('a-1.0.dist-info', 'c-1.0.dist-info'):
                self.wheel(cache / 'archive-v0/w1', files, info=info)

        with self.subTest('B states size 900, then an unterminated quote at EOF'):
            cache = self.fresh('.cache/uv')
            agreeing(cache, {cred: data})
            self.put(cache / 'archive-v0/w1/b-1.0.dist-info/RECORD',
                     (self.record_line(cred, data).replace(',5\n', ',900\n') + tail).encode())
            self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{cred})\n')
        with self.subTest('B lists the .pyc as ,,16, then an unterminated quote at EOF'):
            cache = self.fresh('.cache/uv')
            agreeing(cache, {'pkg/__init__.py': b'', 'pkg/token.py': self.TOKEN_PY})
            self.put(cache / 'archive-v0/w1' / pyc, header)
            self.put(cache / 'archive-v0/w1/b-1.0.dist-info/RECORD', f'{pyc},,16\n{tail}'.encode())
            self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{pyc})\n')
        with self.subTest('B is a symlink to a RECORD stating size 900'):
            cache = self.fresh('.cache/uv')
            agreeing(cache, {cred: data})
            real = self.put(self.base / 'elsewhere/RECORD', self.record_line(cred, data).replace(',5\n', ',900\n').encode())
            (cache / 'archive-v0/w1/b-1.0.dist-info').mkdir()
            os.symlink(real, cache / 'archive-v0/w1/b-1.0.dist-info/RECORD')
            self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{cred})\n')

    def test_a_record_with_a_byte_order_mark_leaves_its_entry_unproven(self):
        # Fail-first (round 2, finding 2): at 44615b9d the BOM stayed glued to the first path, so that row
        # named no file. A listed .pyc looked unlisted and an absolute row looked relative.
        bom = b'\xef\xbb\xbf'
        cred, data = 'pkg/credentials.py', b'pass\n'
        pyc = 'pkg/__pycache__/token.cpython-313.pyc'
        header = self.pyc(self.TOKEN_PY, body=b'')
        bytecode = {'pkg/token.py': self.TOKEN_PY, pyc: header}
        cases = {
            'BOM, then a listed .pyc,,16 and a matching token.py row':
                (bom + f'{pyc},,16\n'.encode() + self.record_line('pkg/token.py', self.TOKEN_PY).encode(), bytecode, pyc),
            'BOM before /outside,,, then a matching credentials.py row':
                (bom + b'/outside,,\n' + self.record_line(cred, data).encode(), {cred: data}, cred),
            'a BOM inside a later row':
                (self.record_line(cred, data).encode() + bom + b'pkg/other.py,,\n', {cred: data}, cred),
        }
        for label, (record, files, refused) in cases.items():
            with self.subTest(label):
                cache = self.fresh('.cache/uv')
                for rel, content in files.items():
                    self.put(cache / 'archive-v0/w1' / rel, content)
                self.put(cache / 'archive-v0/w1/a-1.0.dist-info/RECORD', record)
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{refused})\n')
                self.assertTrue(cache.exists())

    def test_a_record_path_field_is_checked_before_it_is_joined(self):
        # Fail-first (round 2, finding 3): at 44615b9d normpath turned a folder spelling into the RECORD's
        # own path, so a lone tokens.dist-info/RECORD/,, became its exact self-row and the folder passed.
        folder = 'contains secret (archive-v0/wheel/tokens.dist-info): its folder holds a file no RECORD proves'
        for row in ('tokens.dist-info/RECORD/,,', 'tokens.dist-info/RECORD/.,,', 'tokens.dist-info/x/../RECORD,,',
                    'tokens.dist-info//RECORD,,', './tokens.dist-info/RECORD,,'):
            with self.subTest('a self-row spelled as a folder', row=row):
                cache = self.fresh('.cache/uv')
                self.put(cache / 'archive-v0/wheel/tokens.dist-info/RECORD', (row + '\n').encode())
                self.assert_refused(self.entry(cache, 'cache'), folder)
        # Any invalid path field fails the whole RECORD, so a valid row beside it proves nothing.
        cred, data = 'pkg/credentials.py', b'pass\n'
        for row in ('pkg\\other.py,,', 'pkg/\0other.py,,', 'pkg/other.py/,,', 'pkg/./other.py,,', 'pkg/x/../other.py,,',
                    ',,', '/etc/hosts,,', '../outside.py,,'):
            with self.subTest('an invalid row beside a matching credentials.py row', row=row):
                cache = self.fresh('.cache/uv')
                record = self.wheel(cache / 'archive-v0/w1', {cred: data})
                record.write_bytes(record.read_bytes() + (row + '\n').encode())
                self.assert_refused(self.entry(cache, 'cache'), f'contains secret (archive-v0/w1/{cred})\n')

    def test_round2_near_misses_stay_eligible(self):
        # Each round-2 fix must not catch its honest neighbour.
        cred, data = 'pkg/credentials.py', b'pass\n'
        with self.subTest('a correctly quoted self-row'):
            cache = self.fresh('.cache/uv')
            self.put(cache / 'archive-v0/wheel/tokens.dist-info/RECORD', b'"tokens.dist-info/RECORD","",""\n')
            result = self.run_tool([self.entry(cache, 'cache')])
            self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        with self.subTest('three RECORDs that agree'):
            cache = self.fresh('.cache/uv')
            for info in ('a-1.0.dist-info', 'b-1.0.dist-info', 'c-1.0.dist-info'):
                self.wheel(cache / 'archive-v0/w1', {cred: data}, info=info)
            result = self.run_tool([self.entry(cache, 'cache')])
            self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        with self.subTest("an environment's leading ../../../bin row, with a non-ASCII path beside it"):
            cache = self.fresh('.cache/uv')
            env = cache / 'archive-v0/env/lib/python3.13/site-packages'
            record = self.wheel(env, {cred: data, 'pkg/café.py': b'pass\n'})
            script = b'#!/bin/sh\nexec token-tool "$@"\n'
            self.put(cache / 'archive-v0/env/bin/token-tool', script)
            record.write_bytes(record.read_bytes() + self.record_line('../../../bin/token-tool', script).encode())
            result = self.run_tool([self.entry(cache, 'cache')])
            self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        for label, protected in (('holds no protected name', 'pkg/plain.py'), ('holds a protected name', cred)):
            with self.subTest('a clean entry beside an entry whose RECORD is broken', broken_entry=label):
                cache = self.fresh('.cache/uv')
                self.wheel(cache / 'archive-v0/w1', {cred: data})
                record = self.wheel(cache / 'archive-v0/w2', {protected: data})
                record.write_bytes(record.read_bytes() + b'"unfinished\n')
                result = self.run_tool([self.entry(cache, 'cache')])
                if protected == cred:
                    # The walk reaches w1 first, so a refusal naming w2 shows w1's proof still held.
                    self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
                    self.assertIn(f'contains secret (archive-v0/w2/{cred})\n', result.stdout)
                else:
                    self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_app_bundle_matching_release_is_eligible_and_removed(self):
        app = self.app_bundle()
        self.publish(app)
        result = self.run_tool([self.app_entry(app)])
        # The bundle holds a model and a *token* file, but every byte is the public release.
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.app_entry(app)], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(app.exists())

    # ------------------------------------------------------------ release refusals
    def test_app_bundle_refusals(self):
        app = self.app_bundle()
        cases = [
            ('digest', lambda: self.publish(app, digest='sha256:' + '0' * 64), {}, 'does not match the release digest'),
            ('extra file', lambda: (self.publish(app), (app / 'Contents/local.txt').write_text('mine')),
             {}, '1 extra'),
            ('changed file', lambda: self.publish(app, mutate=lambda a: None) and
             (app / 'Contents/Resources/token.js').write_text('edited'), {}, '1 changed'),
            ('missing release', lambda: (self.release_dir / 'v1.2.3.json').unlink(), {}, 'release not found'),
            ('bundle id', lambda: self.publish(app), {'bundle_id': 'com.example.other'}, 'bundle id'),
            ('tag mismatch', lambda: self.publish(app),
             {'release': {'repo': 'owner/app', 'tag': 'v9.9.9', 'asset': 'Fixture.zip'}}, 'tag does not match'),
            ('not .app', lambda: None, {'path': str(app.parent / 'rollback-notes')}, 'must end in .app'),
        ]
        for label, prepare, overrides, needle in cases:
            with self.subTest(label):
                shutil.rmtree(app)
                for leftover in self.release_dir.iterdir():
                    leftover.unlink()
                app = self.app_bundle()
                self.publish(app)
                prepare()
                self.assert_refused(self.app_entry(app, **overrides), needle)
                self.assertTrue(app.exists())

    def test_release_without_digest_is_refused(self):
        app = self.app_bundle()
        self.publish(app)
        view = json.loads((self.release_dir / 'v1.2.3.json').read_text())
        view['assets'][0]['digest'] = None
        (self.release_dir / 'v1.2.3.json').write_text(json.dumps(view))
        self.assert_refused(self.app_entry(app), 'no sha256 digest')

    def test_installed_app_under_applications_is_refused(self):
        app = self.app_bundle(name='Fixture.app', parent='Applications')
        self.publish(app)
        self.assert_refused(self.app_entry(app), '~/Applications')
        self.assertTrue(app.exists())

    def test_unreadable_release_zip_is_refused_and_logged(self):
        # A corrupt asset whose bytes still match the digest: zipfile raises BadZipFile.
        app = self.app_bundle()
        bad = self.release_dir / 'Fixture.zip'
        bad.write_bytes(b'this is not a zip archive')
        self.release_view(bad)
        result = self.run_tool([self.app_entry(app)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['REFUSED'])
        self.assertIn('BadZipFile', result.stdout)
        self.assertEqual([r['verdict'] for r in self.receipts()], ['REFUSED'])
        self.assertTrue(app.exists())

    # ------------------------------------------------------------ path and content refusals
    def test_refusal_classes(self):
        target = self.build_output()
        real_dir = self.home / 'proj/real/node_modules'
        real_dir.mkdir(parents=True)
        (self.home / 'link').mkdir()
        os.symlink(real_dir, self.home / 'link/node_modules')
        os.symlink(self.home / 'proj/real', self.home / 'proj/via')
        outside = self.base / 'outside/node_modules'
        outside.mkdir(parents=True)
        cases = [
            ('symlink', self.entry(self.home / 'link/node_modules'), 'symlink'),
            ('reached through symlink', self.entry(self.home / 'proj/via/node_modules'), 'symlink'),
            ('outside home', self.entry(outside), 'outside the home'),
            ('home itself', self.entry(self.home), 'top-level home'),
            ('top-level dir', self.entry(self.home / 'proj'), 'top-level home'),
            ('relative', self.entry('proj/node_modules'), 'absolute'),
            ('tilde', self.entry('~/proj/node_modules'), 'literal'),
            ('glob', self.entry(str(self.home / 'proj/node_*')), 'literal'),
            ('dotdot', self.entry(str(self.home / 'proj/x/../node_modules')), 'normalized'),
            ('trailing slash', self.entry(str(target) + '/'), 'normalized'),
            ('protected root', self.entry(self.home / '.claude/cache', 'cache'), 'protected root'),
            ('unknown kind', self.entry(target, 'anything'), 'not allow-listed'),
            ('unknown field', self.entry(target, glob=True), 'unknown field'),
            ('missing reason', dict(self.entry(target), reason=''), "'reason'"),
            ('wrong build name', self.entry(self.home / 'proj/src', 'build-output'), 'not in scripts/lib'),
            ('cache not listed', self.entry(self.home / 'Library/Caches/Other', 'cache'), 'closed cache list'),
            ('missing path', self.entry(self.home / 'proj/gone/dist'), 'does not exist'),
        ]
        for label, entry, needle in cases:
            with self.subTest(label):
                self.assert_refused(entry, needle)
        self.assertTrue(target.exists() and real_dir.exists() and outside.exists())

    def test_content_deny_classes(self):
        cases = [
            ('repo root', '.git/HEAD', 'Git repository root'),
            ('nested git', 'pkg/.git', 'Git metadata'),
            ('sqlite', 'state.sqlite3', 'database'),
            ('sqlite4', 'state.sqlite4', 'database'),
            ('sqlite tmp', 'state.sqlite.tmp', 'database'),
            ('wal', 'state.db-wal', 'database'),
            ('model', 'weights.safetensors', 'model'),
            ('mlmodelc', 'x.mlmodelc', 'model'),
            ('mlpackage', 'x.mlpackage', 'model'),
            ('mlmodel suffix', 'x.mlmodel2', 'model'),
            ('bin under models', 'models/ggml.bin', 'model'),
            ('backup', 'settings.bak', 'backup'),
            ('time machine', 'Backups.backupdb/x', 'backup'),
            ('session history', 'sessions/2026.jsonl', 'session history'),
            ('dotenv', '.env.local', 'secret'),
            ('key', 'deploy.pem', 'secret'),
            ('ssh key', 'id_ed25519', 'secret'),
            ('token file', 'api-token.txt', 'secret'),
        ]
        for index, (label, rel, needle) in enumerate(cases):
            with self.subTest(label):
                target = self.build_output(f'c{index}/dist')
                path = target / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                if rel.endswith('/.git'):
                    path.mkdir()
                else:
                    path.write_text('data')
                self.assert_refused(self.entry(target), needle)
                self.assertTrue(path.exists())

    def test_special_file_inside_is_refused(self):
        target = self.build_output()
        os.mkfifo(target / 'pipe')
        self.assert_refused(self.entry(target), 'special file')

    def test_nested_and_duplicate_entries_are_refused(self):
        parent = self.build_output('proj/dist')
        child = parent / 'node_modules'
        child.mkdir()
        result = self.run_tool([self.entry(parent), self.entry(child)])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('nests inside another entry', result.stdout)
        other = self.build_output('other/dist')
        result = self.run_tool([self.entry(other), self.entry(other)])
        self.assertIn('duplicate entry', result.stdout)

    def test_target_inside_git_metadata_is_refused(self):
        for rel in ('repo/.git/dist', 'repo2/.GIT/dist'):
            with self.subTest(rel):
                target = self.build_output(rel)
                self.assert_refused(self.entry(target), 'inside Git metadata')
                self.assertTrue(target.exists())

    # ------------------------------------------------------------ case and Unicode aliases
    def test_case_aliases_of_protected_roots_are_refused(self):
        real = [self.build_output('.codex/node_modules'), self.build_output('.claude/proj/node_modules'),
                self.build_output('Library/CloudStorage/GoogleDrive-x/proj/dist')]
        aliases = ['.CODEX/node_modules', '.CLAUDE/proj/node_modules', 'library/cloudstorage/GoogleDrive-x/proj/dist',
                   'LIBRARY/CLOUDSTORAGE/GoogleDrive-x/proj/dist']
        for rel in aliases:
            with self.subTest(rel):
                self.assert_refused(self.entry(self.home / rel), 'protected root')
        for path in real:
            self.assertTrue((path / 'pkg.js').exists())

    def test_unpacked_backup_under_cache_name_is_protected(self):
        target = self.build_output('.cache/cc-usage/2026-06-26/dist')
        self.assert_refused(self.entry(target), 'protected root ~/.cache/cc-usage')
        self.assert_refused(self.entry(self.home / '.cache/cc-usage'), 'protected root ~/.cache/cc-usage')

    def test_unpacked_backup_other_case_is_protected_and_neighbour_is_not(self):
        self.assert_refused(self.entry(self.home / '.cache/CC-Usage/dist'), 'protected root ~/.cache/cc-usage')
        neighbour = self.build_output('.cache/cc-usage-viewer/dist')
        self.assertEqual(self.verdicts(self.run_tool([self.entry(neighbour)])), ['ELIGIBLE'])

    def test_alias_spelling_of_an_ordinary_path_is_refused(self):
        target = self.build_output()
        nfc = self.build_output(unicodedata.normalize('NFC', 'café/node_modules'))
        # On APFS both aliases open the real folder; on a case-sensitive volume they do not
        # exist. Either way the refusal names the spelling, before anything is opened.
        cases = [('case', self.home / 'PROJ/node_modules'),
                 ('nfd', self.home / unicodedata.normalize('NFD', 'café/node_modules'))]
        for label, alias in cases:
            with self.subTest(label, resolves=alias.exists()):
                self.assert_refused(self.entry(alias), 'spelling differs')
        self.assertTrue((target / 'pkg.js').exists() and (nfc / 'pkg.js').exists())

    def test_nested_and_duplicate_aliases_in_one_manifest_are_refused(self):
        parent = self.build_output('proj/dist')
        (parent / 'node_modules').mkdir()
        result = self.run_tool([self.entry(parent), self.entry(self.home / 'PROJ/dist/node_modules')])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('nests inside another entry', result.stdout)
        other = self.build_output('lib/node_modules')
        result = self.run_tool([self.entry(other), self.entry(self.home / 'Lib/node_modules')])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertIn('duplicate entry', result.stdout)
        self.assertTrue(parent.exists() and other.exists())

    # ------------------------------------------------------------ home and receipts
    def test_home_comes_from_passwd_not_env(self):
        # $HOME=<home>/Library would move the protected roots: CloudStorage stops looking protected.
        target = self.build_output('Library/CloudStorage/GoogleDrive-x/proj/dist')
        manifest = [self.entry(target)]
        result = self.run_tool(manifest, env_home=self.home / 'Library')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('differs from the passwd home', result.stderr)
        self.assertTrue((target / 'pkg.js').exists())
        self.assertFalse((self.home / 'Library/.golems').exists(), 'receipts must not follow $HOME')

    def test_cli_refuses_a_home_that_is_not_the_passwd_home(self):
        # The real script, as a process: a fixture $HOME is never the passwd home.
        target = self.build_output()
        path = self.base / 'manifest.json'
        path.write_text(json.dumps([self.entry(target)]))
        result = subprocess.run([sys.executable, str(SCRIPT), '--manifest', str(path)], env=self.child_env(),
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('passwd home', result.stderr)
        self.assertTrue(target.exists())
        self.assertFalse(self.receipts_path().exists())

    def test_receipt_scan_unrelated(self):
        line = json.dumps(dict(kind='build-output', path='fixture', mode='apply', verdict='REMOVED',
                               host=socket.gethostname(), preview='a' * 32)).encode() + b'\n'
        log = self.base / 'log'
        log.write_bytes(line * 50000)
        for kind in ('released-clone', 'store-work-copy'):
            with self.subTest(kind=kind), log.open() as src:
                with mock.patch.object(json, 'loads', side_effect=AssertionError('parsed an unrelated row')):
                    self.assertEqual(self.module.Receipts.unfinished_removals(src, {'fixture'}, kind), {})

    def test_receipt_scan_unusual_rows(self):
        log = self.base / 'log'
        for kind in ('released-clone', 'store-work-copy'):
            start = dict(host=socket.gethostname(), mode='apply', kind=kind, path='fixture',
                         preview='a' * 32, verdict='STARTED')
            raw = json.dumps(start).replace('-', r'\u002d').encode()
            damage = [b'\xff', b'[' * 3000, b'null', b'{"kind":', kind.encode() + b'\xff']
            for line in (raw, json.dumps(start).encode('utf-16-le'), json.dumps(start).encode('utf-32-be')):
                with self.subTest(kind=kind, line=line[:16]):
                    log.write_bytes(b'\n'.join([*damage, line]))
                    with log.open() as src:
                        self.assertEqual(self.module.Receipts.unfinished_removals(src, {'fixture'}, kind),
                                         {'fixture': start})

    def test_receipt_dir_inside_a_repo_is_refused(self):
        target = self.build_output()
        subprocess.run(['git', 'init', '-q', str(self.home)], check=True, env=self.child_env(stubs=False))
        result = self.run_tool([self.entry(target)])
        self.assertEqual(result.returncode, 2)
        self.assertIn('inside a Git work tree', result.stderr)
        self.assertTrue(target.exists())

    def test_receipt_dir_needs_git_to_say_not_a_repo(self):
        target = self.build_output()
        subprocess.run(['git', 'init', '-q', str(self.home)], check=True, env=self.child_env(stubs=False))
        self.stub('git', 'echo "fatal: fixture git error" >&2; exit 128')
        result = self.run_tool([self.entry(target)])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('could not prove', result.stderr)
        self.assertFalse(self.receipts_path().exists())
        applied = self.run_tool([self.entry(target)], '--apply', '--preview', 'f' * 32)
        self.assertEqual(applied.returncode, 2)
        self.assertTrue(target.exists())

    def test_bare_repo_at_or_above_the_receipt_dir_is_refused(self):
        for label, where in (('at the receipt dir', '.golems/guarded-remove'), ('at home', '.')):
            with self.subTest(label):
                shutil.rmtree(self.home)
                self.home.mkdir()
                target = self.build_output()
                subprocess.run(['git', 'init', '-q', '--bare', str(self.home / where)], check=True,
                               env=self.child_env(stubs=False))
                result = self.run_tool([self.entry(target)])
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('bare repository', result.stderr)
                self.assertFalse(self.receipts_path().exists())
                self.assertTrue(target.exists())

    def test_git_variables_cannot_hide_the_enclosing_repo(self):
        # The receipt directory exists, so discovery starts there; the ceiling would stop it
        # before it reaches the repository at the home.
        target = self.build_output()
        subprocess.run(['git', 'init', '-q', str(self.home)], check=True, env=self.child_env(stubs=False))
        (self.home / '.golems/guarded-remove').mkdir(parents=True)
        result = self.run_tool([self.entry(target)], extra_env={'GIT_CEILING_DIRECTORIES': str(self.home)})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('inside a Git work tree', result.stderr)
        self.assertFalse(self.receipts_path().exists())

    # ------------------------------------------------------------ busy, mounts
    def test_busy_path_is_refused(self):
        target = self.build_output()
        self.stub('lsof', 'echo "proc 1 user cwd DIR"; exit 0')
        self.assert_refused(self.entry(target), 'busy')
        self.stub('lsof', 'echo "lsof: WARNING" >&2; exit 1')
        self.assert_refused(self.entry(target), 'cannot prove the path unused')

    def test_mount_point_is_refused(self):
        target = self.build_output()
        with mock.patch.object(self.module.os.path, 'ismount', lambda p: Path(p) == target):
            with self.assertRaisesRegex(self.module.Refused, 'mount point'):
                self.module.check_path(target, self.home)

    def test_check_path_refuses_archive_file_and_retired_together(self):
        target = self.build_output()
        with mock.patch.object(self.module, 'open_parent') as opened:
            with self.assertRaisesRegex(self.module.Refused, 'archive_file and retired cannot both be set'):
                self.module.check_path(target, self.home, archive_file=True, retired=True)
        opened.assert_not_called()
        self.assertTrue(target.exists())

    # ------------------------------------------------------------ preview / apply binding
    def test_tree_change_after_preview_refuses_apply(self):
        target = self.build_output()
        manifest = [self.entry(target)]
        preview = self.preview_id(self.run_tool(manifest))
        (target / 'new.js').write_text('appeared after preview')
        applied = self.run_tool(manifest, '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 2)
        self.assertIn('changed since preview', applied.stderr)
        self.assertTrue((target / 'new.js').exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'REFUSED')

    def test_change_before_delete_stops_at_first_failure(self):
        first, second = self.build_output('a/dist'), self.build_output('b/dist')
        manifest = [self.entry(first), self.entry(second)]
        # lsof call 3 is entry 1's final busy check in apply (1 and 2 ran at apply start).
        tamper = self.unused_hook(3, lambda: (first / 'late.js').write_text('written right before deletion'))
        applied = self.apply_with(manifest, patches=[tamper])
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertTrue((first / 'late.js').exists() and second.exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_root_swapped_after_the_last_busy_check_is_never_removed(self):
        # Codex r1 B1: rename the previewed tree away and put an unpreviewed one at its path
        # right after apply's last lsof call (call 2: call 1 ran at apply start).
        target = self.build_output()
        saved = self.base / 'saved-original'

        def swap():
            target.rename(saved)
            target.mkdir()
            (target / 'unpreviewed.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.unused_hook(2, swap)])
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue((target / 'unpreviewed.db').exists(), 'the unpreviewed tree was deleted')
        self.assertTrue((saved / 'pkg.js').exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_root_inode_is_compared_on_its_own(self):
        # Even if the identity digest matched (forced here), a different root inode refuses.
        target = self.build_output()
        manifest = [self.entry(target)]
        preview = self.preview_id(self.run_tool(manifest))
        record = json.loads((self.home / f'.golems/guarded-remove/previews/{preview}.json').read_text())
        planned = record['entries'][0]['tree_sha256']
        saved = self.base / 'saved-original'

        def swap():
            target.rename(saved)
            target.mkdir()
            (target / 'unpreviewed.db').write_text('irreplaceable fixture')
        forged = mock.patch.object(self.module, 'tree_identity', lambda bound: (planned, {}))
        applied = self.run_tool(manifest, '--apply', '--preview', preview, patches=[self.unused_hook(2, swap), forged])
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertIn('not the one previewed', self.receipts()[-1]['why'])
        self.assertTrue((target / 'unpreviewed.db').exists())

    def test_parent_swapped_after_the_last_busy_check_is_never_removed(self):
        target = self.build_output()

        def swap():
            (self.home / 'proj').rename(self.home / 'proj-moved')
            (self.home / 'proj/dist').mkdir(parents=True)
            (self.home / 'proj/dist/unpreviewed.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.unused_hook(2, swap)])
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue((self.home / 'proj/dist/unpreviewed.db').exists())
        self.assertTrue((self.home / 'proj-moved/dist/pkg.js').exists())

    def test_root_swapped_after_the_final_check_touches_only_the_checked_tree(self):
        # Injected at the very boundary: after confirm_root, before the first unlink.
        target = self.build_output()
        saved = self.base / 'saved-original'
        real = self.module.confirm_root

        def confirm_then_swap(bound):
            real(bound)
            target.rename(saved)
            target.mkdir()
            (target / 'unpreviewed.db').write_text('irreplaceable fixture')
        patch = mock.patch.object(self.module, 'confirm_root', confirm_then_swap)
        applied = self.apply_with([self.entry(target)], patches=[patch])
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertTrue((target / 'unpreviewed.db').exists(), 'the unpreviewed tree was touched')
        self.assertEqual(list(saved.iterdir()), [], 'the checked tree is the one emptied')
        self.assertIn('was not touched', self.receipts()[-1]['why'])

    def test_parent_swapped_after_the_final_check_touches_only_the_checked_tree(self):
        target = self.build_output()
        real = self.module.confirm_root

        def confirm_then_swap(bound):
            real(bound)
            (self.home / 'proj').rename(self.home / 'proj-moved')
            (self.home / 'proj/dist').mkdir(parents=True)
            (self.home / 'proj/dist/unpreviewed.db').write_text('irreplaceable fixture')
        patch = mock.patch.object(self.module, 'confirm_root', confirm_then_swap)
        applied = self.apply_with([self.entry(target)], patches=[patch])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue((self.home / 'proj/dist/unpreviewed.db').exists())
        self.assertFalse((self.home / 'proj-moved/dist').exists(), 'the checked inode is the one removed')

    # ------------------------------------------------------------ child-level binding (post-round-2)
    def after_final_check(self, action):
        """Run action right after confirm_root returns: the last check before anything is removed."""
        real = self.module.confirm_root

        def confirm_then(bound):
            real(bound)
            action()
        return mock.patch.object(self.module, 'confirm_root', confirm_then)

    def assert_child_drift(self, applied, survivor):
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertTrue(survivor.exists(), f'unpreviewed {survivor.name} was deleted')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')
        self.assertIn('tree changed during removal', self.receipts()[-1]['why'])

    def test_child_directory_replaced_after_the_final_check_is_never_removed(self):
        target = self.build_output()
        (target / 'sub').mkdir()
        (target / 'sub/a.js').write_text('previewed')

        def swap():
            (target / 'sub').rename(self.base / 'saved-sub')
            (target / 'sub').mkdir()
            (target / 'sub/keep.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.after_final_check(swap)])
        self.assert_child_drift(applied, target / 'sub/keep.db')
        self.assertTrue((self.base / 'saved-sub/a.js').exists())

    def test_child_directory_added_after_the_final_check_is_never_removed(self):
        target = self.build_output()

        def add():
            (target / 'added').mkdir()
            (target / 'added/new.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.after_final_check(add)])
        self.assert_child_drift(applied, target / 'added/new.db')

    def test_child_file_replaced_after_the_final_check_is_never_removed(self):
        # The swap lands before the entry's stat, so it is refused. (A swap between that stat and
        # the unlink is the one window POSIX leaves; docs Limits says so.)
        target = self.build_output()

        def swap():
            (target / 'pkg.js.new').write_text('unpreviewed replacement')
            os.replace(target / 'pkg.js.new', target / 'pkg.js')
        applied = self.apply_with([self.entry(target)], patches=[self.after_final_check(swap)])
        self.assert_child_drift(applied, target / 'pkg.js')
        self.assertEqual((target / 'pkg.js').read_text(), 'unpreviewed replacement')

    def test_grandchild_directory_replaced_after_the_final_check_is_never_removed(self):
        target = self.build_output()
        (target / 'sub/deep').mkdir(parents=True)
        (target / 'sub/deep/x.js').write_text('previewed')

        def swap():
            (target / 'sub/deep').rename(self.base / 'saved-deep')
            (target / 'sub/deep').mkdir()
            (target / 'sub/deep/keep.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.after_final_check(swap)])
        self.assert_child_drift(applied, target / 'sub/deep/keep.db')
        self.assertTrue((self.base / 'saved-deep/x.js').exists())

    def test_child_directory_swapped_for_a_symlink_before_its_open_is_not_followed(self):
        # Swap between the removal walk's stat of 'sub' and its open: 'sub' becomes a symlink to
        # the checked directory, moved outside the tree. O_NOFOLLOW refuses it; nothing outside
        # the held tree is emptied.
        target = self.build_output()
        (target / 'sub').mkdir()
        (target / 'sub/a.js').write_text('previewed')
        moved = self.base / 'moved-sub'
        real_open, state = os.open, {'armed': False, 'done': False}

        def hooked_open(path, flags, *args, **kwargs):
            if state['armed'] and not state['done'] and path == 'sub' and kwargs.get('dir_fd') is not None:
                state['done'] = True
                (target / 'sub').rename(moved)
                (target / 'sub').symlink_to(moved)
            return real_open(path, flags, *args, **kwargs)
        applied = self.apply_with([self.entry(target)], patches=[
            self.after_final_check(lambda: state.update(armed=True)), mock.patch.object(os, 'open', hooked_open)])
        self.assertTrue(state['done'], 'the hook never fired')
        self.assert_child_drift(applied, moved / 'a.js')
        self.assertTrue((target / 'sub').is_symlink())

    def test_other_directory_opened_in_place_of_a_checked_one_is_refused(self):
        # Swap between the stat of 'sub' and its open: a different real directory whose entry is a
        # hard link to the checked file, so a per-entry check alone would pass. The opened
        # directory's own identity refuses it.
        target = self.build_output()
        (target / 'sub').mkdir()
        (target / 'sub/a.js').write_text('previewed')
        moved = self.base / 'moved-sub'
        real_open, state = os.open, {'armed': False, 'done': False}

        def hooked_open(path, flags, *args, **kwargs):
            if state['armed'] and not state['done'] and path == 'sub' and kwargs.get('dir_fd') is not None:
                state['done'] = True
                (target / 'sub').rename(moved)
                (target / 'sub').mkdir()
                os.link(moved / 'a.js', target / 'sub/a.js')
            return real_open(path, flags, *args, **kwargs)
        applied = self.apply_with([self.entry(target)], patches=[
            self.after_final_check(lambda: state.update(armed=True)), mock.patch.object(os, 'open', hooked_open)])
        self.assertTrue(state['done'], 'the hook never fired')
        self.assert_child_drift(applied, target / 'sub/a.js')

    def test_directory_swapped_in_after_a_child_is_emptied_is_not_rmdired(self):
        # Swap after 'sub' is emptied, before its name is confirmed for rmdir: the empty
        # replacement is not the checked directory and survives.
        target = self.build_output()
        (target / 'sub').mkdir()
        (target / 'sub/a.js').write_text('previewed')
        real = self.module.remove_contents

        def contents_then_swap(fd, prefix, ids, *rest, **named):
            real(fd, prefix, ids, *rest, **named)
            if prefix == 'sub/':
                (target / 'sub').rename(self.base / 'emptied-sub')
                (target / 'sub').mkdir()
        applied = self.apply_with([self.entry(target)],
                                  patches=[mock.patch.object(self.module, 'remove_contents', contents_then_swap)])
        self.assert_child_drift(applied, target / 'sub')

    def test_manifest_change_refuses_apply(self):
        target = self.build_output()
        preview = self.preview_id(self.run_tool([self.entry(target)]))
        applied = self.run_tool([self.entry(target, reason='edited')], '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 2)
        self.assertIn('manifest changed', applied.stderr)
        self.assertTrue(target.exists())

    def test_apply_needs_a_known_preview(self):
        target = self.build_output()
        applied = self.run_tool([self.entry(target)], '--apply', '--preview', 'f' * 32)
        self.assertEqual(applied.returncode, 2)
        self.assertIn('no preview', applied.stderr)
        self.assertTrue(target.exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'REFUSED')

    def test_malformed_preview_record_is_refused_and_logged(self):
        target = self.build_output()
        manifest = [self.entry(target)]
        self.run_tool(manifest)  # creates the state directory
        raw = json.dumps(manifest).encode()
        record = {'version': 2, 'created': time.time(), 'host': socket.gethostname(),
                  'manifest_sha256': hashlib.sha256(raw).hexdigest()}  # no entries
        canonical = json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        preview_id = hashlib.sha256(canonical).hexdigest()[:32]
        (self.home / f'.golems/guarded-remove/previews/{preview_id}.json').write_text(json.dumps(record))
        applied = self.run_tool(manifest, '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertEqual(self.receipts()[-1]['verdict'], 'REFUSED')
        self.assertTrue(target.exists())

    def rewrite_preview(self, preview_id, **fields):
        """Change fields of a stored preview and store it again under its new id."""
        previews = self.home / '.golems/guarded-remove/previews'
        record = json.loads((previews / f'{preview_id}.json').read_text())
        record.update(fields)
        canonical = json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        new_id = hashlib.sha256(canonical).hexdigest()[:32]
        (previews / f'{new_id}.json').write_text(json.dumps(record))
        return new_id

    def test_preview_binds_the_script_sha256(self):
        target = self.build_output()
        preview_id = self.preview_id(self.run_tool([self.entry(target)]))
        record = json.loads((self.home / f'.golems/guarded-remove/previews/{preview_id}.json').read_text())
        self.assertEqual(record['script_sha256'], hashlib.sha256(SCRIPT.read_bytes()).hexdigest())

    def script_pair(self):
        current = self.base / 'current'
        first, second = self.base / 'one', self.base / 'two'
        for release, tail in ((first, b''), (second, b'\n# second release\n')):
            release.mkdir()
            (release / 'guarded-remove').write_bytes(SCRIPT.read_bytes() + tail)
            for relative in self.release_inputs():
                (release / relative).parent.mkdir(exist_ok=True)
                shutil.copyfile(SCRIPT.parent / relative, release / relative)
            (release / 'lib/trim-build-output-names.txt').write_text('dist\n')
            (release / 'lib/kept-models.txt').write_text(f'fixture/{release.name}\n')
        current.symlink_to(first)

        def switch():
            current.unlink()
            current.symlink_to(second)

        return current / 'guarded-remove', switch

    def release_inputs(self):
        return [path.relative_to(SCRIPT.parent) for path in (SCRIPT.parent / 'lib').glob('*.txt')] + [
            Path('drive/raw-metadata.mjs'), Path('drive/verify-ledger.mjs'), Path('drive/lint-name.mjs'),
            Path('stalker/stalker-drive-archive.mjs')]

    def test_changed_remover_inputs_need_a_new_preview(self):
        script, _ = self.script_pair()
        for index, relative in enumerate(self.release_inputs()):
            with self.subTest(relative=relative):
                target = self.build_output(f'proj{index}/dist')
                rows = [self.entry(target)]
                self.module = load_module(script)
                preview = self.preview_id(self.run_tool(rows))
                before = self.receipts()[-1]
                with (script.parent / relative).open('ab') as out:
                    out.write(b'\n')
                self.module = load_module(script)
                result = self.run_tool(rows, '--apply', '--preview', preview)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('inputs changed', result.stderr)
                self.assertTrue(target.exists())
                self.assertEqual(before['script_sha256'], hashlib.sha256(script.read_bytes()).hexdigest())
                self.assertNotEqual(before['inputs_sha256'], self.receipts()[-1]['inputs_sha256'])

    def test_startup_edits_after_reading_build_names_refuse(self):
        script, _ = self.script_pair()
        read = Path.read_text
        for edited in (script, script.parent / 'lib/trim-build-output-names.txt'):
            def after_list(path, *args, **kwargs):
                data = read(path, *args, **kwargs)
                if path.name == 'trim-build-output-names.txt':
                    with edited.open('ab') as out:
                        out.write(b'\n')
                return data

            with self.subTest(edited=edited), mock.patch.object(Path, 'read_text', after_list):
                self.module = load_module(script)
                with mock.patch.object(self.module, 'evaluate', wraps=self.module.evaluate) as evaluate:
                    result = self.run_tool([self.entry(self.build_output(f'{edited.name}/dist'))])
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('cannot verify', result.stderr)
                evaluate.assert_not_called()

    def test_input_change_during_apply_evaluation_keeps_folder(self):
        script, _ = self.script_pair()
        self.module = load_module(script)
        target = self.build_output()
        evaluate = self.module.evaluate

        def change(*args, **kwargs):
            results = evaluate(*args, **kwargs)
            (script.parent / 'lib/kept-models.txt').write_text('changed\n')
            return results

        applied = self.apply_with([self.entry(target)], patches=[mock.patch.object(self.module, 'evaluate', change)])
        self.assertIn('inputs changed', applied.stderr)
        self.assertTrue(target.exists())

    def test_preview_uses_the_script_loaded_before_evaluation(self):
        target = self.build_output()
        manifest = [self.entry(target)]
        script, switch = self.script_pair()
        self.module = load_module(script)
        evaluate = self.module.evaluate

        def during_evaluation(*args, **kwargs):
            switch()
            return evaluate(*args, **kwargs)

        preview = self.run_tool(manifest, patches=(mock.patch.object(self.module, 'evaluate', during_evaluation),))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(script.resolve().parent, self.base / 'two')
        self.assertEqual(self.module.kept_models(), {'fixture/one'})
        preview_id = self.preview_id(preview)
        record = json.loads((self.home / f'.golems/guarded-remove/previews/{preview_id}.json').read_text())
        self.assertEqual(record['script_sha256'], hashlib.sha256(SCRIPT.read_bytes()).hexdigest())
        self.module = load_module(script)
        applied = self.run_tool(manifest, '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertIn('preview was made by a different guarded-remove', applied.stderr)
        self.assertTrue(target.exists())

    def test_apply_uses_the_loaded_script_before_reading_the_preview(self):
        target = self.build_output()
        manifest = [self.entry(target)]
        script, switch = self.script_pair()
        self.module = load_module(self.base / 'two/guarded-remove')
        preview_id = self.preview_id(self.run_tool(manifest))
        self.module = load_module(script)
        load = self.module.load_manifest

        def during_load(path):
            switch()
            return load(path)

        applied = self.run_tool(manifest, '--apply', '--preview', preview_id,
                                patches=(mock.patch.object(self.module, 'load_manifest', during_load),))
        self.assertEqual(script.resolve().parent, self.base / 'two')
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertIn('preview was made by a different guarded-remove', applied.stderr)
        self.assertTrue(target.exists())

    def test_matching_preview_still_refuses_if_apply_path_changes(self):
        target = self.build_output()
        manifest = [self.entry(target)]
        script, switch = self.script_pair()
        self.module = load_module(script)
        preview_id = self.preview_id(self.run_tool(manifest))
        switch()
        applied = self.run_tool(manifest, '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertTrue(target.exists())

    def test_changed_release_during_startup_refuses_before_evaluation(self):
        script, switch = self.script_pair()
        read = Path.read_text

        def after_list(path, *args, **kwargs):
            data = read(path, *args, **kwargs)
            if path.name == 'trim-build-output-names.txt':
                switch()
            return data

        with mock.patch.object(Path, 'read_text', after_list):
            self.module = load_module(script)
        self.assertEqual(script.resolve().parent, self.base / 'two')
        with mock.patch.object(self.module, 'evaluate', wraps=self.module.evaluate) as evaluate:
            preview = self.run_tool([self.entry(self.build_output())])
        self.assertEqual(preview.returncode, 2, preview.stdout + preview.stderr)
        self.assertIn('cannot verify', preview.stderr)
        evaluate.assert_not_called()

    def test_unproven_script_refuses_before_evaluation(self):
        script, switch = self.script_pair()
        with open(self.base / 'two/guarded-remove', 'ab') as out:
            out.write(b'\nPREVIEW_VERSION = 999\n')
        get_code = importlib.machinery.SourceFileLoader.get_code

        def after_compile(loader, fullname):
            code = get_code(loader, fullname)
            if loader.path == str(script):
                switch()
            return code

        with mock.patch.object(importlib.machinery.SourceFileLoader, 'get_code', after_compile):
            self.module = load_module(script)
        self.assertEqual(script.resolve().parent, self.base / 'two')
        with mock.patch.object(self.module, 'evaluate', wraps=self.module.evaluate) as evaluate:
            preview = self.run_tool([self.entry(self.build_output())])
        self.assertEqual(preview.returncode, 2, preview.stdout + preview.stderr)
        self.assertIn('cannot verify', preview.stderr)
        evaluate.assert_not_called()
        self.assertFalse((self.home / '.golems/guarded-remove/previews').exists())

    def test_preview_from_a_different_script_is_refused(self):
        for index, other in enumerate(('0' * 64, None)):
            with self.subTest(script_sha256=other):
                target = self.build_output(f'proj{index}/dist')
                manifest = [self.entry(target)]
                preview_id = self.preview_id(self.run_tool(manifest))
                applied = self.run_tool(manifest, '--apply', '--preview',
                                        self.rewrite_preview(preview_id, script_sha256=other))
                self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
                self.assertIn('preview was made by a different guarded-remove', applied.stderr)
                self.assertTrue(target.exists())

    def release_tree(self, name, tail=b''):
        """scripts/ as a release ships it: the tracked files shipped-paths.json selects, nothing
        else. tail is appended to guarded-remove, to stand for a release with other script bytes."""
        policy = json.loads((SCRIPT.parent / 'release/shipped-paths.json').read_text())
        excluded = re.compile(policy['excluded_files'])
        tracked = subprocess.run(['git', '-C', str(SCRIPT.parents[1]), 'ls-files', '-z', 'scripts/'], check=True,
                                 capture_output=True, text=True, env=self.child_env(stubs=False)).stdout
        tree = self.base / 'golems/releases' / name
        for rel in filter(None, tracked.split('\0')):
            selected = rel in policy['support'] or any(rel.startswith(root) for root in policy['roots'])
            if selected and not set(rel.split('/')) & set(policy['excluded_parts']) and not excluded.search(rel):
                (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(SCRIPT.parents[1] / rel, tree / rel)
        self.assertTrue((tree / 'scripts/guarded-remove').is_file(), 'the release does not ship scripts/guarded-remove')
        with open(tree / 'scripts/guarded-remove', 'ab') as handle:
            handle.write(tail)
        return tree

    def use_release(self, tree):
        """Point golems/current at tree and load the remover the way the installed path runs it."""
        current = self.base / 'golems/current'
        if current.is_symlink():
            current.unlink()
        current.symlink_to(tree.relative_to(current.parent))
        self.module = load_module(current / 'scripts/guarded-remove')

    def test_runs_from_the_release_tree_and_a_current_flip_needs_a_new_preview(self):
        first = self.release_tree('r1')
        self.use_release(first)
        # Both lists it reads next to itself ship: the build-output names and the retired checkouts.
        self.assert_refused(self.entry(self.home / 'Gits/unlisted', 'retired-checkout', bundles=['/b'], patches=[]),
                            'retired-checkout: path is not on scripts/lib/retired-checkouts.txt')
        target = self.build_output()
        manifest = [self.entry(target)]
        preview = self.run_tool(manifest)
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        preview_id = self.preview_id(preview)
        # Its state sits in the home, outside every release, so a flip of current keeps it.
        self.assertTrue((self.home / f'.golems/guarded-remove/previews/{preview_id}.json').is_file())
        self.assertEqual([p for p in first.rglob('*') if p.name in ('previews', 'receipts.jsonl')], [])
        self.use_release(self.release_tree('r2', tail=b'\n# r2\n'))
        applied = self.run_tool(manifest, '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertIn('preview was made by a different guarded-remove', applied.stderr)
        self.assertTrue(target.exists())
        self.use_release(self.release_tree('r3'))  # same bytes as r1: the preview still applies
        applied = self.run_tool(manifest, '--apply', '--preview', preview_id)
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(target.exists())

    def test_unexpected_exception_is_logged_and_exits_2(self):
        target = self.build_output()
        boom = mock.patch.object(self.module, 'load_manifest', side_effect=RuntimeError('fixture crash'))
        result = self.run_tool([self.entry(target)], patches=[boom])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('RuntimeError', result.stderr)
        self.assertIn('RuntimeError', self.receipts()[-1]['why'])
        self.assertTrue(target.exists())

    def test_refused_entries_are_skipped_on_apply_and_exit_1(self):
        good = self.build_output()
        bad = self.build_output('other/dist')
        (bad / 'db.sqlite').write_text('x')
        manifest = [self.entry(good), self.entry(bad)]
        preview = self.preview_id(self.run_tool(manifest))
        applied = self.run_tool(manifest, '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertIn('SKIPPED', applied.stdout)
        self.assertFalse(good.exists())
        self.assertTrue((bad / 'db.sqlite').exists())

    # ------------------------------------------------------------ unreleased-bundle
    def candidate(self, name='Fixture-1.3.0-candidate.app', store=STORE, commit=COMMIT, describe='v1.3.0',
                  version='1.3.0', plist=None):
        """A local candidate build: no release, identity stamped in Info.plist the way build-app.sh does."""
        app = self.home / store / name
        (app / 'Contents/MacOS').mkdir(parents=True)
        (app / 'Contents/Resources/models').mkdir(parents=True)
        fields = {'CFBundleIdentifier': BUNDLE_ID, 'CFBundleShortVersionString': version}
        if commit is not None:
            fields['GitCommit'] = commit
        if describe is not None:
            fields['GitDescribe'] = describe
        fields.update(plist or {})
        with open(app / 'Contents/Info.plist', 'wb') as handle:
            plistlib.dump(fields, handle)
        binary = app / 'Contents/MacOS/Fixture'
        binary.write_text('#!/bin/sh\n')
        binary.chmod(0o755)
        # Build products the model/secret name lists would refuse; the owner record covers them.
        (app / 'Contents/Resources/models/vad.onnx').write_bytes(b'weights')
        (app / 'Contents/Resources/js-tokens.js').write_text('module.exports = 1')
        return app

    def record(self, lines=(AUTH_LINE,)):
        path = self.base / 'records/RULINGS.md'
        path.parent.mkdir(exist_ok=True)
        path.write_text('# Rulings\n\n' + '\n'.join(lines) + '\n')
        return path

    def candidate_entry(self, app, **overrides):
        row = self.entry(app, 'unreleased-bundle', bundle_id=BUNDLE_ID, version='1.3.0',
                         identity={'commit': COMMIT}, authority_file=str(self.record()),
                         authority_line=AUTH_LINE)
        row.update(overrides)
        return row

    def checks_of(self, receipt):
        return receipt['checks']

    def test_unreleased_bundle_with_all_five_checks_is_eligible_and_removed(self):
        app = self.candidate()
        # Another copy is installed: the system launches that one, not the candidate.
        installed = self.system_apps / 'Fixture.app'
        installed.mkdir()
        self.stub('osascript', f'echo "path:{installed}"')
        entry = self.candidate_entry(app)
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        self.assertTrue(app.exists(), 'preview must not delete')
        record_sha = hashlib.sha256(Path(entry['authority_file']).read_bytes()).hexdigest()
        preview_row = self.receipts()[-1]
        self.assertEqual(preview_row['authority_sha256'], record_sha)
        self.assertEqual(preview_row['authority_line'], AUTH_LINE)
        self.assertEqual(preview_row['authority_file'], entry['authority_file'])
        self.assertEqual(preview_row['authority_line_number'], 3)
        self.assertEqual(self.checks_of(preview_row), dict.fromkeys(
            ('authority', 'identity', 'not_installed', 'no_process', 'rollback_store'), 'pass'))
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(app.exists())
        self.assertTrue(installed.exists() and (self.home / STORE).exists())
        removed = self.receipts()[-1]
        self.assertEqual(removed['verdict'], 'REMOVED')
        self.assertEqual(removed['authority_sha256'], record_sha)
        self.assertEqual(set(self.checks_of(removed).values()), {'pass'})

    def test_unreleased_bundle_tied_to_a_tag_is_eligible(self):
        app = self.candidate()
        result = self.run_tool([self.candidate_entry(app, identity={'tag': 'v1.3.0'})])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_unreleased_bundle_authority_refusals(self):
        app = self.candidate()
        cases = [
            ('free-text authority only', {'authority_file': None, 'authority_line': None}, "'authority_file'"),
            ('line not in record', {'authority_line': '- row 8: remove the Fixture 1.3.0 build 01234567'},
             'not in the record file verbatim'),
            ('line is a fragment of a record line', {'authority_line': AUTH_LINE[:-6]}, 'not in the record file verbatim'),
            ('record file missing', {'authority_file': str(self.base / 'records/MISSING.md')}, 'does not exist'),
            ('line does not name the version', {'authority_line': '# Rulings'}, 'must name the version'),
            ('relative record path', {'authority_file': 'records/RULINGS.md'}, 'absolute'),
        ]
        for label, overrides, needle in cases:
            with self.subTest(label):
                entry = self.candidate_entry(app)
                entry.update(overrides)
                entry = {k: v for k, v in entry.items() if v is not None}
                self.assert_refused(entry, needle)
                self.assertTrue(app.exists())

    def test_unreleased_bundle_reports_all_authority_line_problems(self):
        app = self.candidate()
        for line in ('Remove an obsolete candidate', 'Remove\nan obsolete candidate'):
            with self.subTest(line=line):
                entry = self.entry_with_line(app, line)
                result = self.assert_refused(entry, 'must name the version it rules on')
                self.assertIn('must name this bundle:', result.stdout)
                self.assertIn('example authority_line: ', result.stdout)
                if '\n' in line:
                    self.assertIn('authority_line must be one line', result.stdout)
                self.assertEqual(result.stdout.count('REFUSED\t'), 1)
                self.assertTrue(app.exists(), 'preview must not delete')

    def test_unreleased_bundle_suggested_authority_line_passes_preview(self):
        app = self.candidate(name='Fixture candidate.app')
        entry = self.entry_with_line(app, 'Remove an obsolete candidate')
        refused = self.assert_refused(entry, 'must name the version it rules on')
        example = json.JSONDecoder().raw_decode(
            refused.stdout.split('example authority_line: ', 1)[1])[0]
        self.assertTrue(self.module.has_token(example, entry['version']))
        self.assertTrue(self.module.has_token(example, app.name))
        entry['authority_line'] = example
        # A suggestion is not owner authority: the record must contain it verbatim too.
        self.record(lines=(example,))
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'])
        self.assertEqual(self.receipts()[-1]['checks']['authority'], 'pass')
        self.assertTrue(app.exists(), 'preview must not delete')

    def test_unreleased_bundle_record_symlink_is_refused(self):
        app = self.candidate()
        real = self.record()
        link = self.base / 'records/LINK.md'
        os.symlink(real, link)
        self.assert_refused(self.candidate_entry(app, authority_file=str(link)), 'symlink')

    def test_unreleased_bundle_record_changed_so_the_line_is_gone(self):
        app = self.candidate()
        entry = self.candidate_entry(app)
        self.record(lines=('- row 7: keep everything',))  # the ruling line was edited away
        self.assert_refused(entry, 'not in the record file verbatim')
        self.assertTrue(app.exists())

    def test_unreleased_bundle_record_changed_after_preview_refuses_apply(self):
        app = self.candidate()
        entry = self.candidate_entry(app)
        preview = self.preview_id(self.run_tool([entry]))
        # Same ruling line, other bytes: the record the preview pinned is not the record now.
        self.record(lines=(AUTH_LINE, '- row 9: an unrelated later ruling'))
        applied = self.run_tool([entry], '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertIn('changed since preview', applied.stderr)
        self.assertTrue(app.exists())
        self.assertIn('authority record changed', applied.stderr)
        row = [r for r in self.receipts() if r.get('path') == str(app)][-1]
        self.assertIn('authority record changed', row['checks']['authority'])
        # And the line removed after preview: refused the same way.
        self.record(lines=('- row 7: keep everything',))
        applied = self.run_tool([entry], '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
        self.assertTrue(app.exists())

    def test_unreleased_bundle_checks_rerun_right_before_deletion(self):
        # Changes land after apply's re-evaluation, at its last busy check (lsof call 2).
        cases = [
            ('process started', lambda app: self.processes.append((99, str(app / 'Contents/MacOS/Fixture'))),
             'process 99'),
            ('record edited, line kept', lambda app: self.record(lines=(AUTH_LINE, '- row 9: later')),
             'authority record changed since the preview'),
            ('record edited, line gone', lambda app: self.record(lines=('- row 7: keep it',)), 'not in the record'),
            ('now the launched app', lambda app: self.stub('osascript', f'echo "path:{app}"'), 'system launches'),
        ]
        for index, (label, change, needle) in enumerate(cases):
            with self.subTest(label):
                self.processes[:] = [(1, '/sbin/launchd')]
                self.stub('osascript', 'echo none')
                app = self.candidate(name=f'Late-{index}.app')
                entry = self.candidate_entry(app)
                applied = self.apply_with([entry], patches=[self.unused_hook(2, lambda: change(app))])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertTrue((app / 'Contents/Info.plist').exists())
                self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')
                self.assertIn(needle, self.receipts()[-1]['why'])
                row = self.receipts()[-1]
                if label == 'now the launched app':
                    self.assertIn(needle, row['checks']['not_installed'])
                    self.assertEqual(row['checks']['no_process'], 'not evaluated')
                    self.assertIsNone(row['authority_sha256'])
                if label.startswith('record edited'):
                    self.assertIn(needle, row['checks']['authority'])
                    if label.endswith('line kept'):
                        changed = Path(entry['authority_file']).read_bytes()
                        self.assertEqual(row['authority_sha256'], hashlib.sha256(changed).hexdigest())
                    else:
                        self.assertIsNone(row['authority_sha256'])
                        self.assertIsNone(row['authority_line_number'])

    def test_unreleased_bundle_identity_refusals(self):
        cases = [
            ('commit mismatch', {}, {'identity': {'commit': 'f' * 40},
                                     'authority_line': AUTH_LINE.replace('01234567', 'ffffffff')}, 'GitCommit'),
            ('no GitCommit', {'commit': None}, {}, 'cannot tell'),
            ('short GitCommit', {'commit': COMMIT[:7]}, {}, 'cannot tell'),
            ('no GitDescribe', {'describe': None}, {}, 'cannot tell'),
            ('dirty build', {'describe': 'v1.3.0-dirty'}, {}, 'dirty'),
            ('tag not the described ref', {'describe': 'v1.3.0-2-g0123456'}, {'identity': {'tag': 'v1.3.0'}},
             'GitDescribe'),
            ('tag not the version', {}, {'identity': {'tag': 'v9.9.9'}}, 'tag does not match'),
            ('version mismatch', {'version': '1.2.9'}, {}, 'bundle version'),
            ('bundle id mismatch', {}, {'bundle_id': 'com.example.other'}, 'bundle id'),
            ('both commit and tag', {}, {'identity': {'commit': COMMIT, 'tag': 'v1.3.0'}}, 'exactly one'),
            ('no identity', {}, {'identity': {}}, 'exactly one'),
            ('unreadable plist', {'plist': None}, {}, 'unreadable'),
        ]
        for index, (label, build, overrides, needle) in enumerate(cases):
            with self.subTest(label):
                build = dict(build)
                broken = 'plist' in build and build.pop('plist') is None
                app = self.candidate(name=f'Fixture-{index}.app', **build)
                if broken:
                    (app / 'Contents/Info.plist').write_text('not a plist')
                self.assert_refused(self.candidate_entry(app, **overrides), needle)
                self.assertTrue(app.exists())

    def test_unreleased_bundle_that_is_the_installed_app_is_refused(self):
        app = self.candidate()
        link = self.system_apps / 'Fixture.app'
        nested = self.system_apps / 'Utilities'
        nested.mkdir()
        cases = [
            ('LaunchServices names the target', lambda: self.stub('osascript', f'echo "path:{app}"'),
             'system launches'),
            ('LaunchServices names a symlink to the target',
             lambda: (os.symlink(app, link), self.stub('osascript', f'echo "path:{link}"')), 'system launches'),
            ('/Applications symlink to the target', lambda: os.symlink(app, link), 'installed app'),
            ('/Applications/Utilities symlink to the target', lambda: os.symlink(app, nested / 'Fixture.app'),
             'installed app'),
            ('~/Applications symlink to the target',
             lambda: ((self.home / 'Applications').mkdir(), os.symlink(app, self.home / 'Applications/Fixture.app')),
             'installed app'),
            ('LaunchServices lookup fails', lambda: self.stub('osascript', 'echo boom >&2; exit 1'), 'cannot tell'),
            ('LaunchServices answer unreadable', lambda: self.stub('osascript', 'echo maybe'), 'cannot tell'),
        ]
        for label, prepare, needle in cases:
            with self.subTest(label):
                for leftover in (link, nested / 'Fixture.app', self.home / 'Applications/Fixture.app'):
                    if leftover.is_symlink():
                        leftover.unlink()
                self.stub('osascript', 'echo none')
                prepare()
                result = self.assert_refused(self.candidate_entry(app), needle)
                self.assertTrue(app.exists())
                self.assertTrue(self.checks_of(self.receipts()[-1])['not_installed'].startswith('fail'), result.stdout)

    def test_unreleased_bundle_with_a_running_process_is_refused(self):
        app = self.candidate()
        self.processes.append((4242, str(app / 'Contents/MacOS/Fixture')))
        self.assert_refused(self.candidate_entry(app), 'process 4242')
        self.assertEqual(self.checks_of(self.receipts()[-1])['no_process'][:4], 'fail')
        self.assertTrue(app.exists())

    def test_unreleased_bundle_process_list_unavailable_is_refused(self):
        app = self.candidate()

        def broken():
            raise self.module.Refused('cannot list process executables (fixture)')
        with mock.patch.object(self.module, 'process_executables', broken):
            self.assert_refused(self.candidate_entry(app), 'cannot list process executables')
        self.assertTrue(app.exists())

    def test_unreleased_bundle_in_ignored_build(self):
        repo = self.noindex_repo('trial')
        app = self.candidate(store=repo / '.build.noindex/run')
        applied = self.apply_with([self.candidate_entry(app)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(app.exists())
        self.assertTrue(app.parent.is_dir())

    def test_unreleased_bundle_build_limits(self):
        repo = self.noindex_repo('trial')
        parent = repo / '.build.noindex'
        nested = self.candidate(store=parent / 'Outer.APP/Contents')
        self.assert_refused(self.candidate_entry(nested), 'inside another app')
        wrong = self.candidate(store=repo / 'sub/.build.noindex')
        self.assert_refused(self.candidate_entry(wrong), 'top of its Git checkout')
        app = self.candidate(store=parent / 'run')
        (repo / '.gitignore').write_text('*.app/\n')
        self.assert_refused(self.candidate_entry(app), 'must ignore .build.noindex')
        (repo / '.gitignore').write_text('.build.noindex/\n')
        self.fixture_git('-C', repo, 'add', '-f', app / 'Contents/Info.plist')
        self.assert_refused(self.candidate_entry(app), 'Git tracks content')

    def test_unreleased_bundle_outside_the_rollback_store_is_refused(self):
        cases = [
            ('other folder', self.candidate(store='Downloads-old'), 'rollback store'),
            ('store spelled differently', self.candidate(store='VoiceBar-rollback'), 'rollback store'),
            ('inside another app', self.candidate(store=STORE + '/Outer.app/Contents'), 'inside another app'),
        ]
        for label, app, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.candidate_entry(app), needle)
                self.assertEqual(self.checks_of(self.receipts()[-1])['rollback_store'][:4], 'fail')
                self.assertTrue(app.exists())

    def test_unreleased_bundle_keeps_the_user_data_deny_lists(self):
        for index, rel in enumerate(('Contents/Resources/state.sqlite', 'Contents/Resources/prefs.bak',
                                     'Contents/sessions/1.jsonl')):
            with self.subTest(rel):
                app = self.candidate(name=f'Data-{index}.app')
                (app / rel).parent.mkdir(parents=True, exist_ok=True)
                (app / rel).write_text('user data')
                self.assert_refused(self.candidate_entry(app), 'contains')
                self.assertTrue((app / rel).exists())

    def test_unreleased_bundle_refusal_records_every_check(self):
        app = self.candidate(store='Downloads-old')
        self.processes.append((7, str(app / 'Contents/MacOS/Fixture')))
        edited = '- row 7: remove 1.3.0 (01234567), edited'
        self.assert_refused(self.candidate_entry(app, authority_line=edited), 'authority')
        checks = self.checks_of(self.receipts()[-1])
        self.assertEqual({k: v[:4] for k, v in checks.items()}, {
            'authority': 'fail', 'identity': 'pass', 'not_installed': 'pass', 'no_process': 'fail',
            'rollback_store': 'fail'})

    # ------------------------------------------------------------ review round 1 (#1529)
    def after_call(self, name, on_call, action):
        """Wrap module function name; run action right after its on_call-th call in this run returns."""
        real, calls = getattr(self.module, name), []

        def wrapped(*args, **kwargs):
            value = real(*args, **kwargs)
            calls.append(1)
            if len(calls) == on_call:
                action()
            return value
        return mock.patch.object(self.module, name, wrapped)

    def late_changes(self):
        return [
            ('process started', lambda app: self.processes.append((99, str(app / 'Contents/MacOS/Fixture'))),
             'process 99'),
            ('record edited, line kept', lambda app: self.record(lines=(AUTH_LINE, '- row 9: later')),
             'authority record changed since the preview'),
            ('record edited, line gone', lambda app: self.record(lines=('- row 7: keep it',)), 'not in the record'),
        ]

    def assert_late_change_refused(self, slow_check, on_call):
        for index, (label, change, needle) in enumerate(self.late_changes()):
            with self.subTest(label, during=slow_check):
                self.processes[:] = [(1, '/sbin/launchd')]
                app = self.candidate(name=f'Slow-{slow_check}-{index}.app')
                entry = self.candidate_entry(app)
                applied = self.apply_with([entry], patches=[self.after_call(slow_check, on_call, lambda: change(app))])
                self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
                self.assertTrue((app / 'Contents/Info.plist').exists(), 'the bundle was removed')
                self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')
                self.assertIn(needle, self.receipts()[-1]['why'])

    def test_b1_change_during_the_launchservices_lookup_refuses_the_removal(self):
        # Apply's LaunchServices calls: 1 = re-evaluation, 2 = remove_entry's final round (up to 60 s).
        self.assert_late_change_refused('launch_services_app', 2)

    def test_b1_change_during_the_final_tree_walk_refuses_the_removal(self):
        self.assert_late_change_refused('tree_identity', 1)

    def test_b1_late_checks_are_the_last_reads_before_removal(self):
        # The real order inside remove_entry, traced: the record and the process list are read after
        # LaunchServices and the tree walk, and only the root confirmation sits between them and removal.
        trace = []
        names = ('unused', 'check_identity', 'launch_services_app', 'check_store', 'tree_identity',
                 'check_authority', 'check_no_process', 'confirm_root')

        def tracer(name):
            real = getattr(self.module, name)

            def traced(*args, **kwargs):
                trace.append(name)
                return real(*args, **kwargs)
            return mock.patch.object(self.module, name, traced)
        app = self.candidate()
        applied = self.apply_with([self.candidate_entry(app)], patches=[tracer(n) for n in names])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        last_unused = len(trace) - 1 - trace[::-1].index('unused')
        self.assertEqual(trace[last_unused:], [
            'unused', 'check_identity', 'launch_services_app', 'check_store', 'tree_identity',
            'check_authority', 'check_no_process', 'confirm_root'])
        self.assertFalse(app.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'libproc is macOS only')
    def test_b1_real_process_started_during_the_launchservices_lookup_refuses(self):
        # Codex's reproduction, on the real kernel listing: a copy of /bin/sleep starts from inside
        # the bundle while remove_entry waits on LaunchServices. It must still be seen.
        app = self.candidate()
        sleeper = app / 'Contents/MacOS/Fixture'
        sleeper.write_bytes(Path('/bin/sleep').read_bytes())
        subprocess.run(['codesign', '-s', '-', '-f', str(sleeper)], check=True, capture_output=True,
                       env=self.child_env(stubs=False))
        children = []

        def start():
            children.append(subprocess.Popen([str(sleeper), '30'], env=self.child_env(stubs=False)))
        real = self.module._process_executables_from_kernel
        try:
            applied = self.apply_with([self.candidate_entry(app)], patches=[
                mock.patch.object(self.module, 'process_executables', real),
                self.after_call('launch_services_app', 2, start)])
        finally:
            for child in children:
                child.kill()
                child.wait()
        self.assertEqual(len(children), 1, 'the hook never fired')
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertIn(f'process {children[0].pid} runs', self.receipts()[-1]['why'])
        self.assertTrue(sleeper.exists())

    def assert_linked_refused(self, app, needle='installed app'):
        result = self.assert_refused(self.candidate_entry(app), needle)
        self.assertTrue(self.checks_of(self.receipts()[-1])['not_installed'].startswith('fail'), result.stdout)
        self.assertTrue(app.exists())

    def test_b2_installed_app_scan_reaches_every_place_an_app_can_be_linked(self):
        app = self.candidate()
        vendor_real = self.base / 'vendor-real'
        cases = [
            ('two folders deep', lambda: ((self.system_apps / 'Vendor/Tools').mkdir(parents=True),
                                          os.symlink(app, self.system_apps / 'Vendor/Tools/Fixture.app'))),
            ('five folders deep in ~/Applications',
             lambda: ((self.home / 'Applications/a/b/c/d/e').mkdir(parents=True),
                      os.symlink(app, self.home / 'Applications/a/b/c/d/e/Fixture.app'))),
            ('under a symlinked folder', lambda: (vendor_real.mkdir(), os.symlink(app, vendor_real / 'Fixture.app'),
                                                  os.symlink(vendor_real, self.system_apps / 'Vendor'))),
            ('uppercase .APP', lambda: os.symlink(app, self.system_apps / 'Fixture.APP')),
            ('mixed-case .App two deep', lambda: ((self.system_apps / 'Vendor/Tools').mkdir(parents=True),
                                                  os.symlink(app, self.system_apps / 'Vendor/Tools/Fixture.App'))),
        ]
        for label, prepare in cases:
            with self.subTest(label):
                for leftover in (self.system_apps, self.home / 'Applications', vendor_real):
                    if leftover.is_symlink():
                        leftover.unlink()
                    elif leftover.exists():
                        shutil.rmtree(leftover)
                self.system_apps.mkdir()
                prepare()
                self.assert_linked_refused(app)

    def test_b2_symlink_cycles_end_and_the_scan_still_finds_the_app(self):
        app = self.candidate()
        (self.system_apps / 'Vendor/Tools').mkdir(parents=True)
        os.symlink(self.system_apps, self.system_apps / 'Vendor/Tools/back-to-top')
        os.symlink(self.system_apps / 'Vendor', self.system_apps / 'Vendor/self')
        result = self.run_tool([self.candidate_entry(app)])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        os.symlink(app, self.system_apps / 'Vendor/Tools/Fixture.app')
        self.assert_linked_refused(app)

    def test_b2_a_scan_that_hits_its_bounds_refuses(self):
        app = self.candidate()
        (self.system_apps / 'a/b/c/d').mkdir(parents=True)
        with mock.patch.object(self.module, 'MAX_APP_SCAN_DEPTH', 3, create=True):
            self.assert_linked_refused(app, 'folders deep')
        for index in range(5):
            (self.system_apps / f'wide-{index}').mkdir()
        with mock.patch.object(self.module, 'MAX_APP_SCAN_DIRS', 4, create=True):
            self.assert_linked_refused(app, 'more than 4 folders')

    def test_b3_unlistable_folder_in_the_scan_refuses(self):
        app = self.candidate()
        vendor = self.system_apps / 'Vendor'
        vendor.mkdir()
        os.symlink(app, vendor / 'Fixture.app')
        vendor.chmod(0)
        self.addCleanup(vendor.chmod, 0o755)
        self.assert_linked_refused(app, 'cannot list')
        vendor.chmod(0o755)
        self.assert_linked_refused(app)

    def test_b3_candidate_that_cannot_be_read_refuses(self):
        # A link whose target sits behind an unreadable folder: it might be the target, so it refuses.
        app = self.candidate()
        locked = self.base / 'locked'
        (locked / 'inner.app').mkdir(parents=True)
        os.symlink(locked / 'inner.app', self.system_apps / 'Other.app')
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.assert_linked_refused(app, 'cannot tell whether')
        locked.chmod(0o755)
        result = self.run_tool([self.candidate_entry(app)])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_b4_uppercase_enclosing_bundle_is_refused(self):
        for index, outer in enumerate(('Outer.APP', 'Other.App')):
            with self.subTest(outer):
                app = self.candidate(name=f'Fixture-{index}.app', store=f'{STORE}/{outer}/Contents')
                self.assert_refused(self.candidate_entry(app), 'inside another app')
                self.assertTrue(app.exists())

    def entry_with_line(self, app, line, **overrides):
        entry = self.candidate_entry(app, authority_line=line, **overrides)
        self.record(lines=(line,))
        return entry

    def test_n1_ruling_line_must_name_this_bundle(self):
        app = self.candidate()
        tag = {'identity': {'tag': 'v1.3.0'}}
        refused = [
            ('version only', '- row 7: remove the Fixture 1.3.0 candidate', {}),
            # Four-part versions are built at runtime: the publication guard refuses literal dotted quads.
            ('a longer version', '- row 7: Do NOT remove ' + '.'.join('1301') + ' yet', {}),
            ('tag inside a longer tag', '- row 7: Do NOT remove v' + '.'.join('1301') + ' yet', tag),
            ('tag with a suffix', '- row 7: remove v1.3.0-rc1 (1.3.0)', tag),
            ('commit prefix too short', '- row 7: remove 1.3.0 0123456', {}),
            ('commit prefix inside a longer token', '- row 7: remove 1.3.0 x0123456789', {}),
            ('another commit', '- row 7: remove 1.3.0 89abcdef01', {}),
            ('another bundle file name', '- row 7: remove 1.3.0 Fixture-1.3.0-candidate.app.old', {}),
            ('a longer version, letter suffix', '- row 7: Do NOT remove 1.3.0.x yet', {}),
        ]
        for label, line, overrides in refused:
            with self.subTest(label):
                self.assert_refused(self.entry_with_line(app, line, **overrides), 'must name this bundle')
                self.assertTrue(app.exists())
        accepted = [
            ('file name', '- row 7: remove ~/VoiceBar-rollback.noindex/Fixture-1.3.0-candidate.app.', {}),
            ('12-hex commit', '- row 7: remove 1.3.0 (0123456789AB)', {}),
            ('tag ending a sentence', '- row 7: remove the 1.3.0 build at v1.3.0.', tag),
        ]
        for label, line, overrides in accepted:
            with self.subTest(label):
                result = self.run_tool([self.entry_with_line(app, line, **overrides)])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_n2_record_inside_the_target_bundle_is_refused(self):
        app = self.candidate()
        inside = app / 'Contents/Resources/RULINGS.md'
        inside.write_text(AUTH_LINE + '\n')
        self.assert_refused(self.candidate_entry(app, authority_file=str(inside)), 'inside the bundle')
        self.assertTrue(inside.exists())

    # ------------------------------------------------------------ after review round 2 (#1529)
    def test_r2_commit_hex_must_be_a_whole_token(self):
        app = self.candidate()
        other = '76d1e4ba' + COMMIT[8:]
        other_app = self.candidate(name='VoiceBar-other-candidate.app', commit=other)
        refused = [
            ('hex inside an underscored word', app, '- row 7: remove 1.3.0 unrelated_01234567_suffix', {}),
            ('hex starting another file name', app, '- row 7: remove 1.3.0 01234567.app.old', {}),
            ('hex inside another bundle file name', other_app,
             '- row 7: remove 1.3.0 VoiceBar-2.4-00b9d380-before-76d1e4ba.app', {'identity': {'commit': other}}),
        ]
        for label, target, line, overrides in refused:
            with self.subTest(label):
                self.assert_refused(self.entry_with_line(target, line, **overrides), 'must name this bundle')
                self.assertTrue(target.exists())
        with self.subTest('control: first 8 hex as a standalone word'):
            result = self.run_tool([self.entry_with_line(app, '- row 7: remove 1.3.0 built from 01234567 today')])
            self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_r2_record_inside_the_target_through_a_firmlink_spelling_is_refused(self):
        # /private is a firmlink: /System/Volumes/Data/private/... is the same directory under another
        # spelling that realpath keeps, so only an inode comparison sees the record is inside the bundle.
        app = self.candidate()
        inside = app / 'Contents/Resources/RULINGS.md'
        inside.write_text(AUTH_LINE + '\n')
        alias = '/System/Volumes/Data' + str(inside)
        if not (os.path.exists(alias) and os.path.realpath(alias) == alias
                and os.path.samestat(os.stat(alias), os.stat(inside))):
            self.skipTest('no firmlink spelling of the scratch tree on this machine')
        self.assert_refused(self.candidate_entry(app, authority_file=alias), 'inside the bundle')
        self.assertTrue(inside.exists())

    def test_r2_ancestry_is_judged_by_inode_and_fails_closed(self):
        app = self.candidate()
        outside = self.record()
        alias = self.base / 'alias-of-app'
        alias.symlink_to(app)
        info = os.stat(app)
        self.assertTrue(self.module.inside_by_identity(str(alias / 'Contents/Info.plist'), info))
        self.assertTrue(self.module.inside_by_identity(str(app / 'Contents/Resources/models/vad.onnx'), info))
        self.assertFalse(self.module.inside_by_identity(str(outside), info))
        with self.assertRaisesRegex(self.module.Refused, 'cannot tell'):
            self.module.inside_by_identity(str(self.base / 'missing/RULINGS.md'), info)

    def test_n3_secret_deny_list_stays_on_except_build_product_names(self):
        refused = ('.env', '.env.production', 'deploy.pem', 'signing.key', 'id_ed25519', 'cert.p12', 'cert.pfx',
                   'login.keychain-db', 'vault.kdbx', '.netrc', '.npmrc', '.pypirc', 'auth.json', 'db-password.txt')
        for index, name in enumerate(refused):
            with self.subTest(name):
                app = self.candidate(name=f'Deny-{index}.app')
                (app / 'Contents/Resources' / name).write_text('fixture secret')
                self.assert_refused(self.candidate_entry(app), 'contains secret')
                self.assertTrue((app / 'Contents/Resources' / name).exists())
        app = self.candidate(name='BuildProducts.app')
        types_dir = app / 'Contents/Resources/node_modules/@types/x'
        types_dir.mkdir(parents=True)
        for name in ('secret-manager.d.ts', 'credentials.d.ts', 'tokenizer.d.ts', 'js-tokens.js'):
            (types_dir / name).write_text('export {}')
        result = self.run_tool([self.candidate_entry(app)])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_n4_describe_must_be_tag_or_describe_of_the_commit(self):
        refused = [
            ('rev-parse --short fallback', '0123456'),
            ('describe --always, no tag', '0123456789ab'),
            ('describe of another commit', 'v1.2.0-5-gdeadbee'),
            ('another tag', 'v1.2.0'),
        ]
        for index, (label, describe) in enumerate(refused):
            with self.subTest(label):
                app = self.candidate(name=f'Describe-{index}.app', describe=describe)
                self.assert_refused(self.candidate_entry(app), 'cannot tell the build was clean')
                self.assertTrue(app.exists())
        for index, describe in enumerate(('v1.3.0', '1.3.0', 'v1.2.0-5-g0123456', 'v1.2.0-5-g0123456789abcdef')):
            with self.subTest(describe):
                app = self.candidate(name=f'Clean-{index}.app', describe=describe)
                result = self.run_tool([self.candidate_entry(app)])
                self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    @unittest.skipUnless(sys.platform == 'darwin', 'libproc is macOS only')
    def test_real_process_list_refuses_a_bundle_with_a_live_process(self):
        # The real kernel listing, unpatched: a copy of /bin/sleep running from inside the fixture
        # bundle must refuse it, and the bundle must pass once that process has exited.
        app = self.candidate()
        sleeper = app / 'Contents/MacOS/Fixture'
        # A plain byte copy (copy2 would carry the restricted flag), re-signed ad hoc: the kernel
        # kills a platform binary that runs from outside its sealed location.
        sleeper.write_bytes(Path('/bin/sleep').read_bytes())
        subprocess.run(['codesign', '-s', '-', '-f', str(sleeper)], check=True, capture_output=True,
                       env=self.child_env(stubs=False))
        real = self.module._process_executables_from_kernel
        child = subprocess.Popen([str(sleeper), '30'], env=self.child_env(stubs=False))
        try:
            listed = dict(real())
            self.assertEqual(os.path.realpath(listed[child.pid]), str(sleeper))
            with mock.patch.object(self.module, 'process_executables', real):
                with self.assertRaisesRegex(self.module.Refused, f'process {child.pid} runs'):
                    self.module.check_no_process(app)
        finally:
            child.kill()
            child.wait()
        with mock.patch.object(self.module, 'process_executables', real):
            self.module.check_no_process(app)

    # ------------------------------------------------------------ SwiftPM build folders in .build.noindex
    def noindex_repo(self, repository='voicelayer'):
        """A checkout that ignores .build.noindex, as VoiceLayer's .gitignore does."""
        repo = self.home / 'Gits' / repository
        if not repo.exists():
            repo.mkdir(parents=True)
            subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=self.module.git_env())
            (repo / '.gitignore').write_text('.build.noindex/\n')
        return repo

    def swiftpm_folder(self, name='swift', backend='native', repository='voicelayer'):
        """A SwiftPM build folder with the names real builds write, including the index-store records and
        build database that trip the secret, backup and database name lists."""
        folder = self.noindex_repo(repository) / '.build.noindex' / name
        files = {'.lock': '1234', 'workspace-state.json': json.dumps({'object': {'artifacts': [], 'dependencies': []},
                                                                      'version': 7}),
                 'CACHEDIR.TAG': 'Signature: 8a477f597d28d172789f06886806bc55\n'}
        if backend == 'native':
            store = 'arm64-apple-macosx/debug/index/store/v5'
            files.update({'debug.yaml': 'client: {}', 'build.db': 'db', 'index-build/build.db': 'db',
                          'arm64-apple-macosx/debug/VoiceBar': 'binary'})
            products = 'arm64-apple-macosx/debug'
        else:
            store = 'out/v5'
            files.update({'manifest.pif': 'pif', '.buildSystem_debug': 'swiftbuild',
                          'out/Intermediates.noindex/XCBuildData/build.db': 'db',
                          'out/Products/Debug/VoiceBar': 'binary'})
            products = 'out/Products/Debug'
        files.update({f'{store}/records/QL/NSTokenFieldCell.h-3IASAZZYKFOQL': 'record',
                      f'{store}/records/2S/NSURLCredential.h-2XEZB5AUDYJ6K2S': 'record',
                      f'{store}/records/YJ/BackupCore.h-2IYLPQ1WJEJ4HYJ': 'record',
                      f'{store}/units/CKServerChangeToken.o-3HK8W1KW3F3W6': 'unit'})
        for rel, text in files.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(text)
        os.symlink(products, folder / 'debug')
        return folder

    def noindex_evidence(self, name='rel2412-swipes'):
        folder = self.noindex_repo() / '.build.noindex' / name
        folder.mkdir(parents=True)
        (folder / 'swipes.raw.mov').write_bytes(b'video')
        (folder / 'shot.png').write_bytes(b'png')
        return folder

    def test_noindex_swiftpm_build_folder_is_eligible_and_removed_alone(self):
        for backend in ('native', 'swiftbuild'):
            with self.subTest(backend=backend):
                folder = self.swiftpm_folder(f'swift-{backend}', backend)
                evidence = self.noindex_evidence(f'evidence-{backend}')
                applied = self.apply_with([self.entry(folder)])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(folder.exists())
                self.assertTrue((evidence / 'swipes.raw.mov').exists(), 'evidence beside it must stay')
                self.assertTrue(folder.parent.is_dir(), 'the parent must stay')

    def live_product(self, path, *, xcode=False):
        folder = (self.noindex_repo('sample') / 'ddl/0/DerivedData' if xcode
                  else self.swiftpm_folder('sample', 'swiftbuild'))
        self.put_tree(folder, {('Build/' if xcode else 'out/') + path: 'product'})
        self.removed_output(folder)

    def test_live_product_app(self):
        self.live_product('Products/Debug/Sample.app/Contents/Info.plist')

    def test_live_product_picture(self):
        self.live_product('Products/Debug/icon.png')

    def test_live_product_text(self):
        self.live_product('Products/Debug/notes.txt')

    def test_live_product_swift(self):
        self.live_product('Intermediates.noindex/A.build/DerivedSources/GeneratedAssetSymbols.swift')

    def test_live_product_c(self):
        self.live_product('Intermediates.noindex/A.build/x_vers.c')

    def test_live_product_bundle(self):
        self.live_product('Products/Debug/X.bundle/Contents/Resources/a.wav')

    def test_live_product_xcode_app(self):
        self.live_product('Products/Debug/Sample.app/Contents/Info.plist', xcode=True)

    def test_live_product_xcode_swift(self):
        self.live_product('Intermediates.noindex/A.build/DerivedSources/GeneratedAssetSymbols.swift', xcode=True)

    def test_live_product_xcode_text(self):
        self.live_product('Products/Debug/notes.txt', xcode=True)

    def test_live_product_dependency(self):
        folder = self.compiled_folder()
        self.removed_output(folder)
        folder = self.compiled_folder()
        (folder / self.PRODUCTS / 'GlyphTokenTests.d').write_text(r'/My\ Dir/GlyphTokenTests.o : /GlyphTokenTests.swift')
        self.removed_output(folder)

    def test_live_product_graph_digit(self):
        folder = self.noindex_repo('sample') / '.build.noindex'
        self.put_tree(folder, {'run-graph.json': r'{"nodes": {"1": "/\\ 2pc = 0"}, "edges": [["1", "1"]]}'})
        self.removed_output(folder / 'run-graph.json', 'model-graph')

    def archived_output(self, name='run', *, release=False, prefix='worktree-archive'):
        repo = self.noindex_repo('sample')
        folder = self.swiftpm_folder(name, 'swiftbuild', 'sample')
        target = repo / 'docs.local' / prefix / name
        if prefix == 'worktrees-closed':
            target /= 'files'
        target /= '.build.noindex/swift'
        target.parent.mkdir(parents=True)
        folder.rename(target)
        (target / 'manifest.pif').write_text('[{"type":"workspace","contents":{"projects":["P"]}}]')
        (target / 'out/Products/Debug/VoiceBar').write_bytes(b'\xcf\xfa\xed\xfe' + bytes(32))
        for path in (target / 'out/v5').rglob('*'):
            if path.is_file():
                path.write_bytes(b'IDXU' if path.parent.name == 'units' else b'IDXR')
        db = target / 'out/Intermediates.noindex/XCBuildData/build.db'
        db.unlink()
        with contextlib.closing(sqlite3.connect(db)) as conn:
            for table in ('info', 'key_names', 'rule_results'):
                conn.execute(f'CREATE TABLE {table}(id INTEGER)')
        if release:
            for rel in ('workspace-state.json', '.lock', '.buildSystem_debug', 'debug'):
                (target / rel).unlink()
            (target / 'out/Products/Debug').rename(target / 'out/Products/Release')
            (target / 'release').symlink_to('out/Products/Release')
            (target / '.buildSystem_release').write_text('swiftbuild')
        return target

    def removed_output(self, target, kind='build-output'):
        result = self.apply_with([self.entry(target, kind)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(target.exists())

    def test_closed_output_checkout(self):
        target = self.archived_output(prefix='worktrees-closed')
        root = target.parent.parent
        self.fixture_git('init', '-q', root)
        (root / '.gitignore').write_text('.build.noindex/\nDerivedData/\n')
        self.put_tree(root, {'DerivedData/a': 'output',
                             '.build.noindex/run-graph.json': '{"nodes": {"1": "x = 0"}, "edges": [["1", "1"]]}'})
        for path, kind in ((target, 'build-output'), (root / 'DerivedData', 'build-output'),
                           (target.parent / 'run-graph.json', 'model-graph')):
            with self.subTest(path=path):
                reason = 'checkout inside an archive' if kind == 'build-output' else 'REFUSED'
                self.assert_refused(self.entry(path, kind), reason)
        archives = root.parent.parent
        spelled = archives.with_name('Worktrees-Closed')
        archives.rename(spelled)
        self.assert_refused(self.entry(spelled / target.relative_to(archives)), 'checkout inside an archive')

    def test_closed_output_reserved_name(self):
        self.assert_refused(self.entry(self.archived_output('worktrees-closed')), 'REFUSED')

    def test_closed_output_unknown_files(self):
        target = self.archived_output()
        for rel in ('Products/Debug/take.bin', 'Products/Debug/notes', 'Products/Debug/draft.json',
                    'Products/Debug/ideas.csv', 'Products/Debug/page.html', 'Products/Debug/notes.org',
                    'Intermediates.noindex/x.h', 'Products/Debug/Foo.bundle/Contents/Resources/sub/take.json',
                    'Products/Debug/Foo.bundle/Contents/Resources/sub/unit.o'):
            with self.subTest(rel):
                path = target / 'out' / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'RIFF1234WAVEfmt ' if rel.endswith('.bin') else
                                 b'IDXR' if rel.endswith('.o') else b'my plan')
                self.assert_refused(self.entry(target), rel)
                path.unlink()

    def test_closed_output_protected(self):
        target = self.archived_output()
        for rel in ('out/Products/Debug/A.app', 'out/docs.local', 'checkouts/sample'):
            path = target / rel
            path.mkdir(parents=True)
            (path / 'item').write_bytes(b'IDXR')
            self.assert_refused(self.entry(target), rel)
            (path / 'item').unlink()
            path.rmdir()
        for rel in ('.lock', 'out/Products/Debug/tool', 'out/Products/Debug/note.d'):
            path = target / rel
            path.write_text('text')
            self.assert_refused(self.entry(target), rel)
            path.unlink()

    def test_closed_output_build_files(self):
        # The same bytes, basename and directory must each be necessary.
        intermediate = 'out/Intermediates.noindex'
        xc = intermediate + '/XCBuildData'
        hex_id = 'a' * 32
        desc = xc + '/' + hex_id + '.xcbuilddata'
        pre = intermediate + '/ExplicitPrecompiledModules'
        maps = intermediate + '/GeneratedModuleMaps'
        target = intermediate + '/Sample.build/Debug/Core.build'
        obj = target + '/Objects-normal/arm64'
        derived = target + '/DerivedSources'
        cache = 'out/ModuleCache.noindex'
        bucket = cache + '/123ABC456DEF'
        generic = 'out/CompilationCache.noindex/generic'
        prod = 'out/Products/Debug'
        bundle = prod + '/Core.xctest/Contents'
        nested = bundle + '/Resources/Data.bundle/Contents'
        sign = bundle + '/_CodeSignature'
        symbols = prod + '/Core.dSYM/Contents/Resources'
        mach = b'\xcf\xfa\xed\xfe'
        module = b'\xe2\x9c\xa8\x0e'
        xml = b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist'
        digest = hashlib.md5(b'/src/Core.swift\n', usedforsecurity=False).hexdigest()
        db = (self.archived_output() / xc / 'build.db').read_bytes()
        examples = (
            ('.buildSystem_release', b'swiftbuild'),
            ('.lock', b'123'),
            ('CACHEDIR.TAG', b'Signature: 8a477f597d28d172789f06886806bc55\n'),
            ('manifest.pif', b'[{"type":"workspace","contents":{"projects":["P"]}}]'),
            ('workspace-state.json', b'{"version":1,"object":{}}'),
            (xc + '/build.db', db),
            (xc + '/prior-build-descriptions.txt', b'1' * 32),
            (desc + '/manifest.json', b'{"client":{},"targets":{},"nodes":{},"commands":{}}'),
            (desc + '/build-request.json', b'{"buildCommand":{},"configuredTargets":[],"parameters":{}}'),
            (desc + '/task-store.msgpack', b'\xdc\x00\x01\x92\x01\xa1x'),
            (desc + '/target-graph.txt', b'Target dependency graph (2 targets)\n'),
            (desc + '/attachments/' + digest, b'/src/Core.swift\n'),
            (pre + '/Core-123ABC456DEF.d', b'moduledependenciestarget: /sdk/Core.h'),
            (pre + '/Core-123ABC456DEF.scan', b'\x9a\0'),
            (pre + '/Core-123ABC456DEF.dia', b'DIAG'),
            (pre + '/Core-123ABC456DEF.pcm', mach),
            (pre + '/Core-123ABC456DEF.swiftmodule', module),
            (pre + '/modules.timestamp', b''),
            (bucket + '/Core-123ABC456DEF.pcm.timestamp', b'Timestamp file\n'),
            (bucket + '/modules.idx', b'BCGI'),
            (cache + '/Session.modulevalidation', b'123.4: Module build session file for module cache at Path(str: "/out/ModuleCache.noindex")\n'),
            ('out/SDKStatCaches.noindex/macosx1.0-A1-' + hex_id * 2 + '.sdkstatcache', b'STAT'),
            (generic + '/lock', b''),
            (generic + '/v1.1/data.v1.shared', b''),
            (generic + '/v1.1/index.v1', b'S\xbaz\xda\x01\x00\x00\x00'),
            ('out/v5/records/AB/Core.swift-123ABC456DAB', b'IDXR'),
            ('out/v5/units/Core.o-123ABC456DEF', b'IDXU'),
            (maps + '/Core.modulemap', b'module Core {\n'),
            (maps + '/Core-Swift.h', b'// Generated by Apple Swift version 6.0'),
            (target + '/empty-Core.plist', xml),
            (target + '/Core.xcent.der', b'p-\x02\x01\x01\xb0'),
            (target + '/SwiftStdLibToolInputDependencies.dep', b'\0tool'),
            (target + '/Core.hmap', b'pamh'),
            (target + '/Core.DependencyMetadataFileList', b''),
            (derived + '/Entitlements.plist', xml),
            (derived + '/test_entry_point.swift', b'#if canImport(Testing)\n'),
            (derived + '/resource_bundle_accessor.swift', b'import class Foundation.Bundle\n'),
            (obj + '/Core.o', mach),
            (obj + '/Core.o.scan', b'\0'),
            (obj + '/Core.d', b'/out/Core.o : /src/Core.swift'),
            (obj + '/Core.dia', b'DIAG'),
            (obj + '/Core.swiftdeps', b'DEPS'),
            (obj + '/Core.priors', b'DDEP'),
            (obj + '/Core_dependency_info.dat', b'\0ld'),
            (obj + '/Core.LinkFileList', b'/out/Core.o\n'),
            (obj + '/sources-1', b'/src/Core.swift\n'),
            (obj + '/' + hex_id + '-common-args.resp', b'-g -I/sdk'),
            (obj + '/Core.swiftconstvalues', b'[]'),
            (obj + '/Core_const_extract_protocols.json', b'["AppEntity","AppIntent"]'),
            (obj + '/Core-dependencies-1.json', b'[{"moduleName":"A","modulePath":"/sdk/A"}]'),
            (obj + '/supplementaryOutputs-1', b'{"/a.swift":{"object":"/a.o"}}'),
            (obj + '/Core.abi.json', b'{"ABIRoot":{},"ConstValues":[]}'),
            (obj + '/Core.swiftmodule', module),
            (obj + '/Core.swiftdoc', b'\xe2\x9c\xa8\x07'),
            (obj + '/Core.swiftsourceinfo', b'\xf0\x9f\x8f\x8e'),
            (prod + '/Core', mach),
            (prod + '/ExecutableModules/Core.o', mach),
            (prod + '/libCore.a', b'!<arch>\n'),
            (bundle + '/Info.plist', xml),
            (bundle + '/MacOS/Core', mach),
            (sign + '/CodeResources', xml),
            (sign + '/CodeDirectory', b'\xfa\xde\x0c\x02'),
            (sign + '/CodeRequirements', b'\xfa\xde\x0c\x01'),
            (sign + '/CodeSignature', b''),
            (symbols + '/DWARF/Core', mach),
            (symbols + '/Relocations/aarch64/Core.yml', b'---\ntriple: arm64'),
            (nested + '/Info.plist', plistlib.dumps({'CFBundleName': 'Data'})),
            (nested + '/_CodeSignature/CodeResources', xml),
            (nested + '/_CodeSignature/CodeDirectory', b'\xfa\xde\x0c\x02'),
            (nested + '/_CodeSignature/CodeRequirements', b'\xfa\xde\x0c\x01'),
            (nested + '/_CodeSignature/CodeSignature', b''),
        )
        for path, data in examples:
            with self.subTest(path):
                directory, _, _ = path.rpartition('/')
                wrong_name = (directory + '/' if directory else '') + 'unknown.note'
                self.assertTrue(self.module.machine_file(path, data[:64], lambda: data))
                self.assertFalse(self.module.machine_file('other/' + path, data[:64], lambda: data))
                self.assertFalse(self.module.machine_file(wrong_name, data[:64], lambda: data))
                self.assertFalse(self.module.machine_file(path, b'notes', lambda: b'notes'))
                # A second matching rule could hide a bad name behind a content failure.
                self.assertFalse(any(place.fullmatch(directory) and pattern.fullmatch('unknown.note')
                                     for place, pattern, _ in self.module.BUILD_FILES))
        self.assertEqual(len(examples), len(self.module.BUILD_FILES))

    def test_closed_output_bundle_plist(self):
        prod = 'out/Products/Debug/'
        bundle = 'Data.bundle/Contents/Info.plist'
        nested = 'Run.xctest/Contents/Resources/' + bundle
        valid = plistlib.dumps({'CFBundleName': 'Data', 'CFBundleSupportedPlatforms': ['MacOSX'],
                                'DTXcode': 123, 'NSPrincipalClass': False}, fmt=plistlib.FMT_BINARY)
        for path in (prod + bundle, prod + nested):
            self.assertTrue(self.module.machine_file(path, valid[:63], lambda: valid))
            for value in (['Data'], {}, {'CFBundleOther': 'Data'}, {'DTUnknown': 1}, {'CFBundleName': 'x' * 257},
                          {'CFBundleName': 'Data', 'Other': 'unknown'},
                          {'CFBundleName': {}}, {'CFBundleName': b'data'}, {'CFBundleName': [1]},
                          {'CFBundleName': ['x' * 257]}):
                with self.subTest(path, value=value):
                    data = plistlib.dumps(value)
                    self.assertFalse(self.module.machine_file(path, data[:63], lambda: data))
        for path in (prod + 'Other.bundle/Contents/Resources/' + bundle,
                     prod + 'Run.xctest/Contents/Resources/sub/' + bundle,
                     prod + 'Run.xctest/Contents/Resources/' + nested):
            self.assertFalse(self.module.machine_file(path, valid[:63], lambda: valid))

    def test_closed_output_nested_bundle(self):
        repo = self.noindex_repo('sample')
        (repo / 'fixture.wav').write_bytes(b'audio')
        self.fixture_git('-C', repo, 'add', 'fixture.wav')
        self.fixture_git('-C', repo, '-c', 'user.name=Test', '-c', 'user.email=t@example.org', 'commit', '-qm', 'data')
        target = self.archived_output()
        bundle = target / 'out/Products/Debug/Run.xctest/Contents/Resources/Data.bundle/Contents'
        (bundle / 'Resources').mkdir(parents=True)
        resource = bundle / 'Resources/fixture.wav'
        resource.write_bytes(b'audiX')
        self.assert_refused(self.entry(target), 'fixture.wav')
        resource.write_bytes(b'audio')
        (bundle / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'org.example.Data'}))
        self.removed_output(target)

    def test_closed_output_format_twins(self):
        obj = self.PRODUCTS
        desc = 'out/Intermediates.noindex/XCBuildData/' + 'a' * 32 + '.xcbuilddata'
        for path, data in (
            (desc + '/attachments/' + 'b' * 32, b'/src/Core.swift\n'),
            (desc + '/manifest.json', b'{"client":{},"targets":{},"nodes":{}}'),
            (desc + '/task-store.msgpack', b'plain text'),
            (obj + '/Core.SwiftFileList', b'/src/Core.swift\nnotes\n'),
            (obj + '/' + 'a' * 32 + '-common-args.resp', b'-g\nnotes'),
            (obj + '/Core.swiftconstvalues', b'["notes"]'),
            (obj + '/Core.d', b'/out/Core.o : /src/Other.swift'),
            (obj + '/Core.o.scan', b'GIF89a\x00'),
            (obj + '/Core.o.scan', b'\x89PNG\r\n'),
            ('out/Intermediates.noindex/ExplicitPrecompiledModules/Core-123ABC456DEF.d',
             b'moduledependenciestarget: /sdk/Core.h notes'),
        ):
            with self.subTest(path):
                self.assertFalse(self.module.machine_file(path, data[:64], lambda: data))

    def test_closed_output_binary_preview(self):
        target = self.archived_output()
        intermediate = 'out/Intermediates.noindex/'
        desc = intermediate + 'XCBuildData/' + 'a' * 32 + '.xcbuilddata/'
        note = plistlib.dumps({'note': 'only in this archive'}, fmt=plistlib.FMT_BINARY)
        for rel in (desc + 'task-store.msgpack', desc + 'description.msgpack',
                    intermediate + 'ExplicitPrecompiledModules/Core-123ABC456DEF.scan', self.PRODUCTS + '/Core.o.scan'):
            with self.subTest(rel):
                path = target / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(note)
                self.assert_refused(self.entry(target), rel)
                self.assertEqual(path.read_bytes(), note)
                path.unlink()

    def test_closed_output_binary_messagepack(self):
        desc = 'out/Intermediates.noindex/XCBuildData/' + 'a' * 32 + '.xcbuilddata/'
        record = b'\x92\x81\xa1x\xc4\x02\x00\xff\x93\xc0\xc3\xd1\x00\x01'
        for name in ('task-store.msgpack', 'description.msgpack'):
            def matches(data):
                return self.module.machine_file(desc + name, data[:63], lambda: data)

            for array in (b'\x91', b'\xdc\0\1', b'\xdd\0\0\0\1'):
                with self.subTest(name, array=array):
                    data = array + record
                    self.assertTrue(matches(data))
                    for end in range(len(data)):
                        self.assertFalse(matches(data[:end]), end)
                    self.assertEqual(matches(data + b'\x00'), name == 'task-store.msgpack')
                    self.assertFalse(matches(data + b'\xc1'))
            for data in (b'\xc0', b'\x80', b'\x81\x01\x02', b'\xc4\x01\x00', b'\xdb\0\0\0\1x',
                         b'\x90', b'\xdc\0\0', b'\xdd\0\0\0\0', b'\x91\xc1', b'\x91\xd9\1\xff',
                         b'\x91\xa1\xff', b'\x91\xde\0\1\x01', b'\x91\xc7\x01\x00', b'\x91\xd4\x00',
                         b'\x91\xdb\xff\xff\xff\xff', b'\xdd\xff\xff\xff\xff'):
                with self.subTest(name, data=data):
                    self.assertFalse(matches(data))
            self.assertTrue(matches(b'\x94\xd9\x01x\xde\0\1\xc2\xc3\xc7\x01\x00x\xd4\x00x'))
            self.assertTrue(matches(b'\x93\xca' + bytes(4) + b'\xcb' + bytes(8) + b'\xcf' + bytes(8)))

    def test_closed_output_binary_task_stream(self):
        target = self.archived_output()
        desc = target / 'out/Intermediates.noindex/XCBuildData' / ('a' * 32 + '.xcbuilddata')
        desc.mkdir()
        store = desc / 'task-store.msgpack'
        description = desc / 'description.msgpack'
        first = b'\xdc\0\1\x92\x01\xa1x'
        stream = first + b'\x81\xa1k\x92\xc0\xc3' + b'\xc4\x02\0\xff' + b'\x01'
        description.write_bytes(first)
        for tail in (b'\xc1', b'\xc4\x02x', b'\x92\x01', b'\xde\0\1\xa1k', b'\xd9\x01\xff'):
            with self.subTest(tail=tail):
                store.write_bytes(stream + tail)
                self.assert_refused(self.entry(target), store.name)
        store.write_bytes(stream)
        description.write_bytes(stream)
        self.assert_refused(self.entry(target), description.name)
        description.write_bytes(first)
        self.removed_output(target)

    def test_closed_output_binary_scans(self):
        for path in ('out/Intermediates.noindex/ExplicitPrecompiledModules/Core-123ABC456DEF.scan',
                     self.PRODUCTS + '/Core.o.scan'):
            for header in (b'bplist00', b'PK\3\4', b'!<arch>\n', b'Rar!\x1a\x07', b'7z\xbc\xaf\x27\x1c',
                           bytes(257) + b'ustar', b'070701', b'\x1f\x8b', b'BZh', b'\xfd7zXZ\0', b'\x28\xb5\x2f\xfd',
                           b'\x50\x2a\x4d\x18', b'\x04\x22\x4d\x18', b'\x89PNG', b'GIF89a', b'RIFF', b'ID3',
                           b'OggS', b'MThd', b'.snd', b'SQLite format 3', b'\x37\x7f\x06\x82', bytes(8) + b'DUCK',
                           b'PAR1', b'PARE', b'\x93NUMPY', b'\x80\x02', b'\x80\x04', b'\x80\x05', b'\x80\x06',
                           b'wOFF', b'wOF2', b'\0\1\0\0', b'true', b'typ1', b'ttcf', b'OTTO', b'\0asm',
                           bytes(12) + b'\x62\x31\x05\0', b'\x89HDF\r\n\x1a\n'):
                with self.subTest(path, header=header):
                    data = header + b'\0payload'
                    self.assertFalse(self.module.machine_file(path, data[:63], lambda: data))

    def test_closed_output_module_files(self):
        target = self.archived_output()
        folder = target / 'out/Intermediates.noindex/ExplicitPrecompiledModules'
        folder.mkdir()
        (folder / 'modules.timestamp').touch()
        (folder / 'Core-123ABC456DEF.d').write_text('moduledependenciestarget: /sdk/Core.h\n')
        scan = folder / 'Base-123ABC456DEF.scan'
        for data in (b'notes', b'RIFF\0\0\0\0WAVE', b'\0\0\0\x18ftypmp42', b'\xff\xd8\xff'):
            scan.write_bytes(data)
            self.assert_refused(self.entry(target), 'Base-123ABC456DEF.scan')
        scan.write_bytes(b'\x9a\x92\0')
        self.removed_output(target)

    def test_closed_output_cache(self):
        target = self.archived_output()
        folder = target / 'out/CompilationCache.noindex/generic'
        (folder / 'v1.1').mkdir(parents=True)
        for rel in ('lock', 'v1.1/data.v1.shared', 'v1.1/data.v1'):
            path = folder / rel
            path.write_bytes(b'foreign')
            self.assert_refused(self.entry(target), rel)
            path.write_bytes(b'S\xbaz\xda\x01\x00\x00\x00' if rel.endswith('.v1') else b'')
        self.removed_output(target)

    def test_closed_output_scan(self):
        target = self.archived_output()
        path = target / 'out/Products/Debug/extra'
        path.write_bytes(b'\xcf\xfa\xed\xfe\n' + self.KEY_PEM)
        self.assert_refused(self.entry(target), 'PEM private key')

    def test_closed_output_archived_dependency(self):
        target = self.archived_output()
        rel = self.PRODUCTS + '/Unit.d'
        self.put_tree(target, {rel: 'note'})
        self.assert_refused(self.entry(target), rel)
        (target / rel).write_text('/out/Unit.o : /src/Unit.swift\n')
        for wrong in ('out/Products/Debug/Unit.d', self.PRODUCTS + '/Unit.h'):
            (target / wrong).write_bytes((target / rel).read_bytes())
            self.assert_refused(self.entry(target), wrong)
            (target / wrong).unlink()
        self.removed_output(target)

    def test_closed_output_database(self):
        target = self.archived_output()
        db = target / 'out/Intermediates.noindex/XCBuildData/build.db'
        other = target / 'out/other/Intermediates.noindex/XCBuildData/build.db'
        other.parent.mkdir(parents=True)
        other.write_bytes(db.read_bytes())
        self.assert_refused(self.entry(target), 'out/other/')
        other.unlink()
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute('CREATE TABLE notes(id INTEGER)')
        self.assert_refused(self.entry(target), 'build.db')

    def test_closed_output_archived_derived(self):
        target = self.archived_output().parent.parent / 'DerivedData'
        self.put_tree(target, {'Build/Products/Debug/notes': 'text'})
        (self.noindex_repo('sample') / '.gitignore').write_text('DerivedData/\n')
        self.assert_refused(self.entry(target), 'Build/Products/Debug/notes')
        (target / 'Build/Products/Debug/notes').write_bytes(b'\xcf\xfa\xed\xfe')
        self.removed_output(target)

    def test_closed_output_history(self):
        repo = self.noindex_repo('sample')

        def git(*args):
            self.fixture_git('-C', repo, '-c', 'user.name=Test', '-c', 'user.email=t@example.org', *args)

        target = self.archived_output()
        path = target / 'out/Products/Debug/X.bundle/Contents/Resources/sub/test.wav'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'old')
        for content in (b'old', b'new'):
            (repo / 'test.wav').write_bytes(content)
            git('add', 'test.wav')
            git('commit', '-qm', 'fixture')
        self.assertEqual(self.verdicts(self.run_tool([self.entry(target)])), ['ELIGIBLE'])
        git('checkout', '-qb', 'other')
        (repo / 'test.wav').write_bytes(b'local')
        git('commit', '-qam', 'other')
        git('checkout', '-q', '-')
        path.write_bytes(b'local')
        self.assert_refused(self.entry(target), 'test.wav')
        git('tag', 'sample', 'other')
        path.rename(path.with_name('different.wav'))
        self.assert_refused(self.entry(target), 'different.wav')
        path.with_name('different.wav').rename(path)
        self.assertEqual(self.verdicts(self.run_tool([self.entry(target)])), ['ELIGIBLE'])
        git('tag', '-d', 'sample')
        git('update-ref', 'refs/stash', 'other')
        git('branch', '-D', 'other')
        self.assert_refused(self.entry(target), 'test.wav')
        oid = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'refs/stash'],
                                      env=self.module.git_env()).decode().strip()
        git('update-ref', '-d', 'refs/stash')
        self.assert_refused(self.entry(target), 'test.wav')
        git('update-ref', 'refs/remotes/example/sample', oid)
        self.removed_output(target)

    def test_closed_output_history_needs_real_parents(self):
        repo = self.noindex_repo('sample')

        def git(*args):
            return subprocess.check_output(['git', '-C', repo, '-c', 'user.name=Test', '-c', 'user.email=t@example.org',
                                            *args], env=self.module.git_env()).decode().strip()

        target = self.archived_output()
        path = target / 'out/Products/Debug/X.bundle/Contents/Resources/test.wav'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'local')
        git('commit', '-q', '--allow-empty', '-m', 'first')
        git('checkout', '-qb', 'other')
        (repo / 'test.wav').write_bytes(b'local')
        git('add', 'test.wav')
        git('commit', '-qm', 'other')
        other = git('rev-parse', 'HEAD')
        git('checkout', '-q', '-')
        git('commit', '-q', '--allow-empty', '-m', 'second')
        head = git('rev-parse', 'HEAD')
        git('config', 'advice.graftFileDeprecated', 'false')
        grafts = repo / '.git/info/grafts'
        grafts.parent.mkdir(exist_ok=True)
        with self.subTest('graft'):
            grafts.write_text(f'{head} {other}\n')
            self.assertIn('test.wav', git('log', '--name-only', '--format=', 'HEAD'))
            self.assert_refused(self.entry(target), 'test.wav')
        grafts.unlink()
        with self.subTest('replacement'):
            git('replace', head, other)
            self.assertIn('test.wav', git('log', '--name-only', '--format=', 'HEAD'))
            self.assert_refused(self.entry(target), 'test.wav')
        git('replace', '-d', head)
        git('update-ref', 'refs/remotes/example/sample', other)
        self.removed_output(target)

    def test_closed_output_opaque_formats(self):
        for data in (b'SQLite format 3\0' + bytes(84), b'PK\3\4' + bytes(20), b'%PDF-1.7\n\xff\0', b'plain text'):
            with self.subTest(data=data[:8]):
                self.assertFalse(self.module.opaque('task-store.msgpack', data))
        self.assertTrue(self.module.opaque('task-store.msgpack', b'\x93\0\xff'))

    def test_closed_output_history_link(self):
        repo = self.noindex_repo('sample')
        (repo / 'fixture.wav').symlink_to('audio')
        self.fixture_git('-C', repo, 'add', 'fixture.wav')
        self.fixture_git('-C', repo, '-c', 'user.name=Test', '-c', 'user.email=t@example.org', 'commit', '-qm', 'link')
        target = self.archived_output()
        self.put_tree(target, {'out/Products/Debug/fixture.wav': 'audio'})
        self.assert_refused(self.entry(target), 'fixture.wav')

    def test_closed_output_progress(self):
        result = self.run_tool([self.entry(self.archived_output(str(i))) for i in range(2)])
        self.assertEqual(result.stderr.splitlines(), ['Checking entry 1/2', 'Checking entry 2/2'])

    def test_closed_output_swift(self):
        self.removed_output(self.archived_output(prefix='worktrees-closed'))

    def test_closed_output_release(self):
        self.removed_output(self.archived_output(release=True))

    def test_closed_output_twins(self):
        for index, rel in enumerate(('other', 'out/.env', 'out/private.key', 'out/data.db', 'out/docs.local/a',
                                     'out/notes.md', 'out/A.app/file', 'out/clip.mov', 'out/photo.jpg',
                                     'out/source.swift', 'out/Products/Debug/test.wav', 'out/.git/config')):
            with self.subTest(rel):
                target = self.archived_output(str(index))
                self.put_tree(target, {rel: 'foreign'})
                self.assert_refused(self.entry(target), 'REFUSED')
        target = self.archived_output('tracked')
        repo = self.noindex_repo('sample')
        self.fixture_git('-C', repo, 'add', '-f', target / 'manifest.pif')
        self.assert_refused(self.entry(target), 'REFUSED')
        nested = self.archived_output('outer/docs.local/worktree-archive/inner')
        self.assert_refused(self.entry(nested), 'REFUSED')
        linked = self.archived_output('link')
        linked.parent.rename(linked.parent.with_name('real'))
        linked.parent.symlink_to('real')
        self.assert_refused(self.entry(linked), 'symlink')
        (repo / '.gitignore').write_text('')
        self.assert_refused(self.entry(self.archived_output('visible')), 'REFUSED')

    def test_closed_output_release_twins(self):
        for idx, (rel, text) in enumerate((('CACHEDIR.TAG', 'Signature: invalid'), ('manifest.pif', '[]'),
                                           ('.buildSystem_release', 'swiftbuilX'), ('workspace-state.json', '{}'),
                                           ('out/Intermediates.noindex/XCBuildData/build.db', None),
                                           ('release', None))):
            with self.subTest(rel):
                target = self.archived_output(str(idx), release=True)
                if text is None:
                    (target / rel).unlink()
                else:
                    (target / rel).write_text(text)
                self.assert_refused(self.entry(target), 'REFUSED')

    def test_closed_output_resource(self):
        repo = self.noindex_repo('sample')
        (repo / 'fixture.wav').write_bytes(b'audio')
        self.fixture_git('-C', repo, 'add', 'fixture.wav')
        self.fixture_git('-C', repo, '-c', 'user.name=Test', '-c', 'user.email=t@example.org', 'commit', '-qm', 'data')
        target = self.archived_output()
        resource = 'out/Products/Debug/Test.bundle/Contents/Resources/fixture.wav'
        self.put_tree(target, {resource: 'audiX'})
        self.assert_refused(self.entry(target), 'REFUSED')
        (target / resource).write_bytes(b'audio')
        nested = resource.replace('Debug/', 'Debug/Run.xctest/Contents/Resources/')
        self.put_tree(target, {nested: 'audio'})
        self.removed_output(target)

    def test_closed_output_archive_content(self):
        target = self.archived_output()
        (target / 'out/Products/Debug/unit.o').write_bytes(b'\xcf\xfa\xed\xfe')
        for rel in ('out/extra', 'out/foreign/Intermediates.noindex/XCBuildData/build.db', 'out/Products/Debug/memo.txt',
                    'out/Products/Debug/new.swift', 'out/Products/Debug/data.json'):
            path = target / rel
            self.put_tree(target, {rel: self.KEY_PEM if rel.endswith('.json') else 'foreign'})
            self.assert_refused(self.entry(target), 'REFUSED')
            path.unlink()
        link = target / 'out/Products/Debug/link'
        link.symlink_to('missing')
        self.assert_refused(self.entry(target), 'REFUSED')
        link.unlink()
        self.removed_output(target)

    def test_closed_output_layout(self):
        for idx, root in enumerate(('other', 'worktrees-closed')):
            target = self.archived_output(str(idx), prefix=root)
            if idx == 1:
                wrong = target.parent.parent.rename(target.parent.parent.with_name('wrong'))
                target = wrong / '.build.noindex/swift'
            self.assert_refused(self.entry(target), 'REFUSED')

    def test_closed_output_graph_twins(self):
        target = self.archived_output().parent / 'run-graph.json'
        target.write_text('{"nodes": {"1": "x = 0"}, "edges": [["1", "1"]]}')
        repo = self.noindex_repo('sample')
        (repo / '.gitignore').write_text('')
        self.assert_refused(self.entry(target, 'model-graph'), 'REFUSED')
        self.fixture_git('-C', repo, 'add', '-f', target)
        (repo / '.gitignore').write_text('.build.noindex/\n')
        self.assert_refused(self.entry(target, 'model-graph'), 'REFUSED')

    def test_closed_output_xcode(self):
        folder = self.noindex_repo('sample') / 'DerivedData'
        db = 'Build/Intermediates.noindex/XCBuildData/build.db'
        self.put_tree(folder, {db + ending: 'db' for ending in ('', '-wal', '-shm', '-journal')})
        for rel in ('extra.db', 'Build/XCBuildData/build.db', db + '-other'):
            self.put_tree(folder, {rel: 'foreign'})
            self.assert_refused(self.entry(folder), 'database')
            (folder / rel).unlink()
        self.removed_output(folder)

    def test_closed_output_swift_journal(self):
        folder = self.swiftpm_folder('sample', 'swiftbuild')
        self.put_tree(folder, {'out/Intermediates.noindex/XCBuildData/build.db-journal': 'db'})
        self.removed_output(folder)

    def test_closed_output_graph(self):
        target = self.archived_output(prefix='worktrees-closed').parent / 'check'
        target.mkdir()
        graph = '{"nodes": {"1": "count = 0", "2": "count = 1"}, "edges": [["1", "2"]]}'
        self.put_tree(target, {'run-states.json': graph, 'bad-graph.json': graph.replace(' = ', ' : '),
                               'run-graph.json': graph})
        for rel in ('run-states.json', 'bad-graph.json'):
            self.assert_refused(self.entry(target / rel, 'model-graph'), 'REFUSED')
        self.removed_output(target / 'run-graph.json', 'model-graph')

    def test_closed_output_dot(self):
        target = self.noindex_repo('sample') / '.build.noindex'
        graph = ('strict digraph DiskGraph {\nnode [shape=box,style=rounded]\nnodesep=0.35;\n'
                 'subgraph cluster_graph {\ncolor="white";\n1 [label="count = 0",style = filled]\n}\n}')
        self.put_tree(target, {'run.dot': graph})
        self.removed_output(target / 'run.dot', 'model-graph')

    def test_closed_output_dependency(self):
        folder = self.swiftpm_folder('sample', 'swiftbuild')
        rel = self.PRODUCTS + '/OldToken.d'
        for text in ('note', '/out/OldToken.o : /src/Other.swift\n', '/out/Other.o : /src/OldToken.swift\n',
                     '/out/OldToken.o : /src/OldToken.swift\nnote'):
            self.put_tree(folder, {rel: text})
            self.assert_refused(self.entry(folder), 'secret')
        (folder / rel).write_text('/out/OldToken.o : /src/OldToken.swift /sdk/Core.swiftmodule\n')
        self.removed_output(folder)

    def test_closed_output_dependency_twins(self):
        folder = self.swiftpm_folder('sample', 'swiftbuild')
        for rel in ('out/OldToken.d', self.PRODUCTS + '/OldSecret.d', self.PRODUCTS + '/OldToken.d'):
            stem = Path(rel).stem
            data = f'/out/{stem}.o : /src/{stem}.swift\n'
            self.put_tree(folder, {rel: data if rel != self.PRODUCTS + '/OldToken.d' else 'note'})
            self.assert_refused(self.entry(folder), 'secret')
            (folder / rel).unlink()

    def test_noindex_mixed_parent_refuses_naming_evidence_and_models(self):
        self.swiftpm_folder('voicebar-release')
        self.noindex_evidence('rel2412-swipes')
        parent = self.noindex_repo() / '.build.noindex'
        (parent / 'stills1').mkdir()
        (parent / 'models').mkdir()
        (parent / 'models' / 'ggml-base.bin').write_bytes(b'weights')
        (parent / 'silero.mlmodelc').mkdir()
        (parent / '558b.log').write_text('log')
        result = self.assert_refused(self.entry(parent), 'mixed build parent and never goes as one row')
        for needle in ('5 entries not proven SwiftPM build output', 'rel2412-swipes', 'stills1', '558b.log',
                       '2 model files: models/ggml-base.bin, silero.mlmodelc',
                       'its own build-output row: voicebar-release'):
            self.assertIn(needle, result.stdout)
        self.assertTrue((parent / 'voicebar-release').exists())

    def test_noindex_pure_parent_still_refuses_as_one_row(self):
        self.swiftpm_folder('swift')
        parent = self.noindex_repo() / '.build.noindex'
        result = self.assert_refused(self.entry(parent), 'its own build-output row: swift')
        self.assertNotIn('not proven', result.stdout)

    def test_noindex_folder_refusals(self):
        def evidence_only():
            return self.noindex_evidence('e1-evidence')

        def evidence_inside():
            folder = self.swiftpm_folder('vl2417-w1')
            (folder / 'install-m4.log').write_text('qa log')
            (folder / 'VoiceBar-candidate.app').mkdir()
            return folder

        def tracked():
            folder = self.swiftpm_folder('rc24xx')
            subprocess.run(['git', '-C', str(folder.parents[1]), 'add', '-f', '.build.noindex/rc24xx/debug.yaml'],
                           check=True, env=self.module.git_env())
            return folder

        def symlinked():
            real = self.swiftpm_folder('real-build', repository='elsewhere')
            link = self.noindex_repo() / '.build.noindex' / 'h-r5-link'
            link.parent.mkdir(exist_ok=True)
            os.symlink(real, link)
            return link

        def not_ignored():
            folder = self.swiftpm_folder('swift', repository='unignored')
            (folder.parents[1] / '.gitignore').write_text('')
            return folder

        def not_checkout_top():
            folder = self.home / 'Gits' / 'voicelayer' / 'flow-bar' / '.build.noindex' / 'swift'
            self.noindex_repo()
            folder.parent.mkdir(parents=True)
            shutil.copytree(self.swiftpm_folder('donor', repository='donor'), folder, symlinks=True)
            return folder

        def model_inside():
            folder = self.swiftpm_folder('rel2414-stage-a')
            (folder / 'arm64-apple-macosx/debug/silero_vad.onnx').write_bytes(b'model')
            return folder

        def secret_inside():
            folder = self.swiftpm_folder('s1')
            (folder / 'arm64-apple-macosx/debug/.env').write_text('KEY=1')
            return folder

        def unshaped_record():
            folder = self.swiftpm_folder('s2')
            (folder / 'arm64-apple-macosx/debug/index/store/v5/records/QL/token.txt').write_text('x')
            return folder

        def wrong_bucket():
            folder = self.swiftpm_folder('s3')
            (folder / 'arm64-apple-macosx/debug/index/store/v5/records/QL/Secret.h-3IASAZZYKFOAB').write_text('x')
            return folder

        def database_elsewhere():
            folder = self.swiftpm_folder('s4')
            (folder / 'arm64-apple-macosx/debug/build.db').write_text('db')
            return folder

        def no_state():
            folder = self.swiftpm_folder('s5')
            (folder / 'workspace-state.json').unlink()
            return folder

        def bad_state():
            folder = self.swiftpm_folder('s6')
            (folder / 'workspace-state.json').write_text('[]')
            return folder

        def no_plan():
            folder = self.swiftpm_folder('s7')
            (folder / 'debug').unlink()
            (folder / 'debug.yaml').unlink()
            shutil.rmtree(folder / 'arm64-apple-macosx')
            return folder

        def state_without_object():
            folder = self.swiftpm_folder('s9')
            (folder / 'workspace-state.json').write_text(json.dumps({'object': [], 'version': 7}))
            return folder

        def odd_link():
            folder = self.swiftpm_folder('s8')
            os.symlink('/', folder / 'artifacts')
            return folder

        cases = [
            ('evidence-only folder', evidence_only, 'holds 2 entries SwiftPM does not write: shot.png, swipes.raw.mov'),
            ('evidence inside a build folder', evidence_inside,
             'holds 2 entries SwiftPM does not write: VoiceBar-candidate.app, install-m4.log'),
            ('a tracked file', tracked, 'Git tracks files in this folder'),
            ('a symlinked folder', symlinked, 'symlink'),
            ('not ignored', not_ignored, 'holds files Git does not ignore'),
            ('not at the checkout top', not_checkout_top, 'is not at the top of a Git checkout'),
            ('a model file', model_inside, 'contains model (arm64-apple-macosx/debug/silero_vad.onnx)'),
            ('a secret file', secret_inside, 'contains secret (arm64-apple-macosx/debug/.env)'),
            ('a file in the records folder without the record shape', unshaped_record, 'contains secret'),
            ('a record outside its hash bucket', wrong_bucket, 'contains secret'),
            ('a build database where SwiftPM does not write one', database_elsewhere,
             'contains database (arm64-apple-macosx/debug/build.db)'),
            ('no workspace state', no_state, 'has no workspace-state.json file'),
            ('workspace state that is not SwiftPM', bad_state, 'is not SwiftPM workspace state'),
            ('workspace state whose object is not an object', state_without_object, 'is not SwiftPM workspace state'),
            ('no build plan', no_plan, 'has no build plan'),
            ('a symlink SwiftPM does not write', odd_link,
             'of a type SwiftPM does not write there: artifacts (a symlink, SwiftPM writes a directory)'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(make()), needle)

    def test_noindex_triple_names_are_exact_swiftpm_spellings(self):
        # Codex round 1, finding 1: a suffixed triple (.app, -release.zip) counted as SwiftPM output.
        def app_triple_alone():
            folder = self.noindex_repo() / '.build.noindex' / 'w1-shots'
            (folder / 'arm64-apple-macosx.app').mkdir(parents=True)
            (folder / 'arm64-apple-macosx.app' / 'shot.png').write_bytes(b'png')
            (folder / 'workspace-state.json').write_text(json.dumps({'version': 7, 'object': {}}))
            return folder

        def zip_beside_valid():
            folder = self.swiftpm_folder('t2')
            (folder / 'arm64-apple-macosx-release.zip').write_bytes(b'zip')
            return folder

        def triple_as_file():
            folder = self.swiftpm_folder('t3', 'swiftbuild')
            (folder / 'arm64-apple-macosx').write_bytes(b'not a folder')
            return folder

        def linux_triple():
            folder = self.swiftpm_folder('t4')
            (folder / 'x86_64-unknown-linux-gnu' / 'debug').mkdir(parents=True)
            return folder

        def evidence_in_triple():
            folder = self.swiftpm_folder('t5')
            (folder / 'arm64-apple-macosx' / 'shot.png').write_bytes(b'png')
            return folder

        def empty_triple_is_no_products():
            folder = self.noindex_repo() / '.build.noindex' / 't6'
            (folder / 'arm64-apple-macosx').mkdir(parents=True)
            (folder / 'workspace-state.json').write_text(json.dumps({'version': 7, 'object': {}}))
            return folder

        cases = [
            ('.app triple and no plan', app_triple_alone,
             'holds 1 entry SwiftPM does not write: arm64-apple-macosx.app'),
            ('-release.zip beside a valid build', zip_beside_valid,
             'holds 1 entry SwiftPM does not write: arm64-apple-macosx-release.zip'),
            ('a triple-named regular file', triple_as_file,
             'arm64-apple-macosx (a file, SwiftPM writes a directory)'),
            ('a triple not on the Mac list', linux_triple, 'SwiftPM does not write: x86_64-unknown-linux-gnu'),
            ('a file in the triple folder', evidence_in_triple,
             'SwiftPM does not write: arm64-apple-macosx/shot.png'),
            ('a triple folder without a configuration folder', empty_triple_is_no_products, 'has no build plan'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(make()), needle)

    def test_noindex_fixed_names_need_their_entry_type(self):
        # Codex round 1, finding 2: a folder named for a SwiftPM file carried arbitrary files through the layout.
        def yaml_folder():
            folder = self.swiftpm_folder('y1', 'swiftbuild')
            (folder / 'debug.yaml').mkdir()
            (folder / 'debug.yaml' / 'shot.png').write_bytes(b'png')
            return folder

        def config_folder_at_top():
            folder = self.swiftpm_folder('y2', 'swiftbuild')
            (folder / 'release').mkdir()
            (folder / 'release' / 'capture.mov').write_bytes(b'video')
            return folder

        def out_as_file():
            folder = self.swiftpm_folder('y3')
            (folder / 'out').write_text('not a folder')
            return folder

        def config_link_in_triple():
            folder = self.swiftpm_folder('y4')
            os.symlink('/', folder / 'arm64-apple-macosx' / 'release')
            return folder

        cases = [
            ('debug.yaml as a folder', yaml_folder, 'debug.yaml (a directory, SwiftPM writes a file)'),
            ('release as a folder at the top', config_folder_at_top, 'release (a directory, SwiftPM writes a symlink)'),
            ('out as a file', out_as_file, 'out (a file, SwiftPM writes a directory)'),
            ('a configuration symlink inside the triple', config_link_in_triple,
             'arm64-apple-macosx/release (a symlink, SwiftPM writes a directory)'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(make()), needle)

    def test_noindex_real_shaped_triple_with_debug_passes(self):
        # Near miss: products alone (no debug.yaml), in the triple and configuration names SwiftPM really writes.
        folder = self.noindex_repo() / '.build.noindex' / 'products-only'
        (folder / 'arm64-apple-macosx' / 'debug').mkdir(parents=True)
        (folder / 'arm64-apple-macosx' / 'debug' / 'VoiceBar').write_bytes(b'binary')
        (folder / 'arm64-apple-macosx' / '.DS_Store').write_bytes(b'finder')
        (folder / 'workspace-state.json').write_text(json.dumps({'version': 7, 'object': {}}))
        os.symlink('arm64-apple-macosx/debug', folder / 'debug')
        result = self.run_tool([self.entry(folder)])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)

    def test_noindex_nested_swiftpm_removed_alone(self):
        for path, backend in (('run/x/build', 'native'), ('import/run/new/build', 'swiftbuild')):
            with self.subTest(path):
                folder = self.swiftpm_folder(path, backend)
                evidence = folder.parent / 'notes.log'
                evidence.write_text('keep')
                applied = self.apply_with([self.entry(folder)])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(folder.exists())
                self.assertTrue(evidence.exists())

    def test_noindex_deep_build_in_nested_checkout_refuses(self):
        folder = self.swiftpm_folder('inner/.build.noindex/run/build')
        inner = folder.parents[2]
        self.fixture_git('init', '-q', inner)
        (inner / '.gitignore').write_text('.build.noindex/\n')
        self.assert_refused(self.entry(folder), 'nested checkout or archive inside a build folder')

    def test_noindex_deep_build_inside_archive_refuses(self):
        folder = self.swiftpm_folder('run/docs.local/worktree-archive/old/build')
        self.assert_refused(self.entry(folder), 'nested checkout or archive inside a build folder')

    def test_noindex_nested_folder_limits(self):
        folder = self.swiftpm_folder('run/x/build')
        empty = folder.parent / 'empty'
        empty.mkdir()
        self.assert_refused(self.entry(empty), 'not a proven SwiftPM build folder')
        self.assert_refused(self.entry(folder.parent), 'not a proven SwiftPM build folder')
        link = folder.parents[1] / 'alias'
        link.symlink_to(folder.parent)
        self.assert_refused(self.entry(link / 'build'), 'symlink')
        app = self.swiftpm_folder('run/Outer.APP/build')
        self.assert_refused(self.entry(app), 'inside another app')
        self.fixture_git('init', '-q', folder.parent)
        self.assert_refused(self.entry(folder), 'top of a Git checkout')

    # A Swift build named each compiled file after its source, VoiceBarNotchGlyphTokenTests.swift, and seven real build
    # folders were refused for the word. The shapes below are the real ones; every byte is invented.
    PRODUCTS = 'out/Intermediates.noindex/VoiceBar.build/Debug/VoiceBarUITests-p.build/Objects-normal/arm64'
    SWIFT_ENDINGS = ('.d', '.dia', '.o', '.swiftconstvalues', '.swiftdeps')

    def compiled_folder(self, sources=('GlyphTokenTests.swift',), products=None):
        """A Swift Build folder in the .build.noindex of a checkout that tracks sources, holding products (all five
        files of GlyphTokenTests.swift unless given) in the compiler's own folder."""
        folder = self.swiftpm_folder('swift', 'swiftbuild')
        repo = self.noindex_repo()
        for source in sources:
            self.put_tree(repo, {f'flow-bar/Tests/{source}': 'code'})
            self.fixture_git('-C', repo, 'add', f'flow-bar/Tests/{source}')
        if products is None:
            products = [f'{self.PRODUCTS}/GlyphTokenTests{ending}' for ending in self.SWIFT_ENDINGS]
        return self.put_tree(folder, dict.fromkeys(products, 'product'))

    NATIVE_OBJECTS = 'index-build/arm64-apple-macosx/debug/CoreTests.build'

    def package_build(self, backend='native', nested=True, tracked=True):
        original = self.swiftpm_folder(backend=backend, repository=backend)
        repo = original.parent.parent
        package = repo / 'pkg' if nested else repo
        package.mkdir(exist_ok=True)
        (repo / '.gitignore').write_text('.build/\n')
        folder = original.rename(package / '.build')
        self.put_tree(package, {'Tests/FormatTokenTests.swift': 'struct FormatTokenTests {}'})
        if tracked:
            self.fixture_git('-C', package, 'add', 'Tests/FormatTokenTests.swift')
        native = backend == 'native'
        store = 'index-build/arm64-apple-macosx/debug/index/store/v5' if native else 'out/v5'
        objects = self.NATIVE_OBJECTS if native else self.PRODUCTS
        endings = ('.swift.o', '.d', '.dia', '.swiftdeps', '~partial.swiftmodule') if native else self.SWIFT_ENDINGS
        files = {f'{objects}/FormatTokenTests{suffix}': b'product' for suffix in endings}
        for header in ('URLCredentialStorage', 'SharedCredential', 'Secret', 'UserPassword', 'ChangeToken'):
            files[f'{store}/records/5A/{header}.h-123456785A'] = b'index'
        unit = 'swift.o' if native else 'o'
        files[f'{store}/units/FormatTokenTests.{unit}-123456785A'] = b'unit'
        products = 'arm64-apple-macosx/debug' if native else 'out/Products/Debug'
        files[f'{products}/Modules/Core.swiftmodule'] = b'module'
        files[f'{products}/CoreTests.xctest/Contents/MacOS/CoreTests'] = b'fixture'
        return self.put_tree(folder, files)

    def index_only_build(self, tracked=True):
        repo = self.noindex_repo('indexed')
        (repo / '.gitignore').write_text('.build/\n')
        self.put_tree(repo, {'pkg/Tests/FormatTokenTests.swift': 'struct FormatTokenTests {}'})
        if tracked:
            self.fixture_git('-C', repo, 'add', 'pkg/Tests/FormatTokenTests.swift')
        return self.put_tree(repo / 'pkg/.build', {
            'index-build/workspace-state.json': json.dumps({'version': 7, 'object': {}}),
            f'{self.NATIVE_OBJECTS}/FormatTokenTests.d': b'product'})

    def test_package_build_index_only(self):
        folder = self.index_only_build()
        with self.subTest('products only'):
            self.eligible(self.entry(folder))
        index = folder / 'index-build'
        (index / 'debug').symlink_to('arm64-apple-macosx/debug')
        (index / 'build.db').touch()
        self.eligible(self.entry(folder))

    def test_package_build_index_only_limits(self):
        folder = self.index_only_build()
        index = folder / 'index-build'
        row = self.entry(folder)
        rel = f'{self.NATIVE_OBJECTS}/FormatTokenTests.d'
        reason = f'contains secret ({rel})'
        for path in (folder / 'notes', folder / 'out', folder / 'debug', index / 'notes'):
            with self.subTest(path.name, parent=path.parent.name):
                if path.name == 'out':
                    path.mkdir()
                elif path.name == 'debug':
                    path.symlink_to('index-build')
                else:
                    path.touch()
                self.assert_refused(row, reason)
                if path.name == 'out':
                    path.rmdir()
                else:
                    path.unlink()
        state = index / 'workspace-state.json'
        saved = state.rename(folder.parent / 'state')
        self.assert_refused(row, reason)
        state.write_text('{}')
        self.assert_refused(row, reason)
        state.unlink()
        state.symlink_to(saved)
        self.assert_refused(row, reason)
        state.unlink()
        saved.rename(state)
        (folder / rel).write_bytes(self.TOKEN)
        with self.subTest('credential'):
            self.assert_refused(row, 'contains provider token')
        (folder / rel).write_bytes(b'product')
        (folder.parent.parent / '.gitignore').write_text('')
        self.assert_refused(row, reason)
        self.new_home('untracked')
        self.assert_refused(self.entry(self.index_only_build(tracked=False)), reason)

    def test_package_build_index_only_links_and_missing_products(self):
        folder = self.index_only_build()
        index = folder / 'index-build'
        row = self.entry(folder)
        product = folder / self.NATIVE_OBJECTS / 'FormatTokenTests.d'
        product.unlink()
        product.symlink_to('other.d')
        self.assert_refused(row, 'contains secret')
        triple = index / 'arm64-apple-macosx'
        saved = triple.rename(folder.parent / 'saved')
        (index / 'build.db').touch()
        self.assert_refused(row, 'contains database')
        triple.symlink_to(saved)
        self.assert_refused(row, 'contains database')
        triple.unlink()
        saved.rename(triple)
        product.unlink()
        product.write_bytes(b'product')
        nested = index.rename(folder.parent / 'nested')
        index.symlink_to(nested)
        fd = os.open(folder, self.module.DIR_FLAGS)
        try:
            self.assertIsNotNone(self.module.swiftpm_layout(fd, allow_index_only=True))
        finally:
            os.close(fd)
        index.unlink()
        index.mkdir()
        nested.rename(index / 'index-build')
        self.assert_refused(row, 'contains secret')
        link = folder.parent.parent / '.build'
        link.symlink_to(folder)
        self.assert_refused(self.entry(link), 'symlink')

    def test_package_build_backends(self):
        for backend in ('native', 'swiftbuild'):
            with self.subTest(backend):
                folder = self.package_build(backend, nested=backend == 'native')
                self.eligible(self.entry(folder))
                objects = self.NATIVE_OBJECTS if backend == 'native' else self.PRODUCTS
                rel = f'{objects}/FormatTokenTests.dia'
                (folder / rel).write_bytes(b'\0sk' + b'_live_' + b'f' * 20)
                self.assert_refused(self.entry(folder), f'contains provider token ({rel})')
                (folder / rel).write_bytes(b'product')
                store = 'index-build/arm64-apple-macosx/debug/index/store/v5' if backend == 'native' else 'out/v5'
                record = f'{store}/records/5A/Secret.h-123456785A'
                (folder / record).write_bytes(self.TOKEN)
                self.assert_refused(self.entry(folder), f'contains provider token ({record})')

    def test_package_build_fallback(self):
        repo = self.noindex_repo('pkg')
        (repo / '.gitignore').write_text('.build/\n')
        self.put_tree(repo, {'FormatTokenTests.swift': 'code'})
        self.fixture_git('-C', repo, 'add', 'FormatTokenTests.swift')
        rel = 'arm64-apple-macosx/debug/Core.build/FormatTokenTests.swift.o'
        folder = self.put_tree(repo / 'pkg/.build', {
            'workspace-state.json': json.dumps({'version': 7, 'object': {'dependencies': [], 'artifacts': []}}),
            rel: b'product'})
        row = self.entry(folder)
        self.eligible(row)
        (folder / 'capture.log').touch()
        self.assert_refused(row, f'contains secret ({rel})')
        (folder / 'capture.log').unlink()
        (folder.parent.parent / '.gitignore').write_text('')
        self.assert_refused(row, f'contains secret ({rel})')
        ordinary = self.build_output('other/.build')
        self.eligible(self.entry(ordinary))
        link = folder.parent.parent / '.build'
        link.symlink_to(folder)
        self.assert_refused(self.entry(link), 'symlink')

    def test_package_build_limits(self):
        folder = self.package_build()
        row = self.entry(folder)
        self.eligible(row)
        for rel in ('out/extra/Intermediates.noindex/XCBuildData/build.db', 'index-build/extra/build.db',
                    self.NATIVE_OBJECTS + '/FormatTokenTests.json', self.NATIVE_OBJECTS + '/MissingTokenTests.dia',
                    self.NATIVE_OBJECTS + '/extra/FormatTokenTests.dia', 'arm64-apple-macosx/debug/FormatTokenTests.dia',
                    'index-build/other/debug/Core.build/FormatTokenTests.dia',
                    'index-build/arm64-apple-macosx/other/Core.build/FormatTokenTests.dia',
                    'index-build/arm64-apple-macosx/debug/notes/FormatTokenTests.dia'):
            self.put_tree(folder, {rel: b'fixture'})
            self.assert_refused(row, f'({rel})')
            (folder / rel).unlink()
        with mock.patch.object(self.module, 'MAX_SCRATCH_BYTES', 1):
            self.assert_refused(row, 'contains secret')

    def test_package_build_untracked_source(self):
        for backend in ('native', 'swiftbuild'):
            with self.subTest(backend):
                folder = self.package_build(backend, tracked=False)
                self.assert_refused(self.entry(folder), 'FormatTokenTests')

    def test_package_build_ignore_rechecked(self):
        folder = self.package_build()
        original = self.module.tree_identity

        def change(bound):
            result = original(bound)
            (folder.parent.parent / '.gitignore').write_text('')
            return result

        result = self.apply_with([self.entry(folder)], patches=[mock.patch.object(self.module, 'tree_identity', change)])
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertTrue(folder.exists())

    def test_compiler_products_of_a_tracked_source_go(self):
        release = self.PRODUCTS.replace('/Debug/', '/Release/').replace('arm64', 'x86_64')
        cases = [
            ('the real case', {}),
            ('a release build for Intel', {'products': [f'{release}/GlyphTokenTests.o']}),
            ('a C source', {'sources': ('id_token.c',),
                            'products': [f'{self.PRODUCTS}/id_token{end}' for end in ('.d', '.dia', '.o', '.o.scan')]}),
            ('a backup and a database word', {'sources': ('CloudBackup.swift', 'Store.sqlite.swift'),
                                              'products': [f'{self.PRODUCTS}/CloudBackup.o',
                                                           f'{self.PRODUCTS}/Store.sqlite.o']}),
        ]
        for index, (label, options) in enumerate(cases):
            with self.subTest(label):
                self.new_home(f'compiled{index}')
                folder = self.compiled_folder(**options)
                applied = self.apply_with([self.entry(folder)])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(folder.exists())
                self.assertTrue((self.noindex_repo() / 'flow-bar/Tests').is_dir(), 'the sources must stay')

    def test_compiler_product_twins_refuse(self):
        at, name = self.PRODUCTS, 'GlyphTokenTests'
        cases = [
            # The same name anywhere the compiler does not write it.
            ('beside the folder', f'out/Products/Debug/{name}.o', None),
            ('deeper', f'{at}/copied/{name}.o', None),
            ('another first folder', at.replace('out/', 'plugins/', 1) + f'/{name}.o', None),
            ('another configuration', at.replace('/Debug/', '/Mine/') + f'/{name}.o', None),
            ('a project folder without .build', at.replace('VoiceBar.build', 'VoiceBar') + f'/{name}.o', None),
            ('a target folder without .build',at.replace('-p.build', '-p') + f'/{name}.o', None),
            ('another architecture', at.replace('arm64', 'notes') + f'/{name}.o', None),
            # A name no tracked source has, and a wrong ending.
            ('no such source', f'{at}/OtherTokenTests.o', None),
            ('another case', f'{at}/glyphTokenTests.o', None),
            ('a longer name', f'{at}/{name}-2.o', None),
            ('an unknown ending', f'{at}/{name}.json', None),
            ('no ending', f'{at}/{name}', None),
            ('the ending of another language', f'{at}/{name}.o.scan', None),
            ('a copied key file', f'{at}/{name}.pem', None),
            ('a tracked file that is not source', f'{at}/api-token.o', ('api-token.json',)),
            # Names no proof clears, even with a tracked source.
            ('an environment file', f'{at}/.env.o', ('.env.swift',)),
            ('a key name', f'{at}/id_rsa.o', ('id_rsa.swift',)),
        ]
        for index, (label, rel, sources) in enumerate(cases):
            with self.subTest(label):
                self.new_home(f'twin{index}')
                folder = self.compiled_folder(sources=(f'{name}.swift', *(sources or ())), products=[rel])
                self.assert_refused(self.entry(folder), f'contains secret ({rel})')

    def unfinished_merge(self):
        """GlyphTokenTests.swift as an unresolved conflict: a regular file in the merge base (stage 1), a link on our
        side (stage 2) and in the checkout, and no stage 0."""
        repo, source = self.noindex_repo(), 'flow-bar/Tests/GlyphTokenTests.swift'

        def git(*args, text=None):
            return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True, input=text,
                                  env=self.module.git_env()).stdout
        base = git('hash-object', '-w', source).strip()
        ours = git('hash-object', '-w', '--stdin', text='Other.swift').strip()
        git('rm', '-q', '--cached', source)
        (repo / source).unlink()
        os.symlink('Other.swift', repo / source)
        git('update-index', '--index-info', text=f'100644 {base} 1\t{source}\n120000 {ours} 2\t{source}\n')
        self.assertEqual([row.split()[::2] for row in git('ls-files', '--stage', source).splitlines()],
                         [['100644', '1'], ['120000', '2']])

    def test_compiler_product_must_be_a_file_with_a_source_git_tracks(self):
        product = f'{self.PRODUCTS}/GlyphTokenTests.o'
        certificate = 'out/Products/Debug/cacert.pem'

        def link(folder, repo):
            (folder / product).unlink()
            os.symlink('GlyphTokenTests.d', folder / product)

        def directory(folder, repo):
            (folder / product).unlink()
            (folder / product).mkdir()

        def untracked(folder, repo):
            self.fixture_git('-C', repo, 'rm', '-q', '--cached', 'flow-bar/Tests/GlyphTokenTests.swift')

        def tracked_link(folder, repo):
            source = repo / 'flow-bar/Tests/GlyphTokenTests.swift'
            source.unlink()
            os.symlink('Other.swift', source)
            self.fixture_git('-C', repo, 'add', source)

        def model(folder, repo):
            (folder / self.PRODUCTS / 'GlyphTokenTests.onnx').write_bytes(b'model')

        def session(folder, repo):
            self.put_tree(folder, {'out/sessions/rollout.jsonl': '{}'})

        def credential(folder, repo):
            (folder / product).write_bytes(b'\0' + self.KEY_PEM)

        def conflict(folder, repo):
            self.unfinished_merge()

        def cleared_by_another_rule(folder, repo):  # certificates alone pass in a .build, never here
            self.put_tree(folder, {certificate: self.pem(self.certificate_der())})

        cases = [
            (conflict, f'contains secret ({product})'),
            (cleared_by_another_rule, f'contains secret ({certificate})'),
            (link, f'contains secret ({product})'), (directory, f'contains secret ({product})'),
            (untracked, f'contains secret ({product})'), (tracked_link, f'contains secret ({product})'),
            (model, f'contains model ({self.PRODUCTS}/GlyphTokenTests.onnx)'),
            (session, 'contains session history (out/sessions/rollout.jsonl)'),
            (credential, f'contains PEM private key ({product})'),
        ]
        for change, needle in cases:
            with self.subTest(change.__name__):
                self.new_home(change.__name__)
                folder = self.compiled_folder(products=[product])
                entry = self.entry(folder)
                self.eligible(entry)
                change(folder, self.noindex_repo())
                self.assert_refused(entry, needle)

    def test_compiler_product_in_a_plain_build_still_refuses(self):
        # A plain .build has no exception for the build database beside these files either: it keeps its own rules.
        product = f'{self.PRODUCTS}/GlyphTokenTests.o'
        folder = self.compiled_folder(products=[product])
        (folder / 'out/Intermediates.noindex/XCBuildData/build.db').unlink()
        shutil.rmtree(folder / 'out/v5')
        self.eligible(self.entry(folder))
        plain = folder.rename(self.noindex_repo() / 'flow-bar/.build')
        self.assert_refused(self.entry(plain), f'contains secret ({product})')

    def test_compiler_product_refuses_when_git_cannot_say(self):
        real = self.module.ask_git

        def failing(folder, *args, **options):
            if '--stage' in args:
                raise self.module.Refused('git ls-files failed or warned (exit 128)')
            return real(folder, *args, **options)
        folder = self.compiled_folder()
        result = self.run_tool([self.entry(folder)], patches=[mock.patch.object(self.module, 'ask_git', failing)])
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout + result.stderr)
        self.assertIn('git ls-files failed or warned (exit 128), asked because', result.stdout)

    def test_compiler_product_is_checked_again_at_apply(self):
        source = 'flow-bar/Tests/GlyphTokenTests.swift'
        product = f'{self.PRODUCTS}/GlyphTokenTests.o'

        def untrack():
            self.fixture_git('-C', self.noindex_repo(), 'rm', '-q', '--cached', source)

        def rewrite():
            path = self.noindex_repo() / '.build.noindex/swift' / product
            before = path.stat()
            path.write_text('PRODUCT')  # same size, and the time stamp is put back
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        for change, late in ((untrack, 'Git no longer tracks the source file of GlyphTokenTests.d'),
                             (self.unfinished_merge, 'Git no longer tracks the source file of GlyphTokenTests.d'),
                             (rewrite, f'{product} is not the entry that was checked')):
            with self.subTest(change.__name__):
                self.new_home(f'again-{change.__name__}')
                folder = self.compiled_folder()
                manifest = [self.entry(folder)]
                preview = self.run_tool(manifest)
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout)
                change()
                applied = self.run_tool(manifest, '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(applied.returncode, 2, applied.stdout + applied.stderr)
                self.assertIn('nothing removed', applied.stderr)
                self.assertTrue((folder / product).exists())
            with self.subTest(change.__name__, late=True):  # after apply's own first pass, right before the removal
                self.new_home(f'late-{change.__name__}')
                folder = self.compiled_folder()
                self.assert_kept(self.entry(folder), self.during_removal(self.module, 'unused', 1, change), late)
                self.assertTrue((folder / product).exists())

    def test_noindex_name_stays_off_the_shared_trim_list(self):
        # trim-builds and worktree-archive read this list; worktree-archive's strict close would drop a listed
        # .build.noindex whole, evidence included. The remover keeps its own rule (docs/guarded-remove.md).
        self.assertNotIn('.build.noindex', self.module.BUILD_OUTPUT_NAMES)

    # ------------------------------------------------------------ names judged by place (build-output, cache)
    # Owner ruling, 23 Dec 2026: one file named like a secret refused ~60 approved folders. Each row below is a real
    # refusal's shape with invented bytes; each twin must still refuse. All fixtures are synthetic.
    KEY_PEM = b'-----BEGIN ' + b'RSA PRIVATE' + b' KEY-----\nMIIBfixture\n-----END ' + b'RSA PRIVATE' + b' KEY-----\n'
    TOKEN = b'gh' + b'p_' + b'fixture0123456789abcdef'

    @staticmethod
    def der(tag, body):
        size = len(body)
        head = bytes([size]) if size < 0x80 else bytes([0x80 | 2]) + size.to_bytes(2, 'big')
        return bytes([tag]) + head + body

    def pem(self, der, label=b'CERTIFICATE'):
        text = base64.b64encode(der)
        lines = b'\n'.join(text[i:i + 64] for i in range(0, len(text), 64))
        return b'-----BEGIN ' + label + b'-----\n' + lines + b'\n-----END ' + label + b'-----\n'

    def certificate_der(self):
        algorithm = self.der(0x30, self.der(0x06, b'\x2a\x86\x48\xce\x3d\x04\x03\x02'))
        tbs = self.der(0x30, self.der(0xa0, self.der(0x02, b'\x02')) + self.der(0x02, b'\x01') + algorithm
                       + self.der(0x30, b'') + self.der(0x30, b'') + self.der(0x30, b'') + self.der(0x30, b''))
        return self.der(0x30, tbs + algorithm + self.der(0x03, b'\x00' + b'\x11' * 70))

    def key_der(self):
        """PKCS#8's shape: SEQUENCE { INTEGER 0, AlgorithmIdentifier, OCTET STRING }."""
        return self.der(0x30, self.der(0x02, b'\x00') + self.der(0x30, self.der(0x06, b'\x2b\x65\x70'))
                        + self.der(0x04, b'\x22' * 34))

    def put_tree(self, root, files):
        for rel, data in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return root

    def js_checkout(self, rel, name='node_modules', ignore=True, manifest='package.json'):
        """A Git checkout at home/rel that ignores name, with a manifest beside it; returns home/rel/name."""
        repo = self.home / rel
        repo.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=self.module.git_env())
        if ignore:
            (repo / '.gitignore').write_text(f'{name}/\n')
        if manifest:
            (repo / manifest).write_text('{}')
        (repo / name).mkdir()
        return repo / name

    def eligible(self, entry):
        result = self.run_tool([entry])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        return result

    def node_modules_row(self, rel='review'):
        modules = self.js_checkout(rel)
        return self.put_tree(modules, {
            '@ai-sdk/gateway/package.json': '{}',
            '@ai-sdk/gateway/src/redact-gateway-request-credentials.ts': 'export const redact = (h) => h;\n',
            '@modelcontextprotocol/sdk/package.json': '{}',
            '@modelcontextprotocol/sdk/dist/cjs/examples/client/simpleClientCredentials.d.ts': 'export {};\n',
            '@alcalzone/ansi-tokenize/package.json': '{}',
            '@alcalzone/ansi-tokenize/build/index.js': 'module.exports = 1;\n',
            '.bun/@better-auth+core@1.4.0/node_modules/@better-auth/core/package.json': '{}',
            '.bun/@better-auth+core@1.4.0/node_modules/@better-auth/core/dist/oauth2/basic-credentials.d.mts':
                'export {};\n',
            '.pnpm/js-tokens@4.0.0/node_modules/js-tokens/package.json': '{}',
            '.pnpm/js-tokens@4.0.0/node_modules/js-tokens/index.js': 'module.exports = /x/;\n',
            'css-tree/package.json': '{}',
            'css-tree/lib/tokenizer/index.js': 'export const tokenize = 1;\n',
            'css-tree/lib/tokenizer/README.md': '# tokenizer\n',
            '.pnpm/@radix-ui+react-one-time-password-field@0.2.1/node_modules/@radix-ui/'
            'react-one-time-password-field/package.json': '{}',
            '.pnpm/@babel+code-frame@7.29.7/node_modules/@babel/code-frame/package.json': '{}',
            'next/package.json': '{}',
            'next/dist/compiled/jsonwebtoken/package.json': '{}',
            'next/dist/compiled/jsonwebtoken/LICENSE': 'MIT\n',
        })

    def node_modules_with_links(self, rel='review'):
        modules = self.node_modules_row(rel)
        os.symlink('../../js-tokens@4.0.0/node_modules/js-tokens',
                   modules / '.pnpm/@babel+code-frame@7.29.7/node_modules/js-tokens')
        return modules

    def test_names_node_modules_in_an_ignored_checkout_pass(self):
        self.eligible(self.entry(self.node_modules_with_links()))

    def test_names_node_modules_twins_still_refuse(self):
        cases = [
            ('key in a cleared source file', '@ai-sdk/gateway/src/redact-gateway-request-credentials.ts',
             self.KEY_PEM, 'contains PEM private key (@ai-sdk/gateway/src/redact-gateway-request-credentials.ts)'),
            ('provider token in a cleared declaration', '@modelcontextprotocol/sdk/dist/x/token.d.ts', self.TOKEN,
             'contains provider token (@modelcontextprotocol/sdk/dist/x/token.d.ts)'),
            ('token.json in a package', '@ai-sdk/gateway/token.json', '{}', 'contains secret (@ai-sdk/gateway/token.json)'),
            ('credentials.yml in a package', 'css-tree/credentials.yml', 'a: 1', 'contains secret (css-tree/credentials.yml)'),
            ('a word name with no ending', 'css-tree/bin/get-token', '#!/bin/sh', 'contains secret (css-tree/bin/get-token)'),
            ('.env.local in a package', 'css-tree/.env.local', 'A=1', 'contains secret (css-tree/.env.local)'),
            ('.env.ts never exempt', 'css-tree/.env.ts', 'export {}', 'contains secret (css-tree/.env.ts)'),
            ('a never-exempt key name with a code ending', 'css-tree/lib/id_rsa.js', 'x',
             'contains secret (css-tree/lib/id_rsa.js)'),
            ('a source file outside any package', 'token.js', 'x', 'contains secret (token.js)'),
            ('a data file in a cleared inner folder', 'css-tree/lib/tokenizer/vocab.json', '{}',
             'contains secret (css-tree/lib/tokenizer): a folder named like a secret'),
            ('a package-slot folder without package.json', 'js-tokens/index.js', 'x', 'contains secret (js-tokens)'),
            ('a scope holding a stray file', '@tokenizer/config', 'x', 'contains secret (@tokenizer)'),
            ('a pnpm entry holding more than node_modules', '.pnpm/js-tokens@4.0.0/notes.txt', 'x',
             'contains secret (.pnpm/js-tokens@4.0.0)'),
            ('a vendored folder named like a secret without package.json', 'next/dist/compiled/secrets/config', 'x',
             'contains secret (next/dist/compiled/secrets): a folder named like a secret'),
        ]
        for index, (label, rel, data, needle) in enumerate(cases):
            with self.subTest(label):
                modules = self.node_modules_with_links(f'twin{index}')
                self.put_tree(modules, {rel: data})
                result = self.assert_refused(self.entry(modules), needle)
                self.assertNotIn('fixture0123456789', result.stdout, 'credential bytes leaked')
        with self.subTest('a link named like a secret outside a package slot'):
            modules = self.node_modules_with_links('twin-link')
            os.symlink('index.js', modules / 'css-tree/lib/token-link')
            self.assert_refused(self.entry(modules), 'contains secret (css-tree/lib/token-link)')

    def test_names_backup_and_id_names_pass_in_packages(self):
        # Owner ruling, 23 Dec 2026 (addition): *backup* and id_* package files come back with an install too.
        site = 'lib/python3.12/site-packages'
        rows = [
            ('lucide cloud-backup.js', lambda: self.put_tree(self.js_checkout('lucide'), {
                'lucide-react/package.json': '{}', 'lucide-react/dist/esm/icons/cloud-backup.js': 'export default 1;\n'})),
            ("better-sqlite3's backup.js", lambda: self.put_tree(self.js_checkout('sqlite'), {
                'better-sqlite3/package.json': '{}',
                'better-sqlite3/lib/methods/backup.js': 'module.exports = function backup() {};\n'})),
            ("google's id_token.py", lambda: self.put_tree(self.home / 'py-id/.venv', {
                f'{site}/google_auth-2.0.dist-info/RECORD': '',
                f'{site}/google/oauth2/id_token.py': 'def verify_token(): ...\n'})),
            ("faker's id_ID locale folder", lambda: self.put_tree(self.home / 'py-faker/.venv', {
                f'{site}/Faker-30.0.dist-info/RECORD': '', f'{site}/faker/__init__.py': '',
                f'{site}/faker/providers/address/id_ID/__init__.py': 'class Provider: ...\n'})),
            ('the BackupCore.h index record', lambda: self.put_tree(self.home / 'swift-backup/.build', {
                'index-build/arm64-apple-macosx/debug/index/store/v5/records/YY/BackupCore.h-VID7AQKAB8YY':
                    b'\x00IDXR'})),
        ]
        for label, make in rows:
            with self.subTest(label):
                self.eligible(self.entry(make()))

    def check_evaluation(self, entry, refusal=None):
        with mock.patch.dict(os.environ, self.child_env()):
            result, = self.module.evaluate([entry], self.home, None)
        self.assertEqual(result['verdict'], 'REFUSED' if refusal else 'ELIGIBLE', result)
        if refusal:
            self.assertIn(refusal, result['why'])

    def test_names_venv_backup_owner(self):
        for name, owner, refusal in (
                ('backup.tar.gz', 'local', 'contains backup'),
                ('backup-2026-12-31.json', 'local', 'contains backup'),
                ('backup-2026-12-31.json', 'shared', 'contains backup'),
                ('backup-2026-12-31.json', 'published', None),
                ('backup-daily.sh', 'local', None),
                ('backup.BASH', 'local', None),
                ('backup.zsh', 'local', None),
                ('backup.plist', 'local', None)):
            with self.subTest(name=name, owner=owner):
                root = self.home / owner / name / '.venv'
                site = root / 'lib/python3.12/site-packages'
                record = self.wheel(site, {f'brainlayer/launchd/{name}': b'fixture\n'})
                if owner == 'local':
                    record.with_name('direct_url.json').write_text(json.dumps({'url': 'file:///local'}))
                elif owner == 'shared':
                    self.put(site / 'other.dist-info/RECORD', record.read_bytes())
                self.check_evaluation(self.entry(root), refusal)

    def test_names_venv_backup_record(self):
        for case in ('script', 'plist', 'source', 'no size', 'no row', 'no hash', 'changed', 'wrong size', 'other site',
                     'linked record', 'linked folder', 'duplicate', 'alias', 'editable', 'Backup', 'backups',
                     'database', 'secret', 'credential content', 'other root'):
            with self.subTest(case):
                repo = self.home / case
                self.fixture_git('init', '-q', repo)
                root = repo / ('.build' if case == 'other root' else '.venv')
                site = root / 'lib/python3.12/site-packages'
                rel = {'plist': 'pkg/backup.plist', 'source': 'pkg/backup.py', 'database': 'pkg/backup.db',
                       'secret': 'pkg/backup-token.sh', 'editable': '../../../bin/backup.sh'}.get(
                           case, 'pkg/launchd/backup-daily.sh')
                if case in ('Backup', 'backups'):
                    rel = f'pkg/{case}/backup.sh'
                data = self.KEY_PEM if case == 'credential content' else b'echo daily\n'
                site.mkdir(parents=True)
                record = self.wheel(site, {rel: data}, {rel: None} if case == 'no row' else None)
                row = record.read_text().splitlines()[0]
                if case == 'no hash':
                    record.write_text(f'{rel},,{len(data)}\n')
                elif case == 'changed':
                    (site / rel).write_bytes(b'echo other\n')
                elif case in ('wrong size', 'no size'):
                    record.write_text(row.rsplit(',', 1)[0] + (',1\n' if case == 'wrong size' else ',\n'))
                elif case == 'script':
                    record.write_text(row + '\n../../../bin/run,,\n')
                elif case == 'other site':
                    other = root / 'lib/python3.13/site-packages/other.dist-info'
                    other.mkdir(parents=True)
                    record.rename(other / 'RECORD')
                elif case in ('linked record', 'linked folder'):
                    link = record if case == 'linked record' else record.parent
                    link.symlink_to(link.rename(repo / 'elsewhere'))
                elif case == 'duplicate':
                    record.write_text((row + '\n') * 2)
                elif case == 'alias':
                    record.write_text('../site-packages/' + row + '\n')
                if case in ('script', 'plist', 'source', 'no size'):
                    self.check_evaluation(self.entry(root))
                else:
                    needle = {'database': 'contains database', 'credential content': 'contains PEM private key'}.get(
                        case, 'contains backup')
                    self.check_evaluation(self.entry(root), needle)

    def test_names_venv_published_example(self):
        for case in ('exact', 'no size', 'across chunks'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                rel = 'pkg/oauth/credentials.py'
                data = (b' ' * (self.module.SCAN_CHUNK - 4) if case == 'across chunks' else b'') + self.TOKEN
                record = self.wheel(site, {rel: data})
                if case == 'no size':
                    record.write_text(self.record_line(rel, data).rsplit(',', 1)[0] + ',\n')
                self.wheel(site, {}, info='other.dist-info').with_name('direct_url.json').touch()
                result = self.apply_with([self.entry(root)])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(root.exists())

    def test_names_venv_published_record_boundaries(self):
        rel = 'pkg/credentials.py'
        data = self.TOKEN + b'\n# example'
        for case in ('unlisted', 'changed byte', 'wrong size', 'missing hash', 'duplicate', 'second owner',
                     'linked record', 'unreadable', 'other site', 'local', 'archive', 'git', 'empty', 'link',
                     'directory', 'hard link'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                record = self.wheel(site, {rel: data})
                marker = record.with_name('direct_url.json')
                if case == 'unlisted':
                    record.write_text('')
                elif case == 'changed byte':
                    (site / rel).write_bytes(data[:-1] + b'!')
                elif case == 'wrong size':
                    record.write_text(self.record_line(rel, data).rsplit(',', 1)[0] + ',1\n')
                elif case == 'missing hash':
                    record.write_text(f'{rel},,{len(data)}\n')
                elif case == 'duplicate':
                    record.write_text(record.read_text() + self.record_line(rel, data[::-1]))
                elif case == 'second owner':
                    self.put(site / 'other.dist-info/RECORD', record.read_bytes())
                elif case == 'linked record':
                    record.symlink_to(record.rename(root.parent / 'elsewhere'))
                elif case == 'unreadable':
                    record.chmod(0)
                elif case == 'other site':
                    other = root / 'lib/python3.13/site-packages/pkg.dist-info'
                    other.mkdir(parents=True)
                    record.rename(other / 'RECORD')
                elif case in ('local', 'archive', 'git'):
                    marker.write_text(json.dumps({'url': case}))
                elif case == 'empty':
                    marker.touch()
                elif case == 'link':
                    marker.symlink_to('missing')
                elif case == 'directory':
                    marker.mkdir()
                elif case == 'hard link':
                    os.link(site / rel, site / 'pkg/token.py')
                self.check_evaluation(self.entry(root), 'contains provider token')

    def test_names_venv_published_scope(self):
        for root, kind in ((self.js_checkout('js'), 'build-output'), (self.home / '.cache/pip', 'cache'),
                           (self.home / 'other/dist', 'build-output')):
            with self.subTest(root.name):
                self.wheel(root / 'lib/python3.12/site-packages', {'pkg/credentials.py': self.TOKEN})
                self.check_evaluation(self.entry(root, kind), 'contains provider token')
        root = self.home / 'nested/.venv'
        self.wheel(root / 'lib/python3.12/site-packages',
                   {'pkg/node_modules/lib/package.json': b'{}', 'pkg/node_modules/lib/token.py': self.TOKEN})
        self.check_evaluation(self.entry(root), 'contains provider token')
        outside = self.home / 'outside/.venv'
        self.put(outside / 'bin/credentials.py', self.TOKEN)
        self.check_evaluation(self.entry(outside), 'contains secret')

    def test_names_venv_published_secret_names(self):
        names = {pattern.replace('*', 'x') for pattern in self.module.DENY_PATTERNS['secret']}
        names.update(pattern.replace('*', '.py') for pattern in self.module.NEVER_EXEMPT)
        for i, name in enumerate(sorted(names)):
            with self.subTest(name):
                root = self.home / str(i) / '.venv'
                record = self.wheel(root / 'lib/python3.12/site-packages', {'pkg/' + name: self.TOKEN})
                if name in ('id_x', 'x.key', 'xcredentialx', 'xpasswordx', 'xsecretx', 'xtokenx'):
                    self.check_evaluation(self.entry(root))
                    record.with_name('direct_url.json').touch()
                self.check_evaluation(self.entry(root), 'contains provider token' if name == 'x.pem' else 'contains secret')

    def test_names_venv_secret_record(self):
        for rel in ('pkg/iamcredentials.v1.json', 'pkg/tokenizers.abi3.so', 'pkg/tests/id_1/a.json.gz',
                    'pkg/tokens/doc.so', 'tiktoken_ext/openai_public.py'):
            with self.subTest(rel):
                root = self.home / Path(rel).name / '.venv'
                self.wheel(root / 'lib/python3.12/site-packages', {rel: b'package bytes'})
                result = self.apply_with([self.entry(root)])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(root.exists())

    def test_names_venv_secret_record_and_credential(self):
        root = self.home / 'project/.venv'
        site = root / 'lib/python3.12/site-packages'
        rel = 'pkg/test/test.key'
        data = self.KEY_PEM + b' ' * self.module.SCAN_CHUNK
        self.wheel(site, {rel: data})
        self.check_evaluation(self.entry(root))
        (site / rel).write_bytes(data[:-1] + b'!')
        self.check_evaluation(self.entry(root), 'contains secret')

    def test_names_venv_secret_record_limits(self):
        rel = 'pkg/secret.json'
        for case in ('unlisted neighbour', 'changed', 'size', 'direct', 'duplicate', 'two owners',
                     'link', 'unlisted link', 'hard link', 'namespace', 'inner folder'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                record = self.wheel(site, {rel: b'data', 'tiktoken_ext/mod.py': b'pass', 'pkg/tokens/a.so': b'a'})
                if case == 'unlisted neighbour':
                    self.put(site / 'pkg/token.json', b'data')
                elif case == 'changed':
                    (site / rel).write_bytes(b'datB')
                elif case == 'size':
                    record.write_text(record.read_text().replace(',4\n', ',5\n'))
                elif case == 'direct':
                    record.with_name('direct_url.json').touch()
                elif case == 'duplicate':
                    record.write_text(record.read_text() + self.record_line(rel, b'data'))
                elif case == 'two owners':
                    self.put(site / 'other.dist-info/RECORD', self.record_line(rel, b'data').encode())
                elif case == 'link':
                    (site / rel).symlink_to((site / rel).rename(site / 'pkg/plain'))
                elif case == 'unlisted link':
                    (site / 'pkg/token.json').symlink_to('secret.json')
                elif case == 'hard link':
                    os.link(site / rel, site / 'pkg/token.json')
                elif case == 'namespace':
                    self.put(site / 'tiktoken_ext/extra.py', b'pass')
                else:
                    self.put(site / 'pkg/tokens/extra.so', b'a')
                self.check_evaluation(self.entry(root), 'contains secret')

    def test_names_venv_secret_record_scope(self):
        for root, kind in ((self.js_checkout('js'), 'build-output'), (self.home / '.cache/pip', 'cache'),
                           (self.home / 'other/dist', 'build-output')):
            with self.subTest(root.name):
                self.wheel(root / 'lib/python3.12/site-packages', {'pkg/secret.json': b'data'})
                self.check_evaluation(self.entry(root, kind), 'contains secret')
        root = self.home / 'project/.venv'
        self.wheel(root / 'lib/python3.12/site-packages', {'pkg/secret.json': b'data'})
        with self.module.check_path(root, self.home) as bound:
            for kind in set(self.module.KINDS) - {'build-output'}:
                with self.subTest(kind), self.assertRaisesRegex(self.module.Refused, 'contains secret'):
                    self.module.inspect_tree(bound, self.home, None, name_rules=kind)

    def test_names_venv_secret_record_other_rules(self):
        cases = {'pkg/backup/secret.json': 'backup', 'pkg/backup-token.sh': 'backup',
                 'pkg/backup/data.gz': 'backup', 'pkg/db_backup/data.gz': 'secret',
                 'pkg/secret.sqlite': 'database', 'pkg/tokens/a.onnx': 'secret', 'pkg/secret.pt': 'model',
                 'pkg/models/token.bin': 'secret', 'weights/secret.json': 'secret', 'pkg/sessions/token.jsonl': 'secret',
                 'pkg/node_modules/lib/secret.json': 'secret', 'pkg/token.keychain': 'secret',
                 'pkg/.env.local/x.py': 'secret', 'pkg/token.pem': 'secret'}
        for i, (rel, label) in enumerate(cases.items()):
            with self.subTest(rel):
                root = self.home / str(i) / '.venv'
                self.wheel(root / 'lib/python3.12/site-packages', {rel: b'data'})
                self.check_evaluation(self.entry(root), 'contains ' + label)

    def test_names_venv_secret_record_change_after_preview(self):
        for case in ('new file', 'changed file', 'changed record'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                rel = 'tiktoken_ext/module.py'
                record = self.wheel(site, {rel: b'pass'})
                entry = self.entry(root)
                preview = self.eligible(entry)
                if case == 'new file':
                    self.put(site / 'tiktoken_ext/other.py', b'pass')
                else:
                    path = record if case == 'changed record' else site / rel
                    before = path.stat()
                    path.write_bytes(record.read_bytes().replace(b'RECORD', b'OTHERX') if path == record else b'true')
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertIn('tree or verdict changed since preview', result.stdout + result.stderr)
                self.assertTrue((site / rel).exists())

    def test_names_venv_published_bytecode(self):
        # Even an exact timestamp header can be followed by unrelated bytes.
        for case in ('matching header', 'missing source', 'changed source', 'flags', 'size', 'time', 'listed'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                source = 'pkg/credentials.py'
                compiled = 'pkg/__pycache__/credentials.cpython-312.pyc'
                data = b'pass\n'
                record = self.wheel(site, {source: data})
                if case == 'changed source':
                    (site / source).write_bytes(b'true\n')
                stamp = int((site / source).stat().st_mtime)
                if case == 'missing source':
                    (site / source).unlink()
                fields = (int(case == 'flags'), stamp + (case == 'time'), len(data) + (case == 'size'))
                body = b'\xcb\r\r\n' + b''.join(n.to_bytes(4, 'little') for n in fields) + self.TOKEN
                self.put(site / compiled, body)
                if case == 'listed':
                    record.write_text(record.read_text() + self.record_line(compiled, body))
                self.check_evaluation(self.entry(root), 'contains provider token')

    def test_names_venv_published_change_after_preview(self):
        for case in ('file', 'record', 'direct url', 'new file', 'new record'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                rel = 'pkg/credentials.py'
                record = self.wheel(site, {rel: self.TOKEN})
                entry = self.entry(root)
                preview = self.eligible(entry)
                if case == 'direct url':
                    record.with_name('direct_url.json').touch()
                elif case == 'new file':
                    self.put(site / 'pkg/other.py', b'pass\n')
                elif case == 'new record':
                    self.wheel(site, {}, info='other.dist-info')
                else:
                    victim = site / rel if case == 'file' else record
                    before = victim.stat()
                    # A different, still parseable self-row leaves the credential hash intact.
                    victim.write_bytes(self.TOKEN[::-1] if case == 'file' else record.read_bytes().replace(b'RECORD', b'OTHERX'))
                    os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
                result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertIn('tree or verdict changed since preview', result.stdout + result.stderr)
                self.assertTrue((site / rel).exists())

    def test_names_venv_model_record(self):
        data = self.torch_save_bytes()
        for case in ('exact', 'no size', 'no row', 'no hash', 'wrong size', 'changed', 'duplicate',
                     'local', 'second owner', 'linked record', 'unreadable', 'linked file', 'credential content'):
            with self.subTest(case):
                root = self.home / case / '.venv'
                site = root / 'lib/python3.12/site-packages'
                rel = 'pkg/net.onnx' if case == 'credential content' else self.MODEL_REL
                record = self.wheel(site, {rel: self.KEY_PEM if case == 'credential content' else data})
                row = record.read_text().splitlines()[0]
                if case == 'exact':
                    result = self.apply_with([self.entry(root)])
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(root.exists())
                    continue
                elif case == 'local':
                    record.with_name('direct_url.json').write_text(json.dumps({'url': 'file:///local'}))
                elif case == 'second owner':
                    self.put(site / 'other.dist-info/RECORD', record.read_bytes())
                elif case == 'no row':
                    record.write_text('')
                elif case == 'no hash':
                    record.write_text(f'{rel},,{len(data)}\n')
                elif case in ('wrong size', 'no size'):
                    record.write_text(row.rsplit(',', 1)[0] + (',1\n' if case == 'wrong size' else ',\n'))
                elif case == 'changed':
                    (site / rel).write_bytes(data[::-1])
                elif case == 'duplicate':
                    record.write_text(row + '\n' + f'{rel},sha256={"A" * 43},{len(data)}\n')
                elif case in ('linked record', 'linked file'):
                    link = record if case == 'linked record' else site / rel
                    link.symlink_to(link.rename(root.parent / 'outside'))
                elif case == 'unreadable':
                    record.chmod(0)
                refusal = {'no size': None, 'credential content': 'contains PEM private key',
                           'changed': 'bytes differ from RECORD'}.get(case, 'contains model')
                self.check_evaluation(self.entry(root), refusal)

    def test_names_venv_model_boundaries(self):
        cases = {'pkg/token.pth': 'model', 'pkg/state.sqlite.onnx': 'database', 'pkg/backup.pt': 'model',
                 'pkg/Backup/x.pt': 'backup', 'pkg/x.mlmodel.pem': 'model', 'pkg/x.mlmodel.db': 'database',
                 'pkg/models/data.bin': 'model', 'pkg/node_modules/foo/x.pt': 'model', 'x.onnx': 'model'}
        cases.update({f'{folder}/x.pt': 'model' for folder in self.module.MODEL_DIRS})
        cases.update({'pkg/' + pattern.replace('*', 'x') + ('.pt' if pattern.endswith('*') else ''):
                      'model' if pattern.endswith('*') else 'secret'
                      for pattern in self.module.NEVER_EXEMPT})
        for i, (rel, label) in enumerate(cases.items()):
            with self.subTest(rel):
                root = self.home / str(i) / '.venv'
                self.wheel(root / 'lib/python3.12/site-packages', {rel: self.torch_save_bytes()})
                self.check_evaluation(self.entry(root), 'contains ' + label)
        for root, kind in ((self.js_checkout('js'), 'build-output'), (self.home / '.cache/pip', 'cache'),
                           (self.home / 'other/dist', 'build-output')):
            with self.subTest(root.name):
                self.wheel(root / 'lib/python3.12/site-packages', {self.MODEL_REL: self.torch_save_bytes()})
                self.check_evaluation(self.entry(root, kind), 'contains model')

    def test_names_venv_model_and_backup_external_links(self):
        for rel in ('pkg/backup.sh', 'pkg/network.onnx'):
            with self.subTest(rel):
                root = self.home / Path(rel).stem / '.venv'
                site = root / 'lib/python3.12/site-packages'
                self.wheel(site, {rel: b'package bytes'})
                outside = root.parent / 'outside'
                os.link(site / rel, outside)
                applied = self.apply_with([self.entry(root)])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(root.exists())
                self.assertEqual(outside.read_bytes(), b'package bytes')

    def test_names_venv_model_change_after_preview(self):
        root = self.home / 'project/.venv'
        site = root / 'lib/python3.12/site-packages'
        self.wheel(site, {self.MODEL_REL: self.torch_save_bytes()})
        entry = self.entry(root)
        preview = self.eligible(entry)
        victim = site / self.MODEL_REL
        before = victim.stat()
        changed = victim.read_bytes()[::-1]
        victim.write_bytes(changed)
        os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('tree or verdict changed since preview', result.stdout + result.stderr)
        self.assertEqual(victim.read_bytes(), changed)

    def test_names_backup_and_id_twins_still_refuse(self):
        cases = [
            ('id_rsa', 'better-sqlite3/id_rsa', 'contains secret (better-sqlite3/id_rsa)'),
            ('id_ed25519', 'better-sqlite3/keys/id_ed25519', 'contains secret (better-sqlite3/keys/id_ed25519)'),
            ('backup.db', 'better-sqlite3/backup.db', 'contains database (better-sqlite3/backup.db)'),
            ('backup.sql', 'better-sqlite3/backup.sql', 'contains backup (better-sqlite3/backup.sql)'),
            ('x.backup', 'better-sqlite3/x.backup', 'contains backup (better-sqlite3/x.backup)'),
            ('backup.tar.gz', 'better-sqlite3/backup.tar.gz', 'contains backup (better-sqlite3/backup.tar.gz)'),
            ('a Backup folder in a package', 'better-sqlite3/lib/Backup/index.js', 'contains backup (better-sqlite3/lib/Backup)'),
            ('a backups folder in a package', 'better-sqlite3/backups/index.js', 'contains backup (better-sqlite3/backups)'),
            ('a backup source outside any package', 'backup.js', 'contains backup (backup.js)'),
            ('an id_ source outside any package', 'id_token.py', 'contains secret (id_token.py)'),
            ('a key in a cleared backup source', 'better-sqlite3/lib/methods/backup.js', 'contains PEM private key'),
        ]
        for index, (label, rel, needle) in enumerate(cases):
            with self.subTest(label):
                modules = self.put_tree(self.node_modules_row(f'backup-twin{index}'), {
                    'better-sqlite3/package.json': '{}', 'better-sqlite3/lib/methods/backup.js': 'module.exports = 1;\n'})
                data = self.KEY_PEM if 'PEM' in needle else b'x'
                self.put_tree(modules, {rel: data})
                self.assert_refused(self.entry(modules), needle)
        with self.subTest('an id_ name in a venv outside site-packages'):
            venv = self.put_tree(self.home / 'py-twin/.venv', {'bin/id_tool.py': 'x'})
            self.assert_refused(self.entry(venv), 'contains secret (bin/id_tool.py)')

    def test_names_db_script_in_dependency(self):
        script = 'startVitestModuleRunner.DB-7oCpn.js'
        modules = self.js_checkout('runner')
        self.put_tree(modules, {'pkg/package.json': '{}', 'pkg/' + script: 'export {}'})
        applied = self.apply_with([self.entry(modules)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(modules.exists())

    def test_names_db_script_change_after_preview_refuses(self):
        modules = self.js_checkout('changed-runner')
        script = 'pkg/runner.db-hash.js'
        self.put_tree(modules, {'pkg/package.json': '{}', script: 'one'})
        entry = self.entry(modules)
        preview = self.eligible(entry)
        victim = modules / script
        before = victim.stat()
        victim.write_text('two')
        os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        changed = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('tree or verdict changed since preview', changed.stdout + changed.stderr)
        self.assertEqual(victim.read_text(), 'two')

    def test_names_db_script_limits(self):
        script = 'runner.db-hash.js'
        for i, path in enumerate(('pkg/x.db-wal', 'pkg/x.db-shm', 'pkg/x.db-journal', 'pkg/x.db-old',
                                  'pkg/' + script + '/child', 'pkg/token.db-hash.js', script)):
            with self.subTest(path):
                root = self.js_checkout(f'runner{i}')
                self.put_tree(root, {'pkg/package.json': '{}', path: 'x'})
                self.assert_refused(self.entry(root), 'contains database')
        root = self.js_checkout('unsafe')
        self.put_tree(root, {'pkg/package.json': '{}', 'pkg/' + script: self.KEY_PEM})
        self.assert_refused(self.entry(root), 'contains PEM private key')

    def test_names_apply_removes_a_proven_node_modules(self):
        modules = self.node_modules_with_links('apply')
        applied = self.apply_with([self.entry(modules)])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(modules.exists())
        self.assertTrue((modules.parent / 'package.json').exists())

    def test_names_apply_refuses_a_cleared_file_rewritten_in_place(self):
        # The scan read the file clean; a same-size rewrite with the mtime put back keeps the stat-only tree
        # identity. Apply must still stop: the cleared file is bound by its unlink key (ctime) from the scan.
        modules = self.node_modules_with_links('race')
        victim = modules / 'css-tree/lib/tokenizer/index.js'
        victim.write_bytes(b'export const tokenize = 1;\n'.ljust(256, b' '))
        before = victim.stat()

        def rewrite():
            with open(victim, 'r+b') as handle:
                handle.write(self.KEY_PEM.ljust(256, b'A'))
            os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        applied = self.apply_with([self.entry(modules)], patches=[self.unused_hook(2, rewrite)])
        self.assertEqual(applied.returncode, 1, applied.stdout + applied.stderr)
        self.assertTrue(victim.exists(), 'a file rewritten after its scan was removed')
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

    def test_names_node_modules_must_prove_its_checkout(self):
        def outside():
            return self.put_tree(self.home / 'loose/node_modules', {'left-pad/package.json': '{}'})

        def outside_next():
            return self.put_tree(self.home / 'site/.next', {'BUILD_ID': 'x'})

        def tracked():
            modules = self.node_modules_row('tracked')
            subprocess.run(['git', '-C', str(modules.parent), 'add', '-f', 'node_modules/css-tree/package.json'],
                           check=True, env=self.module.git_env())
            return modules

        cases = [
            ('outside any checkout', outside, 'node_modules is outside any Git checkout'),
            ('a tracked file inside', tracked, 'Git tracks files in this node_modules'),
            ('not ignored, with files', lambda: self.put_tree(self.js_checkout('open', ignore=False), {'a/package.json': '{}'}),
             'this node_modules holds files Git does not ignore'),
            ('not ignored, empty', lambda: self.js_checkout('empty', ignore=False), 'Git does not ignore this node_modules'),
            ('nothing beside it', lambda: self.js_checkout('bare', manifest=None),
             'nothing beside this node_modules says how to make it again'),
            ('.next outside any checkout', outside_next, '.next is outside any Git checkout'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(make(), checkout=make not in (outside, outside_next)), needle)
        self.eligible(self.entry(self.js_checkout('locked', manifest='bun.lock')))

    def test_names_next_pages_bound_and_removed(self):
        root = self.js_checkout('routes', '.next')
        page = 'server/app/tools/1password.html'
        self.put_tree(root, {page: 'one', 'server/pages/token.meta': '{}',
                             'server/app/secret.rsc': 'x', 'server/app/credentials.body': 'x'})
        entry = self.entry(root)
        preview = self.eligible(entry)
        victim = root / page
        before = victim.stat()
        victim.write_text('two')
        os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        changed = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('tree or verdict changed since preview', changed.stdout + changed.stderr)
        applied = self.apply_with([entry])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(root.exists())

    def test_names_next_page_in_cleared_subfolder_refuses(self):
        root = self.js_checkout('nested-page', '.next')
        package = 'server/app/node_modules/pkg'
        page = package + '/tokens/password.html'
        self.put_tree(root, {package + '/package.json': '{}', page: 'page'})
        self.assert_refused(self.entry(root), f'and {page} is not one')

    def test_names_next_pages_limits(self):
        for i, path in enumerate(('static/password.html', 'server/password.html', 'server/app/token.json',
                                  'server/pages/token.txt', 'server/app/token.env', 'server/app/token',
                                  'server/app/id_token.html', 'server/app/token.html/child')):
            with self.subTest(path):
                root = self.js_checkout(f'webroot{i}', '.next')
                self.assert_refused(self.entry(self.put_tree(root, {path: 'x'})), 'contains secret')
        path = 'server/app/password.html'
        root = self.js_checkout('wrong-root', 'dist')
        self.assert_refused(self.entry(self.put_tree(root, {path: 'x'})), 'contains secret')
        root = self.js_checkout('bad-page', '.next')
        self.assert_refused(self.entry(self.put_tree(root, {path: self.KEY_PEM})), 'contains PEM private key')

    def test_names_next_route_cache_bound_and_removed(self):
        root = self.js_checkout('route-cache', '.next')
        prefix = f"server/route-cache/APP_PAGE/{'ab' * 32}/$/golems/skills/1password"
        pages = [f'{prefix}.{ext}' for ext in ('html', 'meta', 'rsc')]
        self.put_tree(root, dict.fromkeys(pages, 'one'))
        self.put_tree(root, {f"server/route-cache/PAGES/{'0' * 64}/$/token.body": 'x'})
        entry = self.entry(root)
        for page in pages:
            with self.subTest(page):
                preview = self.eligible(entry)
                victim = root / page
                before = victim.stat()
                victim.write_text('two')
                os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
                changed = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertIn('tree or verdict changed since preview', changed.stdout + changed.stderr)
        applied = self.apply_with([entry])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertFalse(root.exists())

    def test_names_next_route_cache_limits(self):
        digest = 'ab' * 32
        prefix = f'server/route-cache/APP_PAGE/{digest}/$/'
        page = prefix + 'token.html'
        for i, path in enumerate((prefix + 'token.json', prefix + 'token.env', prefix + 'token',
                                  page.replace(digest, digest[:-1]), page.replace(digest, digest + 'a'),
                                  page.replace(digest, digest.upper()), page.replace(digest, 'g' * 64),
                                  page.replace('$/', ''), page.replace('$/', 'other/'),
                                  page.replace('APP_PAGE', 'UNKNOWN'), page.replace('APP_PAGE', 'APP_ROUTE'))):
            with self.subTest(path):
                root = self.js_checkout(f'cache{i}', '.next')
                self.assert_refused(self.entry(self.put_tree(root, {path: 'x'})), 'contains secret')
        root = self.js_checkout('outside-cache', 'dist')
        self.assert_refused(self.entry(self.put_tree(root, {page: 'x'})), 'contains secret')
        root = self.js_checkout('bad-cache', '.next')
        self.assert_refused(self.entry(self.put_tree(root, {page: self.KEY_PEM})), 'contains PEM private key')
        root = self.js_checkout('linked-cache', '.next')
        self.put_tree(root, {prefix + 'index.html': 'x'})
        (root / page).symlink_to('index.html')
        self.assert_refused(self.entry(root), 'contains secret')

    def test_names_next_chunks_pass_and_twins_refuse(self):
        chunk = 'dev/server/chunks/node_modules_@vercel_oidc_dist_token_1o4m7ms78h_w1.js'
        self.eligible(self.entry(self.put_tree(self.js_checkout('web', '.next'), {chunk: 'export {}', chunk + '.map': '{}'})))
        cases = [
            ('key in a chunk', chunk, self.KEY_PEM, 'contains PEM private key'),
            ('token.json in server', 'server/token.json', '{}', 'contains secret (server/token.json)'),
            ('a page outside chunks', 'server/app/token.js', 'x', 'contains secret (server/app/token.js)'),
        ]
        for index, (label, rel, data, needle) in enumerate(cases):
            with self.subTest(label):
                self.assert_refused(self.entry(self.put_tree(self.js_checkout(f'web{index}', '.next'), {rel: data})), needle)

    def venv_row(self, rel='py/.venv'):
        site = 'lib/python3.12/site-packages'
        return self.put_tree(self.home / rel, {
            f'{site}/certifi-2026.1.1.dist-info/RECORD': 'certifi/cacert.pem,,\n',
            f'{site}/certifi/__init__.py': '',
            f'{site}/certifi/cacert.pem': b'# Issuer: CN=Fixture Root\n' + self.pem(self.certificate_der()) * 2,
            f'{site}/tokenizers/__init__.py': '',
            f'{site}/tokenizers/tokenizers.pyi': 'class Tokenizer: ...\n',
        })

    def test_names_venv_certificates_pass_and_twins_refuse(self):
        self.eligible(self.entry(self.venv_row()))
        pem = 'lib/python3.12/site-packages/certifi/cacert.pem'
        cases = [
            ('a private key named cacert.pem', self.KEY_PEM),
            ('a certificate and a private key', self.pem(self.certificate_der()) + self.KEY_PEM),
            ('a key shape under a CERTIFICATE label', self.pem(self.key_der())),
            ('a public key, not a certificate', self.pem(self.certificate_der(), b'PUBLIC KEY')),
            ('no certificate at all', b'# empty\n'),
        ]
        for index, (label, data) in enumerate(cases):
            with self.subTest(label):
                venv = self.venv_row(f'py{index}/.venv')
                (venv / pem).write_bytes(data)
                self.assert_refused(self.entry(venv), f'({pem})')

    def swiftpm_build_row(self, rel):
        record = 'arm64-apple-macosx/debug/index/store/v5/records/5A/NSURLCredential.h-19L78X3TZKB5A'
        return self.put_tree(self.home / rel, {record: b'\x00IDXR' + b'NSURLCredential' * 4,
                                          'arm64-apple-macosx/debug/index/store/v5/units/main.o-1Q2W3E4R5T6Y': b'\x00'})

    def test_names_swiftpm_index_records_pass_and_twins_refuse(self):
        self.eligible(self.entry(self.swiftpm_build_row('app/.build')))
        self.eligible(self.entry(self.swiftpm_build_row('app/Packages/Core/.build')))
        records = 'arm64-apple-macosx/debug/index/store/v5/records'
        cases = [
            ('a key inside a record', f'{records}/5A/LASecret.h-OR63I80WKQ5A', self.KEY_PEM, 'contains PEM private key'),
            ('a record in the wrong bucket', f'{records}/QQ/NSURLCredential.h-19L78X3TZKB5A', b'x', 'contains secret'),
            ('a record without a hash', f'{records}/5A/NSURLCredential.h', b'x', 'contains secret'),
            ('token.json beside the index', 'arm64-apple-macosx/debug/token.json', b'{}', 'contains secret'),
        ]
        for index, (label, rel, data, needle) in enumerate(cases):
            with self.subTest(label):
                build = self.swiftpm_build_row(f'app{index}/.build')
                self.put_tree(build, {rel: data})
                self.assert_refused(self.entry(build), needle)

    def homebrew_row(self):
        crates = 'cargo_cache/registry/src/index.crates.io-1949cf8c6b5b557f'
        return self.put_tree(self.home / 'Library/Caches/Homebrew', {
            f'{crates}/cc-1.11.3/Cargo.toml': '[package]\n',
            f'{crates}/cc-1.11.3/src/parallel/job_token.rs': 'pub struct JobToken;\n',
            f'{crates}/windows-sys-0.61.2/Cargo.toml': '[package]\n',
            f'{crates}/windows-sys-0.61.2/src/Windows/Win32/Security/Credentials/mod.rs': 'pub mod x {}\n',
        })

    def test_names_homebrew_crates_pass_and_twins_refuse(self):
        cache = self.homebrew_row()
        self.eligible(self.entry(cache, 'cache'))
        crates = 'cargo_cache/registry/src/index.crates.io-1949cf8c6b5b557f'
        cases = [
            ('a key in a crate source', f'{crates}/cc-1.11.3/src/token_key.rs', self.KEY_PEM,
             'contains PEM private key'),
            ('a crate without Cargo.toml', f'{crates}/loose-0.1.0/src/token.rs', 'x',
             f'contains secret ({crates}/loose-0.1.0/src/token.rs)'),
            ('a word file outside the registry', 'downloads/token.rs', 'x', 'contains secret (downloads/token.rs)'),
        ]
        for label, rel, data, needle in cases:
            with self.subTest(label):
                path = self.put_tree(cache, {rel: data}) / rel
                self.assert_refused(self.entry(cache, 'cache'), needle)
                path.unlink()

    def test_names_homebrew_parts_go_one_by_one(self):
        cache = self.put_tree(self.homebrew_row(), {'downloads/x.tar.gz': 'x', 'pip_cache/http-v2/a/b': 'x',
                                                    'pip_cache/wheels/tokenizers-1.whl': 'x'})
        result = self.apply_with([self.entry(cache / part, 'cache')
                                  for part in ('downloads', 'cargo_cache', 'pip_cache/http-v2')])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([str(path.relative_to(cache)) for path in cache.rglob('*')],
                         ['pip_cache', 'pip_cache/wheels', 'pip_cache/wheels/tokenizers-1.whl'])

    def test_names_homebrew_part_keeps_its_own_refusal(self):
        cache = self.put_tree(self.homebrew_row(), {'pip_cache/wheels/tokenizers-1.whl': 'x', 'downloads/token.rs': 'x'})
        self.assert_refused(self.entry(cache, 'cache'), 'contains secret (')
        self.assert_refused(self.entry(cache / 'downloads', 'cache'), 'contains secret (token.rs)')
        for part in ('pip_cache', 'pip_cache/wheels', 'cargo_cache/registry'):
            self.assert_refused(self.entry(cache / part, 'cache'), 'closed cache list')

    def test_names_homebrew_backup_of_links_refuses_with_advice(self):
        cache = self.homebrew_row()
        (cache / 'Backup').mkdir()
        os.symlink('../downloads/x.tar.gz', cache / 'Backup' / 'x')
        result = self.assert_refused(self.entry(cache, 'cache'), 'contains backup (Backup)')
        self.assertIn('have the owner remove that one folder by hand', result.stdout)

    def test_names_bun_cache_passes_and_twins_refuse(self):
        cache = self.put_tree(self.home / '.bun/install/cache', {
            '.bunx-501/typescript@latest/node_modules/typescript/package.json': '{}',
            '.bunx-501/typescript@latest/node_modules/typescript/enums/tokenFlags.d.ts': 'export {};\n',
            'gtoken@8.0.0@@@1/package.json': '{}',
            'gtoken@8.0.0@@@1/build/index.js': 'module.exports = 1;\n',
            '@alcalzone/ansi-tokenize@0.1.3@@@1/package.json': '{}',
            '@alcalzone/ansi-tokenize@0.1.3@@@1/build/tokenize.js.map': '{}',
        })
        (cache / '@alcalzone/ansi-tokenize').mkdir()
        os.symlink('../ansi-tokenize@0.1.3@@@1', cache / '@alcalzone/ansi-tokenize/0.1.3@@@1')
        self.eligible(self.entry(cache, 'cache'))
        cases = [
            ('a version folder holding a file', '@alcalzone/ansi-tokenize/notes', 'x',
             'contains secret (@alcalzone/ansi-tokenize)'),
            ('tokens.json in a package', 'gtoken@8.0.0@@@1/tokens.json', '{}', 'contains secret (gtoken@8.0.0@@@1/tokens.json)'),
            ('a package folder without package.json', 'secret-thing@1.0.0@@@1/index.js', 'x',
             'contains secret (secret-thing@1.0.0@@@1)'),
        ]
        for label, rel, data, needle in cases:
            with self.subTest(label):
                path = self.put_tree(cache, {rel: data}) / rel
                self.assert_refused(self.entry(cache, 'cache'), needle)
                path.unlink()
                if path.parent.name.endswith('@@@1') and not any(path.parent.iterdir()):
                    path.parent.rmdir()

    def test_names_swiftpm_collection_cache(self):
        db = 'package-collection.db'
        cache = self.put_tree(self.home / 'Library/Caches/org.swift.swiftpm', {
            db: b'SQLite format 3\0', db + '-wal': b'', db + '-shm': b'index'})
        entry = self.entry(cache, 'cache')
        preview = self.eligible(entry)
        victim = cache / (db + '-shm')
        before = victim.stat()
        victim.write_bytes(b'other')
        os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        result = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertIn('tree or verdict changed since preview', result.stdout + result.stderr)
        self.assertTrue(victim.exists())

    def test_names_swiftpm_collection_limits(self):
        db = 'package-collection.db'
        cache = self.home / 'Library/Caches/org.swift.swiftpm'
        for root, rel in ((cache, 'manifests/' + db), (cache, 'other.db'), (cache, db + '-journal'),
                          (cache, db + '-wal'), (self.home / 'Library/Caches/Homebrew', db),
                          (self.home / 'Library/Caches/Homebrew/org.swift.swiftpm', db),
                          (cache.parent, db)):
            with self.subTest(root=root, rel=rel):
                path = self.put_tree(root, {rel: b'SQLite format 3\0'}) / rel
                self.assert_refused(self.entry(root, 'cache'), 'database' if root == cache or root.name == 'Homebrew'
                                    else 'closed cache list')
                path.unlink()
        self.put_tree(cache, {db: b'handwritten text'})
        self.assert_refused(self.entry(cache, 'cache'), 'missing SQLite header')
        (cache / 'alias').hardlink_to(cache / db)
        self.assert_refused(self.entry(cache, 'cache'), 'linked package collection file')
        (cache / 'alias').unlink()
        self.put_tree(cache, {db: b'SQLite format 3\0' + self.KEY_PEM})
        self.assert_refused(self.entry(cache, 'cache'), 'contains PEM private key')
        (cache / db).unlink()
        (cache / db).symlink_to('absent')
        self.assert_refused(self.entry(cache, 'cache'), 'contains database')

    def test_names_swiftpm_cache_own_manifest_index_passes(self):
        cache = self.put_tree(self.home / 'Library/Caches/org.swift.swiftpm', {
            'manifests/manifest.db': b'SQLite format 3\x00', 'manifests/manifest.db-wal': b'',
            'manifests/ManifestLoading/x.json': '{}'})
        self.eligible(self.entry(cache, 'cache'))
        for rel in ('manifests/other.db', 'repositories/manifest.db', 'manifest.db'):
            with self.subTest(rel):
                path = self.put_tree(cache, {rel: b'SQLite format 3\x00'}) / rel
                self.assert_refused(self.entry(cache, 'cache'), f'contains database ({rel})')
                path.unlink()

    # Review round 1 (fixes). Each case below passed on the round-1 head.
    def test_names_certificate_files_hold_certificates_alone(self):
        site = 'lib/python3.12/site-packages'
        cert = self.pem(self.certificate_der())
        not_a_certificate = bytes.fromhex('3009300302010130000300')  # SEQ{SEQ{INT}, SEQ, BIT STRING}: no tbs fields
        # The outer shape right (an algorithm OID, a signature), but the tbsCertificate holds a serial alone.
        hollow = self.der(0x30, self.der(0x30, self.der(0x02, b'\x01'))
                          + self.der(0x30, self.der(0x06, b'\x2a\x86\x48\xce\x3d\x04\x03\x02')) + self.der(0x03, b'\x00\x11'))
        armor = b'---- BEGIN SSH2 ENCRYPTED ' + b'PRIVATE KEY ----\nAAAAfixture\n---- END SSH2 ENCRYPTED ' + b'PRIVATE KEY ----\n'
        lower = b'-----BEGIN ' + b'private key-----\nMIIBfixture\n-----END ' + b'private key-----\n'
        passing = [
            ('a .crt bundle', 'certifi/cacert.crt', b'# Issuer: CN=Fixture\n\n' + cert + cert),
            ('a DER .cer', 'certifi/root.cer', self.certificate_der()),
        ]
        for index, (label, rel, data) in enumerate(passing):
            with self.subTest(label):
                self.eligible(self.entry(self.put_tree(self.venv_row(f'cert-ok{index}/.venv'), {f'{site}/{rel}': data})))
        cases = [
            ('a block that is no certificate', 'certifi/cacert.pem', cert + self.pem(not_a_certificate),
             'holds a block that does not decode to a certificate'),
            ('a block with a hollow tbsCertificate', 'certifi/cacert.pem', self.pem(hollow),
             'holds a block that does not decode to a certificate'),
            ('a DER .cer that is no certificate', 'certifi/root.cer', not_a_certificate,
             'is neither PEM certificate blocks nor one DER certificate'),
            ('text between blocks', 'certifi/cacert.pem', cert + b'notes: rotate yearly\n' + cert,
             'holds text outside the certificate blocks that is not a # comment line'),
            ('an SSH2 four-dash key armor', 'certifi/cacert.pem', cert + armor, 'names a private key'),
            ('a lower-case key armor', 'certifi/cacert.pem', cert + lower, 'names a private key'),
            ('a commented armor with no END', 'certifi/cacert.pem', cert + b'# -----BEGIN PGP MESSAGE-----\n',
             'holds an unterminated PEM block or PEM armor outside a block'),
            ('a key in a .crt', 'certifi/cacert.crt', self.KEY_PEM, 'contains PEM private key'),
            ('a key beside a certificate in a .cer', 'certifi/root.cer', cert + self.KEY_PEM, 'contains PEM private key'),
        ]
        for index, (label, rel, data, needle) in enumerate(cases):
            with self.subTest(label):
                venv = self.put_tree(self.venv_row(f'cert{index}/.venv'), {f'{site}/{rel}': data})
                result = self.assert_refused(self.entry(venv), f'({site}/{rel})')
                self.assertIn(needle, result.stdout)

    def test_names_every_file_below_a_word_package_folder_is_scanned(self):
        cases = [
            ('a key in index.js of a pnpm entry', '.pnpm/js-tokens@4.0.0/node_modules/js-tokens/index.js', self.KEY_PEM,
             'contains PEM private key (.pnpm/js-tokens@4.0.0/node_modules/js-tokens/index.js)'),
            ('a token in a scoped package', '@alcalzone/ansi-tokenize/build/index.js', self.TOKEN,
             'contains provider token (@alcalzone/ansi-tokenize/build/index.js)'),
            ('a key in a data file', '@alcalzone/ansi-tokenize/build/data.json', self.KEY_PEM, 'contains PEM private key'),
        ]
        for index, (label, rel, data, needle) in enumerate(cases):
            with self.subTest(label):
                modules = self.put_tree(self.node_modules_with_links(f'below{index}'), {rel: data})
                self.assert_refused(self.entry(modules), needle)
        modules = self.node_modules_with_links('below-bound')
        out = {}
        with self.module.check_path(modules, self.home) as bound:
            self.module.inspect_tree(bound, self.home, None, name_rules='build-output', name_out=out)
        for rel in ('.pnpm/js-tokens@4.0.0/node_modules/js-tokens/index.js', '@alcalzone/ansi-tokenize/build/index.js',
                    '.pnpm/js-tokens@4.0.0/node_modules/js-tokens/package.json'):
            self.assertIn(rel, out['proofs'], 'a file below a cleared folder is not bound')

    def test_names_preview_binds_the_cleared_bytes(self):
        # A clean edit that keeps the size, with the time stamp put back, keeps the stat-only tree identity.
        modules = self.node_modules_with_links('bytes')
        victim = modules / 'css-tree/lib/tokenizer/index.js'
        victim.write_bytes(b"export const note = 'only edit';\n")
        entry = self.entry(modules)
        preview = self.run_tool([entry])
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
        before = victim.stat()
        with open(victim, 'r+b') as handle:
            handle.write(b"export const note = 'different';\n")
        os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
        applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn('tree or verdict changed since preview', applied.stdout + applied.stderr)
        self.assertTrue(victim.exists(), 'a cleared file with other bytes than the preview read was removed')

    def test_names_cleared_files_know_more_token_shapes(self):
        tokens = [b'sk' + b'_live_' + b'fixture0123456789AB', b'rk' + b'_live_' + b'fixture0123456789AB',
                  b'np' + b'm_' + b'fixture0123456789abcdefghijklmnopqrs', b'h' + b'f_' + b'fixture0123456789abcdefghijklmn']
        for index, token in enumerate(tokens):
            with self.subTest(token[:3]):
                modules = self.put_tree(self.node_modules_with_links(f'shape{index}'),
                                        {'css-tree/lib/tokenizer/index.js': b'const k = "' + token + b'";\n'})
                result = self.assert_refused(self.entry(modules), 'contains provider token (css-tree/lib/tokenizer/index.js)')
                self.assertNotIn('fixture0123456789', result.stdout, 'credential bytes leaked')
                self.assertIsNone(self.module.credential_hit(token), 'the other kinds keep their own scan')
        with self.subTest('a token across a read boundary'):
            modules = self.node_modules_with_links('shape-edge')
            edge = self.module.SCAN_CHUNK - 6
            self.put_tree(modules, {'css-tree/lib/tokenizer/index.js': b'/' * edge + b' ' + tokens[2] + b'\n'})
            self.assert_refused(self.entry(modules), 'contains provider token')

    def test_names_index_records_and_chunks_need_their_real_places(self):
        cases = [
            ('a units folder outside an index store', 'ir/dist', 'notes/v5/units/passwords.txt-ABCDEFGH'),
            ('an index store outside a .build', 'ir2/dist', 'index/store/v5/units/password.h-ABCDEFGH'),
            ('a records bucket outside an index store', 'ir3/.build', 'arm64/debug/notes/v5/records/GH/password.h-ABCDEFGH'),
            ('a units folder in a .build outside an index store', 'ir4/.build', 'arm64/debug/notes/v5/units/password.h-ABCDEFGH'),
            ('chunks of a .next inside another folder', 'nc/dist', '.next/chunks/secret-notes.md'),
        ]
        for label, root, rel in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(self.put_tree(self.home / root, {rel: b'x'})), f'contains secret ({rel})')
        self.eligible(self.entry(self.put_tree(self.home / 'ir-ok/.build', {
            'debug/index/store/v7/units/password.h-ABCDEFGH': b'\x00'})))

    def test_names_cleared_files_must_be_untracked(self):
        def tracked(rel, name, files, add):
            folder = self.put_tree(self.js_checkout(rel, name), files)
            subprocess.run(['git', '-C', str(folder.parent), 'add', '-f', f'{name}/{add}'], check=True,
                           env=self.module.git_env())
            return folder
        site = 'lib/python3.12/site-packages'
        cases = [
            ('a dist', lambda: tracked('trk-dist', 'dist', {'node_modules/foo/package.json': '{}',
                                                            'node_modules/foo/token.js': 'x'}, 'node_modules/foo/token.js'),
             'Git tracks files in this dist'),
            ('a .venv', lambda: tracked('trk-venv', '.venv', {f'{site}/google_auth-2.0.dist-info/RECORD': '',
                                                              f'{site}/google/oauth2/id_token.py': 'x'},
                                        f'{site}/google/oauth2/id_token.py'),
             'Git tracks files in this .venv'),
        ]
        for label, make, needle in cases:
            with self.subTest(label):
                self.assert_refused(self.entry(make()), needle)
        with self.subTest('a cache'):
            cache = self.put_tree(self.js_checkout('.npm', '_cacache'), {
                'node_modules/foo/package.json': '{}', 'node_modules/foo/token.js': 'x'})
            self.eligible(self.entry(cache, 'cache'))
            self.fixture_git('-C', cache.parent, 'add', '-f', '_cacache/node_modules/foo/token.js')
            self.assert_refused(self.entry(cache, 'cache'),
                                'Git tracks node_modules/foo/token.js, which only the name rules would clear')
        self.eligible(self.entry(self.put_tree(self.js_checkout('trk-ok', 'dist'), {
            'node_modules/foo/package.json': '{}', 'node_modules/foo/token.js': 'x'})))

    def test_cache_checks_again_just_before_removing(self):
        for name in ('index.js', 'current'):
            with self.subTest(name=name):
                self.new_home(f'cache-{name}')
                cache = self.put_tree(self.js_checkout('.npm', '_cacache'), {
                    'node_modules/js-tokens/package.json': '{}', 'node_modules/js-tokens/index.js': 'x'})
                package = cache / 'node_modules/js-tokens'
                (package / 'current').symlink_to('index.js')

                def track():
                    self.fixture_git('-C', cache.parent, 'add', '-f', package / name)

                result = self.apply_with([self.entry(cache, 'cache')], patches=[self.unused_hook(2, track)])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f'Git tracks node_modules/js-tokens/{name}', result.stderr)
                self.assertEqual((package / 'current').read_text(), 'x')

    def test_names_hard_links_in_the_tree_are_bound_together(self):
        # Two names of one inode, one cleared and scanned, one plain: apply must finish, in either order.
        for label, plain, cleared in (('plain name first', 'a/index.js', 'b/lib/token.js'),
                                      ('cleared name first', 'b/index.js', 'a/lib/token.js')):
            with self.subTest(label):
                modules = self.put_tree(self.js_checkout(f'link-{label[:5]}'), {
                    'a/package.json': '{}', 'b/package.json': '{}', plain: 'module.exports = 1;\n'})
                (modules / cleared).parent.mkdir(parents=True, exist_ok=True)
                os.link(modules / plain, modules / cleared)
                applied = self.apply_with([self.entry(modules)])
                self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertFalse(modules.exists(), 'apply stopped half way')
        with self.subTest('a link into a store outside the tree'):
            store = self.put_tree(self.home / 'store', {'files/ab': 'module.exports = 2;\n'})
            modules = self.put_tree(self.js_checkout('link-store'), {'a/package.json': '{}'})
            os.link(store / 'files/ab', modules / 'a/token.js')
            applied = self.apply_with([self.entry(modules)])
            self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertFalse(modules.exists())
            self.assertTrue((store / 'files/ab').exists())

    def test_names_package_root_must_be_inside_the_walk(self):
        # A dist inside a package: the package.json above the walk proves nothing, and the dist's own does not
        # make it a package.
        dist = self.put_tree(self.home / 'proj/node_modules/foo', {'package.json': '{}'}) / 'dist'
        self.put_tree(dist, {'package.json': '{}', 'token.js': 'x'})
        self.assert_refused(self.entry(dist), 'contains secret (token.js)')

    # Review round 2 (fixes). Each case below passed on the round-2 head.
    def test_names_swiftpm_cache_own_index_is_read_and_bound(self):
        # The exact-path exception ends where every cleared file does: scan, digest, unlink binding.
        for rel in ('manifests/manifest.db', 'manifests/manifest.db-wal', 'manifests/manifest.db-shm'):
            with self.subTest(rel):
                cache = self.home / 'Library/Caches/org.swift.swiftpm'
                shutil.rmtree(cache, ignore_errors=True)
                victim = self.put_tree(cache, {rel: b'SQLite format 3\x00' + b'only edit'}) / rel
                entry = self.entry(cache, 'cache')
                preview = self.run_tool([entry])
                self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
                before = victim.stat()
                with open(victim, 'r+b') as handle:
                    handle.seek(-9, os.SEEK_END)
                    handle.write(b'different')
                os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
                applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
                self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
                self.assertIn('tree or verdict changed since preview', applied.stdout + applied.stderr)
                self.assertTrue(victim.exists(), 'an index with other bytes than the preview read was removed')
        with self.subTest('a key in the index'):
            cache = self.home / 'Library/Caches/org.swift.swiftpm'
            shutil.rmtree(cache, ignore_errors=True)
            self.put_tree(cache, {'manifests/manifest.db': b'SQLite format 3\x00' + self.KEY_PEM})
            self.assert_refused(self.entry(cache, 'cache'), 'contains PEM private key (manifests/manifest.db)')

    def test_names_links_below_a_cleared_folder_are_checked(self):
        def package(rel, pkg, name='dist'):
            dist = self.put_tree(self.js_checkout(rel, name), {
                f'node_modules/{pkg}/package.json': '{}', f'node_modules/{pkg}/index.js': 'module.exports = 1;\n'})
            os.symlink('index.js', dist / f'node_modules/{pkg}/current')
            return dist

        for index, pkg in enumerate(('js-tokens', '@alcalzone/ansi-tokenize')):
            with self.subTest(f'a modified tracked link in {pkg}'):
                self.new_home(f'link-trk{index}')
                cache = package('.npm', pkg, '_cacache')
                self.fixture_git('-C', cache.parent, 'add', '-f', f'_cacache/node_modules/{pkg}/current')
                (cache / f'node_modules/{pkg}/current').unlink()
                os.symlink('package.json', cache / f'node_modules/{pkg}/current')
                self.assert_refused(self.entry(cache, 'cache'), f'Git tracks node_modules/{pkg}/current')
        with self.subTest('a retargeted untracked link changes the preview digest'):
            dist = package('link-untracked', 'js-tokens')
            link = dist / 'node_modules/js-tokens/current'

            def digest():
                out = {}
                with self.module.check_path(dist, self.home) as bound:
                    self.module.inspect_tree(bound, self.home, None, name_rules='build-output', name_out=out)
                return out.get('digest')
            first = digest()
            link.unlink()
            os.symlink('package.json', link)
            self.assertNotEqual(digest(), first, 'a link target is not bound in the preview digest')
        with self.subTest('apply stops on a retargeted untracked link'):
            dist = package('link-apply', 'js-tokens')
            entry = self.entry(dist)
            preview = self.run_tool([entry])
            self.assertEqual(self.verdicts(preview), ['ELIGIBLE'], preview.stdout + preview.stderr)
            link = dist / 'node_modules/js-tokens/current'
            link.unlink()
            os.symlink('package.json', link)
            applied = self.run_tool([entry], '--apply', '--preview', self.preview_id(preview))
            self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertTrue(dist.exists())

    def test_names_bun_and_scope_shapes_count_only_in_their_slots(self):
        cases = [
            ('a word @scope folder in a dist', {'@secret-plans/mine/package.json': '{}', '@secret-plans/mine/plan.md': 'x'},
             'contains secret (@secret-plans)'),
            ('a bun-shaped word folder in a dist', {'secret-notes@1@@@1/package.json': '{}',
                                                    'secret-notes@1@@@1/plan.md': 'x'},
             'contains secret (secret-notes@1@@@1)'),
            ('a word file in a bun-shaped folder in a dist', {'left@1@@@1/package.json': '{}', 'left@1@@@1/token.js': 'x'},
             'contains secret (left@1@@@1/token.js)'),
        ]
        for index, (label, files, needle) in enumerate(cases):
            with self.subTest(label):
                self.assert_refused(self.entry(self.put_tree(self.home / f'shape{index}/dist', files)), needle)
        with self.subTest('a word folder of bun version links in a dist'):
            dist = self.put_tree(self.home / 'shape-links/dist', {'keep/package.json': '{}'})
            (dist / 'secret-x').mkdir()
            os.symlink('../keep', dist / 'secret-x/1.0.0@@@1')
            self.assert_refused(self.entry(dist), 'contains secret (secret-x)')

    def test_names_rules_stay_off_other_kinds(self):
        # The same package tree, judged as another kind's content, keeps the word patterns.
        modules = self.node_modules_row('other-kind')
        with self.module.check_path(modules, self.home) as bound:
            with self.assertRaisesRegex(self.module.Refused, r'contains secret'):
                self.module.inspect_tree(bound, self.home, None, name_rules='retired-checkout')
            self.module.inspect_tree(bound, self.home, None, name_rules='build-output')


GH_STUB = r'''
release="@RELEASE@"
case "$1 $2" in
  "release view")
    if [ "$#" -ne 7 ] || [ "$1" != release ] || [ "$2" != view ] || [ "$3" != v1.2.3 ] ||
       [ "$4" != --repo ] || [ "$5" != owner/app ] ||
       [ "$6" != --json ] || [ "$7" != tagName,isDraft,assets ]; then
      echo "unexpected gh $* (expected release view v1.2.3 --repo owner/app --json tagName,isDraft,assets)" >&2
      exit 1
    fi
    file="$release/$3.json"
    [ -f "$file" ] || { echo "release not found" >&2; exit 1; }
    cat "$file" ;;
  "release download")
    shift 3; asset=""; dir=""
    while [ $# -gt 0 ]; do
      case "$1" in --pattern) asset="$2"; shift 2 ;; --dir) dir="$2"; shift 2 ;; *) shift ;; esac
    done
    cp "$release/$asset" "$dir/$asset" ;;
  *) echo "unexpected gh call" >&2; exit 3 ;;
esac
'''


if __name__ == '__main__':
    unittest.main()
