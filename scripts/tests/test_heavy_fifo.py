"""Real scheduler processes with synthetic homes, commands and locks."""
import fcntl
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import time

import pytest


HOOKS = Path(__file__).resolve().parents[1] / "hooks"


@pytest.fixture
def fake_probe(tmp_path):
    for state in ('legacy', 'broken', '1'):
        package = tmp_path / state / 'brainlayer'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text("raise ImportError('broken')" if state == 'broken' else '')
        if state == '1':
            (package / 'backup_priority.py').touch()
    probe = tmp_path / "keg-python"
    probe.write_text(f"""#!{sys.executable}
import os, signal, sys, time
from pathlib import Path

home = Path.home()
mode = home / 'probe-mode'
state = mode.read_text() if mode.exists() else '0'
slot = home / '.m4-heavy.lock'
if sys.argv[1:3] == ['-I', '-c']:
    sys.path.insert(0, str(home / state))
    exec(sys.argv[3])
    raise SystemExit(0)
assert sys.argv[1:] == ['-I', '-m', 'brainlayer.backup_priority', '--check']
with (home / 'probe-calls').open('a') as log:
    log.write(f'{{state}} {{(slot / "owner").exists()}}\\n')
if state == 'late':
    if (slot / 'owner').exists():
        mode.write_text('75')
        raise SystemExit(75)
    raise SystemExit(0)
if state == 'signal':
    os.kill(os.getpid(), signal.SIGKILL)
if state == 'timeout':
    time.sleep(60)
if state in ('legacy', 'broken'):
    raise SystemExit(1)
raise SystemExit(int(state))
""")
    probe.chmod(0o700)
    return probe


def observe(check):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.01)
    pytest.fail("timed out waiting for fixture state")


@pytest.fixture
def launch(tmp_path, fake_probe):
    children = []
    env = {"PATH": os.defpath}
    env.update(HOME=str(tmp_path), GOLEMS_HEAVY_MIN_FREE_GB="0", GOLEMS_HEAVY_MAX_LOAD="99999")

    def start(kind, job, *, capacity=1, wait=10, poll=.02, timeout=3600, default=None, extra=None, hooks=HOOKS):
        command = [sys.executable, str(hooks / "heavy-suite.py")]
        if default is not None:
            command = [sys.executable, "-c",
                       f"import runpy; main=runpy.run_path({command[-1]!r})['main']; "
                       f"main.__globals__['DEFAULT_MAX_WAIT_SECONDS']={default}; raise SystemExit(main())"]
            if kind == "lane":
                command[2] = (f"import sys; sys.path.insert(0,{str(hooks)!r}); import heavy_lane,heavy_watchdog; "
                              "heavy_lane.LaneSlot.m1_ok=lambda *_: True; "
                              "heavy_watchdog.lane_host=lambda: 'm1'; " + command[2])
                command += ["--lane-slots", "--limit-gb", "8"]
        elif kind == "lane":
            host = "m4" if capacity == 2 else "m1"
            bootstrap = (
                f"import sys,runpy; sys.path.insert(0,{str(hooks)!r}); "
                f"from pathlib import Path; import heavy_lane,heavy_watchdog; "
                f"heavy_watchdog.lane_host=lambda: {host!r}; "
                "heavy_lane.LaneSlot.m1_ok=lambda *_: True; "
                f"heavy_lane.keg_python=lambda: Path({str(fake_probe)!r}); "
                f"runpy.run_path({command[-1]!r},run_name='__main__')"
            )
            command = [sys.executable, "-c", bootstrap, "--lane-slots", "--limit-gb", "8"]
        command += [
            "--poll-seconds", str(poll), "--timeout-seconds", str(timeout),
            *([] if wait is None else ["--max-wait-seconds", str(wait)]),
            "--kill-grace-seconds", ".05", "--", sys.executable, "-c",
            "from pathlib import Path; import sys,time\n"
            "job = Path.home() / sys.argv[1]\n"
            "job.with_suffix('.started').touch()\n"
            "while not job.with_suffix('.release').exists(): time.sleep(.01)\n",
            job,
        ]
        with (tmp_path / f"{job}.log").open("w") as log:
            child = subprocess.Popen(command, env={**env, "GOLEMS_HEAVY_SUITE_SLOTS": str(capacity), **(extra or {})},
                                     stdout=log, stderr=log)
        children.append((job, child))
        return child

    yield start
    for job, child in children:
        (tmp_path / f"{job}.release").touch()
        if child.poll() is None:
            child.send_signal(signal.SIGCONT)
    for _, child in children:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def queued(home, job):
    log = home / f"{job}.log"
    observe(lambda: "WAIT " in log.read_text())
    return log.read_text()


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_line_default(tmp_path, launch, kind):
    launch(kind, "a", timeout=12)
    observe((tmp_path / "a.started").exists)
    for job, limit in [("b", 8), ("c", 6)]:
        launch(kind, job, timeout=limit)
        queued(tmp_path, job)
    last = launch(kind, "last", wait=None, default=.25)
    queued(tmp_path, "last")
    # Keep the latch closed past the original budget, regardless of scheduler speed.
    try:
        last.wait(timeout=.5)
    except subprocess.TimeoutExpired:
        pass
    for job in ("a", "b", "c", "last"):
        (tmp_path / f"{job}.release").touch()
    assert last.wait(timeout=10) == 0, (tmp_path / "last.log").read_text()
    assert "max_wait=26.4" in (tmp_path / "last.log").read_text()


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_line_warning_and_expiry(tmp_path, launch, kind):
    launch(kind, "a", timeout=20)
    observe((tmp_path / "a.started").exists)
    b = launch(kind, "b", wait=8, timeout=10)
    log = queued(tmp_path, "b")
    assert log.count("WARNING ahead=1") == 1 and "up to 20.05s" in log and "--max-wait 3921" in log
    c = launch(kind, "c", wait=None, extra={"GOLEMS_HEAVY_MAX_WAIT_SECONDS": ".2"})
    assert c.wait(timeout=5) == 75
    log = (tmp_path / "c.log").read_text()
    assert "max_wait=0.2" in log and "WARNING ahead=2" in log
    assert "last=slot ahead_start=2 ahead_end=2" in log and "--max-wait 3931" in log
    for job in ("a", "b"):
        (tmp_path / f"{job}.release").touch()
    assert b.wait(timeout=5) == 0


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_line_two_slots(tmp_path, launch, kind):
    for job, limit in [("a", 30), ("b", 10)]:
        launch(kind, job, capacity=2, timeout=limit)
        observe((tmp_path / f"{job}.started").exists)
    launch(kind, "c", capacity=2, timeout=7)
    queued(tmp_path, "c")
    launch(kind, "d", capacity=2, wait=None)
    assert "max_wait=3917.1 " in queued(tmp_path, "d")


@pytest.mark.parametrize("damage", ["missing", "partial", "unreadable", "nan", "-1", "invalid"])
def test_line_old_or_damaged(tmp_path, launch, damage):
    launch("suite", "a", timeout=10)
    observe((tmp_path / "a.started").exists)
    launch("suite", "b", timeout=7)
    queued(tmp_path, "b")
    queue = queue_path(tmp_path, "suite")
    ticket, = queue.glob("*.ticket")
    note = ticket.with_suffix(".budget")
    note.unlink(missing_ok=True)
    if damage == "partial":
        note.write_text("1")
    if damage == "unreadable":
        note.symlink_to(ticket)
    if damage in ("nan", "-1", "invalid"):
        note.write_text(damage + "\n")
    # Behind b, so b cannot reap it before c joins and measures the line.
    (queue / f"{2:020d}-{os.getpid()}-v2:darwin:1.000001-{'0' * 32}.ticket").mkdir()
    launch("suite", "c", wait=None)
    assert "max_wait=7520.05 ahead=2" in queued(tmp_path, "c")


@pytest.mark.parametrize("kind", ["suite", "lane"])
@pytest.mark.parametrize("source", ["ticket", "holder", "thirteen"])
def test_line_cap(tmp_path, launch, kind, source):
    launch(kind, "holder", timeout=1e9 if source == "holder" else 3600)
    observe((tmp_path / "holder.started").exists)
    ahead = {"ticket": 2, "holder": 1, "thirteen": 13}[source]
    for i in range(1, ahead):
        launch(kind, str(i), wait=20000, poll=.2)
        queued(tmp_path, str(i))
    if source == "ticket":
        queue = queue_path(tmp_path, kind)
        note, = queue.glob("*.budget")
        note.write_text("1e308\n")
    launch(kind, "last", wait=None)
    log = queued(tmp_path, "last")
    assert f"max_wait=14400 ahead={ahead}" in log
    assert log.count("background commands end after two hours") == 1


def test_line_registration_sweeps_only_orphan_budgets(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_queue
    path = tmp_path / "queue"
    with heavy_queue.waiting(path, .01, time.monotonic() + 5) as first:
        live = (path / first.ticket).with_suffix(".budget")
        orphan = live.with_name(live.stem.rsplit("-", 1)[0] + "-" + "0" * 32 + ".budget")
        keep = [live, orphan.with_suffix(""), path / "other.budget"]
        for file in [orphan, *keep]:
            file.touch()
        assert list(first.tickets()) and orphan.exists()
        with heavy_queue.waiting(path, .01, time.monotonic() + 5):
            assert not orphan.exists()
            assert all(file.exists() for file in keep)


@pytest.mark.parametrize("explicit,seconds,total,warn", [
    (None, 0, 3900, False), (None, 3300, 7200, False),
    (None, 3610, 7510, True), (None, 1e308, 14400, True), (20000, 1e9, 20000, False),
])
def test_line_deadline(tmp_path, monkeypatch, explicit, seconds, total, warn):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_queue
    messages = []
    plan = heavy_queue.WaitPlan(3610, 3900, explicit, messages.append)
    plan.initial = (int(seconds > 0), seconds)
    deadline = plan.joined(type("Queue", (), {"pid": 1}), 100 + (explicit or 3900))
    assert deadline == 100 + total
    assert f"max_wait={total} " in messages[0]
    assert any("background commands end after two hours" in line for line in messages) == warn


def test_line_pressure_expiry(tmp_path, launch):
    gate = tmp_path / ".local/bin/m4-heavy-gate"
    gate.parent.mkdir(parents=True)
    gate.write_text("#!/bin/sh\nexit 1\n")
    gate.chmod(0o700)
    child = launch("lane", "blocked", capacity=2, wait=.2)
    assert child.wait(timeout=5) == 75
    log = (tmp_path / "blocked.log").read_text()
    assert "pressure gate did not open" in log and "last=load" in log
    assert "--max-wait" not in log


def test_line_exact_wait(tmp_path, launch):
    launch("suite", "a", timeout=10)
    observe((tmp_path / "a.started").exists)
    launch("suite", "b", wait=10.05)
    log = queued(tmp_path, "b")
    assert "max_wait=10.05 ahead=1" in log and "WARNING ahead=" not in log


def test_line_progress(tmp_path, launch):
    launch("suite", "a", timeout=10)
    observe((tmp_path / "a.started").exists)
    launch("suite", "b", timeout=6)
    queued(tmp_path, "b")
    c = launch("suite", "c", wait=2)
    queued(tmp_path, "c")
    (tmp_path / "a.release").touch()
    observe((tmp_path / "b.started").exists)
    assert c.wait(timeout=5) == 75
    assert "last=slot ahead_start=2 ahead_end=1" in (tmp_path / "c.log").read_text()


def test_line_ten_waiters(tmp_path, launch):
    launch("lane", "holder", timeout=60)
    observe((tmp_path / "holder.started").exists)
    jobs = [str(i) for i in range(10)]
    for job in jobs:
        launch("lane", job, wait=60, timeout=10)
        queued(tmp_path, job)
    (tmp_path / "holder.release").touch()
    for i, job in enumerate(jobs):
        observe((tmp_path / f"{job}.started").exists)
        assert not any((tmp_path / f"{other}.started").exists() for other in jobs[i+1:])
        (tmp_path / f"{job}.release").touch()


def stop_waiter(home, kind, job, child, *, capacity=1):
    observe(lambda: "WAIT" in (home / f"{job}.log").read_text() or (home / f"{job}.started").exists())
    assert not (home / f"{job}.started").exists()

    def stopped():
        pid, status = os.waitpid(child.pid, os.WNOHANG | os.WUNTRACED)
        return (pid, status) if pid else None

    with (queue_path(home, kind, capacity) / "guard").open("r+") as guard:
        def stop_outside_guard():
            child.send_signal(signal.SIGSTOP)
            _, status = observe(stopped)
            assert os.WIFSTOPPED(status)
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                child.send_signal(signal.SIGCONT)
                return False
            fcntl.flock(guard, fcntl.LOCK_UN)
            return True

        observe(stop_outside_guard)


def queue_path(home, kind, capacity=1):
    if kind == "lane":
        return home / (".m4-heavy.queue" if capacity == 2 else ".m1-heavy.queue")
    return home / ".local/state/golems/heavy-suite.lock.queue"


@pytest.mark.parametrize(("mode", "expected_slot"), [("0", 1), ("75", 2), ("legacy", 1)])
def test_backup_slot_selection(tmp_path, launch, mode, expected_slot):
    (tmp_path / 'probe-mode').write_text(mode)
    launch('lane', 'job', capacity=2)
    observe((tmp_path / 'job.started').exists)
    primary = tmp_path / '.m4-heavy.lock'
    secondary = tmp_path / '.m4-heavy-2.lock'
    assert primary.exists() == (expected_slot == 1)
    assert secondary.exists() == (expected_slot == 2)
    expected = [f'{mode} False', f'{mode} True'] if expected_slot == 1 else ['75 False']
    assert (tmp_path / 'probe-calls').read_text().splitlines() == expected


@pytest.mark.parametrize(("mode", "reason"), [
    ('75', 'primary reserved (backup)'),
    ('2', 'primary withheld: probe unverifiable'),
    ('1', 'primary withheld: probe failed rc=1'),
    ('signal', 'primary withheld: probe failed rc=-9'),
    ('timeout', 'primary withheld: probe timeout'),
    ('missing', 'primary withheld: probe unverifiable'),
    ('broken', 'primary withheld: probe failed rc=1'),
])
def test_backup_probe_withholds_primary(tmp_path, launch, fake_probe, mode, reason):
    (tmp_path / 'probe-mode').write_text(mode)
    if mode == 'missing':
        fake_probe.unlink()
    secondary = tmp_path / '.m4-heavy-2.lock'
    secondary.mkdir()
    (tmp_path / 'job.release').touch()
    child = launch('lane', 'job', capacity=2, wait=.5)
    assert child.wait(timeout=5) == 75
    assert not (tmp_path / '.m4-heavy.lock').exists()
    assert secondary.is_dir()
    assert not (tmp_path / 'job.started').exists()
    assert f'WAIT {reason}' in (tmp_path / 'job.log').read_text()


def test_backup_late_reservation_releases_primary_and_keeps_ticket(tmp_path, launch):
    mode = tmp_path / 'probe-mode'
    mode.write_text('late')
    primary = tmp_path / '.m4-heavy.lock'
    # Leave the second slot free. A failed post-mkdir check must still keep the ticket.
    older = launch('lane', 'older', capacity=2)
    stop_waiter(tmp_path, 'lane', 'older', older, capacity=2)
    assert (tmp_path / 'probe-calls').read_text().splitlines()[:2] == ['late False', 'late True']
    assert not primary.exists()
    assert not (primary / 'owner').exists()
    queue = queue_path(tmp_path, 'lane', capacity=2)
    (ticket,) = queue.glob('*.ticket')

    later = launch('lane', 'later', capacity=2)
    observe(lambda: f'behind ticket {ticket.name}' in (tmp_path / 'later.log').read_text()
            or (tmp_path / 'later.started').exists())
    assert ticket.exists()
    assert not (tmp_path / 'later.started').exists()
    # Hold the secondary during readmission so eventual primary release cannot hide overtaking.
    (tmp_path / '.m4-heavy-2.lock').mkdir()
    mode.write_text('0')
    older.send_signal(signal.SIGCONT)
    observe((tmp_path / 'older.started').exists)
    assert (primary / 'owner').is_file()
    assert not ticket.exists()
    assert not (tmp_path / 'later.started').exists()
    (tmp_path / 'older.release').touch()
    assert older.wait(timeout=5) == 0
    observe((tmp_path / 'later.started').exists)
    assert later.poll() is None


def test_backup_reservation_blocks_queued_reacquisition(tmp_path, launch):
    primary = tmp_path / '.m4-heavy.lock'
    (tmp_path / '.m4-heavy-2.lock').mkdir()
    holder = launch('lane', 'holder', capacity=2)
    observe((tmp_path / 'holder.started').exists)
    contender = launch('lane', 'contender', capacity=2, wait=2)
    stop_waiter(tmp_path, 'lane', 'contender', contender, capacity=2)
    (ticket,) = queue_path(tmp_path, 'lane', capacity=2).glob('*.ticket')
    (tmp_path / 'probe-mode').write_text('75')
    assert holder.poll() is None and primary.is_dir()
    (tmp_path / 'holder.release').touch()
    assert holder.wait(timeout=5) == 0
    contender.send_signal(signal.SIGCONT)
    calls = tmp_path / 'probe-calls'
    observe(lambda: (calls.exists() and '75 False' in calls.read_text())
            or (tmp_path / 'contender.started').exists())
    assert not (tmp_path / 'contender.started').exists(), 'queued contender took the reserved primary'
    assert not primary.exists()
    assert ticket.exists()
    assert contender.wait(timeout=5) == 75


def test_backup_probe_is_m4_only(tmp_path, launch):
    (tmp_path / 'probe-mode').write_text('75')
    launch('lane', 'job')
    observe((tmp_path / 'job.started').exists)
    assert (tmp_path / '.m1-heavy.lock').is_dir()
    assert not (tmp_path / 'probe-calls').exists()


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_new_arrival_cannot_overtake_registered_waiter(tmp_path, launch, kind):
    holder = launch(kind, "holder")
    observe((tmp_path / "holder.started").exists)
    older = launch(kind, "older")
    stop_waiter(tmp_path, kind, "older", older)

    (tmp_path / "holder.release").touch()
    assert holder.wait(timeout=5) == 0
    later = launch(kind, "later")
    observe(lambda: "WAIT" in (tmp_path / "later.log").read_text() or (tmp_path / "later.started").exists())
    assert not (tmp_path / "later.started").exists(), "later arrival overtook the older waiter"

    older.send_signal(signal.SIGCONT)
    observe((tmp_path / "older.started").exists)
    assert not (tmp_path / "later.started").exists()
    (tmp_path / "older.release").touch()
    assert older.wait(timeout=5) == 0
    observe((tmp_path / "later.started").exists)
    (tmp_path / "later.release").touch()
    assert later.wait(timeout=5) == 0


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_expired_successor_stays_out_while_older_waiter_is_queued(tmp_path, launch, kind):
    holder = launch(kind, "holder")
    observe((tmp_path / "holder.started").exists)
    older = launch(kind, "older")
    stop_waiter(tmp_path, kind, "older", older)
    (ticket,) = queue_path(tmp_path, kind).glob("*.ticket")
    (tmp_path / "holder.release").touch()
    assert holder.wait(timeout=5) == 0

    later = launch(kind, "later", wait=.1)
    assert later.wait(timeout=5) == 75
    assert not (tmp_path / "later.started").exists()
    assert len(list(queue_path(tmp_path, kind).glob("*.ticket"))) == 1
    summary = f"behind ticket {ticket.name} pid={older.pid} status=live"
    log = (tmp_path / "later.log").read_text()
    assert f"WAIT {summary}" in log
    assert f"refusing START ({summary})" in log


@pytest.mark.parametrize("kind", ["suite", "lane"])
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL])
def test_cancelled_head_does_not_block_successor(tmp_path, launch, kind, signum):
    holder = launch(kind, "holder")
    observe((tmp_path / "holder.started").exists)
    older = launch(kind, "older")
    stop_waiter(tmp_path, kind, "older", older)
    queue = queue_path(tmp_path, kind)
    (ticket,) = queue.glob("*.ticket")
    older.send_signal(signum)
    if signum == signal.SIGTERM:
        older.send_signal(signal.SIGCONT)
    assert older.wait(timeout=5) == (128 + signum if signum == signal.SIGTERM else -signum)
    assert ticket.exists() == (signum == signal.SIGKILL)

    later = launch(kind, "later")
    observe(lambda: "WAIT" in (tmp_path / "later.log").read_text())
    assert not ticket.exists()
    assert not (tmp_path / "later.started").exists()
    (tmp_path / "holder.release").touch()
    assert holder.wait(timeout=5) == 0
    observe((tmp_path / "later.started").exists)
    (tmp_path / "later.release").touch()
    assert later.wait(timeout=5) == 0
    assert not list(queue.glob("*.ticket"))


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_reused_pid_does_not_keep_ticket_or_authorize_slot_removal(tmp_path, launch, kind):
    queue = queue_path(tmp_path, kind)
    queue.mkdir(parents=True)
    ticket = queue / f"{1:020d}-{os.getpid()}-v2:darwin:1.000001-{'0' * 32}.ticket"
    ticket.mkdir()

    if kind == "lane":
        foreign = tmp_path / ".m1-heavy.lock"
        foreign.mkdir()
        owner = foreign / "owner"
        stale = f"pid={os.getpid()}\npid_start=v2:darwin:1.000001\n"
        owner.write_text(stale)
        child = launch(kind, "blocked", wait=.1)
        assert child.wait(timeout=5) == 75
        assert "stale owner" in (tmp_path / "blocked.log").read_text()
        assert owner.read_text() == stale
        assert not (tmp_path / "blocked.started").exists()
        # The fixture operator clears its own mkdir slot.
        owner.unlink()
        foreign.rmdir()
    child = launch(kind, "next")
    observe((tmp_path / "next.started").exists)
    assert not ticket.exists()
    (tmp_path / "next.release").touch()
    assert child.wait(timeout=5) == 0


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_waiters_fill_two_slots_without_exceeding_capacity(tmp_path, launch, kind):
    holder1 = launch(kind, "holder1", capacity=2)
    observe((tmp_path / "holder1.started").exists)
    holder2 = launch(kind, "holder2", capacity=2)
    observe((tmp_path / "holder2.started").exists)
    older = launch(kind, "older", capacity=2)
    stop_waiter(tmp_path, kind, "older", older, capacity=2)
    later = launch(kind, "later", capacity=2)
    observe(lambda: "WAIT" in (tmp_path / "later.log").read_text())
    third = launch(kind, "third", capacity=2)
    observe(lambda: "WAIT" in (tmp_path / "third.log").read_text())
    for job, holder in [("holder1", holder1), ("holder2", holder2)]:
        (tmp_path / f"{job}.release").touch()
        assert holder.wait(timeout=5) == 0
    older.send_signal(signal.SIGCONT)
    observe((tmp_path / "older.started").exists)
    observe((tmp_path / "later.started").exists)
    assert not (tmp_path / "third.started").exists()
    (tmp_path / "older.release").touch()
    assert older.wait(timeout=5) == 0
    observe((tmp_path / "third.started").exists)
    for job, holder in [("later", later), ("third", third)]:
        (tmp_path / f"{job}.release").touch()
        assert holder.wait(timeout=5) == 0


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_broken_queue_refuses_to_run_unqueued(tmp_path, launch, kind):
    queue = queue_path(tmp_path, kind)
    queue.parent.mkdir(parents=True, exist_ok=True)
    queue.write_text("keep this fixture")
    child = launch(kind, "blocked", wait=0)
    assert child.wait(timeout=5) == 75
    assert not (tmp_path / "blocked.started").exists()
    assert queue.read_text() == "keep this fixture"


@pytest.mark.parametrize("kind", ["suite", "lane"])
def test_head_retries_guard_collision_on_deadline_poll(monkeypatch, tmp_path, kind):
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_lane

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GOLEMS_HEAVY_LOCK", raising=False)
    monkeypatch.setattr(heavy_lane.watchdog, "lane_host", lambda: "m1")
    monkeypatch.setattr(heavy_lane.LaneSlot, "m1_ok", lambda *_: True)
    guard = queue_path(tmp_path, kind) / "guard"
    flock = fcntl.flock
    attempts = 0

    def collide_once(fd, operation):
        nonlocal attempts
        if operation == fcntl.LOCK_EX | fcntl.LOCK_NB and os.path.samestat(os.fstat(fd), guard.stat()):
            attempts += 1
            if attempts == 2:  # registration succeeded; the admission poll collides
                raise BlockingIOError
        return flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", collide_once)
    if kind == "suite":
        acquire = runpy.run_path(str(HOOKS / "heavy-suite.py"))["acquire_slot"]
        with acquire(.01, 0, 0, executable="fixture") as (fd, _, _):
            assert fd is not None
    else:
        slot = heavy_lane.LaneSlot("fixture", ["true"], lambda _: None)
        try:
            assert slot.acquire(.01, 0) == ".m1-heavy.lock"
        finally:
            slot.release()
    assert attempts == 3


@pytest.mark.parametrize("interruption", ["SystemExit", "KeyboardInterrupt", "Cancelled"])
def test_ticket_cleanup_failure_preserves_interruption(monkeypatch, tmp_path, interruption):
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_lane
    import heavy_queue

    error = {"SystemExit": SystemExit(143), "KeyboardInterrupt": KeyboardInterrupt(),
             "Cancelled": heavy_lane.Cancelled(signal.SIGTERM)}[interruption]

    def fail_cleanup(self):
        raise ValueError("fixture cannot remove ticket")

    monkeypatch.setattr(heavy_queue.Queue, "leave", fail_cleanup)
    with pytest.raises(type(error)) as raised:
        with heavy_queue.waiting(tmp_path / "queue", .01, time.monotonic() + 1):
            raise error
    assert raised.value is error
