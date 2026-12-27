"""Run one collected shard. Only reviewed evals can overlap pytest."""

import os
import signal
import subprocess
import sys
import tempfile
from time import monotonic


PARALLEL = {
    "skills/golem-powers/coach/evals/run_suite.py",
    "skills/golem-powers/collab-monitor/evals/owner-exit.py",
    "skills/golem-powers/collab-monitor/evals/state-hygiene.py",
    "skills/golem-powers/pr-loop/evals/run_suite.py",
    "skills/golem-powers/qa-video/evals/run_suite.py",
}


def main(python, shard, collection_seconds, count, *paths):
    started = monotonic()
    files, suites = paths[:int(count)], paths[int(count):]
    pending = sorted(suites, key=lambda path: path not in PARALLEL)
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)

    tests = suite = path = suite_start = None
    failed = []
    pytest_seconds = eval_seconds = 0
    with tempfile.TemporaryFile() as output:
        try:
            if files:
                # Heavy files come first on PRs. Keep their cases available
                # to other workers instead of queuing hundreds on one worker.
                tests = subprocess.Popen(
                    [python, "-m", "pytest", *files, "-q", "-n", "4", "--maxschedchunk=8",
                     "--durations=25", "--durations-min=3"], start_new_session=True)
            while tests or pending or suite:
                if stopped:
                    return 1
                if tests and tests.poll() is not None:
                    pytest_seconds = monotonic() - started
                    if tests.returncode:
                        failed.append(f"pytest ({tests.returncode})")
                    tests = None
                if suite and suite.poll() is not None:
                    eval_seconds += monotonic() - suite_start
                    if suite.returncode:
                        failed.append(f"{path} ({suite.returncode})")
                    suite = None
                if not suite and pending and (not tests or pending[0] in PARALLEL):
                    path = pending.pop(0)
                    output.write(f"\n== {path}\n".encode())
                    output.flush()
                    suite_start = monotonic()
                    suite = subprocess.Popen([python, path], stdout=output,
                                             stderr=subprocess.STDOUT, start_new_session=True)
                active = suite or tests
                if active:
                    try:
                        active.wait(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            running = [child for child in (tests, suite) if child]
            for child in running:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):  # macOS says EPERM for a group that has just ended
                    pass
            for child in running:
                child.wait()
            output.seek(0)
            sys.stdout.buffer.write(output.read())
    for failure in failed:
        print(f"Failed: {failure}")
    elapsed = int(collection_seconds) + monotonic() - started
    print(f"skill tests: shard={shard} files={len(files)} pytest={pytest_seconds:.0f}s "
          f"evals={eval_seconds:.0f}s elapsed={elapsed:.0f}s")
    return int(bool(failed) or stopped)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
