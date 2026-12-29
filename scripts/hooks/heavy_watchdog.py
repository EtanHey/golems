"""Session-isolated watchdog helpers."""
import ctypes
import errno
import re
import sys
import os
import signal
import subprocess
import time
from pathlib import Path


class RusageInfoV2(ctypes.Structure):
    # Darwin SDK sys/resource.h: UUID, then 18 uint64_t fields (160 bytes).
    _fields_ = [('ri_uuid', ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        'ri_user_time', 'ri_system_time', 'ri_pkg_idle_wkups', 'ri_interrupt_wkups',
        'ri_pageins', 'ri_wired_size', 'ri_resident_size', 'ri_phys_footprint',
        'ri_proc_start_abstime', 'ri_proc_exit_abstime', 'ri_child_user_time',
        'ri_child_system_time', 'ri_child_pkg_idle_wkups', 'ri_child_interrupt_wkups',
        'ri_child_pageins', 'ri_child_elapsed_abstime', 'ri_diskio_bytesread',
        'ri_diskio_byteswritten')]


_LIBPROC = None


def _libproc():
    global _LIBPROC
    if _LIBPROC is None:
        library = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        library.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        library.proc_pid_rusage.restype = ctypes.c_int
        library.proc_name.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        library.proc_name.restype = ctypes.c_int
        _LIBPROC = library
    return _LIBPROC


def physical_footprint(pid):
    info = RusageInfoV2()
    ctypes.set_errno(0)
    if _libproc().proc_pid_rusage(pid, 2, ctypes.byref(info)) != 0:
        # OSError(ESRCH) is a ProcessLookupError and OSError(EPERM) a PermissionError.
        raise OSError(ctypes.get_errno(), 'proc_pid_rusage failed')
    return info.ri_phys_footprint


# AIDEV-NOTE: a memory reading must not start a process on macOS. Under memory pressure (exactly when the watchdog
# matters) `ps` itself could not start within its timeout, and that one slow reading stopped healthy jobs with 70.
# Readings come from the kernel per PID; `ps` remains only a per-process fallback when the native read is refused,
# and the whole-table read only on a non-macOS host without procfs.
# One time budget for ALL fallbacks of one reading, not a count of one: whether a same-uid process can be refused
# for good by proc_pid_rusage (a sandbox or MAC policy) cannot be ruled out here, and with a count of one, two such
# processes would fail every reading and stop a healthy job. A fast ps (~0.07 s) fits many refusals in 2 s.
PS_FALLBACK_BUDGET_SECONDS = 2
PS_TABLE_TIMEOUT_SECONDS = 5


class ReadingFailed(Exception):
    """A memory reading could not be completed. Never counted as zero.

    `total` and `rows` hold what WAS read, so a partial reading already over the limit can still stop the job.
    """

    def __init__(self, cause, total=0, rows=()):
        super().__init__(describe(cause))
        self.cause, self.total, self.rows = cause, total, list(rows)


def _safe_fields(error):
    """Type name plus fixed-vocabulary fields only. Never str(error): it can carry a path or a command line."""
    fields = []
    if isinstance(error, subprocess.TimeoutExpired) and isinstance(error.timeout, (int, float)):
        fields.append(f'timeout={error.timeout:g}s')
    elif isinstance(error, subprocess.CalledProcessError) and isinstance(error.returncode, int):
        fields.append(f'status={error.returncode}')
    elif isinstance(error, OSError) and isinstance(error.errno, int):
        fields.append(f'errno={errno.errorcode.get(error.errno, error.errno)}')
    reason = getattr(error, 'reason', None)  # ProcIdentityUnavailable's fixed reason vocabulary.
    if isinstance(reason, str) and re.fullmatch(r'[a-z][a-z-]{0,23}', reason):
        fields.append(f'reason={reason}')
    return f'{type(error).__name__}({",".join(fields)})'


def describe(error):
    """One-line, safe description of an error and its direct cause."""
    if isinstance(error, ReadingFailed):
        error = error.cause
    text = _safe_fields(error)
    if error.__cause__ is not None:
        text = f'{text} from {_safe_fields(error.__cause__)}'
    return text


def _procfs():
    return sys.platform != 'darwin' and os.path.isdir('/proc/self')


def ps_rss(pid, timeout=PS_FALLBACK_BUDGET_SECONDS):
    """Per-process fallback: bytes, or None once the PID is proven gone. Anything else that is not one
    clean number from a ps that exited 0 raises: a failed ps is never a reading."""
    result = subprocess.run(['ps', '-o', 'rss=', '-p', str(pid)], capture_output=True, text=True,
                            timeout=timeout, stdin=subprocess.DEVNULL)
    text = result.stdout.strip()
    if result.returncode == 0 and re.fullmatch(r'[0-9]+', text):
        return int(text) * 1024
    # ps prints no row for a gone PID, but it also fails when killed (jetsam) or broken. Only a PID proven gone
    # is skipped; a live one without a clean reading is a failed reading, never zero.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass  # It exists.
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, ['ps'])
    raise ValueError('ps printed no single RSS number')


def read_memory(pid, fallback_seconds=PS_FALLBACK_BUDGET_SECONDS):
    """(bytes, metric) for a live PID; None when it exited between the scan and the read.

    A process whose memory cannot be read at all raises: it must count as a failed reading, never as zero.
    fallback_seconds is what is left of the reading's ps budget; with none left, a refusal raises.
    """
    try:
        if sys.platform == 'darwin':
            return physical_footprint(pid), 'phys_footprint'
        with open(f'/proc/{pid}/statm', 'rb') as stream:
            return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE'), 'rss'
    except (ProcessLookupError, FileNotFoundError):
        return None  # It exited after the scan: normal, not a failed reading.
    except OSError:
        if fallback_seconds <= 0: raise  # The reading's fallback budget is spent: incomplete, not zero.
    size = ps_rss(pid, timeout=fallback_seconds)  # Refused: per-process fallback inside the budget.
    return None if size is None else (size, 'rss_fallback')


def memory_rows(pids=None):
    """Whole-table `ps` read: only for a non-macOS host without procfs, where nothing cheaper exists."""
    output = subprocess.check_output(['ps', '-axo', 'pid=,rss=,comm='], text=True,
                                     timeout=PS_TABLE_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    result = {}
    for line in output.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) >= 2:
            try:
                pid, size = int(fields[0]), int(fields[1]) * 1024
            except ValueError:
                continue  # ps can print continuation lines for unusual executable names.
            if pids is None or pid in pids:
                result[pid] = (size, fields[2] if len(fields) == 3 else '', 'rss')
    return result


def process_name(pid):
    """Best-effort name for an alarm line. Never raises."""
    try:
        if sys.platform == 'darwin':
            buffer = ctypes.create_string_buffer(256)
            length = _libproc().proc_name(pid, buffer, ctypes.sizeof(buffer))
            return buffer.raw[:length].decode(errors='replace') if length > 0 else ''
        with open(f'/proc/{pid}/comm', 'rb') as stream:
            return stream.read().decode(errors='replace').strip()
    except Exception:
        return ''


def measure(tree):
    """Total and rows of (row, bytes, name, metric). Raises ReadingFailed for an incomplete reading.

    tree.scan failing still raises its own error: that is not a memory reading (see run_command).
    """
    current = tree.scan(markers=False)
    rows = []
    if sys.platform != 'darwin' and not _procfs():
        try:
            memory = memory_rows(current)
        except Exception as error:
            raise ReadingFailed(error) from error
        rows = [(row, *memory[row.pid]) for row in current.values() if row.pid in memory]
        return sum(size for _, size, _, _ in rows), rows
    failure = None
    # All ps fallbacks of one reading share one time budget, success or not, so refused PIDs can never delay the
    # next scan and limit check by more than that. Once it is spent, a refused PID makes the reading incomplete
    # (never zero), and the cheap native reads go on so a partial total over the limit still stops the job.
    deadline = time.monotonic() + PS_FALLBACK_BUDGET_SECONDS
    for row in current.values():
        try:
            reading = read_memory(row.pid, fallback_seconds=max(0.0, deadline - time.monotonic()))
        except Exception as error:
            failure = failure or error
            continue
        if reading is not None:
            rows.append((row, reading[0], '', reading[1]))
    total = sum(size for _, size, _, _ in rows)
    if failure is not None:
        raise ReadingFailed(failure, total, rows) from failure
    return total, rows


# AIDEV-NOTE: tolerate failed readings, but not for long. The job is stopped (70) only once BOTH hold:
# - FAILED_READINGS_TO_STOP failures in a row: one or two flukes (a refused read whose ps fallback was slow, a
#   MemoryError in this process under pressure) never stop a healthy job, and readings run every 2 s, so three
#   failures already span at least 4 s;
# - SECONDS_WITHOUT_GOOD_READING_TO_STOP since the last good reading (or since the start, if none was ever good).
#   Each extra second is a second a runaway job grows unseen. Measured on an M4 Max: one process zero-fills free RAM
#   at 2.5-16 GiB/s, so a tight allocator can fill a 16 GB Mac inside the normal 2 s gap already; what this window
#   adds is time in compression and swap (roughly 1-2 GB/s), so up to about 10-20 GB more swap in the worst case.
#   A realistic leak (0.1-0.5 GB/s) gains 1-5 GiB, stopping by about 13 GiB instead of about 9.
# One good reading resets both. A good reading over the limit still stops at once, and so does a failed reading
# whose readable part is already over it.
FAILED_READINGS_TO_STOP = 3
SECONDS_WITHOUT_GOOD_READING_TO_STOP = 10
FAILURE_LINES_PER_RUN = 20  # One line per event, but a flapping job must not flood the log.


def write_event(lane, text, path=None):
    """One line to stderr and to the heavy log.

    Pass the path resolved once at the start of the run: resolving it here would start sysctl per event, on a
    machine that is slow by definition when events happen, and a timeout would send the line to the wrong log.
    """
    line = f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} {text} lane={lane}'
    line = line.replace('\n', '\\n').replace('\r', '\\r')
    # Reporting can never change a job's result or skip its cleanup: each output is written on its own and any
    # failure of either (a broken or closed stderr, a full disk) is swallowed.
    _stderr(f'heavy-suite: {line}')
    try:
        with (path or log_path()).open('a') as stream:
            stream.write(line + '\n')
    except Exception as error:
        _stderr(f'heavy-suite: log_error={describe(error)}')


def _stderr(text):
    try:
        print(text, file=sys.stderr, flush=True)
    except Exception:
        # Python exits 120 when it cannot flush stderr at shutdown; a broken stderr must not set the exit status.
        try: sys.stderr = open(os.devnull, 'w')
        except Exception: pass


class ReadingGuard:
    def __init__(self, lane, clock=time.monotonic, log_file=None):
        self.lane, self.clock = lane, clock
        self.log_file = log_path() if log_file is None else log_file  # Resolved once, never per event.
        self.last_good = clock()
        self.failures = self.lines = self.suppressed = 0

    def _event(self, text, always=False):
        if always or self.lines < FAILURE_LINES_PER_RUN:
            if not always: self.lines += 1
            if self.suppressed:
                text, self.suppressed = f'{text} suppressed_lines={self.suppressed}', 0
            write_event(self.lane, text, self.log_file)
        else:
            if self.suppressed == 0:
                write_event(self.lane, 'MEMORY_READING_LOG_LIMIT further failure lines are counted, not written',
                            self.log_file)
            self.suppressed += 1

    def good(self):
        if self.failures:
            self._event(f'MEMORY_READING_RECOVERED after_failures={self.failures}')
        self.failures, self.last_good = 0, self.clock()

    def failed(self, error, *, over_limit=False):
        """Record a failure. A known overrun already has its own stop reason."""
        self.failures += 1
        unseen = self.clock() - self.last_good
        stop = (not over_limit and self.failures >= FAILED_READINGS_TO_STOP
                and unseen >= SECONDS_WITHOUT_GOOD_READING_TO_STOP)
        text = (f'MEMORY_READING_FAILED failures={self.failures} seconds_without_good={unseen:.1f} '
                f'error={describe(error)}')
        self._event(f'{text} STOP exit=70' if stop else text, always=stop)
        return stop


def lane_host():
    if sys.platform != 'darwin': return 'm1'  # conservative single-slot fallback
    brand = subprocess.check_output(['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'], text=True, timeout=5)
    if 'Apple M1' in brand: return 'm1'
    if 'Apple M4' in brand: return 'm4'
    raise ValueError('unknown Mac CPU; refusing to choose a lane namespace')


def log_path(home=None):
    try:
        host = lane_host() if sys.platform == 'darwin' else None
    except (OSError, ValueError, subprocess.SubprocessError):
        host = None  # Logging must preserve the alarm even on an unknown host.
    filename = f'.{host}-heavy.log' if host else '.heavy-run.log'
    return (Path.home() if home is None else Path(home)) / filename


def log_limit(lane, total, rows, pgid, path=None):
    escapees = [(row, size, cmd, metric) for row, size, cmd, metric in rows if row.pgid != pgid]
    top = max(escapees or rows, key=lambda item: item[1], default=None)
    prefix = 'ALARM escapee outside the job group' if escapees else 'MEMORY_LIMIT'
    detail = f'pid={top[0].pid} cmd={top[2] or process_name(top[0].pid)}' if top else 'pid=unknown'
    line = f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} {prefix} lane={lane} peak={total / 1024**3:.3f}GiB {detail} metric={",".join(sorted({item[3] for item in rows}))}'
    # One record even if command/lane contains newlines.
    line = line.replace('\n', '\\n').replace('\r', '\\r')

    try:
        with (path or log_path()).open('a') as stream:
            stream.write(line + '\n')
    except Exception as error:
        _stderr(f'{line} log_error={describe(error)}')
    return 126 if escapees else 125


STOP_WAIT_SECONDS = 5  # After KILL: how long a stopped process gets to disappear. A large one is not gone at once.


def cleanup_group(tree, child, grace, signum=None):
    """Stop the job's group, and the known members that left it.

    The Popen direct child stays unreaped until BOTH group signals finish: its PID reserves the group ID, and
    start_new_session prevents unrelated existing-session processes joining. No poll/wait before that.
    A member outside the group is signalled one by one through tree.send, which checks its birth again right
    before each signal. One that cannot be verified is not signalled; it is returned as still there.
    """
    if child.returncode is not None:
        return False, []
    signal_ok = True
    scan_ok = True

    def scan():
        nonlocal scan_ok
        try:
            return tree.scan(markers=False)
        except Exception:
            scan_ok = False  # Still deliver every signal; observation never grants signal authority.
            return None

    def send(rows, sig):
        """Signal each member once. Without a scan: every known one, for tree.send refuses the gone and replaced."""
        if rows is None:
            rows = {key: row for key, row in tree.known.items() if row.pid != child.pid and row.uid == os.geteuid()}
        done = {(item['pid'], item.get('start')) for item in tree.signalled
                if item['signal'] == int(sig) and not item.get('group')}
        rows = {key: row for key, row in rows.items() if (row.pid, row.start) not in done}
        if rows: tree.send(rows, sig)

    def outside(rows):
        return None if rows is None else {pid: row for pid, row in rows.items() if row.pgid != child.pid}

    for sig in (signum or signal.SIGTERM, signal.SIGKILL):
        # Look before signalling: a parent that dies now would take the link to its detached child with it.
        members = outside(scan())
        try:
            os.killpg(child.pid, sig)
            tree.signalled.append({'pid': child.pid, 'signal': int(sig), 'group': True})
        except ProcessLookupError:
            pass
        except OSError:
            signal_ok = False
        send(members, sig)
        if sig != signal.SIGKILL:
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                members = scan()
                if members is not None and not tree.incomplete and all(pid == child.pid for pid in members):
                    break
                send(outside(members), sig)
                time.sleep(min(.05, max(0, deadline - time.monotonic())))
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    reaped, strays = True, ()
    try:
        child.wait(timeout=STOP_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        reaped = False
    while True:
        # Now nothing may be left, in the group or outside it. A member that runs as another user is not in `rows`;
        # it is in `uid_filtered` for as long as it lives. A child that detached between two scans was never a
        # member: `strays` finds it by the job's session or marker. It is reported, never signalled.
        rows = scan()
        if rows is not None and not rows and not (tree.incomplete and tree.uid_filtered):
            strays = tree.strays()
            if strays is not None and not strays: break
        send(rows, signal.SIGKILL)
        if time.monotonic() >= deadline: break
        time.sleep(.02)
    tree.incomplete.update(['strays-unavailable'] if strays is None else
                           [f'unattributed process of the job (not signalled):{pid}' for pid in strays])
    survivors = list(rows or ())
    if not reaped and child.pid not in survivors: survivors.append(child.pid)
    return signal_ok and scan_ok and not survivors and not tree.incomplete, survivors
