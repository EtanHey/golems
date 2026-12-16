"""Interoperate with lane mkdir slots. Never reclaim a foreign directory."""
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import signal
import shlex
import shutil
import stat
import subprocess
import time
import uuid

import heavy_queue
import heavy_watchdog as watchdog

SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
BACKUP_PROBE_TIMEOUT = 2
PRE_RESERVATION_TOKEN = 'brainlayer-pre-reservation'
PRE_RESERVATION_CHECK = f"""
import importlib.util
import brainlayer
if importlib.util.find_spec('brainlayer.backup_priority') is None:
    print({PRE_RESERVATION_TOKEN!r})
"""


class Cancelled(Exception):
    def __init__(self, signum):
        self.signum = signum


def interrupted(signum, frame):
    raise Cancelled(signum)


def write_owner(stream, record):
    for key, value in record.items():
        # Keep attribution one field per line even for multiline command arguments.
        value = str(value).replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r')
        stream.write(f'{key}={value}\n')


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
            with heavy_queue.open_fd('owner', os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory) as fd:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return 'unverified owner'
                data = os.pread(fd, 4097, 0)
        if len(data) > 4096:
            return 'unverified owner'
        record = read_owner(io.StringIO(data.decode()))
        pid = int(record.get('pid', ''))
        status = heavy_queue.identity_status(pid, record.get('pid_start'))
        return f'pid={pid}' if status == 'live' else f'{status} owner'
    except (OSError, ValueError):
        return 'unverified owner'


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


class LaneSlot:
    def __init__(self, lane, command, notice):
        self.lane, self.command, self.notice = lane, command, notice
        self.path = self.fd = self.identity = self.owner_identity = None
        self.record_written = False
        self.token = uuid.uuid4().hex
        self.pid_start = None
        self.host = watchdog.lane_host()
        self.log = Path.home() / f'.{self.host}-heavy.log'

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
        primary = home/f'.{self.host}-heavy.lock'
        paths = [primary]
        if self.host == 'm4': paths.append(home/'.m4-heavy-2.lock')
        gate = home/'.local/bin/m4-heavy-gate'
        next_notice = 0
        if self.host != 'm4' or not gate.exists():
            self.log_message(f'{self.lane} pressure gate missing on this host; relying on lane slot alone {time.strftime("%H:%M")} pid={os.getpid()} host={self.host}')
        with heavy_queue.waiting(paths[0].with_suffix('.queue'), poll, deadline) as queue:
            self.pid_start = queue.pid_start
            while True:
                now = time.monotonic()
                detail = 'waiting for the FIFO guard'
                if self.pressure_ok(gate, deadline):
                    with queue.locked(deadline=deadline) as locked:
                        if locked:
                            blocker = queue.blocking_ticket()
                            if blocker is not None:
                                detail = str(blocker)
                            else:
                                withheld = None
                                for path in paths:
                                    check_primary = self.host == 'm4' and path == primary
                                    if check_primary:
                                        withheld = primary_withhold_reason(deadline, home)
                                        if withheld is not None:
                                            continue
                                    if not self.take(path):
                                        continue
                                    if check_primary:
                                        withheld = primary_withhold_reason(deadline, home)
                                        if withheld is not None:
                                            self.release()
                                            break
                                    queue.leave()
                                    break
                                if self.path is None:
                                    detail = withheld or 'lane slots occupied'
                                    if now >= next_notice:
                                        holders = [f'{path.name}: {holder_status(path)}' for path in paths]
                                        detail = '; '.join([withheld, *holders] if withheld else holders)
                    if self.path is not None:
                        self.log_event('took')
                        return self.path.name
                else:
                    detail = 'pressure gate not GO'
                now = time.monotonic()
                if now >= next_notice:
                    self.notice(f'WAIT {detail}')
                    next_notice = now + 30
                if now >= deadline:
                    raise ValueError(f'lane slot/pressure wait timed out; refusing START ({detail})')
                time.sleep(min(poll, deadline-now))

    def pressure_ok(self, gate, deadline):
        if self.host != 'm4' or not gate.exists():
            return True
        try:
            return subprocess.run([str(gate), '--quiet'],
                                  timeout=max(.001, deadline-time.monotonic())).returncode == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            self.notice(f'WAIT pressure gate unavailable: {error}')
            return False

    def take(self, path):
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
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
            fd = os.open('owner', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
            info = os.fstat(fd)
            self.owner_identity = (info.st_dev, info.st_ino)
            with os.fdopen(fd, 'w') as stream:
                write_owner(stream, record)
            self.record_written = True
            return True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def release(self):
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
                os.unlink('owner', dir_fd=self.fd)
            self.path.rmdir()  # Never recursive: unknown files keep the directory in place.
            self.log_event('released')
        except (OSError, ValueError) as error:
            self.notice(f'WARNING lane release refused: {error}')
        finally:
            if self.fd is not None: os.close(self.fd)
            self.fd = None; self.path = None
            self.identity = self.owner_identity = None
            self.record_written = False
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def run(lane, command, poll, deadline, execute, notice):
    slot = None
    previous = {sig: signal.signal(sig, interrupted) for sig in SIGNALS}
    try:
        try:
            slot = LaneSlot(lane, command, notice)
            notice(f"QUEUED pid={os.getpid()} lane-slots={slot.host} max_wait={max(0, deadline - time.monotonic()):.0f}")
            return execute(slot.acquire(poll, deadline))
        finally:
            if slot is not None: slot.release()
    except Cancelled as error:
        return 128 + error.signum
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        notice(f'lane admission failed: {error}')
        return 75
    finally:
        for sig, handler in previous.items(): signal.signal(sig, handler)
