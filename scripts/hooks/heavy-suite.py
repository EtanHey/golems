#!/usr/bin/env python3
"""Bound concurrency of opted-in heavy commands with a RAM start guard."""
import sys

# Bare callers must also preserve the immutable release payload.
sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager, ExitStack, nullcontext, suppress
import errno
import fcntl
import hashlib
from itertools import islice
import json
import math
import os
import re
import shlex
from pathlib import Path
from threading import Event
import signal
import subprocess
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import heavy_queue
import proc_identity as proc

runtime_wait = Event().wait

# AIDEV-NOTE: the M1 is the slowest Mac and the one where performance is measured. A full VoiceLayer suite there
# runs XCTest (~1,357 s) plus ~239 s before its bun suites, so the old 1800 s budget left no headroom and killed a
# slow run (124). The run budget is the longest legal heavy job on the M1, with room to spare.
DEFAULT_TIMEOUT_SECONDS = heavy_queue.DEFAULT_TIMEOUT_SECONDS
DEFAULT_KILL_GRACE_SECONDS = heavy_queue.DEFAULT_KILL_GRACE_SECONDS
# Keep the original allowance in addition to the work ahead at registration.
DEFAULT_MAX_WAIT_SECONDS = DEFAULT_TIMEOUT_SECONDS + 300


def notice(message):
    # A notice can never change a result or skip cleanup: a closed or broken stderr is swallowed.
    try:
        print(f"heavy-suite: {message}", file=sys.stderr, flush=True)
    except Exception:
        quiet_stderr()


def quiet_stderr():
    # Python exits 120 when it cannot flush stderr at shutdown; a broken stderr must not set the exit status.
    try: sys.stderr = open(os.devnull, "w")
    except Exception: pass


# The only file names a cause may print; any other raising file is "other".
OWN_FILES = frozenset(("heavy-suite.py", "heavy_lane.py", "heavy_queue.py", "heavy_watchdog.py", "proc_identity.py"))


def short_cause(error, prefix=""):
    """Class and errno name of an error and its direct cause, then file:line of the innermost frame.

    Never the message, arguments or a foreign file's name: they can carry a path, a command or an environment value.
    "" means the cause could not be named, and the caller prints its line without one. A cancel still passes
    through: outside supervision a signal arrives as an exception, and eating it would lose the cancel.
    """
    try:
        names = []
        for item in (error, error.__cause__):
            if item is None: continue
            code = errno.errorcode.get(item.errno) if isinstance(item, OSError) else None
            names.append(type(item).__name__ + (f"({code})" if code else ""))
        frame = error.__traceback__
        while frame.tb_next is not None: frame = frame.tb_next
        name = os.path.basename(frame.tb_frame.f_code.co_filename)
        return f"{prefix}{' from '.join(names)} at {name if name in OWN_FILES else 'other'}:{frame.tb_lineno}"
    except Exception:
        return ""


WaitExpired = heavy_queue.WaitExpired
SUITE_WAIT = ("Waited for the suite lock of this machine (heavy-suite.py). "
              "What waited did not start, so no test of it failed: start it again later.")


@contextmanager
def cleanup_kept_out(poll_seconds, deadline):
    """The shared side of the suite lock's old file, for a whole job in the line. Worktree cleanup takes the other side."""
    base = lock_base()
    base.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with heavy_queue.open_fd(base, os.O_CREAT | os.O_RDWR) as fd:
        busy = None
        while True:
            # After a refusal the deadline comes first: a lock let go too late must not start a job that was given up.
            if busy and time.monotonic() >= deadline:
                raise WaitExpired(f"suite lock wait timed out; refusing START (legacy: {holder_status(fd)}) {SUITE_WAIT}") from busy
            try: fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB); break
            except BlockingIOError as error: busy = error
            time.sleep(max(0, min(poll_seconds, deadline - time.monotonic())))
        yield


LINE_CHECK = "the check of the heavy line"


def load_limit(value):
    """The load up to which a suite may start: the number somebody set. Without one, the line's own check where this Mac
    has the line, so that its limit is written in one place only, else twice the CPU count."""
    if value is not None: return float(value)
    import heavy_lane
    return LINE_CHECK if heavy_lane.has_line() else 2 * (os.cpu_count() or 1)


def wait_for_load(max_load, poll_seconds, deadline=float("inf"), strict=True, initial=None):
    if max_load is LINE_CHECK:
        import heavy_lane
        detail = heavy_lane.wait_for_gate(notice, poll_seconds, deadline)
        if detail: raise WaitExpired(f"load gate timed out ({LINE_CHECK}: {detail}); refusing execution")
        return
    next_notice = 0
    while True:
        load = initial if initial is not None else os.getloadavg()[0]
        initial = None
        if load <= max_load:
            return
        now = time.monotonic()
        if now >= deadline:
            raise WaitExpired(f"load gate timed out (load={load:g} limit={max_load:g}); refusing execution")
        if now >= next_notice:
            notice(f"WAIT load={load:.2f} max={max_load:g}")
            next_notice = now + 30
        time.sleep(min(poll_seconds, deadline - now))


def read_record(fd):
    try:
        record = json.loads(os.pread(fd, 4096, 0))
        return record if isinstance(record, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


def slot_count():
    try:
        return max(1, min(8, int(os.environ.get("GOLEMS_HEAVY_SUITE_SLOTS", "3"))))
    except ValueError:
        notice("WARNING invalid slot count; using 3")
        return 3


def free_inactive_bytes():
    if sys.platform == "darwin":
        output = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=5)
        page_size = int(re.search(r"page size of (\d+) bytes", output)[1])
        pages = dict(re.findall(r"(Pages free|Pages inactive):\s+(\d+)", output))
        return (int(pages["Pages free"]) + int(pages["Pages inactive"])) * page_size
    fields = dict(re.findall(r"^(MemFree|Inactive):\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M))
    return (int(fields["MemFree"]) + int(fields["Inactive"])) * 1024


def wait_for_memory(min_free_gb, poll_seconds, deadline):
    next_notice = 0
    while min_free_gb > 0:
        try:
            free_gb = free_inactive_bytes() / 1024**3
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            raise ValueError(f"memory unavailable; refusing START: {error}") from error
        if free_gb >= min_free_gb:
            return
        now = time.monotonic()
        if now >= deadline:
            raise WaitExpired(f"memory={free_gb:.2f}GiB floor={min_free_gb:g}GiB; max wait reached; refusing START")
        if now >= next_notice:
            notice(f"WAIT memory={free_gb:.2f}GiB floor={min_free_gb:g}GiB")
            next_notice = now + 30
        time.sleep(min(poll_seconds, deadline - now))


def holder_status(fd):
    record = read_record(fd)
    if not record:
        return "unverified owner"
    if record.get("state") == "done":
        return "stale owner record"
    pid = record.get("pid")
    status = heavy_queue.identity_status(pid, record.get("pid_start"))
    if status != "live":
        return f"{status} owner record"
    return f"pid={pid} cmd={record.get('executable', '?')} started={record.get('started', '?')}"


def lock_base():
    base = Path(os.environ.get("GOLEMS_HEAVY_LOCK") or Path.home() / ".local/state/golems/heavy-suite.lock")
    if {".held", ".first"} & set(base.suffixes):  # Its lock files could bear the name of another lock's note.
        raise ValueError("GOLEMS_HEAVY_LOCK may not contain .held or .first; refusing START")
    return base


def slot_budget(base, index):
    path = base.with_name(f"{base.stem}.slot{index}{base.suffix}")
    if heavy_queue.blocking_hold(None, path.with_name(path.name + ".held")):
        return None
    try:
        with heavy_queue.open_fd(path, os.O_RDONLY | os.O_NONBLOCK) as fd:
            record = read_record(fd)
    except FileNotFoundError:
        return 0
    except OSError:
        return heavy_queue.budget(None)
    if record.get("state") == "done" or not record:
        return 0
    if heavy_queue.identity_status(record.get("pid"), record.get("pid_start")) == "stale":
        return 0
    return heavy_queue.budget(record.get("run_seconds"))


def try_slot(base, lease):
    holders = []
    with ExitStack() as legacy:
        legacy_fd = legacy.enter_context(heavy_queue.open_fd(base, os.O_CREAT | os.O_RDWR))
        try:
            fcntl.flock(legacy_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return None, None, [f"legacy: {holder_status(legacy_fd)}"]
        for index in range(slot_count()):
            path = base.with_name(f"{base.stem}.slot{index}{base.suffix}")
            with ExitStack() as slot:
                fd = slot.enter_context(heavy_queue.open_fd(path, os.O_CREAT | os.O_RDWR))
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    holders.append(f"slot={index}: {holder_status(fd)}")
                else:
                    try:
                        held = heavy_queue.read_held(None, held_path(index))
                        running = heavy_queue.still_running(held, release_command(index)) if held else ""
                    except heavy_queue.UnreadableHold as error:
                        holders.append(f"slot={index}: held, {heavy_queue.unreadable_line(error, release_command(index))}")
                        continue
                    if running:
                        holders.append(f"slot={index}: held, its last job is not fully gone: {running}")
                        continue
                    with suppress(OSError): held_path(index).unlink(missing_ok=True)
                    lease.enter_context(legacy.pop_all())
                    lease.enter_context(slot.pop_all())
                    return fd, index, holders
    return None, None, holders


@contextmanager
def acquire_slot(poll_seconds, deadline, min_free_gb, max_load=None, *, executable,
                 strict_load=True, strict_slot=True, plan=None, in_line=False):
    # Retain the call signature for existing helpers; neither flag relaxes admission.
    # AIDEV-NOTE: the lock order is: line slot (heavy_lane), the shared side of the old suite lock, suite slot. Nothing
    # that holds a suite slot may start to wait for the line. `in_line` (the caller proved that it runs in a line
    # slot) must not wait for its turn here: the first in this queue may wait for the load that very line job makes,
    # and each would wait for the other. A waiter holds no slot and a holder waits for nothing, so any free slot will do.
    base = lock_base()
    base.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    next_notice = 0
    fd = index = record = None
    previous_owner = line = None
    if max_load is LINE_CHECK:
        import heavy_lane
        line = heavy_lane.LaneSlot("heavy-suite", [], notice)
    with ExitStack() as lease:
        if plan:
            plan.holders = lambda: [slot_budget(base, i) for i in range(slot_count())]
        with heavy_queue.waiting(base.with_name(base.name + ".queue"), poll_seconds, deadline, plan, SUITE_WAIT) as queue:
            initial = None
            if plan:
                deadline = plan.joined(queue, deadline)
                if max_load is not None and max_load is not LINE_CHECK:
                    try:
                        averages = os.getloadavg()
                    except OSError as error:
                        raise ValueError(f"load unavailable; refusing START: {error}") from error
                    if max_load < min(averages):
                        notice(f"WARNING max-load={max_load:g} below lowest 1/5/15-minute load={min(averages):g}")
                    if min_free_gb == 0:
                        initial = averages[0]
            while True:
                reason = "memory"
                try:
                    wait_for_memory(min_free_gb, poll_seconds, deadline)
                    if max_load is not None:
                        reason = "load"
                        wait_for_load(max_load, poll_seconds, deadline, True, initial)
                        initial = None
                        reason = "memory"
                        wait_for_memory(min_free_gb, poll_seconds, deadline)
                except OSError as error:
                    raise ValueError(f"load unavailable; refusing START: {error}") from error
                except WaitExpired as error:
                    context = plan.expiry(queue, reason) + " " if plan else ""
                    raise WaitExpired(f"{error} {context}{SUITE_WAIT}") from error

                summary = "waiting for the FIFO guard"
                with queue.locked(deadline=deadline) as locked:
                    if locked:
                        blocker = queue.blocking_ticket()
                        # A pause may have begun while this waited for memory. Asked before a slot is tried, so none is held.
                        paused = line.quiet_reason() if line else None
                        if blocker is not None and not in_line:
                            summary = str(blocker)
                        elif paused:
                            summary = paused
                        else:
                            fd, index, holders = try_slot(base, lease)
                            summary = "; ".join(holders)
                            if fd is not None:
                                if read_record(fd).get("state") in ("running", "waiting-load"):
                                    previous_owner = holder_status(fd)
                                record = {"pid": queue.pid, "pid_start": queue.pid_start, "slot": index,
                                          "state": "running", "started": time.time(), "executable": executable}
                                if plan:
                                    record["run_seconds"] = plan.run
                                write_record(fd, record)
                                queue.leave()
                                break

                now = time.monotonic()
                if now >= deadline:
                    context = plan.expiry(queue, "slot") if plan else ""
                    raise WaitExpired(f"slot wait timed out; refusing START ({summary}) {context} {SUITE_WAIT}")
                if now >= next_notice:
                    notice(f"WAIT {summary}")
                    next_notice = now + 30
                time.sleep(min(poll_seconds, deadline - now))
        if previous_owner is not None:
            notice(f"RECLAIMED previous record in slot={index} ({previous_owner})")
        yield fd, index, record


def write_record(fd, record):
    try:
        data = (json.dumps(record) + "\n").encode()
        os.lseek(fd, 0, os.SEEK_SET)
        written = os.write(fd, data)  # Over the old record: a disk that takes nothing leaves that one as it was.
        os.ftruncate(fd, written)
        if written != len(data): raise OSError(errno.ENOSPC, "short write")
    except OSError as error:
        notice(f"WARNING holder record unavailable{short_cause(error, ': ')}")


def held_path(index):
    """Named after the whole name of its slot's lock file: a note of no other lock, and no lock file, has this name."""
    base = lock_base()
    return base.with_name(f"{base.stem}.slot{index}{base.suffix}.held")


def release_command(index):
    moved = f"GOLEMS_HEAVY_LOCK={shlex.quote(str(lock_base().absolute()))} " if os.environ.get("GOLEMS_HEAVY_LOCK") else ""
    return moved + heavy_queue.release_command("heavy-suite.py", index)


class SlotHold:
    """Keeps a flock slot after this process. The kernel lock goes with it; the file beside the slot does not.

    The job's runner calls it while a cancel can only wait: before the job starts with the job's leader, and after
    the cleanup with what is left (None: nothing). The first note holds nothing by itself, so SIGKILL of the wrapper
    frees the slot as ever. It is there for a full disk: when the last hold cannot be written, it takes its place,
    which needs no new file, and holds the slot for every process in the job's session or with its marker.
    """
    def __init__(self, index):
        self.index, self.path, self.left = index, held_path(index), None
        self.first, self.noted = self.path.with_suffix(".first"), False

    def __call__(self, held, final=True):
        self.left = held
        if held is None:
            try:
                for path in (self.path, self.first): path.unlink(missing_ok=True)
            except OSError as error: notice(f"WARNING old hold not removed; the next waiter clears it{short_cause(error, ': ')}")
        elif not final:
            try: heavy_queue.write_held(None, self.first, held); self.noted = True
            except (OSError, ValueError) as error:
                with suppress(OSError): self.first.unlink(missing_ok=True)  # Never the note of an earlier job.
                notice(f"WARNING first note of the job not written{short_cause(error, ': ')}")
        else:
            try: heavy_queue.write_held(None, self.path, held)
            except (OSError, ValueError) as error:
                notice(heavy_queue.unwritten_line(self.index, held, error, self.fall_back(held)))
            else:
                with suppress(OSError): self.first.unlink(missing_ok=True)
                notice(heavy_queue.held_line(self.index, held, release_command(self.index)))

    def fall_back(self, held):
        """Put the first note in place, and say what the slot is kept for now."""
        try:
            if not self.noted: raise FileNotFoundError("no first note of this job")  # One left by an earlier job is not.
            os.rename(self.first, self.path)
            noted = set(heavy_queue.related_processes(held))
        except (OSError, proc.ProcIdentityUnavailable): noted = set()
        loose = [entry["pid"] for entry in held["processes"] if entry["pid"] not in noted]
        if noted and not loose:
            return ("The note from the job's start keeps the slot until they are gone. "
                    + heavy_queue.way_out(release_command(self.index), noted))
        return (f"The slot is NOT kept for pids={heavy_queue.shown_pids(loose)}: the next job can start beside them. "
                "If they are this job's, stop them before the next heavy job.")


def release_held(index, ignore):
    """Give up a held flock slot. Refuses while a process that was not named still holds it."""
    base = lock_base()
    try:
        with heavy_queue.open_fd(base.with_name(f"{base.stem}.slot{index}{base.suffix}"), os.O_RDWR) as fd:
            try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error: raise ValueError("the slot is in use") from error
            try:
                held = heavy_queue.read_held(None, held_path(index))
                if held is None: raise ValueError("the slot is not held")
                running = heavy_queue.still_running(held, release_command(index), ignore)
            except heavy_queue.UnreadableHold as error:
                if not error.damaged: raise
                running = ""  # Nothing in it can be checked: the person who runs this gives it up.
            if running: raise ValueError(f"not fully gone: {running}")
            held_path(index).unlink()
            notice(f"released held slot {index}; ignored pids: {','.join(map(str, sorted(ignore))) or 'none'}")
            return 0
    except (OSError, ValueError) as error:
        notice(f"release refused: {error}")
        return 75


def cap_list(value):
    return value if len(value) <= 200 else value[:100] + value[-100:]


def cap_record(record):
    """Cap diagnostic collections only; retain totals and cleanup authority."""
    result = {}
    for field, value in record.items():
        if isinstance(value, (list, dict)):
            result[field + "_total"] = len(value)
            if isinstance(value, dict):
                kept = dict(value.items() if len(value) <= 200 else
                            list(islice(value.items(), 100)) +
                            list(islice(value.items(), len(value) - 100, None)))
                if any(isinstance(v, list) for v in kept.values()):
                    result[field + "_totals"] = {k: len(v) for k, v in kept.items() if isinstance(v, list)}
                    kept = {k: cap_list(v) if isinstance(v, list) else v for k, v in kept.items()}
                value = kept
            else:
                value = cap_list(value)
        result[field] = value
    return result


def save_run(path, record):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(cap_record(record), stream, default=lambda value: value.hex())
    os.replace(temporary, path)


def save_inner_failure(record, tree, reason, survivors):
    try:
        directory = Path.home() / ".local/state/golems/runs"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700); directory.chmod(0o700)
        directory = directory / record["suite_id"]
        directory.mkdir(exist_ok=True, mode=0o700)
        birth = hashlib.sha256(json.dumps(record["wrapper_birth"], default=lambda value: value.hex()).encode()).hexdigest()[:16]
        path = directory / f"{record['suite_id']}.inner-{record['wrapper_pid']}-{birth}.json"
        save_run(path, dict(record, nested=True, reason=reason, cleanup="failed",
            members_seen=[vars(row) for row in tree.known.values()], members_seen_count=len(tree.known),
            signalled=tree.signalled, survivors=survivors, incomplete=sorted(tree.incomplete),
            identity_unavailable_reasons={str(k): v for k, v in tree.identity_reasons.items()},
            unattributed_marker_processes=list(tree.unattributed.values())))
    except Exception as error:
        notice(f"WARNING inner failure record unavailable{short_cause(error, ': ')}")


def inner_failure_pointer(suite_id):
    try:
        directory = Path.home() / ".local/state/golems/runs" / suite_id
        count = sum(1 for _ in directory.glob(f"{suite_id}.inner-*.json"))
    except Exception as error:
        notice(f"WARNING inner failure pointer unavailable{short_cause(error, ': ')}")
        return ""
    return f" inner_failures={count} (see {directory}/{suite_id}.inner-*.json)" if count else ""


class SuiteTree:
    def __init__(self, leader, suite_id, nested):
        self.leader, self.suite_id, self.nested = leader, suite_id.encode(), nested
        self.known = {} if leader is None else {(leader.pid, leader.start): leader}
        self.incomplete, self.signalled, self.unattributed = set(), [], {}
        self.identity_reasons = {}
        self.uid_filtered = set()

    REREAD_LIMIT = 8  # per scan: at most 8 x 2 x 5 ms of waiting, however many reads fail

    @staticmethod
    def reread(pid, attempts=2):
        # AIDEV-NOTE: never drop or skip an identity-unavailable entry on weaker evidence (Codex reviews 2026-11-02:
        # an unreadable member can start a detached, env-reset child that no lineage or marker scan links, and a
        # reused PID is a different process). scan() re-reads only KNOWN members and accepts the result only when it
        # is the same incarnation (birth key already in `known`); everything else stays fail-closed.
        for _ in range(attempts):
            runtime_wait(.005)
            try: observed = proc.identity(pid)
            except proc.ProcIdentityUnavailable: continue
            return observed
        return None

    @staticmethod
    def leader_alive(leader, rereads=2):
        # AIDEV-NOTE: one look that cannot be answered is retried, as for other known members. The last one still
        # raises: "unknown" must never read as "gone" (that would drop the leader's group from this scan, and a
        # child that detaches meanwhile could be lost), so the job stops instead.
        for _ in range(rereads):
            try: return proc.same_process(leader)
            except proc.ProcIdentityUnavailable: runtime_wait(.005)
        return proc.same_process(leader)

    def scan(self, markers=True, cleanup=False, watching=False, anchored_pgid=None):
        snapshot = proc.children_snapshot((self.leader.pgid, self.known)) if watching else proc.children_snapshot()
        # A verified foreign incarnation blocks cleanup while alive. Unknown
        # identity/lineage gaps remain sticky, even after the PID disappears.
        self.incomplete.difference_update(self.uid_filtered)
        self.uid_filtered.clear()
        rows = {pid: proc.ProcIdentity(pid, *row[:2], row[3], row[4], row[2]) for pid, row in snapshot.items()}
        leader = rows.get(self.leader.pid) if self.leader else None
        group_live = leader is not None and leader.key == self.leader.key and self.leader_alive(leader)
        # The unreaped session leader reserves its group even after its children are reparented.
        if self.leader and self.leader.pid == self.leader.pgid == anchored_pgid:
            leader, group_live = self.leader, True
        rereads = 0
        for pid, error in snapshot.unavailable.items():
            scoped_unknown = cleanup and ((group_live and error.pgid == leader.pgid) or
                any(key[0] == error.ppid for key in self.known))
            if error.reason != "gone" and (scoped_unknown or any(key[0] == pid for key in self.known)):
                if rereads < self.REREAD_LIMIT and any(key[0] == pid for key in self.known):
                    rereads += 1
                    observed = self.reread(pid)
                    if observed is not None and (observed.pid, observed.start) in self.known:
                        rows[pid] = observed; continue
                self.incomplete.add(f"identity-unavailable:{pid}")
                seen = self.identity_reasons.setdefault(pid, [])
                detail = {"reason": error.reason, "uid": error.uid}
                if detail not in seen: seen.append(detail)
        found = {}
        for _ in range(len(rows) + 1):
            changed = False
            for pid, row in rows.items():
                if pid <= 1 or pid in (os.getpid(), os.getppid()) or row.pgid == os.getpgrp():
                    continue
                key = (pid, row.start)
                parent = rows.get(row.ppid)
                lineage = parent is not None and (parent.pid, parent.start) in self.known and row.start >= parent.start
                proven = key in self.known or lineage or (group_live and row.pgid == leader.pgid and row.start >= leader.start)
                if proven:
                    if key not in self.known: self.known[key] = row; changed = True
                    if (row.uid, row.ruid) != (os.geteuid(), os.getuid()):
                        failure = f"uid-filtered:{pid}"
                        self.uid_filtered.add(failure)
                        self.incomplete.add(failure)
                    else: found[pid] = row
            if not changed: break
        if markers and not self.nested:
            for pid, row in rows.items():
                key = (pid, row.start)
                if key in self.known or row.uid != os.geteuid(): continue
                if proc.owned(pid, b"GOLEMS_HEAVY_SUITE_ID", self.suite_id) is True and proc.same_process(row):
                    self.unattributed[key] = {**vars(row), "status": "unattributed marker process (not signalled)"}
                    self.incomplete.add(f"unattributed marker process (not signalled):{pid}")
        return found

    def strays(self, markers=True):
        """Processes of the job that no scan ever linked to it; None when that cannot be told now."""
        if self.nested: return {}  # They carry the outer run's marker, and the outer run looks for them.
        leader = self.leader and [self.leader.pid, proc.birth_token(self.leader.start)]
        try: return heavy_queue.related_processes({"leader": leader, "suite_id": self.suite_id.decode() if markers else None})
        except proc.ProcIdentityUnavailable: return None

    def send(self, rows, signum):
        for row in rows.values():
            try:
                with proc.pinned_process(row) as fd:
                    if fd is None: os.kill(row.pid, signum)
                    else: signal.pidfd_send_signal(fd, signum)
                self.signalled.append({"pid": row.pid, "start": row.start, "signal": int(signum)})
            except ProcessLookupError: pass
            except (OSError, proc.ProcIdentityUnavailable):
                try:
                    current = proc.identity(row.pid)
                    if current is not None and current.start == row.start: self.incomplete.add(f"signal-unverified:{row.pid}")
                except proc.ProcIdentityUnavailable: self.incomplete.add(f"signal-unverified:{row.pid}")


def cleanup_tree(tree, child, grace, signum=None):
    start, empty = time.monotonic(), 0
    initial_group_signal = signum if signum is not None else signal.SIGTERM
    group_sent = None
    group_error = False
    rows, strays = {}, {}
    while time.monotonic() <= start + grace + 2:
        try:
            rows = tree.scan(cleanup=True, anchored_pgid=child.pid if child.returncode is None else None)
            # This direct child anchors the new session's group until poll() reaps it.
            # Never send to a numeric group after releasing that anchor.
            group_signal = signal.SIGKILL if time.monotonic() >= start + grace else initial_group_signal
            if (group_sent != group_signal and child.returncode is None and
                    tree.leader is not None and tree.leader.pid == child.pid):
                try:
                    os.killpg(child.pid, group_signal)
                    group_sent = group_signal
                    tree.signalled.append({"pid": child.pid, "start": tree.leader.start, "signal": int(group_signal), "group": True})
                except ProcessLookupError: pass
                except OSError: group_error = True
            # A child can start between the scan and TERM. Keep the anchor through the empty scans.
            empty = empty + 1 if not rows else 0
            if empty >= 2 and child.poll() is not None:
                # The scan looked for the marker. A child that left the group unseen, without one, still has the session.
                strays = {} if tree.incomplete else tree.strays(markers=False)
                if strays is None or strays: runtime_wait(.02); continue
                if group_error:
                    # A delivered TERM can leave only an unreaped zombie (Darwin EPERM).
                    # After reaping, signal zero only observes existence; never kill a reused group.
                    try: os.killpg(child.pid, 0)
                    except ProcessLookupError: pass
                    except OSError: tree.incomplete.add("group-signal-unverified")
                    else: tree.incomplete.add("group-signal-unverified")
                return not tree.incomplete, []
            if signum is not None: tree.send(rows, signum); signum = None
            tree.send(rows, signal.SIGKILL if time.monotonic() >= start + grace else signal.SIGTERM)
        except proc.ProcIdentityUnavailable: tree.incomplete.add("scan-unavailable")
        runtime_wait(.02)
    child.poll()
    tree.incomplete.update(["strays-unavailable"] if strays is None else
                           [f"unattributed process of the job (not signalled):{pid}" for pid in strays])
    return False, list(rows)


def job_hold(tree, child, suite_id):
    """A hold on every process known to the job, whether it still runs or not."""
    births = [(row.pid, proc.birth_token(row.start)) for row in tree.known.values()]
    seen = {pid for pid, _ in births}
    for pid in (*tree.identity_reasons, *([child.pid] if child.returncode is None else [])):
        if pid in seen: continue
        try: birth = proc.start_token(pid)
        except proc.ProcIdentityUnavailable: birth = None
        births.append((pid, birth))
    return {"suite_id": suite_id, "processes": [{"pid": pid, "birth": birth} for pid, birth in births],
            "leader": [child.pid, proc.birth_token(tree.leader.start) if tree.leader else None]}


def left_running(tree, child, suite_id):
    """After a failed cleanup: the hold for the job's slot, or None when nothing of the job is left.

    A failed cleanup alone holds nothing: often a member was only unreadable for a moment and is gone by now.
    """
    held = job_hold(tree, child, suite_id)
    held["processes"] = entries = [entry for entry in held["processes"] if heavy_queue.recorded_processes([entry])]
    try:
        related = heavy_queue.related_processes(held, {entry["pid"] for entry in entries})
        entries += [{"pid": pid, "birth": birth} for pid, birth in related.items()]
        if not entries: return None
    except proc.ProcIdentityUnavailable: pass  # Not known to be empty: the next waiter looks again.
    return held


def private_pipe():
    descriptors = []
    for fd in os.pipe():
        if fd < 3:
            replacement = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)
            os.close(fd); fd = replacement
        descriptors.append(fd)
    return descriptors


def verified_nested_admission():
    """A marker alone grants nothing: require the live outer receipt and ancestry.

    Returns the place whose slot is held, "line" or "suite", or False. GOLEMS_HEAVY_HOME only says where to look, for
    a caller with a HOME of its own, as HOME does without it. What is found there must still name a live holder that
    is an ancestor of this process."""
    try:
        home = Path(os.environ.get("GOLEMS_HEAVY_HOME") or Path.home())
        holder = int(os.environ["GOLEMS_HEAVY_SUITE_HELD"])
        suite_id = os.environ.get("GOLEMS_HEAVY_SUITE_ID", "")
        if holder <= 1 or re.fullmatch(r"[0-9a-f]{32}", suite_id) is None:
            return False
        path = home / ".local/state/golems/runs" / (suite_id + ".json")
        with heavy_queue.open_fd(path, os.O_RDONLY | os.O_NONBLOCK) as fd:
            record = json.loads(os.pread(fd, 65536, 0))
        if (record.get("suite_id") != suite_id or record.get("wrapper_pid") != holder
                or "reason" in record):
            return False
        slot = record.get("slot")
        if type(slot) is int and 0 <= slot < 8:
            base = lock_base()
            with heavy_queue.open_fd(base.with_name(f"{base.stem}.slot{slot}{base.suffix}"), os.O_RDWR) as fd:
                owner = read_record(fd)
                if owner.get("pid") != holder or owner.get("state") != "running":
                    return False
                if heavy_queue.identity_status(holder, owner.get("pid_start")) != "live":
                    return False
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    return False
        elif isinstance(slot, str) and re.fullmatch(r"\.m[14]-heavy(?:-2)?\.lock", slot):
            with heavy_queue.open_fd(home / slot, os.O_RDONLY | os.O_DIRECTORY) as directory:
                with heavy_queue.open_fd("owner", os.O_RDONLY | os.O_NONBLOCK, dir_fd=directory) as fd:
                    owner = dict(line.split("=", 1) for line in os.pread(fd, 4096, 0).decode().splitlines())
            if owner.get("pid") != str(holder) or heavy_queue.identity_status(holder, owner.get("pid_start")) != "live":
                return False
        else:
            return False
        chain, pid = [], os.getppid()
        for _ in range(64):
            row = proc.identity(pid)
            if row is None or (row.uid, row.ruid) != (os.geteuid(), os.getuid()):
                return False
            if chain and chain[-1].start < row.start:
                return False
            chain.append(row)
            if pid == holder:
                birth = json.loads(json.dumps(row.start, default=lambda value: value.hex()))
                return (record.get("wrapper_birth") == birth
                        and all(proc.same_process(ancestor) for ancestor in chain)
                        and ("suite" if type(slot) is int else "line"))
            if row.ppid <= 1 or row.ppid in {ancestor.pid for ancestor in chain}:
                return False
            pid = row.ppid
    except (KeyError, OSError, ValueError, TypeError, AttributeError, proc.ProcIdentityUnavailable):
        return False
    return False


def run_command(command, timeout=DEFAULT_TIMEOUT_SECONDS, grace=DEFAULT_KILL_GRACE_SECONDS, slot=None, limit_gb=None, lane="heavy-suite", keep=None,
                record_required=False, job=None, only_watch=False, whole_mac=False):
    # AIDEV-NOTE: `only_watch` (--in-line): the job may be in the middle of an install, and it had no limits before it
    # took a slot. So a limit, or a look at its processes that fails, is one warning line and never stops it.
    # AIDEV-NOTE: `record_required` (heavy-run): once a job has left a lane slot dead, only this run record lets
    # `--release-dead` free it, so the job does not start without one. The save that counts is the one with the
    # leader's group, made while the gate is still shut; the save before it may fail.
    # AIDEV-NOTE: `keep(hold, final)` stores what holds the caller's slot. It is only called while the handlers below
    # are in place, where a cancel just waits in `pending`: nothing can come between "this job left something" and
    # the hold on disk. Never move that step to the caller, who gets its own raising handlers back.
    # AIDEV-NOTE: record writes remain best-effort for this command; cleanup uses
    # live process state. Nested admission requires the outer active record and
    # refuses reuse if it cannot read or corroborate it with live slot ownership.
    log_file = None
    if limit_gb is not None:
        import heavy_watchdog as watchdog
        log_file = watchdog.log_path()  # Once, before the job starts: never a sysctl per event.
    record_warning = False
    def outer_record(action, *args):
        nonlocal record_warning
        try:
            action(*args)
        except Exception as error:
            if not record_warning:
                notice(f"WARNING outer record unavailable{short_cause(error, ': ')}")
                record_warning = True

    def settle(ok):
        nonlocal settled
        settled = True
        if keep is None: return
        members = tree or SuiteTree(None, suite_id, nested)
        try: held = None if ok else left_running(members, child, suite_id)
        except Exception as error:
            notice(f"WARNING cannot tell what is left of the job{short_cause(error, ': ')}")
            held = job_hold(members, child, suite_id)
        keep(held)

    def unsaved():
        """Save the run record. True when it is required and could not be saved: the caller then gives the slot back."""
        if not record_required:
            outer_record(save_run, path, record)
            return False
        try: save_run(path, record)
        except Exception as error:
            notice(f"REFUSED START: the run record could not be saved{short_cause(error, ': ')}; the disk may be full. "
                   f"The job did not start and its slot is given back (suite_id={suite_id})")
            outer_record(lambda: path.unlink(missing_ok=True))
            return True
        return False

    warned = set()
    def watch():
        nonlocal next_memory, peak, incomplete_memory
        def warn(kind, text):
            if kind not in warned: notice(f"WARNING {text}; the job goes on (suite_id={suite_id})")
            warned.add(kind)
        if time.monotonic() >= deadline: warn("time", f"the job runs longer than {timeout:g}s")
        try:
            tree.scan(markers=False, watching=True)
            if time.monotonic() < next_memory: return
            next_memory = time.monotonic() + 2
            try: total = watchdog.measure(tree)[0]
            except watchdog.ReadingFailed as error: total, incomplete_memory = error.total, True
            peak = max(peak or 0, total)
            if total > limit_gb * 1024**3: warn("memory", f"the job uses {total / 1024**3:.2f}GiB, more than {limit_gb:g}GiB")
        except Exception as error:
            incomplete_memory = True
            warn("look", f"cannot look at the processes of the job{short_cause(error, ': ')}")

    settled = False
    child, pending, tree, path = None, [], None, None
    gate_read = gate_write = status_read = status_write = None
    suite_id = os.environ.get("GOLEMS_HEAVY_SUITE_ID", "")
    # A whole-Mac command is always the outer job and must save its own receipt.
    nested = not whole_mac and re.fullmatch(r"[0-9a-f]{32}", suite_id) is not None
    suite_id = suite_id if nested else uuid.uuid4().hex
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, lambda sig, frame: pending.append(sig)) for sig in signals}
    previous_sigchld = None
    result, reason, ok = 70, "supervision-unavailable", False
    peak, incomplete_memory = None, False
    try:
        owner, wrapper = proc.identity(os.getppid()), proc.identity(os.getpid())
        if owner is None or wrapper is None: raise proc.ProcIdentityUnavailable("owner unavailable")
        record = dict(suite_id=suite_id, slot=slot, owner_pid=owner.pid, owner_birth=owner.start, wrapper_pid=wrapper.pid,
            wrapper_birth=wrapper.start, leader_pid=None, leader_birth=None, pgid=None, wall_limit_s=timeout,
            cmd_sha256=hashlib.sha256(os.fsencode(" ".join(command))).hexdigest(), cwd=os.getcwd(), started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        if whole_mac:
            record["whole_mac"] = True  # Keep the primary slot scalar for older nested callers.
        if not nested:
            directory = Path.home() / ".local/state/golems/runs"
            def prepare_directory():
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                directory.chmod(0o700)
            outer_record(prepare_directory)
            path = directory / (suite_id + ".json"); outer_record(save_run, path, record)
        if pending: raise InterruptedError()
        gate_read, gate_write = private_pipe()
        status_read, status_write = private_pipe()
        os.set_blocking(status_read, False)
        bootstrap = """import os,subprocess,sys,signal
signal.signal(signal.SIGTERM, lambda *_: None)
signal.signal(signal.SIGINT, lambda *_: None)
signal.signal(signal.SIGHUP, lambda *_: None)
control, status = map(int, sys.argv[1:3])
if os.read(control, 1) != b"1": sys.exit(125)
try: result = subprocess.call(sys.argv[3:], close_fds=True)
except OSError: result = 2
try: os.write(status, str(result).encode() + b"\\n")
except BrokenPipeError: pass
os.close(status)
os.read(control, 1)
"""
        if limit_gb is None:
            bootstrap = bootstrap.replace("signal.signal(signal.SIGTERM, lambda *_: None)", "").replace("signal.signal(signal.SIGINT, lambda *_: None)", "").replace("signal.signal(signal.SIGHUP, lambda *_: None)", "")
        # Neither cleanup can reserve a group number if the caller auto-reaps the leader.
        previous_sigchld = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        child = subprocess.Popen([sys.executable, "-c", bootstrap, str(gate_read), str(status_write), *command],
            pass_fds=(gate_read, status_write), start_new_session=True, close_fds=True, env={**os.environ,
            **({} if nested else {"GOLEMS_HEAVY_HOME": str(Path.home())}),
            "GOLEMS_HEAVY_SUITE_HELD": os.environ.get("GOLEMS_HEAVY_SUITE_HELD", str(os.getpid())) if nested else str(os.getpid()),
            "GOLEMS_HEAVY_SUITE_ID": suite_id, "GOLEMS_HEAVY_RUN_ID": suite_id})
        # A failed close may already have freed the descriptor. Never retry it in finally.
        fd, gate_read = gate_read, None
        os.close(fd)
        fd, status_write = status_write, None
        os.close(fd)
        leader = proc.identity(child.pid)
        if leader is None: raise proc.ProcIdentityUnavailable("leader unavailable")
        tree = SuiteTree(leader, suite_id, nested)
        if keep is not None and not whole_mac: keep(job_hold(tree, child, suite_id), final=False)
        record.update(leader_pid=child.pid, leader_birth=leader.start if leader else None, pgid=child.pid)
        if path and unsaved():
            reason = "start-refused"
            os.write(gate_write, b"0")  # Anything but "1": the waiting leader exits 125 without starting the job.
            child.wait()
            settle(True)
            return 75
        if whole_mac:
            # Remove provisional holds only with the receipt on disk and the launch gate shut.
            keep(job_hold(tree, child, suite_id), final=False)
        deadline = time.monotonic() + timeout
        # AIDEV-NOTE: a job cancelled before this check never runs: the gate stays shut, and the loop below reports
        # the cancel and cleans up the waiting child. The signals are held across the check and the write, so no
        # handler can run between them; one that arrives in between cancels a job that has started. No child is
        # made in here, so none inherits the mask. Signals the caller had blocked itself are not ours to act on.
        caller_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        try:
            held = signal.sigpending().intersection(signals).difference(caller_mask)
            launch = not pending and not held
            if launch:
                os.write(gate_write, b"1")
                if job is not None: job["start"] = time.time()
        finally: signal.pthread_sigmask(signal.SIG_SETMASK, caller_mask)
        if launch and not nested:
            notice(f"SUITE START pid={os.getpid()} slot={slot} suite_id={suite_id} timeout={timeout:g}")
        next_memory = 0
        readings = watchdog.ReadingGuard(lane, log_file=log_file) if limit_gb is not None else None
        while True:
            if only_watch: watch()
            elif limit_gb is not None and time.monotonic() >= next_memory:
                # AIDEV-NOTE: a failed memory reading is tolerated by ReadingGuard's rule. A failed tree.scan (raised
                # by measure or below) still stops the job: scan is the only lineage capture, so a gap can lose a
                # child that detaches while its parent exits, and cleanup could then report ok with an escapee alive.
                # Per-PID inspection failures never raise from scan (they are retried or marked incomplete); only a
                # whole enumeration failing, or the leader check failing on every retry, does, and that needs no new process.
                try:
                    total, memory = watchdog.measure(tree)
                    failure = None
                except watchdog.ReadingFailed as error:
                    total, memory, failure = error.total, error.rows, error
                next_memory = time.monotonic() + 2
                if job is not None:
                    incomplete_memory |= failure is not None
                    peak = max(peak or 0, total)
                if total > limit_gb * 1024**3:
                    if failure is not None: readings.failed(failure, over_limit=True)
                    result = watchdog.log_limit(lane, total, memory, child.pid, log_file)
                    reason = "memory-limit"
                    break
                if failure is None: readings.good()
                elif readings.failed(failure):
                    result, reason = 70, "memory-unreadable"
                    break
            if not only_watch: tree.scan(markers=False, watching=True)  # Keep the 20 ms beat even after a long quiet spell.
            try: message = os.read(status_read, 64)
            except BlockingIOError: message = None
            status = int(message) if message else None
            if pending: result, reason = 128 + pending[0], "cancelled"; break
            if status is not None:
                if job is not None and status < 0: job["signal"] = -status
                result, reason = status if status >= 0 else 128 - status, "child-exit"
                # 75 from here means "never got a slot". The scripts behind --in-line keep to that; another command does not.
                if result == 75 and not only_watch:
                    notice(f"the command itself exited 75; reported as 1, a failure (suite_id={suite_id})")
                    result = 1
                break
            if message == b"" or (limit_gb is None and child.poll() is not None):
                raise proc.ProcIdentityUnavailable("suite leader exited without command status")
            if time.monotonic() >= deadline and not only_watch:
                result, reason = 124, "timeout"
                if not nested: notice(f"TIMEOUT after {timeout:g}s; terminating suite process tree (suite_id={suite_id})")
                break
            runtime_wait(.02 if only_watch else min(.02, max(0, deadline - time.monotonic())))
        ok, survivors = (watchdog.cleanup_group if limit_gb is not None else cleanup_tree)(tree, child, grace, pending[0] if pending else None)
        settle(ok)
        if not ok:
            unverified = sorted(tree.incomplete)
            reasons = ','.join(unverified[:5]) + (',...' if len(unverified) > 5 else '')
            notice(f"CLEANUP FAILED; suite process tree remains or is unverifiable (suite_id={suite_id}) incomplete={reasons}")
            if result == 0:
                result = 70
                if limit_gb is not None:
                    watchdog.write_event(lane, f"CLEANUP_FAILED exit=70 survivors={len(survivors)} "
                        f"incomplete={reasons}", log_file)
        if pending and reason != "timeout": result, reason = 128 + pending[0], "cancelled"
        if nested and not ok: save_inner_failure(record, tree, reason, survivors)
        if path:
            record.update(reason=reason, cleanup="ok" if ok else "failed", members_seen=[vars(row) for row in tree.known.values()],
                signalled=tree.signalled, survivors=survivors, incomplete=sorted(tree.incomplete), identity_unavailable_reasons={str(k): v for k, v in tree.identity_reasons.items()},
                unattributed_marker_processes=list(tree.unattributed.values()))
            outer_record(save_run, path, record)
            outer_record(save_run, path.with_suffix(".cleanup.json"), record)
            if ok: outer_record(lambda: path.unlink(missing_ok=True))
        if not nested: notice(f"SUITE DONE pid={os.getpid()} slot={slot} suite_id={suite_id} exit={result} reason={reason} cleanup={'ok' if ok else 'failed'}{inner_failure_pointer(suite_id)}")
    except BaseException as error:
        if limit_gb is None and not isinstance(error, (OSError, ValueError, subprocess.SubprocessError, proc.ProcIdentityUnavailable)):
            raise
        if limit_gb is not None:
            result, reason = 70, 'supervision-unavailable'
            if not pending:  # A pending signal returns 128+N, not 70.
                try: watchdog.write_event(lane, f"SUPERVISION_UNAVAILABLE exit=70 error={watchdog.describe(error)}", log_file)
                except Exception: pass  # Never let the record of a stop block its cleanup.
        # Signals only fill `pending` here, so nothing raised while naming may skip the notice and the cleanup.
        try: cause = short_cause(error)
        except BaseException: cause = ""
        notice(("supervision unavailable; refusing START" if child is None else "CLEANUP FAILED; supervision unavailable")
               + (f"; cause={cause} suite_id={suite_id}" if cause else ""))
        if child is not None:
            if cause: record["cause"] = cause  # Saved beside `reason` by both record writers below.
            tree = tree or SuiteTree(None, suite_id, nested)
            tree.incomplete.add("supervision-unavailable")
            ok, survivors = (watchdog.cleanup_group if limit_gb is not None else cleanup_tree)(tree, child, grace)
            settle(ok)
            # The record names the cancel, as the exit status does. The lost supervision stays in `incomplete`, and
            # cleanup stays failed.
            if pending and reason != "timeout": reason = "cancelled"
            if nested: save_inner_failure(record, tree, reason, survivors)
            if path:
                record.update(reason=reason, cleanup="failed", members_seen=[vars(row) for row in tree.known.values()],
                    signalled=tree.signalled, survivors=survivors, incomplete=sorted(tree.incomplete), identity_unavailable_reasons={str(k): v for k, v in tree.identity_reasons.items()},
                    unattributed_marker_processes=list(tree.unattributed.values()))
                outer_record(save_run, path, record)
        elif path: outer_record(lambda: path.unlink(missing_ok=True))
    finally:
        try:
            if child is not None and not settled: settle(False)  # The cleanup itself broke: nobody stopped the job.
        finally:
            if previous_sigchld is not None:
                signal.signal(signal.SIGCHLD, previous_sigchld)
            for fd in (gate_read, gate_write, status_read, status_write):
                try:
                    if fd is not None: os.close(fd)
                except OSError as error:
                    notice(f"WARNING suite pipe close failed: {error}")
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
            for sig in signal.sigpending().intersection(signals).difference(mask):
                pending.append(sig); signal.sigwait({sig})
            if job is not None:
                if pending and reason != "timeout":
                    job["signal"], reason = pending[0], "cancelled"
                job.update(reason="cleanup-failed" if reason == "child-exit" and not ok else reason,
                           peak_bytes=None if incomplete_memory else peak)
            for sig, handler in previous.items(): signal.signal(sig, handler)
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    return result if reason == "timeout" or not pending else 128 + pending[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag, env, default in (("max-load", "MAX_LOAD", None), ("poll-seconds", "POLL_SECONDS", "5"), ("max-wait-seconds", "MAX_WAIT_SECONDS", None), ("min-free-gb", "MIN_FREE_GB", "6")):
        parser.add_argument("--" + flag, type=float, default=os.environ.get("GOLEMS_HEAVY_" + env, default))
    for flag, default in (("timeout-seconds", str(DEFAULT_TIMEOUT_SECONDS)), ("kill-grace-seconds", str(DEFAULT_KILL_GRACE_SECONDS))):
        parser.add_argument("--" + flag, default=os.environ.get("GOLEMS_HEAVY_" + flag.upper().replace("-", "_"), default))
    parser.add_argument("--lane-slots", action="store_true", help="use one lane mkdir slot instead of flock admission")
    parser.add_argument("--whole-mac", action="store_true", help="wait in FIFO order for all local lane slots together")
    parser.add_argument("--in-line", action="store_true", help="hold one heavy-run slot for the command where this machine has "
                        "the line; without a command: exit 0 if none is needed here (no line, or already inside a slot)")
    parser.add_argument("--release-dead", metavar="SLOT", help="release a verified dead lane slot (heavy-run) or a held slot number (heavy-suite.py)")
    parser.add_argument("--ignore-pids", metavar="PID,PID[@STAMP]", help="with --release-dead: paste the list printed after inspecting the processes")
    parser.add_argument("--limit-gb", type=float)
    parser.add_argument("--max-wait", dest="max_wait_seconds", type=float, default=argparse.SUPPRESS)
    parser.add_argument("--lane")
    parser.add_argument("--records", action="store_true", help="summarize completed lane jobs")
    parser.add_argument("--line", action="store_true", help="show running and waiting lanes")
    parser.add_argument("--json", action="store_true", help="show --line as one JSON object")
    parser.add_argument("--since", type=float, metavar="HOURS")
    parser.add_argument("--quiet-until", metavar="HH:MM|MINUTES", help="pause heavy-run starts on this Mac")
    parser.add_argument("--why", help="reason for --quiet-until")
    parser.add_argument("--quiet-end", action="store_true", help="resume heavy-run starts")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    explicit_wait = args.max_wait_seconds
    if args.max_wait_seconds is None:
        args.max_wait_seconds = DEFAULT_MAX_WAIT_SECONDS
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.whole_mac and (not args.lane_slots or args.in_line or not command):
        parser.error("use heavy-run --whole-mac with a command, outside --in-line")
    if args.lane is None:
        args.lane = "unnamed-suite" if command else "heavy-suite"
    if args.line or args.json:
        if (not args.line or not args.lane_slots or command or args.records or args.quiet_end
                or any(x is not None for x in (args.since, args.quiet_until, args.why, args.release_dead, args.ignore_pids))):
            parser.error("use heavy-run --line [--json] alone")
        import heavy_lane
        return heavy_lane.show_line(args.json)
    if args.records or args.since is not None:
        if (not args.records or not args.lane_slots or command or args.quiet_end
                or any(x is not None for x in (args.quiet_until, args.why, args.release_dead, args.ignore_pids))
                or args.since is not None and not (0 < args.since < math.inf)):
            parser.error("use heavy-run --records [--since HOURS] alone with positive hours")
        import heavy_records
        import heavy_watchdog
        try:
            heavy_records.report(Path.home() / f".{heavy_watchdog.lane_host()}-heavy.jsonl", args.since)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.error(str(error))
        return 0
    if args.quiet_end or args.quiet_until is not None or args.why is not None:
        if (not args.lane_slots or command or args.release_dead is not None or args.ignore_pids is not None
                or args.quiet_end != (args.quiet_until is None) or args.quiet_end != (args.why is None)):
            parser.error("use heavy-run --quiet-until HH:MM|MINUTES --why TEXT or heavy-run --quiet-end alone")
        import heavy_lane
        try:
            notice(heavy_lane.set_quiet(args.quiet_until, args.why, args.lane))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            parser.error(str(error))
        return 0
    pids, separator, stamp = (args.ignore_pids or "").partition("@")
    if args.ignore_pids is not None and (args.release_dead is None or
                                         not re.fullmatch(r"[0-9]{1,10}(,[0-9]{1,10})*", pids) or
                                         separator and not (args.lane_slots and re.fullmatch(r"[a-f0-9]{64}", stamp))):
        parser.error("--ignore-pids takes PIDs separated by commas, and only with --release-dead")
    if args.release_dead is not None:
        if command or not (args.lane_slots or re.fullmatch(r"[0-7]", args.release_dead)):
            parser.error("--release-dead accepts only a slot name (heavy-run) or a slot number 0-7 (heavy-suite.py)")
        ignore = frozenset(map(int, pids.split(","))) if pids else frozenset()
        if not args.lane_slots: return release_held(int(args.release_dead), ignore)
        import heavy_lane
        return heavy_lane.release_dead(args.release_dead, notice, ignore, stamp)
    if args.in_line:
        import heavy_lane
        go_on = not heavy_lane.has_line()  # First: without a line, nesting is what it was before there was one.
        if not go_on and os.environ.get("GOLEMS_HEAVY_SUITE_HELD"):
            place = verified_nested_admission()
            if place != "line":
                if command: notice("this runs in a suite slot, and nothing in one may wait for the heavy line; refusing "
                                   "START: start it outside of heavy-suite.py" if place else
                                   "unverified nested admission; refusing START")
                return 75
            go_on = True
        if not command: return 0 if go_on else 1
        if go_on: os.execvp(command[0], command)
        args.lane_slots, args.limit_gb = True, args.limit_gb or 8
    if not command:
        parser.error("provide a command after --")
    for flag, positive in (("timeout_seconds", True), ("kill_grace_seconds", False)):
        try:
            value = float(getattr(args, flag))
            if not math.isfinite(value) or value < 0 or (positive and value == 0): raise ValueError()
        except ValueError:
            notice(f"invalid {flag.replace('_', '-')}; expected a finite number {'> 0' if positive else '>= 0'}; refusing START")
            return 2
        setattr(args, flag, value)
    if args.limit_gb is not None and (not math.isfinite(args.limit_gb) or args.limit_gb <= 0):
        parser.error("limit-gb must be finite and positive")
    job = dict(lane=args.lane, slot=None, start=None, signal=None, peak_bytes=None,
               reason="admission-failed") if args.lane_slots else None
    def run(slot=None, keep=None):
        if job is not None: job["slot"] = slot
        with (cleanup_kept_out(args.poll_seconds, time.monotonic() + args.max_wait_seconds) if args.in_line
              else nullcontext()):
            return run_command(command, args.timeout_seconds, args.kill_grace_seconds, slot, args.limit_gb, args.lane, keep,
                               record_required=args.lane_slots, job=job, only_watch=args.in_line, whole_mac=args.whole_mac)
    if (os.environ.get("GOLEMS_HEAVY_PRE_PUSH") == "1"
            and sys.stdin is not None and not sys.stdin.isatty()):
        updates = [line.split() for line in sys.stdin.buffer]
        if updates and all(len(fields) == 4 and fields[1] in (b"0" * 40, b"0" * 64)
                           for fields in updates):
            notice("SKIP delete-only push: no code to test")
            return 0
    if os.environ.get("GOLEMS_HEAVY_FORCE") == "1":
        notice("refusing FORCE admission bypass; refusing START")
        return 75
    if not math.isfinite(args.min_free_gb) or args.min_free_gb < 0:
        notice("invalid min-free-gb; refusing START")
        return 75
    for value, name, minimum in ((args.max_load, "max-load", 0), (args.poll_seconds, "poll-seconds", 0), (args.max_wait_seconds, "max-wait-seconds", 0)):
        if value is None: continue  # No load limit was set: load_limit picks it below.
        if not math.isfinite(value) or value < minimum or (name == "poll-seconds" and value == 0):
            notice(f"invalid {name}; refusing START")
            return 75
    if os.environ.get("GOLEMS_HEAVY_SUITE_HELD"):
        if args.lane_slots:
            notice("lane admission refuses nesting inside an existing heavy suite")
            return 75
        if not verified_nested_admission():
            notice("unverified nested admission; refusing START")
            return 75
        return run()
    plan = heavy_queue.WaitPlan(args.timeout_seconds + args.kill_grace_seconds,
                                DEFAULT_MAX_WAIT_SECONDS, explicit_wait, notice, whole_mac=args.whole_mac)
    deadline = time.monotonic() + args.max_wait_seconds
    if args.lane_slots:
        import heavy_lane
        if args.limit_gb is None:
            notice("lane admission requires a memory watchdog")
            return 75
        return heavy_lane.run(args.lane, command, args.poll_seconds, deadline, run, notice, plan, job)
    try:
        with ExitStack() as lease:
            try:
                fd, index, record = lease.enter_context(acquire_slot(
                    args.poll_seconds, deadline, args.min_free_gb, load_limit(args.max_load),
                    executable=Path(command[0]).name, plan=plan))
            except OSError as error:
                raise ValueError(f"lock unavailable; refusing START: {error}") from error
            hold = SlotHold(index)
            result = run(index, hold)
            if fd is not None and hold.left is None:
                write_record(fd, {**record, "state": "done", "exit_code": result})
            return result
    except ValueError as error:
        notice(f"WAIT EXPIRED: {error}" if isinstance(error, WaitExpired) else str(error))
        return 75


def exit_for_signal(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, exit_for_signal)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except OSError as error:
        notice(f"suite command failed: {error}")
        raise SystemExit(2)
