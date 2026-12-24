"""A heavy slot is not handed on while the stopped job still runs. Real tool, real small processes, synthetic HOME."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', ROOT / 'scripts/hooks'))
sys.path.insert(0, str(HOOKS))
import proc_identity as proc
import heavy_queue
import heavy_watchdog

DETACHED = ('import os,signal,time; from pathlib import Path; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'new = Path.home()/"detached.new"; new.write_text(str(os.getpid())); new.rename(Path.home()/"detached"); '
            'time.sleep(40)')
# The job: a child in a session of its own that ignores the first stop signal, then the job's own ending.
JOB = f'''import subprocess,sys,time
from pathlib import Path
subprocess.Popen([sys.executable,'-c',{DETACHED!r}],start_new_session=True,stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
while not (Path.home()/'detached').exists(): time.sleep(.01)
'''
NEXT = '''import os
from pathlib import Path
try: os.kill(int((Path.home()/'detached').read_text()),0); state='alive'
except ProcessLookupError: state='gone'
(Path.home()/'next').write_text(state)
'''
# Stand-ins inside the first wrapper only.
LOSE_SUPERVISION = '''
import pathlib, proc_identity
look, seen = proc_identity.children_snapshot, []
def lost():
    if (pathlib.Path.home()/'detached').exists(): seen.append(1)
    if len(seen) == 5: raise proc_identity.ProcIdentityUnavailable('injected')
    return look()
proc_identity.children_snapshot = lost
'''
CANNOT_SIGNAL = '''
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
CLEANUP_BREAKS = '''
import heavy_watchdog
def broken(*args): raise RuntimeError('injected')
heavy_watchdog.cleanup_group = broken
'''


class Tool:
    def __init__(self, home, path):
        self.home, self.path, self.started = home, path, []
        self.env = {'PATH': os.defpath, 'HOME': str(home), 'LANG': 'C', 'GOLEMS_HEAVY_SUITE_SLOTS': '1',
                    'PYTHONDONTWRITEBYTECODE': '1'}

    def command(self, prelude=''):
        lane = ['--lane-slots'] if self.path == 'lane' else []
        return [sys.executable, '-c', f'import sys,runpy; sys.path.insert(0,{str(HOOKS)!r})\n{prelude}\n'
                'import heavy_watchdog; heavy_watchdog.lane_host=lambda: "m1"\n'
                f'runpy.run_path({str(HOOKS / "heavy-suite.py")!r},run_name="__main__")', *lane]

    def start(self, source, prelude='', limit='8', timeout='30', wait='25'):
        limits = ['--limit-gb', limit] if self.path == 'lane' else []
        child = subprocess.Popen([*self.command(prelude), *limits, '--lane', 'fixture', '--min-free-gb', '0', '--max-load',
            '99999', '--poll-seconds', '.02', '--max-wait-seconds', wait, '--timeout-seconds', timeout,
            '--kill-grace-seconds', '.1', '--', sys.executable, '-c', source],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.started.append(child)
        return child

    def release(self, *ignore):
        slot = '.m1-heavy.lock' if self.path == 'lane' else '0'
        extra = ['--ignore-pids', ','.join(map(str, ignore))] if ignore else []
        return subprocess.run([*self.command(), '--release-dead', slot, *extra], env=self.env, capture_output=True,
                              text=True, timeout=20)

    def wait_for(self, name, child):
        deadline = time.monotonic() + 20
        while not (self.home / name).exists():
            assert child.poll() is None, child.communicate()[1]
            assert time.monotonic() < deadline, name
            time.sleep(.01)

    def detached(self):
        return int((self.home / 'detached').read_text())

    def hold(self, processes):
        """A slot as a job that was not fully gone left it: its wrapper is dead, `processes` are recorded."""
        gone = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
        birth = proc.start_token(gone.pid)
        gone.kill(); gone.wait()
        held = dict(suite_id='a' * 32, leader=[gone.pid, birth], processes=processes)
        if self.path == 'lane':
            slot = self.home / '.m1-heavy.lock'
            slot.mkdir()
            (slot / 'owner').write_text(f'lane=old\nstart=2026-01-01T00:00:00+00:00\npid={gone.pid}\ntoken={"b" * 32}\n'
                                        f'pid_start={birth}\n')
            (slot / 'held').write_text(json.dumps(held))
            (slot / 'held.new').write_text('{')  # A wrapper killed in the middle of an earlier write.
        else:
            slot = self.home / '.local/state/golems/heavy-suite.slot0.lock'
            slot.parent.mkdir(parents=True)
            slot.write_text(json.dumps(dict(held, pid=gone.pid, pid_start=birth, slot=0, state='held')))


@pytest.fixture(params=['lane', 'flock'])
def tool(request, tmp_path):
    tool = Tool(tmp_path, request.param)
    yield tool
    for child in tool.started:
        if child.poll() is None: child.kill()
        child.communicate(timeout=10)
    if (tmp_path / 'detached').exists():
        # Only the child this test's own job started: same number and same program marker in its environment.
        pid = tool.detached()
        row = proc.identity(pid)
        if row is not None and proc.has_env(pid, b'HOME', str(tmp_path).encode()) is True and proc.same_process(row):
            os.kill(pid, signal.SIGKILL)


@pytest.fixture
def stranger():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    yield child
    child.kill(); child.wait()


ENDINGS = {'exit': ('time.sleep(.5)', {}, 0), 'cancel': ('time.sleep(40)', {}, 143), 'timeout': ('time.sleep(40)', {'timeout': '1.5'}, 124),
           'supervision': ('time.sleep(40)', {'prelude': LOSE_SUPERVISION}, 70),
           'memory': ('block=bytearray(260*1024*1024); time.sleep(40)', {'limit': '.2'}, 126)}


@pytest.mark.parametrize('ending', list(ENDINGS))
def test_next_job_starts_after_the_detached_child_is_stopped(tool, ending):
    source, options, status = ENDINGS[ending]
    if ending == 'memory' and tool.path == 'flock': pytest.skip('no memory limit on this path')
    first = tool.start(JOB + source, **options)
    tool.wait_for('detached', first)
    following = tool.start(NEXT)
    if ending == 'cancel':
        time.sleep(.3)  # Let one scan see the child: only a known process is the job's own.
        first.terminate()
    _, error = first.communicate(timeout=25)
    assert first.returncode == status, error
    _, waited = following.communicate(timeout=25)
    assert following.returncode == 0, waited
    assert (tool.home / 'next').read_text() == 'gone', error
    assert 'HELD' not in error, 'everything was stopped, so nothing holds the slot'


def test_slot_waits_for_a_process_that_cannot_be_stopped(tool):
    first = tool.start(JOB + 'time.sleep(40)', prelude=CANNOT_SIGNAL)
    tool.wait_for('detached', first)
    time.sleep(.3)
    first.terminate()
    _, error = first.communicate(timeout=25)
    pid = tool.detached()
    assert first.returncode == 143, error
    line, = (line for line in error.splitlines() if 'HELD' in line)
    assert f'pids={pid}:' in line and f'--ignore-pids {pid}' in line and '--release-dead' in line
    if tool.path == 'lane': assert 'HELD' in (tool.home / '.m1-heavy.log').read_text()
    refused = tool.start(NEXT, wait='.3')
    _, waited = refused.communicate(timeout=25)
    assert refused.returncode == 75 and f'{pid} (live)' in waited, waited
    following = tool.start(NEXT)
    time.sleep(.5)
    assert following.poll() is None and not (tool.home / 'next').exists()
    os.kill(pid, signal.SIGKILL)
    _, waited = following.communicate(timeout=25)
    assert following.returncode == 0 and (tool.home / 'next').read_text() == 'gone', waited


def test_slot_waits_for_a_child_no_scan_ever_saw(tool):
    """It carries the job's marker, so it holds the slot. It was never seen as a member, so nobody signals it."""
    first = tool.start('import time; from pathlib import Path\nwhile not (Path.home()/"end").exists(): time.sleep(.02)')
    receipts = tool.home / '.local/state/golems/runs'
    deadline = time.monotonic() + 20
    while not (found := [path for path in receipts.glob('*.json') if json.loads(path.read_text())['leader_pid']]):
        assert first.poll() is None and time.monotonic() < deadline
        time.sleep(.01)
    unseen = subprocess.Popen([sys.executable, '-c', 'import time; print(1,flush=True); time.sleep(60)'], start_new_session=True,
                              stdout=subprocess.PIPE, env={**tool.env, 'GOLEMS_HEAVY_SUITE_ID': found[0].stem})
    try:
        unseen.stdout.readline()
        (tool.home / 'end').touch()
        _, error = first.communicate(timeout=25)
        assert first.returncode == 70 and f'pids={unseen.pid}:' in error, error
        following = tool.start('pass')
        time.sleep(.5)
        assert following.poll() is None and unseen.poll() is None
    finally:
        unseen.kill(); unseen.communicate()
    _, waited = following.communicate(timeout=25)
    assert following.returncode == 0, waited


def test_slot_stays_held_when_the_cleanup_itself_breaks(tmp_path):
    tool = Tool(tmp_path, 'lane')
    first = tool.start('import time; from pathlib import Path; (Path.home()/"up").touch()\n'
                       'while not (Path.home()/"end").exists(): time.sleep(.02)\n'
                       '(Path.home()/"ended").touch()', prelude=CLEANUP_BREAKS)
    tool.wait_for('up', first)
    first.terminate()
    first.wait(timeout=25)  # Not communicate: the job still runs and has the same stderr.
    following = tool.start('from pathlib import Path; raise SystemExit(0 if (Path.home()/"ended").exists() else 9)')
    time.sleep(.5)
    early = following.poll()
    (tmp_path / 'end').touch()
    _, waited = following.communicate(timeout=25)
    assert early is None and following.returncode == 0, waited


def test_lost_supervision_with_nothing_left_frees_the_slot(tool):
    first = tool.start('import time; from pathlib import Path; (Path.home()/"detached").write_text("0"); time.sleep(40)',
                       prelude=LOSE_SUPERVISION)
    _, error = first.communicate(timeout=25)
    (tool.home / 'detached').unlink()
    assert first.returncode == 70 and 'HELD' not in error, error
    assert not (tool.home / '.m1-heavy.lock').exists()


def test_waiter_clears_a_stale_or_unusable_hold(tool, stranger):
    past = proc.birth_token((proc.identity(stranger.pid).start[0], 1))
    tool.hold([{'pid': 2**31 - 2, 'birth': past}, {'pid': stranger.pid, 'birth': past}, {'pid': 'x'}, {'pid': -1}, 7, None,
               {'birth': past}])
    following = tool.start('pass', wait='5')
    _, waited = following.communicate(timeout=25)
    assert following.returncode == 0, waited
    assert stranger.poll() is None


def test_release_command_gives_up_a_wrong_hold(tool, stranger):
    """An entry that names a live process of somebody else never clears by itself."""
    tool.hold([{'pid': stranger.pid, 'birth': proc.start_token(stranger.pid)}, {'pid': os.getpid(), 'birth': None}])
    blocked = tool.start('pass', wait='.3')
    _, waited = blocked.communicate(timeout=25)
    assert blocked.returncode == 75 and f'{stranger.pid} (live)' in waited and f'{os.getpid()} (unverified)' in waited
    for ignore in ((), (stranger.pid,), (os.getpid(),)):
        refused = tool.release(*ignore)
        assert refused.returncode == 75 and '--ignore-pids' in refused.stderr, refused.stderr
    released = tool.release(stranger.pid, os.getpid())
    assert released.returncode == 0, released.stderr
    assert tool.release(stranger.pid).returncode == 75, 'nothing is held any more'
    following = tool.start('pass', wait='5')
    assert following.wait(timeout=25) == 0
    assert stranger.poll() is None
    if tool.path == 'lane':
        assert f'ignored pids: {",".join(map(str, sorted((stranger.pid, os.getpid()))))}' in (tool.home / '.m1-heavy.log').read_text()


def test_unrecorded_processes_of_the_job_hold_the_slot():
    """The recorded ones can start another before they go: its session or its marker still names the job."""
    suite_id = uuid.uuid4().hex
    source = 'import os,sys,time; os.setpgid(0,0); print(os.getpid(),flush=True); time.sleep(60)'
    leader = subprocess.Popen([sys.executable, '-c', f'import subprocess,sys; subprocess.Popen([sys.executable,"-c",{source!r}])'],
                              start_new_session=True, stdout=subprocess.PIPE, text=True)
    member = int(leader.stdout.readline())
    birth = proc.start_token(member)
    marked = subprocess.Popen([sys.executable, '-c', 'import time; print(1,flush=True); time.sleep(60)'], start_new_session=True,
                              stdout=subprocess.PIPE, env={**os.environ, 'GOLEMS_HEAVY_SUITE_ID': suite_id})
    marked.stdout.readline()
    try:
        leader.wait(timeout=10)
        session = dict(suite_id='d' * 32, leader=[leader.pid, 'v2:darwin:1.000000'], processes=[])
        assert heavy_queue.still_running(session) == f'pid {member} (live)'
        assert heavy_queue.still_running(dict(session, leader=None)) == ''
        reused = dict(session, leader=[marked.pid, 'v2:darwin:1.000000'])
        assert heavy_queue.still_running(reused) == '', 'the leader number belongs to another process by now'
        assert heavy_queue.still_running(dict(session, leader=None, suite_id=suite_id)) == f'pid {marked.pid} (live)'
    finally:
        marked.kill(); marked.communicate()
        if proc.start_token(member) == birth: os.kill(member, signal.SIGKILL)
        leader.stdout.close()


@pytest.mark.parametrize('case', ['reused', 'changed-user', 'unreadable'])
def test_only_a_verified_process_is_signalled(monkeypatch, stranger, case):
    """The scan names the stranger's PID as a member. Right before the signal, its identity says otherwise."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('survivor_suite', HOOKS / 'heavy-suite.py')
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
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


def test_stop_still_reaches_known_members_without_a_process_list(monkeypatch, stranger):
    import importlib.util
    spec = importlib.util.spec_from_file_location('survivor_suite_blind', HOOKS / 'heavy-suite.py')
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    tree = suite.SuiteTree(proc.identity(child.pid), 'f' * 32, False)
    member = proc.identity(stranger.pid)
    tree.known[member.pid, member.start] = member
    def unavailable(): raise proc.ProcIdentityUnavailable('injected')
    monkeypatch.setattr(proc, 'children_snapshot', unavailable)
    monkeypatch.setattr(heavy_watchdog, 'STOP_WAIT_SECONDS', .3)
    ok, _ = heavy_watchdog.cleanup_group(tree, child, .1)
    assert not ok and stranger.wait(timeout=5) == -signal.SIGTERM
    assert suite.left_running(tree, child, 'f' * 32) is not None, 'nobody could look, so the next waiter must'
