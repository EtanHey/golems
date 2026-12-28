"""Read the real lane queue in a synthetic home, including an older writer."""
import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import time

HOOKS = Path(os.environ.get('GOLEMS_TEST_HEAVY_HOOKS', Path(__file__).resolve().parents[1]/'hooks'))
sys.path.insert(0, str(HOOKS))
import heavy_queue as queue


def test_line(tmp_path):
    home = tmp_path
    (home/'sitecustomize.py').write_text(
        f'import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport heavy_watchdog as w\n'
        'w.lane_host = lambda: "m4"\nimport heavy_lane, types\nheavy_lane.sys = types.SimpleNamespace(platform="darwin")\n'
        'heavy_lane.primary_withhold_reason = lambda *_: None\n')
    def view(*flags):
        result = subprocess.run([sys.executable, str(HOOKS/'heavy-run'), '--line', *flags],
            env={'HOME': str(home), 'PYTHONPATH': str(home), 'PATH': os.defpath, 'PYTHONDONTWRITEBYTECODE': '1'},
            capture_output=True, text=True, timeout=20, check=True)
        assert not result.stderr and 'hidden' not in result.stdout
        return json.loads(result.stdout) if flags else result.stdout

    gate = home/'.local/bin/m4-heavy-gate'
    gate.parent.mkdir(parents=True)
    gate.write_text('#!/bin/sh\necho hidden\necho x >> "$HOME/calls"\nexit 1\n')
    gate.chmod(0o700)
    path = home/'.m4-heavy.queue'
    assert 'Nobody waits.' in view() and not path.exists() and not (home/'calls').exists()
    slot = home/'.m4-heavy.lock'
    slot.mkdir()
    now = datetime.now(timezone.utc)
    (slot/'owner').write_text(f'lane=build\nstart={now.isoformat()}\nrun_seconds=90\ncmd=hidden\n')
    spec = importlib.util.spec_from_file_location('old', Path(os.environ.get('LINE_BASE', HOOKS))/'heavy_queue.py')
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    plan = queue.WaitPlan(42, 60, None, print)
    plan.lane, plan.holders = 'proof', lambda: [0]
    end = time.monotonic()+60
    with old.waiting(path, 1, end) as first, queue.waiting(path, 1, end, plan) as second:
        assert old.ticket_budget(first.directory, second.ticket) == 42 and not list((path/second.ticket).iterdir())
        dead = path/f'{3:020d}-2147483647-{second.pid_start}-{"a"*32}.ticket'
        dead.mkdir()
        side = dead.with_suffix('.lane')
        side.symlink_to(slot/'owner')
        report = view('--json')
        assert report['slots'][0] == dict(state='occupied', lane='build', minutes=0, limit_seconds=90)
        assert [(w['place'], w['lane'], w['status']) for w in report['waiters']] == [
            (1, 'lane not known', 'live'), (2, 'proof', 'live'), (3, 'lane not known', 'stale')]
        assert 'Pressure gate' in report['reason'] and dead.exists()
        quiet = home/'.m4-heavy.quiet'
        quiet.write_text(json.dumps(dict(who='bench', why='timing run', **{
            'from': now.isoformat(), 'until': (now+timedelta(hours=1)).isoformat()})))
        assert 'for bench: timing run' in view() and (home/'calls').read_text() == 'x\n'
        quiet.unlink()
        gate.unlink()
        side.unlink()
        side.write_text('hidden/command\n')
        assert 'A slot is free' in view() and view('--json')['waiters'][2]['lane'] == 'other'
        side.write_text('x'*130 + '\n')
        assert view('--json')['waiters'][2]['lane'] == 'lane not known'
        if 'LINE_BASE' in os.environ:
            first.remove(dead.name)
        else:
            dead.rmdir()
    assert list(path.glob('*.lane')) == [side]
    with queue.waiting(path, 1, end):
        assert not side.exists()


def test_line_respects_primary_reservation(tmp_path, monkeypatch, capsys):
    import heavy_lane
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(heavy_lane.watchdog, 'lane_host', lambda: 'm4')
    monkeypatch.setattr(heavy_lane, 'keg_python', lambda: 'fixture-python')
    def probe(args, **kwargs):
        assert args[-3:] == ['-m', 'brainlayer.backup_priority', '--check']
        return subprocess.CompletedProcess(args, 75)
    monkeypatch.setattr(subprocess, 'run', probe)
    second = tmp_path/'.m4-heavy-2.lock'
    second.mkdir()
    with queue.waiting(tmp_path/'.m4-heavy.queue', 1, time.monotonic()+60):
        heavy_lane.show_line(True)
        report = json.loads(capsys.readouterr().out)
        assert report['waiters'][0]['status'] == 'live'
        assert 'primary reserved (backup)' in report['reason']
        assert report['slots'][0] == dict(state='withheld', reason='primary reserved (backup)')
        heavy_lane.show_line(False)
        assert 'Slot 1 primary reserved (backup)' in capsys.readouterr().out
        second.rmdir()
        heavy_lane.show_line(True)
        report = json.loads(capsys.readouterr().out)
        assert report['slots'][1]['state'] == 'free' and 'A slot is free' in report['reason']


def test_publish_lane(tmp_path, monkeypatch):
    import heavy_lane
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(heavy_lane.watchdog, 'lane_host', lambda: 'm4')
    slot = heavy_lane.LaneSlot('hidden/path', [], print)
    slot.plan = queue.WaitPlan(42, 60, None, print)
    def stop(*_):
        assert [p.read_text() for p in (tmp_path/'.m4-heavy.queue').glob('*.lane')] == ['other\n']
        raise StopIteration
    monkeypatch.setattr(slot, 'pressure_ok', stop)
    import pytest
    with pytest.raises(StopIteration):
        slot.acquire(1, time.monotonic()+60)
