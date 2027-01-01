"""Interoperate with lane mkdir slots. Never reclaim a foreign directory."""
from contextlib import contextmanager, suppress
import ctypes
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid
from zoneinfo import ZoneInfo

import heavy_queue
from heavy_records import LABEL
import heavy_watchdog as watchdog
import proc_identity as proc

SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
BACKUP_PROBE_TIMEOUT = 2
PRE_RESERVATION_TOKEN = 'brainlayer-pre-reservation'
PRE_RESERVATION_CHECK = f"""
import importlib.util
import brainlayer
if importlib.util.find_spec('brainlayer.backup_priority') is None:
    print({PRE_RESERVATION_TOKEN!r})
"""


class Cancelled(BaseException):  # Not Exception: a catch-all that protects reporting must never eat a cancel.
    def __init__(self, signum):
        self.signum = signum


class MissingWorkloadProof(ValueError):
    """The dead owner left no receipt identifying a workload process group."""


class RetryLater(ValueError):
    """The workload check refused for now; the same command may succeed later."""


class InspectProcesses(RetryLater):
    """An alarm needs human inspection before the next release attempt."""


def interrupted(signum, frame):
    raise Cancelled(signum)


OWNER_BYTES = 4096  # Nested jobs read this much to verify the wrapper.
LEGACY_OWNER_BYTES = 8 * 1024 * 1024  # Older writers included every escaped argument.


def write_owner(stream, record):
    lines = {}
    for key, value in record.items():
        # Keep attribution one field per line even for multiline command arguments.
        value = str(value).replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r')
        lines[key] = f'{key}={value}\n'.encode('utf-8', 'backslashreplace')
    # Only shorten display fields. Keep the identity and run budget intact.
    for key in ('cmd', 'worker', 'lane'):
        if sum(map(len, lines.values())) <= OWNER_BYTES:
            break
        if len(lines.get(key, b'')) > 1024:
            lines[key] = lines[key][:1020].decode(errors='ignore').encode() + b'...\n'
    data = b''.join(lines.values())
    if len(data) > OWNER_BYTES:
        raise ValueError('lane owner identity exceeds its size limit')
    stream.write(data.decode())


def read_owner(stream):
    record = {}
    for line in stream:
        key, separator, value = line.rstrip('\n').partition('=')
        if not separator or key in record:
            raise ValueError('malformed lane owner')
        record[key] = value
    return record


def holder_status(path):
    try:
        with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
            record, _ = owner_record(directory)
            try: held = heavy_queue.read_held(directory, HELD)
            except heavy_queue.UnreadableHold as error: held = error
        pid = int(record.get('pid', ''))
        status = heavy_queue.identity_status(pid, record.get('pid_start'))
        command = heavy_queue.release_command('heavy-run', path.name)
        if status != 'live' and isinstance(held, heavy_queue.UnreadableHold):
            return f'held, {heavy_queue.unreadable_line(held, command)}'
        if status != 'live' and held is not None:
            running = heavy_queue.still_running(held, command)
            return f"held, its last job is not fully gone: {running or 'clearing now'}"
        if status != 'live': return f'{status} owner'
        return f'pid={pid} lane={label(record.get("lane", ""))}' + (' (whole Mac)' if record.get('whole_mac') == '1' else '')
    except FileNotFoundError:
        try: path.lstat()
        except FileNotFoundError: return 'free'
        except OSError: pass
        return 'unverified owner'
    except (OSError, ValueError):
        return 'unverified owner'


def slot_budget(path):
    try:
        with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
            if heavy_queue.blocking_hold(directory, HELD):
                return None
            try:
                owner, _ = slot_owner(directory)
                seconds = heavy_queue.budget(owner.get('run_seconds'))
                if owner.get('whole_mac') == '1':
                    return heavy_queue.SharedBudget(owner['pid'], owner.get('pid_start', ''), seconds)
                return seconds
            except (OSError, ValueError):
                return heavy_queue.budget(None)
    except FileNotFoundError:
        return 0
    except OSError:
        return heavy_queue.budget(None)


GATE = '.local/bin/m4-heavy-gate'


def has_line():
    """Whether this Mac has a line. The M4's check is a script of its own. The M1's is m1_ok below, so there the installed
    heavy-run decides: a hosted Mac also calls itself an Apple M1, and must stay without a line."""
    if sys.platform != 'darwin': return False
    try: host = watchdog.lane_host()
    except ValueError: return False  # Neither of the two Macs.
    except subprocess.SubprocessError as error: raise OSError(f'cannot read which Mac this is: {error}') from error
    return (Path.home() / (GATE if host == 'm4' else 'Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-run')).exists()


def wait_for_gate(notice, poll, deadline):
    """Until the line's own check and its pause let a job start. Returns what still holds it back at the deadline."""
    slot, next_notice = LaneSlot('heavy-suite', [], notice), 0
    while not slot.pressure_ok(Path.home() / GATE, deadline):
        now = time.monotonic()
        if now >= deadline: return slot.pressure_detail
        if now >= next_notice:
            notice(f'WAIT check of the heavy line: {slot.pressure_detail}')
            next_notice = now + 30
        time.sleep(min(poll, deadline - now))


def slot_paths(home, host):
    primary = home / f'.{host}-heavy.lock'
    return (primary, home / '.m4-heavy-2.lock') if host == 'm4' else (primary,)


def publish_claim(staged, path):
    """Publish owner and provisional hold together. Plain rename could replace an empty foreign slot."""
    libc = ctypes.CDLL(None, use_errno=True)
    source, target = os.fsencode(staged), os.fsencode(path)
    if os.uname().sysname == 'Darwin':
        result = libc.renamex_np(source, target, 4)  # RENAME_EXCL
    else:  # Two-slot fixtures on Linux. Real non-Mac hosts use only one slot.
        result = libc.renameat2(-100, source, -100, target, 1)  # AT_FDCWD, RENAME_NOREPLACE
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def regular_read(directory, name, limit, *, since=None, own=False):
    with heavy_queue.open_fd(name, os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (own and info.st_uid != os.geteuid()):
            raise ValueError(f'{name} is not a regular file')
        if info.st_size > limit or (since is not None and info.st_mtime < since):
            raise ValueError('file is oversized or predates the owner')
        data = os.pread(fd, info.st_size + 1, 0)
        if len(data) != info.st_size:
            raise ValueError(f'{name} changed size while reading')
        return data


def owner_record(directory):
    data = regular_read(directory, 'owner', LEGACY_OWNER_BYTES)
    owner = read_owner(io.StringIO(data.decode()))
    if len(data) > OWNER_BYTES:
        fields = ['lane', 'worker', 'start', 'pid', 'token', 'cmd', 'pid_start']
        identity_bytes = len(data) - sum(len(owner.get(k, '').encode()) for k in ('lane', 'worker', 'cmd'))
        if (list(owner) not in (fields, fields + ['run_seconds']) or not data.endswith(b'\n')
                or identity_bytes > OWNER_BYTES):
            raise ValueError('unrecognized oversized lane owner')
    return owner, data


def slot_owner(directory):
    try:
        owner, data = owner_record(directory)
    except FileNotFoundError as error:
        raise ValueError('unknown owner (missing owner file)') from error
    if not re.fullmatch(r'[a-f0-9]{32}', owner.get('token', '')):
        raise ValueError('unknown owner (missing or invalid ownership token)')
    if not re.fullmatch(r'[0-9]{1,10}', owner.get('pid', '')):
        raise ValueError('unknown owner (missing or invalid PID)')
    return owner, data


HELD, HELD_NEW = 'held', 'held.new'  # Beside `owner`: what a job that did not end cleanly left running.
# Without a readable one, only the run receipt can free the dead slot.


def receipt_birth(value):
    if isinstance(value, list) and len(value) == 2:
        first, second = value
        if sys.platform == 'linux' and isinstance(first, str):
            first = bytes.fromhex(first)
        if (sys.platform == 'darwin' and type(first) is int or
                sys.platform == 'linux' and isinstance(first, bytes)) and type(second) is int:
            token = proc.birth_token((first, second))
            if re.fullmatch(heavy_queue.START_TOKEN, token):
                return first, second
    raise ValueError('invalid run receipt birth identity')


def matching_receipt(home, name, owner):
    path = home / '.local/state/golems/runs'
    started = datetime.fromisoformat(owner.get('start', ''))
    if started.tzinfo is None:
        raise ValueError('owner start time is missing its timezone')
    earliest = started.timestamp() - 5
    matches = []
    skipped = 0
    skipped_names = []
    try:
        with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
            for file in os.listdir(directory):
                if not re.fullmatch(r'[a-f0-9]{32}\.json', file):
                    continue  # Cleanup and nested diagnostics are separate from the active receipt.
                try:
                    record = json.loads(regular_read(directory, file, 8 * 1024 * 1024, since=earliest))
                    if not isinstance(record, dict) or record.get('suite_id') != file[:-5]:
                        raise ValueError('invalid suite identity')
                    paired = (name == '.m4-heavy-2.lock' and owner.get('whole_mac') == '1'
                              and record.get('whole_mac') is True and record.get('slot') == '.m4-heavy.lock')
                    if record.get('wrapper_pid') == int(owner['pid']) and (record.get('slot') == name or paired):
                        if proc.birth_token(receipt_birth(record.get('wrapper_birth'))) == owner['pid_start']:
                            matches.append(dict(record, slot=name))  # Release hints must name the slot being checked.
                except (OSError, ValueError, TypeError, RecursionError):
                    skipped += 1
                    if len(skipped_names) < 5:
                        skipped_names.append(file)
    except FileNotFoundError:
        pass
    if not matches:
        details = f': {", ".join(skipped_names)}' if skipped_names else ''
        raise MissingWorkloadProof(f'no matching run receipt ({skipped} skipped{details})')
    if len(matches) > 1:
        raise ValueError('multiple matching run receipts')
    receipt = matches[0]
    pgid = receipt.get('pgid')
    if pgid is None:
        raise MissingWorkloadProof('run receipt has no workload process group')
    if type(pgid) is not int or pgid <= 1 or receipt.get('leader_pid') != pgid:
        raise ValueError('invalid workload process group or leader in run receipt')
    return receipt, receipt_birth(receipt.get('leader_birth'))


def verify_dead_workload(home, name, owner, ignore=(), stamp='', *, alarm=False):
    """Refuse unless the owner's workload has exited.

    A held slot says itself which processes that means; any other dead slot needs its run receipt.

    RetryLater: a process is live or cannot be verified now, so waiting can help.
    Any other ValueError or OSError: the owner or receipt record itself is wrong,
    and waiting cannot change it."""
    pid, start = int(owner['pid']), owner.get('pid_start')
    if not 0 < pid <= 2**31 - 1 or not re.fullmatch(heavy_queue.START_TOKEN, start or ''):
        raise ValueError('owner has an invalid PID or process birth token')
    wrapper = heavy_queue.identity_status(pid, start)
    if wrapper != 'stale':
        raise RetryLater(f'wrapper identity is {wrapper}')
    with heavy_queue.open_fd(home / name, os.O_RDONLY | os.O_DIRECTORY) as directory:
        try: held = heavy_queue.read_held(directory, HELD)
        except heavy_queue.UnreadableHold as error:
            if stamp:
                raise RetryLater('slot now has an unreadable hold') from error
            if error.damaged: return  # Nothing in it can be checked: the person who runs the release gives it up.
            raise RetryLater(str(error)) from error
    if held is not None:
        if stamp:
            raise RetryLater('slot now has a hold')
        running = heavy_queue.still_running(held, heavy_queue.release_command('heavy-run', name), ignore)
        if running:
            raise RetryLater(f'its job is not fully gone: {running}')
        return
    receipt, birth = matching_receipt(home, name, owner)
    try:
        workload_exited(receipt, birth, owner['start'], ignore, stamp, alarm=alarm)
    except (OSError, proc.ProcIdentityUnavailable) as error:
        raise RetryLater(f'cannot verify workload processes: {error}') from error


def process_description(pid, parent, started, reason):
    # Request only the short executable name and start time, never arguments.
    try:
        row = subprocess.check_output(
            ['/bin/ps', '-p', str(pid), '-o', 'lstart=', '-o', 'ucomm='],
            env={'LC_ALL': 'C'}, stderr=subprocess.DEVNULL, timeout=2,
            text=True, errors='replace').strip()
        *date, name = row.split(None, 5)
        if len(date) != 5:
            raise ValueError
        when = ' '.join(date)
    except (OSError, subprocess.SubprocessError, ValueError):
        name, when = 'unknown', proc.birth_token(started)
    return f'pid {pid}, {reason}, ucomm={ascii(name)}, ppid={parent}, start={when}'


def workload_exited(receipt, birth, job_start, ignore=(), stamp='', *, alarm=False):
    pgid = receipt['pgid']
    leader = heavy_queue.process_identity_status(pgid, proc.birth_token(birth))
    if leader not in ('gone', 'reused'):
        raise RetryLater(f'workload leader is {leader}')

    # SID and PGID were both set to the trampoline PID by start_new_session.
    # Check the whole session, including processes that started their own group.
    snapshot = proc.children_snapshot()
    unreadable = {}
    for pid in sorted(set(snapshot) | set(snapshot.unavailable)):
        # The kernel cannot reuse a PID while its old group or session still exists.
        if leader == 'gone':
            try:
                sid = os.getsid(pid)
                group = os.getpgid(pid)
            except ProcessLookupError:
                continue
            if sid == pgid or group == pgid:
                raise RetryLater(f'live workload process group or session (pid {pid})')
        if pid in snapshot.unavailable:
            if snapshot.unavailable[pid].reason == 'gone':
                continue
            raise RetryLater(f'cannot verify process identity (pid {pid})')
        parent, _, started, uid, _ = snapshot[pid]
        if uid != os.geteuid() or started < birth:
            continue
        marker = proc.owned(pid, b'GOLEMS_HEAVY_SUITE_ID', receipt['suite_id'].encode())
        if marker is True:
            raise RetryLater(f'live workload marker (pid {pid})')
        if isinstance(marker, proc.Unknown) and marker.reason not in ('hidden', 'permission', 'other-uid'):
            if marker.reason == 'changed':
                raise RetryLater(f'cannot verify workload marker (pid {pid}, changed)')
            unreadable[pid] = (parent, started, marker.reason)
    if leader == 'gone':
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            pass
        else:
            raise RetryLater('workload process group is live')
    if not unreadable:
        if ignore:
            raise RetryLater('no unreadable workload markers remain. Run again without --ignore-pids')
        return

    # Bind the pasted command to this run and these exact process births across invocations.
    births = [(pid, proc.birth_token(start)) for pid, (_, start, _) in unreadable.items()]
    expected = hashlib.sha256(json.dumps([receipt['suite_id'], births]).encode()).hexdigest()
    approved = set(ignore) == unreadable.keys() and stamp == expected
    if not approved:
        details = '; '.join(process_description(pid, parent, start, reason)
                            for pid, (parent, start, reason) in unreadable.items())
    for pid, token in births:
        if proc.start_token(pid) != token:
            raise RetryLater(f'cannot verify process identity (pid {pid}, changed)')
    if not approved:
        if alarm:
            raise InspectProcesses(f'cannot verify workload marker ({details})')
        command = heavy_queue.release_command('heavy-run', receipt['slot'])
        raise RetryLater(f'cannot verify workload marker (job start={job_start}; {details}). '
                         'Inspect each process in your own terminal with ps -o command= -p <pid>. '
                         f'{heavy_queue.way_out(command, unreadable)}@{expected}')


def retry_hint(name):
    return f'try again later: heavy-run --release-dead {name}'


def write_synced(fd, text):
    with os.fdopen(os.dup(fd), 'a') as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def append_regular(path, text, *, create=False):
    flags = os.O_NONBLOCK | (os.O_WRONLY | os.O_CREAT if create else os.O_RDWR)
    with heavy_queue.open_fd(path, flags | os.O_APPEND) as fd:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('destination is not a regular file')
        write_synced(fd, text)


@contextmanager
def alarm_owner(path, token):
    """Check the swept owner at delivery and exclude free_dead during the write."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        yield False
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            current = os.path.samestat(path.lstat(), os.fstat(fd)) and slot_owner(fd)[0]['token'] == token
        except (FileNotFoundError, BlockingIOError):
            current = False
        yield current
    finally:
        os.close(fd)


def post_alarm(inbox, text, alarm_id, state, token, path):
    """Post one owner's alarm at most once, even across an inbox rotation.

    The owner's dead-* directory lock and the inbox flock are both held from the
    .sent check through creating .sent. That check is the one that counts: a
    waiter that found the alarm due earlier may find it posted by now."""
    first = 'dead-' + token
    try:
        entry = os.open(first, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=state)
    except FileNotFoundError:
        return  # The owner left its slot and its records were removed: nothing to report.
    try:
        fcntl.flock(entry, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with heavy_queue.open_fd(inbox, os.O_RDWR | os.O_NONBLOCK | os.O_APPEND) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError('destination is not a regular file')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                os.stat(first + '.sent', dir_fd=state, follow_symlinks=False)
                return
            except FileNotFoundError:
                pass
            with os.fdopen(os.dup(fd), 'rb') as stream:
                posted = any(alarm_id == line.strip() for line in stream)
            if not posted:  # A waiter killed before marking .sent left its line here.
                with alarm_owner(path, token) as current:
                    if not current: return
                    write_synced(fd, text)
            with heavy_queue.open_fd(first + '.sent', os.O_WRONLY | os.O_CREAT | os.O_EXCL, dir_fd=state):
                pass
    finally:
        os.close(entry)


def free_dead(path, host, notice, ignore=(), stamp=''):
    """Free a slot whose job is proven gone. Raises RetryLater or ValueError and leaves it alone otherwise."""
    home, name = path.parent, path.name
    with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
        owner, _ = slot_owner(directory)
        # Claim the inode. Once rename lets mkdir take a new slot, no cleanup
        # touches that pathname again. A second release holding an old fd
        # must also prove the name still refers to its claimed inode.
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RetryLater(f'another release is claiming this slot ({error})') from error
        confirmed, data = slot_owner(directory)
        if confirmed != owner or not os.path.samestat(path.lstat(), os.fstat(directory)):
            raise ValueError('slot owner changed during claim')
        verify_dead_workload(home, name, confirmed, ignore, stamp)
        files = os.listdir(directory)
        if not {'owner'} <= set(files) <= {'owner', HELD, HELD_NEW}:
            raise ValueError('slot contains unexpected files')
        ignored = f' ignored pids: {",".join(map(str, sorted(ignore)))}' if ignore else ''
        append_regular(home / f'.{host}-heavy.log',
                       f'RELEASE DEAD SLOT {name}{ignored}\n{data.decode()}', create=True)
        if slot_owner(directory)[0] != confirmed or not os.path.samestat(path.lstat(), os.fstat(directory)):
            raise ValueError('slot owner changed before release')
        retired = path.with_name(f'{path.name}.released-{uuid.uuid4().hex}')
        path.rename(retired)
        # A kill after rename can leave the retired directory behind, but
        # it cannot leave the live slot name occupied without an owner.
        try:
            for file in files: os.unlink(file, dir_fd=directory)
            retired.rmdir()
        except OSError as error:
            notice(f'WARNING could not clean up retired dead slot: {error}')
    notice(f'released dead slot {name}')


def release_dead(name, notice, ignore=(), stamp=''):
    try:
        home, host = Path.home(), watchdog.lane_host()
        path = next((p for p in slot_paths(home, host) if p.name == name), None)
        if path is None:
            raise ValueError('expected a local slot name, without a path')
        free_dead(path, host, notice, ignore, stamp)
        return 0
    except RetryLater as error:
        notice(f'release refused: {error}; {retry_hint(name)}')
        return 75
    except (OSError, ValueError, proc.ProcIdentityUnavailable, subprocess.SubprocessError) as error:
        notice(f'release refused: {error}')
        return 75


INBOX_SETTING = '.config/heavy-run/inbox'
DEAD_ENTRY = re.compile(r'dead-([a-f0-9]{32})(\.sent)?')


def configured_inbox(home):
    override = os.environ.get('GOLEMS_HEAVY_INBOX')
    if override:
        return Path(override)
    try:
        lines = regular_read(None, home / INBOX_SETTING, 4096).decode().splitlines()
    except FileNotFoundError:
        return None
    if len(lines) != 1 or not Path(lines[0]).is_absolute():
        raise ValueError(f'~/{INBOX_SETTING} must contain one absolute file path')
    return Path(lines[0])


def alarm_due(owner, state):
    """Under the queue lock: record first observation; True once an alarm is due."""
    first = 'dead-' + owner['token']
    try:
        os.stat(first + '.sent', dir_fd=state, follow_symlinks=False)
        return False
    except FileNotFoundError:
        pass
    try:
        observed = os.stat(first, dir_fd=state, follow_symlinks=False).st_mtime
    except FileNotFoundError:
        # Creation records first observation in one operation, even if the
        # waiter dies before it can write or flush any state.
        os.mkdir(first, mode=0o700, dir_fd=state)
        return False
    return time.time() - observed > 3600


def forget_released(state, held, notice):
    """Under the queue lock: drop dead-* entries of owners that hold no slot now."""
    for name in os.listdir(state):
        match = DEAD_ENTRY.fullmatch(name)
        if match is None or match[1] in held:
            continue
        try:
            if match[2]:
                os.unlink(name, dir_fd=state)
            else:
                os.rmdir(name, dir_fd=state)
        except FileNotFoundError:
            pass
        except OSError as error:
            notice(f'WARNING could not remove dead-slot state {name}: {error}')


def alarm_dead(path, owner, state, notice):
    """After the queue lock: post one alarm to the inbox, then mark it sent."""
    now = time.time()
    try:
        # A cheap early skip before the process snapshot; post_alarm checks again under its locks.
        os.stat('dead-' + owner['token'] + '.sent', dir_fd=state, follow_symlinks=False)
        return
    except FileNotFoundError:
        pass
    command = f'heavy-run --release-dead {path.name}'
    try:
        verify_dead_workload(path.parent, path.name, owner, alarm=True)
    except InspectProcesses as error:
        command = f'{error}. A person should inspect these processes, then run: {command}'
    except RetryLater as error:
        command = f'not releasable now ({error}); {retry_hint(path.name)}'
    except (OSError, ValueError, proc.ProcIdentityUnavailable) as error:
        command = (f'unavailable ({error}); ask the golems lead: '
                   'no automatic release is possible for this slot')
    stamp = datetime.fromtimestamp(now, ZoneInfo('Asia/Jerusalem')).strftime('%H:%M IST %a %d %b')
    alarm_id = f'<!-- heavy-run alarm {hashlib.sha256(owner["token"].encode()).hexdigest()} -->'
    fields = [f'{key}: {owner.get(key, "unknown")}' for key in ('lane', 'worker', 'start', 'pid')]
    message = '\n'.join(['', f'### heavy-run -> @orc @skills-lead - {stamp} - DEAD SLOT: {path.name}',
                         *fields, f'release: {command}', ''])
    try:
        inbox = configured_inbox(path.parent)
        if inbox is None:
            raise ValueError('no inbox configured')
        post_alarm(inbox, message + alarm_id + '\n', alarm_id.encode(), state, owner['token'], path)
    except (OSError, ValueError) as error:
        with alarm_owner(path, owner['token']) as current:
            if current:
                notice(f'WARNING dead-slot alarm unavailable for inbox delivery: {error}\n'
                       f'Set GOLEMS_HEAVY_INBOX or put one absolute path in ~/{INBOX_SETTING}.'
                       + message)


def keg_python():
    # Discover the native Apple Silicon prefix without executing Homebrew or
    # trusting the caller's PATH. Resolve the keg, keeping its venv entry point.
    brew = shutil.which('brew', path='/opt/homebrew/bin')
    if brew is None:
        raise FileNotFoundError('native Homebrew unavailable')
    keg = (Path(brew).parent.parent / 'opt/brainlayer').resolve(strict=True)
    return keg / 'libexec/venv/bin/python'


def primary_withhold_reason(deadline, home):
    """Return a WAIT detail, or None if the primary may be used."""
    probe_deadline = min(deadline, time.monotonic() + BACKUP_PROBE_TIMEOUT)

    def invoke(args, stdout=subprocess.DEVNULL):
        remaining = probe_deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(args, BACKUP_PROBE_TIMEOUT)
        return subprocess.run([str(python), '-I', *args], timeout=remaining,
                              env={'HOME': str(home), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'},
                              stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL)

    try:
        python = keg_python()
        result = invoke(['-m', 'brainlayer.backup_priority', '--check'])
        if result.returncode == 0:
            return None
        if result.returncode == 75:
            return 'primary reserved (backup)'
        if result.returncode == 2:
            return 'primary withheld: probe unverifiable'
        if result.returncode == 1:
            # A generic failure carries no admission evidence. Ask the same keg
            # independently whether BrainLayer imports and the module is absent.
            legacy = invoke(['-c', PRE_RESERVATION_CHECK], stdout=subprocess.PIPE)
            if legacy.returncode == 0 and legacy.stdout == (PRE_RESERVATION_TOKEN + '\n').encode():
                return None
        return f'primary withheld: probe failed rc={result.returncode}'
    except subprocess.TimeoutExpired:
        return 'primary withheld: probe timeout'
    except (OSError, RuntimeError):
        return 'primary withheld: probe unverifiable'


def set_quiet(value, why, lane):
    if sys.platform != 'darwin':
        raise ValueError('quiet windows require an M1 or M4 Mac')
    path = Path.home() / f'.{watchdog.lane_host()}-heavy.quiet'
    if value is None:
        path.unlink(missing_ok=True)
        return 'quiet window ended'
    now = datetime.now(timezone.utc)
    if re.fullmatch(r'[0-9]{1,3}', value):
        end = now + timedelta(minutes=int(value))
    elif re.fullmatch(r'[0-9]{2}:[0-9]{2}', value):
        hour, minute = map(int, value.split(':'))
        local = now.astimezone().replace(tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0)
        if local.astimezone(timezone.utc) <= now:
            local += timedelta(days=1)
        end = local.astimezone(timezone.utc)
    else:
        raise ValueError('expected local HH:MM or minutes')
    if not now < end <= now + timedelta(hours=4):
        raise ValueError('quiet window must end within the next 4 hours')
    who = lane if lane != 'heavy-suite' else os.getenv('GOLEMS_HEAVY_WORKER') or 'heavy-run'
    data = json.dumps({'from': now.isoformat(), 'until': end.isoformat(), 'who': who, 'why': why})
    if not why.strip() or not who.strip() or len(data) > 4096:
        raise ValueError('provide a short lane and reason')
    temp = path.with_suffix(f'.{uuid.uuid4().hex}')
    try:
        with temp.open('x') as stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return f'quiet until {end.astimezone():%H:%M} for {who}: {why}'


def label(value):
    return value if LABEL.fullmatch(value) else 'other'


def line_snapshot(deadline, probe):
    home, slots, waiters = Path.home(), [], []
    paths = slot_paths(home, probe.host)
    now = time.time()
    for path in paths:
        row = dict(state='occupied', lane='lane not known', minutes=None, limit_seconds=None)
        slots.append(row)
        try:
            path.lstat()
        except FileNotFoundError:
            row.clear()
            row.update(state='free')
            continue
        with suppress(OSError, ValueError, KeyError, OverflowError):
            with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
                owner = read_owner(io.StringIO(regular_read(directory, 'owner', OWNER_BYTES, own=True).decode()))
            row.update(lane=label(owner['lane']))
            if owner.get('whole_mac') == '1': row['whole_mac'] = True
            started = datetime.fromisoformat(owner['start']).timestamp()
            row.update(minutes=max(0, int((now-started)/60)))
            limit = float(owner['run_seconds'])
            if 0 < limit < float('inf'):
                row.update(limit_seconds=limit)
    with suppress(FileNotFoundError):
        with heavy_queue.open_fd(paths[0].with_suffix('.queue'), os.O_RDONLY | os.O_DIRECTORY) as directory:
            barrier = None
            for name, _, pid, birth in heavy_queue.Queue(directory, None).tickets():
                lane, minutes = 'lane not known', None
                with suppress(OSError, ValueError):
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid():
                        minutes = max(0, int((now-info.st_mtime)/60))
                        data = regular_read(directory, Path(name).with_suffix('.lane'), 129, own=True)
                        if data.endswith(b'\n'):
                            lane = label(data[:-1].decode())
                row = dict(place=len(waiters)+1, lane=lane, minutes=minutes,
                           status=heavy_queue.identity_status(pid, birth))
                if heavy_queue.whole_ticket(directory, name): row['whole_mac'] = True
                if row['status'] != 'stale':
                    if barrier is not None: row['behind_whole_mac'] = barrier
                    elif row.get('whole_mac'): barrier = row['place']
                waiters.append(row)
    withheld = None
    if probe.host == 'm4' and slots[0]['state'] == 'free':
        withheld = primary_withhold_reason(deadline, home)
        if withheld:
            slots[0].update(state='withheld', reason=withheld)
    reason = 'Nobody waits.'
    if waiters:
        head = next((w for w in waiters if w['status'] != 'stale'), None)
        if not probe.pressure_ok(home/'.local/bin/m4-heavy-gate', deadline, view=True):
            reason = probe.pressure_detail if probe.pressure_detail.startswith('quiet until ') else 'Pressure gate closed.'
        elif head is None:
            reason = 'No waiter is still alive.'
        elif head.get('whole_mac'):
            reason = f"Whole Mac ticket #{head['place']} needs all slots. "
            if withheld: reason += withheld
            elif all(s['state'] == 'free' for s in slots): reason += 'All are free for its next check.'
            else: reason += 'Later tickets wait for it.'
        elif any(s['state'] == 'free' for s in slots):
            reason = 'A slot is free, the first waiter starts at its next look.'
        else:
            reason = withheld or 'All slots are occupied.'
    return dict(slots=slots, waiters=waiters, reason=reason)


def show_line(as_json):
    class Expired(Exception):
        pass
    def expire(*_):
        raise Expired
    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, 4.5)
    try:
        deadline = time.monotonic()+4
        probe = LaneSlot('', [], lambda _: None)
        if probe.host == 'm1' and sys.platform == 'darwin':
            # The first poll may need two seconds each for swap and CPU.
            deadline += 2
            signal.setitimer(signal.ITIMER_REAL, max(.001, deadline+.5-time.monotonic()))
        report = line_snapshot(deadline, probe)
    except (Expired, OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({'error': 'Line unavailable.'}) if as_json else 'Line unavailable.')
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    if as_json:
        print(json.dumps(report))
    else:
        for row in report['slots'] + report['waiters']:
            if row.get('whole_mac'): row['lane'] += ' (whole Mac)'
        for i, row in enumerate(report['slots'], 1):
            print(f'Slot {i}', row.get('reason', 'free') if row['state'] != 'occupied' else
                  '{lane}, {minutes} min, limit {limit_seconds} s'.format(**row))
        for row in report['waiters']:
            behind = row.get('behind_whole_mac')
            print("#{place} {lane}, waiting {minutes} min, {status}".format(**row)
                  + (f', behind whole Mac ticket #{behind}' if behind else ''))
        print(report['reason'])


LINE_WAIT = ('Waited for the heavy line of this machine; heavy-run --line shows who is in it. '
             'What waited did not start, so no test of it failed: start it again later.')


def sample_cpu_idle(deadline):
    """Return the two-second idle percentage, or None if the wait expired."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        output = subprocess.check_output(
            ['/usr/sbin/iostat', '-n', '0', '-w', '2', '-c', '2'],
            text=True, timeout=min(5, remaining))
    except subprocess.TimeoutExpired:
        if time.monotonic() >= deadline:
            return None
        raise
    if time.monotonic() >= deadline:
        return None
    rows = [line.split() for line in output.strip().splitlines()]
    if (len(rows) != 4 or rows[0] != ['cpu', 'load', 'average']
            or rows[1] != ['us', 'sy', 'id', '1m', '5m', '15m']):
        raise ValueError('expected two iostat CPU readings')
    for row in rows[2:]:
        if len(row) != 6 or not all(re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', field) for field in row):
            raise ValueError('invalid iostat row')
        cpu = list(map(float, row[:3]))
        if max(cpu) > 100 or not 99 <= sum(cpu) <= 101:
            raise ValueError('invalid iostat CPU percentages')
    # The first reading averages everything since boot.
    return float(rows[3][2])


class LaneSlot:
    def __init__(self, lane, command, notice, *, host=None):
        self.lane, self.command, self.notice = lane, command, notice
        self.path = self.fd = self.identity = self.owner_identity = None
        self.record_written = False
        self.peer = None
        self.provisional = False
        self.plan = None
        self.left = None
        self.token = uuid.uuid4().hex
        self.pid_start = None
        self.host = host or watchdog.lane_host()
        self.log = Path.home() / f'.{self.host}-heavy.log'
        self.queued_at = None
        self.wait_expired = False
        self.quiet_warning = self.swap_sample = self.failed_since = None
        self.retry_at = 0
        self.failure = None
        self.fail_open = False
        self.pressure_detail = 'pressure gate did not open'

    def log_event(self, event):
        line = f'{self.lane} {event} {time.strftime("%H:%M")} pid={os.getpid()} slot={self.path.name}'
        self.log_message(line)

    def log_message(self, line):
        line = line.replace('\n', '\\n').replace('\r', '\\r')
        try:
            with self.log.open('a') as stream: stream.write(line + '\n')
        except OSError as error:
            self.notice(f'WARNING lane log unavailable: {error}')
        self.notice(line)

    def acquire(self, poll, deadline):
        home = Path.home()
        paths = slot_paths(home, self.host)
        primary = paths[0]
        gate = home/'.local/bin/m4-heavy-gate'
        next_notice = 0
        if not (self.host == 'm1' and sys.platform == 'darwin') and (self.host != 'm4' or not gate.exists()):
            self.log_message(f'{self.lane} pressure gate missing on this host; relying on lane slot alone {time.strftime("%H:%M")} pid={os.getpid()} host={self.host}')
        if self.plan:
            self.plan.lane = label(self.lane)
            self.plan.holders = lambda: [slot_budget(path) for path in paths]
        with heavy_queue.waiting(paths[0].with_suffix('.queue'), poll, deadline, self.plan, LINE_WAIT) as queue:
            self.queued_at = time.time()
            self.pid_start = queue.pid_start
            if self.plan:
                if self.plan.whole_mac and len(paths) > 1:
                    self.peer = LaneSlot(self.lane, self.command, self.notice, host=self.host)
                    self.peer.plan, self.peer.pid_start = self.plan, self.pid_start
                deadline = self.plan.joined(queue, deadline, f" lane-slots={self.host}")
            while True:
                now = time.monotonic()
                reason = 'slot'
                detail = 'waiting for the FIFO guard'
                due = []
                if self.pressure_ok(gate, deadline):
                    with queue.locked(deadline=deadline) as locked:
                        if locked:
                            if now >= next_notice:
                                try:
                                    due = self.sweep(paths, queue.directory)
                                except Cancelled:
                                    raise
                                except Exception as error:
                                    self.notice(f'WARNING dead-slot sweep unavailable: {error}')
                            blocker = queue.blocking_ticket()
                            if blocker is not None:
                                detail = str(blocker)
                                if heavy_queue.whole_ticket(queue.directory, blocker.name):
                                    detail += ' (whole Mac, needs all slots)'
                            else:
                                detail = None
                                withheld = None
                                for path in paths[:1] if self.peer else paths:
                                    check_primary = self.host == 'm4' and path == primary
                                    if check_primary:
                                        withheld = primary_withhold_reason(deadline, home)
                                        if withheld is not None:
                                            continue
                                    if not self.try_take(path):
                                        continue
                                    if self.peer and not self.peer.try_take(paths[1]):
                                        self.release()
                                        break
                                    if check_primary:
                                        withheld = primary_withhold_reason(deadline, home)
                                        if withheld is not None:
                                            self.release()
                                            break
                                    # The gate or primary probe may have taken seconds.
                                    quiet = self.quiet_reason()
                                    if quiet:
                                        self.release()
                                        reason, detail = 'load', quiet
                                        break
                                    if self.peer and time.monotonic() >= deadline:
                                        self.release()
                                        detail = 'wait expired while claiming all slots'
                                        break
                                    queue.leave()
                                    break
                                if self.path is None and detail is None:
                                    holders = [f'{path.name}: {holder_status(path)}' for path in paths]
                                    detail = '; '.join([withheld, *holders] if withheld else holders)
                                    if self.peer: detail = 'whole Mac needs all slots: ' + detail
                    # A slow inbox must not hold the queue lock that every waiter needs.
                    self.deliver(due, queue.directory)
                    if self.path is not None:
                        self.log_event('took')
                        if self.peer: self.peer.log_event('took')
                        return self.path.name
                else:
                    detail = self.pressure_detail
                    reason = 'load'
                now = time.monotonic()
                if now >= next_notice:
                    self.notice(f'WAIT {detail}')
                    next_notice = now + 30
                if now >= deadline:
                    context = self.plan.expiry(queue, reason) if self.plan else ''
                    self.wait_expired = True
                    raise heavy_queue.WaitExpired(f'lane slot/pressure wait timed out; refusing START ({detail}) {context} {LINE_WAIT}')
                delay = min(poll, deadline-now)
                if now < self.retry_at:
                    delay = min(delay, self.retry_at-now)
                time.sleep(delay)

    def sweep(self, paths, state):
        """Under the queue lock: return the (path, owner) alarms due for delivery."""
        due, held, complete = [], set(), True
        for path in paths:
            try:
                try:
                    with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
                        owner, _ = slot_owner(directory)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError) as error:
                    complete = False  # An unreadable owner may still own dead-* entries.
                    self.notice(f'{path.name}: unknown owner ({error})')
                    continue
                held.add(owner['token'])
                if heavy_queue.identity_status(int(owner['pid']), owner.get('pid_start')) == 'stale':
                    if alarm_due(owner, state):
                        due.append((path, owner))
            except Cancelled:
                raise
            except Exception as error:
                complete = False
                self.notice(f'WARNING dead-slot alarm unavailable for {path.name}: {error}')
        if complete:
            try:
                forget_released(state, held, self.notice)
            except OSError as error:
                self.notice(f'WARNING dead-slot state cleanup unavailable: {error}')
        return due

    def deliver(self, due, state):
        for path, owner in due:
            if path == self.path or self.peer and path == self.peer.path:
                continue  # We reclaimed this slot after the sweep.
            try:
                alarm_dead(path, owner, state, self.notice)
            except Cancelled:
                raise
            except Exception as error:
                self.notice(f'WARNING dead-slot alarm unavailable for {path.name}: {error}')

    def quiet_reason(self, *, view=False):
        if sys.platform != 'darwin' or self.host not in ('m1', 'm4'):
            return None
        try:
            data = json.loads(regular_read(None, Path.home()/f'.{self.host}-heavy.quiet', 4096, own=view))
            start, end = (datetime.fromisoformat(data[key].replace('Z', '+00:00')) for key in ('from', 'until'))
            who, why = (' '.join(data[key].split()) for key in ('who', 'why'))
            if not who or not why or start.utcoffset() != timedelta(0) or end.utcoffset() != timedelta(0) or end <= start:
                raise ValueError('invalid fields')
            now = datetime.now(timezone.utc)
            if end - start > timedelta(hours=4):
                warning = 'longer than 4 hours'
            elif end <= now:
                warning = 'expired'
            elif start <= now:
                # Don't average a new burst over the quiet interval.
                self.swap_sample = None
                if view:
                    who = label(who)
                    if not re.fullmatch(r'[A-Za-z0-9_.: -]{1,256}', why):
                        why = 'reason not known'
                return f'quiet until {end.astimezone():%H:%M} for {who}: {why}'
            else:
                return None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            warning = 'unreadable or invalid'
        if warning != self.quiet_warning:
            self.notice(f'ignoring quiet window: {warning}')
            self.quiet_warning = warning

    def m1_ok(self, deadline):
        def read(*command):
            return subprocess.check_output(list(command), text=True, timeout=max(.001, min(5, deadline-time.monotonic())))

        def sample():
            match = re.search(r'^Swapouts:\s*([0-9]+)\.?\s*$', read('/usr/bin/vm_stat'), re.M)
            if not match:
                raise ValueError('missing Swapouts in vm_stat')
            return time.monotonic(), int(match[1])

        if time.monotonic() < self.retry_at:
            self.pressure_detail = self.failure
            return self.fail_open
        try:
            if self.swap_sample is None:
                self.swap_sample = sample()
                time.sleep(min(2, max(0, deadline-time.monotonic())))
                # The sample interval itself can exhaust a short wait. Don't
                # diagnose a broken probe then. Leave failure recovery alone.
                if self.failed_since is None and time.monotonic() >= deadline:
                    self.pressure_detail = 'wait expired during pressure reading'
                    return False
            before, pages = self.swap_sample
            self.swap_sample = after, current = sample()
            elapsed, delta = after-before, current-pages
            level = int(read('/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'))
            load = os.getloadavg()[0]
            if delta < 0 or elapsed <= 0 or not 0 <= load < float('inf'):
                raise ValueError('invalid swap interval or load')
            idle = None
            swapping = delta*30 >= 1000*elapsed
            if level == 1 and not swapping and 20 <= load < 60:
                idle = sample_cpu_idle(deadline)
                if idle is None:
                    self.pressure_detail = 'wait expired during pressure reading'
                    return False
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            now = time.monotonic()
            if self.failed_since is None:
                self.failed_since = now
            self.failure = self.pressure_detail = f'reading failed: {error}'
            self.retry_at = now+60
            if not self.fail_open and now-self.failed_since >= 600:
                self.fail_open = True
                self.notice(f'WARNING {self.pressure_detail} for 10 minutes, relying on slot alone')
            return self.fail_open
        self.failed_since = None
        self.fail_open = False
        if level != 1:
            self.pressure_detail = f'memory pressure level {level} (1 = normal)'
        elif load >= 60:
            self.pressure_detail = f'load {load:.1f} (limit 60)'
        elif swapping:
            self.pressure_detail = f'{delta} swapouts in {elapsed:.1f}s (limit 1000 per 30s)'
        elif idle is not None and idle < 50:
            self.pressure_detail = f'load {load:.1f} (limit 20) with {idle:g}% idle (needs 50%)'
        else:
            if time.monotonic() >= deadline:
                self.pressure_detail = 'wait expired during pressure reading'
                return False
            return True
        return False

    def pressure_ok(self, gate, deadline, *, view=False):
        quiet = self.quiet_reason(view=view)
        if quiet:
            self.pressure_detail = quiet
            return False
        if self.host == 'm1' and sys.platform == 'darwin':
            return self.m1_ok(deadline)
        self.pressure_detail = 'pressure gate did not open'
        if self.host != 'm4' or not gate.exists():
            return True
        try:
            return subprocess.run([str(gate), '--quiet'],
                                  **({'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL} if view else {}),
                                  timeout=max(.001, deadline-time.monotonic())).returncode == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            self.notice(f'WAIT pressure gate unavailable: {error}')
            return False

    def clear_held(self, path):
        """Under the queue lock: free a held slot whose job is gone by now. A dead slot without a hold (its wrapper
        was killed) stays for `--release-dead`: nobody looked at what that job left."""
        try:
            with heavy_queue.open_fd(path, os.O_RDONLY | os.O_DIRECTORY) as directory:
                if heavy_queue.read_held(directory, HELD) is None:
                    return False
            free_dead(path, self.host, self.notice)
            return True
        except (OSError, ValueError, proc.ProcIdentityUnavailable):
            return False  # The WAIT line and the dead-slot alarm say what holds it.

    def try_take(self, path):
        return self.take(path) or (self.clear_held(path) and self.take(path))

    def take(self, path):
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            target = path
            paired = self.plan and self.plan.whole_mac and self.host == 'm4'
            if paired:
                try: target.lstat()
                except FileNotFoundError: pass
                else: return False
                path = target.with_name(f'{target.name}.claim-{uuid.uuid4().hex}')
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                return False
            self.path = path
            info = path.lstat()
            self.identity = (info.st_dev, info.st_ino)
            self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            info = os.fstat(self.fd)
            self.identity = (info.st_dev, info.st_ino)
            record = dict(lane=self.lane, worker=os.environ.get("GOLEMS_HEAVY_WORKER") or f"heavy-run:{os.getpid()}",
                          start=datetime.now(timezone.utc).isoformat(), pid=os.getpid(), token=self.token,
                          cmd=shlex.join(self.command), pid_start=self.pid_start)
            if self.plan:
                record['run_seconds'] = self.plan.run
                if self.plan.whole_mac: record['whole_mac'] = 1
            fd = os.open('owner', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
            info = os.fstat(fd)
            self.owner_identity = (info.st_dev, info.st_ino)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                write_owner(stream, record)
            self.record_written = True
            if paired:
                # Even an old waiter can clear a half-claim after SIGKILL. Until both
                # notes are removed, the wrapper is the only process allowed to run.
                heavy_queue.write_held(self.fd, HELD, dict(processes=[dict(pid=os.getpid(), birth=self.pid_start)]))
                self.provisional = True
                try:
                    publish_claim(path, target)
                except FileExistsError:
                    self.release()
                    return False
                self.path = target
            return True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def keep(self, held, final=True):
        """What the job left running, or None. The job's runner calls this while a cancel can only wait."""
        # Clear both provisional notes before either slot commits to keeping a
        # workload. If either unlink fails, release() can still roll both back.
        if self.provisional and not final:
            os.unlink(HELD, dir_fd=self.fd)  # A failure here must keep the launch gate shut.
            self.provisional = False
        if self.peer: self.peer.keep(held, final)
        self.left = held  # From here on no release frees the slot, stored or not: `owner` keeps it.
        if held is None and not self.provisional:
            with suppress(OSError): os.unlink(HELD, dir_fd=self.fd)
        if held is None or not final: return
        command = heavy_queue.release_command('heavy-run', self.path.name)
        try: heavy_queue.write_held(self.fd, HELD, held)
        except (OSError, ValueError) as error:
            self.log_message(heavy_queue.unwritten_line(self.path.name, held, error, 'The slot stays taken, but no '
                             f'waiter can take it by itself. Once those processes are gone, free it: {command}'))
        else:
            self.log_event('held')
            self.log_message(heavy_queue.held_line(self.path.name, held, command))

    def release(self):
        """Free the slot, unless the job left something running."""
        if self.peer: self.peer.release()
        if self.path is None: return
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            stat = self.path.lstat()
            if (stat.st_dev, stat.st_ino) != self.identity:
                self.notice('WARNING lane directory replaced; refusing release'); return
            if self.owner_identity is not None:
                fd = os.open('owner', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
                with os.fdopen(fd) as stream:
                    stat = os.fstat(stream.fileno())
                    if (stat.st_dev, stat.st_ino) != self.owner_identity:
                        self.notice('WARNING lane owner replaced; refusing release'); return
                    record = read_owner(stream) if self.record_written else None
                if self.record_written and (record.get('token') != self.token or record.get('pid') != str(os.getpid())
                                            or record.get('pid_start') != self.pid_start):
                    self.notice('WARNING foreign lane owner; refusing release'); return
                if self.left is not None: return
                if self.provisional:
                    # Roll back before dismantling the note. A kill must never expose
                    # an ownerless slot or a dead pre-launch owner with no proof.
                    if set(os.listdir(self.fd)) != {'owner', HELD}:
                        self.notice('WARNING provisional lane contents changed; refusing release'); return
                    retired = self.path.with_name(f'{self.path.name}.released-{uuid.uuid4().hex}')
                    self.path.rename(retired)
                    self.path = retired
                    os.unlink(HELD, dir_fd=self.fd)
                os.unlink('owner', dir_fd=self.fd)
            self.path.rmdir()  # Never recursive: unknown files keep the directory in place.
            if not self.provisional: self.log_event('released')
        except (OSError, ValueError) as error:
            self.notice(f'WARNING lane release refused: {error}')
        finally:
            try:
                if self.fd is not None: os.close(self.fd)
            except OSError as error:
                self.notice(f'WARNING lane close failed: {error}')
            self.fd = None; self.path = None
            self.identity = self.owner_identity = None
            self.record_written = False
            self.provisional = False
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def run(lane, command, poll, deadline, execute, notice, plan=None, job=None):
    slot, last, result, leaving = None, None, None, False

    def cancel(signum, frame):
        # Raise only while there is something to stop. A cancel already on its way out (exc_info) leads to the release
        # and the exit by itself; another raise could only skip part of that.
        nonlocal last
        last = signum
        if not leaving and not isinstance(sys.exc_info()[1], Cancelled): interrupted(signum, frame)

    entry_mask = signal.pthread_sigmask(signal.SIG_BLOCK, ())
    previous = {sig: signal.getsignal(sig) for sig in SIGNALS}
    try:
        try:
            try:
                try:
                    signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)  # All three handlers change as one step.
                    for sig in SIGNALS: signal.signal(sig, cancel)
                    signal.pthread_sigmask(signal.SIG_SETMASK, entry_mask)
                    slot = LaneSlot(lane, command, notice)
                    slot.plan = plan
                    result = execute(slot.acquire(poll, deadline), slot.keep)
                finally:
                    if slot is not None: slot.release()
            finally:
                # A cancel can cut the first release short before it has blocked signals. After a finished release
                # this does nothing, even if the next holder already owns the path.
                if slot is not None: slot.release()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if result is not None:
                notice(f'WARNING lane cleanup failed: {error}')
            elif job is not None and job.get('start') is not None:
                notice(f'supervision unavailable: {error}')
                job['reason'] = 'supervision-unavailable'
                result = 70
            else:
                notice(f'lane admission failed: {"WAIT EXPIRED: " if isinstance(error, heavy_queue.WaitExpired) else ""}{error}')
                result = 75
        finally:
            leaving = True
    except Cancelled:
        leaving = True
    finally:
        # A cancel no longer raises here. Once blocked, it waits for the caller's own handler, at the last line.
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        for sig, handler in previous.items(): signal.signal(sig, handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, entry_mask)
    result = result if last is None else 128 + last
    if job is not None and slot is not None and slot.queued_at is not None:
        try:
            import heavy_records
            if slot.wait_expired: job['reason'] = 'wait-timeout'
            if last is not None:
                job.update(signal=last, reason='cancelled')
            job.update(queued=slot.queued_at, end=time.time(), exit=None if job['signal'] else result)
            heavy_records.submit(slot.log.with_suffix('.jsonl'), job)
        except Exception:
            notice('WARNING heavy record unavailable')
    return result
