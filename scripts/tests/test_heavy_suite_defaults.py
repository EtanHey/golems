"""Default run budget and queue patience, read from the live wrapper's own log lines (synthetic HOME only).

The M1 is the slowest Mac and the one where performance is measured. A full VoiceLayer suite there spends
~1,357 s in XCTest plus ~239 s more before its bun suites. Two defaults must hold for that suite:
- the run budget (SUITE START timeout=) must let it finish on a loaded M1, and
- every waiter's patience (QUEUED max_wait=) must outlast one holder's whole budget plus kill grace, or a
  legal suite ahead makes the waiter refuse (75).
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


@pytest.mark.parametrize("limit,warn", [(9, True), (10, False), (12, False)])
def test_line_load(tmp_path, limit, warn):
    bootstrap = ("import os,runpy; os.getloadavg=lambda: (12,10,14); "
                 f"runpy.run_path({str(SCRIPT)!r},run_name='__main__')")
    result = subprocess.run([sys.executable, "-c", bootstrap, "--max-load", str(limit),
                             "--max-wait", ".1", "--poll-seconds", ".01", "--", sys.executable, "-c", "pass"],
                            env={"HOME": str(tmp_path), "GOLEMS_HEAVY_MIN_FREE_GB": "0"},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == (0 if limit == 12 else 75)
    assert result.stderr.count("WARNING max-load=") == int(warn)
    if warn:
        assert result.stderr.index("max-load=9 below lowest 1/5/15-minute load=10") < result.stderr.index("WAIT load")
    if limit < 12:
        assert "last=load ahead_start=0 ahead_end=0" in result.stderr
        assert f"load gate timed out (load=12 limit={limit})" in result.stderr
        assert "--max-wait" not in result.stderr
