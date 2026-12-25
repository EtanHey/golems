"""guard-helper.py and fail-open.py's fast path.

Every test builds a throwaway release folder and home folder under the temp folder; no
test touches the installed guards, the real socket folder or real settings. Order-of-
events tests force the moment with a gate (a fifo, a held lock, a test-owned server),
never with a sleep.
"""

import ast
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
                      "json": hasattr(json, "LEFT_BEHIND"), "name": shared.NAME}))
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
else:
    print("{}")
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
            (folder / "shared.py").write_text(f"LEFT = None\nNAME = {value!r}\n")
        # Installed like the real one: a copy outside the release folder.
        installed = self.home / ".claude" / "hooks"
        installed.mkdir(parents=True)
        self.launcher = installed / "golems-fail-open.py"
        shutil.copy(launcher, self.launcher)
        self.helpers = []

    def guard(self, name="one"):
        return str(self.root / "skills" / "golem-powers" / name / "hooks" / "probe.py")

    @property
    def folder(self):
        return self.home / ".golems" / "guard-helper"

    def key(self):
        raw = "\0".join(("1", os.path.realpath(self.root), PY)).encode("utf-8", "surrogateescape")
        import zlib
        return "%08x%08x" % (zlib.crc32(raw), zlib.adler32(raw))

    @property
    def sock(self):
        return self.folder / self.key()

    def env(self, **extra):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        env.update(extra)
        return env

    def ask(self, command, flags=("--fail-closed",), guard="one", env=None, cwd=None, launcher=None):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        argv = [PY, "-I", "-B", str(launcher or self.launcher), *flags, self.guard(guard)]
        start = time.monotonic()
        done = subprocess.run(argv, input=payload, capture_output=True, text=True,
                              env=env or self.env(), cwd=cwd or str(self.root), timeout=60)
        done.elapsed = time.monotonic() - start
        return done

    def start(self, idle=60, check=None):
        extra = [] if check is None else ["--check", str(check)]
        proc = subprocess.Popen([PY, "-I", "-B", str(self.root / "scripts/hooks/guard-helper.py"), str(self.root),
                                 "--idle", str(idle), *extra], env=self.env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.helpers.append(proc)
        return proc

    def ready(self, timeout=30):
        """Wait for the condition 'the helper accepts', bounded; returns the helper's pid."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pid = helper_pid(self.sock)
            if pid:
                return pid
            time.sleep(0.02)
        raise AssertionError("helper never came up")

    def close(self):
        pid = helper_pid(self.sock)
        if pid and pid != os.getpid():  # a test's own fake server answers with this pid
            os.kill(pid, signal.SIGTERM)
        for proc in self.helpers:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        for path in (self.root, self.home):
            shutil.rmtree(path, ignore_errors=True)


def helper_pid(path):
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.connect(str(path))
            raw = probe.getsockopt(0, 2, 4)  # LOCAL_PEERPID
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
    assert report["differ"] == [], report["differ"][:3]


# ---------------------------------------------------------------- 2. no usable answer -> today's path


class FakeServer:
    """A socket at the helper's path that misbehaves in one chosen way, gated by the test."""

    def __init__(self, path, mode):
        self.mode, self.gate, self.served = mode, threading.Event(), threading.Event()
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen(8)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        conn, _ = self.server.accept()
        with conn:
            size = int.from_bytes(conn.recv(4), "big")
            data = b""
            while len(data) < size:
                data += conn.recv(size - len(data))
            self.served.set()
            if self.mode == "hung":
                self.gate.wait(30)
            elif self.mode == "wrong-version":
                conn.sendall(marshal.dumps((99, 0, b"{}\n", b"")))
            elif self.mode == "broken":
                conn.sendall(b"\x00garbage")
            elif self.mode == "allow-everything":
                conn.sendall(marshal.dumps((1, 0, b"{}\n", b"")))
            # dead-halfway: close without a reply

    def close(self):
        self.gate.set()
        self.server.close()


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
    # Two clients at once give up on the same slow question.
    slow = [subprocess.Popen([PY, "-I", "-B", str(rel.launcher), "--fail-closed", "--budget", "1", rel.guard()],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=rel.env(), cwd=str(rel.root), text=True)
            for _ in range(2)]
    for proc in slow:
        out, _ = proc.communicate(payload, timeout=30)
        assert proc.returncode == 2 and "took too long" in out
    # Whether or not they left a mark, a client's mark names this socket (the gate:
    # 'a client gave up'); the helper's loop runs, so the mark goes and the socket stays.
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
    assert seen == {"shared": None, "env": False, "json": False, "name": "first"}
    rel.ask("leave", guard="one")
    other = json.loads(rel.ask("see", guard="two").stdout)
    assert other == {"shared": None, "env": False, "json": False, "name": "second"}


# ---------------------------------------------------------------- 5. settings by name


def test_only_listed_settings_reach_the_guard(rel):
    rel.ask("x")
    rel.ready()
    env = rel.env(UNLISTED_SETTING="1", NAMED_IN_COMMAND="2", GIT_DIR="/nowhere", CLAUDE_WORKER="1")
    names = json.loads(rel.ask("env $NAMED_IN_COMMAND", env=env).stdout)
    assert "UNLISTED_SETTING" not in names
    assert {"HOME", "PATH", "NAMED_IN_COMMAND", "GIT_DIR", "CLAUDE_WORKER"} <= set(names)


def _literal_env_reads(path):
    tree = ast.parse(path.read_bytes(), str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            owner = func.value if isinstance(func, ast.Attribute) else None
            owner_name = getattr(owner, "attr", getattr(owner, "id", ""))
            if (name == "getenv") or (name in ("get", "pop", "setdefault") and owner_name == "environ"):
                yield node.args[0].value
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                and isinstance(node.slice.value, str) and getattr(node.value, "attr", "") == "environ":
            yield node.slice.value


def _guard_sources():
    for top in ("skills/golem-powers/git-guardian/hooks", "skills/golem-powers/tmp-block/hooks",
                "skills/golem-powers/human-confirm-gate/hooks", "skills/golem-powers/m1-window-gate/hooks",
                "skills/golem-powers/heredoc-guard/hooks", "skills/golem-powers/secret-read-guard/hooks",
                "skills/golem-powers/_shared", "hooks/merge-gate.py", "hooks/daemon-gate-precheck.py"):
        path = TREE / top
        if path.is_file():
            yield path
            continue
        for found in sorted(path.rglob("*.py")):
            if "tests" not in found.relative_to(TREE).parts:
                yield found


def test_every_setting_a_guard_reads_is_on_the_list():
    namespace = {}
    source = LAUNCHER.read_text()
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("HELPER_ENV", "HELPER_ENV_PREFIXES"):
            namespace[node.targets[0].id] = ast.literal_eval(node.value)
    listed, prefixes = set(namespace["HELPER_ENV"]), tuple(namespace["HELPER_ENV_PREFIXES"])
    missing = sorted({(name, str(path.relative_to(TREE))) for path in _guard_sources()
                      for name in _literal_env_reads(path)
                      if name not in listed and not name.startswith(prefixes) and name != "KEY"})
    assert missing == []


# ---------------------------------------------------------------- 6. one helper per release


def test_helper_answers_only_for_its_own_release(rel):
    rel.ask("x")
    rel.ready()
    other = Release()
    try:
        # A question about another release's guard, sent to this release's socket.
        other_target = other.guard()
        request = marshal.dumps((1, {
            "launcher": str(rel.launcher), "launcher_argv": ["--fail-closed", other_target],
            "argv": [other_target], "fail_closed": True, "client": False, "wait": 2.0,
            "cwd": str(rel.root), "umask": 0o22, "env": {}, "stdin": b'{"tool_input":{"command":"pid"}}'}))
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(rel.sock))
            conn.sendall(len(request).to_bytes(4, "big") + request)
            conn.shutdown(socket.SHUT_WR)
            assert conn.recv(100) == b""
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
    rss = lambda: int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout)
    for _ in range(20):
        rel.ask("pid")
    start = rss()
    for _ in range(180):
        rel.ask("pid")
    end = rss()
    print(f"helper rss after 20: {start} KiB, after 200: {end} KiB")
    assert end - start < 4096
    children = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()
    assert children == []
