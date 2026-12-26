#!/usr/bin/env python3
"""Guard helper: answers fail-open.py's questions from compiled guard code kept loaded.

Started by fail-open.py, in the background, the first time a guard runs from a release
folder that holds this file. Never started by an installer or a launch agent.

    <python> -I -B <release>/scripts/hooks/guard-helper.py <release> [--idle <s>]

One helper per release folder, interpreter and UTF-8 mode: the socket is
~/.golems/guard-helper/<key>, key = guard_key(release, interpreter, utf8 mode). A lock
file next to it makes two simultaneous starts leave one helper.

What stays loaded is only what cannot carry state from one question to the next:
  - the compiled code of every Python file under the release's guard folders (compiled,
    never run), handed to the import system only when the file on disk still has the
    same bytes;
  - standard-library modules the guards import.
Every question is answered by a fresh fork: the guard's own modules run from the start
in that fork, with the question's working folder, umask, arguments, settings and text
encoding, all as the asking fail-open.py has them. The fork runs fail-open.py's own
inline path, so the answer is the one fail-open.py would give in its own process.
Nothing a guard changes reaches the next question or another guard: each fork ends
after one answer.

One question (fail-open.py has the other side):
  1. the question fork reads and checks the question, takes on its settings, locale,
     umask and working folder (any of these failing ends the question unrun), then says
     READY;
  2. it starts the guard only when the client says GO. A client that gave up first has
     closed the connection, so the guard never starts;
  3. while the guard runs, a closed connection (the client went away: its watchdog, the
     harness) stops the guard's whole process group at once. There is no deadline here;
  4. the answer goes back, and the fork ends.

The helper ends after `--idle` seconds without a question (default 900), when its
release folder is gone, or when it sees a new inode, size or time stamp on a file it
compiled, on the interpreter, or on the standard library's folder. An edit that keeps
all three is not seen and does not end the helper. A guard file never gives a stale
answer even then: a fork compiles a guard file whose bytes differ from the kept copy.
Standard-library modules the helper already imported are not read again.

A client that got no READY in time, or lost a guard after GO, leaves <key>.hung naming
this socket, and later clients skip the socket. No client removes a socket. The helper
clears the mark at its next check (its loop runs). A mark naming an older socket at the
same path never matches a new helper's socket.

AIDEV-NOTE: the helper never writes a command, a payload, a setting or an answer anywhere
but the asking client's own socket. It logs nothing. The long-lived process never reads
a question: only the question's own fork does, and it ends with the question.
"""

import ast
import fcntl
import importlib._bootstrap_external as _external
import importlib.util
import marshal
import os
import select
import signal
import socket
import stat
import struct
import sys
import sysconfig
import time
import zlib

PROTOCOL = 2
IDLE_SECONDS = 900.0
CHECK_SECONDS = 5.0
MAX_REQUEST = 8 << 20
ANOTHER = 3  # exit status: another helper holds this release's lock
READY, GO = b"R", b"G"
GO_WAIT = 30.0  # seconds a question fork waits for GO after READY; then it ends unrun
# Folders, relative to the release, whose Python files are compiled up front.
GUARD_TREES = ("skills/golem-powers", "hooks")
# Standard-library names that must never be imported just to warm up.
NEVER_WARM = frozenset({"this", "antigravity", "__main__", "idlelib", "turtle", "turtledemo",
                        "tkinter", "webbrowser", "pydoc", "ensurepip", "venv", "lib2to3"})


def guard_key(root, interpreter, utf8_mode):
    """Socket name for one release folder, interpreter and UTF-8 mode (fail-open.py: _helper_key)."""
    raw = "\0".join((str(PROTOCOL), os.path.realpath(root), interpreter, str(utf8_mode))).encode(
        "utf-8", "surrogateescape")
    return "%08x%08x" % (zlib.crc32(raw), zlib.adler32(raw))


def socket_dir(home):
    return os.path.join(home, ".golems", "guard-helper")


def private_dir(path):
    """True when `path` is a real directory owned by us that nobody else can enter."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def peer_uid(sock):
    """The uid of the process at the other end of a Unix socket, or None."""
    try:
        if sys.platform == "darwin":
            # LOCAL_PEERCRED (level SOL_LOCAL=0, option 1): struct xucred {u_int version; uid_t uid; ...}.
            raw = sock.getsockopt(0, 1, 76)
            return struct.unpack_from("=II", raw)[1]
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", raw)[1]
    except (OSError, struct.error):
        return None


def _read_exact(sock, size, deadline):
    chunks, have = [], 0
    while have < size:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(left)
        chunk = sock.recv(min(size - have, 1 << 16))
        if not chunk:
            raise ConnectionError("short read")
        chunks.append(chunk)
        have += len(chunk)
    return b"".join(chunks)


def read_frame(sock, deadline, limit):
    (size,) = struct.unpack(">I", _read_exact(sock, 4, deadline))
    if size > limit:
        raise ValueError("frame too large")
    return _read_exact(sock, size, deadline)


# ---------------------------------------------------------------- loaded state


class Kept:
    """Compiled guard files and the stat signature of every one of them."""

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.code = {}       # realpath -> (source bytes, code object)
        self.signature = {}  # realpath -> (ino, size, mtime_ns)
        self.interpreter = None
        self.imports = set()
        self.patterns = set()  # (pattern, flags) of literal re calls

    def warm_patterns(self):
        """Fill re's own cache with the guards' literal patterns: a fork's re.compile
        then finds them compiled. The cache only maps a pattern to its compiled form."""
        import re
        re._MAXCACHE = max(re._MAXCACHE, 2 * len(self.patterns) + 512)
        for pattern, flags in sorted(self.patterns, key=repr):
            try:
                re.compile(pattern, flags)
            except (re.error, TypeError, ValueError, OverflowError, RecursionError):
                pass

    def load(self):
        for tree in GUARD_TREES:
            top = os.path.join(self.root, tree)
            for folder, dirs, files in os.walk(top):
                dirs[:] = sorted(d for d in dirs if d not in ("tests", "__pycache__", "node_modules"))
                for name in sorted(files):
                    if name.endswith(".py"):
                        self._keep(os.path.join(folder, name))
        self._keep(os.path.join(self.root, "scripts", "hooks", "fail-open.py"))
        self._watch(os.path.realpath(__file__))
        # The interpreter and its standard library: an upgrade or a move ends the helper,
        # so a fork never runs on a library that is no longer there.
        self.interpreter = os.path.realpath(sys.executable)
        library = os.path.realpath(os.__file__)
        watched = {self.interpreter, library, os.path.dirname(library)}
        native = getattr(socket._socket, "__file__", None)
        if native:
            watched.add(os.path.dirname(os.path.realpath(native)))
        for path in sorted(watched):
            self._watch(path)

    def _watch(self, path):
        info = os.stat(path)
        self.signature[path] = (info.st_ino, info.st_size, info.st_mtime_ns)

    def _keep(self, path):
        path = os.path.realpath(path)
        try:
            with open(path, "rb") as handle:
                source = handle.read()
            code = compile(source, path, "exec", dont_inherit=True)
            self._watch(path)
        except (OSError, SyntaxError, ValueError):
            return
        self.code[path] = (source, code)
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return
        for node in ast.walk(tree):
            pattern = _literal_pattern(node)
            if pattern is not None:
                self.patterns.add(pattern)
            if isinstance(node, ast.Import):
                self.imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                self.imports.add(node.module)

    def changed(self):
        if not os.path.isdir(self.root) or os.path.realpath(sys.executable) != self.interpreter:
            return True
        for path, want in self.signature.items():
            try:
                info = os.stat(path)
            except OSError:
                return True
            if (info.st_ino, info.st_size, info.st_mtime_ns) != want:
                return True
        return False

    def warm_stdlib(self):
        """Import the standard-library modules the guards name. Guard modules are never
        imported here: the hook folders are not on this process's sys.path."""
        stdlib = os.path.realpath(sysconfig.get_paths()["stdlib"])
        for name in sorted(self.imports):
            if name.split(".")[0] in NEVER_WARM or name in sys.modules:
                continue
            try:
                spec = importlib.util.find_spec(name)
            except (ImportError, ValueError, AttributeError):
                continue
            origin = getattr(spec, "origin", None) if spec else None
            if spec is None or not (origin in ("built-in", "frozen")
                                    or origin and os.path.realpath(origin).startswith(stdlib + os.sep)):
                continue
            try:
                importlib.import_module(name)
            except Exception:  # noqa: BLE001 - warming is an optimisation only
                pass


RE_CALLS = frozenset({"compile", "match", "fullmatch", "search", "sub", "subn", "split", "findall", "finditer"})


def _re_flags(node):
    """Value of a flags expression made of re.NAME and |, or None."""
    import re
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "re"
            and isinstance(getattr(re, node.attr, None), re.RegexFlag)):
        return int(getattr(re, node.attr))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left, right = _re_flags(node.left), _re_flags(node.right)
        return None if left is None or right is None else left | right
    return None


def _literal_pattern(node):
    """(pattern, flags) of a call like re.compile("...", re.X), or None."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
            and node.func.attr in RE_CALLS and node.args):
        return None
    first = node.args[0]
    if not (isinstance(first, ast.Constant) and type(first.value) in (str, bytes)):
        return None
    flags = 0
    position = {"compile": 1, "match": 2, "fullmatch": 2, "search": 2, "split": 3, "findall": 2,
                "finditer": 2, "sub": 4, "subn": 4}[node.func.attr]
    given = [k.value for k in node.keywords if k.arg == "flags"]
    if len(node.args) > position:
        given.append(node.args[position])
    if given:
        flags = _re_flags(given[0])
        if flags is None:
            return None
    return first.value, flags


KEPT = None
_source_to_code = _external.SourceLoader.source_to_code


def _kept_source_to_code(self, data, path, *args, **kwargs):
    """The import system's compile step, answered from kept code when the bytes match."""
    hit = KEPT.code.get(path) if KEPT is not None and isinstance(path, str) else None
    # Newer Pythons pass the module name too; it only names the module in compile warnings.
    if (hit is not None and hit[0] == bytes(data) and len(args) <= 1
            and set(kwargs) <= {"_optimize"} and kwargs.get("_optimize", -1) == -1):
        return hit[1]
    return _source_to_code(self, data, path, *args, **kwargs)


# ---------------------------------------------------------------- one question


def _with_filename(code, filename):
    """The same code object with co_filename set throughout (what compile(src, filename) gives)."""
    consts = tuple(_with_filename(c, filename) if isinstance(c, type(code)) else c for c in code.co_consts)
    return code.replace(co_filename=filename, co_consts=consts)


STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def _become(request):
    """In the question fork, before READY: take on the question's settings, time zone,
    locale, umask and working folder, and check its text encodings. Raises when one cannot
    be had here, so the question ends unrun and the launcher runs the guard itself."""
    import _locale
    import codecs
    os.environ.clear()
    os.environ.update(request["env"])
    time.tzset()
    _locale.setlocale(_locale.LC_CTYPE, request["ctype"])  # the asking launcher's effective one
    os.umask(request["umask"])
    os.chdir(request["cwd"])
    for encoding, errors in request["stdio"]:
        codecs.lookup(encoding)
        codecs.lookup_error(errors)


def _run_guard(request, launcher, base_path, started):
    """In the runner fork: the question fork has become the question's process (_become);
    run fail-open.py's inline path. Writes one byte to `started` just before the guard.

    AIDEV-NOTE: the runner ends with os._exit, so atexit functions, waits for non-daemon
    threads and finalizers do not run, as they would at the end of the launcher's own
    process. No guard uses them (checked when this was written). They are not run here
    on purpose: the runner also holds exit functions of modules the helper warmed and the
    guard never imported, which today's path would not run. A guard that needs exit-time
    work does it before it returns or exits."""
    # Both sides set the group; when the parent's call came first, this one gets EPERM.
    try:
        os.setpgid(0, 0)
    except OSError:
        pass
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGALRM, signal.SIGCHLD):
        signal.signal(number, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)  # blocked by _answer across the fork
    sys.path[:] = base_path
    sys.argv = [launcher] + request["launcher_argv"]
    (in_enc, in_err), (out_enc, out_err), (err_enc, err_err) = request["stdio"]
    # newline="\n" as Python's own stdin: the guard reads the bytes untranslated
    sys.stdin = sys.__stdin__ = open(0, "r", encoding=in_enc, errors=in_err, closefd=False, newline="\n")
    sys.stdout = sys.__stdout__ = open(1, "w", encoding=out_enc, errors=out_err, closefd=False)
    sys.stderr = sys.__stderr__ = open(2, "w", encoding=err_enc, errors=err_err, closefd=False,
                                       buffering=1)
    source, code = KEPT.code[launcher]
    module = {"__name__": "golems_fail_open", "__file__": launcher, "__builtins__": __builtins__}
    exec(code, module)  # noqa: S102 - fail-open.py's own kept code, bytes checked by the caller
    main_code = _main_code(request["argv"])
    os.write(started, b"S")  # from here on the exit status is the guard's, 125 included
    os.close(started)
    module["finish"](lambda: module["run_inline"](request["argv"], request["fail_closed"], main_code=main_code))


def _main_code(argv):
    """Kept code for the guard script itself, with the file name fail-open.py would compile it under."""
    if not argv:
        return None
    target = argv[0]
    try:
        real = os.path.realpath(target)
        hit = KEPT.code.get(real)
        if hit is None:
            return None
        with open(target, "rb") as handle:
            if handle.read() != hit[0]:
                return None
        return hit[1] if target == real else _with_filename(hit[1], target)
    except OSError:
        return None


def _answer(conn, launcher, base_path):
    """In the question fork: read and check the question, say READY, and only on GO run it
    in a runner fork; send the answer. Without GO the guard never starts."""
    deadline = time.monotonic() + 5
    message = marshal.loads(read_frame(conn, deadline, MAX_REQUEST))
    if not (type(message) is tuple and len(message) == 2 and message[0] == PROTOCOL
            and type(message[1]) is dict):
        return
    request = message[1]
    if not _well_formed(request):
        return
    # The asking launcher must be this release's launcher, byte for byte: the fork runs
    # the kept copy of fail-open.py, so a different launcher gets no answer here.
    with open(request["launcher"], "rb") as handle:
        if handle.read() != KEPT.code[launcher][0]:
            return
    # Every step that can fail for a valid question comes before READY, so that a failure
    # means today's path. Left after GO: the pipes and the fork (resource limits) and the
    # runner's own start (opening its streams, running the kept launcher code).
    try:
        _become(request)
    except Exception:  # noqa: BLE001 - this process cannot be the question's: no READY
        return
    stdin_bytes = request["stdin"]
    argv = request["argv"]
    target = os.path.realpath(argv[0])
    if not target.startswith(KEPT.root + os.sep):
        return
    conn.settimeout(5)
    conn.sendall(READY)
    if _read_exact(conn, 1, time.monotonic() + GO_WAIT) != GO:
        return
    # SIGTERM/SIGHUP stay blocked from before the fork until this fork is inside the region
    # whose cleanup stops the runner, and again while it kills and waits; a stop signal can
    # then never leave a runner behind.
    signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    pipes = [os.pipe() for _ in range(4)]  # stdin, stdout, stderr, "started"
    runner = os.fork()
    if runner == 0:
        try:
            conn.close()
            os.dup2(pipes[0][0], 0)
            os.dup2(pipes[1][1], 1)
            os.dup2(pipes[2][1], 2)
            started = pipes[3][1]
            for read_end, write_end in pipes:
                os.close(read_end)
                if write_end != started:
                    os.close(write_end)
            _run_guard(request, launcher, base_path, started)
        except SystemExit as exc:
            code = exc.code
            if code is None:
                status = 0
            elif isinstance(code, int):
                status = code & 0xFF
            else:
                try:
                    print(code, file=sys.stderr)
                except BaseException:  # noqa: BLE001
                    pass
                status = 1
            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.flush()
                except BaseException:  # noqa: BLE001
                    pass
            os._exit(status)
        except BaseException:  # noqa: BLE001 - before "started" a helper fault, never an answer
            try:
                sys.excepthook(*sys.exc_info())  # after "started": as Python ends on it
                sys.stderr.flush()
            except BaseException:  # noqa: BLE001
                pass
            os._exit(1)
        os._exit(0)
    code = out = None
    try:
        try:
            os.setpgid(runner, runner)
        except OSError:
            pass
        for fd in (pipes[0][0], pipes[1][1], pipes[2][1], pipes[3][1]):
            os.close(fd)
        stdin_w, out_r, err_r, started_r = pipes[0][1], pipes[1][0], pipes[2][0], pipes[3][0]
        os.set_blocking(started_r, False)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
        code, out, err = _pump(runner, stdin_w, stdin_bytes, out_r, err_r, conn)
    finally:
        signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
        if code is None:  # not reaped: the client went away, or this fork is ending: stop the guard now
            try:
                os.killpg(runner, signal.SIGKILL)
            except OSError:
                pass
            os.waitpid(runner, 0)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)  # the runner is reaped
    try:
        began = os.read(started_r, 1) == b"S"
    except BlockingIOError:
        began = False
    if out is None or code < 0 or not began:  # nobody waits, killed, or the guard never started
        return
    conn.settimeout(None)
    conn.sendall(marshal.dumps((PROTOCOL, code, out, err)))


REQUEST_TYPES = {"launcher": str, "launcher_argv": list, "argv": list, "fail_closed": bool, "client": bool,
                 "cwd": str, "umask": int, "env": dict, "stdio": list, "stdin": bytes, "ctype": str}


def _well_formed(request):
    if set(request) != set(REQUEST_TYPES):
        return False
    if any(type(request[key]) is not kind for key, kind in REQUEST_TYPES.items()):
        return False
    lists = request["argv"] + request["launcher_argv"]
    stdio = request["stdio"]
    if not (len(stdio) == 3 and all(type(s) is tuple and len(s) == 2 and type(s[0]) is str and type(s[1]) is str
                                    for s in stdio)):
        return False
    return (bool(request["argv"]) and all(type(a) is str for a in lists)
            and all(type(k) is str and type(v) is str for k, v in request["env"].items())
            and 0 <= request["umask"] <= 0o777)


def _pump(runner, stdin_w, stdin_bytes, out_r, err_r, conn):
    """Feed stdin, collect stdout/stderr and the runner's exit status.

    Returns (exit code, stdout, stderr). As soon as the client's connection closes (it
    sends nothing after GO) it returns (exit code or None when the runner is not reaped yet,
    None, None): a reaped runner is never signalled or waited for again. A SIGCHLD wakes
    the loop, so the runner's exit is seen at once even while a grandchild still holds one
    of its pipes."""
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wake_w)
    os.set_blocking(stdin_w, False)
    pending = memoryview(stdin_bytes)
    writers = [stdin_w] if pending else []
    if not pending:
        os.close(stdin_w)
    output = {out_r: [], err_r: []}
    readers = [out_r, err_r]
    client = conn.fileno()
    status = None
    while True:
        if status is None:
            done, raw = os.waitpid(runner, os.WNOHANG)
            if done:
                status = os.waitstatus_to_exitcode(raw)
        if status is not None and not readers:
            break
        # After the runner exits, only what is already buffered counts as its output.
        timeout = 0 if status is not None else None
        ready_r, ready_w, _ = select.select(readers + [wake_r, client], writers, [], timeout)
        if client in ready_r:
            return status, None, None  # the client closed: nobody waits for this answer
        if wake_r in ready_r:
            try:
                while os.read(wake_r, 512):
                    pass
            except BlockingIOError:
                pass
        for fd in ready_w:
            try:
                sent = os.write(fd, pending[:1 << 16])
            except BlockingIOError:
                continue
            except BrokenPipeError:
                sent = len(pending)
            pending = pending[sent:]
            if not pending:
                os.close(fd)
                writers = []
        drained = []
        for fd in ready_r:
            if fd == wake_r:
                continue
            chunk = os.read(fd, 1 << 16)
            if chunk:
                output[fd].append(chunk)
            else:
                drained.append(fd)
        for fd in drained:
            os.close(fd)
            readers.remove(fd)
        if status is not None and not ready_r:
            break
    for fd in readers + writers:
        os.close(fd)
    return status, b"".join(output[out_r]), b"".join(output[err_r])


# ---------------------------------------------------------------- the helper


def serve(root, idle, check=CHECK_SECONDS):
    global KEPT
    home = os.path.expanduser("~")
    folder = socket_dir(home)
    os.makedirs(os.path.dirname(folder), exist_ok=True)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    if not private_dir(folder):
        return 1
    key = guard_key(root, sys.executable, sys.flags.utf8_mode)
    path = os.path.join(folder, key)
    lock = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return ANOTHER  # another helper for this release is starting or running
    kept = Kept(root)
    kept.load()
    launcher = os.path.realpath(os.path.join(kept.root, "scripts", "hooks", "fail-open.py"))
    if launcher not in kept.code or os.path.realpath(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.realpath(__file__))))) != kept.root:
        return 1
    kept.warm_stdlib()
    kept.warm_patterns()
    KEPT = kept
    _external.SourceLoader.source_to_code = _kept_source_to_code
    base_path = list(sys.path)
    for stale in (path, path + ".hung"):
        try:
            os.unlink(stale)
        except FileNotFoundError:
            pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        server.bind(path)
    finally:
        os.umask(old)
    ours = os.lstat(path).st_ino
    server.listen(128)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    last = checked = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if now - last >= idle:
                return 0
            if now - checked >= check:
                checked = now
                if kept.changed() or _socket_moved(path, ours):
                    return 0
                _clear_mark(path + ".hung")
            ready, _, _ = select.select([server], [], [], min(check, max(0.01, idle - (now - last))))
            _reap()
            if not ready:
                continue
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            last = time.monotonic()
            if peer_uid(conn) != os.getuid() or kept.changed() or _socket_moved(path, ours):
                conn.close()
                if kept.changed() or _socket_moved(path, ours):
                    return 0
                continue
            child = os.fork()
            if child == 0:
                status = 0
                try:
                    server.close()
                    os.close(lock)
                    # A stopped question fork stops its guard first (_answer's finally).
                    for number in (signal.SIGTERM, signal.SIGHUP):
                        signal.signal(number, _stop)
                    _answer(conn, launcher, base_path)
                except BaseException:  # noqa: BLE001 - no answer: before GO the client runs the guard itself
                    status = 1
                finally:
                    os._exit(status)
            conn.close()
    finally:
        if not _socket_moved(path, ours):
            try:
                os.unlink(path)
            except OSError:
                pass
        server.close()


def _stop(*_):
    raise SystemExit(1)


def _clear_mark(mark):
    """A client gave up waiting on this socket, so clients skip it. The socket at the
    path is still ours and this loop runs, so the helper was only slow: clear the mark."""
    try:
        os.unlink(mark)
    except OSError:
        pass


def _socket_moved(path, ours):
    try:
        return os.lstat(path).st_ino != ours
    except OSError:
        return True


def _reap():
    while True:
        try:
            done, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not done:
            return


def main(argv):
    if not argv:
        return 2
    root = argv[0]
    idle, check = IDLE_SECONDS, CHECK_SECONDS
    rest = argv[1:]
    while rest[:1] in (["--idle"], ["--check"]) and len(rest) > 1:
        if rest[0] == "--idle":
            idle = float(rest[1])
        else:
            check = float(rest[1])
        rest = rest[2:]
    return serve(root, idle, check)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
