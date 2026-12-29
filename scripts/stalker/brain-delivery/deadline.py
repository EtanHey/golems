"""Bound the store tree even if a descendant ignores TERM or holds a pipe."""
from contextlib import contextmanager
import os
import re
import signal
import subprocess
import sys
import time

TIMEOUT_MESSAGE = "BrainLayer delivery timed out, so check the store and retry the same command."


class Expired(Exception):
    pass


def expire(*_):
    raise Expired


def deadline():
    value = os.environ.get("STALKER_BRAINLAYER_INGEST_TIMEOUT") or "15m"
    match = re.fullmatch(r"([1-9][0-9]*)([smhd]?)", value)
    if not match:
        sys.exit("Set STALKER_BRAINLAYER_INGEST_TIMEOUT to a positive duration such as 15m and retry.")
    seconds = int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]
    return float(os.environ.get("DELIVERY_STARTED", time.monotonic())) + seconds


@contextmanager
def managed(command, expires, **options):
    """The caller owns this new group until the command is reaped."""
    if time.monotonic() >= expires:
        raise Expired
    signal.signal(signal.SIGTERM, expire)
    signal.signal(signal.SIGALRM, expire)
    # A contract launched under the completion watchdog is already in that
    # watchdog's private group. Starting a new session there would leave the
    # adapter alive when the outer deadline kills the CLI and writer together.
    own_group = os.environ.get("DELIVERY_SUPERVISED") != "1"
    with subprocess.Popen(command, start_new_session=own_group, **options) as process:
        try:
            signal.setitimer(signal.ITIMER_REAL, max(0.001, expires - time.monotonic()))
            yield process
            process.wait()
        except BaseException:
            # A live or unreaped leader pins this group ID. Kill all its
            # children before waiting, even if the executable itself exited.
            if process.returncode is None:
                try:
                    if own_group:
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
            raise
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)


def main():
    command = sys.argv[1:]
    options = {}
    if command[0] == "--contract":
        command = command[1:]
        options["env"] = dict(os.environ, DELIVERY_SUPERVISED="1")
    with managed(command, deadline(), **options) as child:
        pass
    return child.returncode if child.returncode >= 0 else 128 - child.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Expired:
        print(TIMEOUT_MESSAGE, file=sys.stderr)
        sys.exit(124)
