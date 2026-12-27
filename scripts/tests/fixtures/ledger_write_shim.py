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
_write = os.write
guard_pid = os.getpid()


def write(fd, data):
    if mode == "short":
        return _write(fd, data[: max(1, len(data) // 2)])
    time.sleep(float(mode.split(":", 1)[1]))
    if "WRITE_RELEASE" in os.environ and os.getppid() == guard_pid:
        open(os.environ["WRITE_RELEASE"] + ".waited", "a").close()
    # Only the caller can release this write after receiving the refusal.
    # A hook that joins the recorder loses the line at the child's 5s alarm.
    while "WRITE_RELEASE" in os.environ and not os.path.exists(os.environ["WRITE_RELEASE"]):
        time.sleep(0.01)
    return _write(fd, data)


os.write = write
sys.argv = [launcher, *rest]
runpy.run_path(launcher, run_name="__main__")
