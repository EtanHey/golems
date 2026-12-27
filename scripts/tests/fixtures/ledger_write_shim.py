"""Test-only: run the real hook launcher with the ledger's os.write made slow or short.

    python3 -I -B ledger_write_shim.py <slow:SECONDS|short> <fail-open.py> [launcher args...]

Only explicit os.write calls change; print/json.dump go through the io layer,
so the hook's own output is untouched. The guards' ledger append is the only
os.write call on these refusal paths.
"""
import os
import runpy
import sys
import time

mode, launcher, *rest = sys.argv[1:]
_write, _fork = os.write, os.fork
guard_pid, forked = os.getpid(), None


def write(fd, data):
    if mode == "short":
        return _write(fd, data[: max(1, len(data) // 2)])
    time.sleep(float(mode.split(":", 1)[1]))
    # Only the caller can release this write after receiving the refusal.
    # A hook that joins the recorder loses the line at the child's 5s alarm.
    while "WRITE_RELEASE" in os.environ and not os.path.exists(os.environ["WRITE_RELEASE"]):
        time.sleep(0.01)
    return _write(fd, data)


def fork():
    global forked
    forked = time.monotonic()
    return _fork()


os.write, os.fork = write, fork
sys.argv = [launcher, *rest]
try:
    runpy.run_path(launcher, run_name="__main__")
finally:
    # Timed in the guard from its fork: neither its startup nor a late recorder counts.
    # The recorder leaves through os._exit and never comes here.
    if (os.getpid() == guard_pid and forked is not None and time.monotonic() - forked > 0.8
            and "WRITE_RELEASE" in os.environ):
        open(os.environ["WRITE_RELEASE"] + ".waited", "a").close()
