"""Default run budget and queue patience, read from the live wrapper's own log lines (synthetic HOME only).

The M1 is the slowest Mac and the one where performance is measured. A full VoiceLayer suite there spends
~1,357 s in XCTest plus ~239 s more before its bun suites. Two defaults must hold for that suite:
- the run budget (SUITE START timeout=) must let it finish on a loaded M1, and
- every waiter's patience (QUEUED max_wait=) must outlast one holder's whole budget plus kill grace, or a
  legal suite ahead makes the waiter refuse (lane slots, 75) or start unqueued (flock head). This covers one
  holder ahead, not a queue: a waiter behind another waiter on a busy slot can still time out.
A repo can only set its own budget, never another repo's waiter's patience, so both are defaults.
"""
import re
import subprocess
import sys

import pytest
from test_heavy_suite_lock import SCRIPT, env

M1_VOICELAYER_SWIFT_S = 1357 + 239
LOADED_M1_HEADROOM = 2
KILL_GRACE_DEFAULT_S = 10


def lane_launcher():
    hooks = SCRIPT.parent
    bootstrap = (f'import sys,runpy; sys.path.insert(0,{str(hooks)!r}); '
                 'import heavy_watchdog as w; w.lane_host=lambda: "m1"; '
                 f'runpy.run_path({str(SCRIPT)!r},run_name="__main__")')
    return [sys.executable, '-c', bootstrap, '--lane-slots', '--limit-gb', '8', '--lane', 'defaults']


def run_defaults(tmp_path, mode, extra=None):
    launcher = lane_launcher() if mode == 'lane' else [sys.executable, str(SCRIPT)]
    result = subprocess.run([*launcher, '--', sys.executable, '-c', 'pass'],
                            env={**env(tmp_path), **(extra or {})}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stderr


def budget(stderr):
    started = re.search(r'SUITE START .*timeout=(\d+(?:\.\d+)?)', stderr)
    assert started, stderr
    return float(started.group(1))


def patience(stderr):
    queued = re.search(r'QUEUED pid=\d+.* max_wait=(\d+(?:\.\d+)?)', stderr)
    assert queued, f'QUEUED line must state max_wait:\n{stderr}'
    return float(queued.group(1))


@pytest.mark.parametrize('mode', ['flock', 'lane'])
def test_default_budget_lets_the_full_voicelayer_suite_finish_on_the_m1(tmp_path, mode):
    assert budget(run_defaults(tmp_path, mode)) >= M1_VOICELAYER_SWIFT_S * LOADED_M1_HEADROOM


@pytest.mark.parametrize('mode', ['flock', 'lane'])
def test_default_patience_outlasts_one_holders_whole_budget(tmp_path, mode):
    stderr = run_defaults(tmp_path, mode)
    # The lane value is the budget left when QUEUED prints, so allow the seconds spent getting there.
    assert patience(stderr) + 5 >= budget(stderr) + KILL_GRACE_DEFAULT_S


def test_explicit_knobs_still_win(tmp_path):
    stderr = run_defaults(tmp_path, 'flock', {'GOLEMS_HEAVY_MAX_WAIT_SECONDS': '7',
                                              'GOLEMS_HEAVY_TIMEOUT_SECONDS': '9'})
    assert (patience(stderr), budget(stderr)) == (7, 9)
