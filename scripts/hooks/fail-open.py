#!/usr/bin/env python3
"""Launcher for golems Python hooks; policy gates opt into fail-closed.

Usage (as registered by scripts/hooks/install-hooks.mjs):
    <pinned python3> -I -B ~/.claude/hooks/golems-fail-open.py <hook.py> [args...]
    <pinned python3> -I -B ~/.claude/hooks/golems-fail-open.py --fail-closed [--client] [--budget <s>] <hook.py> [args...]

Imports: hooks live in a same-UID tree, so nothing planted beside a hook may
stand in for the stdlib. The launcher preloads runpy's lazy imports, then adds
the hook's dir LAST on sys.path (never first). -I drops PYTHONPATH and user
site; -B keeps hooks from writing bytecode into the tree. The Codex adapter
(codex-policy-hook.py) runs each policy child through this launcher the same
way; there, the launcher's exit 0 + stderr line is a denial, never an allow.

Claude Code treats exit 2 as a block, and `python3 missing.py` exits 2, so a
hook whose file vanished (hooks-live moved, a link dangles) would block every
matching tool call. This launcher turns every infrastructure or harness failure
that is not the hook's own decision into exit 0 plus ONE stderr line:
  - target missing            -> exit 0
  - import / syntax / runtime -> exit 0
  - the hook's own sys.exit() -> passed through unchanged (a deliberate block
    stays a block)

With --fail-closed, missing/unreadable/broken hooks, unexpected exit statuses
and a crash of this launcher itself deny with a static recovery hint. --client
selects the release repair command instead of the owner checkout command. Output
from a failed hook is discarded so partial JSON, target paths and exception
values cannot leak into that denial. Successful allow (0) and deliberate block
(2) retain their output and status. --budget <s> adds a watchdog: the hook
runs in a forked child in its own process group, and if it has not finished
within <s> seconds the whole group is SIGKILLed and a static "took too long,
retry" denial is emitted (no reinstall hint: the hook ran, it was slow). A harness hook timeout does not block (Claude Code), so the installer
registers budget = manifest timeout - 1 s. The policy gates opt in via the
host manifest (#488): tmp-block, heredoc-guard, secret-read-guard, git-guardian pre_tool_use, human-confirm. A failure before this file
runs (interpreter missing, launcher unparseable) is the installer's /bin/sh
guard's to deny (install-hooks.mjs failClosedCommand).

AIDEV-NOTE: this file is installed as a COPY on purpose (every other hook is a
symlink into hooks-live). It must still run when hooks-live is missing, and it
holds no command-classification policy. --status compares it byte-for-byte
with this source; a missing or broken launcher itself cannot enforce a gate.
"""

import os
import sys
import time

# AIDEV-NOTE: everything else this launcher needs is imported where it is used, and
# today's path (run_inline) imports it before a hook dir joins sys.path. The helper
# path imports only builtin modules (_socket, marshal), so asking the helper costs
# little more than starting Python.

FAIL_CLOSED_PROTOCOL = 2  # 2: --budget watchdog
REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
CLIENT_REPAIR_REASON = "Blocked: a golems safety check couldn't run. Ask the lead to reinstall the hooks."
# The --budget watchdog fired: the check ran but took too long, which on a loaded
# machine is far more often load than a broken install. Reinstalling would not help.
SLOW_REASON = ("Blocked: a golems safety check took too long and was stopped (often a busy machine). "
               "Retry the command in a minute.")
# Read before main() rewrites sys.argv, so a launcher crash still knows its mode.
FAIL_CLOSED = sys.argv[1:2] == ["--fail-closed"]
CLIENT_INSTALL = sys.argv[1:3] == ["--fail-closed", "--client"]

# Fast path (guard-helper.py): ask the helper of this guard's release folder first. Any
# doubt before the helper may have started the guard, and the guard runs here as before.
#
# One question, in order (the --budget watchdog has already forked; all of it runs inside
# the watched child, so a hung stdin, helper or guard ends in the SLOW denial at the budget):
#   1. read stdin, connect, send the question;
#   2. the helper checks it and says READY; wait for that at most READY_WAIT (with --budget
#      at most a quarter of it). No READY in time: close, mark the socket, run the guard here.
#      The helper starts a guard only on GO, so it has not started this one and never will;
#   3. say GO, then wait for the answer as long as the row allows (its budget, or as today
#      until the harness stops it). After GO the guard never runs here: a connection that
#      ends without an answer is a guard that died (a fail-closed row denies), and it marks
#      the socket so that the next question runs here;
#   4. when this process goes away, the helper stops that guard and its process group.
HELPER_NAME = "guard-helper.py"
HELPER_PROTOCOL = 2
READY_WAIT = 1.0  # seconds
READY, GO = b"R", b"G"
START_EVERY = 10.0  # seconds: at most one helper start per release in this time
DIED = ("died",)  # _ask_helper: the helper had GO but sent no answer


def _warn(message):
    print(f"golems-fail-open: {message} (allowing)".replace("\n", " "), file=sys.stderr)


def _block(reason=None):
    import json
    reason = reason or (CLIENT_REPAIR_REASON if CLIENT_INSTALL else REPAIR_REASON)
    print(json.dumps({"decision": "block", "reason": reason, "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}, separators=(",", ":")))
    return 2


def _scrub_path(hook_dir):
    """Put the hook's dir LAST on sys.path and drop the launcher's own dir.

    AIDEV-NOTE: no hook dir is ever FIRST on sys.path. Sibling imports still
    resolve from the real file's dir, but the stdlib always wins over anything
    planted beside a hook. Without -I, sys.path[0] is this launcher's own dir
    (the hooks dir of links). The scrub is by value, not by flag: the launcher
    must run on any Python >= 3.9 (legacy bare-python3 seats; the installer
    pins >= 3.11), and sys.flags.safe_path (-P) only exists on 3.11+. Under
    3.9 -I there is no script dir to drop, so popping sys.path[0] there would
    remove the stdlib zip instead.
    """
    here = os.path.abspath(__file__)
    drop = {hook_dir, os.path.dirname(here), os.path.dirname(os.path.realpath(here))}
    sys.path[:] = [p for p in sys.path
                   if os.path.abspath(p) not in drop and os.path.realpath(p) not in drop]
    sys.path.append(hook_dir)


def _budget(args):
    """Parse a leading `--budget <seconds>`; returns (seconds or None, rest)."""
    if args[:1] != ["--budget"]:
        return None, args
    try:
        seconds = float(args[1])
    except (IndexError, ValueError):
        raise ValueError("invalid --budget")
    if not 0 < seconds <= 120:
        raise ValueError("invalid --budget")
    return seconds, args[2:]


def _watch(seconds):
    """Fork: the child runs the hook in its own process group and returns None;
    the parent waits at most `seconds`, then kills the group and denies."""
    import _socket
    import signal
    watchdog_end, child_end = _socket.socketpair()
    pid = os.fork()
    if pid == 0:
        # Both sides set the group; whichever loses the race gets EPERM/ESRCH,
        # which is harmless. Unguarded here, it turned ~0.6% of legitimate
        # calls into the crash deny (#656 R2 B1).
        try:
            os.setpgid(0, 0)
        except OSError:
            pass
        watchdog_end.close()
        _end_with_watchdog(child_end)
        return None
    child_end.close()
    try:
        os.setpgid(pid, pid)
    except OSError:
        pass
    deadline = time.monotonic() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            break
        if time.monotonic() >= deadline:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:  # no group after all: never wait on a live hung child
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            os.waitpid(pid, 0)
            return _block(SLOW_REASON)
        time.sleep(0.01)
    code = os.waitstatus_to_exitcode(status)
    return code if code in (0, 2) else _block()


_WATCHDOG_END = None  # the watched child's end of the socket pair; kept open for its whole run


def _end_with_watchdog(end):
    """In the watched child: when the watchdog process is gone (the harness killed it), stop
    this whole process group, also from inside a blocking read or socket wait.

    AIDEV-NOTE: the kernel sends SIGIO when the watchdog's end of the pair closes, and the
    handler kills the group; the wait itself returns EINTR first. No thread: the guard's run
    is unchanged apart from a SIGIO handler, and SIGIO comes only from that close (the
    watchdog never writes, and it closes its end only after this child is reaped or killed)."""
    global _WATCHDOG_END
    import fcntl
    import signal

    def gone(*_):
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)

    _WATCHDOG_END = end
    signal.signal(signal.SIGIO, gone)
    fd = end.fileno()
    fcntl.fcntl(fd, fcntl.F_SETOWN, os.getpid())
    fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_ASYNC | os.O_NONBLOCK)
    try:
        if end.recv(1) == b"":  # gone before SIGIO was armed
            gone()
    except BlockingIOError:
        pass


def _release_root(real_target):
    """The release folder holding this guard: the nearest folder above it with the helper."""
    folder = os.path.dirname(real_target)
    for _ in range(8):
        if os.path.isfile(os.path.join(folder, "scripts", "hooks", HELPER_NAME)):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent
    return None


def _helper_key(root):
    """Socket name for a release folder, interpreter and UTF-8 mode; must equal
    guard-helper.py's guard_key (tested). Two releases that share a name only cost the
    fast path: a helper answers for its own folder alone."""
    import zlib
    raw = "\0".join((str(HELPER_PROTOCOL), root, sys.executable, str(sys.flags.utf8_mode))).encode(
        "utf-8", "surrogateescape")
    return "%08x%08x" % (zlib.crc32(raw), zlib.adler32(raw))


def _private_dir(path):
    import stat
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _start_helper(root, path):
    """Start the helper for `root` (socket `path`) in the background; never wait for it.

    At most one start in START_EVERY seconds, so a helper that cannot start is not started
    again on every question; the first start is never delayed. An ssh login starts none:
    that helper would answer every session of this Mac without the owner's keychain, and the
    guards that ask gh would refuse. The question is answered in this process instead."""
    if "SSH_CONNECTION" in os.environ:
        return
    helper = os.path.join(root, "scripts", "hooks", HELPER_NAME)
    folder = os.path.dirname(path)
    try:
        os.makedirs(os.path.dirname(folder), exist_ok=True)
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        if not _private_dir(folder):
            return
        import fcntl
        # The check and the update happen under the stamp's own lock, so of the launchers
        # that ask at once only one starts a helper.
        fd = os.open(path + ".start", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if abs(time.time() - os.fstat(fd).st_mtime) < START_EVERY and os.fstat(fd).st_size:
                return
            os.write(fd, b"s")
            os.utime(fd)
        finally:
            os.close(fd)
    except OSError:
        return
    try:
        pid = os.fork()
    except OSError:
        return
    if pid:
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        return
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        try:  # every inherited descriptor, also above 1023
            names = os.listdir("/dev/fd")
        except OSError:
            names = []
        os.closerange(3, 1024)
        for name in names:
            if name.isdigit() and int(name) >= 1024:
                try:
                    os.close(int(name))
                except OSError:
                    pass
        os.chdir("/")
        # The helper process itself keeps no asking launcher's settings: each question
        # brings its own, to a fork that ends with it.
        env = {name: os.environ[name] for name in ("HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE")
               if name in os.environ}
        os.execve(sys.executable, [sys.executable, "-I", "-B", "-X", "utf8=%d" % sys.flags.utf8_mode,
                                   helper, root], env)
    finally:
        os._exit(0)


def _stdio():
    """This process's text encoding and error handler for stdin, stdout and stderr."""
    found = []
    for stream, errors in ((sys.stdin, "strict"), (sys.stdout, "strict"), (sys.stderr, "backslashreplace")):
        found.append((getattr(stream, "encoding", None) or "utf-8", getattr(stream, "errors", None) or errors))
    return found


def _mark_hung(mark, stamp):
    """Tell the next questions to skip the socket with this stamp. Written whole by a
    rename, so two clients at once leave one readable mark."""
    part = "%s.%d" % (mark, os.getpid())
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, stamp.encode("ascii"))
        finally:
            os.close(fd)
        os.rename(part, mark)
    except OSError:
        try:
            os.unlink(part)
        except OSError:
            pass


def _read_mark(mark):
    try:
        fd = os.open(mark, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return os.read(fd, 64).decode("ascii", "replace")
    finally:
        os.close(fd)


def _helper_running(lock):
    """True while some helper holds the release's lock (it may be hung, not dead)."""
    import fcntl
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


MISS = None  # why the last _ask_helper gave no helper answer (the parity run counts these)


def _miss(reason):
    global MISS
    MISS = reason


def _recv_ready(sock, deadline):
    """The helper's first byte before `deadline`: READY, b"" when it ended the question,
    or TimeoutError."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    sock.settimeout(left)
    return sock.recv(1)


def _ask_helper(launcher_argv, args, fail_closed, client, ready_wait):
    """Ask the helper of this guard's release folder.

    Returns the helper's answer as (exit code, stdout, stderr); DIED when the helper had
    GO but no answer came (the guard may have run, so it must not run again); or None when
    the helper never started the guard, so it runs here. Reads stdin; on None, sys.stdin is
    replaced by the same bytes so the guard can still read them. Never raises."""
    data = answer = sock = None
    gone = False  # True once GO has reached the helper
    mark = stamp = None
    _miss("error")
    try:
        target = args[0]
        root = _release_root(os.path.realpath(target))
        # Only the installed launcher copy asks (it lives outside every release folder). A
        # checkout's own launcher, as its tests run it, runs guards here and starts nothing.
        if root is None or os.path.realpath(__file__).startswith(root + os.sep):
            return _miss("not-installed-copy")
        folder = os.path.join(os.path.expanduser("~"), ".golems", "guard-helper")
        path = os.path.join(folder, _helper_key(root))
        if len(os.fsencode(path)) > 100:
            return _miss("path-too-long")
        if not os.path.lexists(folder) or not os.path.lexists(path):
            _start_helper(root, path)
            return _miss("no-helper")
        import stat
        info = os.lstat(path)
        if not _private_dir(folder) or not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            return _miss("not-ours")
        # A client that got no READY, or lost a guard after GO, left this socket's stamp:
        # skip it without waiting. Only the helper behind it clears the mark (its loop
        # runs); a new helper has a new socket, so an old mark never matches it.
        mark, stamp = path + ".hung", "%d %d" % (info.st_ino, info.st_ctime_ns)
        if _read_mark(mark) == stamp:
            if not _helper_running(path + ".lock"):
                _start_helper(root, path)  # the marked helper is gone; a new one replaces its socket
            return _miss("marked-hung")
        import _locale
        import _socket
        import marshal
        data = sys.stdin.buffer.read()  # inside the watchdog: a stdin that never ends is stopped there
        request = marshal.dumps((HELPER_PROTOCOL, {
            "launcher": os.path.realpath(__file__), "launcher_argv": launcher_argv,
            "argv": args, "fail_closed": fail_closed, "client": client, "cwd": os.getcwd(),
            "umask": _umask(), "env": dict(os.environ), "stdio": _stdio(), "stdin": data,
            # the locale this process really has (Python falls back when the settings name one
            # this Mac lacks), so the guard gets the same one
            "ctype": _locale.setlocale(_locale.LC_CTYPE),
        }))
        deadline = time.monotonic() + ready_wait
        sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        sock.settimeout(ready_wait)
        try:
            sock.connect(path)
        except (ConnectionRefusedError, FileNotFoundError):
            _start_helper(root, path)
            return _miss("refused")
        except TimeoutError:
            _mark_hung(mark, stamp)
            return _miss("no-ready")
        if _peer_uid(sock) != os.getuid():
            return _miss("peer-uid")
        try:
            left = deadline - time.monotonic()  # connect took some of the wait
            if left <= 0:
                raise TimeoutError
            sock.settimeout(left)
            sock.sendall(len(request).to_bytes(4, "big") + request)
            ready = _recv_ready(sock, deadline)
        except TimeoutError:
            _mark_hung(mark, stamp)
            return _miss("no-ready")
        except OSError:
            return _miss("turned-down")  # the helper ended the question before READY
        if ready != READY:
            return _miss("turned-down")
        # The point of no retry comes before the send: from here on anything but a send that
        # certainly left nothing (an error from the one-byte send) is a guard that may have run.
        gone = True
        try:
            sent = sock.send(GO)
        except OSError:
            sent = 0
        if sent != 1:  # it closed before GO arrived, so it never had GO
            gone = False
            _mark_hung(mark, stamp)
            return _miss("gone-before-go")
        sock.settimeout(None)  # the row's budget (the watchdog) or the harness ends the wait
        reply = []
        while True:
            chunk = sock.recv(1 << 16)
            if not chunk:
                break
            reply.append(chunk)
        reply = marshal.loads(b"".join(reply))
        if not (type(reply) is tuple and len(reply) == 4 and reply[0] == HELPER_PROTOCOL
                and type(reply[1]) is int and 0 <= reply[1] <= 255
                and type(reply[2]) is bytes and type(reply[3]) is bytes):
            raise ValueError("bad reply")
        _miss(None)
        answer = reply[1], reply[2], reply[3]
        return answer
    except BaseException as exc:  # noqa: BLE001 - before GO: run the guard here; after GO: it died
        if not gone:
            return _miss("error:" + type(exc).__name__)
        if mark is not None:
            _mark_hung(mark, stamp)
        _miss("died:" + type(exc).__name__)
        answer = DIED
        return answer
    finally:
        if sock is not None:
            sock.close()
        if answer is None and data is not None and sys.stdin is not None:
            import io
            stream = sys.stdin
            sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding=stream.encoding, errors=stream.errors,
                                         newline="\n")  # as Python's own stdin: no newline translation


def _umask():
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


def _peer_uid(sock):
    """uid at the other end of a Unix socket (guard-helper.py: peer_uid), or None."""
    try:
        if sys.platform == "darwin":
            # LOCAL_PEERCRED (SOL_LOCAL 0, option 1): struct xucred {u_int version; uid_t uid; ...}
            return int.from_bytes(sock.getsockopt(0, 1, 76)[4:8], sys.byteorder)
        import _socket
        # SO_PEERCRED: struct ucred {pid_t pid; uid_t uid; gid_t gid}
        return int.from_bytes(sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, 12)[4:8], sys.byteorder)
    except (OSError, ImportError, AttributeError):
        return None


def main():
    launcher_argv = sys.argv[1:]
    args = sys.argv[1:]
    fail_closed = client = False
    budget = None
    if args[:1] == ["--fail-closed"]:
        fail_closed = True
        args = args[1:]
        if args[:1] == ["--client"]:
            client = True
            args = args[1:]
        budget, args = _budget(args)
    if budget is not None:
        # First, as before the helper: everything below runs in the watched child.
        code = _watch(budget)
        if code is not None:
            return code
    if args and os.path.isfile(args[0]):
        wait = READY_WAIT if budget is None else min(READY_WAIT, budget * 0.25)
        answer = _ask_helper(launcher_argv, args, fail_closed, client, wait)
        if answer is DIED:  # as for a guard that crashed here
            if fail_closed:
                return _block()
            _warn(f"{os.path.basename(args[0])} failed: the guard helper ended without an answer")
            return 0
        if answer is not None:
            code, out, err = answer
            for stream, text in ((sys.stdout, out), (sys.stderr, err)):
                if text:  # an empty answer touches no stream, as a silent guard does not
                    stream.flush()
                    stream.buffer.write(text)
                    stream.buffer.flush()
            return code
    return run_inline(args, fail_closed)


def run_inline(args, fail_closed, main_code=None):
    """Today's path: run the guard in this process. guard-helper.py's forks call this too,
    with the kept code of the guard script as `main_code`."""
    import json  # noqa: F401  _block's, loaded before a hook dir joins sys.path
    import pkgutil  # noqa: F401  runpy imports these lazily; load them before a hook dir joins sys.path
    import runpy
    import warnings  # noqa: F401
    from contextlib import nullcontext, redirect_stderr, redirect_stdout
    from io import StringIO
    if not args:
        if fail_closed:
            return _block()
        _warn("no hook path given")
        return 0
    target = args[0]
    sys.argv = args
    output, errors = StringIO(), StringIO()
    try:
        if not os.path.isfile(target):
            if fail_closed:
                return _block()
            _warn(f"hook missing: {target}")
            return 0
        _scrub_path(os.path.dirname(os.path.realpath(target)))
        with (redirect_stdout(output) if fail_closed else nullcontext()), \
             (redirect_stderr(errors) if fail_closed else nullcontext()):
            if main_code is None:
                runpy.run_path(target, run_name="__main__")
            else:
                runpy._run_module_code(main_code, None, "__main__", pkg_name="", script_name=target)
    except SystemExit as exc:
        if fail_closed:
            if exc.code not in (None, 0, 2):
                return _block()
            sys.stdout.write(output.getvalue())
            sys.stderr.write(errors.getvalue())
        raise
    except BaseException as exc:  # noqa: BLE001 - mode is explicit in registration
        if fail_closed:
            return _block()
        _warn(f"{os.path.basename(target)} failed: {type(exc).__name__}: {exc}")
    else:
        if fail_closed:
            sys.stdout.write(output.getvalue())
            sys.stderr.write(errors.getvalue())
    return 0


def finish(entry):
    """Exit the way this launcher exits; guard-helper.py's forks end through it too."""
    try:
        code = entry()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - the launcher's own crash: a policy gate denies
        if not FAIL_CLOSED:
            raise
        code = _block()
    sys.exit(code)


if __name__ == "__main__":
    finish(main)
