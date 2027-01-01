"""scripts/fleet/disk-keeper.py in a synthetic home, with the real guarded-remove."""
import fcntl
import importlib.machinery
import importlib.util
import itertools
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / 'scripts/tests/lib/disk_keeper_driver.py'
KEEPER = ROOT / 'scripts/fleet/disk-keeper.py'
SLOTS = ('.m1-heavy.lock', '.m4-heavy.lock', '.m4-heavy-2.lock')
OLD = time.time() - 3 * 24 * 3600


@unittest.skipIf(sys.version_info < (3, 11), 'guarded-remove needs Python 3.11+')
class DiskKeeperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='disk-keeper-')
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.home, self.bin = self.base / 'home', self.base / 'bin'
        self.home.mkdir()
        self.bin.mkdir()
        self.inbox = self.base / 'inbox.md'
        self.inbox.write_text('')
        self.tools = self.base / 'tools.log'
        # No file is open anywhere, and nothing here reaches the network.
        self.stub('lsof', 'exit 1')
        self.stub('gh', 'echo "[]"')
        self.stub('sysctl', 'echo "total = 4096.00M  used = 1536.00M  free = 2560.00M  (encrypted)"')
        for tool in ('uv', 'pnpm'):
            self.stub(tool, f'echo "{tool} $*" >> "{self.tools}"')
        self.env = {'PATH': f'{self.bin}{os.pathsep}{os.environ.get("PATH", "/usr/bin:/bin")}', 'HOME': str(self.home),
                    'LANG': 'C.UTF-8', 'TMPDIR': str(self.base), 'DISK_KEEPER_FIXTURE': str(self.base),
                    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1'}
        self.constants(POST_FREED=1, FOLDER_SECONDS=2)
        self.config()
        self.free(50)

    # ------------------------------------------------------------ fixture
    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)

    def constants(self, **values):
        (self.base / 'constants.json').write_text(json.dumps(values))

    def config(self, **keeper):
        path = self.home / '.golems/ratchet/relay.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'sshHost': 'unused.example', 'remoteInbox': '/unused', 'diskKeeper': keeper,
                                    'escalate': {'name': 'orc', 'host': 'local', 'inbox': str(self.inbox)}}))

    def free(self, gib, total=1800, gains=None):
        gains = {str(path): size for path, size in (gains or {}).items()}
        (self.base / 'free.json').write_text(json.dumps({'free': gib, 'total': total, 'gains': gains}))

    def cache(self, name='.npm/_cacache', size=4096):
        path = self.home / name
        path.mkdir(parents=True)
        (path / 'entry.js').write_bytes(b'x' * size)
        return path

    def git(self, folder, *args):
        return subprocess.run(['git', '-C', str(folder), '-c', 'user.name=Fixture', '-c', 'user.email=f@example.com',
                               '-c', 'commit.gpgsign=false', *args], check=True, capture_output=True, text=True,
                              env=self.env).stdout

    def worktree(self, repo='app', branch='feat', merge=True):
        """A linked worktree with an ignored node_modules, three days old, its branch merged by a merge commit."""
        main = self.home / 'Gits' / repo
        if not main.exists():
            main.mkdir(parents=True)
            self.git(main, 'init', '-q', '-b', 'main')
            (main / '.gitignore').write_text('node_modules\n.worktrees\ndocs.local\n')
            (main / 'package.json').write_text('{}')
            self.git(main, 'add', '.')
            self.git(main, 'commit', '-qm', 'start')
        tree = main / '.worktrees' / branch
        self.git(main, 'worktree', 'add', '-q', '-b', branch, str(tree))
        (tree / f'{branch}.txt').write_text(branch)
        self.git(tree, 'add', '.')
        self.git(tree, 'commit', '-qm', branch)
        if merge:
            self.git(main, 'merge', '-q', '--no-ff', '-m', f'merge {branch}', branch)
        self.git(main, 'update-ref', 'refs/remotes/origin/main', 'main')
        self.git(main, 'symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')
        output = tree / 'node_modules'
        output.mkdir()
        (output / 'index.js').write_text('module.exports = 1')
        self.age(main)
        return tree

    def age(self, top):
        for folder, _, files in os.walk(top, topdown=False):
            for path in [*(os.path.join(folder, name) for name in files), folder]:
                os.utime(path, (OLD, OLD), follow_symlinks=False)

    def command(self, *args):
        return [sys.executable, '-B', str(DRIVER), *args]

    def keep(self, *args, code=0):
        result = subprocess.run(self.command(*args), env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def posts(self):
        return [line for line in self.inbox.read_text().splitlines() if line]

    def start_stalled(self, hold):
        """A run that stalls in the remover's first lsof question. Later questions are answered at once.
        Returns the run and its remover's pid."""
        started = self.base / 'started'
        started.unlink(missing_ok=True)
        self.stub('lsof', f'[ -s "{started}" ] && exit 1\necho $PPID > "{started}"\n{hold}\nexit 1')
        first = subprocess.Popen(self.command(), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True)
        self.addCleanup(first.stdout.close)
        deadline = time.monotonic() + 30
        while not (started.exists() and started.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        return first, int(started.read_text())

    def wait_for(self, happened):
        deadline = time.monotonic() + 30
        while not happened():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def receipts(self, verdict):
        path = self.home / '.golems/guarded-remove/receipts.jsonl'
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        return [row['path'] for row in rows if row['mode'] == 'apply' and row['verdict'] == verdict]

    def start_applying(self, output=subprocess.PIPE):
        """A run whose remover stands still in an apply, about to unlink. Returns the run and what lets it go on."""
        applying, hold = self.base / 'applying', self.base / 'hold-apply'
        applying.unlink(missing_ok=True)
        hold.touch()
        run = subprocess.Popen(self.command(), env=self.env, stdout=output, stderr=subprocess.STDOUT,
                               text=True, start_new_session=True)
        if run.stdout:
            self.addCleanup(run.stdout.close)
        self.addCleanup(hold.unlink, missing_ok=True)
        self.wait_for(applying.exists)
        return run, hold.unlink

    def rewind(self, hours, what='alarm'):
        """Make the last alarm, or the last clearing, this many hours older."""
        path = self.home / '.golems/fleet/disk-keeper.json'
        state = json.loads(path.read_text())
        state[what]['time'] -= hours * 3600
        path.write_text(json.dumps(state))

    # ------------------------------------------------------------ lines
    def test_at_or_above_the_work_line_logs_one_line_and_touches_nothing(self):
        cache, tree = self.cache(), self.worktree()
        for free, total in ((60, 1800), (45, 900)):
            self.free(free, total)
            out = self.keep()
            self.assertEqual(len(out.splitlines()), 1, out)
            self.assertIn(f'{free}.0 GiB free, at or above the work line ({free}.0 GiB)', out)
        self.assertTrue(cache.exists() and (tree / 'node_modules').exists())
        self.assertFalse(self.tools.exists())
        self.assertFalse((self.home / '.golems/guarded-remove').exists())
        self.assertEqual(self.posts(), [])

    def test_config_moves_the_lines_and_a_broken_one_falls_back(self):
        self.config(workGiB=40, alarmGiB=10)
        self.assertIn('at or above the work line (40.0 GiB)', self.keep())
        self.free(70)
        for bad in ({'workGiB': 'lots'}, {'workGiB': -1}, {'workGiB': True}, {'workGiB': float('nan')},
                    {'alarmGiB': float('inf')}, {'alarmGiB': 0}, {'alarmGiB': 61}, {'workGiB': 80, 'alarmGiB': 90}):
            with self.subTest(bad):
                self.config(**bad)
                out = self.keep()
                self.assertEqual(out.count('config: '), 1, out)
                self.assertIn('70.0 GiB free, at or above the work line (60.0 GiB)', out)

    # ------------------------------------------------------------ clearing
    def test_below_the_line_eligible_rows_go_and_refused_rows_stay(self):
        npm, yarn = self.cache(), self.cache('Library/Caches/Yarn')  # Yarn is not on the remover's closed list
        secret = self.cache('Library/Caches/pip')
        (secret / '.env').write_text('KEY=1')
        bun = self.cache('.bun/install/cache')
        tree = self.worktree()
        out = self.keep()
        self.assertTrue(bun.exists() and '.bun' not in out, out)
        self.assertFalse(npm.exists(), out)
        self.assertFalse((tree / 'node_modules').exists(), out)
        self.assertTrue((tree / 'feat.txt').exists())
        self.assertTrue(yarn.exists() and secret.exists(), out)
        self.assertRegex(out, r'REFUSED \(not measured\) cache ~/Library/Caches/Yarn: cache path is not on the closed cache list')
        self.assertEqual(self.tools.read_text().splitlines(), ['uv cache prune'])  # never pnpm
        receipts = [json.loads(line) for line in
                    (self.home / '.golems/guarded-remove/receipts.jsonl').read_text().splitlines()]
        self.assertEqual({row['kind'] for row in receipts}, {'cache', 'build-output'})
        self.assertEqual({row['path'] for row in receipts if row['verdict'] == 'REMOVED'},
                         {str(npm), str(tree / 'node_modules')})

    def test_only_merged_clean_quiet_unmarked_worktrees_give_up_build_output(self):
        kept = {}
        kept['branch not merged'] = self.worktree(branch='open', merge=False)
        kept['not clean'] = self.worktree(branch='dirty')
        (kept['not clean'] / 'new.txt').write_text('work')
        self.age(kept['not clean'])
        kept['has a KEEP marker'] = self.worktree(branch='marked')
        admin = Path(self.git(kept['has a KEEP marker'], 'rev-parse', '--absolute-git-dir').strip())
        until = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 86400))
        (admin / 'golems-keep.json').write_text(json.dumps({'who': 'a', 'why': 'b', 'expires': until}))
        locked = self.worktree(branch='locked')
        self.git(locked, 'worktree', 'lock', str(locked))
        excluded = self.worktree(repo='brainlayer')
        # Ageing covers the whole repository, so the recent change comes last.
        kept['changed in the last 24 hours'] = self.worktree(branch='recent')
        (kept['changed in the last 24 hours'] / 'node_modules/index.js').write_text('rebuilt')
        out = self.keep()
        for why, tree in kept.items():
            self.assertIn(f'1 {why}', out)
            self.assertTrue((tree / 'node_modules').exists(), why)
        self.assertTrue((locked / 'node_modules').exists() and (excluded / 'node_modules').exists(), out)
        self.assertNotIn('ELIGIBLE', out)

    def test_a_squash_merged_branch_counts_through_its_pull_request(self):
        tree = self.worktree(merge=False)
        head = self.git(tree, 'rev-parse', 'HEAD').strip()
        self.stub('gh', f'''echo '[{{"headRefOid": "{head}"}}]' ''')
        self.keep()
        self.assertFalse((tree / 'node_modules').exists())

    def test_largest_first_and_stops_ten_gib_above_the_line(self):
        small, middle = self.cache('.cache/pip', size=4096), self.cache('Library/Caches/pip', size=200_000)
        large = self.cache(size=400_000)
        self.free(50, gains={large: 19, middle: 1, small: 5})
        out = self.keep()
        self.assertFalse(large.exists(), out)
        self.assertFalse(middle.exists(), out)  # 69 GiB was above the line, but not yet 10 above it
        self.assertTrue(small.exists(), out)
        self.assertIn('70.0 GiB free after the run, 20.0 GiB freed', out)

    def test_a_worktree_claimed_during_the_run_keeps_its_build_output(self):
        second = self.home / '.golems/fleet/disk-keeper.remove.json'  # written once a removal begins
        until = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 86400))
        marker = json.dumps({'who': 'a', 'why': 'b', 'expires': until})
        for branch, claim, why in (('one', 'locked', 'is locked'), ('two', 'golems-keep.json', 'has a KEEP marker')):
            with self.subTest(why):
                tree = self.worktree(branch=branch)
                admin = Path(self.git(tree, 'rev-parse', '--absolute-git-dir').strip())
                self.stub('lsof', f"[ -e '{second}' ] && echo '{marker}' > '{admin / claim}'\nexit 1")
                second.unlink(missing_ok=True)
                self.free(50 if branch == 'one' else 45)
                out = self.keep()
                self.assertIn(f'its worktree {why}', out)
                self.assertTrue((tree / 'node_modules').exists())

    def check_worktree_change(self, change, why):
        tree = self.worktree()
        second = self.home / '.golems/fleet/disk-keeper.remove.json'
        self.stub('lsof', f"""if [ -e '{second}' ]; then
  cd '{tree}' || exit 2
  {change}
fi
exit 1""")
        out = self.keep()
        self.assertIn('ELIGIBLE', out)
        self.assertIn(f'kept {tree / "node_modules"}: its worktree {why}', out)
        self.assertTrue((tree / 'node_modules/index.js').exists())
        receipts = self.home / '.golems/guarded-remove/receipts.jsonl'
        self.assertFalse(any(json.loads(line)['mode'] == 'apply' for line in receipts.read_text().splitlines()))

    def test_tracked_edit_after_discovery_keeps_output(self):
        self.check_worktree_change('echo work > feat.txt', 'not clean')

    def test_hidden_file_after_discovery_keeps_output(self):
        self.check_worktree_change('git update-index --assume-unchanged feat.txt', 'hides files from git status')

    def test_recent_activity_after_discovery_keeps_output(self):
        self.check_worktree_change('touch feat.txt', 'changed in the last 24 hours')

    def test_lost_merge_after_discovery_keeps_output(self):
        self.check_worktree_change('git update-ref refs/remotes/origin/main HEAD^', 'branch not merged')

    def test_detached_after_discovery_keeps_output(self):
        self.check_worktree_change('git update-ref --no-deref HEAD HEAD', 'is no longer on a branch')

    def test_lock_during_the_second_merge_lookup_keeps_output(self):
        tree = self.worktree(merge=False)
        second = self.home / '.golems/fleet/disk-keeper.remove.json'
        head = self.git(tree, 'rev-parse', 'HEAD').strip()
        self.stub('gh', f"""[ ! -e '{second}' ] || git worktree lock '{tree}' || exit 2
echo '[{{"headRefOid": "{head}"}}]'""")
        out = self.keep()
        self.assertIn('its worktree is locked', out)
        self.assertTrue((tree / 'node_modules/index.js').exists())

    def test_apply_without_a_final_receipt_fails_the_job(self):
        cache = self.cache()
        (self.base / 'receipt-error').write_text('before')
        out = self.keep(code=1)
        self.assertFalse(cache.exists())
        self.assertEqual(self.receipts('REMOVED'), [])
        self.assertIn('apply unconfirmed (exit 2):', out)
        self.assertIn('receipt write failed', out)

    def test_failed_apply_with_a_visible_receipt_fails_the_job(self):
        cache = self.cache()
        (self.base / 'receipt-error').write_text('after')
        out = self.keep(code=1)
        self.assertFalse(cache.exists())
        self.assertEqual(self.receipts('REMOVED'), [str(cache)])
        self.assertIn('apply unconfirmed (exit 2):', out)
        self.assertNotIn('~/.npm/_cacache: done', out)

    def test_a_preview_that_turns_stale_removes_nothing(self):
        cache = self.cache()
        (self.base / 'change-before-apply').write_text(str(cache / 'entry.js'))
        out = self.keep()
        self.assertEqual((cache / 'entry.js').read_text(), 'changed after the preview')
        self.assertIn('tree or verdict changed since preview', out)
        self.assertEqual(self.posts(), [])

    def test_uv_lock_file_permission_error_fails_the_step(self):
        self.stub('uv', 'echo "error: cannot open cache.lock: permission denied" >&2; exit 2')
        out = self.keep(code=1)
        self.assertIn('step failed: uv prune', out)
        self.assertIn('permission denied', out)
        self.assertNotIn('a running uv', out)

    def test_a_running_uv_decides_through_its_own_lock(self):
        self.stub('uv', f'echo "uv $* after $UV_LOCK_TIMEOUT" >> "{self.tools}"\n'
                        'echo "error: Timeout (30s) when waiting for lock on the cache" >&2; exit 2')
        self.assertIn('uv: not pruned, a running uv holds its lock', self.keep())
        self.assertEqual(self.tools.read_text().splitlines(), ['uv cache prune after 30'])

    def test_a_clearing_that_freed_little_is_tried_again_after_six_hours_or_five_gib(self):
        def cleaned(free):
            before = len(self.tools.read_text().splitlines()) if self.tools.exists() else 0
            self.free(free)
            out = self.keep()
            self.assertIn(f'{free}.0 GiB free, below the work line', out)  # the number is read every time
            now = len(self.tools.read_text().splitlines()) - before
            self.assertEqual('not cleaning' in out, not now, out)
            return now
        self.constants(FOLDER_SECONDS=1)
        self.assertEqual(cleaned(55), 1)
        self.assertEqual(cleaned(55), 0)
        self.assertEqual(cleaned(51), 0)
        self.assertEqual(cleaned(50), 1)  # 5 GiB lower
        self.rewind(5.9, 'cleaned')
        self.assertEqual(cleaned(50), 0)
        self.rewind(0.2, 'cleaned')
        self.assertEqual(cleaned(50), 1)
        cache = self.cache()
        self.free(45, gains={cache: 2})   # freed 2 GiB, so the next run goes on
        self.keep()
        self.assertFalse(cache.exists())
        self.assertEqual(cleaned(47), 1)

    def test_dry_run_stops_after_the_preview(self):
        cache, tree = self.cache(), self.worktree()
        self.free(500)
        out = self.keep('--dry-run')
        self.assertEqual(out.count('ELIGIBLE'), 2, out)
        self.assertTrue(cache.exists() and (tree / 'node_modules').exists())
        self.assertFalse(self.tools.exists())
        self.assertEqual(self.posts(), [])
        self.assertFalse((self.home / '.golems/fleet/disk-keeper.json').exists())

    # ------------------------------------------------------------ busy Mac, time limit, lock, kill
    def test_a_busy_mac_still_gets_cleaned(self):
        cache = self.cache()
        for name in SLOTS:  # every heavy slot is taken, and any load at all is too much for the slot tool
            (self.home / name).mkdir()
        self.env |= {'GOLEMS_HEAVY_MAX_LOAD': '0', 'GOLEMS_HEAVY_MIN_FREE_GB': '99999'}
        out = self.keep()
        self.assertFalse(cache.exists(), out)

    def test_a_run_out_of_time_says_what_it_did_not_look_at(self):
        cache, tree = self.cache(), self.worktree()
        self.constants(FOLDER_SECONDS=1, LOOK_SECONDS=2)
        self.stub('lsof', 'exec sleep 30')
        self.free(20)
        out = self.keep()
        self.assertRegex(out, r'cut short by the time limit after \d+ s, not done: preview of caches, '
                              r'(repository app|worktree ~/Gits/app/\.worktrees/feat)\n')
        self.assertTrue(cache.exists() and (tree / 'node_modules').exists())
        self.assertIn('BELOW THE ALARM LINE', self.posts()[0])
        self.constants(FOLDER_SECONDS=1, CLEAN_SECONDS=0)
        out = self.keep()
        self.assertIn('not cleaning', out)
        self.free(10)
        out = self.keep()
        self.assertRegex(out, r'not done: uv prune, caches, repository app\n')
        self.assertTrue(cache.exists())

    def test_a_hanging_git_or_gh_gets_only_the_time_that_is_left(self):
        for tool, missed in (('gh', r'worktree ~/Gits/app/\.worktrees/feat'), ('git', 'repository app')):
            with self.subTest(tool):
                if tool == 'gh':
                    self.worktree(merge=False)
                started = self.base / f'{tool}.started'
                self.stub(tool, f'echo started > "{started}"\nexec sleep 50')
                self.constants(FOLDER_SECONDS=1, LOOK_SECONDS=3)
                self.free(50 if tool == 'gh' else 44)
                began = time.monotonic()
                self.assertRegex(self.keep(), f'not done: {missed}\n')
                self.assertLess(time.monotonic() - began, 40)
                self.assertTrue(started.exists(), f'look budget expired before {tool} ran')

    def test_one_huge_folder_cannot_outlast_the_time(self):
        loader = importlib.machinery.SourceFileLoader('disk_keeper', str(KEEPER))
        keeper = importlib.util.module_from_spec(importlib.util.spec_from_loader('disk_keeper', loader))
        loader.exec_module(keeper)
        ticks = itertools.count()
        keeper.time = types.SimpleNamespace(monotonic=lambda: next(ticks) / 100, time=time.time)  # 0.01 s per look
        keeper.FOLDER_SECONDS = 0.1
        huge = self.home / 'huge'
        huge.mkdir()
        for number in range(3000):
            (huge / str(number)).touch()
        self.assertRegex(keeper.largest_folders(self.home)[0] + ' '.join(keeper.largest_folders(self.home)),
                         '~/huge at least')
        self.age(huge)
        with self.assertRaises(TimeoutError):
            keeper.quiet_outputs(huge, self.base, keeper.time.monotonic() + 1)

    def test_a_removal_that_has_started_is_never_stopped(self):
        large, small = self.cache(size=400_000), self.cache('Library/Caches/pip')
        self.constants(FOLDER_SECONDS=1, CLEAN_SECONDS=10, WAIT_SECONDS=0.1)
        (self.base / 'advance-on-apply').touch()
        run, go_on = self.start_applying()
        waited = self.base / 'waited-past-deadline'
        self.wait_for(lambda: waited.exists() or run.poll() is not None)
        self.assertTrue(waited.exists())
        self.assertTrue(large.exists() and run.poll() is None)
        go_on()
        out = run.communicate(timeout=60)[0]
        self.assertFalse(large.exists(), out)
        self.assertTrue(small.exists(), out)  # nothing new starts any more
        self.assertRegex(out, r'not done: removal of ~/Library/Caches/pip \(0\.0 GiB\)\n')

    def test_a_removal_outlives_its_run_and_is_reported_by_the_next(self):
        self.constants(FOLDER_SECONDS=1)
        for sent in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(sent):
                cache = self.cache()
                self.free(50, gains={cache: 5})
                removed, posted = len(self.receipts('REMOVED')) if self.posts() else 0, len(self.posts())
                run, go_on = self.start_applying()
                os.killpg(run.pid, sent)  # as launchd does: the whole process group of the job
                run.wait(30)
                out = self.keep()
                self.assertEqual(len(out.splitlines()), 1, out)
                self.assertIn('another run is still going; nothing done', out)
                self.assertTrue(cache.exists())
                go_on()
                self.wait_for(lambda: len(self.receipts('REMOVED')) == removed + 1)
                self.assertFalse(cache.exists())
                self.wait_for(lambda: 'another run' not in self.keep())
                self.assertEqual(len(self.posts()), posted + 1)
                self.assertIn('free 50.0 GiB before, 55.0 GiB after; freed 5.0 GiB (~/.npm/_cacache', self.posts()[-1])
                self.keep()
                self.assertEqual(len(self.posts()), posted + 1)

    def test_two_runs_at_once_one_works_and_one_leaves_cleanly(self):
        cache, go = self.cache(), self.base / 'go'
        first, _ = self.start_stalled(f'while [ ! -e "{go}" ]; do sleep 0.1; done')
        out = self.keep()
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn('another run is still going; nothing done', out)
        self.assertTrue(cache.exists())
        go.touch()
        out = first.communicate(timeout=60)[0]
        self.assertEqual(first.returncode, 0, out)
        self.assertFalse(cache.exists(), out)

    def test_a_lock_left_by_a_dead_run_does_not_block(self):
        for sent in (signal.SIGTERM, signal.SIGKILL):
            cache = self.cache()
            self.free(50, gains={cache: 1})
            first, remover = self.start_stalled('exec sleep 60')
            os.kill(first.pid, sent)
            first.wait(30)
            self.assertTrue(cache.exists() and (self.home / '.golems/fleet/disk-keeper.lock').exists())
            if sent == signal.SIGKILL:  # the preview it had started outlives it, and does not block either
                self.addCleanup(os.kill, remover, signal.SIGKILL)
                os.kill(remover, 0)
            out = self.keep()
            self.assertFalse(cache.exists(), out)

    def test_stuck_reporters_sharing_an_old_timestamp_post_once(self):
        loader = importlib.machinery.SourceFileLoader('disk_keeper', str(KEEPER))
        keeper = importlib.util.module_from_spec(importlib.util.spec_from_loader('disk_keeper', loader))
        loader.exec_module(keeper)
        fleet = self.home / '.golems/fleet'
        fleet.mkdir()
        args = (self.home, fleet, OLD, 'uv prune', keeper.last_stuck_line(fleet), time.time())
        config = keeper.config

        def overlap(home):
            # Another reporter arrives before the first one records the send.
            keeper.config = config
            keeper.report_stuck(*args)
            return config(home)

        keeper.config = overlap
        keeper.report_stuck(*args)
        self.assertEqual(len(self.posts()), 1)
        keeper.report_stuck(*args)  # A paused caller resumes after the send with the same stale timestamp.
        self.assertEqual(len(self.posts()), 1)

    def test_a_removal_that_hangs_for_hours_is_reported_once_a_day_and_never_stopped(self):
        fleet, cache = self.home / '.golems/fleet', self.cache()

        def older(name, hours):
            state = json.loads((fleet / name).read_text())
            state['time'] -= hours * 3600
            (fleet / name).write_text(json.dumps(state))

        run, go_on = self.start_applying()
        older('disk-keeper.holder.json', 2.9)
        self.assertEqual(len(self.keep().splitlines()), 1)
        self.assertEqual(self.posts(), [])
        older('disk-keeper.holder.json', 0.2)
        self.keep('--dry-run')
        self.assertEqual(self.posts(), [])
        self.inbox.rename(self.base / 'away')
        self.inbox.mkdir()
        self.assertIn('step failed: inbox', self.keep(code=1))  # not sent, so the next run tries again
        self.inbox.rmdir()
        (self.base / 'away').rename(self.inbox)
        self.keep()
        (line,) = self.posts()
        self.assertRegex(line, r'^### disk-keeper → @orc — \S+ \S+: STUCK: one run has had the lock for 3\.1 hours, '
                               r'removing ~/\.npm/_cacache; 50\.0 GiB free now; the job does nothing until somebody '
                               r'looks$')
        older('disk-keeper.held.json', 23.9)
        self.keep()
        self.assertEqual(len(self.posts()), 1)
        older('disk-keeper.held.json', 0.2)
        self.keep()
        self.assertEqual(len(self.posts()), 2)
        self.assertTrue(cache.exists() and run.poll() is None)
        go_on()
        out = run.communicate(timeout=60)[0]
        self.assertEqual((run.returncode, cache.exists()), (0, False), out)

    def test_the_run_that_waits_for_a_stuck_removal_reports_it_itself(self):
        # launchd starts no second run while this one waits, so no other run is started here either.
        self.constants(FOLDER_SECONDS=1, WAIT_SECONDS=0.2, HELD_SECONDS=1, HELD_REPEAT_SECONDS=4)
        cache, log = self.cache(), self.base / 'run.log'
        self.inbox.rename(self.base / 'away')
        self.inbox.mkdir()
        with open(log, 'w') as out:
            run, go_on = self.start_applying(out)
        self.wait_for(lambda: log.read_text().count('step failed: inbox') >= 2)  # tried again, and still waiting
        self.assertTrue(cache.exists() and run.poll() is None)
        self.inbox.rmdir()
        (self.base / 'away').rename(self.inbox)
        self.wait_for(self.posts)
        first = time.monotonic()
        self.assertRegex(self.posts()[0], r': STUCK: one run has had the lock for 0\.0 hours, removing '
                                          r'~/\.npm/_cacache; 50\.0 GiB free now; the job does nothing until')
        time.sleep(2)
        self.assertEqual(len(self.posts()), 1)
        self.wait_for(lambda: len(self.posts()) == 2)
        self.assertGreater(time.monotonic() - first, 3.5)
        self.assertTrue(cache.exists() and run.poll() is None)
        go_on()
        self.assertEqual(run.wait(60), 0, log.read_text())
        self.assertFalse(cache.exists())

    def test_a_receipt_of_another_remover_does_not_hide_ours(self):
        self.constants(FOLDER_SECONDS=1)
        for ended_early in (False, True):
            with self.subTest(ended_early=ended_early):
                cache, posted = self.cache(), len(self.posts())
                self.free(50, gains={cache: 5})
                (self.base / 'other-receipt').write_text(json.dumps(
                    {'mode': 'apply', 'path': str(cache), 'preview': 'f' * 32, 'verdict': 'REFUSED', 'bytes': None}))
                if ended_early:
                    run, go_on = self.start_applying()
                    run.kill()
                    run.wait(30)
                    go_on()
                    self.wait_for(lambda: 'another run' not in self.keep())
                else:
                    self.keep()
                self.assertFalse(cache.exists())
                self.assertEqual(len(self.posts()), posted + 1)
                self.assertIn('freed 5.0 GiB (~/.npm/_cacache', self.posts()[-1])

    def test_space_that_a_kept_row_or_a_waiting_uv_did_not_free_is_not_counted(self):
        self.constants(FOLDER_SECONDS=1, POST_FREED=1024 ** 3)
        state, elsewhere = self.home / '.golems/fleet/disk-keeper.json', self.base / 'elsewhere'
        stale, cache = self.base / 'change-before-apply', self.cache()
        stale.write_text(str(cache / 'entry.js'))
        self.free(50, gains={stale: 2})  # 2 GiB come free by themselves during the refused removal
        out = self.keep()
        self.assertIn('tree or verdict changed since preview', out)
        self.assertIn('52.0 GiB free after the run, 0.0 GiB freed', out)
        self.assertEqual(self.posts(), [])
        self.assertIn('cleaned', json.loads(state.read_text()))
        (cache / 'entry.js').unlink()
        cache.rmdir()
        for says, code, posts in (('Timeout (30s) when waiting for lock on the cache', 0, 0), ('disk error', 1, 1)):
            with self.subTest(uv=says):
                state.unlink()
                elsewhere.touch()
                self.free(50, gains={elsewhere: 2})
                self.stub('uv', f'rm "{elsewhere}"; echo "error: {says}" >&2; exit 2')
                self.keep(code=code)
                self.assertEqual(len(self.posts()), posts)
                self.assertEqual('cleaned' in json.loads(state.read_text()), not posts)
        # The same after a run that was ended early while uv ran.
        for says, code, posts in (('waiting for lock', 0, 1), ('Removed 9 files', 0, 2),
                                  ('error: cannot open cache.lock: permission denied', 0, 3)):
            with self.subTest(ended_early=says):
                step = {'name': 'uv prune', 'path': None, 'preview': None, 'receipts': 0, 'free': 60 * 1024 ** 3}
                state.write_text(json.dumps({'run': {'before': step['free'], 'gained': 0, 'not_ours': 0, 'removed': [],
                                                     'step': step}}))
                (state.parent / 'disk-keeper.removal.log').write_text(says)
                self.free(62)
                self.keep(code=code)
                self.assertEqual(len(self.posts()), posts)

    def test_a_holder_without_a_known_start_is_one_log_line_and_no_alarm(self):
        # Counted from now, not from OLD: in the full suite this test starts minutes after the file was loaded.
        three_days_ago = time.time() - 3 * 24 * 3600
        fleet, long_ago = self.home / '.golems/fleet', json.dumps({'time': three_days_ago, 'removing': 'uv prune'})
        fleet.mkdir(parents=True)
        with open(fleet / 'disk-keeper.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for holder, sent in ((None, None), ('{', None), ('{"time": "x"}', None), (long_ago, '{')):
                with self.subTest(holder=holder, sent=sent):
                    for name, text in (('holder', holder), ('held', sent)):
                        (fleet / f'disk-keeper.{name}.json').unlink(missing_ok=True)
                        if text:
                            (fleet / f'disk-keeper.{name}.json').write_text(text)
                    self.assertRegex(self.keep(), r'^\S+ disk-keeper: another run is still going; nothing done; '
                                                  r'how long it has been going is not known \(\w+\)\n$')
                    self.assertEqual(self.posts(), [])
            (fleet / 'disk-keeper.held.json').unlink()
            self.keep()  # the same holder with a readable state is an alarm
            self.assertIn('for 72.0 hours, removing uv prune;', self.posts()[0])

    # ------------------------------------------------------------ the inbox line
    def test_the_line_names_what_was_freed_and_is_not_sent_for_less(self):
        self.constants(FOLDER_SECONDS=2)
        self.free(50, gains={self.cache(): 1})
        self.keep()
        (line,) = self.posts()
        for part in ('### disk-keeper → @orc', 'free 50.0 GiB before, 51.0 GiB after', 'freed 1.0 GiB (~/.npm/_cacache',
                     'swap in use 1.5 GiB', 'largest folders: ~/'):
            self.assertIn(part, line)
        self.assertNotIn('ALARM', line)
        self.free(50, gains={self.cache(): 0.9})
        self.keep()
        self.assertEqual(len(self.posts()), 1)

    def test_cleanup_below_the_line_preserves_a_recent_alarm(self):
        self.constants(FOLDER_SECONDS=1)
        state = self.home / '.golems/fleet/disk-keeper.json'
        state.parent.mkdir(parents=True)
        alarm = {'time': time.time() - 1800, 'free': 39 * 1024 ** 3}
        state.write_text(json.dumps({'alarm': alarm}))
        self.free(37, gains={self.cache(): 1})
        self.keep()
        (line,) = self.posts()
        self.assertIn('free 37.0 GiB before, 38.0 GiB after', line)
        self.assertIn('freed 1.0 GiB', line)
        self.assertNotIn('ALARM', line)
        self.assertEqual(json.loads(state.read_text())['alarm'], alarm)
        self.free(33, gains={self.cache(): 1})
        self.keep()
        self.assertEqual(len(self.posts()), 2)
        self.assertIn('BELOW THE ALARM LINE', self.posts()[1])
        self.assertEqual(json.loads(state.read_text())['alarm']['free'], 34 * 1024 ** 3)

    def test_an_alarm_after_a_recovery_in_the_same_run_is_a_new_one(self):
        self.constants(FOLDER_SECONDS=1)
        self.free(39)
        self.keep()
        self.assertEqual(len(self.posts()), 1)
        self.rewind(6, 'cleaned')
        self.free(38, gains={self.cache(): 32})
        self.assertIn('70.0 GiB free after the run', self.keep())
        self.assertEqual(len(self.posts()), 2)
        self.free(39)
        self.keep()
        self.assertEqual(len(self.posts()), 3)
        self.assertIn('BELOW THE ALARM LINE', self.posts()[2])

    def test_the_alarm_repeats_only_after_six_hours_or_another_five_gib(self):
        def posted(free, total=1800):
            before = len(self.posts())
            self.free(free, total)
            self.keep()
            return len(self.posts()) - before
        self.assertEqual(posted(40), 0)   # at the line is not below it
        self.assertEqual(posted(39), 1)
        self.assertEqual(posted(35), 0)   # 4 GiB lower
        self.assertEqual(posted(34), 1)   # 5 GiB lower
        self.rewind(5.9)
        self.assertEqual(posted(34), 0)
        self.rewind(0.2)
        self.assertEqual(posted(34), 1)
        self.assertEqual(posted(40), 0)   # at the line: not recovered
        self.assertEqual(posted(39), 0)
        self.assertEqual(posted(41), 0)   # 1 GiB above the line: not recovered either
        self.assertEqual(posted(39), 0)
        self.assertEqual(posted(42), 0)   # recovered
        self.assertEqual(posted(39), 1)
        self.assertEqual(posted(61), 0)
        self.assertEqual(posted(25, 900), 0)
        self.assertEqual(posted(24, 900), 1)

    def test_an_unsent_line_goes_out_once_with_the_next_run(self):
        self.free(20)
        self.inbox.unlink()
        self.inbox.mkdir()
        self.assertIn('step failed: inbox', self.keep(code=1))
        self.inbox.rmdir()
        self.free(100)
        self.keep()
        self.assertEqual(len(self.posts()), 1)
        self.keep()
        self.assertEqual(len(self.posts()), 1)

    def test_an_alarm_stays_due_after_a_config_error(self):
        self.free(20)
        (self.home / '.golems/ratchet/relay.json').write_text('{')
        self.assertIn('step failed: config', self.keep(code=1))
        self.assertEqual(self.posts(), [])
        self.config()
        self.keep()
        self.assertIn('BELOW THE ALARM LINE', self.posts()[0])
        self.keep()
        self.assertEqual(len(self.posts()), 1)

    def test_no_config_logs_only(self):
        (self.home / '.golems/ratchet/relay.json').unlink()
        self.free(20)
        out = self.keep()
        self.assertIn('inbox line: ### disk-keeper', out)
        self.assertEqual(self.posts(), [])

    def test_a_failing_step_is_named_and_the_free_space_line_still_comes(self):
        self.cache()
        self.stub('uv', 'exit 3')
        self.stub('sysctl', 'exit 1')
        self.free(20)
        out = self.keep(code=1)
        self.assertIn('step failed: uv prune', out)
        self.assertIn('step failed: swap', out)
        self.assertIn('20.0 GiB free after the run', out)
        self.assertIn('swap in use unknown', self.posts()[0])

    # ------------------------------------------------------------ installer
    def test_interval_is_thirty_minutes_unless_the_config_says_otherwise(self):
        ask = [sys.executable, '-B', str(KEEPER), '--interval-seconds']
        self.assertEqual(subprocess.check_output(ask, env=self.env, text=True), '1800\n')
        for minutes, seconds in ((60, 3600), (5, 300)):
            self.config(intervalMinutes=minutes)
            self.assertEqual(subprocess.check_output(ask, env=self.env, text=True), f'{seconds}\n')
        for bad in (4.9, -60, 'often', float('nan')):
            with self.subTest(bad):
                self.config(intervalMinutes=bad)
                result = subprocess.run(ask, env=self.env, capture_output=True, text=True)
                self.assertEqual((result.stdout, result.stderr.count('intervalMinutes')), ('1800\n', 1), result.stderr)

    def test_the_log_is_capped_with_one_older_copy(self):
        log = self.home / '.golems/fleet/disk-keeper.log'
        older = log.with_name('disk-keeper.log.1')
        log.parent.mkdir(parents=True)
        self.free(100)

        def run():  # launchd appends the job's output to the log
            with open(log, 'a') as out:
                subprocess.run(self.command(), env=self.env, stdout=out, stderr=out, check=True, timeout=60)
        log.write_text('x' * 1024 ** 2)
        run()
        self.assertFalse(older.exists())  # exactly at the cap before the run
        run()
        self.assertGreater(older.stat().st_size, 1024 ** 2)
        self.assertEqual(len(log.read_text().splitlines()), 1)
        self.assertIn('100.0 GiB free', log.read_text())
        run()
        self.assertEqual(len(log.read_text().splitlines()), 2)


if __name__ == '__main__':
    unittest.main()
