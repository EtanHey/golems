"""Session-isolated watchdog helpers. Never signal tracked escapees."""
import ctypes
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
PS_FALLBACK_TIMEOUT_SECONDS = 2
PS_TABLE_TIMEOUT_SECONDS = 5


class ReadingFailed(Exception):
    """A memory reading could not be completed. Never counted as zero.

    `total` and `rows` hold what WAS read, so a partial reading already over the limit can still stop the job.
    """

    def __init__(self, cause, total=0, rows=()):
        super().__init__(describe(cause))
        self.cause, self.total, self.rows = cause, total, list(rows)


def describe(error):
    """Exception type and a short one-line message; never an environment or a command line."""
    if isinstance(error, ReadingFailed):
        return describe(error.cause)
    if isinstance(error, subprocess.TimeoutExpired):
        message = f'no answer within {error.timeout:g}s'
    elif isinstance(error, subprocess.CalledProcessError):
        message = f'exit status {error.returncode}'
    else:
        message = str(error)
    message = ' '.join(message.split())[:160]
    cause = error.__cause__
    if cause is not None and not isinstance(cause, subprocess.SubprocessError):
        message = f'{message} (cause {type(cause).__name__}: {" ".join(str(cause).split())[:80]})'
    return f'{type(error).__name__}: {message}' if message else type(error).__name__


def _procfs():
    return sys.platform != 'darwin' and os.path.isdir('/proc/self')


def ps_rss(pid):
    """Per-process fallback: bytes, or None once the PID is gone. A timeout or other failure raises."""
    result = subprocess.run(['ps', '-o', 'rss=', '-p', str(pid)], capture_output=True, text=True,
                            timeout=PS_FALLBACK_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    text = result.stdout.strip()
    if not text:
        # ps prints no row for a gone PID, but also when it is killed (jetsam) or fails. Only a PID proven gone
        # is skipped; a live one with no reading is a failed reading, never zero.
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass  # It exists.
        raise subprocess.CalledProcessError(result.returncode, ['ps'])
    return int(text.split()[0]) * 1024


def read_memory(pid, fallback=True):
    """(bytes, metric) for a live PID; None when it exited between the scan and the read.

    A process whose memory cannot be read at all raises: it must count as a failed reading, never as zero.
    """
    try:
        if sys.platform == 'darwin':
            return physical_footprint(pid), 'phys_footprint'
        with open(f'/proc/{pid}/statm', 'rb') as stream:
            return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE'), 'rss'
    except (ProcessLookupError, FileNotFoundError):
        return None  # It exited after the scan: normal, not a failed reading.
    except OSError:
        if not fallback: raise
    size = ps_rss(pid)  # Refused: one per-process fallback.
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
    for row in current.values():
        try:
            # After one failure the reading has failed: keep the cheap native reads (a partial total over the limit
            # still stops the job) but start no more fallback processes.
            reading = read_memory(row.pid, fallback=failure is None)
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
    print(f'heavy-suite: {line}', file=sys.stderr, flush=True)
    try:
        with (path or log_path()).open('a') as stream:
            stream.write(line + '\n')
    except OSError as error:
        print(f'heavy-suite: log_error={type(error).__name__}', file=sys.stderr, flush=True)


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

    def failed(self, error):
        """Record one failed reading; True means stop the job now."""
        self.failures += 1
        unseen = self.clock() - self.last_good
        stop = self.failures >= FAILED_READINGS_TO_STOP and unseen >= SECONDS_WITHOUT_GOOD_READING_TO_STOP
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
    prefix = 'ALARM unkillable escapee' if escapees else 'MEMORY_LIMIT'
    detail = f'pid={top[0].pid} cmd={top[2] or process_name(top[0].pid)}' if top else 'pid=unknown'
    line = f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} {prefix} lane={lane} peak={total / 1024**3:.3f}GiB {detail} metric={",".join(sorted({item[3] for item in rows}))}'
    # One record even if command/lane contains newlines.
    line = line.replace('\n', '\\n').replace('\r', '\\r')

    try:
        with (path or log_path()).open('a') as stream:
            stream.write(line + '\n')
    except OSError as error:
        print(f'{line} log_error={error}', file=sys.stderr, flush=True)
    return 126 if escapees else 125


def cleanup_group(tree, child, grace, signum=None):
    """The Popen direct child stays unreaped until BOTH group signals finish.

    start_new_session prevents unrelated existing-session processes joining.
    No poll/wait, individual PID signals, or escapee signals are allowed here.
    """
    if child.returncode is not None:
        return False, []
    signal_ok = True
    scan_ok = True
    for sig in (signum or signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(child.pid, sig)
            tree.signalled.append({'pid': child.pid, 'signal': int(sig), 'group': True})
        except ProcessLookupError:
            pass
        except OSError:
            signal_ok = False
        if sig != signal.SIGKILL:
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                try:
                    members = tree.scan(markers=False)
                    if not tree.incomplete and all(pid == child.pid for pid in members):
                        break
                except Exception:
                    scan_ok = False  # Still deliver KILL; observation never grants signal authority.
                time.sleep(min(.05, max(0, deadline - time.monotonic())))
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return False, [child.pid]
    try:
        escapees = [row.pid for row in tree.scan(markers=False).values() if row.pgid != child.pid]
    except Exception:
        return False, []
    return signal_ok and scan_ok and not escapees and not tree.incomplete, escapees
