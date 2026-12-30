"""Real scheduler processes with synthetic homes, commands and locks."""
import fcntl
import os
from pathlib import Path
import runpy
import shutil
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


# One heavy line: the real scripts, in a home whose Mac has a line. The file `go` opens its check, `busy` is the load.
SCRIPTS = HOOKS.parent
HEAVY = [sys.executable, "-B", str(HOOKS / "heavy-suite.py")]
LINE_SITE = """
import os, sys, types
from pathlib import Path
home = Path(HOME)
if sys.argv[0].endswith('.py'):
    beside = os.path.dirname(os.path.abspath(sys.argv[0]))  # An installed helper brings modules of its own version.
    sys.path.insert(0, beside if os.path.exists(beside + '/heavy_lane.py') else HOOKS)
    import heavy_lane, heavy_watchdog
    class Mac(types.ModuleType):
        platform = 'darwin'
        def __getattr__(self, name): return getattr(sys, name)
    heavy_lane.sys = Mac('sys')
    heavy_watchdog.lane_host = lambda: 'm4'
    heavy_lane.primary_withhold_reason = lambda *_: None
    os.getloadavg = lambda: (50.,) * 3 if (home / 'busy').exists() else (0.,) * 3
"""
GATE_CHILD = """
import importlib.util, sys, time
from pathlib import Path
home = Path(HOME)
spec = importlib.util.spec_from_file_location('gate', HOOKS + '/private-regression-gate.py')
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)
gate.heavy_suite.DEFAULT_MAX_WAIT_SECONDS = 30
name, other = sys.argv[1:3]
said = gate.heavy_suite.notice
def notice(message):
    said(message)
    if message.startswith('WAIT '): (home / (name + '.waits')).touch()
gate.heavy_suite.notice = notice
(home / (name + '.in')).touch()
while other and not (home / (other + '.in')).exists(): time.sleep(.01)
with gate.slot():
    (home / 'inside').touch(exist_ok=False)  # One at a time.
    end = time.monotonic() + 30
    while other and not any((home / (other + state)).exists() for state in ('.waits', '.ran')):
        if time.monotonic() > end: raise SystemExit('the other one never waited')
        time.sleep(.01)
    (home / (name + '.ran')).touch()
    (home / 'inside').unlink()
(home / 'busy').unlink(missing_ok=True)
"""


def observe_long(check):
    deadline = time.monotonic() + 60
    while not check():
        assert time.monotonic() < deadline, "timed out waiting for fixture state"
        time.sleep(.01)


class Line:
    def __init__(self, home):
        self.home, self.children = home, []
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONPATH": str(home), "LANG": "C",
                    "PYTHONDONTWRITEBYTECODE": "1", "GOLEMS_HEAVY_MIN_FREE_GB": "0", "GOLEMS_HEAVY_POLL_SECONDS": ".02",
                    "GOLEMS_HEAVY_MAX_WAIT_SECONDS": "60", "GOLEMS_HEAVY_SUITE_SLOTS": "1"}

    def start(self, command, stdin=subprocess.DEVNULL, **extra):
        child = subprocess.Popen([str(part) for part in command], cwd=self.home, env={**self.env, **extra},
                                 stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.children.append(child)
        return child

    def run(self, command, text=None, **extra):
        child = self.start(command, stdin=subprocess.DEVNULL if text is None else subprocess.PIPE, **extra)
        out, _ = child.communicate(text, timeout=90)
        return child.returncode, out

    def took(self):
        log = self.home / ".m4-heavy.log"
        return [row.split()[0] for row in log.read_text().splitlines() if " took " in row] if log.exists() else []


@pytest.fixture
def line(tmp_path):
    constants = f"HOME, HOOKS = {str(tmp_path)!r}, {str(HOOKS)!r}\n"
    (tmp_path / "sitecustomize.py").write_text(constants + LINE_SITE)
    (tmp_path / "gate_child.py").write_text(constants + GATE_CHILD)
    check = tmp_path / ".local/bin/m4-heavy-gate"
    check.parent.mkdir(parents=True)
    check.write_text(f'#!/bin/sh\n[ -e "{tmp_path}/go" ]\n')
    check.chmod(0o700)
    (tmp_path / "go").touch()
    made = Line(tmp_path)
    yield made
    for child in made.children:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=60)
        child.stdout.close()


CALLERS = [("mac-table", "ratchet/local-run.sh", ["--bogus"], 2), ("live-rows", "ratchet/live-rows.sh", ["--bogus"], 2),
           ("live-receipt", "ratchet/post-merge-live.sh", ["--bogus"], 1),
           ("touched-suites", "ci/prepush-touched.sh", ["--list", "--bogus"], 1)]


@pytest.mark.parametrize("lane,script,args,code", CALLERS)
def test_each_heavy_script_holds_one_line_slot(line, lane, script, args, code):
    command = ["bash", SCRIPTS / script, *args]
    status, out = line.run(command)
    assert status == code and line.took() == [lane], out
    assert not any((line.home / name).exists() for name in (".m4-heavy.lock", ".m4-heavy-2.lock"))
    # A closed check or a pause holds it back like any other job. The refusal names the place and says nothing ran.
    (line.home / "go").unlink()
    status, out = line.run(command, GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
    assert status == 75 and line.took() == [lane], out
    assert "WAIT EXPIRED: " in out and "Waited for the heavy line" in out and "no test of it failed" in out


@pytest.mark.parametrize("lane,script,args,code", CALLERS)
def test_scripts_take_no_slot_without_a_line(line, lane, script, args, code):
    (line.home / ".local/bin/m4-heavy-gate").unlink()
    # A marker of an outer job, proven or not, is no question for the line here: these scripts never looked at it.
    for marker in ({}, {"GOLEMS_HEAVY_SUITE_HELD": "1", "GOLEMS_HEAVY_SUITE_ID": "0" * 32}):
        status, out = line.run(["bash", SCRIPTS / script, *args], **marker)
        assert status == code and line.took() == [] and "SUITE START" not in out, out


def test_line_identifies_unnamed_suite(line):
    for flags, label in [([], "unnamed-suite"), (["--lane", "build"], "build")]:
        status, out = line.run([*HEAVY, "--in-line", *flags, "--", *HEAVY, "--lane-slots", "--line"])
        assert status == 0 and f"Slot 1 {label}," in out, out


def test_a_job_in_the_line_goes_on_past_its_limits(line):
    # The job itself waits until both limits are passed and reported, then still does its last step.
    job = "until grep -q 'runs longer' job.log && grep -q 'more than' job.log; do sleep .05; done; sleep 3; touch last; exit 7"
    status, _ = line.run(["bash", "-c", 'exec "$@" 2> job.log', "_", *HEAVY, "--in-line", "--lane", "push",
                          "--limit-gb", ".000001", "--timeout-seconds", ".1", "--", "bash", "-c", job])
    log = (line.home / "job.log").read_text()
    assert status == 7 and (line.home / "last").exists(), log
    assert log.count("runs longer than") == log.count("more than 1e-06GiB") == 1 and "cannot look" not in log, log


def test_a_job_in_the_line_goes_on_when_nobody_can_look_at_it(line):
    (line.home / "blind.py").write_text(
        "import runpy, sys\nfrom pathlib import Path\n"
        f"path = {str(HOOKS / 'heavy-suite.py')!r}\nsys.path.insert(0, str(Path(path).parent))\n"
        "main = runpy.run_path(path)['main']\ntree = main.__globals__['SuiteTree']\nscan = tree.scan\n"
        "def broken(self, *args, **kwargs):\n"
        "    if kwargs.get('watching'): Path('blind').touch(); raise RuntimeError('fixture')\n"
        "    return scan(self, *args, **kwargs)\n"
        "tree.scan = broken\nraise SystemExit(main())\n")
    status, out = line.run([sys.executable, "blind.py", "--in-line", "--lane", "push", "--", "bash", "-c",
                            "until [ -e blind ]; do sleep .05; done; sleep .5; touch last"])
    assert status == 0 and (line.home / "last").exists() and out.count("cannot look at the processes") == 1, out


def test_table_with_a_scratch_home_reuses_the_slot_of_its_line_job(line):
    scratch = line.home / "scratch"
    scratch.mkdir()
    inner = f'HOME="{scratch}" bash "{SCRIPTS}/ratchet/local-run.sh" --bogus; test $? = 2'
    status, out = line.run([sys.executable, "-B", HOOKS / "heavy-run", "--lane", "outer", "--", "bash", "-c", inner])
    assert status == 0 and "unknown argument --bogus" in out and line.took() == ["outer"], out
    status, out = line.run([sys.executable, "-B", HOOKS / "heavy-run", "--lane", "outer", "--", "env", f"HOME={scratch}",
                            sys.executable, "gate_child.py", "scratch", ""],
                           GOLEMS_HEAVY_LOCK=str(line.home / "suite.lock"))
    assert status == 0 and (line.home / "scratch.ran").exists(), out


def test_the_slot_of_a_stranger_is_no_proof(line):
    holder = line.start([*HEAVY, "--in-line", "--lane", "holder", "--", "bash", "-c",
                         'env > env.new; mv env.new holder.env; while [ ! -e done ]; do sleep .05; done'])
    observe_long((line.home / "holder.env").exists)
    claimed = dict(row.split("=", 1) for row in (line.home / "holder.env").read_text().splitlines()
                   if row.startswith("GOLEMS_HEAVY_"))
    assert claimed["GOLEMS_HEAVY_HOME"] == str(line.home) and claimed["GOLEMS_HEAVY_SUITE_HELD"] == str(holder.pid)
    status, out = line.run(["bash", SCRIPTS / "ratchet/local-run.sh", "--bogus"], **claimed)
    assert status == 75 and "unverified nested admission; refusing START" in out, out
    status, out = line.run([sys.executable, "gate_child.py", "claim", ""], **claimed)
    assert status == 1 and "run installer outside an existing heavy suite" in out, out
    (line.home / "done").touch()
    assert holder.wait(timeout=60) == 0


@pytest.fixture
def push(line):
    """The real hook, wrappers and helpers, the installed one too. The CI rows, the suites and the table's rows are markers."""
    tree, installed = line.home / "tree", line.home / "Gits/golems/.worktrees/hooks-live/scripts/hooks"
    for folder in (".githooks", "scripts/ci", "scripts/ratchet", "scripts/hooks"):
        (tree / folder).mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(tree)], env=line.env, check=True)
    (tree / ".gitignore").write_text("docs.local/\n")
    installed.mkdir(parents=True)
    # HEAVY_LINE_INSTALLED: the hooks folder of an older commit, for a Mac whose installed helper is behind the checkout.
    for file in Path(os.environ.get("HEAVY_LINE_INSTALLED", HOOKS)).glob("*.py"):
        shutil.copy(file, installed)
    shutil.copy(SCRIPTS.parent / ".githooks/pre-push", tree / ".githooks")
    shutil.copy(SCRIPTS / "ratchet/local-run.sh", tree / "scripts/ratchet")
    shutil.copy(SCRIPTS / "ci/prepush-touched.sh", tree / "scripts/ci")
    for file in [*HOOKS.glob("*.py"), *HOOKS.glob("in-line.sh")]:
        shutil.copy(file, tree / "scripts/hooks")
    (tree / "scripts/ci/prepush-packages.mjs").touch()
    (tree / "scripts/ci/prepush-touched.mjs").write_text(
        "import { appendFileSync, readFileSync } from 'node:fs';\n"
        "appendFileSync(process.env.HOME + '/ran', `touched ${readFileSync(0, 'utf8').trim()}\\n`);\n"
        "process.exit(Number(process.env.TOUCHED_EXIT ?? 0));\n")
    (line.home / "scratch").mkdir()
    (tree / "scripts/ratchet/pre-push.mjs").write_text(
        "import { spawnSync } from 'node:child_process';\nimport { appendFileSync } from 'node:fs';\n"
        "appendFileSync(process.env.HOME + '/ran', process.argv[2] + '\\n');\n"
        "if (process.argv[2] === '--mac') {\n"
        "  const r = spawnSync('bash', ['scripts/ratchet/local-run.sh', '--bogus'], { stdio: 'inherit' });\n"
        "  if (r.status !== 2) process.exit(9);\n"
        "  const home = process.env.HOME;\n"  # The table's installer: a scratch HOME, the real suite lock.
        "  const gate = spawnSync('python3', [home + '/gate_child.py', 'mac', ''], { stdio: 'inherit', env: { ...process.env,\n"
        "    HOME: home + '/scratch', GOLEMS_HEAVY_LOCK: home + '/.local/state/golems/heavy-suite.lock' } });\n"
        "  if (gate.status !== 0) process.exit(8);\n}\n")

    def run(updates="ref 1 ref 2", outer=(), **extra):
        return line.run([*outer, "bash", "-c", 'cd "$HOME/tree" && bash .githooks/pre-push'], updates + "\n", **extra)
    return run


@pytest.mark.parametrize("place,took", [("alone", ["push"]), ("in-line-job", ["outer"]), ("heavy-run-job", ["outer"]), ("no-line", [])])
def test_push_and_its_table_share_one_line_slot(line, push, place, took):
    if place == "no-line": (line.home / ".local/bin/m4-heavy-gate").unlink()
    outer = {"in-line-job": [*HEAVY, "--in-line"], "heavy-run-job": [sys.executable, "-B", HOOKS / "heavy-run"]}.get(place)
    status, out = push(outer=[*outer, "--lane", "outer", "--"] if outer else ())
    assert status == 0, out
    assert (line.home / "ran").read_text().splitlines() == ["--ci", "touched ref 1 ref 2", "--mac"]
    assert "unknown argument --bogus" in out and line.took() == took, out
    assert (line.home / "mac.ran").exists(), out


def test_push_without_a_slot_does_not_go_through_or_look_tested(line, push):
    (line.home / "go").unlink()
    status, out = push(GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
    assert status == 75 and not (line.home / "ran").exists() and line.took() == [], out
    assert "Waited for the heavy line" in out and "pre-push: a stage of this push waited too long" in out, out
    # A push that only deletes a branch has nothing to test, so it does not wait.
    status, out = push(f"(delete) {'0' * 40} refs/heads/gone {'1' * 40}")
    assert status == 0 and not (line.home / "ran").exists() and line.took() == [], out


def test_a_suite_that_exits_75_is_a_failed_push_and_no_wait(line, push):
    status, out = push(TOUCHED_EXIT="75")
    assert status == 1 and "the command itself exited 75; reported as 1" in out, out
    assert "heavy slot" not in out and line.took() == ["push"], out


def test_a_push_with_an_unproven_marker_says_refused_and_not_waited(line, push):
    status, out = push(GOLEMS_HEAVY_SUITE_HELD="1", GOLEMS_HEAVY_SUITE_ID="0" * 32)
    assert status == 75 and "unverified nested admission; refusing START" in out, out
    assert "pre-push: a heavy slot was refused" in out and "waited too long" not in out, out


def test_a_job_in_a_suite_slot_is_refused_at_once_on_a_mac_with_the_line(line, push):
    touched = ["bash", line.home / "tree/scripts/ci/prepush-touched.sh"]
    status, out = line.run([*HEAVY, "--", *touched], "ref 1 ref 2\n")
    assert status == 1 and "nothing in one may wait for the heavy line; refusing START" in out, out
    status, out = push(outer=[*HEAVY, "--"])
    assert status == 1 and "pre-push: a heavy slot was refused" in out, out
    assert "QUEUED" not in out.split("SUITE START")[1] and not (line.home / "ran").exists() and line.took() == [], out
    # Without a line it runs in that slot, as it always did.
    (line.home / ".local/bin/m4-heavy-gate").unlink()
    status, out = line.run([*HEAVY, "--", *touched], "ref 1 ref 2\n")
    assert status == 0 and (line.home / "ran").read_text() == "touched ref 1 ref 2\n", out


@pytest.mark.parametrize("queue", [".m4-heavy.queue", ".local/state/golems/heavy-suite.lock.queue"])
def test_a_wait_that_ends_at_the_guard_of_the_queue_is_an_expired_wait(line, queue):
    guard = line.home / queue / "guard"
    guard.parent.mkdir(parents=True)
    in_line = ["--in-line"] if queue.startswith(".m4") else []
    with guard.open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        status, out = line.run([*HEAVY, *in_line, "--", "touch", "a.ran"], GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
    assert status == 75 and "WAIT EXPIRED: FIFO registration timed out" in out and "start it again later" in out, out
    assert ("Waited for the heavy line" if in_line else "Waited for the suite lock") in out, out
    assert not (line.home / "a.ran").exists()


@pytest.mark.parametrize("hold", ["load", "pause"])
def test_a_table_of_an_old_commit_gets_its_turn_behind_the_first_waiter(line, hold):
    # Such a gate stands in the suite queue and waits for the load by the old rules. While it waits its table does
    # nothing, so what the first waiter waits for ends without it: the load of another line job, or a pause.
    pause = [sys.executable, "-B", HOOKS / "heavy-run"]
    other = line.start([*HEAVY, "--in-line", "--lane", "receipt", "--", "bash", "-c",
                        "touch busy other.in; while [ ! -e done ]; do sleep .05; done; rm -f busy"])
    table = line.start([*HEAVY, "--in-line", "--lane", "table", "--", "bash", "-c",
                        'touch table.in; while [ ! -e ready ]; do sleep .05; done; exec env -u GOLEMS_HEAVY_SUITE_HELD "$@"',
                        "_", sys.executable, "gate_child.py", "a", ""], GOLEMS_HEAVY_MAX_LOAD="10")
    observe_long(lambda: (line.home / "other.in").exists() and (line.home / "table.in").exists())
    if hold == "pause":
        status, out = line.run([*pause, "--quiet-until", "15", "--why", "timing run"])
        assert status == 0, out
    limit = ["--max-load", "10"] if hold == "load" else []
    head = line.start(["bash", "-c", 'exec "$@" 2> head.log', "_", *HEAVY, *limit, "--", "true"])
    log = line.home / "head.log"
    observe_long(lambda: log.exists() and "WAIT " in log.read_text())
    (line.home / "ready").touch()
    tickets = line.home / ".local/state/golems/heavy-suite.lock.queue"
    observe_long(lambda: len(list(tickets.glob("*.ticket"))) == 2)
    assert head.poll() is None and not (line.home / "a.ran").exists()
    (line.home / "done").touch()
    if hold == "pause":
        line.run([*pause, "--quiet-end"])
    assert other.wait(timeout=60) == 0 and head.wait(timeout=60) == 0, log.read_text()
    out = table.communicate(timeout=60)[0]
    assert table.returncode == 0 and (line.home / "a.ran").exists(), out


def test_line_job_does_not_stand_behind_a_suite_that_waits_for_its_load(line):
    # The crossing: the first in the suite queue waits for the load to end, and the load ends with the line job.
    (line.home / "busy").touch()
    head = line.start(["bash", "-c", 'exec "$@" 2> head.log', "_", *HEAVY, "--max-load", "10", "--", "true"])
    log = line.home / "head.log"
    observe_long(lambda: log.exists() and "WAIT load" in log.read_text())
    # Its own load closes the line's check too, and the suite inside it must not wait for that either.
    status, out = line.run([*HEAVY, "--in-line", "--lane", "table", "--", "bash", "-c",
                            'rm go; exec "$@"', "_", sys.executable, "gate_child.py", "a", ""])
    assert status == 0 and (line.home / "a.ran").exists(), out
    assert head.wait(timeout=60) == 0, log.read_text()


def test_two_line_jobs_share_one_suite_slot_without_a_deadlock(line):
    # Both hold their line slot before either asks for the only suite slot.
    jobs = [line.start([*HEAVY, "--in-line", "--lane", mine, "--", sys.executable, "gate_child.py", mine, other])
            for mine, other in (("table", "receipt"), ("receipt", "table"))]
    outs = [job.communicate(timeout=90)[0] for job in jobs]
    assert [job.returncode for job in jobs] == [0, 0], "\n".join(outs)
    assert (line.home / "table.ran").exists() and (line.home / "receipt.ran").exists()
    assert sorted(line.took()) == ["receipt", "table"]


def test_private_gate_still_refuses_inside_a_suite_slot(line):
    status, out = line.run([*HEAVY, "--", sys.executable, "gate_child.py", "a", ""])
    assert status == 1 and "run installer outside an existing heavy suite" in out, out


def test_worktree_cleanup_stays_out_while_a_line_job_runs(line):
    lock = line.home / ".local/state/golems/heavy-suite.lock"
    lock.parent.mkdir(parents=True)
    command = [*HEAVY, "--in-line", "--lane", "push", "--", "bash", "-c",
               "touch started; while [ ! -e done ]; do sleep .05; done"]
    with lock.open("a+") as cleanup:
        fcntl.flock(cleanup, fcntl.LOCK_EX)
        status, out = line.run([*HEAVY, "--in-line", "--lane", "push", "--", "touch", "started"], GOLEMS_HEAVY_MAX_WAIT_SECONDS="8")
        assert status == 75 and "Waited for the suite lock" in out and not (line.home / "started").exists(), out
        fcntl.flock(cleanup, fcntl.LOCK_UN)
        job = line.start(command)
        observe_long((line.home / "started").exists)
        with pytest.raises(BlockingIOError):
            fcntl.flock(cleanup, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (line.home / "done").touch()
        assert job.wait(timeout=60) == 0
        fcntl.flock(cleanup, fcntl.LOCK_EX | fcntl.LOCK_NB)


def patched(line, body):
    """The real heavy-suite.py as a script of its own, after `body` changed something in its globals `g`."""
    path = str(HOOKS / "heavy-suite.py")
    (line.home / "patched.py").write_text(
        f"import fcntl, os, runpy, subprocess, sys, time\nsys.path.insert(0, {str(HOOKS)!r})\n"
        f"main = runpy.run_path({path!r})['main']\ng = main.__globals__\n{body}\nraise SystemExit(main())\n")
    return [sys.executable, "patched.py"]


def test_a_lock_let_go_after_the_deadline_starts_nothing(line):
    # The lock is let go at the end of the very sleep in which the wait runs out, before the next look at it.
    (line.home / "suite.lock").touch()
    command = patched(line, "held, limit, sleep, keep = open('suite.lock'), [], time.sleep, g['cleanup_kept_out']\n"
                            "fcntl.flock(held, fcntl.LOCK_EX)\n"
                            "g['cleanup_kept_out'] = lambda poll, deadline: (limit.append(deadline), keep(poll, deadline))[1]\n"
                            "def slept(seconds):\n"
                            "    sleep(seconds)\n"
                            "    if limit and time.monotonic() >= limit[0]: fcntl.flock(held, fcntl.LOCK_UN); open('let-go', 'w')\n"
                            "time.sleep = slept")
    status, out = line.run([*command, "--in-line", "--lane", "push", "--", "touch", "a.ran"], GOLEMS_HEAVY_POLL_SECONDS="1",
                           GOLEMS_HEAVY_MAX_WAIT_SECONDS="4", GOLEMS_HEAVY_LOCK=str(line.home / "suite.lock"))
    assert (line.home / "let-go").exists() and not (line.home / "a.ran").exists(), out
    assert status == 75 and "WAIT EXPIRED: suite lock wait timed out" in out, out


def test_a_pause_set_during_the_memory_wait_holds_a_suite_back(line):
    # The second look at the memory comes after the check of the line, which saw no pause.
    pause = [sys.executable, "-B", str(HOOKS / "heavy-run"), "--quiet-until", "15", "--why", "timing run", "--lane", "bench"]
    command = patched(line, "looks, wait = [], g['wait_for_memory']\n"
                            "def waited(*args):\n"
                            "    wait(*args); looks.append(1)\n"
                            f"    if len(looks) == 2: subprocess.run({pause!r}, check=True)\n"
                            "g['wait_for_memory'] = waited")
    status, out = line.run([*command, "--", "touch", "a.ran"], GOLEMS_HEAVY_MAX_WAIT_SECONDS="8")
    assert not (line.home / "a.ran").exists() and "for bench: timing run" in out, out
    assert status == 75 and "WAIT EXPIRED: " in out, out


@pytest.mark.parametrize("caller", ["suite", "gate"])
def test_a_suite_lock_alone_starts_by_the_check_of_the_line(line, caller):
    command = [*HEAVY, "--", "touch", "a.ran"] if caller == "suite" else [sys.executable, "gate_child.py", "a", ""]
    ran = line.home / "a.ran"
    status, out = line.run(command)
    assert status == 0 and ran.exists() and line.took() == [], out
    ran.unlink()
    (line.home / "go").unlink()
    # The load is 0, far below twice the CPU count: only the line's own check says no.
    if caller == "suite":
        status, out = line.run(command, GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
        assert status == 75 and "the check of the heavy line" in out and "Waited for the suite lock" in out, out
    else:
        waiting = line.start(["bash", "-c", 'exec "$@" 2> gate.log', "_", *command])
        log = line.home / "gate.log"
        observe_long(lambda: log.exists() and "WAIT check of the heavy line" in log.read_text())
        waiting.terminate()
        waiting.wait(timeout=60)
    assert not ran.exists()
    # A limit somebody set keeps its meaning, in both directions.
    status, out = line.run(command, GOLEMS_HEAVY_MAX_LOAD="10")
    assert status == 0 and ran.exists(), out
    (line.home / "go").touch()
    (line.home / "busy").touch()
    status, out = line.run([*HEAVY, "--", "true"], GOLEMS_HEAVY_MAX_LOAD="10", GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
    assert status == 75 and "load=50 limit=10" in out, out


def test_a_pause_holds_a_suite_lock_alone_back(line):
    pause = [sys.executable, "-B", HOOKS / "heavy-run"]
    status, out = line.run([*pause, "--quiet-until", "15", "--why", "timing run", "--lane", "bench"])
    assert status == 0, out
    status, out = line.run([*HEAVY, "--", "touch", "a.ran"], GOLEMS_HEAVY_MAX_WAIT_SECONDS="3")
    assert status == 75 and "for bench: timing run" in out and not (line.home / "a.ran").exists(), out
    line.run([*pause, "--quiet-end"])
    status, out = line.run([*HEAVY, "--", "touch", "a.ran"])
    assert status == 0 and (line.home / "a.ran").exists(), out


@pytest.mark.parametrize("host,marker", [("m4", ".local/bin/m4-heavy-gate"),
                                         ("m1", "Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-run")])
def test_only_an_installed_line_counts(monkeypatch, tmp_path, host, marker):
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_lane
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(heavy_lane.watchdog, "lane_host", lambda: host)
    assert heavy_lane.has_line() is False  # A hosted Mac calls itself an M1 too.
    (tmp_path / marker).parent.mkdir(parents=True)
    (tmp_path / marker).touch()
    assert heavy_lane.has_line() is True
    # A reading that failed is no answer. An OSError refuses the start, where a traceback would look like a failed test.
    monkeypatch.setattr(heavy_lane.watchdog, "lane_host", lambda: subprocess.run(["false"], check=True))
    with pytest.raises(OSError, match="cannot read which Mac this is"):
        heavy_lane.has_line()
    monkeypatch.setattr(sys, "platform", "linux")
    assert heavy_lane.has_line() is False
