"""Synthetic failing test for the `test-subprocess-parent-env` ratchet row. Not collected by a
plain `pytest` (the file name does not match test_*.py); the row copies it into the measured
checkout and names it explicitly. RATCHET_ENV_MARKER and RATCHET_PROBE_TOKEN are random values
the row generates. The child gets only the marker, the token and a constant PATH (it is started
by absolute interpreter path); nothing is read from the parent environment for it."""
import os
import subprocess
import sys

# The child prints its completion token and exits 3 on purpose. Only once it exited 3 does the
# helper print the token reversed: the row requires that line, so a test that fails before the
# child ran, or a child that exits otherwise, cannot pass as a probe run.
CHILD = 'import os; print(os.environ["RATCHET_COMPLETION_TOKEN"]); raise SystemExit(3)'


def run_child(command, env):
    """A fixture helper shaped like the ones that leaked: it takes the child's env as an argument."""
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    code = result.returncode
    if code == 3:
        print('ratchet-probe-child-done:' + result.stdout.strip()[::-1])
    assert code == 0, 'the synthetic child failed on purpose'
    return result


def test_helper_env_argument_stays_out_of_the_traceback():
    marker = os.environ['RATCHET_ENV_MARKER']
    env = {'PATH': '/usr/bin:/bin', 'RATCHET_SYNTHETIC_TOKEN': marker,
           'RATCHET_COMPLETION_TOKEN': os.environ['RATCHET_PROBE_TOKEN']}
    run_child([sys.executable, '-c', CHILD], env)
