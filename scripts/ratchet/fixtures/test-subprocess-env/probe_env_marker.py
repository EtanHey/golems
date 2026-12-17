"""Synthetic failing test for the `test-subprocess-parent-env` ratchet row. Not collected by a
plain `pytest` (the file name does not match test_*.py); the row copies it into the measured
checkout and names it explicitly. RATCHET_ENV_MARKER is a random value the row generates."""
import os
import subprocess
import sys


def run_child(command, env):
    """A fixture helper shaped like the ones that leaked: it takes the child's env as an argument."""
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, 'the synthetic child failed on purpose'
    return result


def test_helper_env_argument_stays_out_of_the_traceback():
    marker = os.environ['RATCHET_ENV_MARKER']
    env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'RATCHET_SYNTHETIC_TOKEN': marker}
    run_child([sys.executable, '-c', 'raise SystemExit(3)'], env)
