"""A heavy slot is not handed on while the stopped job still runs. Real tool, real small processes, synthetic HOME."""
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', ROOT / 'scripts/hooks'))
sys.path.insert(0, str(HOOKS))
import proc_identity as proc
import heavy_queue
import heavy_watchdog

# All that a small child of these tests gets. Never the parent environment: a failing test could print it.
SMALL_ENV = {'PATH': os.defpath, 'LANG': 'C', 'PYTHONDONTWRITEBYTECODE': '1'}
EVENT_TIMEOUT = 60

DETACHED = ('import os,signal,time; from pathlib import Path; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'new = Path.home()/"detached.new"; new.write_text(str(os.getpid())); new.rename(Path.home()/"detached"); '
            'time.sleep(180)')


def job(options='start_new_session=True', then='time.sleep(40)', marked=True):
    """A command whose child ignores the first stop signal, and how the command itself goes on."""
    kept = 'True' if marked else 'not name.startswith("GOLEMS_HEAVY")'
    return f'''import os,subprocess,sys,time
from pathlib import Path
(Path.home()/'command-pid').write_text(str(os.getpid()))
subprocess.Popen([sys.executable,'-c',{DETACHED!r}],{options},stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL,env={{name: value for name, value in os.environ.items() if {kept}}})
def until(name):  # Bounded: a failing test leaves no job behind.
    end = time.monotonic() + 60
    while not (Path.home()/name).exists() and time.monotonic() < end: time.sleep(.01)
until('detached')
{then}
'''


# An exited child that nobody has reaped yet is gone, although its number still answers a signal.
NEXT = f'''import sys
from pathlib import Path
sys.path.insert(0,{str(HOOKS)!r})
import proc_identity
gone = proc_identity.identity(int((Path.home()/'detached').read_text())) is None
(Path.home()/'next').write_text('gone' if gone else 'alive')
'''
# Stand-ins inside the first wrapper only.
# `scanned` appears once a whole scan that listed the child is over: from then on it is a known member.
SCANNED = '''
import pathlib, proc_identity, sys
see, listed = proc_identity.children_snapshot, []
def seen(*args):
    home = pathlib.Path.home()
    if listed: (home/'scanned').touch()
    rows = see(*args)
    if sys._getframe(1).f_code.co_name == 'scan' and (home/'detached').exists() and int((home/'detached').read_text()) in rows:
        listed.append(1)
    return rows
proc_identity.children_snapshot = seen
'''
NEVER_SCANNED = '''
import pathlib, proc_identity, sys
see = proc_identity.children_snapshot
def unseen(*args):
    rows, note = see(*args), pathlib.Path.home()/'detached'
    if sys._getframe(1).f_code.co_name == 'scan' and note.exists(): rows.pop(int(note.read_text()), None)
    return rows
proc_identity.children_snapshot = unseen
'''
LOSE_SUPERVISION = '''
import pathlib, proc_identity
look, count = proc_identity.children_snapshot, []
def lost(*args):
    if (pathlib.Path.home()/'detached').exists(): count.append(1)
    if len(count) == 5: raise proc_identity.ProcIdentityUnavailable('injected')
    return look(*args)
proc_identity.children_snapshot = lost
'''
CANNOT_SIGNAL = SCANNED + '''
import os, pathlib
kill = os.kill
def refuse(pid, sig):
    note = pathlib.Path.home()/'detached'
    if sig and note.exists() and pid == int(note.read_text()): raise PermissionError(1, 'injected')
    return kill(pid, sig)
os.kill = refuse
if hasattr(__import__('signal'), 'pidfd_send_signal'):
    import signal
    def refuse_fd(fd, sig, *rest): raise PermissionError(1, 'injected')
    signal.pidfd_send_signal = refuse_fd
'''
CLEANUP_BREAKS = SCANNED + '''
import os
def broken(*args): raise RuntimeError('injected')
os.killpg = broken
'''
# It lands on the first call after the job's runner has returned, when the caller has its own handlers back.
SECOND_CANCEL = CANNOT_SIGNAL + '''
import os, signal, sys
over = []
def watch(frame, event, _):
    if event == 'return' and frame.f_code.co_name == 'run_command': over.append(1)
    elif event == 'call' and over:
        sys.setprofile(None)
        (pathlib.Path.home()/'second').touch()
        os.kill(os.getpid(), signal.SIGTERM)
sys.setprofile(watch)
'''


def disk_full(room):
    """From the first stop signal on, the kernel lets this wrapper write files only up to `room` bytes."""
    return CANNOT_SIGNAL + f'''
import os, resource
stop = os.killpg
def full(*args):
    resource.setrlimit(resource.RLIMIT_FSIZE, ({room}, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
    return stop(*args)
os.killpg = full
'''


class Tool:
    def __init__(self, home, path):
        self.home, self.path, self.started = home, path, []
        self.env = {**SMALL_ENV, 'HOME': str(home), 'GOLEMS_HEAVY_SUITE_SLOTS': '1'}

    def command(self, prelude=''):
        lane = ['--lane-slots'] if self.path == 'lane' else []
        # As in LaneTests, supply a normal load, memory and swap verdict. Keep
        # quiet windows, slot ownership and the job's memory watchdog real.
        if lane:
            prelude += '\nimport heavy_lane; heavy_lane.LaneSlot.m1_ok = lambda *_: True'
        return [sys.executable, '-c', f'import sys,runpy; sys.path.insert(0,{str(HOOKS)!r})\n{prelude}\n'
                'import heavy_watchdog; heavy_watchdog.lane_host=lambda: "m1"\n'
                f'runpy.run_path({str(HOOKS / "heavy-suite.py")!r},run_name="__main__")', *lane]

    def start(self, source, prelude='', limit='8', timeout='90', wait=str(EVENT_TIMEOUT)):
        if self.path == 'lane' and wait == self.refused_wait():
            # Advance only the lane clock once the real slot description is ready.
            prelude += '''
import heavy_lane, time
from unittest.mock import Mock
describe = heavy_lane.holder_status
def first_look(path):
    detail = describe(path)
    heavy_lane.time = Mock(wraps=time)
    heavy_lane.time.monotonic.return_value = time.monotonic() + 10
    return detail
heavy_lane.holder_status = first_look
'''
        limits = ['--limit-gb', limit] if self.path == 'lane' else []
        child = subprocess.Popen([*self.command(prelude), *limits, '--lane', 'fixture', '--min-free-gb', '0', '--max-load',
            '99999', '--poll-seconds', '.02', '--max-wait-seconds', wait, '--timeout-seconds', timeout,
            '--kill-grace-seconds', '.1', '--', sys.executable, '-c', source],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.started.append(child)
        child.lines = []
        def read():
            for line in child.stderr: child.lines.append(line)
        child.reader = threading.Thread(target=read, daemon=True)
        child.reader.start()
        return child

    def refused_wait(self):
        # Lane admission has ten seconds to reach its first slot report.
        return '10' if self.path == 'lane' else '.3'

    def finish(self, child):
        """The exit status and stderr of a wrapper."""
        child.wait(timeout=EVENT_TIMEOUT)
        child.reader.join(timeout=EVENT_TIMEOUT)
        assert not child.reader.is_alive(), child.lines
        return child.returncode, ''.join(child.lines)

    def next_job_waits_for(self, pid):
        """The next job has looked at the slot and names `pid`; it starts once that process is gone."""
        following = self.start(NEXT)
        deadline = time.monotonic() + EVENT_TIMEOUT
        while not any('WAIT' in line and f'{pid} (live)' in line for line in list(following.lines)):
            assert following.poll() is None, (self.home / 'next').exists() and (self.home / 'next').read_text()
            assert time.monotonic() < deadline, following.lines
            time.sleep(.01)
        assert not (self.home / 'next').exists()
        os.kill(pid, signal.SIGKILL)
        status, waited = self.finish(following)
        assert status == 0 and (self.home / 'next').read_text() == 'gone', waited

    def release(self, *ignore):
        slot = '.m1-heavy.lock' if self.path == 'lane' else '0'
        extra = ['--ignore-pids', ','.join(map(str, ignore))] if ignore else []
        prelude = ''
        if self.path == 'lane' and (self.home / 'detached').exists():
            # A missing hold makes release search for escaped children. List only
            # this fixture's processes, keeping identity and marker reads real.
            pids = {child.pid for child in self.started}
            for name in ('detached', 'command-pid'):
                if (self.home / name).exists():
                    pids.add(int((self.home / name).read_text()))
            prelude = f'import proc_identity; proc_identity.list_pids = lambda: {sorted(pids)}'
        return subprocess.run([*self.command(prelude), '--release-dead', slot, *extra], env=self.env, capture_output=True,
                              text=True, timeout=EVENT_TIMEOUT)

    def release_soon(self):
        """The release command works once the job's leader is gone too, a moment after its command."""
        deadline = time.monotonic() + EVENT_TIMEOUT
        while (released := self.release()).returncode:
            assert time.monotonic() < deadline, released.stderr
            time.sleep(.05)

    def wait_for(self, name, child):
        deadline = time.monotonic() + EVENT_TIMEOUT
        while not (self.home / name).exists():
            assert child.poll() is None, child.lines
            assert time.monotonic() < deadline, (name, child.lines)
            time.sleep(.01)

    def detached(self):
        return int((self.home / 'detached').read_text())

    def hold(self, processes):
        """A slot as a job that was not fully gone left it: its wrapper is dead, `processes` are recorded."""
        gone = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], env=SMALL_ENV)
        birth = proc.start_token(gone.pid)
        reap(gone)
        held = dict(suite_id=uuid.uuid4().hex, leader=[gone.pid, birth], processes=processes)
        if self.path == 'lane':
            slot = self.home / '.m1-heavy.lock'
            slot.mkdir()
            (slot / 'owner').write_text(f'lane=old\nstart=2026-01-01T00:00:00+00:00\npid={gone.pid}\ntoken={"b" * 32}\n'
                                        f'pid_start={birth}\n')
            note = slot / 'held'
        else:
            slot = self.home / '.local/state/golems/heavy-suite.slot0.lock'
            slot.parent.mkdir(parents=True)
            slot.write_text(json.dumps(dict(pid=gone.pid, pid_start=birth, slot=0, state='running')))
            note = slot.with_name(slot.name + '.held')
        note.write_text(json.dumps(held))
        return note

    def close(self):
        for child in self.started:
            if child.poll() is None: child.kill()
            child.wait(timeout=10)
            child.reader.join(timeout=10)
        if (self.home / 'detached').exists():
            # Only the child this test's own job started: same number and same program marker in its environment.
            pid = self.detached()
            row, end = proc.identity(pid), time.monotonic() + 10
            while row is not None:
                try:
                    if proc.has_env(pid, b'HOME', str(self.home).encode()) is True and proc.same_process(row):
                        os.kill(pid, signal.SIGKILL)
                    break
                except proc.EnvHidden:  # Linux hides the environment of a process that is just exiting.
                    if not proc.same_process(row): break
                    if time.monotonic() > end: raise
                    time.sleep(.02)


def load_suite(name):
    spec = importlib.util.spec_from_file_location(name, HOOKS / 'heavy-suite.py')
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    assert suite.proc is proc and heavy_queue.proc is proc, 'a second proc_identity was loaded: patches would miss it'
    return suite


def test_dead_marker_stamp_refused_for_flock_slot(capsys):
    suite = load_suite('dead_marker_flock')
    with pytest.raises(SystemExit) as error:
        suite.main(['--release-dead', '0', '--ignore-pids', '41@' + 'a' * 64])
    assert error.value.code == 2
    assert '--ignore-pids takes' in capsys.readouterr().err


def test_dead_marker_rechecks_named_processes(monkeypatch, tmp_path, capsys):
    import heavy_lane
    import shlex

    suite = load_suite('dead_marker')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(heavy_watchdog, 'lane_host', lambda: 'm4')
    path = tmp_path / '.m4-heavy.lock'
    path.mkdir()
    (path / 'owner').write_text('pid=99\npid_start=v2:darwin:100.000000\nstart=2026-12-28T01:00:00+00:00\n'
                                'token=' + 'a' * 32 + '\n')
    receipt = dict(pgid=50, suite_id='b' * 32, slot=path.name)
    monkeypatch.setattr(heavy_lane, 'matching_receipt', lambda *_: (receipt, (100, 0)))
    monkeypatch.setattr(heavy_queue, 'process_identity_status', lambda *_: 'gone')
    monkeypatch.setattr(os, 'getsid', lambda _: 10)
    monkeypatch.setattr(os, 'getpgid', lambda _: 10)

    def gone(*_):
        raise ProcessLookupError

    monkeypatch.setattr(os, 'killpg', gone)
    snapshot = proc.ChildrenSnapshot()
    markers = {pid: proc.Unknown('ambiguous') for pid in (41, 42)}
    for pid in markers:
        snapshot[pid] = (1, 10, (100, pid), os.geteuid(), os.getuid())
    monkeypatch.setattr(proc, 'children_snapshot', lambda: snapshot)
    monkeypatch.setattr(proc, 'owned', lambda pid, *_: markers[pid])
    monkeypatch.setattr(proc, 'start_token', lambda pid: proc.birth_token(snapshot[pid][2]))
    monkeypatch.setattr(subprocess, 'check_output', lambda *_a, **_k: 'Mon Dec 28 02:00:00 2026 job')

    def refused(args):
        assert suite.main(['--lane-slots', *args]) == 75
        assert path.exists()
        return capsys.readouterr().err

    alarms = []
    monkeypatch.setattr(heavy_lane, 'configured_inbox', lambda _: tmp_path / 'inbox')
    monkeypatch.setattr(heavy_lane, 'post_alarm', lambda _, text, *rest: alarms.append(text))
    with (path / 'owner').open() as stream, heavy_queue.open_fd(tmp_path, os.O_RDONLY | os.O_DIRECTORY) as fd:
        heavy_lane.alarm_dead(path, heavy_lane.read_owner(stream), fd, alarms.append)
    alarm, = alarms
    assert 'pid 41' in alarm and 'pid 42' in alarm and 'person should inspect' in alarm
    assert f'inspect these processes, then run: heavy-run --release-dead {path.name}\n' in alarm
    assert 'try again later' not in alarm
    assert f'heavy-run --release-dead {path.name}' in alarm and '--ignore-pids' not in alarm
    message = refused(['--release-dead', path.name])
    command = shlex.split(message.split('give the slot up: ')[1].split('; try again later:')[0])
    assert command[:2] == [sys.executable, str(HOOKS.resolve() / 'heavy-run')]
    args = command[2:]
    refused([*args[:-1], '41,42'])
    refused([*args[:-1], args[-1].replace('41,42', '41')])
    refused([*args[:-1], args[-1].replace('41,42', '41,42,43')])
    original = snapshot[41]
    del snapshot[41]
    assert '--ignore-pids 42@' in refused(args)
    snapshot[41] = original
    snapshot[43] = (1, 10, (100, 43), os.geteuid(), os.getuid())
    markers[43] = proc.Unknown('ambiguous')
    assert '--ignore-pids 41,42,43@' in refused(args)
    del snapshot[43]
    snapshot[41] = (1, 10, (100, 99), os.geteuid(), os.getuid())
    refused(args)
    snapshot[41] = original
    with monkeypatch.context() as change:
        change.setattr(proc, 'start_token', lambda _: proc.birth_token((100, 99)))
        assert 'changed' in refused(args)
    with monkeypatch.context() as change:
        change.setattr(os, 'getsid', lambda _: 50)
        assert 'live workload process group' in refused(args)
    markers[42] = True
    assert 'live workload marker' in refused(args)
    markers[42] = proc.Unknown('changed')
    assert 'give the slot up' not in refused(args)
    markers[42] = markers[41] = False
    assert 'without --ignore-pids' in refused(args)
    markers[42] = markers[41] = proc.Unknown('ambiguous')
    receipt['suite_id'] = 'c' * 32
    refused(args)
    receipt['suite_id'] = 'b' * 32
    for hold in ('broken', '{"processes": []}'):
        (path / 'held').write_text(hold)
        refused(args)
    (path / 'held').unlink()
    assert suite.main(['--lane-slots', *args]) == 0
    assert not path.exists()
    assert 'ignored pids: 41,42' in (tmp_path / '.m4-heavy.log').read_text()


@pytest.fixture(params=['lane', 'flock'])
def tool(request, tmp_path):
    tool = Tool(tmp_path, request.param)
    yield tool
    tool.close()


@pytest.fixture
def stranger():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(180)'], start_new_session=True, env=SMALL_ENV)
    yield child
    child.kill(); child.wait()


def test_survivor_lane_does_not_consult_host_pressure(tmp_path):
    tool = Tool(tmp_path, 'lane')
    try:
        status, error = tool.finish(tool.start('pass', prelude='''
import heavy_lane
def unexpected_probe(*args):
    raise AssertionError("host pressure reached a slot ownership test")
heavy_lane.LaneSlot.m1_ok = unexpected_probe
'''))
        assert status == 0 and 'SUITE START' in error, error
    finally:
        tool.close()


ENDINGS = {'exit': ('until("scanned")', {}, 0), 'cancel': ('time.sleep(40)', {}, 143),
           'timeout': ('time.sleep(40)', {'timeout': '10'}, 124),
           'supervision': ('time.sleep(40)', {'prelude': LOSE_SUPERVISION}, 70),
           'memory': ('until("scanned"); block=bytearray(260*1024*1024); time.sleep(40)', {'limit': '.2'}, 126)}


@pytest.mark.parametrize('ending', list(ENDINGS))
def test_next_job_starts_after_the_detached_child_is_stopped(tool, ending):
    then, options, status = ENDINGS[ending]
    if ending == 'memory' and tool.path == 'flock': pytest.skip('no memory limit on this path')
    first = tool.start(job(then=then), **{'prelude': SCANNED, **options})
    tool.wait_for('detached', first)
    following = tool.start(NEXT)
    if ending == 'cancel':
        tool.wait_for('scanned', first)  # Only a known process is the job's own.
        first.terminate()
    ended, error = tool.finish(first)
    assert ended == status, error
    ended, waited = tool.finish(following)
    assert ended == 0, waited
    assert (tool.home / 'next').read_text() == 'gone', error
    assert 'HELD' not in error, 'everything was stopped, so nothing holds the slot'


def test_an_unreaped_child_is_gone(tmp_path):
    zombie = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE, env=SMALL_ENV)
    try:
        if sys.platform == 'darwin':  # Python before 3.13 has no os.waitid on macOS.
            import select
            exits = select.kqueue()
            exits.control([select.kevent(zombie.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
            zombie.stdin.close()
            assert exits.control(None, 1, 20), 'the child did not exit'
        else:
            zombie.stdin.close()
            os.waitid(os.P_PID, zombie.pid, os.WEXITED | os.WNOWAIT)
        (tmp_path / 'detached').write_text(str(zombie.pid))
        subprocess.run([sys.executable, '-c', NEXT], env={**SMALL_ENV, 'HOME': str(tmp_path)}, check=True, timeout=20)
        assert (tmp_path / 'next').read_text() == 'gone'
        assert heavy_queue.recorded_processes([{'pid': zombie.pid, 'birth': None}]) == {}
    finally: zombie.wait()


@pytest.mark.parametrize('cancels', [CANNOT_SIGNAL, SECOND_CANCEL], ids=['one-cancel', 'second-cancel'])
def test_slot_waits_for_a_process_that_cannot_be_stopped(tool, cancels):
    first = tool.start(job(), prelude=cancels)
    tool.wait_for('scanned', first)
    first.terminate()
    status, error = tool.finish(first)
    pid = tool.detached()
    assert status == 143, error
    assert (tool.home / 'second').exists() is (cancels == SECOND_CANCEL)
    line, = (line for line in error.splitlines() if 'HELD' in line)
    assert f'pids={pid}:' in line and f'--ignore-pids {pid}' in line and '--release-dead' in line
    if tool.path == 'lane': assert 'HELD' in (tool.home / '.m1-heavy.log').read_text()
    status, waited = tool.finish(tool.start(NEXT, wait=tool.refused_wait()))
    assert status == 75 and f'{pid} (live)' in waited, waited
    tool.next_job_waits_for(pid)


def printed_command(text, start):
    """The release command in the one line that matches `start`, exactly as printed."""
    line, = (line for line in text.splitlines() if re.search(start, line))
    return re.search(r"give the slot up: (.+? --ignore-pids [0-9,]+)", line)[1]


def test_the_printed_release_command_works_as_pasted(tool):
    if tool.path == 'flock': tool.env['GOLEMS_HEAVY_LOCK'] = str(tool.home / 'other locks/suite.lock')
    elif sys.platform == 'darwin' and heavy_watchdog.lane_host() != 'm1': pytest.skip('the pasted command uses the slot name of this Mac')
    first = tool.start(job(), prelude=CANNOT_SIGNAL)
    tool.wait_for('scanned', first)
    first.terminate()
    _, error = tool.finish(first)
    status, waited = tool.finish(tool.start(NEXT, wait=tool.refused_wait()))
    assert status == 75, waited
    command = printed_command(error, 'HELD')
    assert [printed_command(waited, start) for start in (r'WAIT (?!EXPIRED: )', 'WAIT EXPIRED: .* timed out')] == [command] * 2, waited
    fresh_shell = {'HOME': str(tool.home), 'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'}
    released = subprocess.run(command, shell=True, cwd='/', env=fresh_shell, capture_output=True, text=True, timeout=20)
    assert released.returncode == 0, released.stderr
    status, waited = tool.finish(tool.start(NEXT))
    assert status == 0 and (tool.home / 'next').read_text() == 'alive', waited


@pytest.mark.parametrize('room', [0, 20], ids=['nothing-written', 'short-write'])
def test_a_hold_that_was_not_written_is_not_announced(tool, room, monkeypatch):
    first = tool.start(job(), prelude=disk_full(room))
    tool.wait_for('scanned', first)
    first.terminate()
    status, error = tool.finish(first)
    pid = tool.detached()
    assert status == 143 and 'HELD' not in error, error
    line, = (line for line in error.splitlines() if 'HOLD NOT WRITTEN' in line)
    assert f'pids={pid} ' in line and 'NOT kept' not in line
    assert not list(tool.home.rglob('*held.new')), 'a part of a hold helps nobody and takes room'
    if tool.path == 'flock': return tool.next_job_waits_for(pid)
    # The directory is still there with its owner: a dead slot, which only the release command frees.
    assert '--release-dead .m1-heavy.lock' in line
    noisy_host = '''
import proc_identity
def host_listing():
    raise AssertionError("release enumerated unrelated processes")
proc_identity.list_pids = host_listing
'''
    deadline = time.monotonic() + EVENT_TIMEOUT
    command = tool.command
    with monkeypatch.context() as patch:
        patch.setattr(tool, 'command', lambda prelude='': command(noisy_host + prelude))
        while True:
            refused = tool.release()
            assert refused.returncode == 75, refused.stderr
            if f'live workload marker (pid {pid})' in refused.stderr:
                break
            assert time.monotonic() < deadline, refused.stderr
            time.sleep(.05)
    os.kill(pid, signal.SIGKILL)
    status, waited = tool.finish(tool.start(NEXT, wait=tool.refused_wait()))
    assert status == 75 and not (tool.home / 'next').exists(), waited
    tool.release_soon()
    status, waited = tool.finish(tool.start(NEXT))
    assert status == 0 and (tool.home / 'next').read_text() == 'gone', waited


def test_a_slot_that_cannot_be_kept_says_so(tmp_path):
    """The child has neither the job's session nor its marker, and its number could not be written down."""
    tool = Tool(tmp_path, 'flock')
    first = tool.start(job(marked=False), prelude=disk_full(0))
    try:
        tool.wait_for('scanned', first)
        first.terminate()
        status, error = tool.finish(first)
        assert status == 143 and 'HELD' not in error, error
        line, = (line for line in error.splitlines() if 'HOLD NOT WRITTEN' in line)
        assert f'The slot is NOT kept for pids={tool.detached()}:' in line
    finally: tool.close()


def test_slot_waits_for_a_child_no_scan_ever_saw(tool):
    """It carries the job's marker, so it holds the slot. It was never seen as a member, so nobody signals it."""
    first = tool.start('import time; from pathlib import Path; began=time.monotonic()\nwhile not (Path.home()/"end").exists() and time.monotonic() < 60 + began: time.sleep(.02)')
    receipts = tool.home / '.local/state/golems/runs'
    deadline = time.monotonic() + EVENT_TIMEOUT
    while not (found := [path for path in receipts.glob('*.json') if json.loads(path.read_text())['leader_pid']]):
        assert first.poll() is None and time.monotonic() < deadline, first.lines
        time.sleep(.01)
    unseen = subprocess.Popen([sys.executable, '-c', 'import time; print(1,flush=True); time.sleep(60)'], start_new_session=True,
                              stdout=subprocess.PIPE, env={**tool.env, 'GOLEMS_HEAVY_SUITE_ID': found[0].stem})
    try:
        unseen.stdout.readline()
        (tool.home / 'detached').write_text(str(unseen.pid))
        (tool.home / 'end').touch()
        status, error = tool.finish(first)
        assert status == 70 and f'pids={unseen.pid}:' in error, error
        assert unseen.poll() is None
        tool.next_job_waits_for(unseen.pid)
    finally: unseen.kill(); unseen.communicate()


def test_a_clean_end_looks_for_unseen_children_in_the_session(tool):
    """In a group of its own and without the marker: only the session still says whose it is."""
    first = tool.start(job('process_group=0', then='', marked=False), prelude=NEVER_SCANNED)
    status, error = tool.finish(first)
    pid = tool.detached()
    assert status == 70 and f'pids={pid}:' in error, error
    assert proc.identity(pid) is not None, 'never a member, so never signalled'
    tool.next_job_waits_for(pid)


def test_known_processes_hold_the_slot_when_the_cleanup_itself_breaks(tool):
    """The job's command and leader end by themselves. The child has no marker: only its recorded birth names it."""
    first = tool.start(job(then='until("scanned")', marked=False), prelude=CLEANUP_BREAKS)
    status, error = tool.finish(first)
    pid = tool.detached()
    assert status == 1, error
    assert str(pid) in next(line for line in error.splitlines() if 'HELD' in line), error
    tool.next_job_waits_for(pid)


def test_wrapper_killed_while_it_writes_its_hold(tool):
    """A part of a hold says nothing. SIGKILL frees an ordinary slot at once, and leaves a lane slot dead."""
    first = tool.start('import os,time; from pathlib import Path; began=time.monotonic(); (Path.home()/"command-pid").write_text(str(os.getpid()))\n'
                       '(Path.home()/"detached.new").write_text(str(os.getppid()))\n'
                       '(Path.home()/"detached.new").rename(Path.home()/"detached")\n'
                       'while not (Path.home()/"end").exists() and time.monotonic() < 60 + began: time.sleep(.02)')
    tool.wait_for('detached', first)
    first.kill()
    first.wait(timeout=EVENT_TIMEOUT)
    if tool.path == 'flock':
        (tool.home / '.local/state/golems/heavy-suite.slot0.lock.held.new').write_text('{')
        status, waited = tool.finish(tool.start(NEXT))
        (tool.home / 'end').touch()
        assert status == 0 and 'WAIT' not in waited and (tool.home / 'next').read_text() == 'alive', waited
        return
    (tool.home / '.m1-heavy.lock/held.new').write_text('{')
    assert tool.release().returncode == 75
    (tool.home / 'end').touch()
    tool.release_soon()
    status, waited = tool.finish(tool.start(NEXT))
    assert status == 0 and (tool.home / 'next').read_text() == 'gone', waited


def test_lost_supervision_with_nothing_left_frees_the_slot(tool):
    first = tool.start('import time; from pathlib import Path; (Path.home()/"detached").write_text("0"); time.sleep(40)',
                       prelude=LOSE_SUPERVISION)
    status, error = tool.finish(first)
    (tool.home / 'detached').unlink()
    assert status == 70 and 'HELD' not in error, error
    # The only slot. A next job that never had to wait is the proof that it was free.
    status, waited = tool.finish(tool.start('pass'))
    assert status == 0 and 'WAIT' not in waited, waited
    assert not [*tool.home.rglob('*held*'), *tool.home.rglob('*.first')]


def reap(child):
    """Kill and reap a child, then wait until the process lookup has let go of it: a test's next step gets one try."""
    birth = proc.start_token(child.pid)
    child.kill()
    child.wait(timeout=20)
    deadline = time.monotonic() + 10
    while heavy_queue.process_identity_status(child.pid, birth) in ('live', 'unverified'):
        assert time.monotonic() < deadline, f'reaped PID {child.pid} still visible'
        time.sleep(.01)


def test_queue_estimate_excludes_a_held_slot(tool, stranger, monkeypatch):
    import heavy_lane
    monkeypatch.setenv('HOME', str(tool.home))
    suite = load_suite('estimate')
    note = tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}])
    if tool.path == 'lane':
        def held_budget(): return heavy_lane.slot_budget(note.parent)
    else:
        def held_budget(): return suite.slot_budget(note.parent / 'heavy-suite.lock', 0)
    messages = []
    plan = heavy_queue.WaitPlan(3610, 3900, None, messages.append)
    plan.holders = lambda: [held_budget(), 3000]
    queue = tool.home / 'queue'
    deadline = time.monotonic() + 30
    # Keep both tickets ahead of this waiter until its snapshot is complete.
    with heavy_queue.waiting(queue, .01, deadline), heavy_queue.waiting(queue, .01, deadline):
        with heavy_queue.waiting(queue, .01, deadline, plan) as waiter:
            assert plan.initial == (3, 3000 + 2 * 3610)
            assert plan.joined(waiter, 3900) == 14120
            assert note.exists()
            reap(stranger)
            assert held_budget() is not None


@pytest.mark.parametrize('explicit', [None, 27])
def test_queue_estimate_when_every_slot_is_held(tool, explicit):
    import heavy_lane
    suite = load_suite('all_held')
    note = tool.hold([])
    note.write_text('{')
    messages = []
    plan = heavy_queue.WaitPlan(3610, 3900, explicit, messages.append)
    plan.holders = lambda: [heavy_lane.slot_budget(note.parent) if tool.path == 'lane' else
                            suite.slot_budget(note.parent / 'heavy-suite.lock', 0)]
    queue = tool.home / 'queue'
    deadline = time.monotonic() + 30
    with heavy_queue.waiting(queue, .01, deadline):
        with heavy_queue.waiting(queue, .01, deadline, plan) as waiter:
            assert plan.joined(waiter, explicit or 3900) == (explicit or 14400)
            assert any('release time unknown' in message for message in messages)
            assert 'release time unknown' in plan.expiry(waiter, 'slot')


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('manual', [False, True])
def test_long_lane_owner_can_be_released(tmp_path, stranger, manual, legacy):
    import heavy_lane
    tool = Tool(tmp_path, 'lane')
    try:
        note = tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}])
        path = note.parent / 'owner'
        with path.open() as stream:
            owner = heavy_lane.read_owner(stream)
        if legacy:
            owner.update(worker='worker', cmd='x' * 5120)
            fields = ('lane', 'worker', 'start', 'pid', 'token', 'cmd', 'pid_start')
            path.write_text(''.join(f'{key}={owner[key]}\n' for key in fields))
        else:
            label = 'é\\\r\n' * 1500
            with path.open('w') as stream:
                heavy_lane.write_owner(stream, dict(owner, cmd=label, worker=label, lane=label, run_seconds=3610))
            assert path.stat().st_size <= 4096
            with path.open() as stream:
                saved = heavy_lane.read_owner(stream)
            assert saved['cmd'].endswith('...') and saved['run_seconds'] == '3610'
            for key in ('pid', 'token', 'pid_start', 'start'):
                assert saved[key] == owner[key]
        assert f'{stranger.pid} (live)' in heavy_lane.holder_status(note.parent)
        assert tool.release().returncode == 75
        reap(stranger)
        if manual:
            result = tool.release()
            assert result.returncode == 0, result.stderr
        else:
            status, error = tool.finish(tool.start('pass', wait='0'))
            assert status == 0, error
        assert not note.parent.exists()
    finally:
        tool.close()


def test_long_lane_identity_still_refuses_release(tmp_path):
    tool = Tool(tmp_path, 'lane')
    note = tool.hold([])
    with (note.parent / 'owner').open('a') as stream:
        stream.write('extra=' + 'x' * 5120 + '\n')
    assert tool.release().returncode == 75
    assert note.exists()


@pytest.mark.parametrize('change', ['reclaim', 'release', 'replace', 'no-inbox', 'occupied'])
def test_alarm_only_reports_the_owner_still_holding_the_slot(tmp_path, stranger, monkeypatch, change):
    import heavy_lane
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(heavy_lane.watchdog, 'lane_host', lambda: 'm1')
    tool = Tool(tmp_path, 'lane')
    note = tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}])
    queue = tmp_path / '.m1-heavy.queue'
    queue.mkdir()
    marker = queue / ('dead-' + 'b' * 32)
    marker.mkdir()
    os.utime(marker, (1, 1))
    inbox = tmp_path / 'inbox'
    inbox.touch()
    messages, attempts = [], []
    slot = heavy_lane.LaneSlot('fixture', ['true'], messages.append)
    monkeypatch.setattr(slot, 'm1_ok', lambda *_: True)
    original = slot.sweep

    def sweep(*args):
        due = original(*args)
        assert len(due) == 1
        if change == 'reclaim':
            reap(stranger)
        return due

    def destination(home):
        attempts.append(home)
        if change in ('release', 'replace', 'no-inbox'):
            reap(stranger)
            heavy_lane.free_dead(note.parent, 'm1', messages.append)
            if change == 'replace':
                note.parent.mkdir()
                (note.parent / 'owner').write_text(f'pid={os.getpid()}\ntoken={"c" * 32}\n')
        return None if change == 'no-inbox' else inbox

    monkeypatch.setattr(slot, 'sweep', sweep)
    monkeypatch.setattr(heavy_lane, 'configured_inbox', destination)
    try:
        if change == 'reclaim':
            assert slot.acquire(.01, time.monotonic() + 30) == note.parent.name
            assert not attempts
        else:
            with pytest.raises(ValueError, match='wait timed out'):
                slot.acquire(.01, 0)
            assert attempts == [tmp_path]
        assert inbox.read_text().count('DEAD SLOT:') == int(change == 'occupied')
        assert marker.with_suffix('.sent').exists() == (change == 'occupied')
        assert not any('DEAD SLOT:' in message for message in messages)
    finally:
        slot.release()


def test_waiter_clears_a_stale_or_unusable_hold(tool, stranger):
    past = proc.birth_token((proc.identity(stranger.pid).start[0], 1))
    tool.hold([{'pid': 2**31 - 2, 'birth': past}, {'pid': stranger.pid, 'birth': past}, {'pid': 'x'}, {'pid': -1}, 7, None,
               {'birth': past}])
    status, waited = tool.finish(tool.start('pass'))
    assert status == 0, waited
    assert stranger.poll() is None


def test_a_hold_on_thousands_of_processes_still_ends_by_itself(tool, stranger):
    birth = proc.start_token(stranger.pid)
    tool.hold([*({'pid': 2**31 - 2 - number, 'birth': birth} for number in range(3000)), {'pid': stranger.pid, 'birth': birth}])
    (tool.home / 'detached').write_text(str(stranger.pid))
    tool.next_job_waits_for(stranger.pid)


def test_release_command_gives_up_a_wrong_hold(tool, stranger):
    """An entry that names a live process of somebody else never clears by itself."""
    tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}, {'pid': os.getpid(), 'birth': None}])
    status, waited = tool.finish(tool.start('pass', wait=tool.refused_wait()))
    assert status == 75 and f'{stranger.pid} (live)' in waited and f'{os.getpid()} (unverified)' in waited
    for ignore in ((), (stranger.pid,), (os.getpid(),)):
        refused = tool.release(*ignore)
        assert refused.returncode == 75 and '--ignore-pids' in refused.stderr, refused.stderr
    released = tool.release(stranger.pid, os.getpid())
    assert released.returncode == 0, released.stderr
    assert tool.release(stranger.pid).returncode == 75, 'nothing is held any more'
    status, waited = tool.finish(tool.start('pass'))
    assert status == 0 and 'WAIT' not in waited, waited
    assert stranger.poll() is None
    if tool.path == 'lane':
        assert f'ignored pids: {",".join(map(str, sorted((stranger.pid, os.getpid()))))}' in (tool.home / '.m1-heavy.log').read_text()


def test_unrecorded_processes_of_the_job_hold_the_slot():
    """The recorded ones can start another before they go: its session or its marker still names the job."""
    suite_id = uuid.uuid4().hex
    source = 'import os,sys,time; os.setpgid(0,0); print(os.getpid(),flush=True); time.sleep(60)'
    leader = subprocess.Popen([sys.executable, '-c', f'import subprocess,sys; subprocess.Popen([sys.executable,"-c",{source!r}])'],
                              start_new_session=True, stdout=subprocess.PIPE, text=True, env=SMALL_ENV)
    member = int(leader.stdout.readline())
    birth = proc.start_token(member)
    marked = subprocess.Popen([sys.executable, '-c', 'import time; print(1,flush=True); time.sleep(60)'], start_new_session=True,
                              stdout=subprocess.PIPE, env={**SMALL_ENV, 'GOLEMS_HEAVY_SUITE_ID': suite_id})
    marked.stdout.readline()
    try:
        leader.wait(timeout=10)
        session = dict(suite_id='d' * 32, leader=[leader.pid, 'v2:darwin:1.000000'], processes=[])
        assert heavy_queue.still_running(session, 'release').startswith(f'pid {member} (live). ')
        assert heavy_queue.still_running(dict(session, leader=None), 'release') == ''
        reused = dict(session, leader=[marked.pid, 'v2:darwin:1.000000'])
        assert heavy_queue.still_running(reused, 'release') == '', 'the leader number belongs to another process by now'
        assert heavy_queue.still_running(dict(session, leader=None, suite_id=suite_id), 'release').endswith(
            f': release --ignore-pids {marked.pid}')
    finally:
        marked.kill(); marked.communicate()
        if proc.start_token(member) == birth: os.kill(member, signal.SIGKILL)
        leader.stdout.close()


@pytest.mark.parametrize('case', ['reused', 'changed-user', 'unreadable'])
def test_only_a_verified_process_is_signalled(monkeypatch, stranger, case):
    """The scan names the stranger's PID as a member. Right before the signal, its identity says otherwise."""
    suite = load_suite('survivor_suite')
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True, env=SMALL_ENV)
    leader, real = proc.identity(child.pid), proc.identity(stranger.pid)
    tree = suite.SuiteTree(leader, 'e' * 32, False)
    member = proc.ProcIdentity(real.pid, real.ppid, real.pgid, real.uid, real.ruid,
                               (real.start[0], real.start[1] - 1) if case == 'reused' else real.start)
    tree.known[member.pid, member.start] = member
    look, identify = proc.children_snapshot, proc.identity
    def snapshot():
        rows = look()
        rows[member.pid] = (member.ppid, member.pgid, member.start, member.uid, member.ruid)
        return rows
    def identity(pid):
        if pid == member.pid and case == 'unreadable': raise proc.ProcIdentityUnavailable('injected')
        if pid == member.pid and case == 'changed-user':
            return proc.ProcIdentity(real.pid, real.ppid, real.pgid, real.uid + 1, real.ruid, real.start)
        return identify(pid)
    monkeypatch.setattr(proc, 'children_snapshot', snapshot)
    monkeypatch.setattr(proc, 'identity', identity)
    monkeypatch.setattr(heavy_watchdog, 'STOP_WAIT_SECONDS', .3)
    ok, survivors = heavy_watchdog.cleanup_group(tree, child, .1)
    assert stranger.poll() is None and stranger.pid not in {item['pid'] for item in tree.signalled}
    assert not ok and survivors == [stranger.pid]
    held = suite.left_running(tree, child, 'e' * 32)
    if case == 'reused': assert held is None, 'a reused PID holds nothing'
    else: assert held['processes'] == [{'pid': stranger.pid, 'birth': proc.birth_token(real.start)}]


def test_no_process_is_left_out_of_a_long_hold(monkeypatch, stranger):
    suite = load_suite('survivor_suite_long')
    child = subprocess.Popen([sys.executable, '-c', 'pass'], start_new_session=True, env=SMALL_ENV)
    child.wait(timeout=20)
    tree, real = suite.SuiteTree(None, 'c' * 32, False), proc.identity(stranger.pid)
    pids = [*range(2**31 - 1002, 2**31 - 2), stranger.pid]
    for pid in pids: tree.known[pid, real.start] = proc.ProcIdentity(pid, 1, pid, real.uid, real.ruid, real.start)
    monkeypatch.setattr(heavy_queue, 'process_identity_status', lambda pid, start: 'live')
    held = suite.left_running(tree, child, 'c' * 32)
    assert [entry['pid'] for entry in held['processes']] == pids
    line = heavy_queue.held_line(0, held, 'command')
    assert f'({len(pids)} in all)' in line and line.endswith(' --ignore-pids ' + ','.join(map(str, sorted(pids))))


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_long_command_hold_recovery(monkeypatch, tmp_path, manual, legacy):
    import heavy_lane
    from types import SimpleNamespace

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GOLEMS_HEAVY_WORKER", "worker")
    monkeypatch.setattr(heavy_watchdog, "lane_host", lambda: "m1")
    slot = heavy_lane.LaneSlot("lane", ["printf", "λ\\\n" * 1500], lambda _: None)
    slot.pid_start = proc.start_token(os.getpid())
    slot.plan = SimpleNamespace(run=120, whole_mac=False)
    path = tmp_path / ".m1-heavy.lock"
    assert slot.take(path)
    slot.keep(dict(suite_id="c" * 32, processes=[dict(pid=321, birth=slot.pid_start)]))
    slot.release()
    file = path / "owner"
    with file.open() as stream:
        record = heavy_lane.read_owner(stream)
    assert record["pid_start"] == slot.pid_start and record["token"] == slot.token
    assert record["run_seconds"] == "120" and record["cmd"].startswith("printf")
    if legacy:
        file.write_text(file.read_text().replace("cmd=", "cmd=" + "x" * 5120))
    else:
        assert len(file.read_bytes()) <= 4096
    states = {os.getpid(): "live", 321: "live"}
    monkeypatch.setattr(heavy_queue, "process_identity_status", lambda pid, start: states[pid])
    monkeypatch.setattr(heavy_queue, "related_processes", lambda held, ignore=(): {})

    def release():
        if manual:
            return heavy_lane.release_dead(path.name, slot.notice) == 0
        return slot.clear_held(path)

    assert not release() and path.exists()
    states[os.getpid()] = "gone"
    assert "321 (live)" in heavy_lane.holder_status(path)
    assert not release() and path.exists()
    states[321] = "gone"
    if legacy:
        original = file.read_bytes()
        for damaged in (original + b"extra=x\n", original.rstrip(), original + b"token=other\n",
                        original.replace(b"run_seconds=", b"run_seconds=" + b"0" * 4096)):
            file.write_bytes(damaged)
            assert not release() and file.read_bytes() == damaged
        file.write_bytes(original)
    assert release() and not path.exists()


def test_escaped_owner_size_reserves_identity():
    import heavy_lane
    import io

    out = io.StringIO()
    record = dict(lane="λ" * 800, worker="\n" * 1000, cmd="\\" * 1000, pid=42, token="a" * 32)
    heavy_lane.write_owner(out, record)
    assert len(out.getvalue().encode()) <= 4096
    out.seek(0)
    parsed = heavy_lane.read_owner(out)
    assert parsed["token"] == record["token"] and parsed["pid"] == "42"


def test_a_failed_write_leaves_the_old_hold(monkeypatch, tmp_path):
    first, path = dict(suite_id='1' * 32, leader=None, processes=[]), tmp_path / 'held'
    heavy_queue.write_held(None, path, first)
    write = os.write
    monkeypatch.setattr(heavy_queue.os, 'write', lambda fd, data: write(fd, data[:20]))
    with pytest.raises(OSError): heavy_queue.write_held(None, path, dict(first, suite_id='2' * 32))
    assert heavy_queue.read_held(None, path) == first and os.listdir(tmp_path) == ['held']


def test_stop_still_reaches_known_members_without_a_process_list(monkeypatch, stranger):
    suite = load_suite('survivor_suite_blind')
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True, env=SMALL_ENV)
    tree = suite.SuiteTree(proc.identity(child.pid), 'f' * 32, False)
    member = proc.identity(stranger.pid)
    tree.known[member.pid, member.start] = member
    def unavailable(): raise proc.ProcIdentityUnavailable('injected')
    monkeypatch.setattr(proc, 'children_snapshot', unavailable)
    monkeypatch.setattr(heavy_watchdog, 'STOP_WAIT_SECONDS', .3)
    ok, _ = heavy_watchdog.cleanup_group(tree, child, .1)
    assert not ok and stranger.wait(timeout=EVENT_TIMEOUT) == -signal.SIGTERM
    assert suite.left_running(tree, child, 'f' * 32) is not None, 'nobody could look, so the next waiter must'


UNTIL_END = ('import time; from pathlib import Path; (Path.home()/"running").touch(); began=time.monotonic()\n'
             'while not (Path.home()/"end").exists() and time.monotonic() < 60 + began: time.sleep(.02)')


def test_two_locks_in_one_directory_keep_their_own_holds(tmp_path):
    """Same stem, other suffix: the clean end of one lock's job must not take away the other lock's hold."""
    tool, locks = Tool(tmp_path, 'flock'), tmp_path / 'locks'
    try:
        tool.env['GOLEMS_HEAVY_LOCK'] = str(locks / 'build.other')
        other = tool.start(UNTIL_END)
        tool.wait_for('running', other)
        tool.env['GOLEMS_HEAVY_LOCK'] = str(locks / 'build.lock')
        first = tool.start(job(), prelude=CANNOT_SIGNAL)
        tool.wait_for('scanned', first)
        first.terminate()
        status, error = tool.finish(first)
        assert status == 143 and 'HELD' in error, error
        (tmp_path / 'end').touch()
        assert tool.finish(other)[0] == 0
        tool.next_job_waits_for(tool.detached())
    finally: tool.close()


@pytest.mark.parametrize('name', ['build.held', 'build.first'])
def test_a_lock_named_like_a_note_is_refused(tmp_path, name):
    """Its slot lock would be `build.slot0.held`: the note of a lock named `build`, and once the note of its own slot."""
    tool = Tool(tmp_path, 'flock')
    tool.env['GOLEMS_HEAVY_LOCK'] = str(tmp_path / name)
    try:
        status, error = tool.finish(tool.start('from pathlib import Path; (Path.home()/"ran").touch()'))
        assert status == 75 and 'GOLEMS_HEAVY_LOCK may not contain .held or .first' in error, error
        assert not (tmp_path / 'ran').exists()
    finally: tool.close()


UNREADABLE = '''
import errno, os
real_open = os.open
def unreadable(path, *args, **kw):
    if str(path).endswith('held'): raise OSError(errno.EIO, 'injected')
    return real_open(path, *args, **kw)
os.open = unreadable
'''


def test_a_hold_that_cannot_be_read_now_keeps_the_slot(tool, stranger):
    note = tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}])
    status, waited = tool.finish(tool.start('pass', prelude=UNREADABLE, wait=tool.refused_wait()))
    assert status == 75 and 'the hold cannot be read now (EIO); the next look tries again' in waited, waited
    assert note.exists()
    status, waited = tool.finish(tool.start('pass', wait=tool.refused_wait()))
    assert status == 75 and f'{stranger.pid} (live)' in waited, waited


def test_lane_refusal_needs_only_one_slot_report(tmp_path):
    tool = Tool(tmp_path, 'lane')
    tool.hold([]).write_text('{')
    try:
        status, waited = tool.finish(tool.start('pass', wait=tool.refused_wait(), prelude='''
import heavy_lane
original_status = heavy_lane.holder_status
def repeated(path):
    raise AssertionError("lane repeated its slot report")
def once(path):
    heavy_lane.holder_status = repeated
    return original_status(path)
heavy_lane.holder_status = once
'''))
        assert status == 75 and 'the hold is damaged' in waited, waited
    finally:
        tool.close()


def test_a_damaged_hold_keeps_the_slot_until_it_is_released(tool):
    note = tool.hold([])
    note.write_text('{"processes": ')
    status, waited = tool.finish(tool.start('pass', wait=tool.refused_wait()))
    assert status == 75 and 'the hold is damaged. Once its job is gone, give the slot up: ' in waited, waited
    assert note.exists()
    if tool.path == 'lane': released = tool.release()
    else:
        command = re.search(r'give the slot up: (.+)$', next(line for line in waited.splitlines() if 'WAIT' in line))[1]
        fresh_shell = {'HOME': str(tool.home), 'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'}
        released = subprocess.run(command, shell=True, cwd='/', env=fresh_shell, capture_output=True, text=True, timeout=20)
    assert released.returncode == 0, released.stderr
    status, waited = tool.finish(tool.start('pass'))
    assert status == 0 and 'WAIT' not in waited, waited


def record_unsaved(nth):
    """From the nth file this wrapper opens in the run records' directory on, the disk is full."""
    return f'''
import errno, os
real_open, opened = os.open, []
def full(path, *args, **kw):
    if '/runs/' in str(path):
        opened.append(path)
        if len(opened) >= {nth}: raise OSError(errno.ENOSPC, 'injected')
    return real_open(path, *args, **kw)
os.open = full
'''


@pytest.mark.parametrize('nth', [1, 2], ids=['before-the-leader', 'with-the-leader'])
def test_a_heavy_run_job_does_not_start_without_its_run_record(tmp_path, nth):
    """Only that record lets `--release-dead` free a lane slot that a job left dead."""
    tool = Tool(tmp_path, 'lane')
    try:
        status, error = tool.finish(tool.start('from pathlib import Path; (Path.home()/"ran").touch()',
                                               prelude=record_unsaved(nth)))
        assert status == 75 and 'REFUSED START: the run record could not be saved: OSError(ENOSPC)' in error, error
        assert 'SUITE START' not in error, error
        assert not (tmp_path / 'ran').exists() and not (tmp_path / '.m1-heavy.lock').exists()
        assert not list((tmp_path / '.local/state/golems/runs').glob('*.json'))
        status, waited = tool.finish(tool.start('pass'))
        assert status == 0 and 'WAIT' not in waited, waited
    finally: tool.close()


def test_an_unreadable_process_holds_only_by_its_session_or_group(monkeypatch):
    """In the last look, a listed process that cannot be described is the job's only by its session or group."""
    source = 'import os,sys,time; os.setpgid(0,0); print(os.getpid(),flush=True); time.sleep(60)'
    leader = subprocess.Popen([sys.executable, '-c', f'import subprocess,sys; subprocess.Popen([sys.executable,"-c",{source!r}])'],
                              start_new_session=True, stdout=subprocess.PIPE, text=True, env=SMALL_ENV)
    member = int(leader.stdout.readline())
    birth = proc.start_token(member)
    try:
        leader.wait(timeout=10)
        held, hint = dict(suite_id='d' * 32, leader=[leader.pid, 'v2:darwin:1.000000'], processes=[]), {}
        look, getsid = proc.children_snapshot, os.getsid
        def unreadable():
            rows = look()
            rows.pop(member, None)
            rows.unavailable[member] = proc.ProcIdentityUnavailable('injected', **hint)
            return rows
        monkeypatch.setattr(proc, 'children_snapshot', unreadable)
        assert heavy_queue.still_running(held, 'release').startswith(f'pid {member} (unverified). '), 'its session'
        def unknown(pid):
            if pid == member: raise PermissionError(1, 'injected')
            return getsid(pid)
        monkeypatch.setattr(heavy_queue.os, 'getsid', unknown)
        assert heavy_queue.still_running(held, 'release') == '', 'neither its session nor its group can be read'
        hint['pgid'] = leader.pid
        assert heavy_queue.still_running(held, 'release').startswith(f'pid {member} (unverified). '), 'its group'
    finally:
        monkeypatch.undo()
        if proc.start_token(member) == birth: os.kill(member, signal.SIGKILL)
        leader.stdout.close()


# No note of this job can be written, and an older job's start note cannot be removed.
NO_ROOM_FOR_NOTES = CANNOT_SIGNAL + '''
import errno, os
real_open, real_unlink = os.open, os.unlink
def no_room(path, *args, **kw):
    if str(path).endswith('.new'): raise OSError(errno.ENOSPC, 'injected')
    return real_open(path, *args, **kw)
def stuck(path, *args, **kw):
    if str(path).endswith('.first'): raise PermissionError(1, 'injected')
    return real_unlink(path, *args, **kw)
os.open, os.unlink = no_room, stuck
'''


def test_an_earlier_jobs_start_note_never_becomes_the_hold(tmp_path, stranger):
    tool = Tool(tmp_path, 'flock')
    try:
        note = tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}])
        note.rename(note.with_suffix('.first'))  # Left by an earlier job, and it names a process of somebody else.
        first = tool.start(job(marked=False), prelude=NO_ROOM_FOR_NOTES)
        tool.wait_for('scanned', first)
        first.terminate()
        status, error = tool.finish(first)
        assert status == 143 and 'HOLD NOT WRITTEN' in error and 'first note of the job not written' in error, error
        status, waited = tool.finish(tool.start('pass'))
        assert status == 0 and str(stranger.pid) not in waited, waited
    finally: tool.close()
