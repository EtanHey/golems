#!/usr/bin/env python3
"""Keep free space above a line without a model turn (launchd com.golems.disk-keeper, every 30 minutes).

  disk-keeper.py             # one run: log free space; below the work line, clear safe caches and build output
  disk-keeper.py --dry-run   # list the candidates and the remover's verdicts, whatever the free space; removes nothing

It deletes nothing itself. Each removal goes through scripts/guarded-remove (kinds cache and build-output only), or is
uv's or pnpm's own prune command. Lines, targets, the inbox line and the config: scripts/fleet/README.md § Disk keeper.
"""
from __future__ import annotations

import argparse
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
HEADROOM = 10 * GIB           # clearing stops this far above the work line
CLEAN_SECONDS = 10 * 60       # nothing new starts after this
LOOK_SECONDS = 5 * 60         # of which at most this long goes to finding candidates
BACKSTOP_SECONDS = 20 * 60    # the slot tool ends a removal that is still going after this
SLOT_WAIT_SECONDS = 2 * 60
QUIET_SECONDS = 24 * 3600     # a worktree changed more recently than this keeps its build output
POST_FREED = GIB
ALARM_REPEAT_SECONDS = 6 * 3600
ALARM_REPEAT_DROP = 5 * GIB
FOLDER_SECONDS = 45           # for the five largest folders, all of them together
KEEP_PENDING = 20

SCRIPTS = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, '-B']
SELF = [*PYTHON, str(Path(__file__).resolve())]
REMOVER = [*PYTHON, str(SCRIPTS / 'guarded-remove')]
HEAVY_RUN = [*PYTHON, str(SCRIPTS / 'hooks/heavy-run')]
KEEP_MARKER = [*PYTHON, str(SCRIPTS / 'lib/worktree-gc-state.py'), 'keep-marker']
SLOT_TAKEN = 75               # heavy-run's answer when it got no slot in time
OUTPUT_NAMES = frozenset((SCRIPTS / 'lib/trim-build-output-names.txt').read_text().split())
NOINDEX = '.build.noindex'

# Offered to the remover, which accepts or refuses each one itself: a cache its closed list does not know yet stays.
# uv and pnpm are not here, because their own prune command keeps what is still in use.
CACHES = ('.npm/_cacache', '.bun/install/cache', '.cache/pip', 'Library/Caches/pip', 'Library/Caches/Yarn',
          'Library/Caches/node-gyp', 'Library/Caches/ms-playwright', 'Library/Developer/Xcode/DerivedData',
          '.t3/caches/worktree-checkouts', '.t3/caches/pull-requests')
PRUNES = {'uv': ['uv', 'cache', 'prune'], 'pnpm': ['pnpm', 'store', 'prune']}
# A running pnpm that only runs a script reads no store. Any other pnpm, and any uv at all, counts as an install.
PNPM_HARMLESS = frozenset(('run', 'dev', 'start', 'exec', 'test'))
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


def setting(settings, key, default):
    value = settings.get('diskKeeper', {}).get(key, default)
    if type(value) not in (int, float) or not 0 < value < 100_000:
        raise ValueError(f'diskKeeper.{key} must be a positive number')
    return value


def lines(settings, total):
    size = 'large' if total > LARGE_DISK else 'small'
    return (setting(settings, 'workGiB', WORK_GIB[size]) * GIB, setting(settings, 'alarmGiB', ALARM_GIB[size]) * GIB)


# ---------------------------------------------------------------- candidates

def git(folder, *args, codes=(0,)):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    result = subprocess.run(['git', '--no-optional-locks', '-C', str(folder), '-c', 'core.fsmonitor=false', *args],
                            capture_output=True, timeout=60, env=env)
    if result.returncode not in codes:
        raise ValueError(f'git {args[0]} failed (exit {result.returncode})')
    return os.fsdecode(result.stdout)


def linked_worktrees(home):
    """(repository, worktree path, branch) for each registered worktree under ~/Gits that is on a branch and unlocked.
    The first entry Git lists is the main checkout, which is never a target. The remover refuses all of ~/.t3."""
    checkouts = home / CHECKOUTS
    for repo in sorted(checkouts.iterdir()) if checkouts.is_dir() else ():
        if not (repo / '.git').is_dir() or repo.is_symlink() or repo.name.casefold() in NEVER_REPOS:
            continue
        try:
            origin = git(repo, 'config', '--get', 'remote.origin.url', codes=(0, 1)).strip()
            if re.split('[/:]', origin.removesuffix('.git'))[-1].casefold() in NEVER_REPOS:
                continue
            blocks = git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0\0')[1:]
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log(f'skipped repository {repo.name}: {error}')
            continue
        for block in filter(None, blocks):
            fields = dict(line.partition(' ')[::2] for line in block.split('\0') if line)
            path = Path(fields['worktree'])
            if ('branch' in fields and not {'locked', 'prunable'} & set(fields) and path.is_relative_to(checkouts)
                    and 'docs.local' not in path.parts):
                yield repo, path, fields['branch'].removeprefix('refs/heads/')


def merged(tree, branch):
    """Whether the branch's own work is on the default branch: brought in by a merge commit, or the head of a merged
    pull request. A HEAD on the default branch's own line proves nothing: a branch with no commits yet is there too."""
    head = git(tree, 'rev-parse', 'HEAD').strip()
    base = git(tree, 'symbolic-ref', 'refs/remotes/origin/HEAD').strip()
    if (git(tree, 'merge-base', head, base, codes=(0, 1)).strip() == head
            and head not in git(tree, 'rev-list', '--first-parent', base).split()):
        return True
    result = subprocess.run(['gh', 'pr', 'list', '--state', 'merged', '--head', branch, '--json', 'headRefOid'],
                            cwd=tree, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError('gh could not list the merged pull requests')
    return any(row['headRefOid'] == head for row in json.loads(result.stdout))


def quiet_outputs(tree, admin, deadline):
    """The build folders in a worktree, or None when anything in it changed in the last 24 hours."""
    cutoff, found = time.time() - QUIET_SECONDS, []
    if tree.stat().st_mtime > cutoff:
        return None
    for name in ('HEAD', 'logs/HEAD'):
        if (admin / name).exists() and (admin / name).stat().st_mtime > cutoff:
            return None

    def visit(folder, offered):
        if time.monotonic() > deadline:
            raise TimeoutError('no time left to read the worktree')
        with os.scandir(folder) as entries:
            entries = list(entries)
        if folder != str(tree) and any(entry.name == '.git' for entry in entries):
            offered = True  # another checkout inside this one: not this worktree's output
        for entry in entries:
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


def worktree_outputs(tree, branch, deadline):
    """(build folders, why there are none)"""
    admin = Path(git(tree, 'rev-parse', '--absolute-git-dir').strip())
    if subprocess.run([*KEEP_MARKER, str(admin)], capture_output=True, timeout=30).returncode:
        return [], 'has a KEEP marker'
    if git(tree, 'status', '--porcelain', '--untracked-files=all'):
        return [], 'not clean'
    if any(re.match('[a-zS] ', line) for line in git(tree, 'ls-files', '-v').split('\n')):
        return [], 'hides files from git status'
    found = quiet_outputs(tree, admin, deadline)
    if found is None:
        return [], 'changed in the last 24 hours'
    if not found:
        return [], 'no build output'
    return (found, '') if merged(tree, branch) else ([], 'branch not merged')


# ---------------------------------------------------------------- the remover

class Kept(Exception):
    """The remover refused, so nothing was removed. An ordinary answer, not a failed step."""


class Remover:
    """Two manifests: what was found (previewed once), then one ELIGIBLE row at a time (previewed again, then
    applied). One row, because apply refuses its whole manifest when one row changed, and caches change often."""

    def __init__(self, folder):
        self.folder = folder

    def call(self, name, rows, *args, timeout=None):
        path = self.folder / f'disk-keeper.{name}.json'
        path.write_text(json.dumps([{'path': row['path'], 'kind': row['kind'], 'reason': 'free space below the work line',
                                     'authority': 'scripts/fleet/README.md, Disk keeper'} for row in rows], indent=1))
        result = subprocess.run([*REMOVER, '--manifest', str(path), *args], capture_output=True, text=True,
                                timeout=timeout)
        if result.returncode == 2:
            raise Kept(result.stderr.strip()[:500])
        return result

    def preview(self, name, rows, timeout):
        """(preview id, the rows with the remover's verdict, bytes and reason)"""
        out = self.call(name, rows, timeout=timeout).stdout
        verdicts = {}
        for line in out.splitlines():
            fields = line.split('\t', 4)
            if len(fields) == 5 and fields[0] in ('ELIGIBLE', 'REFUSED'):
                verdicts[fields[3]] = {'verdict': fields[0], 'why': fields[4],
                                       'bytes': int(fields[1]) if fields[1].isdigit() else 0}
        preview = re.search(r'^preview ([0-9a-f]{32}):', out, re.M)
        if not preview:
            raise ValueError('the remover printed no preview id')
        return preview[1], [{**row, **verdicts[row['path']]} for row in rows]

    def remove(self, row, timeout):
        """The bytes removed, or None when the remover kept it."""
        try:
            preview, checked = self.preview('remove', [row], timeout)
            if checked[0]['verdict'] != 'ELIGIBLE':
                raise Kept(checked[0]['why'])
            result = self.call('remove', [row], '--apply', '--preview', preview)
        except Kept as why:
            log(f'kept {row["path"]}: {why}')
            return None
        if result.returncode or not result.stdout.startswith('REMOVED\t'):
            raise ValueError(result.stderr.strip()[:500] or 'the remover did not confirm the removal')
        return checked[0]['bytes']


# ---------------------------------------------------------------- one clearing pass, inside the heavy slot

def installing(tool):
    """Whether a process of this tool is running that may be using its cache. Command lines are read, never shown."""
    listed = subprocess.run(['ps', '-axo', 'args='], capture_output=True, text=True, timeout=30, check=True).stdout
    for line in listed.splitlines():
        words = [os.path.basename(word) for word in line.split()[:6]]
        if tool == 'uv' and words[:1] and words[0] in ('uv', 'uvx'):
            return True
        for index, word in enumerate(words[:2]):  # pnpm itself, or node running it
            if tool == 'pnpm' and re.fullmatch(r'pn(pm|px|x)(\.c?js)?', word):
                verb = next((part for part in words[index + 1:] if not part.startswith('-')), '')
                if verb not in PNPM_HARMLESS:
                    return True
    return False


def prune(tool, home, timeout):
    if not shutil.which(tool):
        return 0
    if installing(tool):
        log(f'{tool}: prune skipped, {tool} is running')
        return 0
    before = disk(home)[0]
    subprocess.run(PRUNES[tool], cwd=home, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True)
    freed = max(0, disk(home)[0] - before)
    log(f'{tool}: pruned with its own command, free space changed by {gib(freed)}')
    return freed


def short(path, home):
    return '~/' + os.path.relpath(path, home)


def clean(home, folder, target, dry_run, record):
    """Clear until free space reaches target or the time is up. record(removed, failed) after each removal."""
    steps, removed, remover = Steps(), [], Remover(folder)
    start = time.monotonic()
    deadline, look_until = start + CLEAN_SECONDS, start + LOOK_SECONDS

    def left(until=deadline):
        return max(1, until - time.monotonic())

    def done():
        return time.monotonic() >= deadline or (not dry_run and disk(home)[0] >= target)

    def note(name, size):
        removed.append({'name': name, 'bytes': size})
        record(removed, steps.failed)

    for tool in PRUNES:
        if dry_run:
            log(f'{tool}: would run "{shlex.join(PRUNES[tool])}"' if shutil.which(tool) else f'{tool}: not found')
        elif not done():
            size = steps.run(f'{tool} prune', prune, tool, home, left(), default=0)
            if size:
                note(f'{tool} prune', size)

    eligible = []

    def look(name, paths, kind):
        """Ask the remover about these paths. The eligible ones wait in line with the size it measured."""
        began = time.monotonic()
        rows = steps.run(f'preview of {name}', lambda: remover.preview(
            'found', [{'path': str(path), 'kind': kind} for path in paths], left(look_until))[1], default=[])
        for row in rows:
            log(f'{row["verdict"]} {gib(row["bytes"])} {kind} {short(row["path"], home)}: {row["why"]}')
        log(f'preview of {name}: {len(rows)} rows in {time.monotonic() - began:.0f} s')
        eligible.extend(row for row in rows if row['verdict'] == 'ELIGIBLE')

    caches = [home / name for name in CACHES if (home / name).is_dir()]
    if caches and not done():
        look('caches', caches, 'cache')
    trees = steps.run('worktree list', lambda: list(linked_worktrees(home)), default=[])
    random.shuffle(trees)  # a pass that runs out of time must not skip the same worktrees every time
    skipped = {}
    for repo, tree, branch in trees:
        if done() or time.monotonic() >= look_until:
            log('looked at some of the worktrees only: the time or the space needed was reached')
            break
        name = f'worktree {short(tree, home)}'
        found, why = steps.run(name, worktree_outputs, tree, branch, look_until, default=([], 'could not be read'))
        if found:
            look(name, found, 'build-output')
        else:
            skipped[why] = skipped.get(why, 0) + 1
    log(f'{len(trees)} worktrees on a branch' + ''.join(f', {count} {why}' for why, count in sorted(skipped.items())))

    eligible.sort(key=lambda row: row['bytes'], reverse=True)
    log(f'{len(eligible)} eligible, {gib(sum(row["bytes"] for row in eligible))}')
    for row in eligible if not dry_run else ():
        if done():
            break
        name = short(row['path'], home)
        size = steps.run(f'removal of {name}', remover.remove, row, left())
        if size is not None:
            log(f'removed {gib(size)} {name}')
            note(name, size)
    record(removed, steps.failed)


def clean_in_slot(folder, target, dry_run, lock):
    """Run clean() as a child of the Mac's heavy slot tool. Returns what it recorded, or None when no slot was free."""
    result = folder / 'disk-keeper.result.json'
    result.unlink(missing_ok=True)
    command = [*HEAVY_RUN, '--lane', 'disk-keeper', '--max-wait-seconds', str(SLOT_WAIT_SECONDS),
               '--timeout-seconds', str(BACKSTOP_SECONDS), '--', *SELF, '--clean-to', str(target)]
    # The slot tool holds the lock file too, so a run that dies here is not joined by a second one while it cleans.
    slot = subprocess.Popen(command + ['--dry-run'] * dry_run, pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL)
    try:
        code = slot.wait()
    except BaseException:
        slot.terminate()  # it ends its own child and gives the slot back
        slot.wait(15)
        raise
    if code == SLOT_TAKEN and not result.exists():
        log(f'no heavy slot within {SLOT_WAIT_SECONDS} s; left to the next run')
        return None
    recorded = load(result)
    if code or not recorded:
        recorded.setdefault('failed', []).append(f'clearing (exit {code})')
        log(f'step failed: clearing: exit {code}')
    return recorded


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
                    for entry in entries:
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
            turn = time.monotonic() + 0.05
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


def alarm_due(state, free, alarm, now):
    """Below the alarm line: at once, then again after 6 hours or when another 5 GiB is gone."""
    last = state.get('alarm')
    return free < alarm and (not last or now - last['time'] >= ALARM_REPEAT_SECONDS
                             or free <= last['free'] - ALARM_REPEAT_DROP)


def inbox_line(home, steps, before, after, alarm, removed, now):
    freed = sum(row['bytes'] for row in removed)
    top = heapq.nlargest(5, removed, key=lambda row: row['bytes'])
    names = ', '.join(f'{row["name"]} {gib(row["bytes"])}' for row in top)
    if len(removed) > len(top):
        names += f' and {len(removed) - len(top)} more'
    parts = [f'free {gib(before)} before, {gib(after)} after', f'freed {gib(freed)}' + (f' ({names})' if names else ''),
             f'swap in use {steps.run("swap", swap_used, default="unknown")}',
             'largest folders: ' + (', '.join(steps.run('largest folders', largest_folders, home, default=[]))
                                    or 'unknown')]
    if after < alarm:
        parts.insert(0, f'BELOW THE ALARM LINE ({gib(alarm)})')
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    return f'\n### disk-keeper → @orc — {stamp} {socket.gethostname().split(".")[0]}: {"; ".join(parts)}\n'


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

def run(home, folder, dry_run, lock):
    steps, state_file = Steps(), folder / 'disk-keeper.json'
    before, total = disk(home)
    settings = steps.run('config', config, home, default={})
    work, alarm = steps.run('config lines', lines, settings, total) or lines({}, total)
    state = steps.run('state', load, state_file, default={})
    if dry_run:
        log(f'dry run: {gib(before)} free, work line {gib(work)}, alarm line {gib(alarm)}')
        recorded = steps.run('clearing', clean_in_slot, folder, 0, True, lock)
        return int(bool(steps.failed) or bool((recorded or {}).get('failed')))
    after, removed = before, []
    if before >= work:
        log(f'{gib(before)} free, at or above the work line ({gib(work)})')
        state.pop('alarm', None)  # recovered: the next time below the alarm line is a new alarm
    else:
        log(f'{gib(before)} free, below the work line ({gib(work)})')
        recorded = steps.run('clearing', clean_in_slot, folder, int(work + HEADROOM), False, lock) or {}
        removed = recorded.get('removed', [])
        steps.failed += recorded.get('failed', [])
        after = disk(home)[0]
        log(f'{gib(after)} free after the run, {gib(sum(row["bytes"] for row in removed))} freed')
    now, pending = time.time(), state.get('pending', [])
    alarming = alarm_due(state, after, alarm, now)
    if alarming or sum(row['bytes'] for row in removed) >= POST_FREED:
        text = inbox_line(home, steps, before, after, alarm, removed, now)
        log('inbox line: ' + text.strip())
        if settings.get('escalate') or settings.get('remoteInbox'):
            pending = [*pending, text][-KEEP_PENDING:]
        if after < alarm:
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
    parser.add_argument('--clean-to', type=int, help=argparse.SUPPRESS)  # the child that runs inside the heavy slot
    args = parser.parse_args(argv)
    home = Path.home()
    if args.interval_seconds:
        print(int(setting(config(home), 'intervalMinutes', INTERVAL_MINUTES) * 60))
        return 0
    folder = home / '.golems/fleet'
    folder.mkdir(parents=True, exist_ok=True)
    if args.clean_to is not None:
        clean(home, folder, args.clean_to, args.dry_run,
              lambda removed, failed: save(folder / 'disk-keeper.result.json', {'removed': removed, 'failed': failed}))
        return 0
    with open(folder / 'disk-keeper.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log('another run is still going; nothing done')
            return 0
        return run(home, folder, args.dry_run, lock)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    sys.exit(main())
