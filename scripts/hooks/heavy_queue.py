"""FIFO registration and admission for cooperating local slot users."""
from contextlib import contextmanager, ExitStack, suppress
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import time
from typing import NamedTuple
import uuid

import proc_identity as proc


DEFAULT_TIMEOUT_SECONDS = 3600
DEFAULT_KILL_GRACE_SECONDS = 10
DEFAULT_WAIT_CAP_SECONDS = 14400

START_TOKEN = r"v2:(?:darwin:[0-9]+\.[0-9]{6}|linux:[a-f0-9]+:[0-9]+)"
TICKET = re.compile(rf"([0-9]{{20}})-([0-9]{{1,10}})-({START_TOKEN})-[a-f0-9]{{32}}\.ticket")


class WaitExpired(ValueError):
    """The wait for a slot ran out, wherever in the wait that was: nothing was started, so nothing failed."""


class BlockingTicket(NamedTuple):
    name: str
    pid: int
    status: str

    def __str__(self):
        return f"behind ticket {self.name} pid={self.pid} status={self.status}"


def process_identity_status(pid, start):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return "unverified"
    if not isinstance(start, str) or not re.fullmatch(START_TOKEN, start):
        return "unverified"
    try:
        current = proc.start_token(pid)
    except proc.ProcIdentityUnavailable:
        return "unverified"
    if current is None:
        return "gone"
    return "live" if current == start else "reused"


def identity_status(pid, start):
    status = process_identity_status(pid, start)
    return "stale" if status in ("gone", "reused") else status


# AIDEV-NOTE: a job that could not be stopped or verified leaves its slot HELD, with the PID and birth of every process
# still there. The birth is what keeps a hold from lasting for good: a gone process or a reused PID never matches it,
# so the next waiter takes the slot by itself. An entry that is simply wrong (a live process that is not the job's)
# cannot be told apart here; `--release-dead SLOT --ignore-pids N` is the way out, and it must name each such PID.
HELD_BYTES = 16 * 1024**2  # Room for about 200,000 processes, more than run at once: no entry is ever left out.


def recorded_processes(entries, ignore=()):
    """{pid: status} of the recorded processes that still run or cannot be verified."""
    found = {}
    for entry in entries if isinstance(entries, list) else ():
        pid = entry.get("pid") if isinstance(entry, dict) else None
        if type(pid) is not int or not 0 < pid <= 2**31 - 1 or pid in ignore:
            continue  # An entry that names no process cannot be a running one.
        birth = entry.get("birth")
        if isinstance(birth, str) and re.fullmatch(START_TOKEN, birth):
            status = process_identity_status(pid, birth)
        else:  # Its birth was never readable: held for as long as any process has this PID.
            try:
                status = "gone" if proc.identity(pid) is None else "unverified"
            except proc.ProcIdentityUnavailable:
                status = "unverified"
        if status in ("live", "unverified"):
            found[pid] = status
    return found


def related_processes(held, ignore=()):
    """{pid: birth token} of unrecorded processes in the job's session or group, or with its marker.

    Enough to hold a slot, never enough to signal. Raises ProcIdentityUnavailable without a process list.
    """
    leader, suite_id = held.get("leader"), held.get("suite_id")
    # The kernel cannot reuse a PID while its old group or session still exists, so once the leader is gone,
    # its number as a session or group ID means this job.
    leader_gone = (isinstance(leader, list) and len(leader) == 2 and type(leader[0]) is int and leader[0] > 1
                   and process_identity_status(*leader) == "gone")
    found, snapshot = {}, proc.children_snapshot()
    for pid, error in snapshot.unavailable.items() if leader_gone else ():
        # Listed but not described: only its session or group can still name it the job's. When neither can be
        # read, it is not counted, so that an unreadable process of somebody else never holds a slot for good.
        if pid in ignore or error.reason == "gone":
            continue
        try:
            session = os.getsid(pid)
        except ProcessLookupError:
            continue
        except OSError:
            session = None
        if leader[0] in (error.pgid, session):
            found[pid] = None  # Its birth could not be read either.
    for pid, (_, pgid, start, uid, _) in snapshot.items():
        if pid in ignore or pid == os.getpid():
            continue
        try:
            session = os.getsid(pid)
        except ProcessLookupError:
            continue  # It exited after the snapshot.
        except OSError:
            session = None
        related = leader_gone and leader[0] in (pgid, session)
        if not related and uid == os.geteuid() and isinstance(suite_id, str) and suite_id:
            related = proc.owned(pid, b"GOLEMS_HEAVY_SUITE_ID", suite_id.encode()) is True
        if related:
            found[pid] = proc.birth_token(start)
    return found


def release_command(script, slot):
    """Works as pasted, in any directory: none of the scripts is sure to be on the PATH."""
    return shlex.join([sys.executable or "python3", str(Path(__file__).resolve().with_name(script)), "--release-dead", str(slot)])


def way_out(command, pids):
    """The two ways to end a hold. The release refuses until every PID still there is named, so all are."""
    return (f"Stop them if they are this job's. If they are not, give the slot up: {command}"
            + (f" --ignore-pids {','.join(map(str, sorted(pids)))}" if pids else ""))


def still_running(held, command, ignore=()):
    """What keeps a held slot held and the way out, in words; "" once nothing of the job is known to run."""
    found = recorded_processes(held.get("processes"), ignore)
    if not found:
        # The full look costs a process snapshot, so it runs only once the recorded ones are gone.
        try:
            found = {pid: "live" if birth else "unverified" for pid, birth in related_processes(held, ignore).items()}
        except proc.ProcIdentityUnavailable:
            return f"the process list is unavailable. {way_out(command, ignore)}"
    listed = ", ".join(f"{pid} ({status})" for pid, status in list(found.items())[:10])
    more = f" and {len(found) - 10} more" if len(found) > 10 else ""
    return f"pid {listed}{more}. {way_out(command, {*ignore, *found})}" if found else ""


def write_held(directory, name, held):
    """Store a hold in one step: what was there stays until the new one is complete on disk. Raises if that fails."""
    data = json.dumps(held).encode()
    if len(data) > HELD_BYTES:
        raise ValueError("the hold is too large")
    new = f"{name}.new"
    try:
        with open_fd(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, dir_fd=directory) as fd:
            if os.write(fd, data) != len(data):  # A nearly full disk takes only a part and reports no error.
                raise OSError(errno.ENOSPC, "short write")
            os.fsync(fd)
        os.rename(new, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        with suppress(OSError):
            os.unlink(new, dir_fd=directory)
        raise


class UnreadableHold(ValueError):
    """A hold is there but cannot be used, so the slot stays held. `damaged`: it was read and makes no sense, which
    no later look can change, so the release command gives it up. Otherwise the next look reads it again."""
    def __init__(self, reason, damaged):
        super().__init__(reason)
        self.damaged = damaged


def read_held(directory, name):
    """The hold stored there, or None when there is none. Only a missing file means no hold."""
    try:
        with open_fd(name, os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory) as fd:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > HELD_BYTES:
                raise UnreadableHold("the hold is not a file of at most 16 MiB", True)
            data = os.pread(fd, info.st_size, 0)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno == errno.ELOOP: raise UnreadableHold("the hold is a symlink", True) from error
        raise UnreadableHold(f"the hold cannot be read now ({errno.errorcode.get(error.errno, error.errno)})", False) from error
    try: held = json.loads(data)
    except (ValueError, RecursionError) as error: raise UnreadableHold("the hold is damaged", True) from error
    if not isinstance(held, dict) or not isinstance(held.get("processes"), list):
        raise UnreadableHold("the hold is damaged", True)
    return held


def unreadable_line(error, command):
    """What keeps a slot whose hold cannot be used, and the way out, in words."""
    if error.damaged: return f"{error}. Once its job is gone, give the slot up: {command}"
    return f"{error}; the next look tries again"


def shown_pids(pids):
    return (",".join(map(str, pids[:10])) + (f",... ({len(pids)} in all)" if len(pids) > 10 else "")) or "unknown"


def unwritten_line(slot, held, error, outcome):
    """Instead of held_line when the hold could not be stored. It never says HELD."""
    code = errno.errorcode.get(error.errno) if isinstance(error, OSError) else None
    return (f"HOLD NOT WRITTEN slot={slot} suite_id={held['suite_id']} "
            f"pids={shown_pids([entry['pid'] for entry in held['processes']])} "
            f"cause={type(error).__name__}{f'({code})' if code else ''}: this job is not fully gone. {outcome}")


def held_line(slot, held, command):
    """The one log line that says what holds a slot and what to do."""
    pids = [entry["pid"] for entry in held["processes"]]
    return (f"HELD slot={slot} suite_id={held['suite_id']} pids={shown_pids(pids)}: this job is not fully gone, so "
            "no other job starts in its slot. The next waiter takes the slot by itself once they are gone. "
            + way_out(command, pids))


@contextmanager
def open_fd(path, flags, *, dir_fd=None):
    flags |= os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600, dir_fd=dir_fd)
    except FileNotFoundError:
        if dir_fd is None or not flags & os.O_CREAT:
            raise
        # macOS says "no such file" when two processes create one name in a folder at the same moment.
        fd = os.open(path, flags, 0o600, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def budget(value):
    """Older wrappers publish no limit. Charge a full default run and stop in that case."""
    try:
        seconds = float(value)
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    except (TypeError, ValueError, OverflowError):
        pass
    return DEFAULT_TIMEOUT_SECONDS + DEFAULT_KILL_GRACE_SECONDS


def blocking_hold(directory, name):
    """A held slot has no known finish time. Only admission may clear its note."""
    try:
        held = read_held(directory, name)
    except UnreadableHold:
        return True
    return held is not None and bool(still_running(held, ""))


def whole_ticket(directory, name):
    """Advisory only. Even a waiter that cannot read this marker obeys FIFO."""
    try:
        return stat.S_ISREG(os.stat(Path(name).with_suffix(".whole"), dir_fd=directory,
                                    follow_symlinks=False).st_mode)
    except OSError:
        return False


def ticket_budget(directory, name):
    # Keep ticket directories empty: older waiters reap them with rmdir.
    try:
        with open_fd(Path(name).with_suffix(".budget"), os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory) as fd:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                data = os.pread(fd, 64, 0)
                if data.endswith(b"\n"):
                    return budget(data)
    except OSError:
        pass
    return budget(None)


class SharedBudget(NamedTuple):
    pid: str
    start: str
    seconds: float


class WaitPlan:
    def __init__(self, run, floor, explicit, notice, *, whole_mac=False):
        self.run, self.floor, self.explicit, self.notice = run, floor, explicit, notice
        self.whole_mac = whole_mac

    def snapshot(self, queue):
        # Each holder already has a slot. Assign subsequent jobs in FIFO order
        # to the first slot that would finish, up to our own turn.
        holders = self.holders()
        # A whole-Mac holder occupies both timelines but counts as only one job ahead.
        slots = [h.seconds if isinstance(h, SharedBudget) else h for h in holders if h is not None]
        shared = [h for h in holders if isinstance(h, SharedBudget)]
        count = sum(value > 0 for value in slots) - len(shared) + len(set(shared))
        for name, _, pid, start in queue.tickets():
            if name == queue.ticket:
                break
            if identity_status(pid, start) != "stale":
                count += 1
                if not slots:
                    continue
                run = ticket_budget(queue.directory, name)
                if whole_ticket(queue.directory, name):
                    # A hold on even one slot makes this barrier's finish unknown.
                    slots = ([min(sys.float_info.max, max(slots) + run)] * len(slots)
                             if len(slots) == len(holders) else [])
                else:
                    first = slots.index(min(slots))
                    slots[first] = min(sys.float_info.max, slots[first] + run)
        if self.whole_mac:
            return count, max(slots, default=None) if len(slots) == len(holders) else None
        return count, min(slots, default=None)

    def joined(self, queue, deadline, label=""):
        count, seconds = self.initial
        recommended = DEFAULT_WAIT_CAP_SECONDS if seconds is None else self.floor + seconds
        wait = min(recommended, DEFAULT_WAIT_CAP_SECONDS) if self.explicit is None else self.explicit
        self.notice(f"QUEUED pid={queue.pid}{label} max_wait={wait:.12g} ahead={count}")
        if self.explicit is None and wait > 7200:
            self.notice("WARNING default wait exceeds two hours. Agent background commands end after two hours.")
        if seconds is None:
            self.notice("WARNING required slots held, release time unknown")
        elif wait < seconds:
            self.notice(f"WARNING ahead={count} could take up to {seconds:.12g}s, try --max-wait {math.ceil(recommended)}")
        return deadline + (wait - self.floor) if self.explicit is None else deadline

    def expiry(self, queue, reason):
        count, seconds = self.initial
        end, _ = self.snapshot(queue)
        context = f"last={reason} ahead_start={count} ahead_end={end}"
        if reason == "load":
            return context
        if seconds is None:
            return f"{context} required slots held at registration, release time unknown"
        return f"{context} queue budget --max-wait {math.ceil(self.floor + seconds)} (gates may take longer)"


class Queue:
    def __init__(self, directory, guard):
        self.directory = directory
        self.guard = guard
        self.ticket = None
        self.pid = os.getpid()
        try:
            self.pid_start = proc.start_token(self.pid)
        except proc.ProcIdentityUnavailable as error:
            raise ValueError("cannot verify FIFO waiter identity; refusing START") from error
        if self.pid_start is None:
            raise ValueError("missing FIFO waiter identity; refusing START")

    @contextmanager
    def locked(self, *, deadline=None):
        retry_until = None
        while True:
            try:
                fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if deadline is None:
                    yield False
                    return
                now = time.monotonic()
                if retry_until is None:
                    if now < deadline - .005:
                        yield False
                        return
                    # A short collision on the final admission poll should
                    # not make a head waiter look like a blocked successor.
                    retry_until = max(deadline, now) + .05
                if now >= retry_until:
                    yield False
                    return
                time.sleep(min(.005, retry_until - now))
            except OSError as error:
                raise ValueError(f"FIFO guard unavailable; refusing START: {error}") from error
        try:
            yield True
        finally:
            try:
                fcntl.flock(self.guard, fcntl.LOCK_UN)
            except OSError as error:
                raise ValueError(f"FIFO guard release failed: {error}") from error

    def tickets(self, *, sweep=False):
        try:
            names = set(os.listdir(self.directory))
        except OSError as error:
            raise ValueError(f"FIFO tickets unavailable; refusing START: {error}") from error
        for name in sorted(names):
            # Older wrappers can reap a ticket without knowing about its budget.
            if sweep and name.endswith((".budget", ".lane", ".whole")):
                ticket = name.rsplit(".", 1)[0] + ".ticket"
                if TICKET.fullmatch(ticket) and ticket not in names:
                    with suppress(OSError):
                        os.unlink(name, dir_fd=self.directory)
            if not name.endswith(".ticket"):
                continue
            match = TICKET.fullmatch(name)
            if match is None or not 0 < int(match[2]) <= 2**31 - 1:
                raise ValueError("malformed FIFO ticket; refusing START")
            yield name, int(match[1]), int(match[2]), match[3]

    def register(self, poll, deadline, plan=None, place=""):
        while True:
            with self.locked() as locked:
                if locked:
                    last = max((seq for _, seq, _, _ in self.tickets(sweep=True)), default=0)
                    self.ticket = f"{last + 1:020d}-{self.pid}-{self.pid_start}-{uuid.uuid4().hex}.ticket"
                    os.mkdir(self.ticket, 0o700, dir_fd=self.directory)
                    if plan is not None:
                        if plan.whole_mac:
                            with open_fd(Path(self.ticket).with_suffix(".whole"), os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                                         dir_fd=self.directory):
                                pass
                        with suppress(OSError):
                            with open_fd(Path(self.ticket).with_suffix(".budget"), os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                                         dir_fd=self.directory) as fd:
                                os.write(fd, f"{plan.run}\n".encode())
                        if getattr(plan, "lane", None):
                            with suppress(OSError), open_fd(Path(self.ticket).with_suffix(".lane"),
                                    os.O_CREAT | os.O_EXCL | os.O_WRONLY, dir_fd=self.directory) as fd:
                                os.write(fd, f"{plan.lane}\n".encode())
                        plan.initial = plan.snapshot(self)
                    return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaitExpired(f"FIFO registration timed out; refusing START (another waiter holds the queue's guard) {place}")
            time.sleep(min(poll, .05, remaining))

    def blocking_ticket(self):
        """Return the first blocker, or None when this ticket is at the head."""
        for name, _, pid, start in self.tickets():
            if name == self.ticket:
                return None
            status = identity_status(pid, start)
            if status != "stale":
                return BlockingTicket(name, pid, status)
            self.remove(name)
        raise ValueError("FIFO ticket missing; refusing START")

    def remove(self, name):
        try:
            os.rmdir(name, dir_fd=self.directory)
        except FileNotFoundError:
            pass  # A cancelled waiter may already have removed its own ticket.
        except OSError as error:
            raise ValueError(f"FIFO ticket removal failed: {error}") from error
        for suffix in (".budget", ".lane", ".whole"):
            with suppress(OSError):
                os.unlink(Path(name).with_suffix(suffix), dir_fd=self.directory)

    def leave(self):
        if self.ticket is not None:
            self.remove(self.ticket)
            self.ticket = None


@contextmanager
def waiting(path, poll, deadline, plan=None, place=""):
    with ExitStack() as stack:
        try:
            path.mkdir(mode=0o700, exist_ok=True)
            directory = stack.enter_context(open_fd(path, os.O_RDONLY | os.O_DIRECTORY))
            guard = stack.enter_context(open_fd("guard", os.O_CREAT | os.O_RDWR | os.O_NONBLOCK,
                                               dir_fd=directory))
            if not stat.S_ISREG(os.fstat(guard).st_mode):
                raise ValueError("FIFO guard is not a regular file; refusing START")
            queue = Queue(directory, guard)
        except OSError as error:
            raise ValueError(f"FIFO setup unavailable; refusing START: {error}") from error
        try:
            try:
                queue.register(poll, deadline, plan, place)
            except OSError as error:
                raise ValueError(f"FIFO registration unavailable; refusing START: {error}") from error
            yield queue
        except BaseException:
            with suppress(ValueError):
                queue.leave()
            raise
        else:
            queue.leave()
