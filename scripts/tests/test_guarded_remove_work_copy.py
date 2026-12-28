"""guarded-remove kind archive-work-copy: the copies an archive job leaves behind.

Fixture-only: every path lives under a temporary home, every name is synthetic, and Drive is a stand-in `node`
on PATH that prints the metadata file the test wrote. GUARDED_REMOVE_SCRIPT runs the same cases against another
copy of the remover (the master copy for fail-first, mutants for the mutation run).
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
from node_home import node_path
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPT = Path(os.environ.get('GUARDED_REMOVE_SCRIPT') or Path(__file__).resolve().parents[1] / 'guarded-remove')
# Names on every deny list, because a proven file is cleared whatever its name.
FILES = {'notes/a.txt': b'alpha', 'notes/state.db': b'rows', 'notes/.env': b'KEY=synthetic',
         'weave/sessions/log.jsonl': b'{}', 'weave/old.bak': b'old', 'weave/tiny.onnx': b'model'}
PACK = b'synthetic archive bytes'
ROLES = ('stage', 'download', 'pack', 'listing', 'sha256')


def load_module(script=SCRIPT):
    loader = importlib.machinery.SourceFileLoader('guarded_remove_copy', str(script))
    spec = importlib.util.spec_from_loader('guarded_remove_copy', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class WorkCopyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='guarded-remove-copy-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.marker = self.base / 'forbidden-called'
        self.stub('lsof', 'exit 1')
        for name in ('rm', 'trash', 'mv', 'rmdir'):
            self.stub(name, f'echo {name} >> "{self.marker}"; exit 99')
        self.module = load_module()
        scrubbed = mock.patch.dict(os.environ, {'PATH': node_path(), 'LANG': 'C.UTF-8',
                                                'HOME': str(self.base), 'TMPDIR': str(self.base)}, clear=True)
        scrubbed.start()
        self.addCleanup(scrubbed.stop)
        self.homes = 0

    def tearDown(self):
        self.assertFalse(self.marker.exists(), 'guarded-remove shelled out to rm/trash/mv')

    # ------------------------------------------------------------ fixture
    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)

    def fixture(self, layout='staged', *, checkout=True):
        """A finished archive job whose originals are gone. layout staged: a stage and a pack manifest; direct: the
        older shape with neither. checkout: the copies sit in the ignored docs.local of another checkout."""
        self.homes += 1
        self.home = self.base / f'home{self.homes}'
        self.lab = self.home / 'lab'
        self.work = self.lab / 'docs.local' / 'job'
        self.work.mkdir(parents=True)
        if checkout:
            subprocess.run(['git', 'init', '-q', str(self.lab)], check=True, env=self.module.git_env())
            (self.lab / '.gitignore').write_text('/docs.local/\n')
        staged = layout == 'staged'
        repo = self.home / 'Gits' / 'sample'
        source = repo / 'docs.local' if staged else repo / 'docs.local' / 'chapter'
        unit = source.name
        self.stage = self.work / 'stage' / 'sample' / unit
        archive = self.work / 'archives' / f'2026-01-01-sample-{unit}.tar.zst'
        download = self.work / 'verify' / 'sample' / archive.name
        self.extracted = download.parent / 'extracted' / unit
        self.packed_manifest = self.home / 'state' / 'manifests' / 'pack.json'
        for root in (self.stage, self.extracted) if staged else (self.extracted,):
            for rel, data in FILES.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(data)
        self.targets = {'stage': self.stage, 'download': download.parent, 'pack': archive,
                        'listing': archive.with_name(archive.name + '.listing.txt'),
                        'sha256': archive.with_name(archive.name + '.sha256')}
        if not staged:
            del self.targets['stage']
        archive.parent.mkdir(parents=True)
        archive.write_bytes(PACK)
        download.write_bytes(PACK)
        folders = ['notes', 'weave', 'weave/sessions']
        names = [unit + '/'] + [f'{unit}/{rel}/' for rel in folders] + [f'{unit}/{rel}' for rel in FILES]
        self.targets['listing'].write_text('\n'.join(names) + '\n')
        self.targets['sha256'].write_text(f'{sha256(PACK)}  {archive.name}\n')

        files = [dict(path=rel, bytes=len(data), sha256=sha256(data)) for rel, data in FILES.items()]
        total = sum(row['bytes'] for row in files)
        root = str(self.stage if staged else source)
        pack = dict(archive=str(archive), bytes=len(PACK), sha256=sha256(PACK), md5=hashlib.md5(PACK).hexdigest(),
                    status='ok')
        self.proof = {
            'verify': dict(pack, step='verify', local_path=None, drive_id='object_1', drive_folder='jobs',
                           drive_folder_id='folder-2', removed_at=None, uploaded_at='2026-01-01',
                           verified_at='2026-01-02'),
            'pack': dict(pack, step='pack', local_path=root, held={}, source_bytes=total, entries=len(files),
                         listing=str(self.targets['listing']), drive_id=None, tree_fingerprint='c' * 64),
            'recovery': dict(status='VERIFIED', drive_id='object_1', archive_bytes=len(PACK), sha256=sha256(PACK),
                             download=str(download), files=len(files), bytes=total,
                             members=[dict(row, path=f'{unit}/{row["path"]}') for row in files]),
            'MANIFEST': dict(source=str(source), unit=unit, files=files, total_bytes=total, local=str(archive),
                             archive='jobs/' + archive.name, producer='fixture', restore='fixture', owner='fixture',
                             host='fixture'),
            'receipt': [dict(root=root, status='CLEAR', heldMembers=0, held=[], reasons={}, files=len(files),
                             members=files)],
        }
        self.packed = None
        if staged:
            self.proof['MANIFEST'].update(stage=root, units=['notes', 'weave'], partition_sha256='d' * 64)
            info = self.stage.stat()
            entries = [dict(rel=rel, kind='d') for rel in folders]
            entries += [dict(rel=row['path'], kind='f', size=row['bytes'], sha256=row['sha256']) for row in files]
            self.packed = dict(version=1, local_path=root, archive=str(archive), archive_sha256=sha256(PACK),
                               root=dict(dev=info.st_dev, ino=info.st_ino), entries=entries, held={})
        self.folder = self.work / 'receipts' / 'sample'
        self.folder.mkdir(parents=True)
        self.write_proof()
        self.ruling = self.home / 'ruling.txt'
        self.write_ruling(*self.targets.values())
        self.drive = dict(id='object_1', name=archive.name, size=str(len(PACK)),
                          md5Checksum=hashlib.md5(PACK).hexdigest(), parents=['folder-2'], trashed=False)
        self.serve(self.drive)

    def write_proof(self, held=''):
        if self.packed is not None:
            data = json.dumps(self.packed).encode()
            self.packed_manifest.parent.mkdir(parents=True, exist_ok=True)
            self.packed_manifest.write_bytes(data)
            self.proof['pack'].update(manifest=str(self.packed_manifest), manifest_sha256=sha256(data))
        for name, data in self.proof.items():
            (self.folder / f'{name}.json').write_text(json.dumps(data))
        (self.folder / 'held.tsv').write_text('path\treasons\n' + held)

    def write_ruling(self, *targets):
        self.ruling.write_text(''.join(f'{target}\n' for target in ('The owner agreed to these:', *targets)))

    def serve(self, *answers):
        """The Drive stand-in: call n of the metadata helper gets answers[n], and the last one from then on."""
        folder = self.base / f'drive{len(list(self.base.glob("drive*")))}'
        folder.mkdir()
        for number, answer in enumerate(answers, 1):
            (folder / f'{number}.json').write_text(json.dumps(answer))
        self.calls = folder / 'calls'
        self.stub('node', f'echo "$(basename "$1") $2" >> "{self.calls}"\n'
                          f'n=$(wc -l < "{self.calls}" | tr -d " ")\n'
                          f'[ -f "{folder}/$n.json" ] || n={len(answers)}\ncat "{folder}/$n.json"')

    def row(self, target, **extra):
        return dict(path=str(target), kind='archive-work-copy', reason='archive copy', authority='fixture ruling',
                    receipt_dir=str(self.folder), ruling_file=str(self.ruling), **extra)

    def run_tool(self, manifest, *args, patches=()):
        path = self.base / 'manifest.json'
        path.write_text(json.dumps(manifest))
        env = {'PATH': str(self.bin) + os.pathsep + os.environ['PATH'], 'HOME': str(self.home), 'LANG': 'C.UTF-8',
               'TMPDIR': str(self.base), 'T3CODE_THREAD_ID': 'thread:fixture'}
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
            stack.enter_context(mock.patch.object(self.module, 'passwd_home', lambda: str(self.home)))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = self.module.main(['--manifest', str(path), *args])
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue(),
                                     text=out.getvalue() + err.getvalue())

    def verdicts(self, result):
        return [line.split('\t')[0] for line in result.stdout.splitlines()[1:] if '\t' in line]

    def preview(self, *rows):
        result = self.run_tool(list(rows))
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'] * len(rows), result.text)
        return result, result.stdout.split('--preview ')[-1].strip()

    def apply(self, *rows, before=None, patches=()):
        _, preview_id = self.preview(*rows)
        if before:
            before()
        return self.run_tool(list(rows), '--apply', '--preview', preview_id, patches=patches)

    def snapshot(self):
        return sorted(str(path) for path in self.work.rglob('*'))

    def refuse(self, role, change, needle, layout='staged'):
        """The row is eligible, change breaks one rule, and the same row is refused for that rule alone."""
        with self.subTest(role=role, needle=needle):
            self.fixture(layout)
            target = self.targets.get(role) or self.stage.parent
            if role == 'stage parent':
                self.write_ruling(target)
            row = self.row(target)
            self.preview(row)
            change(target)
            before = self.snapshot()
            result = self.run_tool([row])
            self.assertEqual(self.verdicts(result), ['REFUSED'], result.text)
            self.assertIn(needle, result.stdout)
            self.assertEqual(self.snapshot(), before)

    def unused_hook(self, on_call, action):
        """Run action right after the on_call-th open-file check of a folder returns."""
        real, calls = self.module.unused, []

        def wrapped(path):
            real(path)
            calls.append(path)
            if len(calls) == on_call:
                action()
        return mock.patch.object(self.module, 'unused', wrapped)

    # ------------------------------------------------------------ eligible and removed
    def test_every_copy_is_previewed_and_removed(self):
        for layout in ('staged', 'direct'):
            with self.subTest(layout=layout):
                self.fixture(layout)
                rows = [self.row(target) for target in self.targets.values()]
                result = self.apply(*rows)
                self.assertEqual(result.returncode, 0, result.text)
                self.assertEqual(result.stdout.count('REMOVED'), len(rows))
                for target in self.targets.values():
                    self.assertFalse(target.exists(), target)
                for kept in (*self.folder.iterdir(), self.ruling, self.lab / '.gitignore'):
                    self.assertTrue(kept.exists(), kept)
                # Once for the preview, once for apply's own pass, then a fresh one right before each removal.
                self.assertEqual(self.calls.read_text().splitlines(),
                                 ['raw-metadata.mjs object_1'] * (2 + len(rows)))
                log = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()
                last = json.loads(log[-1])
                self.assertEqual((last['verdict'], last['drive_id'], last['receipt_dir'], last['ruling_sha256']),
                                 ('REMOVED', 'object_1', str(self.folder), sha256(self.ruling.read_bytes())))

    def test_stage_parent_that_holds_only_the_stage(self):
        self.fixture()
        self.write_ruling(self.stage.parent)
        result = self.apply(self.row(self.stage.parent))
        self.assertEqual(result.returncode, 0, result.text)
        self.assertFalse(self.stage.parent.exists())
        self.assertTrue(self.stage.parent.parent.is_dir())

    def test_copies_outside_every_checkout(self):
        self.fixture(checkout=False)
        result = self.apply(*(self.row(target) for target in self.targets.values()))
        self.assertEqual(result.returncode, 0, result.text)

    def test_missing_files_do_not_matter(self):
        self.fixture()
        (self.stage / 'notes/a.txt').unlink()
        (self.targets['download'] / self.targets['pack'].name).unlink()
        shutil.rmtree(self.extracted / 'weave')
        result = self.apply(self.row(self.stage), self.row(self.targets['download']))
        self.assertEqual(result.returncode, 0, result.text)

    def test_empty_folder_the_pack_listed(self):
        self.fixture()
        (self.stage / 'empty').mkdir()
        self.packed['entries'].append(dict(rel='empty', kind='d'))
        self.write_proof()
        with self.targets['listing'].open('a') as listing:
            listing.write(f'{self.stage.name}/empty/\n')
        self.preview(self.row(self.stage), self.row(self.targets['listing']))

    def test_manifest_that_is_the_pack_manifest(self):
        self.fixture()
        data = (self.folder / 'MANIFEST.json').read_bytes()
        self.proof['pack']['manifest_sha256'] = sha256(data)
        (self.folder / 'pack.json').write_text(json.dumps(self.proof['pack']))
        self.preview(self.row(self.stage))

    def test_preview_counts_names_the_deny_lists_match(self):
        self.fixture()
        for name in ('secrets', 'old.mlpackage'):  # folder names count too, here on the stage alone
            (self.stage / 'weave' / name).mkdir()
        result, _ = self.preview(self.row(self.stage), self.row(self.targets['download']),
                                 self.row(self.targets['pack']))
        first, second, third = (line for line in result.stdout.splitlines() if line.startswith('ELIGIBLE'))
        matched = 'proven by the archive on Drive; files and folders a deny class would have matched: '
        self.assertIn(f'stage, 6 files {matched}backup 1, database 1, model 2, secret 2, session history 1', first)
        self.assertIn(f'download, 7 files {matched}backup 1, database 1, model 1, secret 1, session history 1', second)
        self.assertIn(f'pack, 1 file {matched}none', third)

    def test_folder_named_like_a_deny_pattern(self):
        self.fixture('direct')
        target = self.targets['download'].rename(self.work / 'verify' / 'tokenstore')
        self.proof['recovery']['download'] = str(target / self.targets['pack'].name)
        self.write_proof()
        self.write_ruling(target)
        result, _ = self.preview(self.row(target))
        self.assertIn('the target folder name matches secret', result.stdout)

    # ------------------------------------------------------------ every byte is accounted for
    def test_unproven_bytes(self):
        def rewrite(rel, data):
            return lambda target: (target / rel).write_bytes(data)

        def move(old, new):
            return lambda target: (target / old).rename(target / new)

        extracted = 'extracted/docs.local/'
        for role, change, needle in (
                ('stage', rewrite('notes/extra.txt', b'x'), 'file is not in the archive (notes/extra.txt)'),
                ('stage', rewrite('.DS_Store', b''), 'file is not in the archive (.DS_Store)'),
                ('stage', rewrite('notes/a.txt', b'ALPHA'), 'sha256 differs from the archive (notes/a.txt)'),
                ('stage', rewrite('notes/a.txt', b'alpha!'), 'size differs from the archive (notes/a.txt)'),
                ('stage', move('notes/a.txt', 'weave/a.txt'), 'file is not in the archive (weave/a.txt)'),
                ('stage parent', rewrite('other.txt', b'x'), 'file is not in the archive (other.txt)'),
                ('stage parent', lambda target: (target / 'other').mkdir(), 'unexpected folder (other)'),
                ('download', rewrite('other.txt', b'x'), 'file is not in the archive (other.txt)'),
                ('download', rewrite('notes.txt', b'alpha'), 'file is not in the archive (notes.txt)'),
                ('download', lambda target: (target / 'more').mkdir(), 'unexpected folder (more)'),
                ('download', lambda target: (target / 'extracted/more').mkdir(), 'unexpected folder (extracted/more)'),
                ('download', rewrite(extracted + 'notes/a.txt', b'ALPHA'), 'sha256 differs from the archive'),
                ('download', lambda target: next(target.glob('*.zst')).write_bytes(PACK[::-1]), 'sha256 differs'),
                ('pack', lambda target: target.write_bytes(PACK[::-1]), 'sha256 differs from the archive'),
                ('pack', lambda target: target.write_bytes(PACK + b'!'), 'size differs from the archive')):
            self.refuse(role, change, needle)

    def test_links_special_files_and_git_metadata(self):
        def replace(target, link):
            path = target / 'notes/a.txt'
            path.rename(self.home / 'moved.txt')
            link(self.home / 'moved.txt', path)

        for role, change, needle in (
                ('stage', lambda t: os.link(t / 'notes/a.txt', self.home / 'second'), 'hard link (notes/a.txt)'),
                ('stage', lambda t: replace(t, lambda old, new: new.symlink_to(old)), 'symlink or special file'),
                ('stage', lambda t: (t / 'weave/link').symlink_to(t / 'notes'), 'symlink or special file'),
                ('stage', lambda t: os.mkfifo(t / 'pipe'), 'symlink or special file (pipe)'),
                ('stage', lambda t: (t / 'notes/.git').mkdir(), 'contains Git metadata (notes/.git)'),
                ('download', lambda t: (t / 'extracted/docs.local/.git').write_text('x'), 'contains Git metadata'),
                ('stage', lambda t: (t / '.git').mkdir(), 'path is a Git repository root'),
                ('pack', lambda t: os.link(t, self.home / 'second'), 'link count must be one'),
                ('pack', lambda t: (t.rename(self.home / 'moved'), t.symlink_to(self.home / 'moved')), 'symlink')):
            self.refuse(role, change, needle)

    def test_other_owner_and_device(self):
        self.fixture()
        row = self.row(self.stage)
        with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1), \
                mock.patch.object(self.module, 'caller', return_value='fixture'):
            self.assertIn('other owner', self.run_tool([row]).stdout)
        real = self.module.walk_fd
        for field, wrong, needle in (('st_uid', os.getuid() + 1, 'other owner (notes/a.txt)'),
                                     ('st_dev', -1, 'contains a mount point (notes/a.txt)')):
            def walk(fd, field=field, wrong=wrong):
                for rel, info, parent, name in real(fd):
                    if rel == 'notes/a.txt':
                        fields = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
                        info = types.SimpleNamespace(**dict(fields, **{field: wrong}))
                    yield rel, info, parent, name
            with self.subTest(field=field), mock.patch.object(self.module, 'walk_fd', walk):
                self.assertIn(needle, self.run_tool([row]).stdout)

    def test_caps(self):
        self.fixture()
        row = self.row(self.stage)
        self.assertEqual((self.module.MAX_COPY_BYTES, self.module.MAX_COPY_ENTRIES), (4 * 1024 ** 3, 20_000))
        # The root, three folders and six files.
        total = sum(map(len, FILES.values()))
        for name, limit, needle in (('MAX_COPY_ENTRIES', 10, 'entry limit'), ('MAX_COPY_BYTES', total, 'size limit')):
            with mock.patch.object(self.module, name, limit):
                self.preview(row)
            with mock.patch.object(self.module, name, limit - 1):
                self.assertIn(needle, self.run_tool([row]).stdout)

    def test_listing_and_sha256_files(self):
        def edit(old, new):
            return lambda target: target.write_text(target.read_text().replace(old, new))

        for layout in ('staged', 'direct'):
            unit = 'docs.local' if layout == 'staged' else 'chapter'
            for role, change, needle in (
                    ('listing', edit(f'{unit}/notes/a.txt\n', ''), 'listing disagrees'),
                    ('listing', edit('notes/a.txt', 'notes/b.txt'), 'listing disagrees'),
                    ('listing', edit('notes/a.txt\n', f'notes/a.txt\n{unit}/more.txt\n'), 'listing disagrees'),
                    ('listing', edit('notes/a.txt\n', f'notes/a.txt\n{unit}/more/\n'), 'listing disagrees'),
                    ('listing', edit('notes/a.txt\n', f'notes/a.txt\n{unit}/notes/a.txt\n'), 'listing is malformed'),
                    ('listing', lambda target: target.write_text(target.read_text()[:-1]), 'listing is malformed'),
                    ('sha256', edit(sha256(PACK), '0' * 64), 'sha256 file disagrees'),
                    ('sha256', edit('.zst', '.zst2'), 'sha256 file disagrees'),
                    ('sha256', lambda target: target.write_text(target.read_text() + 'note\n'), 'disagrees')):
                self.refuse(role, change, needle, layout)

    # ------------------------------------------------------------ which target
    def test_only_the_named_copies_can_be_targets(self):
        self.fixture()
        near = self.targets['pack'].with_name('other.tar.zst')
        near.write_bytes(PACK)
        needle = 'target is not the stage'
        for target in (self.stage / 'notes', self.extracted, self.targets['download'].parent, near,
                       self.targets['download'] / self.targets['pack'].name, self.targets['pack'].parent):
            with self.subTest(target=target.name):
                self.write_ruling(target)
                self.assertIn(needle, self.run_tool([self.row(target)]).stdout)

    def test_direct_receipt_has_no_stage(self):
        self.fixture('direct')
        shutil.copytree(self.extracted, self.stage)
        self.write_ruling(self.stage)
        self.assertIn('target is not the stage', self.run_tool([self.row(self.stage)]).stdout)

    def test_receipts_and_originals_are_never_a_target(self):
        self.fixture()
        for target in (self.folder, self.folder / 'pack.json'):
            self.assertIn('cannot remove a receipt', self.run_tool([self.row(target)]).stdout)
        # The recorded original is a link to the stage: removing the stage would remove the original.
        source = Path(self.proof['MANIFEST']['source'])
        source.parent.mkdir(parents=True)
        source.symlink_to(self.stage)
        self.assertIn('target is or holds the original', self.run_tool([self.row(self.stage)]).stdout)

    def test_receipt_folder_inside_the_target(self):
        self.fixture('direct')
        target = self.targets['download']
        shutil.move(self.folder, target / 'sample')
        self.folder = target / 'sample'
        self.assertIn('target is or holds the receipt folder', self.run_tool([self.row(target)]).stdout)

    # ------------------------------------------------------------ receipts
    def test_receipt_defects(self):
        def field(name, **values):
            def change(_):
                record = self.proof[name]
                (record[0] if isinstance(record, list) else record).update(values)
                self.write_proof()
            return change

        def member(_):
            self.proof['MANIFEST']['files'] = [dict(row) for row in self.proof['MANIFEST']['files']]
            self.proof['MANIFEST']['files'][0]['sha256'] = '0' * 64
            self.write_proof()

        def packed(_):
            self.packed_manifest.write_bytes(self.packed_manifest.read_bytes() + b' ')

        for change, needle in (
                (field('receipt', heldMembers=1), 'scanner HOLD'),
                (field('receipt', status='HOLD'), 'scanner HOLD'),
                (field('pack', held={'notes/a.txt': 'x'}), 'scanner HOLD'),
                (lambda _: self.write_proof('notes/a.txt\tx\n'), 'possible scanner HOLD'),
                (field('verify', status='failed'), 'verify.json status is not verified'),
                (field('recovery', status='PARTIAL'), 'recovery.json status is not VERIFIED'),
                (field('recovery', drive_id='other'), 'drive_id mismatch'),
                (field('pack', sha256='0' * 64), 'pack sha256 mismatch'),
                (field('pack', md5='0' * 32), 'pack md5 is missing or mismatched'),
                (field('verify', md5=None), 'pack md5 is missing or mismatched'),
                (field('verify', drive_folder_id=None), 'invalid drive_folder_id'),
                (lambda _: (self.folder / 'recovery.json').unlink(), 'invalid recovery.json'),
                (member, 'disagrees')):
            for layout in ('staged', 'direct'):
                self.refuse('download', change, needle, layout)
        self.refuse('stage', packed, 'the pack manifest differs from pack.json manifest_sha256')
        self.refuse('stage', lambda _: self.packed_manifest.unlink(), 'pack manifest is missing')
        self.refuse('stage', field('MANIFEST', source='/elsewhere/other/docs.local'), 'does not match the repository')

        def other_md5(_):
            # The receipts and Drive agree with each other, but not with the archive on this disk.
            for name in ('pack', 'verify'):
                self.proof[name]['md5'] = '0' * 32
            self.write_proof()
            self.serve(dict(self.drive, md5Checksum='0' * 32))
        for role in ('pack', 'download'):
            self.refuse(role, other_md5, 'md5 differs from the pack')

        def swapped(target):
            shutil.copytree(target, self.home / 'copy')
            target.rename(self.home / 'packed')
            (self.home / 'copy').rename(target)
        self.refuse('stage', swapped, 'the stage is not the directory the pack read')

    # ------------------------------------------------------------ Drive, Git, ruling, open files
    def test_drive_answers(self):
        def answer(**values):
            return lambda _: self.serve(dict(self.drive, **values))

        for change, needle in (
                (answer(trashed=True), 'Drive trashed must be false'), (answer(trashed=None), 'Drive trashed'),
                (answer(md5Checksum='0' * 32), 'Drive md5Checksum'), (answer(parents=['other']), 'Drive parents'),
                (answer(parents=['folder-2', 'other']), 'Drive parents'), (answer(name='other'), 'Drive name'),
                (answer(size='1'), 'Drive size'), (answer(id='other'), 'Drive id'),
                (lambda _: self.serve({'error': 'gone'}), 'invalid Drive response'),
                (lambda _: self.serve([]), 'invalid Drive response'),
                (lambda _: self.stub('node', 'exit 1'), 'Drive lookup failed'),
                (lambda _: self.stub('node', 'echo nonsense'), 'Drive lookup returned invalid metadata')):
            self.refuse('stage', change, needle)
        for key in ('id', 'name', 'size', 'md5Checksum', 'parents', 'trashed'):
            self.refuse('pack', lambda _: self.serve({k: v for k, v in self.drive.items() if k != key}), f'Drive {key}')

    def test_drive_timeout(self):
        self.fixture()
        real = subprocess.run

        def run(command, **options):
            if command[0] == 'node':
                raise subprocess.TimeoutExpired('node', options['timeout'])
            return real(command, **options)
        with mock.patch.object(subprocess, 'run', run):
            result = self.run_tool([self.row(self.stage)])
        self.assertIn('archive-work-copy: Drive request timed out', result.stdout)

    # ------------------------------------------------------------ --drive-host
    def far_side(self, *answers, body=None):
        """A stand-in ssh: it records its arguments and runs the one command it is given in a shell whose home is the
        far Mac's, with the real node there. The helper in that home prints answers in turn, or runs body."""
        self.far = self.base / f'far{self.homes}'
        helper = self.far / 'Gits/golems/scripts/drive/raw-metadata.mjs'
        shutil.rmtree(self.far, ignore_errors=True)
        helper.parent.mkdir(parents=True)
        (self.far / 'answers.json').write_text(json.dumps(answers))
        helper.write_text(body or (
            "import { appendFileSync, readFileSync } from 'node:fs';\n"
            "const home = process.env.HOME, ids = `${home}/ids`;\n"
            "appendFileSync(ids, process.argv.slice(2).join(' ') + '\\n');\n"
            "const n = readFileSync(ids, 'utf8').trim().split('\\n').length;\n"
            "const answers = JSON.parse(readFileSync(`${home}/answers.json`));\n"
            "console.log(JSON.stringify(answers[Math.min(n, answers.length) - 1]));\n"))
        self.stub('ssh', f'printf "%s\\0" "$@" >> "{self.far}/argv"; printf "\\0" >> "{self.far}/argv"\n'
                         'for last; do :; done\n'
                         f'cd / && HOME="{self.far}" PATH="{os.environ["PATH"]}" exec sh -c "$last"')
        self.stub('node', f'echo called >> "{self.marker}"; exit 1')  # nothing may ask on this Mac

    def ids(self):
        return (self.far / 'ids').read_text().splitlines()

    def raw_row(self):
        """A drive-verified-raw recording with its own Drive id."""
        clip = self.home / 'qa-inbox' / 'clip.mov'
        clip.parent.mkdir()
        clip.write_bytes(b'abc')
        self.write_ruling(clip, *self.targets.values())
        md5 = hashlib.md5(b'abc').hexdigest()
        self.raw_answer = dict(id='clip_1', name='clip.mov', size='3', md5Checksum=md5, parents=['folder-3'],
                               trashed=False)
        return dict(path=str(clip), kind='drive-verified-raw', reason='fixture', authority='fixture', md5=md5,
                    ruling_file=str(self.ruling), drive_id='clip_1', parent_id='folder-3', size=3, sha256=sha256(b'abc'))

    def test_drive_host_answers_for_both_kinds(self):
        self.fixture()
        raw = self.raw_row()
        rows = [raw, self.row(self.stage), self.row(self.targets['pack'])]
        self.far_side(self.raw_answer, self.drive, self.raw_answer, self.drive, self.raw_answer, self.drive)
        preview = self.run_tool(rows, '--drive-host', 'far-mac')
        self.assertEqual(self.verdicts(preview), ['ELIGIBLE'] * 3, preview.text)
        self.assertEqual(self.ids(), ['clip_1', 'object_1'])
        hint = preview.stdout.split('<same file> ')[-1].split()
        self.assertEqual(hint[:3], ['--drive-host', 'far-mac', '--apply'])
        result = self.run_tool(rows, *hint)
        self.assertEqual(result.returncode, 0, result.text)
        self.assertEqual(self.ids(), ['clip_1', 'object_1'] * 3 + ['object_1'])
        log = [json.loads(line) for line in (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()]
        self.assertEqual([(line['verdict'], line['drive_host']) for line in log],
                         [('ELIGIBLE', 'far-mac')] * 3 + [('REMOVED', 'far-mac'), ('STARTED', 'far-mac')] +
                         [('REMOVED', 'far-mac')] * 2)
        self.assertEqual(log[4]['path'], str(self.stage))
        for call in (self.far / 'argv').read_text().split('\0\0')[:-1]:
            *options, end, host, command = call.split('\0')
            self.assertEqual((end, host), ('--', 'far-mac'))
            for option in ('BatchMode=yes', 'ConnectTimeout=10', 'ForwardAgent=no', '-n'):
                self.assertIn(option, options)
            self.assertNotIn(str(self.home), command)
            self.assertNotIn(str(SCRIPT.parent), command)

    def test_drive_host_answer_gets_the_same_checks(self):
        for wrong, needle in ((dict(md5Checksum='0' * 32), 'Drive md5Checksum'), (dict(trashed=True), 'Drive trashed'),
                              (dict(id='other'), 'Drive id'), (dict(parents=[]), 'Drive parents')):
            with self.subTest(needle=needle):
                self.fixture()
                self.far_side(dict(self.drive, **wrong))
                result = self.run_tool([self.row(self.stage)], '--drive-host', 'far-mac')
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.text)
                self.assertIn(needle, result.stdout)
        # Fresh right before removal, from the host too.
        self.fixture()
        self.far_side(self.drive, self.drive, dict(self.drive, trashed=True))
        _, preview_id = self.preview_on('far-mac')
        result = self.run_tool([self.row(self.stage)], '--drive-host', 'far-mac', '--apply', '--preview', preview_id)
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('Drive trashed must be false', result.stderr)
        self.assertTrue((self.stage / 'notes/a.txt').exists())

    def preview_on(self, *host):
        result = self.run_tool([self.row(self.stage)], *(('--drive-host', *host) if host else ()))
        self.assertEqual(self.verdicts(result), ['ELIGIBLE'], result.text)
        return result, result.stdout.split('--preview ')[-1].strip()

    def test_drive_host_failures_say_what_is_wrong(self):
        private = 'synthetic-private-text'
        for case, body, needle in (
                ('sign-in', 'process.exitCode = 3;', 'no usable Drive sign-in on far-mac'),
                ('lookup', f"console.log('{private}'); console.error('{private}'); process.exitCode = 1;",
                 'Drive lookup failed on far-mac'),
                ('answer', f"console.log('{private}');", 'Drive lookup returned invalid metadata on far-mac'),
                ('checkout', None, 'no ~/Gits/golems checkout on far-mac'),
                ('unreachable', None, 'cannot reach or log in to far-mac over ssh')):
            with self.subTest(case=case):
                self.fixture()
                self.far_side(body=body or 'process.exitCode = 1;')
                if case == 'checkout':
                    shutil.rmtree(self.far / 'Gits')
                if case == 'unreachable':
                    self.stub('ssh', f'echo {private} >&2; exit 255')
                result = self.run_tool([self.row(self.stage)], '--drive-host', 'far-mac')
                self.assertEqual(self.verdicts(result), ['REFUSED'], result.text)
                self.assertIn('archive-work-copy: ' + needle, result.stdout)
                log = (self.home / '.golems/guarded-remove/receipts.jsonl').read_text()
                self.assertNotIn(private, result.text + log)

    def test_drive_host_timeout(self):
        self.fixture()
        self.far_side(self.drive)
        real, seen = subprocess.run, []

        def run(command, **options):
            if command[0] == 'ssh':
                seen.append((options['timeout'], options['stdin']))
                raise subprocess.TimeoutExpired('ssh', options['timeout'])
            return real(command, **options)
        with mock.patch.object(subprocess, 'run', run):
            result = self.run_tool([self.row(self.stage), self.row(self.targets['pack'])], '--drive-host', 'far-mac')
        self.assertEqual(result.stdout.count('archive-work-copy: Drive request timed out on far-mac'), 2, result.text)
        self.assertEqual(seen, [(45, subprocess.DEVNULL)])  # a refusal is not asked for again in the same pass

    def test_drive_host_and_id_are_never_options_or_shell_text(self):
        self.fixture()
        self.far_side(self.drive)
        for host in ('-oProxyCommand=x', '-lroot', 'user@far-mac', 'far mac', 'far;x', '$(x)', 'far\nmac', 'far\n', '',
                     'f\u00e4r', 'ssh://far', '~'):
            with self.subTest(host=host):
                result = self.run_tool([self.row(self.stage)], f'--drive-host={host}')
                self.assertEqual(result.returncode, 2, result.text)
                self.assertIn('--drive-host must be a plain ssh host name', result.stderr)
        for text in ('x; y', '$(x)', '`x`', 'a b', '../x', "'", 'x\n'):
            with self.subTest(drive_id=text):
                self.proof['verify']['drive_id'] = self.proof['recovery']['drive_id'] = text
                self.write_proof()
                result = self.run_tool([self.row(self.stage)], '--drive-host', 'far-mac')
                self.assertIn('invalid drive_id', result.stdout)
                with self.assertRaisesRegex(self.module.Refused, 'invalid Drive host or id'):
                    self.module.remote_drive_metadata('far-mac', text)
        with self.assertRaisesRegex(self.module.Refused, 'invalid Drive host or id'):
            self.module.remote_drive_metadata('-oProxyCommand=x', 'object_1')
        self.assertFalse((self.far / 'argv').exists(), 'ssh was run')
        # A real id may start with a dash: it must reach the helper as its argument, not node as an option.
        self.proof['verify']['drive_id'] = self.proof['recovery']['drive_id'] = '-e'
        self.write_proof()
        self.far_side(dict(self.drive, id='-e'))
        self.preview_on('far-mac')
        self.assertEqual(self.ids(), ['-e'])

    def test_drive_host_is_bound_by_the_preview(self):
        self.fixture()
        self.far_side(self.drive)
        _, remote = self.preview_on('far-mac')
        self.serve(self.drive)
        _, local = self.preview_on()
        for preview_id, host in ((remote, ('--drive-host', 'other-mac')), (remote, ()), (local, ('--drive-host', 'far-mac'))):
            with self.subTest(host=host):
                result = self.run_tool([self.row(self.stage)], *host, '--apply', '--preview', preview_id)
                self.assertEqual(result.returncode, 2, result.text)
                self.assertIn('preview was made with --drive-host', result.stderr)
                self.assertTrue((self.stage / 'notes/a.txt').exists())

    def test_no_sign_in_on_this_mac(self):
        """The real helper with the real node, and a token guard that reports no token: no network is reached."""
        self.fixture()
        (self.bin / 'node').unlink()
        guard = self.home / 'Gits/orchestrator/vendor/google-drive-mcp/oauth-token-guard.mjs'
        guard.parent.mkdir(parents=True)
        guard.write_text("export const preflightRefresh = async () => ({ status: 'no-token' });\n")
        result = self.run_tool([self.row(self.stage), self.raw_row()])
        needle = 'no usable Drive sign-in on this Mac; pass --drive-host <ssh host>'
        self.assertEqual(self.verdicts(result), ['REFUSED'] * 2, result.text)
        for kind in ('archive-work-copy', 'drive-verified-raw'):
            self.assertIn(f'{kind}: {needle}', result.stdout)

    def test_git(self):
        def git(*args):
            subprocess.run(['git', '-C', str(self.lab), *args], check=True, env=self.module.git_env())

        def tracked(target):
            git('add', '-f', str(target / 'notes/a.txt' if target.is_dir() else target))

        self.refuse('stage', tracked, 'Git tracks the target or a file in it')
        self.refuse('pack', tracked, 'Git tracks the target or a file in it')
        self.refuse('stage', lambda _: (self.lab / '.gitignore').write_text(''), 'target is not ignored')

    def test_archive_checks_again_just_before_removing(self):
        self.fixture()
        target = self.stage / 'notes/a.txt'
        run = dict(check=True, env=self.module.git_env(), capture_output=True, text=True)
        subprocess.run(['git', 'init', '-q', str(self.work)], **run)
        (self.work / '.gitignore').write_text('/stage/\n')
        outer = ['git', '-C', str(self.lab)]
        blob = subprocess.run([*outer, 'hash-object', '-w', str(target)], **run).stdout.strip()

        def track():
            subprocess.run([*outer, 'update-index', '--add', '--cacheinfo',
                            f'100644,{blob},{target.relative_to(self.lab)}'], **run)

        row = self.row(self.stage)
        result = self.apply(row, patches=[self.last_time('check_drive_copy', track)])
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('Git tracks the target or a file in it', result.stderr)
        self.assertEqual(target.read_bytes(), FILES['notes/a.txt'])
        preview = self.run_tool([row])
        self.assertEqual(self.verdicts(preview), ['REFUSED'], preview.text)
        self.assertIn('Git tracks the target or a file in it', preview.stdout)

    def test_archive_checks_the_same_checkout(self):
        self.fixture()
        tracked_inside = self.module.tracked_inside

        def check(target):
            if not (self.work / '.git').exists():
                subprocess.run(['git', 'init', '-q', str(self.work)], check=True, env=self.module.git_env())
                (self.work / '.gitignore').write_text('/stage/\n')
            return tracked_inside(target)

        with mock.patch.object(self.module, 'tracked_inside', check):
            result = self.run_tool([self.row(self.stage)])
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.text)
        self.assertIn('Git repository root changed', result.stdout)

    def test_git_index_with_another_spelling_of_the_target(self):
        """The volume finds these names as the target's. Git is told them directly, and lists them as they are. A
        volume that tells a spelling apart skips that case; on a Mac only one that says it is case-sensitive may."""
        def found(old, new):
            probe = self.base / ('probe-' + old.replace('/', '-'))
            probe.touch()
            return probe.with_name('probe-' + new.replace('/', '-')).exists()

        def spelled(old, new):
            def track(target):
                self.assertTrue(Path(str(target).replace(old, new)).samefile(target))
                path = target / 'notes/a.txt' if target.is_dir() else target
                name = str(path.relative_to(self.lab)).replace(old, new)
                run = dict(check=True, env=self.module.git_env(), capture_output=True, text=True)
                blob = subprocess.run(['git', '-C', str(self.lab), 'hash-object', '-w', str(path)], **run).stdout.strip()
                subprocess.run(['git', '-C', str(self.lab), 'update-index', '--add', '--cacheinfo',
                                f'100644,{blob},{name}'], **run)
            return track
        case_sensitive = sys.platform == 'darwin' and os.pathconf(self.base, 11) == 1  # _PC_CASE_SENSITIVE, unistd.h
        for role, old, new in (('stage', 'sample/docs', 'sample/doc\u017f'), ('pack', '-sample-', '-\u017fample-'),
                               ('pack', '-sample-', '-Sample-'), ('pack', '/job/', '/Job/')):
            if found(old, new):
                self.refuse(role, spelled(old, new), 'Git tracks the target or a file in it')
                continue
            with self.subTest(role=role, spelling=new):
                self.assertFalse(sys.platform == 'darwin' and not case_sensitive, 'every case runs on a Mac')
                self.skipTest(f'this volume does not find {old} as {new}')

    def test_a_git_file_that_leads_nowhere(self):
        for role in ('stage', 'pack'):
            self.refuse(role, lambda _: (self.work / '.git').write_text('gitdir: nowhere\n'),
                        'cannot establish the Git repository root')

    def test_a_checkout_that_points_elsewhere(self):
        def point(_):
            other = self.home / 'other'
            other.mkdir()
            subprocess.run(['git', '-C', str(self.lab), 'config', 'core.worktree', str(other)], check=True,
                           env=self.module.git_env())
        self.refuse('pack', point, 'target is not inside the Git checkout at its parent')

    def test_ruling_must_name_the_exact_target(self):
        self.refuse('stage', lambda target: self.write_ruling(target.parent, f'{target}2', f'{target}/notes'),
                    'ruling_file must name the exact target')
        self.refuse('stage', lambda _: self.ruling.unlink(), 'path does not exist')

    def test_open_file(self):
        for role in ('stage', 'pack'):
            self.refuse(role, lambda _: self.stub('lsof', 'exit 0'), 'busy')
            self.stub('lsof', 'exit 1')

    # ------------------------------------------------------------ conflicts inside one manifest
    def test_row_that_would_remove_another_rows_proof(self):
        for proof in ('ruling', 'folder', 'packed_manifest'):
            with self.subTest(proof=proof):
                self.fixture()
                output = self.home / 'project' / 'dist'
                output.mkdir(parents=True)
                subprocess.run(['git', 'init', '-q', str(output.parent)], check=True, env=self.module.git_env())
                other = dict(path=str(output), kind='build-output', reason='fixture', authority='fixture')
                self.preview(self.row(self.targets['pack']), other)
                setattr(self, proof, getattr(self, proof).rename(output / getattr(self, proof).name))
                self.write_proof()
                self.preview(self.row(self.targets['pack']))
                result = self.run_tool([self.row(self.targets['pack']), other])
                self.assertEqual(self.verdicts(result), ['REFUSED'] * 2, result.text)
                self.assertEqual(result.stdout.count('manifest conflict'), 2, result.stdout)

    def test_stage_that_still_proves_an_original(self):
        self.fixture()
        source = Path(self.proof['MANIFEST']['source'])
        shutil.copytree(self.stage, source)
        subprocess.run(['git', 'init', '-q', str(source.parent)], check=True, env=self.module.git_env())
        (source.parent / '.gitignore').write_text('/docs.local/\n')
        original = dict(self.row(source / 'notes/a.txt'), kind='verified-archive')
        del original['ruling_file']
        self.preview(original)
        for role in ('stage', 'download', 'pack', 'listing'):
            with self.subTest(role=role):
                result = self.run_tool([original, self.row(self.targets[role])])
                self.assertEqual(self.verdicts(result), ['REFUSED'] * 2, result.text)
                self.assertIn('manifest conflict', result.stdout)

    # ------------------------------------------------------------ preview, then apply
    def test_change_between_preview_and_apply(self):
        def touch(path):
            return lambda: path().write_bytes(path().read_bytes())

        for case, change in (
                ('byte', lambda: (self.stage / 'notes/a.txt').write_bytes(b'ALPHA')),
                ('same bytes', touch(lambda: self.stage / 'notes/a.txt')),
                ('new file', lambda: (self.stage / 'notes/new.txt').write_bytes(b'x')),
                ('gone file', lambda: (self.stage / 'notes/a.txt').unlink()),
                ('ruling', lambda: self.write_ruling(self.stage, 'more')),
                ('receipt', lambda: (self.folder / 'verify.json').write_text(json.dumps(self.proof['verify']) + '\n')),
                ('drive', lambda: self.serve(dict(self.drive, trashed=True)))):
            with self.subTest(case=case):
                self.fixture()
                result = self.apply(self.row(self.stage), before=change)
                self.assertEqual(result.returncode, 2, result.text)
                self.assertIn('nothing removed; archive-work-copy', result.stderr)
                self.assertTrue((self.stage / 'weave/old.bak').exists())

    def test_drive_is_asked_again_right_before_removal(self):
        for role in ('stage', 'pack'):
            with self.subTest(role=role):
                self.fixture()
                self.serve(self.drive, self.drive, dict(self.drive, trashed=True))
                before = self.snapshot()
                result = self.apply(self.row(self.targets[role]))
                self.assertEqual(result.returncode, 1, result.text)
                self.assertIn('Drive trashed must be false', result.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_change_during_the_last_checks(self):
        child = 'notes/a.txt'
        for change, needle in (
                (lambda: (self.stage / child).write_bytes(b'ALPHA'), 'target changed during verification'),
                (lambda: (self.stage / 'new.txt').write_bytes(b'x'), 'target changed during verification'),
                (lambda: self.write_ruling(self.stage, 'more'), 'ruling_file changed during verification'),
                (lambda: (self.folder / 'verify.json').write_text(json.dumps(self.proof['verify']) + '\n'),
                 'receipts changed during verification'),
                (lambda: self.write_proof('held\tx\n'), 'possible scanner HOLD')):
            with self.subTest(needle=needle):
                self.fixture()
                result = self.apply(self.row(self.stage), patches=[self.unused_hook(2, change)])
                self.assertEqual(result.returncode, 1, result.text)
                self.assertIn(needle, result.stderr)
                self.assertTrue((self.stage / child).exists())

    def last_time(self, step, action):
        """Run action inside the last step's own call of a slow check (apply's first pass makes call 1)."""
        real, calls = getattr(self.module, step), []

        def wrapped(*args, **options):
            result = real(*args, **options)
            calls.append(step)
            if len(calls) == 2:
                action()
            return result
        return mock.patch.object(self.module, step, wrapped)

    def test_change_outside_the_target_during_the_slow_work(self):
        """These leave the target's own files as they were hashed, so only deciding again afterwards sees them."""
        def source_link(target):
            source = Path(self.proof['MANIFEST']['source'])
            source.parent.mkdir(parents=True)
            source.symlink_to(target)

        def pack_manifest(_):
            self.packed_manifest.write_bytes(b'{}')

        def tracked(target):
            path = target / 'notes/a.txt' if target.is_dir() else target
            subprocess.run(['git', '-C', str(self.lab), 'add', '-f', str(path)], check=True, env=self.module.git_env())

        def not_ignored(_):
            (self.lab / '.gitignore').write_text('')

        for change, needle in ((source_link, 'target is or holds the original'),
                               (pack_manifest, 'the pack manifest differs from pack.json manifest_sha256'),
                               (tracked, 'Git tracks the target or a file in it'),
                               (not_ignored, 'target is not ignored by its repository')):
            for step in ('inspect_work_copy', 'check_lsof', 'check_drive_copy'):
                for role in ('stage', 'pack'):
                    with self.subTest(change=change.__name__, step=step, role=role):
                        self.fixture()
                        target, before = self.targets[role], self.snapshot()
                        hook = self.last_time(step, lambda: change(target))
                        result = self.apply(self.row(target), patches=[hook])
                        self.assertEqual(result.returncode, 1, result.text)
                        self.assertIn(needle, result.stderr)
                        self.assertEqual(self.snapshot(), before)

    def test_new_file_during_the_last_git_question(self):
        """The walk over the target is the last read: a file that appears before it leaves every other file in place."""
        self.fixture()
        real, calls = self.module.work_copy_git, []

        def ask(target):
            real(target)
            calls.append(target)
            if len(calls) == 4:  # twice in apply's own first pass, twice in the removal
                (self.stage / 'weave/new.txt').write_bytes(b'x')
        before = self.snapshot()
        result = self.apply(self.row(self.stage), patches=[mock.patch.object(self.module, 'work_copy_git', ask)])
        self.assertEqual(result.returncode, 1, result.text)
        self.assertEqual(self.snapshot(), sorted([*before, str(self.stage / 'weave/new.txt')]))
        self.assertIn('target changed during verification', result.stderr)

    def test_ruling_is_read_after_the_last_git_question(self):
        for role in ('stage', 'pack'):
            with self.subTest(role=role):
                self.fixture()
                real, calls = self.module.work_copy_git, []

                def ask(target):
                    real(target)
                    calls.append(target)
                    if len(calls) == 4:  # twice in apply's own first pass, twice in the removal
                        self.ruling.write_text('withdrawn\n')
                before = self.snapshot()
                patches = [mock.patch.object(self.module, 'work_copy_git', ask)]
                result = self.apply(self.row(self.targets[role]), patches=patches)
                self.assertEqual(result.returncode, 1, result.text)
                self.assertEqual(self.snapshot(), before)
                self.assertIn('ruling_file must name the exact target', result.stderr)

    def test_only_quick_questions_after_the_last_binding(self):
        """What apply does after it last binds the target, up to the removal. A hash, an open-file check or a Drive
        lookup there would show up in the list and fail the test."""
        for role in ('stage', 'pack'):
            with self.subTest(role=role):
                self.fixture()
                steps = []

                def note(owner, step):
                    real = getattr(owner, step)

                    def noted(*args, **options):
                        steps.append(step)
                        return real(*args, **options)
                    return mock.patch.object(owner, step, noted)
                patches = [note(self.module, step) for step in (
                    'remove_entry', 'check_path', 'remove_bound', 'copy_digests', 'inspect_tree', 'inspect_work_copy',
                    'check_lsof', 'check_drive_copy', 'check_eval_ruling', 'WorkCopy', 'work_copy_git', 'copy_identity')]
                patches += [note(hashlib, 'file_digest'), note(hashlib, 'md5'), note(os, 'unlink')]
                # The quick questions hash receipts and the ruling whole. A hash fed in pieces, or one of the target's
                # own bytes, is a file being hashed.
                target, real_sha256 = self.targets[role], hashlib.sha256
                held = {path.read_bytes() for path in (target, *target.rglob('*')) if path.is_file()}

                def hashed(*data, **options):
                    if not data or data[0] in held:
                        steps.append('sha256 of a file')
                    return real_sha256(*data, **options)
                patches.append(mock.patch.object(hashlib, 'sha256', hashed))
                result = self.apply(self.row(target), patches=patches)
                self.assertEqual(result.returncode, 0, result.text)
                last = steps[steps.index('remove_entry'):]
                last = last[:min(last.index(end) for end in ('remove_bound', 'unlink') if end in last)]
                last = last[len(last) - last[::-1].index('check_path'):]
                self.assertEqual(last, ['check_eval_ruling', 'WorkCopy', 'work_copy_git', 'copy_identity',
                                        'check_eval_ruling'])

    def test_write_after_the_last_check(self):
        """Each file is still the hashed one at its unlink: a rewrite with the size and mtime put back stops it."""
        self.fixture()
        child = self.stage / 'notes/a.txt'
        real, calls = self.module.confirm_root, []

        def confirm(bound):
            real(bound)
            calls.append(bound)
            if len(calls) == 3:  # apply's own preview, the last proof, then remove_bound right before the unlinks
                info = child.stat()
                child.write_bytes(b'ALPHA')
                os.utime(child, ns=(info.st_atime_ns, info.st_mtime_ns))
        result = self.apply(self.row(self.stage), patches=[mock.patch.object(self.module, 'confirm_root', confirm)])
        self.assertEqual(result.returncode, 1, result.text)
        self.assertIn('tree changed during removal: notes/a.txt', result.stderr)
        self.assertEqual(child.read_bytes(), b'ALPHA')


if __name__ == '__main__':
    unittest.main()
