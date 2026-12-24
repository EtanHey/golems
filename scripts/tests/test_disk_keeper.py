"""scripts/fleet/disk-keeper.py in a synthetic home, with the real guarded-remove."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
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

    def rewind(self, hours):
        """Make the last alarm this many hours older."""
        path = self.home / '.golems/fleet/disk-keeper.json'
        state = json.loads(path.read_text())
        state['alarm']['time'] -= hours * 3600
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
        self.config(workGiB='lots')
        self.free(70)
        out = self.keep(code=1)
        self.assertIn('step failed: config lines', out)
        self.assertIn('70.0 GiB free, at or above the work line (60.0 GiB)', out)

    # ------------------------------------------------------------ clearing
    def test_below_the_line_eligible_rows_go_and_refused_rows_stay(self):
        npm, yarn = self.cache(), self.cache('Library/Caches/Yarn')  # Yarn is not on the remover's closed list
        secret = self.cache('Library/Caches/pip')
        (secret / '.env').write_text('KEY=1')
        tree = self.worktree()
        out = self.keep()
        self.assertFalse(npm.exists(), out)
        self.assertFalse((tree / 'node_modules').exists(), out)
        self.assertTrue((tree / 'feat.txt').exists())
        self.assertTrue(yarn.exists() and secret.exists(), out)
        self.assertRegex(out, r'REFUSED \(not measured\) cache ~/Library/Caches/Yarn: cache path is not on the closed cache list')
        self.assertEqual(self.tools.read_text().splitlines(), ['uv cache prune', 'pnpm store prune'])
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
        small, large = self.cache(size=4096), self.cache('.bun/install/cache', size=400_000)
        self.free(50, gains={large: 20, small: 5})
        out = self.keep()
        self.assertFalse(large.exists(), out)
        self.assertTrue(small.exists(), out)
        self.assertIn('70.0 GiB free after the run', out)

    def test_a_preview_that_turns_stale_removes_nothing(self):
        cache = self.cache()
        (self.base / 'change-before-apply').write_text(str(cache / 'entry.js'))
        out = self.keep()
        self.assertEqual((cache / 'entry.js').read_text(), 'changed after the preview')
        self.assertIn('tree or verdict changed since preview', out)
        self.assertEqual(self.posts(), [])

    def test_a_running_install_decides_through_the_tools_own_lock(self):
        self.stub('uv', f'echo "uv $* after $UV_LOCK_TIMEOUT" >> "{self.tools}"\n'
                        'echo "error: Timeout (30s) when waiting for lock on the cache" >&2; exit 2')
        self.constants(POST_FREED=1, FOLDER_SECONDS=2, PRUNE_SECONDS=3)
        self.stub('pnpm', f'echo "pnpm $*" >> "{self.tools}"; exec sleep 30')  # waits for its lock without an end
        out = self.keep()
        self.assertIn('uv: not pruned, a running uv holds its lock', out)
        self.assertRegex(out, r'cut short by the time limit after \d+ s, not done: pnpm prune')
        self.assertEqual(self.tools.read_text().splitlines(), ['uv cache prune after 30', 'pnpm store prune'])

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
        self.assertRegex(out, r'not done: uv prune, pnpm prune, caches, repository app\n')
        self.assertTrue(cache.exists())

    def test_a_removal_that_hangs_is_stopped_and_named(self):
        cache = self.cache()
        second = self.home / '.golems/fleet/disk-keeper.remove.json'  # written once the removal begins
        self.stub('lsof', f'[ -e "{second}" ] && exec sleep 30\nexit 1')
        self.constants(FOLDER_SECONDS=1, RUN_SECONDS=1)
        out = self.keep()
        self.assertRegex(out, r'cut short by the time limit after \d+ s, not done: removal of ~/\.npm/_cacache\n')
        self.assertTrue(cache.exists())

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
            first, remover = self.start_stalled('exec sleep 60')
            os.kill(first.pid, sent)
            first.wait(30)
            self.assertTrue(cache.exists() and (self.home / '.golems/fleet/disk-keeper.lock').exists())
            if sent == signal.SIGKILL:  # the remover it had started outlives it, and does not block either
                self.addCleanup(os.kill, remover, signal.SIGKILL)
                os.kill(remover, 0)
            out = self.keep()
            self.assertFalse(cache.exists(), out)

    # ------------------------------------------------------------ the inbox line
    def test_the_line_names_what_was_freed_and_is_not_sent_for_less(self):
        self.cache()
        self.keep()
        (line,) = self.posts()
        for part in ('### disk-keeper → @orc', 'free 50.0 GiB before, 50.0 GiB after', '~/.npm/_cacache',
                     'swap in use 1.5 GiB', 'largest folders: ~/'):
            self.assertIn(part, line)
        self.assertNotIn('ALARM', line)
        self.cache()
        self.constants(POST_FREED=1024 ** 3)
        self.keep()
        self.assertEqual(len(self.posts()), 1)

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
        self.assertEqual(posted(50), 0)   # above the alarm line, still below the work line: not recovered
        self.assertEqual(posted(39), 0)
        self.assertEqual(posted(61), 0)   # recovered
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
        self.config(intervalMinutes=60)
        self.assertEqual(subprocess.check_output(ask, env=self.env, text=True), '3600\n')


if __name__ == '__main__':
    unittest.main()
