"""Owned synthetic processes only; native observations never parse ps text."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import uuid

import pytest
from test_heavy_suite_lock import SCRIPT, env, load_module, wait_for

sys.path.insert(0, str(SCRIPT.parent))
import proc_identity as proc


@pytest.fixture(autouse=True)
def isolated_resources(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith('GOLEMS_HEAVY_'): monkeypatch.delenv(key)
    for key, value in env(tmp_path).items():
        if key == 'HOME' or key.startswith('GOLEMS_HEAVY_'): monkeypatch.setenv(key, value)


@pytest.fixture
def tree(tmp_path):
    marker = uuid.uuid4().hex
    children = []
    def spawn(code, environment=None):
        p = subprocess.Popen([sys.executable, '-c', code, '', '\udcff\u2028\u2029'], env={**env(tmp_path), 'LIFECYCLE_FIXTURE_ID': marker, 'ODD': 'a\udcff\u2028\u2029', **(environment or {})}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children.append((p, proc.identity(p.pid)))
        return p
    control = spawn('import time; time.sleep(60)', {'LIFECYCLE_FIXTURE_ID': uuid.uuid4().hex})
    yield tmp_path, marker, spawn
    assert control.poll() is None, 'unrelated control was signalled'
    for pid in proc.list_pids():
        try: snapshot = proc.identity(pid)
        except proc.ProcIdentityUnavailable: continue
        if snapshot is not None and snapshot.uid == os.geteuid():
            try:
                if proc.has_env(pid, b'LIFECYCLE_FIXTURE_ID', marker.encode()) is True: children.append((None, snapshot))
            except proc.ProcIdentityUnavailable: pass
    for p, snapshot in children:
        if snapshot is not None and proc.same_process(snapshot):
            with proc.pinned_process(snapshot) as fd:
                if fd is None: os.kill(snapshot.pid, signal.SIGKILL)
                else: signal.pidfd_send_signal(fd, signal.SIGKILL)
        if p is not None: p.wait(timeout=5)


def survivors(marker):
    result = []
    for pid in proc.list_pids():
        try: snapshot = proc.identity(pid)
        except proc.ProcIdentityUnavailable: continue
        if snapshot is not None and snapshot.uid == os.geteuid():
            try:
                if proc.has_env(pid, b'LIFECYCLE_FIXTURE_ID', marker.encode()) is True: result.append(pid)
            except proc.ProcIdentityUnavailable: pass
    return result


@pytest.mark.skipif(sys.platform != 'darwin' or not Path('/usr/bin/top').stat().st_mode & 0o4000,
                    reason='Darwin setuid child fixture')
@pytest.mark.parametrize('cancel', [False, True], ids=['timeout', 'cancel'])
def test_setuid_group_child_is_cleaned_without_false_ok(tree, cancel):
    home, marker, _ = tree
    ready = home / 'setuid.pid'
    code = ("import subprocess; from pathlib import Path; "
            "p=subprocess.Popen(['/usr/bin/top','-l','6','-s','1','-n','1'], "
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            f"new=Path({str(ready)!r}+'.new'); new.write_text(str(p.pid)); new.rename({str(ready)!r}); p.wait()")
    wrapper = subprocess.Popen([sys.executable, str(SCRIPT), '--timeout-seconds',
        '8' if cancel else '1', '--kill-grace-seconds', '.1', '--', sys.executable, '-c', code],
        env={**env(home), 'LIFECYCLE_FIXTURE_ID': marker}, stderr=subprocess.PIPE, text=True)
    top_pid = group = None
    def member_alive():
        try: return os.getpgid(top_pid) == group
        except ProcessLookupError: return False
    try:
        wait_for(ready)
        top_pid = int(ready.read_text())
        group = os.getpgid(top_pid)
        time.sleep(.2)
        try: observed = proc.identity(top_pid)
        except proc.ProcIdentityUnavailable as error:
            assert error.reason == 'permission' and error.ruid == os.getuid()
        else:
            assert observed is not None and observed.uid == 0 and observed.ruid == os.getuid()
        if cancel: wrapper.send_signal(signal.SIGTERM)
        _, err = wrapper.communicate(timeout=10)
        assert wrapper.returncode == (143 if cancel else 124), err
        deadline = time.monotonic() + .5
        while member_alive() and time.monotonic() < deadline: time.sleep(.01)
        assert not member_alive(), err
    finally:
        if wrapper.poll() is None: wrapper.terminate()
        wrapper.communicate(timeout=10)
        # The red fixture may survive the old wrapper; let its bounded six samples end.
        # Never signal a protected PID whose incarnation cannot be inspected.
        if top_pid is not None:
            deadline = time.monotonic() + 8
            while member_alive() and time.monotonic() < deadline: time.sleep(.02)
            assert not member_alive(), 'bounded fixture did not exit'


@pytest.mark.parametrize('mode', ['ordinary', 'force', 'held', 'expiry', 'setup', 'invalid', 'nested'])
@pytest.mark.parametrize('busy', [False, True])
def test_hard_deadline_cleans_tree(tree, mode, busy):
    home, marker, _ = tree
    e = {**env(home), 'LIFECYCLE_FIXTURE_ID': marker, 'ODD': '\udcff\u2028\u2029'}
    if mode == 'force': e['GOLEMS_HEAVY_FORCE'] = '1'
    if mode == 'held': e['GOLEMS_HEAVY_SUITE_HELD'] = 'fixture'
    if mode == 'invalid': e['GOLEMS_HEAVY_MAX_LOAD'] = 'nan'
    holder = (home / 'base.slot0.lock').open('w')
    if mode == 'expiry':
        fcntl.flock(holder, fcntl.LOCK_EX); e.update(GOLEMS_HEAVY_LOCK=str(home / 'base.lock'), GOLEMS_HEAVY_MAX_WAIT_SECONDS='0')
    if mode == 'setup': e['GOLEMS_HEAVY_LOCK'] = str(home / 'base.slot0.lock' / 'bad')
    leaf = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)"
    code = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{leaf!r},'', {('a' + chr(0xdcff) + chr(0x2028) + chr(0x2029))!r}],start_new_session=True);\nwhile True: " + ('sum(range(1000))' if busy else 'time.sleep(.01)')
    command = [sys.executable, '-c', code]
    if mode == 'nested': command = [sys.executable, str(SCRIPT), '--', *command]
    try:
        r = subprocess.run([sys.executable, str(SCRIPT), '--timeout-seconds', '.5', '--kill-grace-seconds', '.1', '--', *command], env=e, capture_output=True, text=True, timeout=10)
        if mode not in ('ordinary', 'nested'):
            assert r.returncode == 75, r.stderr
            assert 'SUITE START' not in r.stderr
            assert not survivors(marker)
            assert not list((home / '.local/state/golems/runs').glob('*.cleanup.json'))
            return
        assert r.returncode == 124, r.stderr
        lines = [line for line in r.stderr.split('\n') if 'TIMEOUT' in line]
        assert len(lines) == 1 and lines[0].startswith('heavy-suite: TIMEOUT after 0.5s; terminating suite process tree (suite_id=')
        assert not survivors(marker)
        receipt = json.loads(next((home / '.local/state/golems/runs').glob('*.cleanup.json')).read_text())
        assert receipt['cleanup'] == 'ok' and not receipt['survivors'] and not receipt['incomplete']
        assert receipt['members_seen'] and receipt['signalled']
    finally: holder.close()


@pytest.mark.parametrize('signum', [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, None])
def test_reparented_child_and_cancellation(tree, signum):
    home, marker, spawn = tree
    ready = home / 'ready'
    leaf = f"import signal,time; from pathlib import Path; signal.signal(signal.SIGTERM,signal.SIG_IGN); Path({str(ready)!r}).touch(); time.sleep(60)"
    code = f"import subprocess,sys,time,signal; from pathlib import Path; subprocess.Popen([sys.executable,'-c',{leaf!r}],start_new_session=True);\nwhile not Path({str(ready)!r}).exists(): time.sleep(.01)\n" + ("time.sleep(.1)" if signum is None else "signal.signal(signal.SIGTERM,lambda *a:sys.exit(0)); time.sleep(60)")
    wrapper = subprocess.Popen([sys.executable, str(SCRIPT), '--kill-grace-seconds', '.1', '--', sys.executable, '-c', code], env={**env(home), 'LIFECYCLE_FIXTURE_ID': marker}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        wait_for(ready)
        if signum is not None: wrapper.send_signal(signum)
        _, err = wrapper.communicate(timeout=10)
        assert wrapper.returncode == (0 if signum is None else 128 + signum), err
        assert not survivors(marker)
    finally:
        if wrapper.poll() is None: wrapper.kill()
        wrapper.communicate(timeout=5)


@pytest.mark.parametrize('flag', ['timeout-seconds', 'kill-grace-seconds'])
@pytest.mark.parametrize('value', ['nan', 'inf', '-1', 'nonsense'])
@pytest.mark.parametrize('mode', ['force', 'held'])
def test_invalid_controls_never_launch(tmp_path, flag, value, mode):
    e = {**env(tmp_path), 'GOLEMS_HEAVY_' + ('FORCE' if mode == 'force' else 'SUITE_HELD'): '1'}
    r = subprocess.run([sys.executable, str(SCRIPT), f'--{flag}={value}', '--', sys.executable, '-c', 'raise SystemExit(99)'], env=e, capture_output=True, text=True, timeout=5)
    assert r.returncode == 2 and f'invalid {flag}; expected a finite number' in r.stderr


@pytest.mark.parametrize('status', [0, 7, 75, 124])
def test_completed_status_beats_late_bookkeeping(monkeypatch, tmp_path, capsys, status):
    m = load_module(); monkeypatch.setenv('HOME', str(tmp_path))
    old = m.save_run
    def slow(path, record):
        old(path, record)
        if record.get('leader_pid'): time.sleep(.15)
    monkeypatch.setattr(m, 'save_run', slow)
    # A command's own 75 is a failure: from here 75 means that it never started.
    expected = 1 if status == 75 else status
    assert m.main(['--timeout-seconds', '.1', '--', sys.executable, '-c', f'raise SystemExit({status})']) == expected
    assert ('the command itself exited 75; reported as 1' in capsys.readouterr().err) == (status == 75)


@pytest.mark.parametrize('signum', [signal.SIGINT, signal.SIGTERM])
def test_cancellation_during_final_notice(monkeypatch, tmp_path, signum):
    m = load_module(); monkeypatch.setenv('HOME', str(tmp_path))
    assert hasattr(m, 'SuiteTree')
    original = m.notice
    def notice(message):
        if 'SUITE DONE' in message: os.kill(os.getpid(), signum)
        original(message)
    monkeypatch.setattr(m, 'notice', notice)
    assert m.main(['--', sys.executable, '-c', 'pass']) == 128 + signum


@pytest.mark.parametrize('reload_dependency', [False, True], ids=['cached', 'reloaded'])
@pytest.mark.parametrize('case', ['reused-group', 'old-marker', 'same-birth-marker', 'foreign', 'hidden'])
def test_identity_authority_is_not_numeric_or_env_only(monkeypatch, case, reload_dependency):
    if reload_dependency:
        spec = importlib.util.spec_from_file_location('proc_identity', SCRIPT.with_name('proc_identity.py'))
        replacement = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, replacement)
        spec.loader.exec_module(replacement)
    m = load_module()
    native = m.proc  # Collection may have replaced the canonical proc_identity module.
    leader_pid = max(os.getpid(), os.getppid(), os.getpgrp()) + 1
    other_pid = leader_pid + 1
    leader = native.ProcIdentity(leader_pid, os.getpid(), leader_pid, os.geteuid(), os.getuid(), (100, 1))
    other = native.ProcIdentity(other_pid, 1, leader_pid, os.geteuid(), os.getuid(), leader.start if case == 'same-birth-marker' else (99, 0) if case == 'old-marker' else (101, 0))
    if case == 'foreign': other = native.ProcIdentity(other_pid, leader_pid, leader_pid, os.geteuid()+1, os.getuid()+1, (101, 0))
    tracker = m.SuiteTree(leader, 'a'*32, False)
    snapshot = native.ChildrenSnapshot()
    snapshot[other.pid] = (other.ppid, other.pgid, other.start, other.uid, other.ruid)
    if case == 'foreign': snapshot[leader.pid] = (leader.ppid, leader.pgid, leader.start, leader.uid, leader.ruid)
    if case == 'hidden': tracker.known[(other.pid, other.start)] = other; snapshot.pop(other.pid); snapshot.unavailable[other.pid] = native.ProcIdentityUnavailable('hidden', uid=os.geteuid())
    snapshot_reads = []
    def read_snapshot():
        snapshot_reads.append(True)
        return snapshot
    monkeypatch.setattr(native, 'children_snapshot', read_snapshot)
    monkeypatch.setattr(native, 'identity', lambda pid: leader if case == 'foreign' and pid == leader.pid else other if case == 'same-birth-marker' and pid == other.pid else None)
    monkeypatch.setattr(native, 'owned', lambda *args: case in ('old-marker', 'same-birth-marker'))
    found = tracker.scan()
    assert snapshot_reads == [True], "authority fixture did not reach the consumer dependency"
    if case in ('reused-group', 'old-marker', 'same-birth-marker'): assert not found
    else: assert tracker.incomplete


@pytest.mark.parametrize('cli,expected', [([], 3), (['--timeout-seconds', '4'], 4)])
def test_live_receipt_and_configuration_precedence(tree, cli, expected):
    home, marker, _ = tree; ready = home / 'ready'; release = home / 'release'
    code = f"import time; from pathlib import Path; Path({str(ready)!r}).touch();\nwhile not Path({str(release)!r}).exists(): time.sleep(.01)"
    p = subprocess.Popen([sys.executable, str(SCRIPT), *cli, '--', sys.executable, '-c', code], env={**env(home), 'GOLEMS_HEAVY_TIMEOUT_SECONDS': '3', 'LIFECYCLE_FIXTURE_ID': marker}, stderr=subprocess.PIPE, text=True)
    try:
        wait_for(ready)
        path = next((home / '.local/state/golems/runs').glob('*.json')); record = json.loads(path.read_text())
        assert record['leader_pid'] and record['leader_birth'] and record['owner_birth'] and record['wrapper_birth']
        assert record['wall_limit_s'] == expected and len(record['cmd_sha256']) == 64
        assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
        release.touch(); _, err = p.communicate(timeout=5)
        assert p.returncode == 0 and not path.exists(), err
        assert not survivors(marker)
    finally:
        release.touch()
        if p.poll() is None: p.terminate()
        p.communicate(timeout=5)


@pytest.mark.parametrize('expires', [False, True])
def test_unrelated_later_marker_is_reported_without_signalling(tree, expires):
    home, marker, _ = tree
    ready, release, stranger_ready = (home / name for name in ('ready', 'release', 'stranger-ready'))
    code = f"import time; from pathlib import Path; Path({str(ready)!r}).touch();\nwhile not Path({str(release)!r}).exists(): time.sleep(.01)"
    wrapper = subprocess.Popen([sys.executable, str(SCRIPT), '--timeout-seconds', '0.5' if expires else '3', '--kill-grace-seconds', '.1', '--', sys.executable, '-c', code], env={**env(home), 'LIFECYCLE_FIXTURE_ID': marker}, stderr=subprocess.PIPE, text=True)
    stranger, snapshot = None, None
    try:
        wait_for(ready)
        run = next((home / '.local/state/golems/runs').glob('*.json'))
        record = json.loads(run.read_text())
        while record['leader_birth'] is None:
            assert wrapper.poll() is None
            time.sleep(.01); record = json.loads(run.read_text())
        stranger_code = f"import time; from pathlib import Path; Path({str(stranger_ready)!r}).touch(); time.sleep(60)"
        stranger = subprocess.Popen([sys.executable, '-c', stranger_code], start_new_session=True, env={**env(home), 'GOLEMS_HEAVY_SUITE_ID': record['suite_id']}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        snapshot = proc.identity(stranger.pid)
        wait_for(stranger_ready)
        assert snapshot.ppid == os.getpid() and snapshot.pgid == stranger.pid
        assert snapshot.start > (tuple(bytes.fromhex(key) if isinstance(key, str) else key for key in record['leader_birth']))
        if not expires: release.touch()
        _, err = wrapper.communicate(timeout=10)
        assert stranger.poll() is None, 'unrelated marker process was signalled'
        assert wrapper.returncode == (124 if expires else 70), err
        receipt = json.loads(run.read_text())
        assert receipt['cleanup'] == 'failed' and receipt['incomplete']
        assert any(row['pid'] == stranger.pid and row['status'] == 'unattributed marker process (not signalled)' for row in receipt['unattributed_marker_processes'])
        assert stranger.pid not in {row['pid'] for row in receipt['signalled']}
        assert stranger.pid not in {row['pid'] for row in receipt['members_seen']}
        assert not survivors(marker)
    finally:
        release.touch()
        if wrapper.poll() is None: wrapper.terminate()
        wrapper.communicate(timeout=5)
        if snapshot is not None and proc.same_process(snapshot):
            with proc.pinned_process(snapshot) as fd:
                if fd is None: os.kill(snapshot.pid, signal.SIGKILL)
                else: signal.pidfd_send_signal(fd, signal.SIGKILL)
        if stranger is not None: stranger.wait(timeout=5)


def test_cleanup_notice_names_gone_marker_without_lineage(monkeypatch, capfd):
    m = load_module()
    monkeypatch.setattr(os, 'environ', {k: v for k, v in os.environ.items()
                                       if k in ('HOME', 'PATH') or k.startswith('GOLEMS_HEAVY_')})
    cleanup = m.cleanup_tree
    pid = 2000000000
    def with_marker(tree, child, *args):
        assert cleanup(tree, child, *args) == (True, [])
        # After the leader is reaped, only the first empty membership scan
        # sees the marker. Its disappearance cannot establish lineage.
        first = proc.ChildrenSnapshot()
        first[pid] = (1, pid, (1, 0), os.geteuid(), os.getuid())
        snapshots = iter([first, proc.ChildrenSnapshot()])
        with monkeypatch.context() as patch:
            patch.setattr(proc, 'children_snapshot', lambda: next(snapshots))
            patch.setattr(proc, 'owned', lambda *_: True)
            patch.setattr(proc, 'same_process', lambda _: True)
            patch.setattr(proc, 'identity', lambda _: None)
            patch.setattr(m, 'runtime_wait', lambda _: None)
            return cleanup(tree, child, *args)
    monkeypatch.setattr(m, 'cleanup_tree', with_marker)
    assert m.main(['--', sys.executable, '-c', 'pass']) == 70
    line, = (s for s in capfd.readouterr().err.splitlines() if 'CLEANUP FAILED;' in s)
    assert line.endswith(f'incomplete=unattributed marker process (not signalled):{pid}')


def test_cleanup_notice_limits_reasons(monkeypatch, capfd):
    m = load_module()
    monkeypatch.setattr(os, 'environ', {k: v for k, v in os.environ.items()
                                       if k in ('HOME', 'PATH') or k.startswith('GOLEMS_HEAVY_')})
    cleanup = m.cleanup_tree
    def failed(tree, *args):
        assert cleanup(tree, *args) == (True, [])
        tree.incomplete.update(f'identity-unavailable:{pid}' for pid in range(6))
        return False, []
    monkeypatch.setattr(m, 'cleanup_tree', failed)
    assert m.main(['--', sys.executable, '-c', 'pass']) == 70
    line, = (s for s in capfd.readouterr().err.splitlines() if 'CLEANUP FAILED;' in s)
    assert line.endswith('incomplete=' + ','.join(f'identity-unavailable:{pid}' for pid in range(5)) + ',...')


def test_finished_command_retains_live_group_leader_until_cleanup(monkeypatch):
    m = load_module(); cleanup = m.cleanup_tree
    def with_live_leader(tree, child, *args):
        assert child.poll() is None and proc.same_process(tree.leader)
        return cleanup(tree, child, *args)
    monkeypatch.setattr(m, 'cleanup_tree', with_live_leader)
    assert m.main(['--', sys.executable, '-c', 'pass']) == 0


@pytest.mark.parametrize('closed_stdin', [False, True])
def test_command_does_not_inherit_launch_control_pipes(tmp_path, closed_stdin):
    probe = "import os;\nfor fd in range(3,256):\n try: os.fstat(fd)\n except OSError: continue\n raise AssertionError('launch descriptor inherited')"
    result = subprocess.run([sys.executable, str(SCRIPT), '--', sys.executable, '-c', probe], env=env(tmp_path), capture_output=True, text=True, timeout=5, preexec_fn=(lambda: os.close(0)) if closed_stdin else None)
    assert result.returncode == 0, result.stderr


_SPAWNER = ("import os,subprocess,sys\nprint('ready',flush=True)\nos.read(0,1)\n"
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'],env={'PATH': os.defpath},"
            "start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
            "print(p.pid,flush=True)\nos.read(0,1)\n")


def _detached_child_case(monkeypatch, reread):
    # A member B is unreadable for one scan while it starts C in a new session with a reset env (no lineage, no
    # marker), then exits. Codex reviews 2026-11-02: pruning, and accepting a reused PID's re-read, both reported
    # cleanup ok with C alive. `reread` is what B's re-read returns: 'fail', 'ok' (same incarnation) or 'mismatch'.
    m = load_module()
    marker = uuid.uuid4().hex
    b = subprocess.Popen([sys.executable, '-c', _SPAWNER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         start_new_session=True, env={**os.environ, 'GOLEMS_HEAVY_SUITE_ID': marker})
    c = None
    try:
        assert b.stdout.readline().strip() == 'ready'
        leader = proc.identity(b.pid)
        tree = m.SuiteTree(leader, marker, False)
        b.stdin.write('1'); b.stdin.flush()
        c = proc.identity(int(b.stdout.readline()))
        assert c is not None and c.ppid == b.pid
        native_snapshot, native_identity = m.proc.children_snapshot, m.proc.identity
        # A reused PID: same number, another process's birth key (ours: real, different, and the platform's type).
        replacement = m.proc.ProcIdentity(leader.pid, 1, leader.pid + 100000, leader.uid, leader.ruid,
                                          native_identity(os.getpid()).start)

        def unreadable_b():
            snapshot = native_snapshot()
            snapshot.pop(b.pid, None)
            snapshot.unavailable[b.pid] = m.proc.ProcIdentityUnavailable(
                'injected transient read failure', reason='other', uid=leader.uid, ruid=leader.ruid,
                ppid=leader.ppid, pgid=leader.pgid)
            return snapshot

        def identity(pid):
            if pid == b.pid and reread == 'fail':
                raise m.proc.ProcIdentityUnavailable('still unreadable', reason='other', uid=leader.uid)
            if pid == b.pid and reread == 'mismatch':
                return replacement
            return native_identity(pid)

        monkeypatch.setattr(m.proc, 'children_snapshot', unreadable_b)
        monkeypatch.setattr(m.proc, 'identity', identity)
        tree.scan(markers=False)
        monkeypatch.setattr(m.proc, 'children_snapshot', native_snapshot)
        monkeypatch.setattr(m.proc, 'identity', native_identity)
        b.stdin.write('1'); b.stdin.flush(); b.wait(timeout=5)
        ok, survivors = m.cleanup_tree(tree, b, 0.5)
        child_alive = proc.same_process(c)  # before teardown kills it
        return tree, ok, c, child_alive
    finally:
        if b.poll() is None: b.kill()
        b.wait(timeout=5)
        b.stdin.close(); b.stdout.close()
        if c is not None and proc.same_process(c):
            with proc.pinned_process(c) as fd:
                if fd is None: os.kill(c.pid, signal.SIGKILL)
                else: signal.pidfd_send_signal(fd, signal.SIGKILL)


@pytest.mark.parametrize('reread', ['fail', 'mismatch'])
def test_unreadable_parent_of_a_detached_child_keeps_cleanup_failed(monkeypatch, reread):
    tree, ok, c, child_alive = _detached_child_case(monkeypatch, reread)
    assert child_alive, 'fixture: the detached child must still be running when cleanup decides'
    assert not ok, 'an unreadable member that may have hidden a child must never let cleanup pass'
    assert f'identity-unavailable:{tree.leader.pid}' in tree.incomplete
    assert tree.identity_reasons[tree.leader.pid] == [{'reason': 'other', 'uid': tree.leader.uid}]


def test_reread_of_the_same_incarnation_links_and_cleans_its_child(monkeypatch):
    tree, ok, c, child_alive = _detached_child_case(monkeypatch, 'ok')
    assert ok and not tree.incomplete
    assert (c.pid, c.start) in tree.known
    assert not child_alive, 'cleanup itself must have killed the linked child'


def test_rereads_are_capped_per_scan(monkeypatch):
    m = load_module()
    tree = m.SuiteTree(None, 'a' * 32, False)
    pids = range(500000, 501400)
    for pid in pids: tree.known[(pid, (1, 0))] = object()

    class Snapshot(dict):
        unavailable = {pid: m.proc.ProcIdentityUnavailable('x', reason='other') for pid in pids}

    calls = []
    monkeypatch.setattr(m.proc, 'children_snapshot', lambda: Snapshot())
    monkeypatch.setattr(m, 'runtime_wait', lambda seconds: calls.append(seconds))
    monkeypatch.setattr(m.proc, 'identity', lambda pid: (_ for _ in ()).throw(m.proc.ProcIdentityUnavailable('y')))
    tree.scan(markers=False, cleanup=True)
    assert len(calls) == m.SuiteTree.REREAD_LIMIT * 2
    assert len(tree.incomplete) == 1400


def _spy_cleanup(monkeypatch, m, before):
    # Both cleanups: the plain one and the memory watchdog's. `before(child)` runs as cleanup starts.
    import heavy_watchdog
    children = []
    for owner, name in ((m, 'cleanup_tree'), (heavy_watchdog, 'cleanup_group')):
        def spy(tree, child, *args, native=getattr(owner, name)):
            children.append(child); before(child)
            return native(tree, child, *args)
        monkeypatch.setattr(owner, name, spy)
    return children


def _receipts(home):
    return {path.name.partition('.')[2]: json.loads(path.read_text())
            for path in (home / '.local/state/golems/runs').glob('*.json')}


@pytest.mark.parametrize('limit_gb', [None, 8])
@pytest.mark.parametrize('failures', [1, 2])
def test_unanswered_leader_look_is_retried_and_the_job_finishes(monkeypatch, tmp_path, limit_gb, failures):
    m = load_module(); native, looks = m.proc.same_process, []
    def look(snapshot):
        looks.append(snapshot)
        if len(looks) <= failures: raise m.proc.ProcIdentityUnavailable('injected')
        return native(snapshot)
    monkeypatch.setattr(m.proc, 'same_process', look)
    done = tmp_path / 'done'
    command = [sys.executable, '-c', f'open({str(done)!r}, "w").close()']
    assert m.run_command(command, timeout=20, grace=1, limit_gb=limit_gb) == 0
    assert done.exists() and len(looks) > failures
    receipt = _receipts(tmp_path)['cleanup.json']
    assert (receipt['reason'], receipt['cleanup'], receipt['incomplete']) == ('child-exit', 'ok', [])


@pytest.mark.parametrize('limit_gb', [None, 8])
def test_leader_look_unanswered_to_the_limit_still_stops_the_job(monkeypatch, tmp_path, capfd, limit_gb):
    m = load_module(); native, looks, at_cleanup = m.proc.same_process, [], []
    def look(snapshot):
        looks.append(snapshot)
        if not at_cleanup: raise m.proc.ProcIdentityUnavailable('injected')
        return native(snapshot)
    monkeypatch.setattr(m.proc, 'same_process', look)
    children = _spy_cleanup(monkeypatch, m, lambda child: at_cleanup.append(len(looks)))
    command = [sys.executable, '-c', 'import time; time.sleep(60)']
    assert m.run_command(command, timeout=20, grace=1, limit_gb=limit_gb) == 70
    assert at_cleanup == [3], 'one look and two retries, then the job stops'
    assert children[0].returncode is not None
    receipt = _receipts(tmp_path)['json']
    assert (receipt['reason'], receipt['cleanup']) == ('supervision-unavailable', 'failed')
    assert receipt['incomplete'] == ['supervision-unavailable'] and receipt['survivors'] == []
    assert 'CLEANUP FAILED; supervision unavailable' in capfd.readouterr().err


@pytest.mark.parametrize('limit_gb', [None, 8])
def test_cancel_during_a_failing_leader_look_is_recorded_as_the_cancel(monkeypatch, tmp_path, capfd, limit_gb):
    m = load_module(); native, native_wait, looks, waits, at_cleanup = m.proc.same_process, m.runtime_wait, [], [], []
    def look(snapshot):
        looks.append(snapshot)
        if not at_cleanup: raise m.proc.ProcIdentityUnavailable('injected')
        return native(snapshot)
    def wait(seconds):
        waits.append(len(looks))
        if len(waits) == 1: os.kill(os.getpid(), signal.SIGTERM)
        native_wait(seconds)
    monkeypatch.setattr(m.proc, 'same_process', look)
    monkeypatch.setattr(m, 'runtime_wait', wait)
    children = _spy_cleanup(monkeypatch, m, lambda child: at_cleanup.append(len(looks)))
    command = [sys.executable, '-c', 'import time; time.sleep(60)']
    assert m.run_command(command, timeout=20, grace=1, limit_gb=limit_gb) == 128 + signal.SIGTERM
    assert waits[0] == 1 and at_cleanup == [3], 'the cancel came in the first retry wait, and every look failed'
    assert len(children) == 1 and children[0].returncode is not None
    receipt = _receipts(tmp_path)['json']
    assert receipt['reason'] == 'cancelled'
    assert (receipt['cleanup'], receipt['incomplete']) == ('failed', ['supervision-unavailable'])
    assert 'CLEANUP FAILED; supervision unavailable' in capfd.readouterr().err


def test_signal_between_the_gate_check_and_the_write_is_held_then_cancels(monkeypatch, tmp_path):
    m = load_module(); native_write, native_scan, steps = os.write, m.SuiteTree.scan, []
    def blocked(): return signal.pthread_sigmask(signal.SIG_BLOCK, ())
    def write(fd, data):
        if data != b'1': return native_write(fd, data)
        signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        steps.append(('write', signal.SIGTERM in signal.sigpending()))
        return native_write(fd, data)
    def scan(*args, **kwargs):
        if len(steps) == 1: steps.append(('scan', signal.SIGTERM in signal.sigpending(), blocked() == during))
        return native_scan(*args, **kwargs)
    monkeypatch.setattr(m.os, 'write', write)
    monkeypatch.setattr(m.SuiteTree, 'scan', scan)
    command = [sys.executable, '-c', 'import time; time.sleep(60)']
    # A signal the caller itself blocked is the caller's: it neither keeps the gate shut nor gets used up.
    before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGHUP})
    during = blocked()
    try:
        # To this thread, whose mask holds it: another thread (a parallel test worker has some) would take it and die.
        signal.pthread_kill(threading.get_ident(), signal.SIGHUP)
        result = m.run_command(command, timeout=5, grace=1)
        assert signal.SIGHUP in signal.sigpending()
    finally:
        if signal.SIGHUP in signal.sigpending(): signal.sigwait({signal.SIGHUP})
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
    assert steps == [('write', True), ('scan', False, True)], 'held during the write, handled right after it'
    assert result == 128 + signal.SIGTERM
    receipt = _receipts(tmp_path)['cleanup.json']
    assert (receipt['reason'], receipt['cleanup']) == ('cancelled', 'ok')


def _cancel_during_fork(monkeypatch, tree, other_group=False):
    home, marker, _ = tree
    monkeypatch.setattr(os, 'environ', {'HOME': str(home), 'PATH': os.environ['PATH'], 'LIFECYCLE_FIXTURE_ID': marker})
    m = load_module()
    write, killpg = os.write, os.killpg
    gate, members = [], []
    stranger = None

    def delay_start(fd, data):
        if data != b'1': return write(fd, data)
        gate.append(fd)
        signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        return 1

    def term_after_fork(group, sig):
        nonlocal stranger
        if not gate: return killpg(group, sig)
        # The first cleanup scan has finished. Let the command start before TERM.
        assert sig == signal.SIGTERM
        write(gate.pop(), b'1')
        wait_for(home / 'ready')
        member = proc.identity(int((home / 'ready').read_text()))
        assert member.ppid == member.pgid == group
        members.append(member)
        if other_group:
            suite_id = _receipts(home)['json']['suite_id']
            stranger = subprocess.Popen([sys.executable, '-'], stdin=subprocess.PIPE, start_new_session=True,
                env={**env(home), 'GOLEMS_HEAVY_SUITE_ID': suite_id})
            assert os.getpgid(stranger.pid) != group
        killpg(group, sig)
        # Even the first poll after TERM must find the leader dead.
        deadline = time.monotonic() + 5
        while proc.identity(member.pid).ppid == group:
            assert time.monotonic() < deadline
            m.runtime_wait(.001)

    monkeypatch.setattr(os, 'write', delay_start)
    monkeypatch.setattr(os, 'killpg', term_after_fork)
    command = [sys.executable, str(Path(__file__).with_name('heavy_cancel_child.py'))]
    try:
        # The waits above count against the grace; a known child ends at its second TERM, long before it.
        assert m.run_command(command, timeout=5, grace=15) == 128 + signal.SIGTERM
        receipt = _receipts(home)['cleanup.json']
        if other_group:
            assert stranger.poll() is None
            assert stranger.pid not in {s['pid'] for s in receipt['signalled']}
        return receipt, members[0], stranger.pid if stranger else None
    finally:
        if stranger is not None:
            stranger.communicate(timeout=5)


def test_cancel_recognizes_child_first_seen_after_leader_exit(monkeypatch, tree):
    receipt, member, _ = _cancel_during_fork(monkeypatch, tree)
    assert (receipt['reason'], receipt['cleanup']) == ('cancelled', 'ok')
    assert member.pid in {row['pid'] for row in receipt['members_seen']}
    assert not proc.same_process(member)


def test_cancel_still_reports_marker_in_another_group(monkeypatch, tree):
    receipt, member, stranger = _cancel_during_fork(monkeypatch, tree, other_group=True)
    assert (receipt['reason'], receipt['cleanup']) == ('cancelled', 'failed')
    assert receipt['incomplete'] == [f'unattributed marker process (not signalled):{stranger}']
    assert [row['pid'] for row in receipt['unattributed_marker_processes']] == [stranger]
    assert not proc.same_process(member)


@pytest.mark.parametrize('moment', ['child made', 'before the hold', 'held'])
@pytest.mark.parametrize('limit_gb', [None, 8])
def test_cancel_between_child_start_and_gate_never_runs_the_command(monkeypatch, tmp_path, capfd, limit_gb, moment):
    m = load_module(); native_popen, native_write, gate = subprocess.Popen, os.write, []
    trace = tmp_path / 'trace'
    native_mask, holds = signal.pthread_sigmask, []
    def set_mask(how, signals):
        first = how == signal.SIG_BLOCK and not holds
        if first: holds.append(signals)
        if first and moment == 'before the hold': os.kill(os.getpid(), signal.SIGTERM)
        previous = native_mask(how, signals)
        if first and moment == 'held': signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        return previous
    monkeypatch.setattr(m.signal, 'pthread_sigmask', set_mask)
    def popen(*args, **kwargs):
        suite_child = kwargs.get('start_new_session')
        # The watchdog's child ignores TERM once it has started. Start it that way, so the cleanup result does not
        # depend on whether TERM comes before or after its handlers are set.
        if suite_child and limit_gb: kwargs['preexec_fn'] = lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN)
        child = native_popen(*args, **kwargs)
        if suite_child and moment == 'child made': os.kill(os.getpid(), signal.SIGTERM)
        return child
    def write(fd, data):
        if data == b'1': gate.append(fd)
        return native_write(fd, data)
    monkeypatch.setattr(m.subprocess, 'Popen', popen)
    monkeypatch.setattr(m.os, 'write', write)
    # With the gate open the command does run: let it, so its trace never depends on who is faster.
    children = _spy_cleanup(monkeypatch, m, lambda child: gate and wait_for(trace))
    command = [sys.executable, '-c', f'open({str(trace)!r}, "w").close()']
    assert m.run_command(command, timeout=20, grace=1, limit_gb=limit_gb) == 128 + signal.SIGTERM
    assert not trace.exists() and not gate
    assert 'SUITE START' not in capfd.readouterr().err
    assert len(children) == 1 and children[0].returncode is not None
    receipts = _receipts(tmp_path)
    assert set(receipts) == {'cleanup.json'}, 'a clean cancel leaves only its cleanup receipt'
    receipt = receipts['cleanup.json']
    assert (receipt['reason'], receipt['cleanup'], receipt['survivors']) == ('cancelled', 'ok', [])
