"""Best-effort lane history. Only the writer process waits for other writers."""
from collections import defaultdict
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
from statistics import median
import subprocess
import sys
import tempfile
import time

MAX_ROWS = 5000
MAX_AGE = 90 * 86400
LABEL = re.compile(r'[A-Za-z0-9_.:-]{1,128}')


def submit(path, job):
    # The wrapper has already released its slot. Never send the command or
    # inherited environment to the writer. Keep stderr for a single warning.
    if not LABEL.fullmatch(job['lane']):
        job['lane'] = 'other'
    subprocess.Popen([sys.executable, '-I', '-B', __file__, str(path), json.dumps(job)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     env={}, start_new_session=True)


def regular(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError('expected a regular history file')
    return fd


def read(path, writing=False):
    try:
        fd = regular(path, os.O_RDWR if writing else os.O_RDONLY)
    except FileNotFoundError:
        return
    with os.fdopen(fd, 'rb') as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not LABEL.fullmatch(row['lane']):
                    raise ValueError
                for key in ('queued', 'start', 'end'):
                    value = row[key]
                    if key == 'start' and value is None:
                        continue
                    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 1e12:
                        raise ValueError
                for key in ('exit', 'signal', 'peak_bytes'):
                    value = row[key]
                    if value is not None and (type(value) is not int or not 0 <= value < 2**64):
                        raise ValueError
                if ((row['exit'] is None) == (row['signal'] is None)
                        or not LABEL.fullmatch(row['reason'])
                        or row['slot'] is not None and not LABEL.fullmatch(row['slot'])):
                    raise ValueError
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                row = None
            yield number, row, line


def save(path, job):
    # A stable lock covers the read and rename even when two slots finish together.
    with os.fdopen(regular(path.with_suffix('.jsonl.lock'), os.O_CREAT | os.O_RDWR), 'rb+') as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
        cutoff = time.time() - MAX_AGE
        rows = [(row['end'], line.rstrip(b'\n')) for _, row, line in read(path, writing=True)
                if row is not None and row['end'] >= cutoff]
        rows.append((job['end'], json.dumps(job).encode()))
        rows.sort(key=lambda pair: pair[0])
        temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with temp:
                for _, line in rows[-MAX_ROWS:]:
                    temp.write(line + b'\n')
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def report(path, hours):
    now = time.time()
    cutoff = now - min(MAX_AGE, hours * 3600) if hours else now - MAX_AGE
    lanes = defaultdict(list)
    broken = []
    first = now
    for number, row, _ in read(path):
        if row is None:
            broken.append(str(number))
        elif row['end'] >= cutoff:
            first = min(first, row['queued'])
            lanes[row['lane']].append(row)
    if broken:
        print(f'{len(broken)} broken records at lines {", ".join(broken)}', file=sys.stderr)
    span = min(hours, MAX_AGE / 3600) if hours else max(1, (now - max(cutoff, first)) / 3600)
    print('lane\tjobs\tjobs/h\tmedian_run_s\tlongest_run_s\tmedian_wait_s\tpeak_bytes')
    for lane, rows in sorted(lanes.items()):
        runs = [r['end'] - r['start'] for r in rows if r['start'] is not None]
        waits = [(r['start'] if r['start'] is not None else r['end']) - r['queued'] for r in rows]
        peaks = [r['peak_bytes'] for r in rows if r['peak_bytes'] is not None]
        print(lane, len(rows), f'{len(rows)/span:.2f}', f'{median(runs):.2f}' if runs else '-',
              f'{max(runs):.2f}' if runs else '-', f'{median(waits):.2f}', max(peaks, default='-'), sep='\t')


if __name__ == '__main__':
    try:
        save(Path(sys.argv[1]), json.loads(sys.argv[2]))
    except Exception:
        print('heavy-suite: WARNING heavy record unavailable', file=sys.stderr)
