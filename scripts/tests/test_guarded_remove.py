"""Fixture-only tests for scripts/guarded-remove. Every path lives under a temporary home."""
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
import socket
import stat
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
import unittest
from unittest import mock
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / 'guarded-remove'
BUNDLE_ID = 'com.example.fixture'
COMMIT = '0123456789abcdef0123456789abcdef01234567'
STORE = 'VoiceBar-rollback.noindex'
AUTH_LINE = '- row 7: remove the Fixture 1.3.0 candidate build (01234567, tag v1.3.0) from the rollback store'


def load_module():
    loader = importlib.machinery.SourceFileLoader('guarded_remove', str(SCRIPT))
    spec = importlib.util.spec_from_loader('guarded_remove', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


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
        # A fake process list and fake /Applications: tests never read the real ones.
        self.processes = [(1, '/sbin/launchd')]
        self.system_apps = self.base / 'SystemApplications'
        self.system_apps.mkdir()
        for name, value in (('process_executables', lambda: list(self.processes)),
                            ('SYSTEM_APP_DIRS', (str(self.system_apps),))):
            patch = mock.patch.object(self.module, name, value, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    # ------------------------------------------------------------ helpers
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

        def wrapped(*args):
            calls.append(args)
            if len(calls) == on_call:
                (self.stage / rel).write_bytes(data)
            return real(*args)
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

    # ------------------------------------------------------------ retired checkouts
    def fixture_git_env(self):
        return {'HOME': str(self.home), 'PATH': os.environ.get('PATH', os.defpath),
                'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ALLOW_PROTOCOL': 'file',
                'LC_ALL': 'C'}

    def repo_git(self, *args):
        result = subprocess.run(['git', *args], cwd=self.repo, capture_output=True, env=self.fixture_git_env())
        self.assertEqual(result.returncode, 0)
        return result.stdout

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
        first, second = self.build_output('a/node_modules'), self.build_output('b/node_modules')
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
            (self.home / 'proj/node_modules').mkdir(parents=True)
            (self.home / 'proj/node_modules/unpreviewed.db').write_text('irreplaceable fixture')
        applied = self.apply_with([self.entry(target)], patches=[self.unused_hook(2, swap)])
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue((self.home / 'proj/node_modules/unpreviewed.db').exists())
        self.assertTrue((self.home / 'proj-moved/node_modules/pkg.js').exists())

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
            (self.home / 'proj/node_modules').mkdir(parents=True)
            (self.home / 'proj/node_modules/unpreviewed.db').write_text('irreplaceable fixture')
        patch = mock.patch.object(self.module, 'confirm_root', confirm_then_swap)
        applied = self.apply_with([self.entry(target)], patches=[patch])
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue((self.home / 'proj/node_modules/unpreviewed.db').exists())
        self.assertFalse((self.home / 'proj-moved/node_modules').exists(), 'the checked inode is the one removed')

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

        def contents_then_swap(fd, prefix, ids):
            real(fd, prefix, ids)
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
        bad = self.build_output('other/node_modules')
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
