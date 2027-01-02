"""guarded-remove kinds source-copy and identical-copy: folders with a surviving copy.

Fixture-only: every repository is synthetic and lives under a temporary home. Git is real. GUARDED_REMOVE_SCRIPT runs
the same cases against another copy of the remover (the base copy for fail-first, broken copies for the mutation run).
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
import zlib

if __package__:
    from . import test_guarded_remove as fixtures
else:
    import test_guarded_remove as fixtures

# Each deny list has a tracked name here.
LISTED = {'src/token_store.py': 'secret', 'src/backup_daily.py': 'backup', 'data/seed.db': 'database',
          'models/tiny.onnx': 'model', 'models/head.bin': 'model', 'secrets/readme.txt': 'secret'}
FIRST = {'.gitignore': '/.build.noindex/\n', 'src/app.py': 'one\n', 'src/Upper.py': 'upper\n', 'README.md': 'first\n',
         **dict.fromkeys(LISTED, 'tracked\n')}


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+ (fd-bound removal)')
class CopyFixture(unittest.TestCase):
    stub = fixtures.GuardedRemoveTests.stub
    child_env = fixtures.GuardedRemoveTests.child_env
    command_row = staticmethod(fixtures.GuardedRemoveTests.command_row)
    run_tool = fixtures.GuardedRemoveTests.run_tool
    apply_with = fixtures.GuardedRemoveTests.apply_with
    preview_id = fixtures.GuardedRemoveTests.preview_id
    verdicts = fixtures.GuardedRemoveTests.verdicts
    receipts_path = fixtures.GuardedRemoveTests.receipts_path
    receipts = fixtures.GuardedRemoveTests.receipts
    unused_hook = fixtures.GuardedRemoveTests.unused_hook
    tearDown = fixtures.GuardedRemoveTests.tearDown

    def git(self, *args):
        done = subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                               *map(str, args)], check=True, capture_output=True, env=self.module.git_env())
        return done.stdout

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD').decode().strip()

    @staticmethod
    def put(root, files):
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def unpack(self, name, commit):
        """What `git archive <commit> | tar -x` leaves."""
        folder = self.repo / '.build.noindex' / name
        folder.mkdir(parents=True)
        subprocess.run(['tar', '-xf', '-', '-C', str(folder)], input=self.git('archive', commit), check=True,
                       env=self.module.git_env())
        return folder

    def row(self, *commits, path=None, **extra):
        return dict(kind='source-copy', path=str(path or self.copy), commits=list(commits or (self.first,)),
                    reason='fixture', authority='test ruling', **extra)

    def saved(self):
        # Real temporary roots must refuse, so the saved copies get a durable parent (as in the released-clone tests).
        local = fixtures.SCRIPT.parents[1] / 'docs.local'
        local.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(prefix='source-copy-saved-', dir=local)
        self.addCleanup(folder.cleanup)
        return Path(folder.name).resolve()

    def refused(self, needle, row=None):
        result = self.run_tool([row or self.row()])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn(needle, result.stdout)
        return result.stdout

    def removed(self, row=None):
        row = row or self.row()
        result = self.apply_with([row])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.lexists(row['path']))

    def stopped_apply(self, needle, row=None, **options):
        result = self.apply_with([row or self.row()], **options)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(needle, result.stderr)


class SourceCopyTests(CopyFixture):
    def setUp(self):
        fixtures.GuardedRemoveTests.setUp(self)
        self.repo = self.home / 'work/project'
        self.repo.mkdir(parents=True)
        self.git('init', '-q')
        self.put(self.repo, FIRST)
        (self.repo / 'latest').symlink_to('src/app.py')
        self.first = self.commit()
        self.put(self.repo, {'src/app.py': 'two\n', 'src/new.py': 'new\n'})
        self.second = self.commit()
        self.git('update-ref', 'refs/remotes/origin/main', self.second)
        self.copy = self.unpack('run/old', self.first)

    # ------------------------------------------------------------ accepted
    def test_one_commit(self):
        beside = self.unpack('run/new', self.second)
        self.removed()
        self.assertTrue((beside / 'src/app.py').is_file())
        self.assertEqual((self.repo / 'src/app.py').read_text(), 'two\n')
        done = self.receipts()[-1]
        self.assertEqual((done['verdict'], done['commits'], done['saved_to']), ('REMOVED', [self.first], None))
        self.git('fsck', '--full')

    def test_mix_of_two_commits(self):
        shutil.copy(self.repo / 'src/app.py', self.copy / 'src/app.py')
        shutil.copy(self.repo / 'src/new.py', self.copy / 'src/new.py')
        self.refused('2 files fit no listed commit and no copy under saved_to: src/app.py, src/new.py')
        self.removed(self.row(self.first, self.second))

    def test_partly_gone_and_empty(self):
        shutil.rmtree(self.copy / 'src')
        (self.copy / 'README.md').unlink()
        self.removed()
        self.copy.mkdir()
        self.removed()

    def test_commit_reached_by_a_tag_only(self):
        self.git('update-ref', '-d', 'refs/remotes/origin/main')
        self.git('tag', 'v1', self.first)
        self.removed()

    # ------------------------------------------------------------ rule 1: the place
    def test_wrong_place(self):
        inside = self.unpack('run/other', self.first)
        cases = {self.repo / 'src': 'name the top folder of one copy below',
                 self.repo / '.build.noindex': 'name the top folder of one copy below'}
        for path, needle in cases.items():
            with self.subTest(path=path.name):
                self.refused(needle, self.row(path=path))
        for top in (self.home / 'work', self.repo / 'sub'):  # outside a checkout, and not at its top
            path = top / '.build.noindex/copy'
            shutil.copytree(inside, path, symlinks=True)
            with self.subTest(top=top.name):
                self.refused('name one copy below .build.noindex or .build at the top', self.row(path=path))

    def test_not_ignored(self):
        (self.repo / '.gitignore').write_text('')
        self.refused('holds files Git does not ignore')

    def test_tracked_inside(self):
        self.git('add', '-f', self.copy / 'README.md')
        self.refused('Git tracks content here')

    def test_git_metadata_inside(self):
        for number, (name, make) in enumerate((('.git', Path.mkdir), ('src/.git', Path.touch), ('src/.GIT', Path.mkdir))):
            with self.subTest(name=name):
                make(self.copy / name)
                self.refused('path is a Git repository root' if name == '.git' else f'contains Git metadata ({name})')
                (self.copy / name).rename(self.base / f'gone-{number}')

    def other_owner(self, needle, root_uid):
        """Everything belongs to root_uid's neighbour, as this process sees it, except the copy's own folder."""
        with self.module.check_path(self.copy, self.home, source_copy=True) as bound:
            fields = {name: getattr(bound.info, name) for name in dir(bound.info) if name.startswith('st_')}
            bound.info = types.SimpleNamespace(**dict(fields, st_uid=root_uid))
            with mock.patch.object(self.module.os, 'getuid', lambda uid=os.getuid(): uid + 1), \
                    self.assertRaisesRegex(self.module.Refused, needle):
                self.module.source_copy_proof(bound, self.home, self.row(), [], {})

    def test_other_owner(self):
        self.other_owner(r"\.gitignore is .* another user's", os.getuid() + 1)

    def test_other_owner_of_an_empty_copy(self):
        shutil.rmtree(self.copy)
        self.copy.mkdir()
        self.other_owner("own folder is another user's", os.getuid())

    # ------------------------------------------------------------ rule 2: the bytes
    def test_commit_must_be_reached(self):
        self.put(self.repo, {'local.py': 'local\n'})
        local = self.commit()
        output = self.refused(f'no tag or remote-tracking branch reaches commit {local}', self.row(self.first, local))
        self.assertNotIn('push', output.lower())

    def test_blobs_must_be_readable(self):
        """The commit and its trees are there, but Git cannot give one file's bytes back."""
        blob = self.git('rev-parse', f'{self.first}:README.md').decode().strip()
        stored = self.repo / '.git/objects' / blob[:2] / blob[2:]
        stored.chmod(0o644)
        cases = {'other bytes': zlib.compress(b'blob 6\0other\n'), 'damaged': b'damaged', 'missing': None}
        for name, data in cases.items():
            with self.subTest(blob=name):
                if data is None:
                    stored.unlink()
                else:
                    stored.write_bytes(data)
                self.refused('Git cannot read README.md back from the listed commits')
        self.assertEqual((self.copy / 'README.md').read_text(), 'first\n')

    def test_commit_must_exist_here(self):
        blob = self.git('rev-parse', f'{self.first}:README.md').decode().strip()
        for oid in ('0' * 40, blob):
            with self.subTest(oid=oid):
                self.refused(f'{oid} is not a commit in this checkout', self.row(oid))

    def test_commits_field(self):
        for commits in (None, [], 'x', [self.first[:12]], [self.first.upper() + 'A'], [7], [self.first] * 6):
            with self.subTest(commits=commits):
                self.refused('commits must list one to five full 40-hex commit ids', dict(self.row(), commits=commits))

    def test_same_size_and_time_but_other_bytes(self):
        path = self.copy / 'src/app.py'
        before = path.stat()
        path.write_text('0ne\n')
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.refused('1 file fits no listed commit and no copy under saved_to: src/app.py')

    def test_bytes_at_another_path(self):
        shutil.copy(self.copy / 'README.md', self.copy / 'src/README.md')
        self.refused('saved_to: src/README.md')

    def test_symlink(self):
        link = self.copy / 'latest'
        self.assertTrue(link.is_symlink())
        link.unlink()
        link.symlink_to('README.md')
        self.refused('1 link is in no listed commit: latest. List its commit or move it out')
        link.unlink()
        link.write_text('src/app.py')  # the blob's bytes, but in a regular file
        self.refused('saved_to: latest')

    def test_symlink_is_never_followed(self):
        outside = self.home / 'work/kept'
        outside.mkdir()
        (outside / 'file').write_text('mine')
        (self.repo / 'out').symlink_to(outside)
        tip = self.commit()
        self.git('update-ref', 'refs/remotes/origin/main', tip)
        self.removed(self.row(tip, path=self.unpack('run/link', tip)))
        self.assertEqual((outside / 'file').read_text(), 'mine')

    def test_git_filters_do_not_run(self):
        """With autocrlf Git itself calls this file unchanged. Its bytes are not the commit's."""
        self.git('config', 'core.autocrlf', 'true')
        (self.copy / 'README.md').write_bytes(b'first\r\n')
        self.refused('saved_to: README.md')

    # ------------------------------------------------------------ rule 3: files in no commit
    def test_bytecode(self):
        self.put(self.copy, {'src/__pycache__/app.cpython-314.pyc': 'code',
                             'src/__pycache__/app.cpython-314-pytest-9.0.pyc': 'code'})
        self.removed()

    def test_bytecode_without_its_source(self):
        cases = ('src/__pycache__/gone.cpython-314.pyc', 'src/app.cpython-314.pyc', 'src/__pycache__/app.txt',
                 '__pycache__/app.cpython-314.pyc')
        for rel in cases:
            with self.subTest(rel=rel):
                self.put(self.copy, {rel: 'code'})
                self.refused(f'saved_to: {rel}')
                (self.copy / rel).unlink()
        self.put(self.copy, {'src/app.py': 'edited\n', 'src/__pycache__/app.cpython-314.pyc': 'code'})
        self.refused('2 files fit')

    def test_bytecode_name_is_exact(self):
        for name in ('app.pyc', 'app.draft.pyc', 'app.draft.cpython-314.pyc', 'app.draft-2.pyc', 'app.cpython-314.opt-3.pyc',
                     'app.cpython-314-pytest-9.0.2.opt-1.pyc', 'app.cpython-314-pytest-draft.pyc'):
            with self.subTest(name=name):
                self.put(self.copy, {f'src/__pycache__/{name}': 'mine'})
                self.refused(f'saved_to: src/__pycache__/{name}')
                (self.copy / 'src/__pycache__' / name).unlink()

    def test_bytecode_is_a_regular_file(self):
        for name in ('app.cpython-314.pyc', 'backup_daily.cpython-314.pyc'):
            path = self.copy / 'src/__pycache__' / name
            path.mkdir(parents=True)
            with self.subTest(folder=name):
                self.refused(f'(src/__pycache__/{name})')
            path.rmdir()
            path.symlink_to('../app.py')
            with self.subTest(link=name):
                self.refused(f'1 link is in no listed commit: src/__pycache__/{name}')
            path.unlink()

    def test_hand_edited_file(self):
        self.put(self.copy, {'src/app.py': 'edited\n'})
        self.refused('saved_to: src/app.py')
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        self.refused('saved_to: src/app.py', row)
        self.put(saved, {'src/app.py': 'edited!\n'})
        self.refused('saved_to: src/app.py', row)
        self.put(saved, {'src/app.py': 'edited\n'})
        self.removed(row)
        self.assertEqual((saved / 'src/app.py').read_text(), 'edited\n')

    def test_saved_copy_changed_after_preview(self):
        self.put(self.copy, {'notes.md': 'mine\n'})
        saved = self.saved()
        self.put(saved, {'notes.md': 'mine\n'})
        row = self.row(saved_to=str(saved))
        preview = self.run_tool([row])
        self.put(saved, {'notes.md': 'other\n'})
        result = self.run_tool([row], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('notes.md', result.stderr)
        self.put(saved, {'notes.md': 'mine\n'})
        self.stopped_apply('saved copy changed during verification (notes.md)', row,
                           patches=(self.unused_hook(2, lambda: (saved / 'notes.md').unlink()),))
        self.assertEqual((self.copy / 'notes.md').read_text(), 'mine\n')

    def test_saved_copy_is_read_again_before_its_original_goes(self):
        """The saved copy goes or changes while an earlier entry is being removed."""
        saved, real = self.saved(), os.unlink
        row = self.row(saved_to=str(saved))
        for change in ('gone', 'changed'):
            for root in (self.copy, saved):
                self.put(root, {'src/zz-notes.md': 'mine\n'})

            def unlink(name, **kwargs):
                real(name, **kwargs)
                if name == 'app.py':
                    if change == 'gone':
                        real(saved / 'src/zz-notes.md')
                    else:
                        (saved / 'src/zz-notes.md').write_text('ours\n')

            self.put(self.copy, {'src/app.py': 'one\n'})
            with self.subTest(saved=change):
                self.stopped_apply('the saved copy of src/zz-notes.md is gone or changed. Save the file again, then '
                                   'preview again.', row, patches=(mock.patch.object(os, 'unlink', unlink),))
                self.assertFalse((self.copy / 'src/app.py').exists())
                self.assertEqual((self.copy / 'src/zz-notes.md').read_text(), 'mine\n')
        self.put(saved, {'src/zz-notes.md': 'mine\n'})
        self.removed(row)
        self.assertEqual((saved / 'src/zz-notes.md').read_text(), 'mine\n')

    def test_original_changed_while_its_saved_copy_is_read(self):
        saved = self.saved()
        for root in (self.copy, saved):
            self.put(root, {'notes.md': 'mine\n'})
        real = self.module.blob_id

        def reading(fd, name, info):
            done = real(fd, name, info)
            if name == 'notes.md' and not (self.copy / '.gitignore').exists():  # the removal has begun
                (self.copy / 'notes.md').write_text('newer\n')
            return done

        self.stopped_apply('notes.md is not the entry that was checked', self.row(saved_to=str(saved)),
                           patches=(mock.patch.object(self.module, 'blob_id', reading),))
        self.assertEqual((self.copy / 'notes.md').read_text(), 'newer\n')

    @unittest.skipUnless(sys.platform == 'darwin', 'needs macOS xattr')
    def test_forks_and_attributes(self):
        """The bytes of a resource fork or an attribute are in no commit, so the copy may hold the only ones."""
        xattr = '/usr/bin/xattr'
        for name, rel in (('com.apple.ResourceFork', 'README.md'), ('com.example.note', '.'),
                          ('com.example.note', 'src'), ('com.example.note', 'latest')):
            path = str(self.copy / rel)
            with self.subTest(rel=rel):
                subprocess.run([xattr, '-s', '-w', name, 'mine', path], check=True, capture_output=True)
                self.refused(f"source-copy: extended attribute '{name}' ({rel})")
                subprocess.run([xattr, '-s', '-d', name, path], check=True, capture_output=True)
        subprocess.run([xattr, '-w', 'com.apple.quarantine', '0081;0;fixture;', str(self.copy / 'README.md')], check=True)
        self.removed()

    def test_saved_to_place(self):
        self.put(self.copy, {'notes.md': 'mine\n'})
        temporary = self.base / 'saved'
        self.put(temporary, {'notes.md': 'mine\n'})
        for folder, needle in ((self.copy, 'saved_to'), (temporary, 'saved_to is in a temporary folder'),
                               ('relative', 'source-copy: saved_to must be an absolute')):
            with self.subTest(folder=str(folder)):
                self.refused(needle, self.row(saved_to=str(folder)))
        # Only the copy itself holds the file, so its own folder can never be the proof, temporary or not.
        with self.assertRaisesRegex(self.module.Refused, 'overlaps a manifest target'), \
                mock.patch.object(self.module, 'overlaps_by_identity', lambda *_: False):
            self.module.saved_folder(str(self.copy / 'src'), [self.row()])

    def test_refusal_names_five_paths_and_the_count(self):
        self.put(self.copy, {f'extra-{number}': 'x' for number in range(7)})
        self.refused('7 files fit no listed commit and no copy under saved_to: '
                     'extra-0, extra-1, extra-2, extra-3, extra-4 (+2 more). Name the commit or save the files')

    # ------------------------------------------------------------ rule 4: the name lists
    def test_listed_names(self):
        for rel in LISTED:
            self.assertTrue((self.copy / rel).is_file())
        self.removed()

    def test_listed_names_unproven(self):
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        self.assertEqual(self.run_tool([row]).returncode, 0)
        for rel, label in LISTED.items():
            if rel.startswith('secrets/'):
                continue  # the folder has the listed name, not the file
            with self.subTest(rel=rel):
                for root in (self.copy, saved):
                    self.put(root, {rel: 'edited\n'})
                self.refused(f'contains {label} ({rel})', row)
                self.put(self.copy, {rel: 'tracked\n'})

    def test_listed_bytecode_of_a_proven_source(self):
        self.put(self.copy, {f'src/__pycache__/backup_daily.{tag}.pyc': 'code' for tag in (
            'cpython-314', 'cpython-314.opt-1', 'cpython-314.opt-2', 'cpython-314-pytest-9.0.2')})
        self.removed()

    def test_listed_bytecode_without_a_proven_source(self):
        """A saved copy proves the bytecode itself, so only the name list is left to refuse it."""
        rel, saved = 'src/__pycache__/backup_daily.cpython-314.pyc', self.saved()
        for root in (self.copy, saved):
            self.put(root, {rel: 'code', 'src/backup_daily.py': 'edited\n'})
        row = self.row(saved_to=str(saved))
        with self.subTest(source='edited'):
            self.refused(f'contains backup ({rel})', row)
        (self.copy / 'src/backup_daily.py').unlink()
        with self.subTest(source='missing'):
            self.refused(f'contains backup ({rel})', row)

    def test_listed_bytecode_with_another_name(self):
        """Saved copies prove the files themselves, so only the name list is left to refuse them."""
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        for name in ('backup_daily.pyc', 'backup_daily.cpython-314.opt-9.pyc', 'backup_daily.draft-2.pyc'):
            rel = f'src/__pycache__/{name}'
            with self.subTest(name=name):
                for root in (self.copy, saved):
                    self.put(root, {rel: 'mine'})
                self.refused(f'contains backup ({rel})', row)
                (self.copy / rel).unlink()

    def test_listed_folder_in_no_commit(self):
        (self.copy / 'src/backups').mkdir()
        self.refused('contains backup (src/backups)')

    def test_session_history_requires_commit(self):
        self.put(self.repo, {'sessions/log.jsonl': '{}\n'})
        tip = self.commit()
        self.git('update-ref', 'refs/remotes/origin/main', tip)
        folder = self.unpack('run/history', tip)
        saved = self.saved()
        self.put(saved, {'sessions/other.jsonl': 'edited'})
        self.put(folder, {'sessions/other.jsonl': 'edited'})
        self.refused('contains session history (sessions/other.jsonl)',
                     self.row(tip, path=folder, saved_to=str(saved)))
        (folder / 'sessions/other.jsonl').unlink()
        self.removed(self.row(tip, path=folder))

    def test_denied_folder_requires_proven_children(self):
        saved = self.saved()
        for root in (saved, self.copy):
            self.put(root, {'secrets/loose': 'extra'})
        self.refused('contains secret (secrets)', self.row(saved_to=str(saved)))

    # ------------------------------------------------------------ rule 5: use and change
    def test_hard_link(self):
        os.link(self.copy / 'README.md', self.home / 'work/second')
        self.refused('README.md has a second hard link')

    def test_special_file(self):
        os.mkfifo(self.copy / 'pipe')
        self.refused('pipe is a special file')

    def test_open_file(self):
        self.stub('lsof', 'echo reader; exit 0')
        self.refused('busy: a process has a file open')

    def test_program_names_the_copy(self):
        self.ps.communicate.return_value = (self.command_row(81, 1, f'tool {self.copy}/src'), None)
        self.refused('source-copy: process 81 names the target')

    def test_changed_between_preview_and_apply(self):
        path = self.copy / 'src/app.py'
        for text in ('0ne\n', 'one\n'):  # other bytes, then the same bytes written again
            with self.subTest(text=text):
                path.write_text('one\n')
                preview = self.run_tool([self.row()])
                self.assertEqual(preview.returncode, 0, preview.stdout)
                before = path.stat()
                path.write_text(text)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                result = self.run_tool([self.row()], '--apply', '--preview', self.preview_id(preview))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('changed since', result.stderr)
                self.assertTrue(path.is_file())

    def test_changed_during_the_final_checks(self):
        path = self.copy / 'src/app.py'
        self.stopped_apply('source-copy: changed during the checks',
                           patches=(self.unused_hook(2, lambda: path.write_text('0ne\n')),))
        self.assertEqual(path.read_text(), '0ne\n')
        self.assertTrue((self.copy / 'README.md').is_file())

    def test_tracked_during_the_final_checks(self):
        def track():
            self.git('add', '-f', self.copy / 'README.md')
        self.stopped_apply('Git tracks content here', patches=(self.unused_hook(2, track),))
        self.assertTrue((self.copy / 'README.md').is_file())

    # ------------------------------------------------------------ rule 6: a stop
    def test_finish_after_a_stop(self):
        """Upper.py sorts before __pycache__: were it to go first, its bytecode would be left unproven."""
        for call, name in (('unlink', 'README.md'), ('unlink', 'Upper.py'), ('unlink', 'app.py'), ('unlink', 'latest'),
                           ('rmdir', '__pycache__'), ('rmdir', 'src'), ('rmdir', 'stop')):
            with self.subTest(stop=name):
                copy = self.unpack(f'{call}-{name}/stop', self.first)
                self.put(copy, {'src/__pycache__/Upper.cpython-314.pyc': 'code',
                                'src/__pycache__/app.cpython-314.pyc': 'code'})
                row, real = self.row(path=copy), getattr(os, call)

                def stop(path, **kwargs):
                    if path == name:
                        raise OSError('fixture stop')
                    real(path, **kwargs)

                self.stopped_apply('fixture stop', row, patches=(mock.patch.object(os, call, stop),))
                self.assertTrue(copy.is_dir())
                self.removed(row)

    def test_stop_right_after_a_source_went(self):
        copy = self.unpack('late/stop', self.first)
        self.put(copy, {'src/__pycache__/Upper.cpython-314.pyc': 'code'})
        real = os.unlink

        def stop(path, **kwargs):
            real(path, **kwargs)
            if path == 'Upper.py':
                raise OSError('fixture stop')

        row = self.row(path=copy)
        self.stopped_apply('fixture stop', row, patches=(mock.patch.object(os, 'unlink', stop),))
        self.assertFalse((copy / 'src/Upper.py').exists())
        self.removed(row)


class IdenticalCopyTests(CopyFixture):
    def setUp(self):
        fixtures.GuardedRemoveTests.setUp(self)
        self.repo = self.home / 'work/project'
        self.repo.mkdir(parents=True)
        self.git('init', '-q')
        self.copy = self.repo / 'docs.local/old'
        self.kept = self.repo / 'docs.local/current'
        self.put(self.repo, {'.gitignore': '/docs.local/\n/.build.noindex/\n'})
        self.put(self.copy, {'item': 'same'})
        self.put(self.kept, {'nested/other': 'same'})

    def row(self, path=None, kept=None, **extra):
        return dict(kind='identical-copy', path=str(path or self.copy), kept=str(kept or self.kept),
                    reason='fixture', authority='test ruling', **extra)

    def test_proven_and_receipts(self):
        self.put(self.copy, dict.fromkeys(LISTED, 'same'))
        self.removed()
        self.assertEqual((self.kept / 'nested/other').read_text(), 'same')
        for receipt in self.receipts():
            self.assertEqual((receipt['kept'], receipt['saved_to'], receipt['kept_files'], receipt['saved_files']),
                             (str(self.kept), None, 1 + len(LISTED), 0))
        self.copy = self.repo / '.build.noindex/second'
        self.copy.mkdir(parents=True)
        self.removed()

    def test_unproven(self):
        self.put(self.copy, {'item': 'sAme'})
        self.refused('1 unproven file: item')
        self.put(self.copy, {f'x{i}': 'extra' for i in range(6)})
        self.refused('7 unproven files: item, x0, x1, x2, x3 (+2 more)')

    def test_saved_path_and_bytes(self):
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        self.put(self.copy, {'dir/data.txt': 'edit'})
        self.put(saved, {'elsewhere': 'edit'})
        self.refused('1 unproven file: dir/data.txt', row)
        self.put(saved, {'dir/data.txt': 'edIt'})
        self.refused('1 unproven file: dir/data.txt', row)
        self.put(saved, {'dir/data.txt': 'edit'})
        self.removed(row)
        done = self.receipts()[-1]
        self.assertEqual((done['saved_to'], done['kept_files'], done['saved_files']), (str(saved), 1, 1))
        self.assertEqual((saved / 'dir/data.txt').read_text(), 'edit')

    def test_saved_listed_names(self):
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        for folder in (self.copy, saved):
            self.put(folder, {'token_store.py': 'code', 'data/seed.db': 'data'})
        self.refused('contains database (data/seed.db)', row)
        self.put(self.kept, {'seed': 'data'})
        self.refused('contains secret (token_store.py)', row)
        self.put(self.kept, {'source': 'code'})
        self.removed(row)
        done = self.receipts()[-1]
        self.assertEqual((done['kept_files'], done['saved_files']), (3, 0))

    def test_saved_unique_size(self):
        saved = self.saved()
        for folder in (self.copy, saved):
            self.put(folder, {'notes': 'longer than the kept file'})
        self.removed(self.row(saved_to=str(saved)))
        self.assertEqual(self.receipts()[-1]['saved_files'], 1)

    def test_links(self):
        (self.copy / 'link').symlink_to('../missing')
        (self.kept / 'different').symlink_to('../missing')
        self.refused('1 unproven file: link')
        link = self.kept / 'link'
        link.symlink_to('missing')
        self.refused('1 unproven file: link')
        link.unlink()
        link.symlink_to('../missing')
        self.removed()
        self.assertEqual(os.readlink(link), '../missing')

    def test_saved_link_and_no_follow(self):
        saved = self.saved()
        row = self.row(saved_to=str(saved))
        (self.copy / 'link').symlink_to('item')
        (saved / 'link').symlink_to('item')
        self.put(self.copy, {'data': 'mine'})
        self.put(saved, {'other': 'mine'})
        (saved / 'data').symlink_to('other')
        self.refused('1 unproven file: data', row)
        (saved / 'data').unlink()
        self.put(saved, {'data': 'mine'})
        self.removed(row)
        self.assertEqual(self.receipts()[-1]['saved_files'], 2)

    def test_hard_link(self):
        os.link(self.copy / 'item', self.kept / 'alias')
        self.refused('item has a second hard link')

    def test_proving_inode(self):
        # Move the proof into the target after indexing. The link count is still one.
        index = self.module.kept_index

        def move(*args):
            result = index(*args)
            (self.kept / 'nested/other').replace(self.copy / 'item')
            return result

        with mock.patch.object(self.module, 'kept_index', move):
            self.refused('proof of item is the same inode')

    def test_saved_overlap(self):
        # As in test_saved_to_place, isolate the path check from the temporary home check.
        with mock.patch.object(self.module, 'overlaps_by_identity', return_value=False):
            self.refused('saved_to overlaps a manifest target', self.row(saved_to=str(self.copy)))
        alternate = self.repo / 'docs.local/third'
        alternate.mkdir()
        rows = [self.row(saved_to=str(alternate)), self.row(path=alternate)]
        result = self.run_tool(rows)
        self.assertEqual(result.stdout.count('manifest conflict:'), 2, result.stdout)

    def test_places(self):
        for path in (self.copy.parent, self.repo / '.build.noindex', self.repo / 'sub/docs.local/old',
                     self.repo / '.build/copy', self.repo / 'docs.local/dir/old'):
            path.mkdir(parents=True, exist_ok=True)
            with self.subTest(path=path):
                self.refused('at the top of its Git checkout', self.row(path=path))

    def test_kept_overlap(self):
        inside = self.copy / 'inside'
        inside.mkdir()
        for path in (inside, self.copy, self.copy.parent):
            with self.subTest(path=path):
                self.refused('kept overlaps', self.row(kept=path))

    def test_manifest_conflict(self):
        alternate = self.repo / 'docs.local/third'
        alternate.mkdir()
        for proof in (self.kept, self.kept / 'nested'):
            with self.subTest(proof=proof):
                result = self.run_tool([self.row(kept=proof), self.row(path=self.kept, kept=alternate)])
                self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
                self.assertEqual(result.stdout.count('manifest conflict:'), 2)
                self.assertIn('kept', result.stdout)

    def test_kept_git_component(self):
        kept = self.kept / '.git/files'
        self.put(kept, {'other': 'same'})
        self.refused('kept must be below', self.row(kept=kept))

    def test_session_ancestor(self):
        repo = self.repo.rename(self.repo.with_name('sessions'))
        self.put(repo / 'docs.local/old', {'log.jsonl': 'same'})
        self.refused('contains session history (log.jsonl)',
                     self.row(path=repo / 'docs.local/old', kept=repo / 'docs.local/current'))

    def test_kept_place(self):
        alias = self.kept.parent / 'alias'
        alias.symlink_to(self.kept)
        self.refused('symlink', self.row(kept=alias))
        self.refused('same checkout', self.row(kept=self.repo / 'work'))
        self.git('init', '-q', self.kept / 'nested')
        sub = self.kept / 'nested/files'
        sub.mkdir()
        self.refused('same checkout', self.row(kept=sub))
        self.refused('kept must be an absolute', self.row(kept='relative'))

    def test_git(self):
        ignore = self.repo / '.gitignore'
        ignore.write_text('item\n')
        self.refused('Git does not ignore this copy')
        ignore.write_text('')
        self.git('add', self.copy / 'item')
        ignore.write_text('/docs.local/\n')
        self.refused('Git tracks content here')

    def test_metadata(self):
        self.put(self.copy, {'dir/.git': 'same'})
        self.refused('contains Git metadata')

    def test_busy(self):
        self.stub('lsof', 'echo reader; exit 0')
        self.refused('busy: a process has a file open')

    def test_running(self):
        self.ps.communicate.return_value = (self.command_row(81, 1, f'tool {self.copy}/item'), None)
        self.refused('identical-copy: process 81 names the target')

    def test_names(self):
        for folder in (self.copy, self.kept):
            with self.subTest(folder=folder):
                denied = folder.rename(folder.with_name('backup'))
                try:
                    row = self.row(path=denied) if folder == self.copy else self.row(kept=denied)
                    self.refused('backup deny list', row)
                finally:
                    denied.rename(folder)
        self.put(self.copy, {'sessions/log.jsonl': 'same'})
        self.refused('contains session history (sessions/log.jsonl)')

    def test_attribute(self):
        with mock.patch.object(self.module, 'attribute_names', return_value=['com.example.note']):
            self.refused("identical-copy: extended attribute 'com.example.note' (.)")

    def test_caps(self):
        (self.copy / 'item').unlink()  # Only kept exceeds the caps.
        for cap, message in [('MAX_IDENTICAL_ENTRIES', 'entry limit'), ('MAX_IDENTICAL_BYTES', 'size limit')]:
            with self.subTest(cap=cap), mock.patch.object(self.module, cap, 0):
                self.refused(message)

    def test_shared_index(self):
        second = self.repo / 'docs.local/second'
        self.put(second, {'two': 'same'})
        read = self.module.copy_sha256
        hits = []

        def count(fd, name, info):
            if name == 'other':
                hits.append(name)
            return read(fd, name, info)

        with mock.patch.object(self.module, 'copy_sha256', count):
            result = self.apply_with([self.row(), self.row(path=second)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(hits, ['other', 'other'])  # once in preview, once across both phases of apply

    def test_target_caps(self):
        self.put(self.copy, {'two': 'same', 'three': 'same'})
        for cap, limit, message in [('MAX_IDENTICAL_ENTRIES', 2, 'entry limit'), ('MAX_IDENTICAL_BYTES', 7, 'size limit')]:
            with self.subTest(cap=cap), mock.patch.object(self.module, cap, limit):
                self.refused(message)

    def test_size_before_hash(self):
        self.put(self.copy, {'item': 'different length'})
        read = self.module.copy_sha256
        with mock.patch.object(self.module, 'copy_sha256', wraps=read) as digest:
            self.refused('1 unproven file: item')
        self.assertNotIn('item', [call.args[1] for call in digest.call_args_list])

    def test_stale_index(self):
        proof = self.kept / 'nested/other'
        result = self.run_tool([self.row()], patches=(self.unused_hook(1, proof.unlink),))
        self.assertEqual(self.verdicts(result), ['REFUSED'], result.stdout)
        self.assertIn('proof of item', result.stdout)

    def test_target_changes_during_last_stat(self):
        self.put(self.copy, {'first': 'same'})
        real = os.stat

        def stat(name, **kwargs):
            info = real(name, **kwargs)
            if name == 'other' and not (self.copy / 'first').exists():
                (self.copy / 'item').write_text('new bytes')
            return info

        self.stopped_apply('item is not the entry', patches=(mock.patch.object(os, 'stat', stat),))
        self.assertEqual((self.copy / 'item').read_text(), 'new bytes')

    def test_proof_replaced_since_preview(self):
        preview = self.run_tool([self.row()])
        proof = self.kept / 'nested/other'
        proof.rename(self.kept / 'old')
        proof.write_text('same')
        result = self.run_tool([self.row()], '--apply', '--preview', self.preview_id(preview))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('tree changed since the preview', result.stderr)
        self.assertTrue((self.copy / 'item').exists())

    def test_nested_target_in_proof(self):
        kept = self.repo / '.build.noindex/current'
        self.put(kept, {'nested/item': 'same'})
        other = dict(kind='source-copy', path=str(kept / 'nested'), commits=['0' * 40],
                     reason='fixture', authority='fixture')
        result = self.run_tool([self.row(kept=kept), other])
        self.assertEqual(self.verdicts(result), ['REFUSED', 'REFUSED'], result.stdout)
        self.assertEqual(result.stdout.count('manifest conflict:'), 2)

    def test_protected_root(self):
        self.refused('protected root', self.row(path=self.home / '.config/project/docs.local/old'))

    def test_git_in_outer_checkout(self):
        outer = self.repo.parent
        self.git('init', '-q', outer)
        self.git('-C', outer, 'update-index', '--add', '--cacheinfo', '100644', '1' * 40,
                 'project/docs.local/old/item')
        self.refused('Git tracks content here')

    def test_special_file(self):
        os.mkfifo(self.copy / 'pipe')
        self.refused('pipe is a special file')

    def changed_device(self, entry):
        walk = self.module.walk_fd

        def changed_device(fd):
            for rel, info, parent, name in walk(fd):
                if rel == entry:
                    fields = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
                    info = types.SimpleNamespace(**dict(fields, st_dev=info.st_dev + 1))
                yield rel, info, parent, name

        return mock.patch.object(self.module, 'walk_fd', changed_device)

    def test_single_device(self):
        with self.changed_device('item'):
            self.refused('mount point')

    def test_kept_mount(self):
        with self.changed_device('nested'):
            self.refused('mount point in kept (nested)')

    def test_proof_race_and_resume(self):
        real = os.unlink
        proof = self.kept / 'nested/other'
        for change in ('gone', 'rewrite', 'parent symlink', 'replace', 'target', 'saved', 'link'):
            saved = self.saved()
            row = self.row(saved_to=str(saved))
            self.put(self.copy, {'first': 'same', 'item': 'same', 'later': 'same'})
            if change == 'saved':
                for root in (self.copy, saved):
                    self.put(root, {'item': 'edit'})
            if change == 'link':
                for root in (self.copy, self.kept):
                    (root / 'item').unlink(missing_ok=True)
                    (root / 'item').symlink_to('missing')

            def unlink(name, **kwargs):
                real(name, **kwargs)
                if name != 'first':
                    return
                if change == 'parent symlink':
                    proof.parent.rename(self.kept / 'moved')
                    proof.parent.symlink_to('moved')
                elif change == 'link':
                    real(self.kept / 'item')
                elif change == 'saved':
                    real(saved / 'item')
                elif change in ('gone', 'replace'):
                    real(proof)
                    if change == 'replace':
                        proof.write_text('same')
                else:
                    path = self.copy / 'item' if change == 'target' else proof
                    before = path.stat()
                    path.write_text('sAme')
                    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

            with self.subTest(change=change):
                self.stopped_apply('item is not the entry' if change == 'target' else 'proof of item', row,
                                   patches=(mock.patch.object(os, 'unlink', unlink),))
                self.assertFalse((self.copy / 'first').exists())
                self.assertTrue(os.path.lexists(self.copy / 'item'))
                self.assertTrue((self.copy / 'later').exists())
                if change == 'parent symlink':
                    proof.parent.unlink()
                    (self.kept / 'moved').rename(proof.parent)
                if change == 'link':
                    (self.kept / 'item').symlink_to('missing')
                elif change == 'saved':
                    self.put(saved, {'item': 'edit'})
                else:
                    proof.write_text('same')
                    (self.copy / 'item').write_text('same')
                self.removed(row)


if __name__ == '__main__':
    unittest.main()
