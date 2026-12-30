"""Addressed-line ledger for orc-triage-gate (docs/scheduled-task-gates.md).

An item is a `### <poster> -> @orc ...` heading (also `→`). Its id is the sha256 of the
normalized heading line, so it survives a move into a rotated `*.sent-*` archive. An item is
answered by an `### orc -> @<poster>` heading that provably came after it, or by `--ack <id>`;
a gate pass never answers anything. Runs under the macOS system python3 (3.9), so no newer syntax.

Order comes only from evidence stored when a heading is first seen: the gate pass that first saw
it and its (file, byte offset) in that pass. Current mtimes and file ranks are never used.
"""
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import time as clock
from contextlib import contextmanager
from pathlib import Path

from gatelib import parse_time, save_state

ORC = 'orc'
HEADING = re.compile(r'^###\s+(\S+?)\s*->\s*(.*)$')
ADDRESSEE = re.compile(r'^@([A-Za-z0-9_.-]+)[,:;]*$')
LINES = re.compile(r'(?<=\n)')
SHORT = 12  # id characters shown in reasons
MIN_ACK_PREFIX = 8  # shortest id prefix --ack accepts
LEDGER_VERSION = 2
LOCK_SECONDS = 10.0  # default wait for the ledger lock, inside T3's 60 s gate budget


class LedgerCorrupt(Exception):
    pass


class LedgerBusy(Exception):
    pass


def normalize(line):
    return ' '.join(line.replace('→', '->').split())


def heading_id(line):
    return hashlib.sha256(normalize(line).encode('utf-8')).hexdigest()


def block_hash(block):
    """Content hash of a block; trailing whitespace is not content (an append may add a newline)."""
    return hashlib.sha256(block.rstrip().encode('utf-8')).hexdigest()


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
    return {'version': LEDGER_VERSION, 'pass': 0, 'items': {}, 'replies': {}, 'carried': {},
            'pending_tail': {}, 'carry_failed': {}, 'missing_reported': False}


def _is_int(value, low=0):
    return type(value) is int and value >= low


def _time_or_none(value):
    return value is None or parse_time(value) is not None


def _valid_seen(seen, last_pass):
    return (isinstance(seen, dict) and _is_int(seen.get('pass'), 1) and seen['pass'] <= last_pass
            and isinstance(seen.get('path'), str) and _is_int(seen.get('offset')))


def _valid_item(item, last_pass):
    if not isinstance(item, dict):
        return False
    answered = item.get('answered')
    return (isinstance(item.get('poster'), str) and isinstance(item.get('file'), str)
            and parse_time(item.get('first_seen')) is not None and _time_or_none(item.get('last_pass'))
            and _valid_seen(item.get('seen'), last_pass)
            and (answered is None or (isinstance(answered, dict) and isinstance(answered.get('by'), str)
                                      and parse_time(answered.get('at')) is not None)))


def _valid_reply(reply, last_pass):
    return (isinstance(reply, dict) and parse_time(reply.get('first_seen')) is not None
            and isinstance(reply.get('to'), list) and all(isinstance(name, str) for name in reply['to'])
            and _valid_seen(reply.get('seen'), last_pass))


def _valid_map(value, check):
    return isinstance(value, dict) and all(isinstance(key, str) and check(entry) for key, entry in value.items())


def _valid_carried(entry):
    return isinstance(entry, dict) and parse_time(entry.get('at')) is not None and isinstance(entry.get('hash'), str)


def _valid_tail(entry):
    return _valid_carried(entry) and isinstance(entry.get('id'), str)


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
    if not _is_int(data.get('pass')):
        raise LedgerCorrupt('pass missing or invalid')
    last_pass = data['pass']
    if not _valid_map(data.get('items'), lambda item: _valid_item(item, last_pass)):
        raise LedgerCorrupt('items missing or invalid')
    if not _valid_map(data.get('replies'), lambda reply: _valid_reply(reply, last_pass)):
        raise LedgerCorrupt('replies missing or invalid')
    if not _valid_map(data.get('carried'), _valid_carried):
        raise LedgerCorrupt('carried missing or invalid')
    if not _valid_map(data.get('pending_tail'), _valid_tail):
        raise LedgerCorrupt('pending_tail missing or invalid')
    if not _valid_map(data.get('carry_failed'), lambda when: parse_time(when) is not None):
        raise LedgerCorrupt('carry_failed missing or invalid')
    if not isinstance(data.get('missing_reported'), bool):
        raise LedgerCorrupt('missing_reported missing or invalid')
    return data


def save_ledger(path, ledger):
    """Atomic write: temp file in the same directory, fsync, rename (gatelib.save_state)."""
    save_state(path, ledger, indent=None)


@contextmanager
def ledger_lock(path, wait=LOCK_SECONDS):
    """Exclusive flock on `<ledger>.lock`, held for one whole load -> carry -> update -> save.

    Waits at most `wait` seconds; raises LedgerBusy on contention or when the lock cannot be taken.
    The lock file is never deleted (deleting a lock file races its next holder).
    """
    lock_path = Path(str(path) + '.lock')
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        raise LedgerBusy('lock %s unavailable (%s)' % (lock_path.name, error.__class__.__name__))
    try:
        deadline = clock.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                    raise LedgerBusy('lock %s failed (%s)' % (lock_path.name, error.__class__.__name__))
                if clock.monotonic() >= deadline:
                    raise LedgerBusy('busy: another check held %s for over %g s' % (lock_path.name, wait))
                clock.sleep(0.05)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the flock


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

    present: paths that exist. occurrences: dicts with id, poster, addressees, file (name),
    path and offset (byte offset of the heading line), in watched-file order then offset.
    problems: 'name (ErrorClass)' strings.
    """
    present, occurrences, problems = [], [], []
    for path in paths:
        try:
            with open(str(path), 'rb') as handle:
                data = handle.read()
        except FileNotFoundError:
            continue
        except OSError as error:
            problems.append('%s (%s)' % (path.name, error.__class__.__name__))
            continue
        present.append(path)
        offset = 0
        for raw in data.split(b'\n'):
            if raw.startswith(b'### '):
                line = raw.decode('utf-8', errors='replace').rstrip('\r')
                parsed = parse_heading(line)
                if parsed is not None:
                    occurrences.append({'id': heading_id(line), 'poster': parsed[0], 'addressees': parsed[1],
                                        'file': path.name, 'path': str(path), 'offset': offset})
            offset += len(raw) + 1
    return present, occurrences, problems


def heading_blocks(text):
    """Every `### ` block in text: dicts with heading, block (exact text, heading to the next `### `)
    and last (no `### ` heading follows it)."""
    lines = [line for line in LINES.split(text) if line]
    starts = [index for index, line in enumerate(lines) if line.startswith('### ')]
    found = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(lines)
        found.append({'heading': lines[start].rstrip('\r\n'), 'block': ''.join(lines[start:end]),
                      'last': number + 1 == len(starts)})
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
    if not block.endswith('\n'):
        block += '\n'
    with open(str(path), 'a', encoding='utf-8') as handle:
        handle.write(prefix + block)
        handle.flush()
        os.fsync(handle.fileno())


def update_copy(heading, block, item_id, content_hash):
    """The block re-headed as an update: a new heading id, so triage sees it as a new item."""
    marked = '%s (update of %s, rev %s)' % (heading.rstrip(), short(item_id), content_hash[:8])
    body = block.split('\n', 1)[1] if '\n' in block else ''
    return marked, marked + '\n' + body


def target_hashes(carry_to):
    """heading id -> set of block hashes already in the carry target. Raises OSError."""
    try:
        with open(str(carry_to), 'rb') as handle:
            text = handle.read().decode('utf-8', errors='replace')
    except FileNotFoundError:
        return {}
    found = {}
    for entry in heading_blocks(text):
        found.setdefault(heading_id(entry['heading']), set()).add(block_hash(entry['block']))
    return found


def complete_blocks(text, source, ledger, now):
    """The @orc blocks of a pulled file that are complete, as (heading, block, id, hash).

    A block is complete when another `### ` heading follows it, or when it is the last block, the
    file ends with a newline and its hash equals the pending tail recorded for this source on the
    previous pass. An incomplete last block is (re)recorded as the pending tail. Returns
    (complete, changed).
    """
    tails, carried = ledger['pending_tail'], ledger['carried']
    complete, changed, tail_now = [], False, None
    for entry in heading_blocks(text):
        if not addressed_to_orc(parse_heading(entry['heading'])):
            continue
        item_id, content = heading_id(entry['heading']), block_hash(entry['block'])
        if entry['last']:
            done = carried.get(item_id)
            if done is not None and done['hash'] == content:
                continue  # already carried as it stands
            tail = tails.get(source)
            same = tail is not None and tail['id'] == item_id and tail['hash'] == content
            if not (same and text.endswith('\n')):
                tail_now = tail if same else {'id': item_id, 'hash': content, 'at': now.isoformat()}
                continue
        complete.append((entry['heading'], entry['block'], item_id, content))
    if tail_now is None:
        if source in tails:
            del tails[source]
            changed = True
    elif tails.get(source) != tail_now:
        tails[source] = tail_now
        changed = True
    return complete, changed


def carry(sources, carry_to, ssh_bin, ledger, now, repeat, budget):
    """Pull each source, append complete addressed blocks that are new or changed to carry_to.

    Dedupe is by heading id AND content hash. A block the ledger or the target already holds with
    the same content is never appended. One that differs from the copy carried earlier (or from the
    copy already in the target) is appended once more as a marked update. The target is only ever
    appended to. Returns (reasons, changed).
    """
    reasons, changed = [], False
    deadline = clock.monotonic() + budget
    try:
        present = target_hashes(carry_to)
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
        # Rotation can leave an empty file between the two observations needed for delivery.
        pending = ledger['pending_tail'].get(source)
        if pending and not text.strip():
            last = parse_time(pending.get('reported_at'))
            if last is None or now - last >= repeat:
                reasons.append('unresolved tail %s from %s, check the archive and restore the complete post'
                               % (short(pending['id']), label))
                pending['reported_at'] = now.isoformat()
                changed = True
            continue
        complete, tail_changed = complete_blocks(text, source, ledger, now)
        changed = changed or tail_changed
        appended = []
        for heading, block, item_id, content in complete:
            done = ledger['carried'].get(item_id)
            if done is not None and done['hash'] == content:
                continue
            if done is None and content in present.get(item_id, ()):
                ledger['carried'][item_id] = {'at': now.isoformat(), 'hash': content}
                changed = True
                continue
            if done is None and item_id not in present:
                write_id, write, note = item_id, block, ''
            else:
                marked, write = update_copy(heading, block, item_id, content)
                write_id, note = heading_id(marked), ', update'
            if block_hash(write) not in present.get(write_id, ()):
                try:
                    append_block(carry_to, write)
                except OSError as error:
                    reasons.append('carry to %s failed (%s), running (fail open)'
                                   % (Path(carry_to).name, error.__class__.__name__))
                    break
                present.setdefault(write_id, set()).add(block_hash(write))
                appended.append('%s (%s%s)' % (short(item_id), parse_heading(heading)[0], note))
            ledger['carried'][item_id] = {'at': now.isoformat(), 'hash': content}
            changed = True
        if appended:
            reasons.append('carried %d block(s) from %s to %s: %s'
                           % (len(appended), label, Path(carry_to).name, ', '.join(appended)))
    return reasons, changed


# ---------------------------------------------------------------- pending items

def later(reply, item):
    """True only when the stored first-seen evidence proves the reply came after the item:
    first seen in a strictly later pass, or in the same pass in the same file at a later offset.
    Anything else (different files in one pass, or a reply seen before the item) is not proof."""
    if reply['pass'] != item['pass']:
        return reply['pass'] > item['pass']
    return reply['path'] == item['path'] and reply['offset'] > item['offset']


def update_items(ledger, occurrences, now, *, answer_ids=None):
    """Record new items and replies with their first-seen evidence, mark proven answers.

    Returns (new_ids, changed). A stored answer is never re-derived.
    """
    stamp = now.isoformat()
    this_pass = ledger['pass'] + 1
    changed = recorded = False
    new_ids = set()
    first = {}
    for occ in occurrences:  # occurrences come in watched-file order, then offset
        first.setdefault(occ['id'], occ)
    for item_id, occ in first.items():
        seen = {'pass': this_pass, 'path': occ['path'], 'offset': occ['offset']}
        if addressed_to_orc((occ['poster'], occ['addressees'])):
            item = ledger['items'].get(item_id)
            if item is None:
                ledger['items'][item_id] = {'poster': occ['poster'], 'file': occ['file'], 'first_seen': stamp,
                                            'last_pass': None, 'answered': None, 'seen': seen}
                new_ids.add(item_id)
                recorded = True
            elif item['file'] != occ['file']:
                item['file'] = occ['file']  # display only; never used for order
                changed = True
        elif occ['poster'] == ORC and item_id not in ledger['replies']:
            ledger['replies'][item_id] = {'first_seen': stamp, 'to': occ['addressees'], 'seen': seen}
            recorded = True
    if recorded:
        ledger['pass'] = this_pass
        changed = True

    replies_to = {}
    for reply_id, reply in ledger['replies'].items():
        for poster in reply['to']:
            replies_to.setdefault(poster, []).append((reply['seen']['pass'], reply['seen']['offset'], reply_id))
    for poster_replies in replies_to.values():
        poster_replies.sort()
    for item_id, item in ledger['items'].items():
        if answer_ids is not None and item_id not in answer_ids:
            continue
        if item['answered'] is not None:
            continue
        for _pass, _offset, reply_id in replies_to.get(item['poster'], ()):
            if later(ledger['replies'][reply_id]['seen'], item['seen']):
                item['answered'] = {'by': 'orc reply ' + short(reply_id), 'at': stamp}
                changed = True
                break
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
    selected = {occ['id'] for occ in occurrences
                if addressed_to_orc((occ['poster'], occ['addressees']))}
    update_items(ledger, occurrences, now, answer_ids=selected)
    marked = already = 0
    for item_id in selected:
        item = ledger['items'][item_id]
        if item['answered'] is None:
            item['answered'] = {'by': 'baseline', 'at': now.isoformat()}
            marked += 1
        else:
            already += 1
    return marked, already
