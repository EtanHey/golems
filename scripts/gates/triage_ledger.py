"""Addressed-line ledger for orc-triage-gate (docs/scheduled-task-gates.md).

An item is a `### <poster> -> @orc ...` heading (also `→`). Its id is the sha256 of the
normalized heading line, so it survives a move into a rotated `*.sent-*` archive. An item is
answered by a later `### orc -> @<poster>` heading or by `--ack <id>`; a gate pass never
answers anything. Runs under the macOS system python3 (3.9), so no newer syntax.
"""
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import time as clock
from pathlib import Path

from gatelib import parse_time, save_state

ORC = 'orc'
HEADING = re.compile(r'^###\s+(\S+?)\s*->\s*(.*)$')
ADDRESSEE = re.compile(r'^@([A-Za-z0-9_.-]+)[,:;]*$')
SHORT = 12  # id characters shown in reasons
MIN_ACK_PREFIX = 8  # shortest id prefix --ack accepts
LEDGER_VERSION = 1


class LedgerCorrupt(Exception):
    pass


def normalize(line):
    return ' '.join(line.replace('→', '->').split())


def heading_id(line):
    return hashlib.sha256(normalize(line).encode('utf-8')).hexdigest()


def short(item_id):
    return item_id[:SHORT]


def parse_heading(line):
    """(poster, [addressees]) for a `### a -> @b @c ...` heading, else None.

    Names are lower-case; a poster written `@name` (as some posts do) is `name`, so that
    `orc -> @name` answers it.
    """
    if not line.startswith('### '):
        return None
    match = HEADING.match(normalize(line))
    if not match:
        return None
    poster = match.group(1).lstrip('@').lower()
    addressees = []
    for token in match.group(2).split():
        named = ADDRESSEE.match(token)
        if not named:
            break
        addressees.append(named.group(1).lower())
    if not poster or not addressees:
        return None
    return poster, addressees


def addressed_to_orc(parsed):
    return parsed is not None and parsed[0] != ORC and ORC in parsed[1]


# ---------------------------------------------------------------- ledger file

def empty_ledger():
    return {'version': LEDGER_VERSION, 'items': {}, 'replies': {}, 'carried': {},
            'carry_failed': {}, 'missing_reported': False}


def _time_or_none(value):
    return value is None or parse_time(value) is not None


def _valid_item(item):
    if not isinstance(item, dict):
        return False
    answered = item.get('answered')
    return (isinstance(item.get('poster'), str) and isinstance(item.get('file'), str)
            and parse_time(item.get('first_seen')) is not None and _time_or_none(item.get('last_pass'))
            and (answered is None or (isinstance(answered, dict) and isinstance(answered.get('by'), str)
                                      and parse_time(answered.get('at')) is not None)))


def _time_map(value):
    return isinstance(value, dict) and all(
        isinstance(key, str) and parse_time(when) is not None for key, when in value.items())


def load_ledger(path):
    """Return the ledger. A missing file is an empty ledger; anything else unusable raises LedgerCorrupt."""
    try:
        text = Path(path).read_bytes().decode('utf-8')
    except FileNotFoundError:
        return empty_ledger()
    except OSError as error:
        raise LedgerCorrupt('unreadable (%s)' % error.__class__.__name__)
    except UnicodeDecodeError:
        raise LedgerCorrupt('not UTF-8')
    try:
        data = json.loads(text)
    except ValueError:
        raise LedgerCorrupt('not JSON')
    if not isinstance(data, dict) or data.get('version') != LEDGER_VERSION:
        raise LedgerCorrupt('not a version %d ledger object' % LEDGER_VERSION)
    items = data.get('items')
    if not isinstance(items, dict) or not all(isinstance(k, str) and _valid_item(v) for k, v in items.items()):
        raise LedgerCorrupt('items missing or invalid')
    for name in ('replies', 'carried', 'carry_failed'):
        if not _time_map(data.get(name)):
            raise LedgerCorrupt('%s missing or invalid' % name)
    if not isinstance(data.get('missing_reported'), bool):
        raise LedgerCorrupt('missing_reported missing or invalid')
    return data


def save_ledger(path, ledger):
    """Atomic write: temp file in the same directory, fsync, rename (gatelib.save_state)."""
    save_state(path, ledger, indent=None)


# ---------------------------------------------------------------- watched files

def watched_files(inboxes):
    """Each inbox plus its rotated `*.sent-*` archives in the same directory, de-duplicated."""
    seen, files = set(), []
    for inbox in inboxes:
        inbox = Path(inbox)
        candidates = [inbox]
        stem = inbox.name[:-3] if inbox.name.endswith('.md') else inbox.name
        try:
            for pattern in (stem + '.sent-*', inbox.name + '.sent-*'):
                candidates.extend(sorted(inbox.parent.glob(pattern)))
        except OSError:
            pass
        for path in candidates:
            if str(path) not in seen:
                seen.add(str(path))
                files.append(path)
    return files


def read_headings(paths):
    """Return (present, occurrences, problems).

    present: paths that exist. occurrences: dicts with id, line, poster, addressees, file,
    rank (file age order) and index (line number). problems: 'name (ErrorClass)' strings.
    """
    texts, problems = [], []
    for path in paths:
        try:
            with open(str(path), 'rb') as handle:
                text = handle.read().decode('utf-8', errors='replace')
            mtime = os.stat(str(path)).st_mtime
        except FileNotFoundError:
            continue
        except OSError as error:
            problems.append('%s (%s)' % (path.name, error.__class__.__name__))
            continue
        texts.append((mtime, str(path), path, text))
    texts.sort(key=lambda entry: (entry[0], entry[1]))  # older files first
    occurrences = []
    for rank, (_mtime, _name, path, text) in enumerate(texts):
        for index, line in enumerate(text.splitlines()):
            parsed = parse_heading(line)
            if parsed is None:
                continue
            occurrences.append({'id': heading_id(line), 'poster': parsed[0], 'addressees': parsed[1],
                                'file': path.name, 'rank': rank, 'index': index})
    return [entry[2] for entry in texts], occurrences, problems


def blocks(text):
    """(heading line, block text) for every heading addressed to @orc; a block runs to the next `### `."""
    lines = text.splitlines(True)
    found = []
    for start, line in enumerate(lines):
        if not addressed_to_orc(parse_heading(line.rstrip('\n'))):
            continue
        end = start + 1
        while end < len(lines) and not lines[end].startswith('### '):
            end += 1
        block = ''.join(lines[start:end])
        found.append((line.rstrip('\n'), block if block.endswith('\n') else block + '\n'))
    return found


# ---------------------------------------------------------------- carry

def carry_source(text):
    host, sep, path = text.partition(':')
    if not sep or not host or not path:
        raise ValueError('--carry-from wants <ssh-host>:<path>, got %r' % text)
    return host, path


def pull(ssh_bin, host, path, deadline, budget):
    """`ssh <host> cat <path>`, model-free, inside the shared deadline. Raises RuntimeError on failure."""
    remaining = deadline - clock.monotonic()
    if remaining <= 0:
        raise RuntimeError('no time left in the %g s carry budget' % budget)
    command = [ssh_bin, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', host, 'cat', shlex.quote(path)]
    try:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=True)
    except OSError as error:
        raise RuntimeError('ssh could not start (%s)' % error.__class__.__name__)
    try:
        stdout, _stderr = child.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        child.communicate()
        raise RuntimeError('over the %g s carry budget' % budget)
    if child.returncode != 0:
        raise RuntimeError('ssh exited %d' % child.returncode)
    return stdout.decode('utf-8', errors='replace')


def append_block(path, block):
    """One append-mode write per block; never rewrites the file."""
    path = Path(path)
    prefix = ''
    try:
        size = os.stat(str(path)).st_size
    except FileNotFoundError:
        size = 0
    if size:
        with open(str(path), 'rb') as handle:
            handle.seek(size - 1)
            if handle.read(1) != b'\n':
                prefix = '\n'
    with open(str(path), 'a', encoding='utf-8') as handle:
        handle.write(prefix + block)
        handle.flush()
        os.fsync(handle.fileno())


def carry(sources, carry_to, ssh_bin, ledger, now, repeat, budget):
    """Pull each source, append new addressed blocks to carry_to. Returns (reasons, changed)."""
    reasons, changed = [], False
    deadline = clock.monotonic() + budget
    try:
        with open(str(carry_to), 'rb') as handle:
            present = {heading_id(line.decode('utf-8', errors='replace').rstrip('\r\n'))
                       for line in handle if line.startswith(b'### ')}
    except FileNotFoundError:
        present = set()
    except OSError as error:
        return ['carry target %s unreadable (%s), carry skipped' % (Path(carry_to).name,
                                                                     error.__class__.__name__)], False
    for host, path in sources:
        source = '%s:%s' % (host, path)
        label = '%s:%s' % (host, Path(path).name)
        try:
            text = pull(ssh_bin, host, path, deadline, budget)
        except RuntimeError as error:
            last = parse_time(ledger['carry_failed'].get(source))
            if last is None or now - last >= repeat:
                reasons.append('carry from %s failed (%s), running at the repeat cadence (fail open)'
                               % (label, error))
                ledger['carry_failed'][source] = now.isoformat()
                changed = True
            continue
        if source in ledger['carry_failed']:
            del ledger['carry_failed'][source]
            changed = True
        appended = []
        for heading, block in blocks(text):
            item_id = heading_id(heading)
            if item_id in ledger['carried']:
                continue
            if item_id not in present:
                try:
                    append_block(carry_to, block)
                except OSError as error:
                    reasons.append('carry to %s failed (%s), running (fail open)'
                                   % (Path(carry_to).name, error.__class__.__name__))
                    break
                present.add(item_id)
                appended.append('%s (%s)' % (short(item_id), parse_heading(heading)[0]))
            ledger['carried'][item_id] = now.isoformat()
            changed = True
        if appended:
            reasons.append('carried %d block(s) from %s to %s: %s'
                           % (len(appended), label, Path(carry_to).name, ', '.join(appended)))
    return reasons, changed


# ---------------------------------------------------------------- pending items

def update_items(ledger, occurrences, now):
    """Record new items and replies, mark answered items. Returns (new_ids, changed)."""
    stamp = now.isoformat()
    changed = False
    new_ids = set()
    first = {}
    for occ in occurrences:  # first occurrence of each id in (file age, line) order
        key = (occ['rank'], occ['index'])
        if occ['id'] not in first or key < (first[occ['id']]['rank'], first[occ['id']]['index']):
            first[occ['id']] = occ
    for item_id, occ in first.items():
        parsed = (occ['poster'], occ['addressees'])
        if addressed_to_orc(parsed):
            item = ledger['items'].get(item_id)
            if item is None:
                ledger['items'][item_id] = {'poster': occ['poster'], 'file': occ['file'], 'first_seen': stamp,
                                            'last_pass': None, 'answered': None}
                new_ids.add(item_id)
                changed = True
            elif item['file'] != occ['file']:
                item['file'] = occ['file']
                changed = True
        elif occ['poster'] == ORC and item_id not in ledger['replies']:
            ledger['replies'][item_id] = stamp
            changed = True

    def order(occ, seen):
        return (parse_time(seen), occ['rank'], occ['index'])

    latest_reply = {}  # poster -> (order key, reply id)
    for item_id, occ in first.items():
        if occ['poster'] != ORC or item_id not in ledger['replies']:
            continue
        key = order(occ, ledger['replies'][item_id])
        for poster in occ['addressees']:
            if poster not in latest_reply or key > latest_reply[poster][0]:
                latest_reply[poster] = (key, item_id)
    for item_id, occ in first.items():
        item = ledger['items'].get(item_id)
        if item is None or item['answered'] is not None or item['poster'] not in latest_reply:
            continue
        reply_key, reply_id = latest_reply[item['poster']]
        if reply_key > order(occ, item['first_seen']):
            item['answered'] = {'by': 'orc reply ' + short(reply_id), 'at': stamp}
            changed = True
    return new_ids, changed


def due_items(ledger, new_ids, now, repeat):
    """(new pending ids, repeating pending ids): pending items that pass this check."""
    fresh, again = [], []
    for item_id, item in sorted(ledger['items'].items(), key=lambda kv: (kv[1]['first_seen'], kv[0])):
        if item['answered'] is not None:
            continue
        if item_id in new_ids:
            fresh.append(item_id)
            continue
        last = parse_time(item['last_pass'])
        if last is None or now - last >= repeat:
            again.append(item_id)
    return fresh, again


def mark_passed(ledger, now):
    for item in ledger['items'].values():
        if item['answered'] is None:
            item['last_pass'] = now.isoformat()


def describe(ledger, ids, limit=8):
    shown = ['%s (%s, %s)' % (short(i), ledger['items'][i]['poster'], ledger['items'][i]['file'])
             for i in ids[:limit]]
    if len(ids) > limit:
        shown.append('+%d more' % (len(ids) - limit))
    return ', '.join(shown)


def ack(ledger, prefix, now):
    """Mark one item answered by id prefix. Returns (item_id, message); raises ValueError."""
    prefix = prefix.strip().lower()
    if len(prefix) < MIN_ACK_PREFIX:
        raise ValueError('id %r is shorter than %d characters' % (prefix, MIN_ACK_PREFIX))
    matches = [i for i in ledger['items'] if i.startswith(prefix)]
    if not matches:
        raise ValueError('no ledger item %s (run the gate once so it records the line)' % prefix)
    if len(matches) > 1:
        raise ValueError('id %s matches %d items; give more characters' % (prefix, len(matches)))
    item_id = matches[0]
    item = ledger['items'][item_id]
    if item['answered'] is not None:
        return item_id, 'already answered: %s (%s, %s) by %s' % (short(item_id), item['poster'], item['file'],
                                                                  item['answered']['by'])
    item['answered'] = {'by': 'ack', 'at': now.isoformat()}
    return item_id, 'acked %s (%s, %s)' % (short(item_id), item['poster'], item['file'])


def baseline(ledger, occurrences, now):
    """Record every addressed line in the watched files and mark each pending one answered by
    'baseline'. A one-time adoption step, run by hand; returns (newly marked, already answered)."""
    update_items(ledger, occurrences, now)
    marked = already = 0
    for item in ledger['items'].values():
        if item['answered'] is None:
            item['answered'] = {'by': 'baseline', 'at': now.isoformat()}
            marked += 1
        else:
            already += 1
    return marked, already
