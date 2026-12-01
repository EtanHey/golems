#!/usr/bin/env python3
"""Prune Codex's leftover plugin-marketplace backups (nightly worktree-gc step).

Codex leaves <codex_home>/.tmp/marketplaces/marketplace-backup-<id>/ behind on every
marketplace refresh; each is a full clone. This removes only direct children of that
directory that are real directories named marketplace-backup-*, older than --min-age
seconds by mtime, never one of the --keep newest, and never one a running process has
open. Nothing else under the Codex home is read or touched.

Every path step is opened with O_NOFOLLOW and every delete goes through a directory fd
(unlinkat/rmdir with dir_fd), so no symlink is ever followed or removed through.

Usage: marketplace-backup-gc.py <codex_home> --lock <file> [--min-age <s>] [--keep <n>]
       [--deadline <epoch s>] [--lsof <path>]
Prints exactly one summary line:
  marketplace-backups: removed=<n> kept=<n> freed=<GiB>GiB skipped_open=<n>
plus a reason line for a skip, an error, or a deadline stop. Always exits 0 unless the
arguments are invalid (2): this step must never fail the nightly.
"""
import argparse
import fcntl
import os
import stat
import subprocess
import sys
import time

PREFIX = 'marketplace-backup-'
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)


def say(line):
    print(f'marketplace-backups: {line}', flush=True)


def summary(removed=0, kept=0, freed=0, skipped_open=0):
    say(f'removed={removed} kept={kept} freed={freed / 2**30:.2f}GiB skipped_open={skipped_open}')


def open_paths():
    """One system-wide lsof listing; returns the set of open names, or None if unproven."""
    try:
        proc = subprocess.run([ARGS.lsof, '-n', '-P', '-w', '-Fn'], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f'{type(e).__name__}'
    lines = proc.stdout.decode('utf-8', 'surrogateescape').splitlines()
    # The listing must include this very process: proof it ran and could see us.
    if proc.returncode not in (0, 1) or f'p{os.getpid()}' not in lines:
        return None, f'lsof exit {proc.returncode}, own process not listed'
    return {line[1:] for line in lines if line.startswith('n')}, None


def held_children(names, roots):
    """Direct children of any root that hold an open file anywhere beneath them."""
    held = set()
    for name in names:
        for root in roots:
            if name.startswith(root + '/'):
                held.add(name[len(root) + 1:].split('/', 1)[0])
    return held


def remove_tree(parent_fd, name):
    """Delete parent_fd/name without following any symlink. Returns bytes freed."""
    freed = 0
    fd = os.open(name, DIR_FLAGS, dir_fd=parent_fd)
    try:
        st = os.fstat(fd)
        freed += st.st_blocks * 512
        with os.scandir(fd) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    freed += remove_tree(fd, entry.name)
                else:
                    os.unlink(entry.name, dir_fd=fd)
                    if info.st_nlink <= 1:
                        freed += info.st_blocks * 512
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)
    return freed


def main():
    home = ARGS.codex_home
    lock_fd = os.open(ARGS.lock, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_CLOEXEC', 0), 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        summary()
        say('SKIP another run holds the lock')
        return
    # The Codex home itself may be a symlink; .tmp and marketplaces may not.
    fds = []
    try:
        try:
            fds.append(os.open(home, os.O_RDONLY | os.O_DIRECTORY))
            for part in ('.tmp', 'marketplaces'):
                fds.append(os.open(part, DIR_FLAGS, dir_fd=fds[-1]))
        except FileNotFoundError:
            summary()
            return
        except OSError as e:
            summary()
            say(f'SKIP cannot open {home}/.tmp/marketplaces without following a symlink ({e.strerror})')
            return
        root_fd = fds[-1]
        backups = []
        with os.scandir(root_fd) as entries:
            for entry in entries:
                if not entry.name.startswith(PREFIX):
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    backups.append((info.st_mtime, entry.name))
        backups.sort(reverse=True)
        now = time.time()
        candidates = [name for mtime, name in backups[ARGS.keep:] if now - mtime >= ARGS.min_age]
        kept = len(backups) - len(candidates)
        if not candidates:
            summary(kept=kept)
            return
        names, why = open_paths()
        if names is None:
            summary(kept=len(backups))
            say(f'SKIP open-file check unavailable ({why}); removed nothing')
            return
        logical = os.path.join(os.path.abspath(home), '.tmp', 'marketplaces')
        held = held_children(names, {logical, os.path.realpath(logical)})
        removed = freed = skipped = 0
        for index, name in enumerate(candidates):
            if ARGS.deadline and time.time() >= ARGS.deadline:
                left = len(candidates) - index
                kept += left
                say(f'deadline reached; {left} left for the next night')
                break
            if name in held:
                skipped += 1
                continue
            try:
                freed += remove_tree(root_fd, name)
                removed += 1
            except OSError as e:
                kept += 1
                say(f'ERROR {name}: {e.strerror or e}')
        summary(removed, kept, freed, skipped)
    finally:
        for fd in reversed(fds):
            os.close(fd)
        os.close(lock_fd)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('codex_home')
    parser.add_argument('--lock', required=True)
    parser.add_argument('--min-age', type=int, default=7200)
    parser.add_argument('--keep', type=int, default=3)
    parser.add_argument('--deadline', type=int, default=0)
    parser.add_argument('--lsof', default='lsof')
    ARGS = parser.parse_args()
    if ARGS.min_age < 0 or ARGS.keep < 0:
        parser.error('--min-age and --keep must be non-negative')
    try:
        main()
    except Exception as e:  # never fail the nightly
        say(f'ERROR {type(e).__name__}: {e}')
    sys.exit(0)
