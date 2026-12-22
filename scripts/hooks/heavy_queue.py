"""FIFO registration and admission for cooperating local slot users."""
from contextlib import contextmanager, ExitStack, suppress
import fcntl
import os
import re
import stat
import time
from typing import NamedTuple
import uuid

import proc_identity as proc


START_TOKEN = r"v2:(?:darwin:[0-9]+\.[0-9]{6}|linux:[a-f0-9]+:[0-9]+)"
TICKET = re.compile(rf"([0-9]{{20}})-([0-9]{{1,10}})-({START_TOKEN})-[a-f0-9]{{32}}\.ticket")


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


@contextmanager
def open_fd(path, flags, *, dir_fd=None):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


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

    def tickets(self):
        try:
            names = os.listdir(self.directory)
        except OSError as error:
            raise ValueError(f"FIFO tickets unavailable; refusing START: {error}") from error
        for name in sorted(names):
            if not name.endswith(".ticket"):
                continue
            match = TICKET.fullmatch(name)
            if match is None or not 0 < int(match[2]) <= 2**31 - 1:
                raise ValueError("malformed FIFO ticket; refusing START")
            yield name, int(match[1]), int(match[2]), match[3]

    def register(self, poll, deadline):
        while True:
            with self.locked() as locked:
                if locked:
                    last = max((seq for _, seq, _, _ in self.tickets()), default=0)
                    self.ticket = f"{last + 1:020d}-{self.pid}-{self.pid_start}-{uuid.uuid4().hex}.ticket"
                    os.mkdir(self.ticket, 0o700, dir_fd=self.directory)
                    return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("FIFO registration timed out; refusing START")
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

    def leave(self):
        if self.ticket is not None:
            self.remove(self.ticket)
            self.ticket = None


@contextmanager
def waiting(path, poll, deadline):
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
                queue.register(poll, deadline)
            except OSError as error:
                raise ValueError(f"FIFO registration unavailable; refusing START: {error}") from error
            yield queue
        except BaseException:
            with suppress(ValueError):
                queue.leave()
            raise
        else:
            queue.leave()
