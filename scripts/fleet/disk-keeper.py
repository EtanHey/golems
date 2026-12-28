#!/usr/bin/env python3
"""Keep free space above a line without a model turn (launchd com.golems.disk-keeper, every 30 minutes).

  disk-keeper.py             # one run: log free space; below the work line, clear safe caches and build output
  disk-keeper.py --dry-run   # list the candidates and the remover's verdicts, whatever the free space; removes nothing

It deletes nothing itself. Each removal goes through scripts/guarded-remove (kinds cache and build-output only), or is
uv's own prune command. Lines, targets, the inbox line and the config: scripts/fleet/README.md § Disk keeper.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import heapq
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

GIB = 1024 ** 3
LARGE_DISK = 1000 * GIB
WORK_GIB = {'large': 60, 'small': 45}
ALARM_GIB = {'large': 40, 'small': 25}
INTERVAL_MINUTES = 30
LEAST_INTERVAL_MINUTES = 5
HEADROOM = 10 * GIB           # clearing stops this far above the work line
CLEAN_SECONDS = 10 * 60       # nothing new starts after this; a removal that has started is never stopped
LOOK_SECONDS = 3 * 60         # of which at most this long goes to finding candidates
CALL_SECONDS = 60             # at most, for one git or gh question
UV_LOCK_SECONDS = 30
QUIET_SECONDS = 24 * 3600     # a worktree changed more recently than this keeps its build output
POST_FREED = GIB
REPEAT_SECONDS = 6 * 3600     # an alarm, or a clearing that freed less than POST_FREED, is repeated after this
REPEAT_DROP = 5 * GIB         # or once this much more space is gone
ALARM_CLEAR = 2 * GIB         # an alarm is over once free space was this far above the alarm line
HELD_SECONDS = 3 * 3600       # a run that has had the lock for longer than this is reported as stuck,
HELD_REPEAT_SECONDS = 24 * 3600  # at most this often
FOLDER_SECONDS = 45           # for the five largest folders, all of them together
KEEP_PENDING = 20
LOG_BYTES = 1024 ** 2
WAIT_SECONDS = 10 * 60        # a run that waits for its removal looks this often whether it is stuck
HOLDER = 'disk-keeper.holder.json'
HELD = 'disk-keeper.held.json'
REMOVAL_LOG = 'disk-keeper.removal.log'

SCRIPTS = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, '-B']
REMOVER = [*PYTHON, str(SCRIPTS / 'guarded-remove')]
KEEP_MARKER = [*PYTHON, str(SCRIPTS / 'lib/worktree-gc-state.py'), 'keep-marker']
OUTPUT_NAMES = frozenset((SCRIPTS / 'lib/trim-build-output-names.txt').read_text().split())
NOINDEX = '.build.noindex'

# Offered to the remover, which accepts or refuses each one itself: a cache its closed list does not know yet stays.
# Not here: uv, whose own prune keeps what is in use; pnpm, whose prune takes no lock in v10; and bun, which takes a
# package folder that was only half removed for a complete one.
CACHES = ('.npm/_cacache', '.cache/pip', 'Library/Caches/pip', 'Library/Caches/Yarn', 'Library/Caches/node-gyp',
          'Library/Caches/ms-playwright', 'Library/Developer/Xcode/DerivedData', '.t3/caches/worktree-checkouts',
          '.t3/caches/pull-requests')
UV_PRUNE = ['uv', 'cache', 'prune']
CHECKOUTS = 'Gits'
NEVER_REPOS = frozenset(('brainlayer', 'voicelayer'))
# Reading these from a background job makes macOS ask the owner for access, so they are not measured.
PRIVATE_FOLDERS = frozenset((
    'Desktop', 'Documents', 'Downloads', 'Movies', 'Music', 'Pictures', '.Trash', 'Library/Mobile Documents',
    'Library/CloudStorage', 'Library/Containers', 'Library/Group Containers', 'Library/Mail', 'Library/Messages',
    'Library/Safari', 'Library/Calendars', 'Library/Application Support/AddressBook'))


def log(text):
    print(f'{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} disk-keeper: {text}', flush=True)


class Steps:
    """Runs each step on its own: a failure is logged under the step's name, and the next step still runs."""

    def __init__(self):
        self.failed = []

    def run(self, name, step, *args, default=None):
        try:
            return step(*args)
        except Exception as error:
            self.failed.append(name)
            log(f'step failed: {name}: {type(error).__name__}: {error}')
            return default


def gib(size):
    return f'{size / GIB:.1f} GiB'


def left(until, most=float('inf')):
    """The seconds until then, for a timeout. Raises when there are none."""
    seconds = until - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('out of time')
    return min(seconds, most)


def disk(home):
    """(free, total) bytes. Purgeable space is not counted as free."""
    fs = os.statvfs(home)
    return fs.f_bfree * fs.f_frsize, fs.f_blocks * fs.f_frsize


def save(path, value):
    draft = path.with_name(path.name + '.new')
    draft.write_text(json.dumps(value))
    draft.replace(path)


def load(path):
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f'{path.name} is not a JSON object')
    return value


def config(home):
    """The fleet jobs' relay config, the newer path first. A missing file is an empty config."""
    for name in ('.golems/ratchet/relay.json', '.config/golems/ratchet-relay.json'):
        if (home / name).exists():
            return load(home / name)
    return {}


def setting(settings, key, default, least=0, say=log):
    """A number from the config. A bad one is named once, and the default is used."""
    keeper = settings.get('diskKeeper', {})
    value = keeper.get(key, default) if isinstance(keeper, dict) else None
    if type(value) in (int, float) and value > 0 and least <= value < 100_000:  # false for NaN and infinity too
        return value
    say(f'config: diskKeeper.{key} must be a number above 0' + (f', at least {least}' if least else '')
        + f'; using {default}')
    return default


def lines(settings, total):
    size = 'large' if total > LARGE_DISK else 'small'
    work, alarm = setting(settings, 'workGiB', WORK_GIB[size]), setting(settings, 'alarmGiB', ALARM_GIB[size])
    if alarm > work:
        log(f'config: the alarm line ({alarm} GiB) is above the work line ({work} GiB); using {ALARM_GIB[size]} and '
            f'{WORK_GIB[size]}')
        work, alarm = WORK_GIB[size], ALARM_GIB[size]
    return work * GIB, alarm * GIB


def interval_seconds(home):
    """For the installer, which reads the number from stdout. Anything wrong is said on stderr."""
    def say(text):
        print(f'disk-keeper: {text}', file=sys.stderr)
    try:
        settings = config(home)
    except (OSError, ValueError) as error:
        say(f'config: {type(error).__name__}; using {INTERVAL_MINUTES} minutes')
        settings = {}
    return int(setting(settings, 'intervalMinutes', INTERVAL_MINUTES, LEAST_INTERVAL_MINUTES, say) * 60)


def cap_log(path):
    """launchd appends this job's output to one file. Past LOG_BYTES it becomes the one older copy."""
    if not path.exists() or path.stat().st_size <= LOG_BYTES:
        return
    full = path.stat()
    path.replace(path.with_name(path.name + '.1'))
    for output in (1, 2):
        if os.path.samestat(os.fstat(output), full):  # this run's own output moves to the new file too
            fresh = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            os.dup2(fresh, output)
            os.close(fresh)


# ---------------------------------------------------------------- candidates

def git(until, folder, *args, codes=(0,)):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    result = subprocess.run(['git', '--no-optional-locks', '-C', str(folder), '-c', 'core.fsmonitor=false', *args],
                            capture_output=True, timeout=left(until, CALL_SECONDS), env=env)
    if result.returncode not in codes:
        raise ValueError(f'git {args[0]} failed (exit {result.returncode})')
    return os.fsdecode(result.stdout)


def linked_worktrees(home, until, missed):
    """(repository, worktree path, branch) for each registered worktree under ~/Gits that is on a branch and unlocked.
    The first entry Git lists is the main checkout, which is never a target. The remover refuses all of ~/.t3.
    A repository that is not reached in time goes on the missed list."""
    checkouts = home / CHECKOUTS
    for repo in sorted(checkouts.iterdir()) if checkouts.is_dir() else ():
        if not (repo / '.git').is_dir() or repo.is_symlink() or repo.name.casefold() in NEVER_REPOS:
            continue
        try:
            origin = git(until, repo, 'config', '--get', 'remote.origin.url', codes=(0, 1)).strip()
            if re.split('[/:]', origin.removesuffix('.git'))[-1].casefold() in NEVER_REPOS:
                continue
            blocks = git(until, repo, 'worktree', 'list', '--porcelain', '-z').split('\0\0')[1:]
        except (TimeoutError, subprocess.TimeoutExpired):
            missed.append(f'repository {repo.name}')
            continue
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log(f'skipped repository {repo.name}: {error}')
            continue
        for block in filter(None, blocks):
            fields = dict(line.partition(' ')[::2] for line in block.split('\0') if line)
            path = Path(fields['worktree'])
            if ('branch' in fields and not {'locked', 'prunable'} & set(fields) and path.is_relative_to(checkouts)
                    and 'docs.local' not in path.parts):
                yield repo, path, fields['branch'].removeprefix('refs/heads/')


def merged(tree, branch, until):
    """Whether the branch's own work is on the default branch: brought in by a merge commit, or the head of a merged
    pull request. A HEAD on the default branch's own line proves nothing: a branch with no commits yet is there too."""
    head = git(until, tree, 'rev-parse', 'HEAD').strip()
    base = git(until, tree, 'symbolic-ref', 'refs/remotes/origin/HEAD').strip()
    if (git(until, tree, 'merge-base', head, base, codes=(0, 1)).strip() == head
            and head not in git(until, tree, 'rev-list', '--first-parent', base).split()):
        return True
    result = subprocess.run(['gh', 'pr', 'list', '--state', 'merged', '--head', branch, '--json', 'headRefOid'],
                            cwd=tree, capture_output=True, text=True, timeout=left(until, CALL_SECONDS))
    if result.returncode:
        raise ValueError('gh could not list the merged pull requests')
    return any(row['headRefOid'] == head for row in json.loads(result.stdout))


def admin_folder(tree, until):
    return Path(git(until, tree, 'rev-parse', '--absolute-git-dir').strip())


def held(tree, until):
    """How somebody says that this worktree is to be left alone, or ''."""
    admin = admin_folder(tree, until)
    if (admin / 'locked').exists():
        return 'is locked'
    marker = subprocess.run([*KEEP_MARKER, str(admin)], capture_output=True, timeout=left(until, CALL_SECONDS))
    return 'has a KEEP marker' if marker.returncode else ''


def quiet_outputs(tree, admin, until):
    """The build folders in a worktree, or None when anything in it changed in the last 24 hours."""
    cutoff, found = time.time() - QUIET_SECONDS, []
    if tree.stat().st_mtime > cutoff:
        return None
    for name in ('HEAD', 'logs/HEAD'):
        if (admin / name).exists() and (admin / name).stat().st_mtime > cutoff:
            return None

    def visit(folder, offered):
        entries = []
        with os.scandir(folder) as listed:
            for entry in listed:
                left(until)
                entries.append(entry)
        if folder != str(tree) and any(entry.name == '.git' for entry in entries):
            offered = True  # another checkout inside this one: not this worktree's output
        for entry in entries:
            left(until)
            if entry.stat(follow_symlinks=False).st_mtime > cutoff:
                return False
            if not entry.is_dir(follow_symlinks=False):
                continue
            output = not offered and (entry.name in OUTPUT_NAMES or os.path.basename(folder) == NOINDEX)
            if output:
                found.append(entry.path)
            if not visit(entry.path, offered or output or entry.name == 'docs.local'):
                return False
        return True

    return found if visit(str(tree), False) else None


def worktree_outputs(tree, branch, until):
    """(build folders, why there are none)"""
    why = held(tree, until)
    if why:
        return [], why
    if git(until, tree, 'status', '--porcelain', '--untracked-files=all'):
        return [], 'not clean'
    if any(re.match('[a-zS] ', line) for line in git(until, tree, 'ls-files', '-v').split('\n')):
        return [], 'hides files from git status'
    found = quiet_outputs(tree, admin_folder(tree, until), until)
    if found is None:
        return [], 'changed in the last 24 hours'
    if not found:
        return [], 'no build output'
    return (found, '') if merged(tree, branch, until) else ([], 'branch not merged')


# ---------------------------------------------------------------- the remover

class Kept(Exception):
    """The remover refused, so nothing was removed. An ordinary answer, not a failed step."""


def finish(command, folder, lock, waiting, **options):
    """(exit code, output) of a command that removes files. Once started it is never stopped: it has no time limit, and
    its own session keeps a signal or a reload meant for this job away from it. It holds this job's lock, so no second
    run starts while it works, and it writes to a file, so it does not need this job to be there. waiting is called
    every WAIT_SECONDS until it is done, and must not raise."""
    output = folder / REMOVAL_LOG
    with open(output, 'w') as out:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                   start_new_session=True, pass_fds=(lock.fileno(),), **options)
    while True:
        try:
            code = process.wait(WAIT_SECONDS)
            break
        except subprocess.TimeoutExpired:
            waiting()
    return code, output.read_text(errors='replace').strip()


class Receipts:
    """The remover's own record of what it did."""

    def __init__(self, home):
        self.file = home / '.golems/guarded-remove/receipts.jsonl'

    def end(self):
        return self.file.stat().st_size if self.file.exists() else 0

    def applied(self, path, preview, start):
        """The last receipt after start for the apply of this preview on this path, or None. Another remover may have
        worked on the same path."""
        found = None
        if self.file.exists():
            with open(self.file, 'rb') as rows:
                rows.seek(start)
                for line in rows:
                    try:
                        row = json.loads(line)
                    except ValueError:  # a line that another remover is still writing
                        continue
                    if (row.get('mode'), row.get('path'), row.get('preview')) == ('apply', path, preview):
                        found = row
        return found


class Remover:
    """Two manifests: what was found (previewed once), then one ELIGIBLE row at a time (previewed again, then
    applied). One row, because apply refuses its whole manifest when one row changed, and caches change often."""

    def __init__(self, home, folder, carry_out):
        self.folder, self.carry_out, self.receipts = folder, carry_out, Receipts(home)

    def command(self, name, *args):
        return [*REMOVER, '--manifest', str(self.folder / f'disk-keeper.{name}.json'), *args]

    def preview(self, name, rows, until):
        """(preview id, the rows with the remover's verdict, bytes and reason)"""
        manifest = [{'path': row['path'], 'kind': row['kind'], 'reason': 'free space below the work line',
                     'authority': 'scripts/fleet/README.md, Disk keeper'} for row in rows]
        (self.folder / f'disk-keeper.{name}.json').write_text(json.dumps(manifest, indent=1))
        result = subprocess.run(self.command(name), capture_output=True, text=True, timeout=left(until))
        if result.returncode == 2:
            raise Kept(result.stderr.strip()[:500])
        out, verdicts = result.stdout, {}
        for line in out.splitlines():
            fields = line.split('\t', 4)
            if len(fields) == 5 and fields[0] in ('ELIGIBLE', 'REFUSED'):
                verdicts[fields[3]] = {'verdict': fields[0], 'why': fields[4],
                                       'bytes': int(fields[1]) if fields[1].isdigit() else 0}
        preview = re.search(r'^preview ([0-9a-f]{32}):', out, re.M)
        if not preview:
            raise ValueError('the remover printed no preview id')
        return preview[1], [{**row, **verdicts[row['path']]} for row in rows]

    def remove(self, row, until, starting):
        """The bytes the remover's receipt says it removed, or None when it was kept. starting gets the preview id
        right before the apply."""
        try:
            preview, checked = self.preview('remove', [row], until)
            if checked[0]['verdict'] != 'ELIGIBLE':
                raise Kept(checked[0]['why'])
            if tree := row.get('tree'):
                began = time.monotonic()
                try:
                    branch = git(until, tree, 'branch', '--show-current').strip()
                    if not branch:
                        raise Kept('its worktree is no longer on a branch')
                    found, why = worktree_outputs(tree, branch, until)
                    if row['path'] not in found:
                        raise Kept(f'its worktree {why or "no longer lists this output"}')
                    # A claim can arrive during the walk or the merged pull request lookup.
                    why = held(tree, until)
                    if why:
                        raise Kept(f'its worktree {why}')
                finally:
                    log(f'worktree recheck for {row["path"]}: {time.monotonic() - began:.3f} s')
            left(until)
            start = self.receipts.end()
            starting(preview)
            code, output = self.carry_out(self.command('remove', '--apply', '--preview', preview))
            receipt = self.receipts.applied(row['path'], preview, start) or {}
            if code == 0 and receipt.get('verdict') == 'REMOVED':
                return receipt['bytes'] or 0
            if code == 2 and receipt.get('verdict') == 'REFUSED':
                raise Kept(output[:500])
        except Kept as why:
            log(f'kept {row["path"]}: {why}')
            return None
        detail = output[:500] or receipt.get('why') or 'no matching receipt'
        raise ValueError(f'apply unconfirmed (exit {code}): {detail}')


# ---------------------------------------------------------------- one clearing pass

def uv_was_locked(output):
    return re.search(r'^(?:error: )?Timeout \([^)]+\) when waiting for lock\b', output, re.I | re.M) is not None


def prune_uv(home, carry_out):
    """uv takes its own lock for this, so a running uv decides. It is never forced. None when it did not run."""
    code, output = carry_out(UV_PRUNE, cwd=home, env={**os.environ, 'UV_LOCK_TIMEOUT': str(UV_LOCK_SECONDS)})
    if code and uv_was_locked(output):
        log('uv: not pruned, a running uv holds its lock')
        return None
    if code:
        raise ValueError(f'exit {code}: {output[-300:]}')
    log('uv: pruned with its own command')
    return True


def short(path, home):
    return '~/' + os.path.relpath(path, home)


def clean(home, folder, target, dry_run, steps, carry_out, free_now, progress, record):
    """Clear until free space reaches target or the time is up. progress is written down before each removal and after
    it, so that the next run can still report what this one removed when this one is ended early. carry_out runs a
    command that removes files (finish)."""
    remover, missed, eligible = Remover(home, folder, carry_out), [], []
    start = time.monotonic()
    deadline = start + CLEAN_SECONDS

    def late(until=deadline):
        return time.monotonic() >= until

    def enough():
        return not dry_run and free_now() >= target

    def limited(name, step, *args, default=None):
        """Run a step. One that ran out of time is not a failure: it goes on the missed list."""
        def call():
            try:
                return step(*args)
            except (TimeoutError, subprocess.TimeoutExpired):
                missed.append(name)
                return default
        return steps.run(name, call, default=default)

    def starting(preview):
        progress['step']['preview'] = preview
        record()

    def removal(name, path, step, *args):
        """Run one removal and note what it did. The space it freed is read from the disk; one that never started, or
        whose target was kept, freed nothing."""
        free, failed = free_now(), 'failed'
        progress['step'] = {'name': name, 'path': path, 'preview': None, 'receipts': remover.receipts.end(),
                            'free': free}
        record()
        size = limited(name if path is None else f'removal of {name}', step, *args, default=failed)
        gained = max(0, free_now() - free)
        kept = size is None or (size == failed and path is not None and not progress['step']['preview'])
        progress['not_ours' if kept else 'gained'] += gained
        if size is not None and size != failed:
            progress['removed'].append({'name': name, 'bytes': gained if path is None else size})
            log(f'{name}: done, free space went up by {gib(gained)}')
        progress['step'] = None
        record()

    if not shutil.which('uv'):
        log('uv: not found')
    elif dry_run:
        log(f'uv: would run "{shlex.join(UV_PRUNE)}"')
    elif late():
        missed.append('uv prune')
    elif not enough():
        removal('uv prune', None, prune_uv, home, carry_out)
    look_until = min(deadline, time.monotonic() + LOOK_SECONDS)

    def look(name, paths, kind, tree=None):
        """Ask the remover about these paths. The eligible ones wait in line with the size it measured."""
        began = time.monotonic()
        rows = limited(f'preview of {name}', lambda: remover.preview(
            'found', [{'path': str(path), 'kind': kind, 'tree': tree} for path in paths], look_until)[1], default=[])
        for row in rows:
            size = gib(row['bytes']) if row['verdict'] == 'ELIGIBLE' else '(not measured)'
            log(f'{row["verdict"]} {size} {kind} {short(row["path"], home)}: {row["why"]}')
        log(f'preview of {name}: {len(rows)} rows in {time.monotonic() - began:.0f} s')
        eligible.extend(row for row in rows if row['verdict'] == 'ELIGIBLE')

    caches = [home / name for name in CACHES if (home / name).is_dir()]
    if caches and late(look_until):
        missed.append('caches')
    elif caches and not enough():
        look('caches', caches, 'cache')
    trees = steps.run('worktree list', lambda: list(linked_worktrees(home, look_until, missed)), default=[])
    random.shuffle(trees)  # a pass that runs out of time must not skip the same worktrees every time
    skipped = {}
    for repo, tree, branch in trees:
        name = f'worktree {short(tree, home)}'
        if late(look_until):
            missed.append(name)
            continue
        if enough():
            log('the space needed is there: stopped looking')
            break
        found, why = limited(name, worktree_outputs, tree, branch, look_until, default=([], 'could not be read'))
        if found:
            look(name, found, 'build-output', tree)
        else:
            skipped[why] = skipped.get(why, 0) + 1
    log(f'{len(trees)} worktrees on a branch' + ''.join(f', {count} {why}' for why, count in sorted(skipped.items())))

    eligible.sort(key=lambda row: row['bytes'], reverse=True)
    log(f'{len(eligible)} eligible, {gib(sum(row["bytes"] for row in eligible))}')
    for row in eligible if not dry_run else ():
        if enough():
            break
        name = short(row['path'], home)
        if late():
            missed.append(f'removal of {name} ({gib(row["bytes"])})')
            continue
        removal(name, row['path'], remover.remove, row, deadline, starting)
    if missed:
        log(f'cut short by the time limit after {time.monotonic() - start:.0f} s, not done: {", ".join(missed)}')


# ---------------------------------------------------------------- the inbox line

def largest_folders(home):
    """The five largest folders of the home, within FOLDER_SECONDS in all. Each folder gets the same share of the time;
    a size that was cut off, or that leaves out something unreadable, reads "at least"."""
    device, seen, sizes, partial, walks = home.stat().st_dev, set(), {}, set(), {}

    def walk(top):
        waiting = [str(top)]
        while waiting:
            folder = waiting.pop()
            try:
                with os.scandir(folder) as entries:
                    for count, entry in enumerate(entries, 1):
                        if count % 100 == 0:
                            yield  # one huge folder must not outlast the time either
                        info = entry.stat(follow_symlinks=False)
                        if info.st_dev != device or (info.st_nlink > 1 and not entry.is_dir(follow_symlinks=False)
                                                     and (info.st_ino in seen or seen.add(info.st_ino))):
                            continue
                        sizes[top] += info.st_blocks * 512
                        if stat.S_ISDIR(info.st_mode):
                            if os.path.relpath(entry.path, home) in PRIVATE_FOLDERS:
                                partial.add(top)
                            else:
                                waiting.append(entry.path)
            except OSError:
                partial.add(top)
            yield

    for child in home.iterdir():
        if child.is_dir() and not child.is_symlink() and child.name not in PRIVATE_FOLDERS:
            sizes[child], walks[child] = 0, walk(child)
    deadline = time.monotonic() + FOLDER_SECONDS
    while walks and time.monotonic() < deadline:
        for top in list(walks):
            turn = min(deadline, time.monotonic() + 0.05)
            while time.monotonic() < turn:
                if next(walks[top], 'done') == 'done':
                    del walks[top]
                    break
    partial.update(walks)
    return [f'~/{top.name} {"at least " if top in partial else ""}{gib(sizes[top])}'
            for top in heapq.nlargest(5, sizes, key=sizes.get)]


def swap_used():
    text = subprocess.run(['sysctl', '-n', 'vm.swapusage'], capture_output=True, text=True, timeout=10,
                          check=True).stdout
    return f'{float(re.search(r"used = ([0-9.]+)M", text)[1]) / 1024:.1f} GiB'


def due(last, free, now):
    """Whether to do something again that was last done at this time and free space: after 6 hours, or once another
    5 GiB is gone."""
    return not last or now - last['time'] >= REPEAT_SECONDS or free <= last['free'] - REPEAT_DROP


def headed(text, now):
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    return f'\n### disk-keeper → @orc — {stamp} {socket.gethostname().split(".")[0]}: {text}\n'


def inbox_line(home, steps, before, after, alarm, freed, removed, now):
    top = heapq.nlargest(5, removed, key=lambda row: row['bytes'])
    names = ', '.join(f'{row["name"]} {gib(row["bytes"])}' for row in top)
    if len(removed) > len(top):
        names += f' and {len(removed) - len(top)} more'
    parts = [f'free {gib(before)} before, {gib(after)} after', f'freed {gib(freed)}' + (f' ({names})' if names else ''),
             f'swap in use {steps.run("swap", swap_used, default="unknown")}',
             'largest folders: ' + (', '.join(steps.run('largest folders', largest_folders, home, default=[]))
                                    or 'unknown')]
    if alarm is not None:
        parts.insert(0, f'BELOW THE ALARM LINE ({gib(alarm)})')
    return headed('; '.join(parts), now)


def routed(settings):
    return bool(settings.get('escalate') or settings.get('remoteInbox'))


def deliver(text, settings):
    route = settings.get('escalate') or {'host': settings['sshHost'], 'inbox': settings['remoteInbox']}
    host, inbox = route['host'], route['inbox']
    if not os.path.isabs(inbox) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]*', host):
        raise ValueError('the config has no usable inbox')
    if host == 'local':
        with open(inbox, 'a') as out:
            out.write(text)
        return
    result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', host,
                             f'cat >> {shlex.quote(inbox)}'], input=text.encode(), capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError(f'ssh failed (exit {result.returncode})')


# ---------------------------------------------------------------- one run

def no_progress(free):
    """not_ours: how much free space went up while the remover kept a row, or while uv did not prune."""
    return {'before': free, 'gained': 0, 'not_ours': 0, 'removed': [], 'step': None}


def resume(home, folder, state, free):
    """What this run has to report: nothing yet, or what a run that was ended early had removed. Its last removal went
    on without it, and is over now, because this run has the lock. The receipt says how it went."""
    progress = state.get('run')
    if not progress:
        return no_progress(free)
    log('the run before this one was ended early; what it removed is reported now')
    step, progress['step'] = progress['step'], None
    if step:
        if step['path']:
            receipt = step['preview'] and Receipts(home).applied(step['path'], step['preview'], step['receipts'])
            verdict = receipt['verdict'] if receipt else None
            if verdict == 'REMOVED':
                progress['removed'].append({'name': step['name'], 'bytes': receipt['bytes'] or 0})
            ran = verdict in ('REMOVED', 'FAILED')
        else:
            output = folder / REMOVAL_LOG
            text = output.read_text(errors='replace').strip() if output.exists() else None
            # Interrupted logs may contain only the wait message, without the final timeout.
            ran = text is not None and text != 'waiting for lock' and not uv_was_locked(text)
        progress['gained' if ran else 'not_ours'] += max(0, free - step['free'])
    return progress


def note_holder(folder, started, step=None):
    """Who has the lock, for a run that finds it taken. Not the lock file's own time: each attempt changes that."""
    save(folder / HOLDER, {'time': started, 'removing': step and step['name']})


def last_stuck_line(folder):
    return float(load(folder / HELD).get('time', 0))


def report_stuck(home, folder, started, removing, last, now):
    """One inbox line when a run has had the lock for hours, at most once a day. Raises when it could not be sent."""
    if now - started <= HELD_SECONDS or now - last < HELD_REPEAT_SECONDS:
        return
    # The waiting parent and a caller denied the run lock may both have seen the same old timestamp.
    with open(folder / 'disk-keeper.held.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        last = last_stuck_line(folder)
        if now - last >= HELD_REPEAT_SECONDS:
            post_stuck(home, folder, started, removing, last, now)


def post_stuck(home, folder, started, removing, last, now):
    text = headed(f'STUCK: one run has had the lock for {(now - started) / 3600:.1f} hours, removing '
                  f'{removing or "nothing right now"}; {gib(disk(home)[0])} free now; the job does nothing until '
                  'somebody looks', now)
    log('inbox line: ' + text.strip())
    settings = config(home)
    save(folder / HELD, {'time': now})  # first: a line that cannot be noted would go out again and again
    try:
        if routed(settings):
            deliver(text, settings)
    except Exception:
        save(folder / HELD, {'time': last})  # not sent: tried again later
        raise


def locked_out(home, folder, dry_run, now):
    """Another run has the lock, or a removal that outlived its run. It is never stopped, only reported. While a run
    waits for its removal launchd starts no other, so that run reports itself (waiting)."""
    busy = 'another run is still going; nothing done'
    try:
        holder, last = load(folder / HOLDER), last_stuck_line(folder)
        started = float(holder['time'])
    except (OSError, ValueError, KeyError, TypeError) as error:
        log(f'{busy}; how long it has been going is not known ({type(error).__name__})')
        return 0
    log(busy)
    steps = Steps()
    if not dry_run:
        steps.run('inbox', report_stuck, home, folder, started, holder.get('removing'), last, now)
    return int(bool(steps.failed))


def run(home, folder, dry_run, lock):
    steps, state_file, started = Steps(), folder / 'disk-keeper.json', time.time()
    (folder / HOLDER).unlink(missing_ok=True)  # if this run's note cannot be written, an older one must not pass for it
    steps.run('holder', note_holder, folder, started)
    before, total = disk(home)
    settings = steps.run('config', config, home, default={})
    work, alarm = lines(settings, total)
    nothing = no_progress(before)
    if dry_run:
        log(f'dry run: {gib(before)} free, work line {gib(work)}, alarm line {gib(alarm)}')
        steps.run('clearing', clean, home, folder, 0, True, steps, None, lambda: before, nothing, lambda: None)
        return int(bool(steps.failed))
    steps.run('log', cap_log, folder / 'disk-keeper.log')
    state = steps.run('state', load, state_file, default={})
    progress = steps.run('last run', resume, home, folder, state, before, default=nothing)
    state.pop('run', None)
    readings = [before]

    def free_now():
        readings.append(disk(home)[0])
        return readings[-1]

    def record():
        steps.run('holder', note_holder, folder, started, progress['step'])
        steps.run('state', save, state_file, {**state, 'run': progress})

    def waiting():
        """This run's removal is still going. Whatever goes wrong here, the wait goes on (even a log on a full disk
        raises). Its own Steps, because a line that failed here says nothing about this run's own inbox line."""
        with contextlib.suppress(Exception):
            Steps().run('inbox', lambda: report_stuck(home, folder, started, progress['step']['name'],
                                                      last_stuck_line(folder), time.time()))

    def carry_out(command, **options):
        return finish(command, folder, lock, waiting, **options)

    cleaning = before < work and due(state.get('cleaned'), before, time.time())
    if cleaning:
        log(f'{gib(before)} free, below the work line ({gib(work)})')
        record()
        steps.run('clearing', clean, home, folder, int(work + HEADROOM), False, steps, carry_out, free_now, progress,
                  record)
    elif before >= work:
        log(f'{gib(before)} free, at or above the work line ({gib(work)})')
    else:
        log(f'{gib(before)} free, below the work line ({gib(work)}); not cleaning, the last time freed less than '
            f'{gib(POST_FREED)}. Next at {gib(state["cleaned"]["free"] - REPEAT_DROP)}, or 6 hours after it')
    now, after = time.time(), free_now()
    # The disk decides what was freed: what the removals gained one by one, or the whole way, when space came back late.
    freed = 0
    if progress['removed'] or progress['gained']:
        freed = max(progress['gained'], after - progress['before'] - progress['not_ours'])
    if cleaning:
        log(f'{gib(after)} free after the run, {gib(freed)} freed')
        state.pop('cleaned', None)
        if freed < POST_FREED:
            state['cleaned'] = {'time': now, 'free': after}
    if max(readings) >= alarm + ALARM_CLEAR:
        state.pop('alarm', None)  # recovered: the next time below the alarm line is a new alarm
    pending = state.get('pending', [])
    alarm_due = after < alarm and due(state.get('alarm'), after, now)
    if alarm_due or freed >= POST_FREED:
        text = inbox_line(home, steps, progress['before'], after, alarm if alarm_due else None,
                          freed, progress['removed'], now)
        log('inbox line: ' + text.strip())
        if routed(settings):
            pending = [*pending, text][-KEEP_PENDING:]
        if alarm_due and 'config' not in steps.failed:
            state['alarm'] = {'time': now, 'free': after}
    state['pending'] = pending
    steps.run('state', save, state_file, state)
    if pending:  # a line that could not be sent goes out with the next run
        steps.run('inbox', deliver, ''.join(pending), settings)
        if 'inbox' not in steps.failed:
            state['pending'] = []
            steps.run('state', save, state_file, state)
    return int(bool(steps.failed))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dry-run', action='store_true', help='stop after the previews; no removal, no inbox line')
    parser.add_argument('--interval-seconds', action='store_true', help='print the interval for the installer')
    args = parser.parse_args(argv)
    home = Path.home()
    if args.interval_seconds:
        print(interval_seconds(home))
        return 0
    folder = home / '.golems/fleet'
    folder.mkdir(parents=True, exist_ok=True)
    # The kernel drops this lock when the last process that has the file open ends, however it ends: this run, or a
    # removal that it started (finish). Previews and questions do not get the file.
    with open(folder / 'disk-keeper.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return locked_out(home, folder, args.dry_run, time.time())
        return run(home, folder, args.dry_run, lock)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())
