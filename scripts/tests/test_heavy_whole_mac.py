"""Drive real heavy-run processes. Each poll, claim and command waits for its test."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

import pytest


HOOKS = Path(os.environ.get('WHOLE_HOOKS', Path(__file__).resolve().parents[1] / 'hooks'))
PRIMARY, SECOND = '.m4-heavy.lock', '.m4-heavy-2.lock'

# Only patch the wrapper, never the workload. A poll latch comes after registration
# and outside the guard. The claim latch comes inside the guard, before slot two.
SITE = """
import os, sys, time, types
from pathlib import Path
if sys.argv[0].endswith('heavy-suite.py'):
    sys.path.insert(0, str(Path(sys.argv[0]).parent))
    import heavy_lane as lane, heavy_watchdog
    heavy_watchdog.lane_host = lambda: os.environ['HOST_KIND']
    # Host probes use the synthetic Mac. Receipt births still use the real kernel.
    if '--release-dead' not in sys.argv:
        lane.sys = types.SimpleNamespace(**vars(sys))
        lane.sys.platform = 'darwin'
    lane.LaneSlot.m1_ok = lambda *_: True
    def reserved(*_):
        if Path('reserved').exists() and Path('.m4-heavy.lock/owner').exists():
            return 'primary reserved (backup)'
    lane.primary_withhold_reason = reserved
    def latch(name):
        print('LATCH ' + name, flush=True)
        return input()
    if os.environ.get('LATCH'):
        pressure, take = lane.LaneSlot.pressure_ok, lane.LaneSlot.take
        def poll(self, gate, deadline):
            action = latch('poll')
            if action == 'expire':
                lane.time = types.SimpleNamespace(**vars(time))
                lane.time.monotonic = lambda: deadline + 1
            return pressure(self, gate, deadline)
        def claim(self, path):
            ok = take(self, path)
            if ok and path.name == '.m4-heavy.lock' and os.environ['LATCH'] == 'claim':
                latch('claim')
            return ok
        lane.LaneSlot.pressure_ok, lane.LaneSlot.take = poll, claim
        if os.environ['LATCH'] == 'publish':
            publish = lane.publish_claim
            def before_rename(staged, target):
                if target.name != '.m4-heavy-2.lock':
                    return publish(staged, target)
                latch('publish')
                try: return publish(staged, target)
                finally: latch('attempted')
            lane.publish_claim = before_rename
"""


class Job:
    def __init__(self, command, env, home):
        self.child = subprocess.Popen(command, env=env, cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, bufsize=0)
        self.lines = []

    def expect(self, name):
        deadline = time.monotonic() + 45
        while True:
            assert select.select([self.child.stdout], [], [], max(0, deadline-time.monotonic()))[0], self.lines
            line = self.child.stdout.readline().decode().strip()
            assert line, self.lines
            self.lines.append(line)
            if line.startswith('LATCH '):
                assert line == 'LATCH ' + name, self.lines
                return

    def advance(self, name, action='go'):
        self.child.stdin.write((action + '\n').encode())
        self.expect(name)

    def finish(self, code=0):
        output, _ = self.child.communicate(b'end\n', timeout=45)
        self.lines.extend(output.decode().splitlines())
        assert self.child.returncode == code, self.lines


@pytest.fixture
def line(tmp_path):
    (tmp_path / 'sitecustomize.py').write_text(SITE)
    jobs = []

    def start(name, *, whole=True, hooks=HOOKS, latch='poll', host='m4', flags=(), workload=None):
        env = {'PATH': os.defpath, 'HOME': str(tmp_path), 'PYTHONPATH': str(tmp_path), 'HOST_KIND': host,
               'PYTHONDONTWRITEBYTECODE': '1', 'LATCH': latch if name else ''}
        command = [sys.executable, '-B', str(hooks / 'heavy-run')]
        if name is None:
            return subprocess.run([*command, *flags], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=45)
        if name == 'nested':
            env['GOLEMS_HEAVY_SUITE_ID'] = 'a' * 32  # An inherited ID alone is not an outer wrapper.
        work = workload or "print('LATCH running', flush=True); input()"
        job = Job([*command, '--lane', name, *(['--whole-mac'] if whole else []), '--poll-seconds', '.01',
                   *flags, '--', sys.executable, '-c', work], env, tmp_path)
        jobs.append(job)
        job.expect('poll')
        return job

    yield start
    for job in jobs:
        if not job.child.stdin.closed:
            job.child.stdin.close()  # Also releases the command of a killed wrapper.
        if job.child.poll() is None:
            job.child.terminate()
        job.child.wait(timeout=45)
        job.child.stdout.close()


def owners(home):
    return {path.parent.name: dict(row.split('=', 1) for row in path.read_text().splitlines())['lane']
            for path in home.glob('.*-heavy*.lock/owner')}


def test_two_whole_tickets(line, tmp_path):
    first = line('first', flags=['--timeout-seconds', '90'])
    second = line('second')
    second.advance('poll')  # Younger polls first, while both slots are free.
    assert not owners(tmp_path)
    assert any('max_wait=3995 ' in s for s in second.lines)
    first.advance('running')
    assert owners(tmp_path) == {PRIMARY: 'first', SECOND: 'first'}
    second.advance('poll')
    first.finish()
    second.advance('running')
    assert owners(tmp_path) == {PRIMARY: 'second', SECOND: 'second'}
    second.finish()
    assert not owners(tmp_path)


@pytest.mark.parametrize('free', ['first', 'second'])
def test_one_free_slot(line, tmp_path, free):
    a, b = line('a', whole=False), line('b', whole=False)
    whole = line('both')
    later = line('later', whole=False)
    whole.advance('poll')  # Cannot pass the two ordinary tickets.
    a.advance('running')
    b.advance('running')
    done, busy = (a, b) if free == 'first' else (b, a)
    done.finish()
    later.advance('poll')
    whole.advance('poll')
    assert owners(tmp_path) == ({SECOND: 'b'} if free == 'first' else {PRIMARY: 'a'})
    assert not (tmp_path / (PRIMARY if free == 'first' else SECOND)).exists()
    busy.finish()
    later.advance('poll')
    whole.advance('running')
    later.advance('poll')
    whole.finish()
    later.advance('running')
    later.finish()


@pytest.mark.parametrize('how', ['kill', 'cancel', 'collision'])
def test_between_claims(line, tmp_path, how):
    first = line('first', latch='claim')
    later = line('later')
    first.advance('claim')
    assert owners(tmp_path) == {PRIMARY: 'first'}
    if how == 'collision':
        (tmp_path / SECOND).mkdir()
        first.advance('poll')
        assert not (tmp_path / PRIMARY).exists()
        (tmp_path / SECOND).rmdir()  # A foreign, even empty, directory must survive.
    first.child.send_signal(signal.SIGKILL if how == 'kill' else signal.SIGINT)
    first.finish(-signal.SIGKILL if how == 'kill' else 130)
    later.advance('running')
    assert owners(tmp_path) == {PRIMARY: 'later', SECOND: 'later'}
    later.finish()


def test_slot_appears_at_publish(line, tmp_path):
    job = line('both', latch='publish')
    job.advance('publish')
    foreign = tmp_path / SECOND
    foreign.mkdir()
    original = foreign.stat()
    job.advance('attempted')
    assert os.path.samestat(original, foreign.stat()) and not list(foreign.iterdir())
    job.advance('poll')
    assert not (tmp_path / PRIMARY).exists()
    foreign.rmdir()
    job.advance('publish')
    job.advance('attempted')
    job.advance('running')
    job.finish()


def test_old_waiter_reclaims_half_claim(line, tmp_path):
    if 'WHOLE_BASE_HOOKS' not in os.environ:
        pytest.skip('requires the archived base hooks')
    first = line('first', latch='claim')
    old = line('old', whole=False, hooks=Path(os.environ['WHOLE_BASE_HOOKS']))
    first.advance('claim')
    assert owners(tmp_path) == {PRIMARY: 'first'}
    first.child.kill()
    first.finish(-signal.SIGKILL)
    old.advance('running')
    assert owners(tmp_path) == {PRIMARY: 'old'}  # Taking the spare slot would hide a stranded claim.
    old.finish()
    assert not (tmp_path / PRIMARY).exists()


def test_killed_holder(line, tmp_path):
    holder = line('holder')
    holder.advance('running')
    holder.child.kill()
    holder.child.wait(timeout=45)
    successor = line('later', whole=False)
    successor.advance('poll')
    assert owners(tmp_path) == {PRIMARY: 'holder', SECOND: 'holder'}
    for slot in (PRIMARY, SECOND):
        result = line(None, flags=['--release-dead', slot])
        assert result.returncode == 75 and 'leader is live' in result.stderr, result.stderr
    holder.finish(-signal.SIGKILL)  # The orphan reads its latch and exits.
    for slot in (SECOND, PRIMARY):
        deadline = time.monotonic() + 45
        while True:
            result = line(None, flags=['--release-dead', slot])
            if result.returncode == 0:
                break
            assert 'try again later' in result.stderr and time.monotonic() < deadline, result.stderr
    successor.advance('running')
    successor.finish()


def test_cancel_holder(line, tmp_path):
    holder = line('holder')
    holder.advance('running')
    holder.child.send_signal(signal.SIGTERM)
    holder.finish(143)
    assert not owners(tmp_path)


@pytest.mark.parametrize('failed_slot', [PRIMARY, SECOND])
def test_failed_hold_unlink_releases_both(tmp_path, monkeypatch, failed_slot):
    monkeypatch.syspath_prepend(str(HOOKS))
    monkeypatch.setenv('HOME', str(tmp_path))
    import heavy_lane as lane
    import heavy_queue as queue
    monkeypatch.setattr(lane.watchdog, 'lane_host', lambda: 'm4')
    monkeypatch.setattr(lane, 'primary_withhold_reason', lambda *_: None)
    failures = []
    unlink = os.unlink

    def fail_once(name, *, dir_fd=None):
        if name == lane.HELD and not failures and os.path.samestat(os.fstat(dir_fd), (tmp_path / failed_slot).stat()):
            failures.append(failed_slot)
            raise PermissionError('cannot remove provisional hold')
        return unlink(name, dir_fd=dir_fd)

    def before_launch(slot, keep):
        monkeypatch.setattr(os, 'unlink', fail_once)
        keep(dict(suite_id='1' * 32, processes=[]), final=False)
        pytest.fail('the launch gate must stay closed')

    plan = queue.WaitPlan(90, 3900, 60, print, whole_mac=True)
    assert lane.run('both', ['fixture'], 1, time.monotonic()+60, before_launch, print, plan) == 75
    assert failures == [failed_slot]
    assert not (tmp_path / PRIMARY).exists()
    assert not (tmp_path / SECOND).exists()


def test_unverified_workload_keeps_both_slots(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    monkeypatch.setenv('HOME', str(tmp_path))
    import heavy_lane as lane
    import heavy_queue as queue
    monkeypatch.setattr(lane.watchdog, 'lane_host', lambda: 'm4')
    monkeypatch.setattr(lane, 'primary_withhold_reason', lambda *_: None)
    note = dict(suite_id='1' * 32, processes=[dict(pid=os.getpid(), birth=None)])
    def run(slot, keep):
        keep(note, final=False)
        keep(note)
        return 70
    plan = queue.WaitPlan(90, 3900, 60, print, whole_mac=True)
    assert lane.run('both', ['fixture'], 1, time.monotonic()+60, run, print, plan) == 70
    for path in (PRIMARY, SECOND):
        assert json.loads((tmp_path / path / 'held').read_text()) == note
        assert lane.slot_budget(tmp_path / path) is None


@pytest.mark.parametrize('busy,expected', [(90, 90), (None, None)])
def test_wait_budget_needs_last_slot(tmp_path, monkeypatch, busy, expected):
    monkeypatch.syspath_prepend(str(HOOKS))
    monkeypatch.setenv('HOME', str(tmp_path))
    import heavy_queue as queue
    plan = queue.WaitPlan(20, 3900, None, print, whole_mac=True)
    next_plan = queue.WaitPlan(30, 3900, None, print)
    plan.holders = next_plan.holders = lambda: [0, busy]
    end, state = time.monotonic() + 60, tmp_path / 'line'
    with queue.waiting(state, 1, end, plan):
        assert plan.initial[1] == expected
        with queue.waiting(state, 1, end, next_plan):
            assert next_plan.initial[1] == (None if expected is None else expected + 20)


def test_expiry_drops_barrier(line, tmp_path):
    (tmp_path / SECOND).mkdir()
    first = line('first', flags=['--max-wait', '120'])
    later = line('later', whole=False)
    first.advance('poll')
    later.advance('poll')
    (tmp_path / SECOND).rmdir()  # Last slot opens during the final, now late, probe.
    first.child.stdin.write(b'expire\n')
    first.finish(75)
    assert any('WAIT EXPIRED' in s for s in first.lines)
    assert len(list((tmp_path / '.m4-heavy.queue').glob('*.ticket'))) == 1
    later.advance('running')
    assert owners(tmp_path) == {PRIMARY: 'later'}
    later.finish()


def test_old_waiter(line, tmp_path):
    if 'WHOLE_BASE_HOOKS' not in os.environ:
        pytest.skip('requires the archived base hooks')
    head = line('new')
    old = line('old', whole=False, hooks=Path(os.environ['WHOLE_BASE_HOOKS']))
    old.advance('poll')
    assert any('behind ticket' in s for s in old.lines)
    head.advance('running')
    old.advance('poll')
    assert owners(tmp_path) == {PRIMARY: 'new', SECOND: 'new'}
    head.finish()
    old.advance('running')
    old.finish()


def test_line_and_wait(line, tmp_path):
    (tmp_path / SECOND).mkdir()
    head = line('timed')
    later = line('next', whole=False)
    later.advance('poll')
    assert any('WAIT behind ticket' in s and 'whole Mac' in s for s in later.lines), later.lines

    def snapshot():
        result = line(None, flags=['--line', '--json'])
        assert result.returncode == 0, result
        return json.loads(result.stdout)

    report = snapshot()
    assert report['slots'][0]['state'] == 'free'
    assert report['waiters'][0]['whole_mac']
    assert report['waiters'][1]['behind_whole_mac'] == 1
    assert 'all slots' in report['reason'] and 'starts' not in report['reason']
    view = line(None, flags=['--line']).stdout
    assert '#1 timed (whole Mac)' in view and 'behind whole Mac ticket #1' in view
    (tmp_path / SECOND).rmdir()
    head.advance('running')
    assert all(row['whole_mac'] for row in snapshot()['slots'])
    assert line(None, flags=['--line']).stdout.count('timed (whole Mac)') == 2
    last = line('last', whole=False)
    assert any('ahead=2' in s for s in last.lines), last.lines
    head.finish()
    assert 'behind_whole_mac' not in snapshot()['waiters'][0]
    later.advance('running')
    later.finish()
    last.advance('running')
    last.finish()


def test_stale_whole_marker(line, tmp_path):
    head = line('stale')
    later = line('next', whole=False)
    head.child.kill()
    head.finish(-signal.SIGKILL)
    report = json.loads(line(None, flags=['--line', '--json']).stdout)
    assert report['waiters'][0]['status'] == 'stale'
    assert 'behind_whole_mac' not in report['waiters'][1]
    later.advance('running')
    assert not list((tmp_path / '.m4-heavy.queue').glob('*.whole'))
    later.finish()


def test_reservation_quiet_and_pressure(line, tmp_path):
    gate = tmp_path / '.local/bin/m4-heavy-gate'
    gate.parent.mkdir(parents=True)
    gate.write_text('#!/bin/sh\n[ -e go ]\n')
    gate.chmod(0o700)
    job = line('timed')
    job.advance('poll')
    (tmp_path / 'go').touch()
    quiet = tmp_path / '.m4-heavy.quiet'
    now = datetime.now(timezone.utc)
    data = json.dumps({'from': now.isoformat(), 'until': (now+timedelta(hours=1)).isoformat(),
                       'who': 'fixture', 'why': 'pause'})
    quiet.write_text(data)
    job.advance('poll')
    assert quiet.read_text() == data
    quiet.unlink()
    (tmp_path / 'reserved').touch()
    job.advance('poll')
    assert not owners(tmp_path)
    (tmp_path / 'reserved').unlink()
    job.advance('running')
    assert not quiet.exists()
    job.finish()


def test_no_warning_only_or_quiet_mode(line, tmp_path):
    for flags in (['--in-line', '--', 'true'], ['--quiet-until', '10', '--why', 'fixture'], ['--quiet-end']):
        result = line(None, flags=['--whole-mac', *flags])
        assert result.returncode == 2, result
    assert not (tmp_path / '.m4-heavy.quiet').exists()


@pytest.mark.parametrize('host', ['m1', 'm4'])
def test_nested_and_history(line, tmp_path, host):
    # --in-line must see an installed line in this synthetic home.
    marker = tmp_path / ('Gits/golems/.worktrees/hooks-live/scripts/hooks/heavy-run' if host == 'm1'
                        else '.local/bin/m4-heavy-gate')
    marker.parent.mkdir(parents=True)
    marker.write_text('#!/bin/sh\nexit 0\n')
    marker.chmod(0o700)
    work = f"""import os, sys
print('LATCH running', flush=True)
input()
os.execv(sys.executable, [sys.executable, '-B', {str(HOOKS / 'heavy-suite.py')!r}, '--in-line'])
"""
    job = line('nested', host=host, workload=work)
    job.advance('running')
    assert len(owners(tmp_path)) == (1 if host == 'm1' else 2)
    job.finish()
    report = line(None, host=host, flags=['--records'])
    assert report.returncode == 0 and report.stdout.splitlines()[1].startswith('nested\t1\t'), report
    assert not owners(tmp_path)
