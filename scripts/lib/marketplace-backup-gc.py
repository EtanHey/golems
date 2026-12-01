#!/usr/bin/env python3
"""Prune Codex's leftover plugin-marketplace backups (nightly worktree-gc step).

Codex leaves <codex_home>/.tmp/marketplaces/marketplace-backup-<id>/ behind on every
marketplace refresh; each is a full clone. This removes only direct children of that
directory that are real directories named marketplace-backup-<plain ASCII>, older than
--min-age seconds by mtime, never one of the --keep newest, and never one a running
process has open. Nothing else under the Codex home is read or touched.

Boundary: the resolved Codex home (it may itself be a symlink); `.tmp` and `marketplaces`
are opened with O_NOFOLLOW, and so is every directory below them.

Removal never works on a live name. A candidate must be eligible, with the same device and
inode, in the scan before and the scan after the open-file snapshot. It is then claimed by
an atomic rename into a private 0700 quarantine inside marketplaces, and its identity and
age are checked again. A mismatch is renamed back, or kept and logged. Deletion happens only
inside the quarantine, through directory fds. Every child directory opened must match the
identity its parent's listing showed, and the chain of directory identities from the
quarantine down is re-verified before every unlink and rmdir; a mismatch stops the tree.

Known, accepted limit (lead ruling, PR #1453 r2): no lock is shared with Codex, so a process
that renames a claimed tree back to its live name between the last verify and an unlink can
still lose that one file. Codex restores a backup only during the activation that created it,
and only backups older than 2 hours are claimed, so this needs Codex to touch a 2-hour-old
backup, which its code never does. This is not a general guarantee against concurrent renames.

Usage: marketplace-backup-gc.py <codex_home> --lock <file> [--min-age <s>] [--keep <n>]
       [--deadline <epoch s>] [--lsof <path>]
Prints one summary line:
  marketplace-backups: removed=<n> kept=<n> freed=<GiB>GiB skipped_open=<n>
plus a reason line for a skip, an error, a recovery or a deadline stop. Always exits 0
unless the arguments are invalid (2): this step must never fail the nightly.
"""
import argparse
import fcntl
import os
import re
import secrets
import stat
import subprocess
import sys
import time

PREFIX = 'marketplace-backup-'
QUARANTINE = '.gc-quarantine-'
CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | CLOEXEC
LSOF_TIMEOUT = 30.0
LSOF_FLOOR = 2.0  # one listing takes ~0.25 s on the Macs; less budget than this skips it
# lsof's documented FD column forms (a number, or a named descriptor such as cwd/txt/mem;
# twd is macOS's per-thread cwd). Real listings on both Macs held only cwd, txt, twd, digits.
FD_FORM = re.compile(rb'[0-9]+|cwd|twd|rtd|txt|ltx|mem|mmap|pd|tr|err|jld|m86|v86|DEL|NOFD|L[0-9]+|M[0-9a-f]+')
FREED = [0]


class Deadline(Exception):
    pass


class Moved(Exception):
    pass


def say(line):
    print(f'marketplace-backups: {line}', flush=True)


def summary(removed=0, kept=0, skipped_open=0):
    say(f'removed={removed} kept={kept} freed={FREED[0] / 2**30:.2f}GiB skipped_open={skipped_open}')


def remaining():
    return DEADLINE - time.monotonic() if DEADLINE is not None else float('inf')


def check_deadline():
    if remaining() <= 0:
        raise Deadline()


def plain(name):
    """lsof prints these bytes verbatim, so a path prefix match is exact."""
    return all(0x21 <= ord(c) <= 0x7e and c != '\\' for c in name)


def scan(root_fd):
    """{name: (mtime, dev, ino)} of real directories named PREFIX*."""
    found = {}
    with os.scandir(root_fd) as entries:
        for entry in entries:
            if entry.name.startswith(PREFIX):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    found[entry.name] = (info.st_mtime, info.st_dev, info.st_ino)
    return found


def eligible(backups):
    """Names past the newest --keep, old enough and lsof-matchable, with their identity."""
    order = sorted(backups.items(), key=lambda kv: (kv[1][0], kv[0]), reverse=True)
    now = time.time()
    out, unmatched = {}, 0
    for name, (mtime, dev, ino) in order[ARGS.keep:]:
        if now - mtime < ARGS.min_age:
            continue
        if not plain(name):
            unmatched += 1
            continue
        out[name] = (dev, ino)
    return out, unmatched


def open_names(lock_path):
    """Every open file name, from one complete lsof snapshot, or (None, why)."""
    budget = remaining()
    if budget < LSOF_FLOOR:
        return None, f'{budget:.1f}s left, less than the open-file check needs'
    try:
        proc = subprocess.run([ARGS.lsof, '-n', '-P', '-F0pfn'], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=min(LSOF_TIMEOUT, budget))
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, type(e).__name__
    # Measured on both Macs (lsof 4.91): a full listing exits 0 with empty stderr. Anything
    # else (a nonzero exit, a warning) may mean files it could not see.
    if proc.returncode != 0 or proc.stderr:
        return None, f'lsof exit {proc.returncode}, {len(proc.stderr)} bytes of warnings'
    out = proc.stdout
    if not out.endswith(b'\n'):
        return None, 'lsof output truncated'
    names, pid, own = set(), None, set()
    me = str(os.getpid()).encode()
    # -F0pfn grammar: every field ends in NUL and every set in NL. A process set is exactly
    # `p<digits>`; each file set after it is exactly `f<fd>` then `n<name>`. Anything else
    # (another tag, a name without its fd, a file set before any process) is refused.
    for line in out[:-1].split(b'\n'):
        if not line.endswith(b'\0'):
            return None, 'malformed lsof output'
        fields = line[:-1].split(b'\0')
        if len(fields) == 1 and fields[0][:1] == b'p' and fields[0][1:].isdigit():
            pid = fields[0][1:]
        elif (len(fields) == 2 and pid is not None and fields[0][:1] == b'f'
              and FD_FORM.fullmatch(fields[0][1:]) and fields[1][:1] == b'n'):
            # A name may be empty (lsof prints `n` alone for some sockets and kqueues).
            names.add(fields[1][1:])
            if pid == me:
                own.add(fields[1][1:])
        else:
            return None, 'malformed lsof output'
    # Completeness proof: this process and the lock file it holds open are both listed.
    if not {os.fsencode(lock_path), os.fsencode(os.path.realpath(lock_path))} & own:
        return None, 'own process or its lock file not listed'
    return names, None


def held(names, roots):
    found = set()
    for name in names:
        for root in roots:
            if name.startswith(root + b'/'):
                found.add(os.fsdecode(name[len(root) + 1:].split(b'/', 1)[0]))
    return found


def verify(chain):
    """Every (parent_fd, name, dev, ino) link still names the same directory."""
    for parent_fd, name, dev, ino in chain:
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise Moved(name)
        if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != (dev, ino):
            raise Moved(name)


def remove_tree(chain, parent_fd, name, expect=None):
    fd = os.open(name, DIR_FLAGS, dir_fd=parent_fd)
    try:
        st = os.fstat(fd)
        if expect is not None and (st.st_dev, st.st_ino) != expect:
            raise Moved(name)
        chain = chain + [(parent_fd, name, st.st_dev, st.st_ino)]
        verify(chain)
        with os.scandir(fd) as entries:
            listing = [(e.name, e.stat(follow_symlinks=False)) for e in entries]
        for child, info in listing:
            check_deadline()
            if stat.S_ISDIR(info.st_mode):
                # The child opened must be the one the listing showed.
                remove_tree(chain, fd, child, expect=(info.st_dev, info.st_ino))
            else:
                verify(chain)
                os.unlink(child, dir_fd=fd)
                if info.st_nlink <= 1:
                    FREED[0] += info.st_blocks * 512
        verify(chain)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)
    FREED[0] += st.st_blocks * 512


def put_back(q_fd, root_fd, name):
    """Rename a claimed tree back to its name, unless that name is taken again."""
    try:
        os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        return False
    except FileNotFoundError:
        pass
    try:
        os.rename(name, name, src_dir_fd=q_fd, dst_dir_fd=root_fd)
        return True
    except OSError:
        return False


def recover(root_fd):
    """Return trees a killed run left in its quarantine, then drop the empty quarantine."""
    uid = os.geteuid()
    with os.scandir(root_fd) as entries:
        stale = [e.name for e in entries if e.name.startswith(QUARANTINE)]
    for qname in stale:
        try:
            q_fd = os.open(qname, DIR_FLAGS, dir_fd=root_fd)
        except OSError:
            continue
        try:
            if os.fstat(q_fd).st_uid != uid:
                continue
            with os.scandir(q_fd) as entries:
                children = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
            for child in children:
                if child.startswith(PREFIX) and put_back(q_fd, root_fd, child):
                    say(f'recovered {child} from {qname}')
                else:
                    say(f'left {child} in {qname}')
        finally:
            os.close(q_fd)
        try:
            os.rmdir(qname, dir_fd=root_fd)
        except OSError:
            pass


def make_quarantine(root_fd):
    for _ in range(3):
        qname = f'{QUARANTINE}{os.getpid()}-{secrets.token_hex(4)}'
        try:
            os.mkdir(qname, 0o700, dir_fd=root_fd)
        except FileExistsError:
            continue
        q_fd = os.open(qname, DIR_FLAGS, dir_fd=root_fd)
        st = os.fstat(q_fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
            os.close(q_fd)
            raise OSError(f'quarantine {qname} is not private')
        return qname, q_fd, (st.st_dev, st.st_ino)
    raise OSError('cannot create a quarantine')


def main():
    home = ARGS.codex_home
    lock_fd = os.open(ARGS.lock, os.O_WRONLY | os.O_CREAT | CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        summary()
        say('SKIP another run holds the lock')
        return
    fds = []
    try:
        try:
            fds.append(os.open(home, os.O_RDONLY | os.O_DIRECTORY | CLOEXEC))
            for part in ('.tmp', 'marketplaces'):
                fds.append(os.open(part, DIR_FLAGS, dir_fd=fds[-1]))
        except FileNotFoundError:
            summary()
            return
        except OSError as e:
            summary()
            say(f'SKIP cannot open .tmp/marketplaces under the Codex home without following a symlink ({e.strerror})')
            return
        root_fd = fds[-1]
        recover(root_fd)
        first = scan(root_fd)
        before, unmatched = eligible(first)
        if unmatched:
            say(f'kept {unmatched} old backup(s) whose names lsof cannot match exactly')
        if not before:
            summary(kept=len(first))
            return
        logical = os.path.join(os.path.abspath(home), '.tmp', 'marketplaces')
        roots = {os.fsencode(logical), os.fsencode(os.path.realpath(logical))}
        if not all(plain(os.fsdecode(r)) for r in roots):
            summary(kept=len(first))
            say('SKIP the marketplaces path is not plain ASCII, so lsof names cannot be matched exactly')
            return
        names, why = open_names(ARGS.lock)
        if names is None:
            summary(kept=len(first))
            say(f'SKIP open-file check unavailable ({why}); removed nothing')
            return
        busy = held(names, roots)
        # Recompute from the current listing: only what was eligible, with the same
        # identity, on both sides of the snapshot may be claimed.
        current = scan(root_fd)
        after, _ = eligible(current)
        total = len(current)
        removed = skipped = 0
        quarantine = None
        try:
            for name in sorted(before):
                if after.get(name) != before[name]:
                    continue
                if name in busy:
                    skipped += 1
                    continue
                try:
                    check_deadline()
                except Deadline:
                    say('deadline reached; the rest are left for the next night')
                    break
                if quarantine is None:
                    quarantine = make_quarantine(root_fd)
                qname, q_fd, qid = quarantine
                try:
                    os.rename(name, name, src_dir_fd=root_fd, dst_dir_fd=q_fd)
                except OSError as e:
                    say(f'KEEP {name}: cannot claim it ({e.strerror})')
                    continue
                try:
                    claimed = os.stat(name, dir_fd=q_fd, follow_symlinks=False)
                    if ((claimed.st_dev, claimed.st_ino) != before[name]
                            or time.time() - claimed.st_mtime < ARGS.min_age):
                        raise Moved(name)
                    remove_tree([(root_fd, qname, *qid)], q_fd, name, expect=before[name])
                    removed += 1
                except Deadline:
                    back = put_back(q_fd, root_fd, name)
                    say(f'deadline reached inside {name}; {"put it back" if back else "left it in " + qname}')
                    break
                except (Moved, OSError) as e:
                    back = put_back(q_fd, root_fd, name)
                    detail = e.strerror if isinstance(e, OSError) and e.strerror else 'changed while claimed'
                    say(f'KEEP {name}: {detail}; {"put it back" if back else "left it in " + qname}')
        finally:
            if quarantine is not None:
                os.close(quarantine[1])
                try:
                    os.rmdir(quarantine[0], dir_fd=root_fd)
                except OSError:
                    pass
        summary(removed, total - removed - skipped, skipped)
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
    parser.add_argument('--deadline', type=int, default=0, help='epoch seconds; 0 = none')
    parser.add_argument('--lsof', default='lsof')
    ARGS = parser.parse_args()
    if ARGS.min_age < 0 or ARGS.keep < 0:
        parser.error('--min-age and --keep must be non-negative')
    # Turn the wall-clock deadline into a monotonic one once, so clock jumps cannot stretch it.
    DEADLINE = time.monotonic() + (ARGS.deadline - time.time()) if ARGS.deadline else None
    try:
        main()
    except Exception as e:  # never fail the nightly
        say(f'ERROR {type(e).__name__}: {e}')
    sys.exit(0)
