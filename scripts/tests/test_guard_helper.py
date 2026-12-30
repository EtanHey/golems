"""guard-helper.py and fail-open.py's fast path.

Every test builds a throwaway release folder and home folder under the temp folder; no
test touches the installed guards, the real socket folder or real settings. Order-of-
events tests force the moment with a gate (a fifo, a latch file, a held lock, a test-owned
server), never with a sleep. Where the time a guard takes is itself the subject (a guard
that needs most of its budget, a slow gh), the test sets that time as the stimulus.
"""

import fcntl
import json
import marshal
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

TREE = Path(__file__).resolve().parents[2]
# GUARD_HELPER_TEST_TREE points the tests at another checkout's launcher and helper
# (the fail-first run against the base, whose tree has no helper).
SCRIPTS = Path(os.environ.get("GUARD_HELPER_TEST_TREE", TREE)) / "scripts" / "hooks"
LAUNCHER = SCRIPTS / "fail-open.py"
HELPER = SCRIPTS / "guard-helper.py"
PY = sys.executable
# The only environment ps, pgrep, git and ssh-keygen get here.
TOOLS_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}

PROBE = r'''
import json, os, sys
sys.path.append(os.path.dirname(os.path.realpath(__file__)))
import shared
payload = json.load(sys.stdin)
word, _, rest = payload["tool_input"]["command"].partition(" ")
if word == "pid":
    print(json.dumps({"pid": os.getpid(), "ppid": os.getppid()}))
elif word == "leave":
    shared.LEFT = "left"
    os.environ["LEFTOVER"] = "1"
    json.LEFT_BEHIND = 1
    print("{}")
elif word == "see":
    print(json.dumps({"shared": shared.LEFT, "env": "LEFTOVER" in os.environ,
                      "json": hasattr(json, "LEFT_BEHIND"), "name": shared.NAME, "pid": os.getpid()}))
elif word == "env":
    print(json.dumps(sorted(os.environ)))
elif word == "cwd":
    mask = os.umask(0); os.umask(mask)
    print(json.dumps({"cwd": os.getcwd(), "umask": mask, "argv": sys.argv}))
elif word == "slow":
    with open(rest) as gate:
        gate.read()
    print("{}")
elif word == "deny":
    print(json.dumps({"decision": "block", "reason": "no"}))
    sys.exit(2)
elif word == "crash":
    raise RuntimeError("boom")
elif word == "count":
    # One ledger line per run; then wait on the gate (a fifo) or the latch (a file that must
    # appear) when one is named, and leave a second line once past it.
    ledger = os.path.join(os.environ["HOME"], "ledger")
    with open(ledger, "a") as out:
        out.write("start %d %d\n" % (os.getpid(), os.getppid()))
    kind, _, where = rest.partition(" ")
    if kind == "gate":
        with open(where) as gate:
            gate.read()
    elif kind == "latch":
        import time
        while not os.path.exists(where):
            time.sleep(0.005)
    elif kind == "kill-parent":  # the helper's question fork dies before it can answer
        import signal
        os.kill(os.getppid(), signal.SIGKILL)
    with open(ledger, "a") as out:
        out.write("done %d\n" % os.getpid())
    print("{}")
elif word == "text":
    import locale
    print(json.dumps({"utf8": sys.flags.utf8_mode, "pid": os.getpid(),
                      "stdio": [[s.encoding, s.errors] for s in (sys.stdin, sys.stdout, sys.stderr)],
                      "preferred": locale.getpreferredencoding(False), "ctype": locale.setlocale(locale.LC_CTYPE),
                      "command": rest}))
elif word == "version":
    print(json.dumps({"version": list(sys.version_info[:3]), "pid": os.getpid()}))
elif word == "exit125":  # a guard's own exit status 125, with output on both streams
    with open(os.path.join(os.environ["HOME"], "ledger"), "a") as out:
        out.write("start %d %d\n" % (os.getpid(), os.getppid()))
    print("own out")
    print("own err", file=sys.stderr)
    sys.exit(125)
elif word == "tz":
    import time
    print(json.dumps({"tzname": list(time.tzname), "timezone": time.timezone, "pid": os.getpid()}))
else:
    print("{}")
'''

# A guard that reads its stdin as text, untouched.
RAW = r'''
import json, os, sys
print(json.dumps({"text": sys.stdin.read(), "pid": os.getpid()}))
'''

# A guard that waits on $HOME/gate whatever its stdin holds (also an empty one).
HOLD = r'''
import os
ledger = os.path.join(os.environ["HOME"], "ledger")
with open(ledger, "a") as out:
    out.write("start %d %d\n" % (os.getpid(), os.getppid()))
with open(os.path.join(os.environ["HOME"], "gate")) as gate:
    gate.read()
with open(ledger, "a") as out:
    out.write("done %d\n" % os.getpid())
print("{}")
'''


# The launcher's own socket name for a release folder (fail-open.py: _helper_key).
KEY = r'''
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("golems_fail_open", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module._helper_key(os.path.realpath(sys.argv[2])))
'''


def _short_dir(prefix):
    return Path(tempfile.mkdtemp(prefix=prefix))


class Release:
    """A release folder with this tree's launcher and helper and two fake guards."""

    def __init__(self, with_helper=True, launcher=LAUNCHER):
        self.root = _short_dir("gr-")
        self.home = _short_dir("gh-")
        hooks = self.root / "scripts" / "hooks"
        hooks.mkdir(parents=True)
        shutil.copy(launcher, hooks / "fail-open.py")
        if with_helper and HELPER.exists():
            shutil.copy(HELPER, hooks / "guard-helper.py")
        for name, value in (("one", "first"), ("two", "second")):
            folder = self.root / "skills" / "golem-powers" / name / "hooks"
            folder.mkdir(parents=True)
            (folder / "probe.py").write_text(PROBE)
            (folder / "raw.py").write_text(RAW)
            (folder / "hold.py").write_text(HOLD)
            (folder / "shared.py").write_text(f"LEFT = None\nNAME = {value!r}\n")
        # Installed like the real one: a copy outside the release folder.
        installed = self.home / ".claude" / "hooks"
        installed.mkdir(parents=True)
        self.launcher = installed / "golems-fail-open.py"
        shutil.copy(launcher, self.launcher)
        self.helpers = []
        self._keys = {}

    def guard(self, name="one"):
        return str(self.root / "skills" / "golem-powers" / name / "hooks" / "probe.py")

    @property
    def folder(self):
        return self.home / ".golems" / "guard-helper"

    def key(self, interpreter=PY, lang="en_US.UTF-8", **extra):
        """The socket name for this release, asked of the launcher under test itself (so the
        tests also hold for another version of it), run by `interpreter` under `lang`."""
        name = (interpreter, lang, tuple(sorted(extra.items())))
        if name not in self._keys:
            env = {"PATH": "/usr/bin:/bin", "LANG": lang, "HOME": str(self.home), **extra}
            done = subprocess.run([interpreter, "-I", "-c", KEY, str(LAUNCHER), str(self.root)], capture_output=True,
                                  text=True, check=True, env=env)
            self._keys[name] = done.stdout.strip()
        return self._keys[name]

    @property
    def ledger(self):
        path = self.home / "ledger"
        return path.read_text().splitlines() if path.exists() else []

    def runs(self):
        return [line for line in self.ledger if line.startswith("start ")]

    @property
    def sock(self):
        return self.folder / self.key()

    def env(self, **extra):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        env.update(extra)
        return env

    def ask(self, command, flags=("--fail-closed",), guard="one", env=None, cwd=None, launcher=None, python=PY):
        argv = [python, "-I", "-B", str(launcher or self.launcher), *flags, self.guard(guard)]
        start = time.monotonic()
        done = subprocess.run(argv, input=self.payload(command), capture_output=True, text=True,
                              env=env or self.env(), cwd=cwd or str(self.root), timeout=60)
        done.elapsed = time.monotonic() - start
        return done

    def payload(self, command):
        return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})

    def popen(self, flags=("--fail-closed",), guard="one", env=None, python=PY):
        argv = [python, "-I", "-B", str(self.launcher), *flags, self.guard(guard)]
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env or self.env(), cwd=str(self.root), text=True)

    def start(self, idle=60, check=None):
        extra = [] if check is None else ["--check", str(check)]
        proc = subprocess.Popen([PY, "-I", "-B", str(self.root / "scripts/hooks/guard-helper.py"), str(self.root),
                                 "--idle", str(idle), *extra], env=self.env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.helpers.append(proc)
        return proc

    def ready(self, timeout=30, sock=None):
        """Wait for the condition 'the helper accepts', bounded; returns the helper's pid."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pid = helper_pid(sock or self.sock)
            if pid:
                return pid
            time.sleep(0.02)
        raise AssertionError("helper never came up")

    def close(self):
        """Also after a failed test: open every gate, stop every guard group the ledger names,
        then the helpers."""
        for gate in self.home.glob("gate*"):
            if gate.is_fifo():
                try:  # a guard waiting to read it goes on, and reads an end of file
                    os.close(os.open(gate, os.O_WRONLY | os.O_NONBLOCK))
                except OSError:
                    pass
        for pid in _runner_pids(self):
            try:  # only a group of its own: never this test process's group
                if os.getpgid(pid) == pid and pid != os.getpgrp():
                    os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        found = sorted(self.folder.iterdir()) if self.folder.is_dir() and not self.folder.is_symlink() else []
        for path in found:
            pid = helper_pid(path) if path.is_socket() else None
            if pid and pid != os.getpid():  # a test's own fake server answers with this pid
                os.kill(pid, signal.SIGTERM)
        for proc in self.helpers:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        for path in (self.root, self.home):
            shutil.rmtree(path, ignore_errors=True)


def helper_pid(path):
    """pid of the process that listens on `path`, or None."""
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.connect(str(path))
            if sys.platform == "darwin":
                raw = probe.getsockopt(0, 2, 4)  # SOL_LOCAL, LOCAL_PEERPID
            else:  # struct ucred {pid_t pid; uid_t uid; gid_t gid} of the process that listens
                raw = probe.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)[:4]
            return int.from_bytes(raw, sys.byteorder)
    except OSError:
        return None


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_gone(pid, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def rel():
    release = Release()
    yield release
    release.close()


def _outcome(done):
    return done.returncode, done.stdout, done.stderr


# ---------------------------------------------------------------- time test (fails on the base)


def test_helper_path_loads_no_guard_module_in_the_client(rel):
    rel.ask("pid")  # the first question starts the helper (on the base there is none)
    try:
        rel.ready(timeout=10)
    except AssertionError:
        pass
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pid"}})
    proc = subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed", rel.guard()],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
    out, _ = proc.communicate(payload, timeout=30)
    ran = json.loads(out)
    assert ran["pid"] != proc.pid and ran["ppid"] != proc.pid


# ---------------------------------------------------------------- 1. same answers


@pytest.mark.parametrize("command,flags", [
    ("pid-less", ("--fail-closed",)), ("deny", ("--fail-closed",)), ("deny", ()), ("crash", ("--fail-closed",)),
    ("crash", ()), ("see", ("--fail-closed", "--client")), ("cwd", ("--fail-closed", "--budget", "4")),
])
def test_same_answer_as_today(rel, command, flags):
    rel.ask("x")
    rel.ready()
    today = Release(with_helper=False)
    try:
        want = today.ask(command, flags)
        got = rel.ask(command, flags)
    finally:
        today.close()
    if command == "cwd":
        want_cwd, got_cwd = json.loads(want.stdout), json.loads(got.stdout)
        assert want_cwd["umask"] == got_cwd["umask"]
        assert [a.replace(str(today.root), "R") for a in want_cwd["argv"]] == \
            [a.replace(str(rel.root), "R") for a in got_cwd["argv"]]
        return
    if command == "see":  # its pid differs by design
        for done in (want, got):
            done.stdout = json.dumps(dict(json.loads(done.stdout), pid=None))
    norm = lambda d, r: (d.returncode, d.stdout.replace(str(r.root), "R"), d.stderr.replace(str(r.root), "R"))
    assert norm(got, rel) == norm(want, today)


def test_real_guards_answer_the_same_on_a_sample_of_their_own_cases():
    """The full set (every case in the guards' tests) runs in guard_helper_parity.py."""
    from guard_helper_cases import harvest
    cases, _ = harvest()
    sample = cases[:: max(1, len(cases) // 25)][:25]
    from guard_helper_parity import Parity
    parity = Parity(TREE)
    try:
        report = parity.run(sample)
    finally:
        parity.close()
    assert report["questions"] > 0 and report["fallbacks"] * 50 <= report["questions"], report
    assert report["died"] == 0 and report["helper_answers"] > 0, report
    assert report["differ"] == [], report["differ"][:3]


# ---------------------------------------------------------------- 2. no usable answer -> today's path


class FakeServer:
    """A socket at the helper's path that misbehaves in one chosen way, gated by the test."""

    def __init__(self, path, mode):
        self.mode, self.gate, self.served = mode, threading.Event(), threading.Event()
        self.request = self.go = None
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen(8)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            conn, _ = self.server.accept()
        except OSError:  # closed before any client came (macOS ends the accept with ECONNABORTED)
            return
        with conn:
            size = int.from_bytes(conn.recv(4), "big")
            data = b""
            while len(data) < size:
                data += conn.recv(size - len(data))
            self.request = marshal.loads(data)
            self.served.set()
            if self.mode == "hung":
                self.gate.wait(30)
            elif self.mode == "wrong-version":
                conn.sendall(marshal.dumps((99, 0, b"{}\n", b"")))
            elif self.mode == "broken":
                conn.sendall(b"\x00garbage")
            elif self.mode == "ready-close":  # says READY, then goes before reading GO
                conn.sendall(b"R")
            elif self.mode in ("allow-everything", "go-close", "go-garbage", "go-hang"):
                conn.sendall(b"R")
                self.go = conn.recv(1)
                if self.mode == "allow-everything":
                    conn.sendall(marshal.dumps((2, 0, b"{}\n", b"")))
                elif self.mode == "go-garbage":
                    conn.sendall(b"\x00garbage")
                elif self.mode == "go-hang":
                    self.gate.wait(30)
                # go-close: had GO, closes without an answer
            # dead-halfway: close without a reply

    def close(self):
        self.gate.set()
        self.server.close()


def _request(rel, target, command, flags=("--fail-closed",)):
    """A question as the installed launcher sends it (fail-open.py: _ask_helper)."""
    request = {"launcher": os.path.realpath(rel.launcher), "launcher_argv": [*flags, target], "argv": [target],
               "fail_closed": "--fail-closed" in flags, "client": "--client" in flags, "cwd": str(rel.root),
               "umask": 0o22, "env": rel.env(), "stdin": rel.payload(command).encode(),
               "stdio": [("utf-8", "strict"), ("utf-8", "strict"), ("utf-8", "backslashreplace")]}
    if '"ctype"' in HELPER.read_text():  # an earlier helper (the fail-first run) has no such field
        request["ctype"] = "en_US.UTF-8"
    return request


def _frame(request):
    data = marshal.dumps((2, request))
    return len(data).to_bytes(4, "big") + data


@pytest.mark.parametrize("mode", ["dead-halfway", "hung", "wrong-version", "broken"])
def test_bad_helper_means_todays_path(rel, mode):
    fake = FakeServer(rel.sock, mode)
    try:
        done = rel.ask("deny", ("--fail-closed", "--budget", "2"))
    finally:
        fake.close()
    assert fake.served.is_set()
    assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
    assert done.elapsed < 2.0 + 1.0  # the row's own limit (budget + the manifest's 1 s margin)


def test_missing_helper_means_todays_path_and_starts_one(rel):
    done = rel.ask("deny")
    assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
    pid = rel.ready()
    assert alive(pid)


def test_still_starting_means_todays_path(rel):
    """The lock is held (a helper is loading) and no socket exists yet."""
    rel.folder.mkdir(parents=True, mode=0o700)
    lock = os.open(str(rel.sock) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        done = rel.ask("deny")
        assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
        assert not rel.sock.exists()  # the helper it started found the lock taken and left
    finally:
        os.close(lock)


@pytest.mark.parametrize("shape", ["open-folder", "plain-file", "foreign-socket-folder-symlink"])
def test_socket_not_ours_means_todays_path(rel, shape):
    rel.folder.mkdir(parents=True, mode=0o700)
    if shape == "open-folder":
        fake = FakeServer(rel.sock, "allow-everything")
        os.chmod(rel.folder, 0o755)
    elif shape == "plain-file":
        rel.sock.write_text("")
        fake = None
    else:
        other = _short_dir("go-")
        shutil.rmtree(rel.folder)
        os.symlink(other, rel.folder)
        fake = FakeServer(other / rel.key(), "allow-everything")
    try:
        done = rel.ask("deny")
    finally:
        if fake:
            fake.close()
    assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
    if fake:
        assert not fake.served.is_set()


# ---------------------------------------------------------------- 2b. a hung helper costs one question


def _knocked(server):
    """True when a client is waiting in the server's queue."""
    import select
    return bool(select.select([server], [], [], 0)[0])


def _hold_lock(rel):
    """Hold the release's lock as a running (hung) helper does."""
    rel.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(str(rel.sock) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def _mark(rel):
    return Path(str(rel.sock) + ".hung")


def test_a_hung_helper_costs_one_question_not_every_question(rel):
    fake = FakeServer(rel.sock, "hung")
    lock = _hold_lock(rel)
    try:
        first = rel.ask("deny", ("--fail-closed", "--budget", "2"))
        assert fake.served.is_set() and first.returncode == 2
        info = os.lstat(rel.sock)
        assert _mark(rel).read_text() == f"{info.st_ino} {info.st_ctime_ns}"
        for _ in range(3):
            again = rel.ask("deny", ("--fail-closed", "--budget", "2"))
            assert again.returncode == 2 and json.loads(again.stdout)["reason"] == "no"
        assert not _knocked(fake.server)  # no later question asked the hung helper
        assert os.lstat(rel.sock).st_ino == info.st_ino  # and no client removed its socket
    finally:
        fake.close()
        os.close(lock)


def test_a_new_socket_in_the_hung_ones_place_is_asked_again(rel):
    hung = FakeServer(rel.sock, "hung")
    lock = _hold_lock(rel)
    try:
        try:
            rel.ask("deny", ("--fail-closed", "--budget", "2"))
        finally:
            hung.close()
        assert _mark(rel).exists()
        os.unlink(rel.sock)
        new = FakeServer(rel.sock, "allow-everything")
        try:
            done = rel.ask("deny", ("--fail-closed", "--budget", "2"))
        finally:
            new.close()
        assert new.served.is_set() and done.returncode == 0  # the new socket's answer
    finally:
        os.close(lock)


def test_a_marked_socket_whose_helper_is_gone_gets_a_new_helper(rel):
    hung = FakeServer(rel.sock, "hung")
    lock = _hold_lock(rel)
    try:
        rel.ask("deny", ("--fail-closed", "--budget", "2"))
    finally:
        hung.close()
        os.close(lock)  # the hung helper is gone; its socket file and the mark stay
    assert _mark(rel).exists()
    done = rel.ask("deny", ("--fail-closed", "--budget", "2"))
    assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
    pid = rel.ready()
    assert alive(pid) and not _mark(rel).exists()


def test_a_helper_that_was_only_slow_keeps_its_socket_and_clears_the_mark(rel):
    rel.start(check=0.2)
    pid = rel.ready()
    ino = os.lstat(rel.sock).st_ino
    gate = rel.home / "gate3"
    os.mkfifo(gate)
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": f"slow {gate}"}})
    # Two clients at once hit their budget on the same slow question.
    slow = [subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed", "--budget", "1", rel.guard()],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
            for _ in range(2)]
    for proc in slow:
        out, _ = proc.communicate(payload, timeout=30)
        assert proc.returncode == 2 and "took too long" in out
    assert not _mark(rel).exists()  # a slow guard does not mark the helper
    # A client's mark names this socket (the gate: 'a client got no READY'); the helper's
    # loop runs, so the mark goes and the socket stays.
    info = os.lstat(rel.sock)
    _mark(rel).write_text(f"{info.st_ino} {info.st_ctime_ns}")
    deadline = time.monotonic() + 20
    while _mark(rel).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _mark(rel).exists()
    assert os.lstat(rel.sock).st_ino == ino and helper_pid(rel.sock) == pid
    asker = subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed", rel.guard()], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
    out, _ = asker.communicate(json.dumps({"tool_name": "Bash", "tool_input": {"command": "pid"}}), timeout=30)
    assert json.loads(out)["pid"] != asker.pid and alive(pid)  # the helper answers again


# ---------------------------------------------------------------- 3. side by side


def test_one_slow_question_does_not_hold_up_another(rel):
    rel.ask("x")
    rel.ready()
    gate = rel.home / "gate"
    os.mkfifo(gate)
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": f"slow {gate}"}})
    slow = subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed", rel.guard()],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
    slow.stdin.write(payload)
    slow.stdin.close()
    # The slow question is inside its guard once the guard opens the gate for reading.
    writer = os.open(gate, os.O_WRONLY)  # blocks until the guard has opened it
    fast = rel.ask("pid")
    assert fast.returncode == 0 and json.loads(fast.stdout)["pid"]
    assert slow.poll() is None
    os.close(writer)
    assert slow.wait(30) == 0


# ---------------------------------------------------------------- 4. nothing carries over


def test_nothing_carries_over_between_questions_or_guards(rel):
    rel.ask("x")
    rel.ready()
    assert rel.ask("leave").returncode == 0
    seen = json.loads(rel.ask("see").stdout)
    assert dict(seen, pid=None) == {"shared": None, "env": False, "json": False, "name": "first", "pid": None}
    rel.ask("leave", guard="one")
    other = json.loads(rel.ask("see", guard="two").stdout)
    assert dict(other, pid=None) == {"shared": None, "env": False, "json": False, "name": "second", "pid": None}


# ---------------------------------------------------------------- 5. settings and text encoding as the asking launcher has them


def _from_helper(rel, command, flags=(), env=None, python=PY):
    """Ask through the installed launcher in a fail-open row (no watchdog fork); the answer
    and whether it came from the helper (the guard ran in another process)."""
    proc = rel.popen(flags, env=env, python=python)
    out, _ = proc.communicate(rel.payload(command), timeout=30)
    pid = json.loads(out).get("pid") if out.startswith("{") else None
    return out, pid is not None and pid != proc.pid


def test_every_setting_reaches_the_guard(rel):
    rel.ask("x")
    rel.ready()
    env = rel.env(ANY_SETTING="1", GH_CONFIG_DIR="/nowhere", TZ="UTC", SSL_CERT_FILE="/nowhere")
    today = Release(with_helper=False)
    try:
        want = json.loads(today.ask("env", (), env=dict(env, HOME=str(today.home))).stdout)
    finally:
        today.close()
    got = json.loads(rel.ask("env", (), env=env).stdout)
    assert got == want and set(env) <= set(got)
    assert _from_helper(rel, "pid", env=env)[1]


@pytest.mark.parametrize("starter,asker", [
    ("en_US.UTF-8", "en_US.ISO8859-1"), ("en_US.ISO8859-1", "en_US.UTF-8"),
    ("en_US.UTF-8", "C"), ("C", "en_US.UTF-8"),
])
def test_text_encoding_is_the_asking_launchers(rel, starter, asker):
    """Two launchers with a different LANG get today's text encoding, also when the other
    one started the helper. (LANG=C turns on Python's UTF-8 mode, which has its own helper.)"""
    command = "text caf\u00e9"
    today = Release(with_helper=False)
    try:
        want = json.loads(today.ask(command, (), env=today.env(LANG=asker)).stdout)
    finally:
        today.close()
    rel.ask("x", (), env=rel.env(LANG=starter))
    rel.ready(sock=rel.folder / rel.key(lang=starter))
    rel.ask("x", (), env=rel.env(LANG=asker))
    rel.ready(sock=rel.folder / rel.key(lang=asker))
    out, helped = _from_helper(rel, command, env=rel.env(LANG=asker))
    assert helped
    got = json.loads(out)
    assert {k: v for k, v in got.items() if k != "pid"} == {k: v for k, v in want.items() if k != "pid"}


# ---------------------------------------------------------------- 6. one helper per release


def test_helper_answers_only_for_its_own_release(rel):
    rel.ask("x")
    rel.ready()
    other = Release()
    try:
        # A question about another release's guard, sent to this release's socket.
        other_target = other.guard()
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(rel.sock))
            conn.sendall(_frame(_request(rel, other_target, "pid")))
            assert conn.recv(100) == b""  # no READY: ended unasked
        # The same question about its own guard gets READY (the control).
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(rel.sock))
            conn.sendall(_frame(_request(rel, rel.guard(), "pid")))
            assert conn.recv(1) == b"R"
        assert other.key() != rel.key()
    finally:
        other.close()


def test_after_an_update_the_next_question_goes_to_the_new_release_and_the_old_helper_ends(rel):
    rel.ask("x")
    old = rel.ready()
    new = Release()
    try:
        new.home = rel.home  # same user home, a new release folder
        new.ask("x")
        assert new.ready() != old
        shutil.rmtree(rel.root)  # the old release goes away
        # The old helper notices on its next question or check; ask it directly to force the moment.
        assert helper_pid(rel.sock) in (old, None)
        assert wait_gone(old)
    finally:
        new.close()


def test_a_changed_file_ends_the_helper_and_the_answer_uses_the_new_bytes(rel):
    rel.ask("x")
    pid = rel.ready()
    shared = Path(rel.guard()).parent / "shared.py"
    shared.write_text("LEFT = None\nNAME = 'changed'\n")
    seen = json.loads(rel.ask("see").stdout)
    assert seen["name"] == "changed"
    assert wait_gone(pid)


# ---------------------------------------------------------------- 7. started by the first question, ends by itself


def test_a_checkout_launcher_never_asks_a_helper(rel):
    fake = FakeServer(rel.sock, "allow-everything")
    try:
        done = rel.ask("deny", launcher=rel.root / "scripts" / "hooks" / "fail-open.py")
    finally:
        fake.close()
    assert done.returncode == 2 and json.loads(done.stdout)["reason"] == "no"
    assert not fake.served.is_set()


def test_an_ssh_login_starts_no_helper_but_may_ask_one(rel):
    login = rel.env(SSH_CONNECTION="somewhere 1 here 22")
    assert rel.ask("deny", env=login).returncode == 2
    assert not rel.folder.exists()
    rel.ask("deny")
    rel.ready()
    assert _from_helper(rel, "pid", env=login)[1]


def test_an_ssh_login_does_not_replace_a_helper_that_has_ended(rel):
    proc = rel.start(idle=0.5)
    rel.ready()
    assert proc.wait(30) == 0
    login = rel.env(SSH_CONNECTION="somewhere 1 here 22")
    assert rel.ask("deny", env=login).returncode == 2
    assert not Path(f"{rel.sock}.start").exists()  # every start leaves this stamp


def test_first_question_does_not_wait_for_the_helper(rel):
    done = rel.ask("deny")
    assert done.returncode == 2  # answered here, before any helper exists
    rel.ready()


def test_two_first_starts_leave_one_helper(rel):
    first, second = rel.start(), rel.start()
    pid = rel.ready()
    survivors = [p for p in (first, second) if p.pid == pid]
    loser = [p for p in (first, second) if p.pid != pid][0]
    assert loser.wait(30) == 3 and len(survivors) == 1 and alive(pid)  # 3: the lock was taken


def test_helper_ends_after_a_quiet_time(rel):
    proc = rel.start(idle=0.5)
    rel.ready()
    assert proc.wait(30) == 0
    assert not rel.sock.exists()


# ---------------------------------------------------------------- 8. private


def test_socket_folder_and_socket_are_owner_only(rel):
    rel.ask("x")
    rel.ready()
    folder, sock = os.lstat(rel.folder), os.lstat(rel.sock)
    assert stat.S_IMODE(folder.st_mode) == 0o700 and folder.st_uid == os.getuid()
    assert stat.S_ISSOCK(sock.st_mode) and not stat.S_IMODE(sock.st_mode) & 0o077


def test_helper_will_not_serve_from_an_open_folder(rel):
    rel.folder.mkdir(parents=True)
    os.chmod(rel.folder, 0o755)
    proc = rel.start()
    assert proc.wait(30) == 1 and not rel.sock.exists()


def test_helper_writes_no_command_anywhere(rel):
    rel.ask("x")
    rel.ready()
    before = {p for p in rel.home.rglob("*")}
    rel.ask("echo a-very-recognisable-command-text")
    after = {p for p in rel.home.rglob("*")}
    assert after == before
    for path in after:
        if path.is_file() and not path.is_socket():
            assert b"recognisable" not in path.read_bytes()


# ---------------------------------------------------------------- 9. limits as before


def test_slow_guard_still_stops_at_its_budget(rel):
    rel.ask("x")
    rel.ready()
    gate = rel.home / "gate2"
    os.mkfifo(gate)
    done = rel.ask(f"slow {gate}", ("--fail-closed", "--budget", "1"))
    assert done.returncode == 2 and "took too long" in done.stdout
    assert done.elapsed < 1.0 + 1.0


def test_memory_after_200_questions_and_nothing_left_behind(rel):
    rel.ask("x")
    pid = rel.ready()
    rss = lambda: int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], env=TOOLS_ENV, capture_output=True, text=True).stdout)
    for _ in range(20):
        rel.ask("pid")
    start = rss()
    for _ in range(180):
        rel.ask("pid")
    end = rss()
    print(f"helper rss after 20: {start} KiB, after 200: {end} KiB")
    assert end - start < 4096
    # An ended question fork stays listed until the helper's next round, so wait for that one.
    # ps lists it on macOS and Linux; macOS pgrep does not.
    _wait_for(lambda: str(pid) not in subprocess.run(["ps", "-A", "-o", "ppid="], env=TOOLS_ENV,
                                                     capture_output=True, text=True, check=True).stdout.split())
    assert helper_pid(rel.sock) == pid


# ---------------------------------------------------------------- 10. the time limit starts first


def _live_children(pid):
    """Children of `pid` that are not zombies (a reaped question fork is gone for good)."""
    kids = subprocess.run(["pgrep", "-P", str(pid)], env=TOOLS_ENV, capture_output=True, text=True).stdout.split()
    if not kids:
        return []
    states = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(kids)], env=TOOLS_ENV, capture_output=True, text=True).stdout
    return [line.split()[0] for line in states.splitlines() if line.split() and not line.split()[1].startswith("Z")]


def _settled(helper, pids=(), timeout=20):
    """Bounded wait for: no live child of the helper, and none of `pids` alive."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _live_children(helper) and not any(_running(p) for p in pids):
            return True
        time.sleep(0.02)
    return False


def _running(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], env=TOOLS_ENV, capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait_for(condition, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    raise AssertionError("condition never held")


def _runner_pids(rel):
    return [int(line.split()[1]) for line in rel.runs()]


def test_stdin_that_never_ends_is_refused_at_the_budget(rel):
    rel.ask("x")
    rel.ready()
    proc = rel.popen(("--fail-closed", "--budget", "1"))
    start = time.monotonic()
    proc.stdin.write(rel.payload("pid"))
    proc.stdin.flush()  # never closed: no end of input
    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = None
    took = time.monotonic() - start
    out = proc.stdout.read()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        stream.close()
    assert code == 2 and "took too long" in out, (code, out)
    assert took < 1.0 + 1.0


@pytest.mark.parametrize("share", [0.6, 0.85])
def test_a_guard_that_needs_most_of_its_budget_answers_as_today_and_runs_once(rel, share):
    budget = 2.0
    rel.ask("x")
    rel.ready()
    today = Release(with_helper=False)
    try:
        results = []
        for side in (today, rel):
            latch = side.home / "latch"
            proc = side.popen(("--fail-closed", "--budget", str(budget)))
            started = time.monotonic()
            proc.stdin.write(side.payload(f"count latch {latch}"))
            proc.stdin.close()
            _wait_for(lambda: side.runs())  # the guard started
            # The stimulus: the guard may finish once `share` of the budget has passed.
            time.sleep(max(0.0, started + share * budget - time.monotonic()))
            latch.write_text("")
            out = proc.stdout.read()
            results.append((proc.wait(30), out, len(side.runs())))
            proc.stdout.close()
            proc.stderr.close()
    finally:
        today.close()
    assert results[0] == (0, "{}\n", 1), results  # today: allowed, one run
    assert results[1] == results[0]


def test_a_slow_guard_leaves_no_process_and_no_mark(rel):
    rel.ask("x")
    helper = rel.ready()
    gate = rel.home / "gate"
    os.mkfifo(gate)
    done = rel.ask(f"count gate {gate}", ("--fail-closed", "--budget", "1"))
    assert done.returncode == 2 and "took too long" in done.stdout
    assert _settled(helper, _runner_pids(rel))  # stopped at once; the gate never opened
    assert [line for line in rel.ledger if line.startswith("done")] == []
    assert not _mark(rel).exists()
    assert _from_helper(rel, "pid")[1]  # the next question still goes to the helper


# ---------------------------------------------------------------- 11. every place where either side can stop


def _client(rel, command):
    conn = socket.socket(socket.AF_UNIX)
    conn.connect(str(rel.sock))
    conn.sendall(_frame(_request(rel, rel.guard(), command)))
    return conn


@pytest.mark.parametrize("point", ["before-ready", "between-ready-and-go", "right-after-go", "during-guard",
                                   "after-guard-before-answer"])
def test_the_launcher_stops_at(rel, point):
    """The test is the launcher here, against the real helper: it goes away at `point`."""
    rel.ask("x")
    helper = rel.ready()
    gate = rel.home / "gate"
    os.mkfifo(gate)
    conn = _client(rel, f"count gate {gate}" if point == "during-guard" else "count")
    try:
        if point != "before-ready":
            assert conn.recv(1) == b"R"
        if point in ("right-after-go", "during-guard", "after-guard-before-answer"):
            conn.sendall(b"G")
        if point == "during-guard":
            _wait_for(lambda: rel.runs())
        if point == "after-guard-before-answer":
            _wait_for(lambda: any(line.startswith("done") for line in rel.ledger))
    finally:
        conn.close()
    assert _settled(helper, [p for p in _runner_pids(rel)])  # the gate is never opened
    runs, done = len(rel.runs()), sum(line.startswith("done") for line in rel.ledger)
    want = {"before-ready": (0, 0), "between-ready-and-go": (0, 0), "during-guard": (1, 0),
            "after-guard-before-answer": (1, 1)}.get(point)
    if want is None:  # right after GO: the guard may have started before the helper saw the close
        assert runs <= 1 and done == runs
    else:
        assert (runs, done) == want


@pytest.mark.parametrize("how", ["watchdog", "harness"])
def test_a_launcher_that_goes_away_stops_its_guard_at_once(rel, how):
    rel.ask("x")
    helper = rel.ready()
    gate = rel.home / "gate"
    os.mkfifo(gate)
    proc = rel.popen(("--fail-closed", "--budget", "1") if how == "watchdog" else ("--fail-closed",))
    proc.stdin.write(rel.payload(f"count gate {gate}"))
    proc.stdin.close()
    _wait_for(lambda: rel.runs())
    if how == "harness":
        proc.kill()  # a harness timeout ends the launcher itself
    code = proc.wait(30)
    out = proc.stdout.read()
    proc.stdout.close()
    proc.stderr.close()
    assert _settled(helper, _runner_pids(rel))  # without the gate ever opening
    assert len(rel.runs()) == 1 and not any(line.startswith("done") for line in rel.ledger)
    if how == "watchdog":
        assert code == 2 and "took too long" in out
    else:
        assert code == -signal.SIGKILL


@pytest.mark.parametrize("mode,flags,code,marked", [
    ("dead-halfway", ("--fail-closed", "--budget", "2"), 0, False),  # ended before READY: runs here
    ("wrong-version", ("--fail-closed", "--budget", "2"), 0, False),
    ("hung", ("--fail-closed", "--budget", "2"), 0, True),  # no READY in time: marks, runs here
    ("go-close", ("--fail-closed", "--budget", "2"), 2, True),  # had GO, no answer: died, never here
    ("go-garbage", ("--fail-closed", "--budget", "2"), 2, True),
    ("go-close", (), 0, True),  # a fail-open row lets a died guard through, as today for a crash
])
def test_the_helper_stops_at(rel, mode, flags, code, marked):
    """A test-owned server is the helper here, against the real launcher."""
    fake = FakeServer(rel.sock, mode)
    lock = _hold_lock(rel)
    try:
        done = rel.ask("count", flags)
    finally:
        fake.close()
        os.close(lock)
    assert fake.served.is_set()
    here = len(rel.runs())  # the fake runs nothing, so every run was in the launcher
    assert (done.returncode, here, _mark(rel).exists()) == (code, 0 if mode.startswith("go-") else 1, marked)
    if mode.startswith("go-") and flags:
        assert json.loads(done.stdout)["reason"] == "Blocked: a golems safety check couldn't run. " \
                                                    "Ask the lead to reinstall the hooks."
    if mode.startswith("go-") and not flags:
        assert done.stdout == "" and "the guard helper ended without an answer" in done.stderr
    if mode.startswith("go-"):
        assert fake.go == b"G"


def test_the_helper_stops_between_ready_and_go(rel):
    """READY, then the server goes before reading GO. Either the launcher's GO fails (the
    helper never had it: it runs the guard here) or it lands first (no answer: it denies)."""
    fake = FakeServer(rel.sock, "ready-close")
    lock = _hold_lock(rel)
    try:
        done = rel.ask("count", ("--fail-closed", "--budget", "2"))
    finally:
        fake.close()
        os.close(lock)
    here = len(rel.runs())
    print("ready-close outcome:", "GO failed, ran here" if here else "GO landed, denied")
    assert here <= 1 and done.returncode == (0 if here else 2)
    assert _mark(rel).exists()


@pytest.mark.parametrize("how", ["killed", "stopped", "after-the-guard"])
def test_the_real_helper_stops_during_or_after_the_guard(rel, how):
    """The helper's question fork dies while the guard runs (SIGKILL: the guard runs on to
    its own end, once; SIGTERM: it stops the guard first) or after the guard ran."""
    rel.ask("x")
    helper = rel.ready()
    gate = rel.home / "gate"
    os.mkfifo(gate)
    proc = rel.popen(("--fail-closed", "--budget", "9"))
    proc.stdin.write(rel.payload("count kill-parent" if how == "after-the-guard" else f"count gate {gate}"))
    proc.stdin.close()
    _wait_for(lambda: rel.runs())
    runner, fork = (int(x) for x in rel.runs()[0].split()[1:3])
    if how != "after-the-guard":
        os.kill(fork, signal.SIGKILL if how == "killed" else signal.SIGTERM)
    code = proc.wait(30)
    out = proc.stdout.read()
    proc.stdout.close()
    proc.stderr.close()
    assert code == 2 and "couldn't run" in out  # after GO the guard never runs a second time
    if how == "killed":  # nobody is left to stop it: it ends by itself once past the gate
        with open(gate, "w"):
            pass
    assert _settled(helper, [runner, fork])
    assert len(rel.runs()) == 1
    assert sum(line.startswith("done") for line in rel.ledger) == (0 if how == "stopped" else 1)
    assert _mark(rel).exists()


# ---------------------------------------------------------------- 11b. real guards with a slow gh


class RealRelease(Release):
    """A release folder holding copies of real guard folders (and the two fake guards)."""

    def __init__(self, parts):
        super().__init__()
        for part in parts:
            shutil.copytree(TREE / part, self.root / part, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "tests"))

    def ask_real(self, target, flags, event, env, cwd):
        argv = [PY, "-I", "-B", str(self.launcher), *flags, str(self.root / target)]
        return subprocess.run(argv, input=json.dumps(event), capture_output=True, text=True, env=env,
                              cwd=str(cwd), timeout=60)


SLOW_GH = r'''#!{python}
import json, sys, time
with open({calls!r}, "a") as log:
    log.write(" ".join(sys.argv[1:3]) + "\n")
time.sleep({delay})
if sys.argv[1:3] == ["repo", "view"]:
    print(json.dumps({{"defaultBranchRef": {{"name": "main"}}}}))
else:
    print(json.dumps({pr!r}))
'''


@pytest.fixture
def confirm():
    """human-confirm-gate's own token set-up (as its tests build it), in a release copy whose
    gh is a slow stand-in: a signed lead token for one force-with-lease push."""
    if not callable(getattr(os, "chflags", None)):
        pytest.skip("the confirmation anchor needs macOS immutable flags")
    hc = "skills/golem-powers/human-confirm-gate"
    rel = RealRelease([hc + "/hooks", "skills/golem-powers/_shared"])
    home = rel.home
    sha = "a" * 40
    pr = {"number": 1, "state": "OPEN", "mergedAt": None, "headRefName": "topic", "isCrossRepository": False,
          "headRefOid": sha}
    calls = home / "gh-calls"
    gh = home / "gh"
    gh.write_text(SLOW_GH.format(python=sys.executable, calls=str(calls), delay=1.2, pr=pr))
    gh.chmod(0o700)
    tokens = rel.root / hc / "hooks" / "tokens.py"
    source = tokens.read_text()
    start = source.index("GH_CANDIDATES = ")
    tokens.write_text(source[:start] + f"GH_CANDIDATES = ({str(gh)!r},)\n" + source[source.index("\n\n", start):])
    store = home / ".config/golems/human-confirm"
    store.mkdir(parents=True, mode=0o700)
    policy = store.parent / "human-confirm-anchor/allowed_signers"
    policy.parent.mkdir(mode=0o700)
    keys = {}
    for kind in ("human", "lead"):
        keys[kind] = home / f"{kind}-key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keys[kind])], env=TOOLS_ENV, check=True)
    policy.write_text("".join(f"{kind} " + keys[kind].with_suffix(".pub").read_text() for kind in ("human", "lead")))
    policy.chmod(0o600)
    import hashlib
    fingerprint = hashlib.sha256(policy.read_bytes()).hexdigest()
    for path in (policy, policy.parent):
        os.chflags(path, stat.UF_IMMUTABLE)
    (rel.root / hc / "anchor.pins").write_text("# fixture\n" + fingerprint + "  fixture-host\n")
    git = ["git", "-C", str(rel.root)]
    subprocess.run(["git", "init", "-q", str(rel.root)], env=TOOLS_ENV, check=True)
    subprocess.run(git + ["add", "-A"], env=TOOLS_ENV, check=True)
    subprocess.run(git + ["-c", "user.name=F", "-c", "user.email=f@example.com", "commit", "-q", "-m", "pin"],
                   env=TOOLS_ENV, check=True)
    repo = home / "repo"
    subprocess.run(["git", "init", "-q", "-b", "topic", str(repo)], env=TOOLS_ENV, check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:o/r.git"], env=TOOLS_ENV, check=True)
    command = f"git push --force-with-lease=refs/heads/topic:{sha} origin HEAD:refs/heads/topic"
    hooks = rel.root / hc / "hooks"
    ops = json.loads(subprocess.run(
        [PY, "-I", "-c", "import json, sys; sys.path[:0] = sys.argv[1:3]; from commands import operations; "
                         "print(json.dumps(operations(sys.argv[3], sys.argv[4])))",
         str(hooks), str(rel.root / "skills/golem-powers/_shared"), command, str(repo)],
        capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin", "HOME": str(home)}).stdout)
    collab = home / "Gits/golems/docs.local/lead-tokens/fixture.md"
    collab.parent.mkdir(parents=True)
    now = time.time()
    token = dict(version=1, kind="lead", nonce="b" * 32, issued_at=now, expires_at=now + 120,
                 command_sha256=hashlib.sha256((str(repo) + "\0" + command).encode()).hexdigest(),
                 operations=ops, session_id="worker", collab=str(collab))
    path = store / (token["nonce"] + ".json")
    path.write_text(json.dumps(token, sort_keys=True))
    path.chmod(0o600)
    subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", str(keys["lead"]), "-n", "golems-confirm", str(path)],
                   env=TOOLS_ENV, check=True)
    collab.write_text("GOLEMS_CONFIRM " + json.dumps(token, sort_keys=True, separators=(",", ":")) + "\n")
    rel.confirm = {"repo": repo, "command": command, "calls": calls, "store": store, "token": path,
                   "target": hc + "/hooks/human-confirm-pretooluse.py",
                   "env": rel.env(SSH_AUTH_SOCK=str(home / "no-agent.sock"))}
    yield rel
    for path in (policy.parent, policy):
        os.chflags(path, 0)
    rel.close()


def test_real_human_confirm_with_a_slow_gh_allows_a_confirmed_push_and_spends_it_once(confirm):
    c = confirm.confirm
    event = {"tool_name": "Bash", "cwd": str(c["repo"]), "session_id": "worker",
             "hook_event_name": "PreToolUse", "tool_input": {"command": "true"}}
    flags = ("--fail-closed", "--client", "--budget", "9")  # the manifest row
    confirm.ask_real(c["target"], flags, event, c["env"], c["repo"])  # starts the helper
    confirm.ready()
    done = confirm.ask_real(c["target"], flags, dict(event, tool_input={"command": c["command"]}), c["env"], c["repo"])
    assert (done.returncode, done.stdout, done.stderr) == (0, "{}", ""), done  # allowed
    assert c["calls"].read_text().splitlines() == ["repo view", "pr view"]  # each gh read once
    assert not c["token"].exists() and len(list(c["store"].glob("*.spent"))) == 1
    again = confirm.ask_real(c["target"], flags, dict(event, tool_input={"command": c["command"]}), c["env"], c["repo"])
    assert again.returncode == 2  # spent: the same push needs a new confirmation


def test_real_merge_gate_with_a_slow_gh_calls_each_once_and_others_keep_the_helper():
    from test_merge_gate import FAKE_PREFLIGHT, HEAD, Fixture
    rel = RealRelease(["hooks", "skills/golem-powers/_shared", "skills/golem-powers/human-confirm-gate/hooks"])
    fx = Fixture()
    try:
        fx.home = rel.home  # short, so the helper's socket path fits
        installed = rel.home / ".golems" / "current" / "scripts" / "merge-preflight"
        installed.parent.mkdir(parents=True)
        installed.write_text(FAKE_PREFLIGHT.replace("{python}", sys.executable))
        installed.chmod(0o755)
        fx.state["default_delay"] = 1.5  # a slow repository endpoint
        fx.preflight["sleep"] = 1.5
        env = dict(fx.env(), LANG="en_US.UTF-8")
        event = {"session_id": "t", "hook_event_name": "PreToolUse", "cwd": str(fx.work), "tool_name": "Bash",
                 "tool_input": {"command": "git status"}}
        flags = ("--fail-closed", "--client", "--budget", "44")  # the manifest row
        rel.ask_real("hooks/merge-gate.py", flags, event, env, fx.work)  # starts the helper
        rel.ready()
        argv = [PY, "-I", "-B", str(rel.launcher), *flags, str(rel.root / "hooks/merge-gate.py")]
        merge = dict(event, tool_input={"command": f"gh pr merge 5 --merge --match-head-commit {HEAD}"})
        started = time.monotonic()
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, cwd=str(fx.work))
        proc.stdin.write(json.dumps(merge))
        proc.stdin.close()
        # Past the point where an earlier version gave up on the helper (2 s), and still running:
        _wait_for(lambda: time.monotonic() - started > 2.3 and fx.gh_calls())
        assert proc.poll() is None
        out, helped = _from_helper(rel, "pid")  # another guard meanwhile
        assert helped and proc.poll() is None
        out, err = proc.stdout.read(), proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        assert (proc.wait(60), out, err) == (0, "{}", "")  # allowed
        print("merge-gate took %.2f s; gh calls: %s" % (time.monotonic() - started, fx.gh_calls()))
        calls = [" ".join(c["argv"]) for c in fx.gh_calls()]
        assert calls and len(calls) == len(set(calls)), calls  # each gh call once
        assert len(fx.preflight_calls()) == 1
    finally:
        fx.tmp.cleanup()
        rel.close()


# ---------------------------------------------------------------- 12. interpreter, kept bytes, start backoff


@pytest.mark.parametrize("name", ["shared.py", "probe.py"])
def test_an_edit_that_keeps_size_and_time_is_still_seen(rel, name):
    rel.ask("x")
    pid = rel.ready()
    path = Path(rel.guard()).parent / name
    before = os.stat(path)
    old, new = ("'first'", "'fir5t'") if name == "shared.py" else ('"shared": shared.LEFT', '"shared": shared.NAME')
    text = path.read_bytes()
    edited = text.replace(old.encode(), new.encode())
    assert len(edited) == len(text) and edited != text
    with open(path, "r+b") as handle:  # in place: same inode
        handle.write(edited)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(path)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    out, helped = _from_helper(rel, "see")
    assert helped and helper_pid(rel.sock) == pid  # the helper did not notice; its byte check did
    seen = json.loads(out)
    assert (seen["name"], seen["shared"]) == (("fir5t", None) if name == "shared.py" else ("first", "first"))


def _other_interpreter():
    """Another installed interpreter of the same kind beside this one, or None."""
    mine = os.path.realpath(sys.executable)
    base = os.path.dirname(os.path.realpath(sys.base_prefix))
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return None
    for entry in entries:
        candidate = os.path.join(base, entry, "bin", "python3")
        if os.path.isfile(candidate) and os.path.realpath(candidate) != mine:
            version = subprocess.run([candidate, "-I", "-c", "import sys; print(sys.version_info[:2])"],
                                     capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
            if version.returncode == 0 and version.stdout.strip() != str(sys.version_info[:2]):
                return os.path.realpath(candidate)
    return None


def test_a_changed_interpreter_ends_the_helper(rel):
    other = _other_interpreter()
    if other is None:
        pytest.skip("needs a second interpreter of another version")
    link = rel.home / "py"
    os.symlink(os.path.realpath(sys.executable), link)
    rel.ask("x", (), python=str(link))
    pid = rel.ready(sock=rel.folder / rel.key(interpreter=str(link)))
    out, helped = _from_helper(rel, "version", python=str(link))
    assert helped and json.loads(out)["version"][:2] == list(sys.version_info[:2])
    swap = rel.home / "py-new"
    os.symlink(other, swap)
    os.replace(swap, link)  # an upgrade behind a stable path
    out, helped = _from_helper(rel, "version", python=str(link))
    assert json.loads(out)["version"][:2] != list(sys.version_info[:2]) and not helped
    assert wait_gone(pid)


def _quiet(rel, timeout=20):
    """Bounded wait until no process names this release (a start in progress names it)."""
    _wait_for(lambda: not subprocess.run(["pgrep", "-f", str(rel.root)], env=TOOLS_ENV, capture_output=True,
                                         text=True).stdout.split(), timeout)


def test_a_helper_that_cannot_start_is_not_started_on_every_question(rel):
    starts = rel.home / "starts"
    stub = rel.root / "scripts" / "hooks" / "guard-helper.py"
    stub.write_text(f"with open({str(starts)!r}, 'a') as out:\n    out.write('start\\n')\nraise SystemExit(1)\n")
    for _ in range(3):
        assert rel.ask("deny").returncode == 2
    _quiet(rel)  # every start that began has written its line
    assert starts.read_text().splitlines() == ["start"]
    stamp = Path(str(rel.sock) + ".start")
    long_ago = time.time() - 11
    os.utime(stamp, (long_ago, long_ago))  # ten seconds later, one more try
    assert rel.ask("deny").returncode == 2
    _quiet(rel)
    assert starts.read_text().splitlines() == ["start", "start"]


# ---------------------------------------------------------------- 13. stops and failures at the edges


# The installed launcher, with an interrupt raised right after the one-byte GO was sent.
INTERRUPT_AFTER_GO = r'''
import _socket, importlib.util, sys
launcher = sys.argv[1]
sys.argv = [launcher] + sys.argv[2:]


class Socket(_socket.socket):
    def _after(self, data):
        if bytes(data) == b"G":
            raise KeyboardInterrupt  # the send succeeded; the launcher is told nothing more

    def send(self, data, *flags):
        sent = super().send(data, *flags)
        self._after(data)
        return sent

    def sendall(self, data, *flags):
        super().sendall(data, *flags)
        self._after(data)


_socket.socket = Socket
spec = importlib.util.spec_from_file_location("golems_fail_open", launcher)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.finish(module.main)
'''


def test_an_interrupt_right_after_go_never_runs_the_guard_a_second_time(rel):
    fake = FakeServer(rel.sock, "go-hang")  # a helper that had GO (and may be running the guard)
    lock = _hold_lock(rel)
    driver = rel.home / "interrupt.py"
    driver.write_text(INTERRUPT_AFTER_GO)
    try:
        done = subprocess.run([PY, "-I", "-B", str(driver), str(rel.launcher), "--fail-closed", rel.guard()],
                              input=rel.payload("count"), capture_output=True, text=True, env=rel.env(),
                              cwd=str(rel.root), timeout=60)
        _wait_for(lambda: fake.go is not None)
    finally:
        fake.close()
        os.close(lock)
    assert fake.go == b"G"  # the helper's side had GO: that is the one run it may make
    assert (len(rel.runs()), done.returncode) == (0, 2), (rel.ledger, done)  # never a second, here
    assert "couldn't run" in done.stdout


# guard-helper.py with a stop signal sent to its question fork at one chosen moment.
STOP_AT = r'''
import importlib.util, os, signal, sys, time
helper, mode = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("guard_helper_under_test", helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
asking = False
real_fork, real_killpg = os.fork, os.killpg


def fork():
    pid = real_fork()
    if pid and asking and mode == "fork":
        # The latch: the runner has started the guard (its ledger line), while this question
        # fork is still right after the fork. Then the stop signal.
        ledger = os.path.join(os.environ["HOME"], "ledger")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (os.path.exists(ledger) and "start" in open(ledger).read()):
            time.sleep(0.005)
        os.kill(os.getpid(), signal.SIGTERM)
    return pid


def killpg(pid, number):
    if asking and mode == "cleanup" and number == signal.SIGKILL:
        os.kill(os.getpid(), signal.SIGTERM)  # a second stop signal while it stops the runner
    return real_killpg(pid, number)


answer = module._answer


def _answer(*args):
    global asking
    asking = True
    return answer(*args)


os.fork, os.killpg, module._answer = fork, killpg, _answer
sys.exit(module.main(sys.argv[3:]))
'''


def _leftovers(rel, helper):
    """Processes running this release's helper code other than the helper itself (its
    question forks and runners), and every guard process the ledger names."""
    found = subprocess.run(["pgrep", "-f", str(rel.root / "scripts")], env=TOOLS_ENV, capture_output=True, text=True).stdout.split()
    return sorted({int(p) for p in found if int(p) != helper and _running(int(p))}
                  | {p for p in _runner_pids(rel) if _running(p)})


def _none_left(rel, helper, timeout=20):
    try:
        _wait_for(lambda: not _leftovers(rel, helper), timeout)
    except AssertionError:
        left = _leftovers(rel, helper)
        states = subprocess.run(["ps", "-o", "pid=,ppid=,stat=", "-p", ",".join(map(str, left))], env=TOOLS_ENV, capture_output=True,
                                text=True).stdout.split("\n") if left else []
        raise AssertionError(f"left alive (pid ppid stat): {states}; helper {helper}; ledger {rel.ledger}") from None


@pytest.mark.parametrize("moment", ["fork", "cleanup"])
def test_a_stop_signal_at_the_fork_or_during_cleanup_leaves_no_runner(rel, moment):
    driver = rel.home / "stop_at.py"
    driver.write_text(STOP_AT)
    proc = subprocess.Popen([PY, "-I", "-B", str(driver), str(rel.root / "scripts/hooks/guard-helper.py"), moment,
                             str(rel.root), "--idle", "60"], env=rel.env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rel.helpers.append(proc)
    helper = rel.ready()
    os.mkfifo(rel.home / "gate")
    # hold.py waits on the gate even with no stdin: a runner left behind with its stdin
    # never fed stays alive, so the test sees it.
    asker = subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed",
                              str(Path(rel.guard()).parent / "hold.py")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
    asker.stdin.write(rel.payload("hold"))
    asker.stdin.close()
    if moment == "cleanup":  # the first stop signal comes while the guard runs
        _wait_for(lambda: rel.runs())
        os.kill(int(rel.runs()[0].split()[2]), signal.SIGTERM)
    code = asker.wait(30)
    out = asker.stdout.read()
    asker.stdout.close()
    asker.stderr.close()
    assert code == 2 and "couldn't run" in out  # after GO: died, never run here
    _none_left(rel, helper)  # without the gate ever opening
    assert len(rel.runs()) <= 1 and not any(line.startswith("done") for line in rel.ledger)


@pytest.mark.parametrize("path", ["helper", "today"])
def test_a_killed_launcher_of_a_budgeted_row_leaves_nothing_alive(rel, path):
    side = rel if path == "helper" else Release(with_helper=False)
    try:
        helper = None
        if path == "helper":
            rel.ask("x")
            helper = rel.ready()
        gate = side.home / "gate"
        os.mkfifo(gate)
        proc = side.popen(("--fail-closed", "--budget", "9"))
        proc.stdin.write(side.payload(f"count gate {gate}"))
        proc.stdin.close()
        _wait_for(lambda: side.runs())
        watched = [int(p) for p in subprocess.run(["pgrep", "-P", str(proc.pid)], env=TOOLS_ENV, capture_output=True,
                                                   text=True).stdout.split()]
        assert len(watched) == 1  # the watchdog's child
        proc.kill()  # the harness ends the outer launcher; its watchdog dies with it
        assert proc.wait(30) == -signal.SIGKILL
        proc.stdout.close()
        proc.stderr.close()
        _wait_for(lambda: not any(_running(p) for p in watched + _runner_pids(side)))
        if helper:
            assert _settled(helper)
        assert len(side.runs()) == 1 and not any(line.startswith("done") for line in side.ledger)
    finally:
        if side is not rel:
            side.close()


def test_a_locale_this_mac_lacks_gets_todays_answer_from_the_helper(rel):
    lacking = {"LC_ALL": "xx_XX.UTF-8"}  # Python falls back to another locale at start
    command = "text caf\u00e9"
    today = Release(with_helper=False)
    try:
        want = json.loads(today.ask(command, (), env=today.env(**lacking)).stdout)
    finally:
        today.close()
    rel.ask("x", (), env=rel.env(**lacking))
    rel.ready(sock=rel.folder / rel.key(**lacking))
    out, helped = _from_helper(rel, command, env=rel.env(**lacking))
    assert helped, out
    got = json.loads(out)
    assert {k: v for k, v in got.items() if k != "pid"} == {k: v for k, v in want.items() if k != "pid"}


@pytest.mark.parametrize("flags", [(), ("--fail-closed",)])
def test_a_guards_own_exit_125_is_passed_on_as_today(rel, flags):
    rel.ask("x")
    rel.ready()
    today = Release(with_helper=False)
    try:
        want = today.ask("exit125", flags)
    finally:
        today.close()
    proc = rel.popen(flags)
    out, err = proc.communicate(rel.payload("exit125"), timeout=30)
    (pid, _), = [tuple(int(x) for x in line.split()[1:3]) for line in rel.runs()]
    assert pid != proc.pid  # the helper ran it
    norm = lambda code, out, err, root: (code, out, err.replace(str(root), "R"))
    assert norm(proc.returncode, out, err, rel.root) == norm(want.returncode, want.stdout, want.stderr, today.root)
    assert want.returncode == (2 if flags else 125)


def test_a_folder_the_helper_cannot_enter_ends_the_question_before_ready(rel):
    rel.ask("x")
    helper = rel.ready()
    gone = _short_dir("gw-")
    gone.rmdir()  # the asking launcher's folder went away before the helper could enter it
    request = dict(_request(rel, rel.guard(), "count"), cwd=str(gone))
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(30)
        conn.connect(str(rel.sock))
        conn.sendall(_frame(request))
        assert conn.recv(1) == b""  # no READY: the launcher runs the guard itself
    assert _settled(helper) and rel.runs() == []


def _raw(rel, launcher, data, env):
    proc = subprocess.Popen([PY, "-I", "-B", str(launcher), str(Path(rel.guard()).parent / "raw.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                            cwd=str(rel.root))
    out, _ = proc.communicate(data, timeout=30)
    got = json.loads(out)
    return got["text"], got["pid"] != proc.pid


@pytest.mark.parametrize("path", ["helper", "turned-down"])
def test_stdin_reaches_the_guard_untranslated_as_today(rel, path):
    data = b'{"tool_name": "Bash",\r\n "tool_input": {"command": "cr"}}\r'
    today = Release(with_helper=False)
    try:
        want, _ = _raw(today, today.launcher, data, today.env())
    finally:
        today.close()
    assert "\r" in want
    if path == "helper":
        rel.ask("x")
        rel.ready()
        got, helped = _raw(rel, rel.launcher, data, rel.env())
        assert helped
    else:  # the helper ended the question before READY: the launcher replays the bytes it read
        fake = FakeServer(rel.sock, "dead-halfway")
        lock = _hold_lock(rel)
        try:
            got, helped = _raw(rel, rel.launcher, data, rel.env())
        finally:
            fake.close()
            os.close(lock)
        assert fake.served.is_set() and not helped
    assert got == want


def test_the_time_zone_is_the_asking_launchers(rel):
    rel.ask("x")
    rel.ready()
    zone = {"TZ": "Asia/Tokyo"}
    today = Release(with_helper=False)
    try:
        want = json.loads(today.ask("tz", (), env=today.env(**zone)).stdout)
    finally:
        today.close()
    out, helped = _from_helper(rel, "tz", env=rel.env(**zone))
    assert helped
    assert dict(json.loads(out), pid=None) == dict(want, pid=None)
