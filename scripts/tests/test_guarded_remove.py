"""Fixture-only tests for scripts/guarded-remove. Every path lives under a temporary $HOME."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / 'guarded-remove'
BUNDLE_ID = 'com.example.fixture'


def load_module():
    loader = importlib.machinery.SourceFileLoader('guarded_remove', str(SCRIPT))
    spec = importlib.util.spec_from_loader('guarded_remove', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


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

    # ------------------------------------------------------------ helpers
    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def run_tool(self, manifest, *args):
        env = {k: v for k, v in os.environ.items() if k != 'T3CODE_THREAD_ID'}
        env.update(HOME=str(self.home), PATH=str(self.bin) + os.pathsep + env.get('PATH', ''),
                   T3CODE_THREAD_ID='thread:fixture')
        path = self.base / 'manifest.json'
        path.write_text(json.dumps(manifest))
        return subprocess.run([sys.executable, str(SCRIPT), '--manifest', str(path), *args],
                              env=env, capture_output=True, text=True, timeout=120)

    def entry(self, path, kind='build-output', **extra):
        row = {'path': str(path), 'kind': kind, 'reason': 'fixture', 'authority': 'test ruling, row 0'}
        row.update(extra)
        return row

    def build_output(self, rel='proj/node_modules'):
        path = self.home / rel
        path.mkdir(parents=True)
        (path / 'pkg.js').write_text('rebuild me')
        return path

    def preview_id(self, result):
        line = [ln for ln in result.stdout.splitlines() if ln.startswith('preview ')][-1]
        return line.split()[1].rstrip(':')

    def verdicts(self, result):
        return [ln.split('\t')[0] for ln in result.stdout.splitlines()[1:] if '\t' in ln]

    def receipts(self):
        path = self.home / '.golems/guarded-remove/receipts.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()]

    def assert_refused(self, entry, needle):
        result = self.run_tool([entry])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn(needle, result.stdout)
        return result

    def tearDown(self):
        self.assertFalse(self.marker.exists(), 'guarded-remove shelled out to rm/trash/mv')

    # app bundle + release fixture
    def app_bundle(self, name='Fixture-1.2.3-before.app', version='1.2.3'):
        app = self.home / 'rollback.noindex' / name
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
        real = 'sha256:' + hashlib.sha256(zip_path.read_bytes()).hexdigest()
        view = {'tagName': tag, 'isDraft': False,
                'assets': [{'name': asset, 'digest': digest or real}]}
        (self.release_dir / f'{tag}.json').write_text(json.dumps(view))
        return zip_path

    def app_entry(self, app, version='1.2.3', **overrides):
        row = self.entry(app, 'app-bundle-with-release', bundle_id=BUNDLE_ID, version=version,
                         release={'repo': 'owner/app', 'tag': 'v' + version, 'asset': 'Fixture.zip'})
        row.update(overrides)
        return row

    # ------------------------------------------------------------ happy paths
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
        self.assertEqual([r['verdict'] for r in rows], ['ELIGIBLE', 'REMOVED'])
        self.assertEqual(rows[-1]['caller']['t3_thread'], 'thread:fixture')
        self.assertEqual(rows[-1]['authority'], 'test ruling, row 0')
        self.assertGreater(rows[-1]['bytes'], 0)
        mode = (self.home / '.golems/guarded-remove/receipts.jsonl').stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_cache_happy_path(self):
        target = self.home / '.cache/pip'
        (target / 'wheels').mkdir(parents=True)
        (target / 'wheels/a.whl').write_bytes(b'x')
        result = self.run_tool([self.entry(target, 'cache')])
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.stdout + result.stderr)
        applied = self.run_tool([self.entry(target, 'cache')], '--apply', '--preview', self.preview_id(result))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(target.exists())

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
            ('outside home', self.entry(outside), 'outside $HOME'),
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
            ('missing path', self.entry(self.home / 'proj/dist'), 'does not exist'),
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
            ('wal', 'state.db-wal', 'database'),
            ('model', 'weights.safetensors', 'model'),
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
                target = self.build_output(f'c{index}/node_modules')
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
        other = self.build_output()
        result = self.run_tool([self.entry(other), self.entry(other)])
        self.assertIn('duplicate entry', result.stdout)

    def test_busy_path_is_refused(self):
        target = self.build_output()
        self.stub('lsof', 'echo "proc 1 user cwd DIR"; exit 0')
        self.assert_refused(self.entry(target), 'busy')
        self.stub('lsof', 'echo "lsof: WARNING" >&2; exit 1')
        self.assert_refused(self.entry(target), 'cannot prove the path unused')

    def test_mount_point_is_refused(self):
        module = load_module()
        target = self.build_output()
        with mock.patch.object(module.os.path, 'ismount', lambda p: Path(p) == target):
            with self.assertRaisesRegex(module.Refused, 'mount point'):
                module.check_path(target, self.home)

    def test_receipt_dir_inside_a_repo_is_refused(self):
        target = self.build_output()
        subprocess.run(['git', 'init', '-q', str(self.home)], check=True)
        result = self.run_tool([self.entry(target)])
        self.assertEqual(result.returncode, 2)
        self.assertIn('inside a Git work tree', result.stderr)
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
        first, second = self.build_output('a/node_modules'), self.build_output('b/node_modules')
        manifest = [self.entry(first), self.entry(second)]
        preview = self.preview_id(self.run_tool(manifest))
        module = load_module()
        real_recheck = module.recheck

        def tamper(entry, home):
            (first / 'late.js').write_text('written between apply start and deletion')
            return real_recheck(entry, home)
        env = {'HOME': str(self.home), 'PATH': str(self.bin) + os.pathsep + os.environ['PATH']}
        manifest_path = self.base / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest))
        with mock.patch.dict(os.environ, env), mock.patch.object(module, 'recheck', tamper):
            status = module.main(['--manifest', str(manifest_path), '--apply', '--preview', preview])
        self.assertEqual(status, 1)
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(self.receipts()[-1]['verdict'], 'FAILED')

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

    def test_refused_entries_are_skipped_on_apply(self):
        good = self.build_output()
        bad = self.build_output('other/node_modules')
        (bad / 'db.sqlite').write_text('x')
        manifest = [self.entry(good), self.entry(bad)]
        preview = self.preview_id(self.run_tool(manifest))
        applied = self.run_tool(manifest, '--apply', '--preview', preview)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertFalse(good.exists())
        self.assertTrue((bad / 'db.sqlite').exists())


GH_STUB = r'''
release="@RELEASE@"
case "$1 $2" in
  "release view")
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
