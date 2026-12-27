"""One launchd interval. Only a missing label may be bootstrapped."""
import contextlib
import http.client
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time

JOBS = {'firecrawl-serve': (3912, '/health'), 'firecrawl-mcp': (3913, '/ready')}


def ready(port, path):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        connection.request('GET', path)
        return 200 <= connection.getresponse().status < 300
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def control(*args):
    return subprocess.run(['/bin/launchctl', *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          text=True, timeout=5, env={})


def recover(home, name, command):
    label = 'com.golems.' + name
    domain = f'gui/{os.getuid()}'
    result = command('print', domain + '/' + label)
    if result.returncode and 'Could not find service' in result.stderr:
        plist = home / 'Library/LaunchAgents' / (label + '.plist')
        if plist.is_file() and not plist.is_symlink():
            return command('bootstrap', domain, str(plist)).returncode == 0
    return False


def post(home, text):
    keeper = runpy.run_path(str(Path(__file__).with_name('disk-keeper.py')))
    keeper['deliver'](text, keeper['config'](home))


def watch(home, probe=ready, command=control, sleep=time.sleep, send=post):
    root = home / '.golems/firecrawl'
    state = root / 'watch.json'

    def save():
        stage = state.with_suffix('.new')
        stage.write_text(json.dumps(record))
        stage.replace(state)

    def misses():
        return {name for name, address in JOBS.items() if not probe(*address)}

    with contextlib.closing(sqlite3.connect(root / 'switch.db', timeout=0)) as lock:
        try:
            lock.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as error:
            if 'locked' in str(error):
                return
            raise
        record = json.loads(state.read_text()) if state.exists() else {'down': False, 'pending': []}

        def transition(down):
            if record['down'] != down:
                record['down'] = down
                message = 'down: ' + ', '.join(sorted(failed)) if down else 'back'
                stamp = time.strftime('%Y-%m-%d %H:%M:%S')
                record['pending'].append(f'\n### firecrawl-watch → @orc — {stamp} Firecrawl {message}\n')
                save()

        failed = misses()
        if failed:
            sleep(30)
            second = misses()
            failed &= second
            if failed:
                transition(True)
                started = False
                for name in sorted(failed, reverse=True):
                    try:
                        started |= recover(home, name, command)
                    except (OSError, subprocess.TimeoutExpired) as error:
                        print(error, file=sys.stderr)
                if started:
                    sleep(5)
                    second = misses()
            if not second:
                transition(False)
        else:
            transition(False)

    # launchd serializes runs. Never hold the install lock during relay I/O.
    while record['pending']:
        send(home, record['pending'][0])
        record['pending'].pop(0)
        save()


if __name__ == '__main__':
    watch(Path.home())
