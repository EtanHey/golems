"""Shared helpers for T3 scheduled-task gates (docs/scheduled-task-gates.md).

T3 runs a gate with `/bin/sh -c` before each timed run: exit 0 lets the run go
ahead, any other exit skips it. Gates print one RUN/SKIP line; T3 keeps the
first 4 KB of output. Runs under the macOS system python3 (3.9), so no newer syntax.
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUN, SKIP = 0, 1
SKEW = timedelta(minutes=5)  # clock-skew allowance before a time counts as "in the future"


def default_state(name):
    return Path.home() / '.golems' / 'gates' / (name + '.state')


def parse_now(value):
    """Current time, aware. `--now` (tests only) must carry a UTC offset."""
    if value is None:
        return datetime.now(timezone.utc).astimezone()
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise SystemExit('--now needs a UTC offset, e.g. 2026-12-11T10:00:00+02:00')
    return parsed


def parse_time(value):
    """Aware datetime from an ISO string (a trailing Z is accepted), else None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def load_state(path, now, fields=None):
    """Return (state, problem). problem is None only when the state is complete and believable.

    Any problem (missing, unreadable, undecodable, not a JSON object, no valid last_pass_at,
    a last_pass_at in the future, or a field in `fields` missing or failing its check) returns
    an empty state, so the gate treats the check as a fresh baseline: it runs and rewrites the
    file. A corrupt state must never make a gate skip forever.
    """
    try:
        text = Path(path).read_bytes().decode('utf-8')
    except FileNotFoundError:
        return {}, 'no state yet'
    except OSError as error:
        return {}, 'state unreadable (%s)' % error.__class__.__name__
    except UnicodeDecodeError:
        return {}, 'state is not UTF-8'
    try:
        data = json.loads(text)
    except ValueError:
        return {}, 'state is not JSON'
    if not isinstance(data, dict):
        return {}, 'state is not a JSON object'
    last = parse_time(data.get('last_pass_at'))
    if last is None:
        return {}, 'state has no valid last_pass_at'
    if last > now + SKEW:
        return {}, 'state last_pass_at %s is in the future' % last.isoformat()
    for name, check in sorted((fields or {}).items()):
        if name not in data or not check(data[name]):
            return {}, 'state field %s is missing or invalid' % name
    return data, None


def save_state(path, data, indent=1):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle, sort_keys=True, indent=indent)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def finish(decision, reason, state_path=None, state=None):
    """Print the verdict; on RUN only, record the new state. A failed save never blocks the run."""
    print(('RUN: ' if decision == RUN else 'SKIP: ') + reason)
    if decision == RUN and state is not None:
        try:
            save_state(state_path, state)
        except OSError as error:
            print('warning: state not saved (%s); the next check runs again' % error, file=sys.stderr)
    return decision
