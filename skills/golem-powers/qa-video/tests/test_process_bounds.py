"""Real lock crash and scheduler drain regressions, without provider calls."""
from image_fixture import PNG
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys
import subprocess
import threading
import time
from argparse import Namespace

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def wait_until(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('condition did not become true')


def test_killed_wrapper_blocks_retry_until_group_dies(tmp_path):
    command = ['bash', str(SCRIPTS / 'run-step.sh'), str(tmp_path), 'probe', '--']
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin')}
    childfile = tmp_path / 'child.pid'
    paused = tmp_path / 'pid-write-paused'
    release = tmp_path / 'pid-write-release'
    # The child stages its pid, holds the write half done, then publishes by
    # rename, so a reader never sees a partial pid at the final path.
    child_script = """
import os
from pathlib import Path
import signal
import sys
import time

pidfile, paused, release = map(Path, sys.argv[1:])
pid = str(os.getpid())
staged = pidfile.with_suffix('.tmp')
with staged.open('w') as stream:
    stream.write(pid[:-1])
    stream.flush()
    paused.touch()
    while not release.exists():
        time.sleep(.01)
    stream.write(pid[-1])
staged.replace(pidfile)
signal.pause()
"""
    child = None
    wrapper = None
    group_killed = False
    def dead(pid):
        state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True,
                               text=True, env=env).stdout.strip()
        return not state or state.startswith('Z')
    try:
        subprocess.run(command + [sys.executable, '-c', child_script,
                                  str(childfile), str(paused), str(release)], check=True, env=env)
        wrapper = int((tmp_path / 'logs/probe.pid').read_text())
        wait_until(paused.exists)
        assert not childfile.exists(), 'child pid became visible before the last byte'
        prefix = childfile.with_suffix('.tmp').read_text()
        release.touch()
        wait_until(childfile.exists)
        published = childfile.read_text()
        assert published[:-1] == prefix
        child = int(published)
        assert os.getpgid(child) == wrapper
        os.kill(wrapper, signal.SIGKILL)
        wait_until(lambda: dead(wrapper))
        result = subprocess.run(command + ['true'], capture_output=True, env=env)
        assert result.returncode != 0, 'retry allowed a duplicate writer while child lives'
        assert b'run-step: already running: probe' in result.stderr
        assert os.getpgid(child) == wrapper
        os.killpg(wrapper, signal.SIGKILL)
        group_killed = True
        wait_until(lambda: dead(child))
        # The group must be fully reaped before reclamation, not merely zombied.
        def restarted():
            return subprocess.run(command + ['true'], capture_output=True, env=env).returncode == 0
        wait_until(restarted)
    finally:
        if wrapper is not None and not group_killed:
            try:
                os.killpg(wrapper, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if child is not None:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_bounded_drain_and_finally_summary(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for image in ['sheet', 'unstarted']:
        Path(image).write_bytes(PNG)
    spec = importlib.util.spec_from_file_location('batch_bounds', SCRIPTS / 'visual-batch.py')
    batch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(batch)
    release = threading.Event()
    batch.read_sheet = lambda *a: (release.wait(20), batch.failed('sheet', 'blocked'))[1]
    admission = batch.visual.policy.admit(tmp_path, ['sheet', 'unstarted'])
    args = Namespace(workdir=tmp_path, budget_seconds=.0625, drain_seconds=.03125,
                     concurrency=1, timeout=1, helper=Path('fixture'), question='facts',
                     admission=admission)
    # Only advance the scheduler clock by the requested waits. Dispatch and
    # drain use distinct, exactly representable intervals even on a busy host.
    waits = []
    real_wait = batch.wait

    def record_wait(active, *, timeout, return_when):
        assert len(waits) < 2
        waits.append(timeout)
        return real_wait(active, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(batch, 'time', Namespace(monotonic=lambda: sum(waits)))
    monkeypatch.setattr(batch, 'wait', record_wait)
    started = time.monotonic()
    try:
        assert batch.run(args, ['sheet', 'unstarted']) == 2
        assert waits == [args.budget_seconds, args.drain_seconds]
        # Allow 10s for summary publication. Joining the blocked worker takes 20s.
        assert time.monotonic() - started < 10
        summary = json.loads((tmp_path / 'visual/summary.json').read_text())
        assert summary['counts']['FAILED'] == 1
        assert summary['counts']['NOT_READ'] == 1
    finally:
        release.set()


def test_unexpected_failure_publishes_summary(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for image in ['sheet', 'unstarted']:
        Path(image).write_bytes(PNG)
    spec = importlib.util.spec_from_file_location('batch_failure', SCRIPTS / 'visual-batch.py')
    batch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(batch)
    def broken(*args):
        raise RuntimeError('unexpected helper failure')
    batch.read_sheet = broken
    args = Namespace(workdir=tmp_path, budget_seconds=1, concurrency=1,
                     timeout=1, helper=Path('fixture'), question='facts')
    import pytest
    with pytest.raises(RuntimeError):
        batch.run(args, ['sheet', 'unstarted'])
    summary = json.loads((tmp_path / 'visual/summary.json').read_text())
    assert summary['status'] == 'FAILED'
    assert sum(summary['counts'].values()) == 2


def test_drain_preserves_dispatch_stop_cause(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for image in ['quota', 'blocked']:
        Path(image).write_bytes(PNG)
    spec = importlib.util.spec_from_file_location('batch_quota', SCRIPTS / 'visual-batch.py')
    batch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(batch)
    release = threading.Event()
    def read(*args):
        sheet = args[3]
        if sheet == 'quota':
            return dict(batch.failed(sheet, 'quota exhausted'), fatal='DISPATCH_STOPPED: quota exhausted')
        release.wait(3)
        return batch.failed(sheet, 'blocked')
    batch.read_sheet = read
    admission = batch.visual.policy.admit(tmp_path, ['quota', 'blocked'])
    args = Namespace(workdir=tmp_path, budget_seconds=.03, drain_seconds=.03,
                     concurrency=2, timeout=1, helper=Path('fixture'), question='facts',
                     admission=admission)
    try:
        assert batch.run(args, ['quota', 'blocked']) == 2
        summary = json.loads((tmp_path / 'visual/summary.json').read_text())
        assert summary['status'] == 'DISPATCH_STOPPED'
        assert summary['cause'] == 'DISPATCH_STOPPED: quota exhausted'
    finally:
        release.set()
