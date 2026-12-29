"""Real lane jobs and history reader, always in an isolated home."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', Path(__file__).resolve().parents[1] / 'hooks'))


@pytest.fixture
def home(tmp_path):
    (tmp_path / 'sitecustomize.py').write_text(
        'import sys\nif sys.argv[0].endswith("heavy-suite.py"):\n'
        f'    sys.path.insert(0, {str(HOOKS)!r})\n'
        '    import heavy_lane, heavy_watchdog as w\n'
        '    w.lane_host = lambda: "m4"\n'
        '    heavy_lane.primary_withhold_reason = lambda *_: None\n')
    return tmp_path


def launch(home, source=None, *flags):
    args = [sys.executable, str(HOOKS / 'heavy-run'), *flags]
    if source is not None:
        args.extend(['--poll-seconds', '.02', '--kill-grace-seconds', '.1', '--',
                     sys.executable, '-c', source, 'command-marker'])
    return subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env={'HOME': str(home), 'PATH': os.defpath, 'PYTHONPATH': str(home),
                                 'PYTHONDONTWRITEBYTECODE': '1', 'FIXTURE': 'environment-marker'})


def finish(child, expected=0):
    out, err = child.communicate(timeout=45)
    assert child.returncode == expected, err
    return out, err


def records(home):
    raw = (home / '.m4-heavy.jsonl').read_text()
    assert all(s not in raw for s in ('command-marker', 'environment-marker', str(home)))
    return [json.loads(line) for line in raw.splitlines()]


@pytest.mark.parametrize('source,code,sig,reason', [
    ('pass', 0, None, 'child-exit'),
    ('raise SystemExit(9)', 9, None, 'child-exit'),
    ('raise SystemExit(143)', 143, None, 'child-exit'),
    ('import os, signal; os.kill(os.getpid(), signal.SIGTERM)', 143, 15, 'child-exit'),
    ('import time; time.sleep(60)', 124, None, 'timeout'),
    ('import subprocess, sys; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={})',
     0, None, 'child-exit'),
])
def test_end(home, source, code, sig, reason):
    flags = ('--timeout-seconds', '.25') if reason == 'timeout' else ()
    _, err = finish(launch(home, source, '--lane', 'fixture', *flags), code)
    row, = records(home)
    assert row['lane'] == 'fixture' and row['slot'] == '.m4-heavy.lock'
    assert row['queued'] <= row['start'] <= row['end']
    assert row['peak_bytes'] > 0
    assert row['exit'] == (None if sig else code)
    assert (row['signal'], row['reason']) == (sig, reason)
    assert 'cleanup=ok' in err and not (home / row['slot']).exists()


def inject_failure(home, phase):
    with (home / 'sitecustomize.py').open('a') as script:
        script.write(f'    phase = {phase!r}\n')
        script.write("""
    import os, signal
    lane = heavy_lane.LaneSlot
    run, release, close = heavy_lane.run, lane.release, os.close
    closed = []
    def faulty_close(fd):
        caller = sys._getframe(1)
        if caller.f_code is release.__code__:
            kind = 'slot'
        elif caller.f_code.co_name == 'run_command':
            kind = 'pipe' if 'launch' in caller.f_locals else 'early'
        else:
            return close(fd)
        if (kind, fd) in closed:
            print('duplicate close', file=sys.stderr)
        closed.append((kind, fd))
        close(fd)
        if kind == 'early' and phase in ('gate', 'status') and len(closed) == (1 if phase == 'gate' else 2):
            print('injected ' + phase, file=sys.stderr)
            raise OSError('early close')
        if kind == phase:
            raise OSError('injected ' + kind)
    os.close = faulty_close
    def checked_release(slot):
        active = slot.path is not None
        release(slot)
        if active:
            assert slot.fd is slot.path is slot.identity is slot.owner_identity is None
            assert not slot.record_written
            print('slot reset', file=sys.stderr)
            if phase == 'release':
                raise OSError('injected release')
    lane.release = checked_release
    def signals():
        return ([signal.getsignal(s) for s in (*heavy_lane.SIGNALS, signal.SIGCHLD)],
                signal.pthread_sigmask(signal.SIG_BLOCK, ()))
    def checked_run(name, command, poll, deadline, execute, *args):
        before = signals()
        def checked_execute(*params):
            if phase == 'before':
                raise OSError('injected before')
            handlers = signals()
            result = execute(*params)
            assert signals() == handlers
            if phase == 'unknown':
                raise OSError('injected unknown')
            return result
        result = run(name, command, poll, deadline, checked_execute, *args)
        assert signals() == before
        return result
    heavy_lane.run = checked_run
""")


@pytest.mark.parametrize('phase', ['slot', 'pipe', 'release'])
@pytest.mark.parametrize('code', [0, 7])
def test_late_close_preserves_exit(home, phase, code):
    inject_failure(home, phase)
    _, err = finish(launch(home, f'raise SystemExit({code})'), code)
    assert 'slot reset' in err and 'duplicate close' not in err
    assert 'WARNING' in err and 'injected ' + phase in err
    assert 'admission failed' not in err
    if phase == 'pipe':
        assert err.count('injected pipe') == 2
    row, = records(home)
    assert (row['exit'], row['reason']) == (code, 'child-exit')


@pytest.mark.parametrize('phase,code', [('before', 75), ('unknown', 70), ('gate', 70), ('status', 70)])
def test_failure_around_start(home, phase, code):
    inject_failure(home, phase)
    _, err = finish(launch(home, 'pass'), code)
    assert 'injected ' + phase in err and 'duplicate close' not in err
    row, = records(home)
    assert (row['start'] is not None) == (phase == 'unknown')
    assert row['exit'] == code
    assert row['reason'] == ('admission-failed' if phase == 'before' else 'supervision-unavailable')


def test_cancel(home):
    source = 'import os, signal, time; os.kill(int(os.environ["GOLEMS_HEAVY_SUITE_HELD"]), signal.SIGTERM); time.sleep(60)'
    finish(launch(home, source), 143)
    row, = records(home)
    assert (row['signal'], row['exit'], row['reason']) == (15, None, 'cancelled')


def test_wait_timeout(home):
    with (home / 'sitecustomize.py').open('a') as script:
        script.write('    heavy_lane.LaneSlot.pressure_ok = lambda *_: False\n')
    finish(launch(home, 'raise SystemExit(9)', '--max-wait', '.1'), 75)
    row, = records(home)
    assert (row['exit'], row['reason']) == (75, 'wait-timeout')
    assert row['slot'] is row['start'] is row['peak_bytes'] is None


def test_incomplete_sample(home):
    with (home / 'sitecustomize.py').open('a') as script:
        script.write('    def failed(tree): raise w.ReadingFailed(OSError(), 123)\n'
                     '    w.measure = failed\n')
    finish(launch(home, 'pass'))
    assert records(home)[0]['peak_bytes'] is None


def test_sum_and_peak(home):
    with (home / 'sitecustomize.py').open('a') as script:
        script.write('    original = w.measure\n'
                     '    w.read_memory = lambda pid, **kw: (1234, "rss")\n'
                     '    def sample(tree):\n'
                     '        total, rows = original(tree)\n'
                     '        with open(str(w.Path.home() / "totals"), "a") as f: print(total, file=f)\n'
                     '        return total, rows\n'
                     '    w.measure = sample\n')
    finish(launch(home, 'import time; time.sleep(3)'))
    totals = list(map(int, (home / 'totals').read_text().split()))
    assert max(totals) >= 2468
    assert records(home)[0]['peak_bytes'] == max(totals)


@pytest.mark.parametrize('kind', ['readonly', 'fifo'])
def test_unwritable(home, kind):
    path = home / '.m4-heavy.jsonl'
    if kind == 'fifo':
        os.mkfifo(path)
    else:
        path.touch(mode=0o400)
    _, err = finish(launch(home, 'raise SystemExit(7)'), 7)
    assert err.count('WARNING heavy record unavailable') == 1
    assert not (home / '.m4-heavy.lock').exists()
    assert path.is_fifo() if kind == 'fifo' else path.read_bytes() == b''
    if kind == 'fifo':
        _, err = finish(launch(home, None, '--records'), 2)
        assert 'expected a regular history file' in err


def test_slot_released_while_history_locked(home):
    with (home / '.m4-heavy.jsonl.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = launch(home, 'pass')
        # The writer inherits stderr. Read it only after unlocking.
        job.wait(timeout=30)
        assert not (home / '.m4-heavy.lock').exists()
        assert not (home / '.m4-heavy.jsonl').exists()
    finish(job)


def test_concurrent_writers_after_release(home):
    jobs = [launch(home, 'pass', '--lane', name) for name in ('left', 'right')]
    for job in jobs:
        finish(job)
    assert sorted(r['lane'] for r in records(home)) == ['left', 'right']


def test_two_first_starters_share_the_guard(home, monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_queue

    real, calls = os.open, []
    def lost_race(path, flags, *args, dir_fd=None):
        calls.append(path)
        if len(calls) == 1:
            raise FileNotFoundError(2, 'No such file or directory', path)
        return real(path, flags, *args, dir_fd=dir_fd)

    folder = real(home, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(os, 'open', lost_race)
    with heavy_queue.open_fd('guard', os.O_CREAT | os.O_RDWR, dir_fd=folder):
        assert (home / 'guard').is_file()
    calls.clear()
    with pytest.raises(FileNotFoundError), heavy_queue.open_fd('gone', os.O_RDWR, dir_fd=folder):
        pass
    assert calls == ['gone']
    os.close(folder)


def test_contending_saves_keep_both_rows(home, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    monkeypatch.syspath_prepend(str(HOOKS))
    import heavy_records

    flock, contended = fcntl.flock, Event()
    def overlap(fd, flags):
        try:
            flock(fd, flags)
        except BlockingIOError:
            contended.set()
            raise
        assert contended.wait(30)

    monkeypatch.setattr(fcntl, 'flock', overlap)
    path = home / '.m4-heavy.jsonl'
    with ThreadPoolExecutor(max_workers=2) as pool:
        saves = [pool.submit(heavy_records.save, path, json.loads(line(time.time(), lane=name)))
                 for name in ('left', 'right')]
        for save in saves:
            save.result()
    assert sorted(r['lane'] for r in records(home)) == ['left', 'right']


def line(end, run=2, wait=1, peak=400, lane='fixture'):
    return json.dumps(dict(lane=lane, queued=end-run-wait, start=end-run, end=end,
                           reason='child-exit', exit=0, signal=None, peak_bytes=peak,
                           slot='.m4-heavy.lock')) + '\n'


@pytest.mark.parametrize('count', [1, 5001])
def test_trim(home, count):
    path = home / '.m4-heavy.jsonl'
    now = time.time()
    path.write_text(line(now - 91*86400) + ''.join(line(now-i) for i in range(count)))
    with path.open() as old:
        finish(launch(home, 'pass'))
        assert os.fstat(old.fileno()).st_ino != path.stat().st_ino
    rows = records(home)
    assert len(rows) == min(5000, count+1)
    assert min(r['end'] for r in rows) == now - min(count-1, 4998)


def test_table(home):
    now = time.time()
    path = home / '.m4-heavy.jsonl'
    path.write_bytes(line(now-8000, lane='old').encode() + b'bad\n{}\n\xff\n' +
                     (line(now-100) + line(now-20, 6, 3, 500) + line(now-30, lane='other')).encode())
    before = set(home.iterdir())
    out, err = finish(launch(home, None, '--records', '--since', '2'))
    assert '3 broken records at lines 2, 3, 4' in err
    assert out.splitlines()[1:] == ['fixture\t2\t1.00\t4.00\t6.00\t2.00\t500',
                                   'other\t1\t0.50\t2.00\t2.00\t1.00\t400']
    assert set(home.iterdir()) == before
    assert 'old' in finish(launch(home, None, '--records'))[0]
